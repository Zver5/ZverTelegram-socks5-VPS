"""Isolated read-only VPS SSH and Telegram connectivity probes.

This service owns only temporary probe tunnels. Persistent tunnel lifecycle,
server selection, failover, and state mutation remain in the coordinator.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from typing import Any, Protocol

from .diagnostics import (
    diagnose_internal_error,
    diagnose_ssh_error,
    diagnose_telegram_error,
)
from .probe import _free_local_port, _probe_telegram_via_socks
from .process import find_listener_processes, process_owns_listener

_LOGGER = logging.getLogger(__name__)


class ProbeRuntime(Protocol):
    """Narrow coordinator operations needed by a temporary VPS probe."""

    hass: Any

    async def _start_forward(
        self,
        host: str,
        bind_host: str,
        port: int,
        known_hosts_file: str | None = None,
    ) -> asyncio.subprocess.Process: ...

    async def _wait_for_listener(
        self, process: asyncio.subprocess.Process, host: str, port: int
    ) -> tuple[bool, str | None]: ...

    async def _stop_process(
        self, process: asyncio.subprocess.Process | None
    ) -> None: ...

    async def _forward_stderr_text(
        self, process: asyncio.subprocess.Process
    ) -> str: ...

    async def _handle_host_key_mismatch(
        self, host: str, detail: str | None
    ) -> None: ...


class ServerProbe:
    """Run isolated SSH and Telegram checks without owning persistent tunnel state."""

    def __init__(self, runtime: ProbeRuntime) -> None:
        self.runtime = runtime

    async def _telegram_probe(self, host: str, port: int) -> tuple[bool, str]:
        """Run the blocking SOCKS5/TLS probe outside the event loop."""
        return await self.runtime.hass.async_add_executor_job(
            _probe_telegram_via_socks, host, port
        )

    async def _probe_telegram_with_retry(
        self,
        proxy_host: str,
        proxy_port: int,
        process: asyncio.subprocess.Process | None = None,
    ) -> tuple[bool, str]:
        """Retry only transient local SOCKS/SSH startup failures."""
        transient_markers = (
            "connectionerror",
            "connection refused",
            "connection reset",
            "connection aborted",
            "broken pipe",
            "peer closed",
        )
        last_detail = "SOCKS5 probe did not complete"
        for attempt in range(5):
            try:
                succeeded, detail = await self._telegram_probe(
                    proxy_host, proxy_port
                )
            except OSError as err:
                succeeded = False
                detail = f"{type(err).__name__}: {err}"

            if succeeded:
                return True, detail
            last_detail = detail

            if (
                attempt == 2
                or (process is not None and process.returncode is not None)
                or not any(
                    marker in detail.lower() for marker in transient_markers
                )
            ):
                return False, detail

            # OpenSSH may create its local listener before the authenticated
            # transport is ready. Retry briefly without looping on permanent
            # TLS, DNS, or authentication failures.
            await asyncio.sleep(0.25 * (attempt + 1))

        return False, last_detail

    async def async_probe(
        self,
        host: str,
        index: int,
        *,
        known_hosts_file: str | None = None,
        handle_host_key_mismatch: bool = True,
    ) -> dict[str, Any]:
        """Test SSH authentication and Telegram access through a temporary tunnel."""
        started_at = time.perf_counter()
        label = "Основной" if index == 0 else f"Резервный №{index}"
        process: asyncio.subprocess.Process | None = None
        result: dict[str, Any] = {
            "host": host,
            "label": label,
            "priority": index + 1,
            "ssh": False,
            "telegram": False,
            "state": "ssh_unreachable",
            "detail": None,
            "error_code": None,
            "suggestion": None,
            "technical_detail": None,
            "telegram_probe_duration_ms": None,
            "check_duration_ms": None,
            "_host_key_error": None,
        }
        try:
            probe_port = _free_local_port()
            # A successful dynamic-forward startup proves SSH authentication too;
            # avoid opening a second SSH connection for a separate "true" probe.
            process = await self.runtime._start_forward(
                host, "127.0.0.1", probe_port, known_hosts_file
            )
            ready, error = await self.runtime._wait_for_listener(
                process, "127.0.0.1", probe_port
            )
            if not ready:
                if handle_host_key_mismatch:
                    await self.runtime._handle_host_key_mismatch(host, error)
                else:
                    result["_host_key_error"] = error
                result["state"] = "socks_failed"
                diagnostic = diagnose_ssh_error(
                    error or "SSH SOCKS forwarding failed"
                )
                result.update(
                    state=diagnostic["code"],
                    detail=diagnostic["message"],
                    error_code=diagnostic["code"],
                    suggestion=diagnostic["suggestion"],
                    technical_detail=diagnostic["technical_detail"],
                )
                return result

            # A successful TCP connect is not enough: another process could
            # have won the temporary-port bind race. Only probe Telegram when
            # this exact SSH child owns the SOCKS listener inode.
            owns_listener = await self.runtime.hass.async_add_executor_job(
                process_owns_listener,
                process.pid,
                "127.0.0.1",
                probe_port,
            )
            if not owns_listener:
                owners = await self.runtime.hass.async_add_executor_job(
                    find_listener_processes, "127.0.0.1", probe_port
                )
                owner_text = ", ".join(
                    f"PID {item['pid']} ({item['command']})" for item in owners
                )
                diagnostic = diagnose_ssh_error(
                    f"Temporary SOCKS endpoint 127.0.0.1:{probe_port} is already "
                    f"in use; SSH PID {process.pid} does not own it; "
                    f"listener: {owner_text or 'owner could not be identified'}"
                )
                result.update(
                    state=diagnostic["code"],
                    detail=diagnostic["message"],
                    error_code=diagnostic["code"],
                    suggestion=diagnostic["suggestion"],
                    technical_detail=diagnostic["technical_detail"],
                )
                return result

            result["ssh"] = True
            probe_started = time.perf_counter()
            telegram_ok, detail = await self._probe_telegram_with_retry(
                "127.0.0.1", probe_port, process
            )
            result["telegram_probe_duration_ms"] = round(
                (time.perf_counter() - probe_started) * 1000, 1
            )
            result["telegram"] = telegram_ok
            result["state"] = (
                "telegram_available" if telegram_ok else "telegram_unreachable"
            )
            if telegram_ok:
                result["detail"] = detail
            else:
                diagnostic = diagnose_telegram_error(detail)
                ssh_stderr = await self.runtime._forward_stderr_text(process)
                if ssh_stderr:
                    diagnostic["technical_detail"] = (
                        f"{diagnostic['technical_detail']}\\nSSH client: {ssh_stderr}"
                    )
                result.update(
                    state=diagnostic["code"],
                    detail=diagnostic["message"],
                    error_code=diagnostic["code"],
                    suggestion=diagnostic["suggestion"],
                    technical_detail=diagnostic["technical_detail"],
                )
            return result
        except (OSError, subprocess.SubprocessError) as err:
            if not handle_host_key_mismatch:
                result["_host_key_error"] = f"{type(err).__name__}: {err}"
            result["state"] = "socks_failed" if result["ssh"] else "ssh_unreachable"
            diagnostic = diagnose_ssh_error(f"{type(err).__name__}: {err}")
            result.update(
                state=diagnostic["code"],
                detail=diagnostic["message"],
                error_code=diagnostic["code"],
                suggestion=diagnostic["suggestion"],
                technical_detail=diagnostic["technical_detail"],
            )
            return result
        except Exception as err:  # noqa: BLE001 - expose unexpected probe failures
            _LOGGER.exception("Unexpected error while probing VPS %s", host)
            diagnostic = diagnose_internal_error("probe", f"{type(err).__name__}: {err}")
            result.update(
                state=diagnostic["code"],
                detail=diagnostic["message"],
                error_code=diagnostic["code"],
                suggestion=diagnostic["suggestion"],
                technical_detail=diagnostic["technical_detail"],
            )
            return result
        finally:
            await self.runtime._stop_process(process)
            result["check_duration_ms"] = round(
                (time.perf_counter() - started_at) * 1000, 1
            )

