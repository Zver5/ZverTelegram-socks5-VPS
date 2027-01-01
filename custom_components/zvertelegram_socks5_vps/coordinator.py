"""SSH SOCKS5 tunnel manager and Telegram connectivity coordinator."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from . import probe  # noqa: F401
from .backup_health import BackupHealthMonitor
from .const import (
    CONF_CHECK_INTERVAL,
    CONF_MANUAL_SERVER,
    CONF_PRIVATE_KEY,
    CONF_SERVERS,
    CONF_SOCKS_HOST,
    CONF_SOCKS_PORT,
    CONF_SSH_PORT,
    CONF_USERNAME,
    DEFAULT_CHECK_INTERVAL,
    DEFAULT_SOCKS_PORT,
    DOMAIN,
    EVENT_JOURNAL,
    KNOWN_HOSTS_FILE,
)
from .diagnostics import (
    diagnose_internal_error,
    diagnose_ssh_error,
    diagnose_telegram_error,
    format_error,
)
from .event_journal import append_event_log, normalize_event_log
from .host_keys import (
    HostKeyScanError,
    HostKeyUpdateError,
    ensure_known_hosts_file,
    is_host_key_changed_error,
    is_host_key_verification_error,
    replace_host_keys,
    scan_host_keys,
)
from .incident_manager import IncidentManager
from .notifications import TunnelOutageTracker
from .process import (
    find_listener_processes,
    process_identity_matches,
    process_owns_listener,
    read_process_identity,
    terminate_managed_process,
)
from .retry import ServerStartBackoff
from .selection import rank_backup_candidates
from .server_probe import ServerProbe
from .switch_history import append_switch_event, normalize_switch_history
from .telemetry import (
    normalize_probe_history,
    record_probe_sample,
    summarize_probe_history,
)

_LOGGER = logging.getLogger(__name__)
FAILOVER_FAILURES = 2
FAILBACK_STABLE_SECONDS = 300
SSH_CONNECT_TIMEOUT = 8
START_RETRY_MAX_SECONDS = 300


def _assert_local_port_free(host: str, port: int) -> None:
    """Reject a known listener; let OpenSSH handle the final bind atomically."""
    owners = find_listener_processes(host, port)
    if owners:
        owner_detail = ", ".join(
            f"PID {item['pid']} ({item['command']})" for item in owners
        )
        raise OSError(
            f"Configured SOCKS endpoint {host}:{port} is already in use; "
            f"listener owner(s): {owner_detail}. The integration will not "
            "terminate an unverified process or change the fixed client endpoint."
        )


class TunnelManagerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Manage prioritized SSH SOCKS5 tunnels and probe Telegram reachability."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        options = {**entry.data, **entry.options}
        self.hass = hass
        self.entry = entry
        self.servers: list[str] = list(options[CONF_SERVERS])
        self.username = str(options[CONF_USERNAME])
        self.private_key = str(Path(options[CONF_PRIVATE_KEY]).expanduser())
        self.socks_host = str(options[CONF_SOCKS_HOST])
        # Use the configured local SOCKS5 port; older entries default to 1081.
        self.socks_port = int(options.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT))
        self.ssh_port = int(options[CONF_SSH_PORT])
        self.check_interval = int(
            options.get(CONF_CHECK_INTERVAL, DEFAULT_CHECK_INTERVAL)
        )
        self.known_hosts = hass.config.path(KNOWN_HOSTS_FILE)

        self._active_host: str | None = None
        stored_manual = options.get(CONF_MANUAL_SERVER)
        self._manual_server: str | None = (
            stored_manual if stored_manual in self.servers else None
        )
        self._preferences_store = Store(
            hass, 1, f"{DOMAIN}_{entry.entry_id}_preferences"
        )
        self._event_log_store = Store(
            hass, 1, f"{DOMAIN}_{entry.entry_id}_event_log"
        )
        self._event_log: list[dict[str, Any]] = []
        self._incident_manager = IncidentManager()
        self._event_log_save_lock = asyncio.Lock()
        self._telemetry_store = Store(
            hass, 1, f"{DOMAIN}_{entry.entry_id}_telemetry"
        )
        self._telemetry_save_lock = asyncio.Lock()
        self._probe_history: dict[str, list[dict[str, Any]]] = {}
        self._maintenance_hosts: set[str] = set()
        self._switch_history_store = Store(
            hass, 1, f"{DOMAIN}_{entry.entry_id}_switch_history"
        )
        self._active_process_store = Store(
            hass, 1, f"{DOMAIN}_{entry.entry_id}_active_process"
        )
        self._active_process: asyncio.subprocess.Process | None = None
        self._consecutive_failures = 0
        self._start_backoff = ServerStartBackoff()
        self._primary_healthy_since: float | None = None
        self._failover_count = 0
        self._last_switch: str | None = None
        self._last_error: str | None = None
        self._last_error_info: dict[str, str] | None = None
        self._last_error_signature: str | None = None
        self._server_error_signatures: dict[str, str] = {}
        self._switch_count = 0
        self._last_switch_reason: str | None = None
        self._last_switch_from: str | None = None
        self._last_switch_to: str | None = None
        self._last_failover_reason: str | None = None
        self._last_failover_from: str | None = None
        self._last_failover_to: str | None = None
        self._last_failover_at: str | None = None
        self._last_probe_at: str | None = None
        self._last_success_at: str | None = None
        self._last_recovery_at: str | None = None
        self._last_recovery_duration_seconds: float | None = None
        self._server_telemetry: dict[str, dict[str, Any]] = {}
        self._switch_history: list[dict[str, str]] = []
        self._switch_state = "idle"
        self._switch_target: str | None = None
        self._switch_detail: str | None = None
        self._forward_stderr_tasks: dict[int, asyncio.Task[None]] = {}
        self._forward_stderr_buffers: dict[int, bytearray] = {}
        self._shutdown = False
        self._manual_diagnostics: dict[str, Any] = {
            "state": "idle",
            "summary": "Проверка ещё не запускалась.",
            "started_at": None,
            "last_checked": None,
            "duration_ms": None,
            "completed": 0,
            "total": len(self.servers),
            "current_host": None,
            "servers": [],
        }
        self._operation_lock = asyncio.Lock()
        # Serialize manual selections without blocking tunnel operations during
        # their read-only temporary SSH health probes.
        self._manual_switch_lock = asyncio.Lock()
        self._manual_switch_generation = 0
        self._manual_switch_in_progress = False
        # Manual diagnostics use independent temporary SSH probes and must not
        # block tunnel control or periodic refreshes.
        self._manual_diagnostics_lock = asyncio.Lock()
        self._outage_tracker = TunnelOutageTracker(threshold_seconds=600)
        self._backup_health_monitor = BackupHealthMonitor(failure_threshold=2)
        self._backup_notification_initialized = False
        # Candidate host keys stay in memory until a user verifies the fingerprints
        # out of band and explicitly presses the per-VPS confirmation button.
        self._pending_host_keys: dict[str, dict[str, Any]] = {}

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="ZverTelegram SOCKS5 VPS",
            update_interval=timedelta(seconds=self.check_interval),
        )

    def _ssh_args(
        self,
        host: str,
        dynamic_forward: str,
        known_hosts_file: str | None = None,
    ) -> list[str]:
        """Build an SSH command that refuses every untrusted host key."""
        return [
            "ssh",
            "-F",
            "/dev/null",
            "-N",
            "-D",
            dynamic_forward,
            "-i",
            self.private_key,
            "-p",
            str(self.ssh_port),
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={known_hosts_file or self.known_hosts}",
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            f"ConnectTimeout={SSH_CONNECT_TIMEOUT}",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=2",
            "-o",
            "TCPKeepAlive=yes",
            f"{self.username}@{host}",
        ]

    async def _prepare_known_hosts(self) -> None:
        """Create and validate the dedicated known_hosts file without following symlinks."""
        await self.hass.async_add_executor_job(
            ensure_known_hosts_file, self.known_hosts
        )

    async def _start_forward(
        self,
        host: str,
        bind_host: str,
        port: int,
        known_hosts_file: str | None = None,
    ) -> asyncio.subprocess.Process:
        """Start an SSH dynamic forward and continuously drain its stderr."""
        dynamic_forward = f"{bind_host}:{port}"
        ssh_args = (
            self._ssh_args(host, dynamic_forward, known_hosts_file)
            if known_hosts_file is not None
            else self._ssh_args(host, dynamic_forward)
        )
        process = await asyncio.create_subprocess_exec(
            *ssh_args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        key = id(process)
        buffer = bytearray()
        self._forward_stderr_buffers[key] = buffer
        self._forward_stderr_tasks[key] = asyncio.create_task(
            self._capture_forward_stderr(process, buffer)
        )
        return process

    async def _capture_forward_stderr(
        self, process: asyncio.subprocess.Process, buffer: bytearray
    ) -> None:
        """Drain SSH stderr while retaining only its most recent 8 KiB."""
        if process.stderr is None:
            return
        try:
            while chunk := await process.stderr.read(1024):
                buffer.extend(chunk)
                if len(buffer) > 8192:
                    del buffer[:-8192]
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - stderr reader is best-effort
            _LOGGER.debug("Could not read SSH stderr for pid %s: %s", process.pid, err)

    async def _forward_stderr_text(
        self, process: asyncio.subprocess.Process
    ) -> str:
        """Wait for the stderr reader and return captured diagnostic text."""
        key = id(process)
        task = self._forward_stderr_tasks.get(key)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2)
            except TimeoutError:
                _LOGGER.debug(
                    "Timed out waiting for SSH stderr reader for pid %s", process.pid
                )
            except Exception as err:  # noqa: BLE001 - stderr reader is best-effort
                _LOGGER.debug(
                    "SSH stderr reader failed for pid %s: %s", process.pid, err
                )
        return self._forward_stderr_buffers.get(key, bytearray()).decode(
            "utf-8", errors="replace"
        ).strip()

    def _set_switch_state(
        self, state: str, target: str | None = None, detail: str | None = None
    ) -> None:
        """Publish the current VPS switching phase to Home Assistant immediately."""
        self._switch_state = state
        self._switch_target = target
        self._switch_detail = detail
        if self.data:
            self.async_set_updated_data(
                {
                    **self.data,
                    "switch_state": state,
                    "switch_target": target,
                    "switch_detail": detail,
                }
            )

    def _set_last_error(self, info: dict[str, str]) -> None:
        """Store structured diagnostics and log only new error signatures."""
        self._last_error_info = info
        self._last_error = format_error(info)
        signature = "|".join(
            (
                info.get("code", ""),
                info.get("message", ""),
                info.get("technical_detail", ""),
            )
        )
        if signature != self._last_error_signature:
            _LOGGER.warning(
                "Tunnel problem [%s]: %s Suggested action: %s Technical detail: %s",
                info.get("code", "unknown"),
                info.get("message", "Неизвестная ошибка"),
                info.get("suggestion", "Проверь журнал Home Assistant."),
                info.get("technical_detail", ""),
            )
            self._record_event("tunnel_error", self._last_error)
        self._last_error_signature = signature

    def _clear_last_error(self) -> None:
        """Clear the current incident after a successful end-to-end probe."""
        if self._last_error_signature is not None:
            _LOGGER.info("Telegram SOCKS5 tunnel connectivity recovered")
            self._record_event(
                "tunnel_recovered", "Связь с Telegram через SOCKS5 восстановлена."
            )
        self._last_error = None
        self._last_error_info = None
        self._last_error_signature = None

    def _start_retry_remaining(self, host: str, now: float | None = None) -> int:
        """Return the rounded-up automatic retry delay for one VPS."""
        return self._start_backoff.remaining(host, now)

    def _record_start_failure(self, host: str) -> None:
        """Back off repeated automatic starts without masking local port conflicts."""
        error_info = getattr(self, "_last_error_info", None) or {}
        if error_info.get("code") == "socks_port_in_use":
            # This endpoint is local and shared by every VPS; retrying another
            # remote host cannot free a port owned by an unrelated process.
            return
        failures, delay = self._start_backoff.record_failure(
            host,
            base_delay=max(15, self.check_interval),
            max_delay=START_RETRY_MAX_SECONDS,
        )
        _LOGGER.warning(
            "Automatic tunnel start for VPS %s failed %s time(s); retry in %s seconds",
            host,
            failures,
            delay,
        )

    def _clear_start_failure(self, host: str) -> None:
        """Reset a VPS start backoff only after its persistent tunnel starts."""
        self._start_backoff.clear(host)

    @property
    def manual_server(self) -> str | None:
        """Return the persisted manual VPS preference, or None for automatic mode."""
        return self._manual_server

    async def async_load_preferences(self) -> None:
        """Restore preferences and clean up a verified SSH process left by a crash."""
        stored = await self._preferences_store.async_load()
        if isinstance(stored, dict):
            host = stored.get("manual_server")
            self._manual_server = host if host in self.servers else None
            maintenance_hosts = stored.get("maintenance_hosts", [])
            if isinstance(maintenance_hosts, list):
                self._maintenance_hosts = {
                    host for host in maintenance_hosts
                    if isinstance(host, str) and host in self.servers
                }
            if self._manual_server in self._maintenance_hosts:
                self._manual_server = None

        journal_record = await self._event_log_store.async_load()
        if isinstance(journal_record, dict):
            self._event_log = normalize_event_log(journal_record.get("events"))
            self._incident_manager = IncidentManager(journal_record.get("incidents"))

        telemetry_record = await self._telemetry_store.async_load()
        if isinstance(telemetry_record, dict):
            self._probe_history = normalize_probe_history(
                telemetry_record.get("hosts"), self.servers
            )

        history_record = await self._switch_history_store.async_load()
        if isinstance(history_record, dict):
            self._switch_history = normalize_switch_history(
                history_record.get("events")
            )
            for field in ("switch_count", "failover_count"):
                value = history_record.get(field)
                if (
                    isinstance(value, int)
                    and not isinstance(value, bool)
                    and value >= 0
                ):
                    setattr(self, f"_{field}", value)
            for field in (
                "last_switch",
                "last_switch_reason",
                "last_switch_from",
                "last_switch_to",
                "last_failover_reason",
                "last_failover_from",
                "last_failover_to",
                "last_failover_at",
            ):
                value = history_record.get(field)
                if isinstance(value, str) and value:
                    setattr(self, f"_{field}", value)

            if self._switch_history:
                latest = self._switch_history[-1]
                self._last_switch = self._last_switch or latest["timestamp"]
                self._last_switch_from = (
                    self._last_switch_from or latest["from_server"]
                )
                self._last_switch_to = self._last_switch_to or latest["to_server"]
                self._last_switch_reason = (
                    self._last_switch_reason or latest["reason"]
                )

        await self._recover_stale_active_process()

    async def _recover_stale_active_process(self) -> bool:
        """Stop only the exact SSH process recorded by this config entry.

        Return False when a verified managed process could not be stopped. In
        that case callers must not launch another SSH process on the same entry.
        """
        record = await self._active_process_store.async_load()
        if not isinstance(record, dict):
            return True
        try:
            pid = int(record["pid"])
            start_time = str(record["start_time"])
            host = str(record["host"])
            username = str(record["username"])
            bind_host = str(record["bind_host"])
            port = int(record["port"])
            argv = record["argv"]
            forward_index = argv.index("-D") if isinstance(argv, list) else -1
            if (
                pid <= 1
                or not host
                or not username
                or bind_host != "127.0.0.1"
                or not 1 <= port <= 65535
                or not isinstance(argv, list)
                or not argv
                or not all(isinstance(item, str) for item in argv)
                or argv[0] != "ssh"
                or "-N" not in argv
                or forward_index < 0
                or forward_index + 1 >= len(argv)
                or argv[forward_index + 1] != f"{bind_host}:{port}"
                or f"{username}@{host}" != argv[-1]
                or f"UserKnownHostsFile={self.known_hosts}" not in argv
            ):
                raise ValueError("Invalid managed SSH process record")
        except (KeyError, TypeError, ValueError):
            _LOGGER.warning(
                "Ignoring invalid stale SSH process record for config entry %s",
                self.entry.entry_id,
            )
            await self._active_process_store.async_remove()
            return True

        identity_matches = await self.hass.async_add_executor_job(
            process_identity_matches, pid, start_time, argv
        )
        if identity_matches is None:
            # /proc may be temporarily inaccessible. Preserve the only recovery
            # record and refuse to launch another tunnel until identity is clear.
            _LOGGER.error(
                "Could not verify stale SSH process PID %s; preserving recovery "
                "metadata and refusing to start another tunnel",
                pid,
            )
            return False
        if not identity_matches:
            # The process exited or the PID was reused. Never signal a mismatched PID.
            await self._active_process_store.async_remove()
            return True

        stopped = await self.hass.async_add_executor_job(
            terminate_managed_process, pid, start_time, argv
        )
        if stopped:
            _LOGGER.warning(
                "Removed stale SSH tunnel process PID %s left by an earlier "
                "Home Assistant run",
                pid,
            )
            await self._active_process_store.async_remove()
            return True
        else:
            _LOGGER.error(
                "Could not safely stop stale SSH process PID %s; it still owns "
                "or may conflict with the configured SOCKS endpoint",
                pid,
            )
            return False

    async def _async_save_preferences(self) -> None:
        """Persist selection and per-VPS maintenance preferences."""
        await self._preferences_store.async_save(
            {
                "manual_server": self._manual_server,
                "maintenance_hosts": sorted(self._maintenance_hosts),
            }
        )

    def is_in_maintenance(self, host: str) -> bool:
        """Return whether a configured VPS is temporarily excluded."""
        return host in self._maintenance_hosts

    def _record_probe_telemetry(
        self, item: dict[str, Any], timestamp: str
    ) -> None:
        """Update bounded per-VPS probe history and its derived measurements."""
        host = item["host"]
        succeeded = bool(item.get("telegram"))
        latency = item.get("telegram_probe_duration_ms")
        self._probe_history = record_probe_sample(
            getattr(self, "_probe_history", {}),
            host,
            timestamp,
            succeeded,
            latency,
        )
        telemetry = self._server_telemetry.setdefault(host, {})
        telemetry["last_probe_at"] = timestamp
        error_code = item.get("error_code") or item.get("state")
        host_key_problem = (
            item.get("host_key_update_pending")
            or str(error_code).startswith("ssh_host_key")
        )
        consecutive = int(telemetry.get("consecutive_probe_failures", 0))
        if succeeded:
            telemetry["last_success_at"] = timestamp
            if consecutive >= 2 and not host_key_problem:
                self._record_event(
                    "vps_recovered",
                    "VPS passed the Telegram API probe after a previous outage.",
                    host,
                )
            telemetry["consecutive_probe_failures"] = 0
        elif not host_key_problem:
            telemetry["last_failure_at"] = timestamp
            telemetry["last_failure_code"] = error_code
            consecutive += 1
            telemetry["consecutive_probe_failures"] = consecutive
            if consecutive == 2:
                self._record_event(
                    "vps_unavailable",
                    "VPS failed two consecutive Telegram API probes.",
                    host,
                    reason_code=str(error_code)[:64] if error_code else None,
                )
        telemetry.update(
            summarize_probe_history(self._probe_history.get(host, []))
        )
        item.update(telemetry)

    async def _async_save_probe_history(self) -> None:
        """Persist only bounded, non-secret health samples."""
        try:
            async with self._telemetry_save_lock:
                await self._telemetry_store.async_save(
                    {"schema_version": 1, "hosts": self._probe_history}
                )
        except Exception:  # noqa: BLE001 - telemetry must not affect tunnel work
            _LOGGER.exception("Could not persist VPS telemetry history")


    def _record_event(
        self,
        event_type: str,
        message: str,
        host: str | None = None,
        source_override: str | None = None,
        from_server: str | None = None,
        to_server: str | None = None,
        reason_code: str | None = None,
        duration_ms: float | None = None,
    ) -> None:
        """Append a structured event and schedule best-effort side effects."""
        warning_types = {
            "vps_unavailable",
            "tunnel_error",
            "manual_switch_failed",
            "manual_switch_rejected",
            "maintenance_rejected",
            "tunnel_restart_failed",
            "host_key_verification_required",
            "tunnel_outage",
            "outage",
            "backup_vps_degraded",
            "primary_vps_unavailable",
            "host_key_scan_failed",
            "host_key_update_failed",
        }
        critical_types = {
            "tunnel_error",
            "host_key_verification_required",
            "host_key_update_failed",
            "tunnel_outage",
            "outage",
        }
        failed = event_type.endswith(
            ("_failed", "_rejected", "_unavailable", "_error")
        ) or event_type in {
            "tunnel_outage",
            "outage",
            "backup_vps_degraded",
            "host_key_verification_required",
            "host_key_scan_failed",
        }
        source = source_override or (
            "manual"
            if event_type.startswith(("manual_", "maintenance_", "automatic_mode_"))
            else "automatic"
            if event_type.startswith(("vps_", "automatic_", "tunnel_", "backup_vps_"))
            or event_type in {"outage", "recovered", "primary_vps_unavailable"}
            else "system"
        )
        event: dict[str, Any] = {
            "event_id": uuid4().hex,
            "timestamp": datetime.now(UTC).isoformat(),
            "type": event_type[:64],
            "category": (
                "security"
                if "host_key" in event_type
                else "switch"
                if "switch" in event_type or "failover" in event_type
                else "redundancy"
                if event_type.startswith("backup_vps_")
                else "maintenance"
                if event_type.startswith("maintenance_")
                else "recovery"
                if "recovered" in event_type or event_type == "recovered"
                else "connectivity"
                if event_type.startswith(("vps_", "tunnel_"))
                or event_type in {"outage", "primary_vps_unavailable"}
                else "system"
            ),
            "severity": (
                "critical" if event_type in critical_types
                else "warning" if event_type in warning_types
                else "info"
            ),
            "source": source,
            "result": "failed" if failed else "success" if (
                "recovered" in event_type or "enabled" in event_type
                or "disabled" in event_type or "switched" in event_type
                or "restarted" in event_type or "updated" in event_type
            ) else "info",
            "message": (
                "SSH host key requires independent verification; "
                "no key was trusted automatically."
                if "host_key" in event_type.casefold()
                else message[:253]
            ),
        }
        if host:
            event["host"] = host[:253]
        if from_server:
            event["from_server"] = from_server[:253]
        if to_server:
            event["to_server"] = to_server[:253]
        if reason_code:
            event["reason_code"] = reason_code[:64]
        elif event_type in {"vps_unavailable", "tunnel_error"}:
            event["reason_code"] = event_type
        if (
            isinstance(duration_ms, (int, float))
            and not isinstance(duration_ms, bool)
            and duration_ms >= 0
        ):
            event["duration_ms"] = round(float(duration_ms), 1)

        incident_manager = getattr(self, "_incident_manager", None)
        if incident_manager is not None:
            incident_manager.apply(event)
        self._event_log = append_event_log(getattr(self, "_event_log", []), event)

        # Preserve the automation contract and publish structured metadata.
        self.hass.bus.async_fire(EVENT_JOURNAL, dict(event))
        if self.data is not None:
            self.async_set_updated_data(
                {**self.data, "event_log": list(self._event_log)}
            )

        create_task = getattr(self.hass, "async_create_task", None)
        if callable(create_task):
            create_task(self._async_save_event_log())
            create_task(self._async_publish_activity(dict(event)))

    async def _async_publish_activity(self, event: dict[str, Any]) -> None:
        """Write state transitions to Home Assistant Activity, best effort."""
        try:
            if not self.hass.services.has_service("logbook", "log"):
                return
            severity = str(event.get("severity", "info")).upper()
            await self.hass.services.async_call(
                "logbook", "log",
                {
                    "name": "ZverTelegram SOCKS5 VPS",
                    "message": f"[{severity}] {event.get('message', '')}",
                    "domain": DOMAIN,
                },
                blocking=False,
            )
        except Exception:  # noqa: BLE001 - Activity must never block tunnel control
            _LOGGER.debug(
                "Could not publish VPS event to Home Assistant Activity",
                exc_info=True,
            )

    async def _async_save_event_log(self) -> None:
        """Persist events and incident lifecycle without affecting tunnel work."""
        try:
            async with self._event_log_save_lock:
                await self._event_log_store.async_save(
                    {
                        "schema_version": 2,
                        "events": list(self._event_log),
                        "incidents": self._incident_manager.incidents,
                    }
                )
        except Exception:  # noqa: BLE001 - journal persistence must never break failover
            _LOGGER.exception("Could not persist VPS event journal")

    async def async_set_maintenance(self, host: str, enabled: bool) -> bool:
        """Toggle maintenance, moving an active tunnel before excluding its VPS."""
        if host not in self.servers:
            return False
        async with self._manual_switch_lock:
            async with self._operation_lock:
                if self._shutdown:
                    return False
                if self.is_in_maintenance(host) == enabled:
                    return True
                self._manual_switch_generation += 1
                generation = self._manual_switch_generation
                self._manual_switch_in_progress = True
            try:
                if enabled and host == self._active_host:
                    replacement_found = False
                    for candidate in self.servers:
                        if candidate == host or self.is_in_maintenance(candidate):
                            continue
                        probe = await self._probe_server(
                            candidate,
                            self.servers.index(candidate),
                            handle_host_key_mismatch=False,
                        )
                        async with self._operation_lock:
                            if (
                                self._shutdown
                                or generation != self._manual_switch_generation
                                or host != self._active_host
                            ):
                                return False
                            host_key_error = probe.get("_host_key_error")
                            if host_key_error:
                                await self._handle_host_key_mismatch(
                                    candidate, host_key_error
                                )
                            if probe.get("telegram"):
                                replacement_found = await self._switch_to(
                                    candidate, reason="maintenance"
                                )
                        if replacement_found:
                            break
                    if not replacement_found:
                        self._record_event(
                            "maintenance_rejected",
                            "Обслуживание не включено: нет доступного VPS для безопасного переноса туннеля.",
                            host,
                        )
                        return False
                async with self._operation_lock:
                    if self._shutdown or generation != self._manual_switch_generation:
                        return False
                    if enabled and host == self._active_host:
                        return False
                    if enabled:
                        self._maintenance_hosts.add(host)
                        if self._manual_server == host:
                            self._manual_server = None
                    else:
                        self._maintenance_hosts.discard(host)
                    await self._async_save_preferences()
                    self._record_event(
                        "maintenance_enabled" if enabled else "maintenance_disabled",
                        (
                            "VPS исключён из автоматического выбора и фоновых проверок."
                            if enabled
                            else "VPS возвращён в автоматический выбор и фоновые проверки."
                        ),
                        host,
                    )
            finally:
                async with self._operation_lock:
                    if generation == self._manual_switch_generation:
                        self._manual_switch_in_progress = False
        await self.async_request_refresh()
        return True

    async def _async_save_switch_history(self) -> None:
        """Persist switch counters and a bounded history without affecting failover."""
        store = getattr(self, "_switch_history_store", None)
        if store is None:
            return
        try:
            await store.async_save(
                {
                    "switch_count": self._switch_count,
                    "failover_count": self._failover_count,
                    "last_switch": self._last_switch,
                    "last_switch_reason": self._last_switch_reason,
                    "last_switch_from": self._last_switch_from,
                    "last_switch_to": self._last_switch_to,
                    "last_failover_reason": self._last_failover_reason,
                    "last_failover_from": self._last_failover_from,
                    "last_failover_to": self._last_failover_to,
                    "last_failover_at": self._last_failover_at,
                    "events": self._switch_history,
                }
            )
        except Exception:  # noqa: BLE001 - persistence must not break tunnel failover
            _LOGGER.exception("Could not persist VPS switch history")

    def has_pending_host_key(self, host: str) -> bool:
        """Return whether this VPS has an unconfirmed candidate host key."""
        return host in self._pending_host_keys

    def _host_key_notification_id(self, host: str) -> str:
        """Build a stable notification ID from the configured VPS position."""
        return f"host_key_{self.entry.entry_id}_{self.servers.index(host) + 1}"

    def _publish_host_key_pending(
        self,
        host: str,
        fingerprints: list[str],
        note: str | None = None,
        reason: str = "changed",
    ) -> None:
        """Show fingerprints and require an independent, explicit user check."""
        index = self.servers.index(host)
        role = "Основной VPS" if index == 0 else f"Резервный VPS №{index}"
        fingerprint_lines = "\n".join(f"- `{item}`" for item in fingerprints)
        prefix = f"{note}\n\n" if note else ""
        if reason == "unknown":
            finding = "SSH host key этого VPS ещё не сохранён в доверенном known_hosts."
        else:
            finding = "Для этого VPS обнаружено несовпадение с ранее сохранённым SSH host key."
        message = (
            f"{prefix}Для **{role} — `{host}`** {finding}\n\n"
            "Интеграция **не приняла ключ** и не меняла файл known_hosts. "
            "Подключение к этому VPS остаётся заблокированным.\n\n"
            "**Отпечатки, полученные через ssh-keyscan (сами по себе не являются доказательством подлинности):**\n"
            f"{fingerprint_lines}\n\n"
            "**Сверь их по независимому каналу** — через веб-консоль провайдера "
            "или консоль самого VPS, не через этот SSH-туннель. Выполни на VPS:\n\n"
            "```sh\n"
            'for f in /etc/ssh/ssh_host_*_key.pub; do [ -f "$f" ] && ssh-keygen -lf "$f"; done\n'
            "```\n\n"
            "Сравни fingerprint каждого типа ключа. Если отпечатки полностью совпадают, "
            f"нажми кнопку **«Подтвердить проверенный SSH-ключ: {host}»**. "
            "Перед записью интеграция повторно просканирует VPS и проверит, что отпечатки "
            "не изменились. Будет сохранена резервная копия только файла "
            f"`{KNOWN_HOSTS_FILE}`; known_hosts SSH add-on не затрагивается."
        )
        self._publish_notification(
            "host_key_verification_required",
            "Требуется проверка SSH-ключа VPS",
            message,
            self._host_key_notification_id(host),
            host=host,
            fingerprints=fingerprints,
            server_role=role,
            verification_reason=reason,
        )

    async def _handle_host_key_mismatch(self, host: str, detail: str | None) -> None:
        """Collect candidate fingerprints when OpenSSH refuses an untrusted key."""
        if (
            self._shutdown
            or host not in self.servers
            or not is_host_key_verification_error(detail)
        ):
            return
        reason = "changed" if is_host_key_changed_error(detail) else "unknown"
        try:
            keys, fingerprints = await self.hass.async_add_executor_job(
                scan_host_keys, host, self.ssh_port
            )
        except HostKeyScanError as err:
            self._pending_host_keys.pop(host, None)
            self._publish_notification(
                "host_key_scan_failed",
                "Не удалось получить SSH fingerprint",
                f"Для VPS `{host}` не удалось получить candidate host keys. "
                "Доверенный known_hosts не изменён. "
                f"Причина: `{err}`. Проверь доступность SSH-порта.",
                self._host_key_notification_id(host),
                host=host,
                scan_error=str(err),
                verification_reason=reason,
            )
            return

        previous = self._pending_host_keys.get(host)
        self._pending_host_keys[host] = {
            "keys": keys,
            "fingerprints": fingerprints,
            "reason": reason,
        }
        if (
            previous
            and previous.get("fingerprints") == fingerprints
            and previous.get("reason", "changed") == reason
        ):
            return
        self._publish_host_key_pending(host, fingerprints, reason=reason)

    async def _wait_for_listener(
        self,
        process: asyncio.subprocess.Process,
        bind_host: str,
        port: int,
        timeout: float = 10.0,
    ) -> tuple[bool, str | None]:
        """Wait until this SSH process has successfully opened its SOCKS listener."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.returncode is not None:
                await process.wait()
                message = await self._forward_stderr_text(process)
                return (
                    False,
                    message[-800:] or "SSH process exited before opening SOCKS",
                )
            try:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(bind_host, port), timeout=0.4
                )
                writer.close()
                await writer.wait_closed()
                return True, None
            except (OSError, TimeoutError):
                await asyncio.sleep(0.15)
        return False, "Timed out waiting for the local SOCKS5 listener"

    async def _stop_process(
        self, process: asyncio.subprocess.Process | None
    ) -> None:
        """Stop a managed SSH child and finish cleanup before propagating cancellation."""
        if process is None:
            return

        # Shield the whole cleanup operation, not just Process.wait(). If the
        # caller (for example a coordinator refresh during HA shutdown) is
        # cancelled, the SSH child must still be reaped and its stderr task
        # collected before cancellation escapes this method.
        cleanup_task = asyncio.create_task(self._stop_process_impl(process))
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            # Repeated cancellation requests must not interrupt the cleanup task.
            while not cleanup_task.done():
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    _LOGGER.exception(
                        "SSH process cleanup failed while propagating cancellation "
                        "for PID %s",
                        process.pid,
                    )
                    break
            if cleanup_task.done() and not cleanup_task.cancelled():
                try:
                    cleanup_task.result()
                except Exception:
                    _LOGGER.exception(
                        "SSH process cleanup failed while propagating cancellation "
                        "for PID %s",
                        process.pid,
                    )
            raise

    async def _stop_process_impl(
        self, process: asyncio.subprocess.Process
    ) -> None:
        """Perform the actual termination and stream cleanup for one SSH child."""
        key = id(process)
        has_stderr_reader = key in self._forward_stderr_tasks
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout=4)
        except TimeoutError:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
        if has_stderr_reader:
            task = self._forward_stderr_tasks.get(key)
            if task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=3)
                except TimeoutError:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self._forward_stderr_tasks.pop(key, None)
            self._forward_stderr_buffers.pop(key, None)
        else:
            await process.communicate()

    async def _telegram_probe(self, host: str, port: int) -> tuple[bool, str]:
        """Run the blocking SOCKS5/TLS probe outside the event loop."""
        return await self.hass.async_add_executor_job(
            probe._probe_telegram_via_socks, host, port
        )

    async def _probe_telegram_with_retry(
        self,
        proxy_host: str,
        proxy_port: int,
        process: asyncio.subprocess.Process | None = None,
    ) -> tuple[bool, str]:
        """Share transient-startup retry behavior with temporary VPS probes."""
        return await ServerProbe(self)._probe_telegram_with_retry(
            proxy_host, proxy_port, process
        )

    async def _probe_server(
        self,
        host: str,
        index: int,
        *,
        known_hosts_file: str | None = None,
        handle_host_key_mismatch: bool = True,
    ) -> dict[str, Any]:
        """Delegate read-only VPS checks to the isolated temporary probe service."""
        return await ServerProbe(self).async_probe(
            host,
            index,
            known_hosts_file=known_hosts_file,
            handle_host_key_mismatch=handle_host_key_mismatch,
        )

    async def _check_active(self, host: str, index: int) -> dict[str, Any]:
        """Check the persistent tunnel without disturbing its SOCKS listener."""
        started_at = time.perf_counter()
        label = "Основной" if index == 0 else f"Резервный №{index}"
        process_alive = (
            self._active_process is not None
            and self._active_process.returncode is None
        )
        result: dict[str, Any] = {
            "host": host,
            "label": label,
            "priority": index + 1,
            "ssh": process_alive,
            "telegram": False,
            "state": "ssh_unreachable",
            "detail": None,
            "error_code": None,
            "suggestion": None,
            "technical_detail": None,
            "telegram_probe_duration_ms": None,
            "check_duration_ms": None,
        }
        if not process_alive:
            diagnostic = {
                "code": "ssh_process_stopped",
                "message": "Управляемый SSH-процесс туннеля остановился.",
                "suggestion": "Проверь журнал Home Assistant и техническую ошибку SSH. Интеграция попробует восстановить соединение автоматически.",
                "technical_detail": "Managed SSH tunnel process is not running",
            }
            result.update(
                state=diagnostic["code"],
                detail=diagnostic["message"],
                error_code=diagnostic["code"],
                suggestion=diagnostic["suggestion"],
                technical_detail=diagnostic["technical_detail"],
            )
            result["check_duration_ms"] = round(
                (time.perf_counter() - started_at) * 1000, 1
            )
            return result

        # Do not mistake an unrelated listener on the fixed port for our SSH tunnel.
        owns_listener = await self.hass.async_add_executor_job(
            process_owns_listener,
            self._active_process.pid,
            self.socks_host,
            self.socks_port,
        )
        if not owns_listener:
            owners = await self.hass.async_add_executor_job(
                find_listener_processes, self.socks_host, self.socks_port
            )
            if owners:
                owner_text = ", ".join(
                    f"PID {item['pid']} ({item['command']})" for item in owners
                )
                diagnostic = diagnose_ssh_error(
                    f"SOCKS endpoint {self.socks_host}:{self.socks_port} "
                    f"is already in use; active SSH PID {self._active_process.pid} "
                    f"does not own it; listener: {owner_text}"
                )
            else:
                diagnostic = diagnose_telegram_error(
                    "Local SOCKS5 listener connection refused: "
                    f"SSH PID {self._active_process.pid} does not own the expected listener"
                )
            result.update(
                state=diagnostic["code"],
                detail=diagnostic["message"],
                error_code=diagnostic["code"],
                suggestion=diagnostic["suggestion"],
                technical_detail=diagnostic["technical_detail"],
            )
            result["check_duration_ms"] = round(
                (time.perf_counter() - started_at) * 1000, 1
            )
            return result

        probe_started = time.perf_counter()
        try:
            telegram_ok, detail = await self._probe_telegram_with_retry(
                self.socks_host, self.socks_port, self._active_process
            )
        except Exception as err:  # noqa: BLE001 - report unexpected probe failures
            _LOGGER.exception("Unexpected error while checking active VPS %s", host)
            diagnostic = diagnose_internal_error(
                "active_probe", f"{type(err).__name__}: {err}"
            )
            result.update(
                state=diagnostic["code"],
                detail=diagnostic["message"],
                error_code=diagnostic["code"],
                suggestion=diagnostic["suggestion"],
                technical_detail=diagnostic["technical_detail"],
            )
            result["check_duration_ms"] = round(
                (time.perf_counter() - started_at) * 1000, 1
            )
            return result
        result["telegram_probe_duration_ms"] = round(
            (time.perf_counter() - probe_started) * 1000, 1
        )
        result["check_duration_ms"] = round(
            (time.perf_counter() - started_at) * 1000, 1
        )
        result["telegram"] = telegram_ok
        result["state"] = (
            "telegram_available" if telegram_ok else "telegram_unreachable"
        )
        if telegram_ok:
            result["detail"] = detail
        else:
            diagnostic = diagnose_telegram_error(detail)
            result.update(
                state=diagnostic["code"],
                detail=diagnostic["message"],
                error_code=diagnostic["code"],
                suggestion=diagnostic["suggestion"],
                technical_detail=diagnostic["technical_detail"],
            )
        return result

    async def _start_active(self, host: str) -> bool:
        """Start, record and verify the fixed SOCKS endpoint used by clients."""
        if self._shutdown:
            return False

        process: asyncio.subprocess.Process | None = None
        try:
            # Also recover a persisted orphan if an earlier attempt lost its handle.
            if self._active_process is None and not await self._recover_stale_active_process():
                raise OSError(
                    "A previous managed SSH process could not be stopped safely; "
                    "refusing to start a second tunnel"
                )
            # Process ownership and crash recovery depend on /proc. Verify
            # that it is readable before spawning SSH, so a failed identity
            # lookup cannot leave an unrecorded child behind.
            own_identity = await self.hass.async_add_executor_job(
                read_process_identity, os.getpid()
            )
            if own_identity is None:
                raise RuntimeError(
                    "Linux /proc process identity is unavailable; refusing to "
                    "start an SSH tunnel that cannot be safely tracked"
                )

            await self.hass.async_add_executor_job(
                _assert_local_port_free, self.socks_host, self.socks_port
            )
            process = await self._start_forward(
                host, self.socks_host, self.socks_port
            )
            identity = None
            # Allow a short exec/procfs visibility race after process creation.
            for _attempt in range(5):
                identity = await self.hass.async_add_executor_job(
                    read_process_identity, process.pid
                )
                if identity is not None:
                    break
                await asyncio.sleep(0.05)
            if identity is None:
                raise RuntimeError(
                    "Could not verify the identity of the newly started SSH process"
                )
            await self._active_process_store.async_save(
                {
                    "pid": process.pid,
                    "start_time": identity["start_time"],
                    "host": host,
                    "username": self.username,
                    "bind_host": self.socks_host,
                    "port": self.socks_port,
                    "argv": identity["argv"],
                }
            )

            ready, error = await self._wait_for_listener(
                process, self.socks_host, self.socks_port
            )
            if not ready:
                await self._handle_host_key_mismatch(host, error)
                self._set_last_error(
                    diagnose_ssh_error(error or "SSH SOCKS forwarding failed")
                )
                return False

            owns_listener = await self.hass.async_add_executor_job(
                process_owns_listener,
                process.pid,
                self.socks_host,
                self.socks_port,
            )
            if not owns_listener:
                owners = await self.hass.async_add_executor_job(
                    find_listener_processes, self.socks_host, self.socks_port
                )
                if owners:
                    owner_text = ", ".join(
                        f"PID {item['pid']} ({item['command']})" for item in owners
                    )
                    diagnostic = diagnose_ssh_error(
                        f"SOCKS endpoint {self.socks_host}:{self.socks_port} "
                        f"is already in use; active SSH PID {process.pid} "
                        f"does not own it; listener: {owner_text}"
                    )
                else:
                    diagnostic = diagnose_telegram_error(
                        "Local SOCKS5 listener connection refused: "
                        f"SSH PID {process.pid} does not own the expected listener"
                    )
                self._set_last_error(diagnostic)
                return False

            telegram_ok, detail = await self._probe_telegram_with_retry(
                self.socks_host, self.socks_port, process
            )
            if not telegram_ok:
                diagnostic = diagnose_telegram_error(detail)
                ssh_stderr = await self._forward_stderr_text(process)
                if ssh_stderr:
                    diagnostic["technical_detail"] = (
                        f"{diagnostic['technical_detail']}\\nSSH client: {ssh_stderr}"
                    )
                self._set_last_error(diagnostic)
                return False

            self._active_process = process
            self._active_host = host
            self._clear_last_error()
            _LOGGER.info(
                "SSH SOCKS5 tunnel active on %s:%s via VPS %s (PID %s)",
                self.socks_host,
                self.socks_port,
                host,
                process.pid,
            )
            return True

        except asyncio.CancelledError:
            # The finally block terminates this uncommitted child and clears its record.
            raise
        except (OSError, subprocess.SubprocessError) as err:
            await self._handle_host_key_mismatch(host, f"{type(err).__name__}: {err}")
            diagnostic = diagnose_ssh_error(f"{type(err).__name__}: {err}")
            self._set_last_error(diagnostic)
            _LOGGER.error(
                "Could not start the fixed SOCKS5 endpoint %s:%s via VPS %s: %s (%s)",
                self.socks_host,
                self.socks_port,
                host,
                diagnostic["message"],
                diagnostic["technical_detail"],
            )
            return False
        except Exception as err:  # noqa: BLE001 - prevent silent startup probe failures
            _LOGGER.exception("Unexpected error while starting tunnel via VPS %s", host)
            diagnostic = diagnose_internal_error(
                "active_probe", f"{type(err).__name__}: {err}"
            )
            self._set_last_error(diagnostic)
            return False
        finally:
            if process is not None and process is not self._active_process:
                try:
                    await self._stop_process(process)
                except asyncio.CancelledError:
                    # Keep persisted identity so the next startup can recover it.
                    raise
                except Exception:
                    _LOGGER.exception(
                        "Could not clean up uncommitted SSH process PID %s",
                        process.pid,
                    )
                if process.returncode is not None:
                    try:
                        await self._active_process_store.async_remove()
                    except Exception:
                        _LOGGER.exception(
                            "Could not remove metadata for stopped SSH process PID %s",
                            process.pid,
                        )

    async def _stop_active(self) -> bool:
        """Stop our SSH child, retaining live handles and recovery metadata on failure."""
        process = self._active_process
        if process is None:
            self._active_host = None
            return True

        try:
            await self._stop_process(process)
        except asyncio.CancelledError:
            # Keep the process handle and persisted identity for safe recovery.
            raise
        except Exception as err:
            if process.returncode is None:
                _LOGGER.exception(
                    "Could not stop managed SSH tunnel process PID %s",
                    process.pid,
                )
                self._set_last_error(
                    diagnose_internal_error(
                        "active_probe",
                        f"Could not safely stop managed SSH process PID {process.pid}: {err}",
                    )
                )
                # Do not forget a process that may still own the fixed endpoint.
                return False
            _LOGGER.warning(
                "SSH process PID %s exited, but post-exit cleanup reported: %s",
                process.pid,
                err,
            )

        if process.returncode is None:
            detail = (
                f"Managed SSH process PID {process.pid} did not confirm exit; "
                "its listener may still be active"
            )
            _LOGGER.error("%s", detail)
            self._set_last_error(diagnose_internal_error("active_probe", detail))
            return False

        self._active_process = None
        self._active_host = None
        # The child is confirmed stopped, so its recovery record is no longer needed.
        try:
            await self._active_process_store.async_remove()
        except Exception:
            _LOGGER.exception("Could not remove stopped SSH process metadata")
        return True

    async def _switch_to(
        self,
        host: str,
        reason: str = "automatic",
        failure_reason: str | None = None,
    ) -> bool:
        """Switch the persistent endpoint, restoring the previous VPS on failure."""
        previous_host = self._active_host
        if reason != "manual" and self._start_retry_remaining(host) > 0:
            _LOGGER.debug(
                "Skipping automatic start of VPS %s during its retry cooldown", host
            )
            return False
        if (
            previous_host == host
            and self._active_process
            and self._active_process.returncode is None
        ):
            return True
        self._set_switch_state("connecting", host)
        if not await self._stop_active():
            detail = (
                f"Не удалось безопасно остановить прежний SSH-процесс VPS "
                f"{previous_host or 'неизвестен'}; переключение на {host} отменено. "
                "Существующий процесс оставлен под контролем интеграции."
            )
            self._set_switch_state("error", host, detail)
            if reason == "manual":
                error_info = self._last_error_info or {}
                self._publish_notification(
                    "manual_switch_failed",
                    "Не удалось безопасно остановить текущий туннель",
                    f"{detail}\n\n"
                    f"Причина: {error_info.get('message', 'Не удалось завершить SSH-процесс.')}\n\n"
                    f"Техническая причина: {error_info.get('technical_detail', 'нет данных')}",
                    f"manual_switch_{self.entry.entry_id}",
                    target_server=host,
                    previous_server=previous_host,
                    previous_server_restored=bool(
                        self._active_host == previous_host
                        and self._active_process is not None
                        and self._active_process.returncode is None
                    ),
                )
            return False
        if await self._start_active(host):
            self._clear_start_failure(host)
            if previous_host is not None and previous_host != host:
                switched_at = datetime.now(UTC).isoformat()
                self._switch_count += 1
                if (
                    reason in {"automatic", "automatic_failover", "active_start_failed"}
                    and self.servers
                    and host != self.servers[0]
                ):
                    self._failover_count += 1
                self._last_switch = switched_at
                self._last_switch_reason = reason
                self._last_switch_from = previous_host
                self._last_switch_to = host
                if reason in {"automatic", "automatic_failover", "active_start_failed"}:
                    self._last_failover_at = switched_at
                    self._last_failover_from = previous_host
                    self._last_failover_to = host
                    self._last_failover_reason = failure_reason or reason
                self._switch_history = append_switch_event(
                    getattr(self, "_switch_history", []),
                    {
                        "timestamp": switched_at,
                        "from_server": previous_host,
                        "to_server": host,
                        "reason": reason,
                        "failure_reason": failure_reason or "",
                    },
                )
                await self._async_save_switch_history()
            self._consecutive_failures = 0
            self._primary_healthy_since = None
            self._set_switch_state("idle")
            _LOGGER.warning("Active Telegram tunnel switched to VPS %s", host)
            if previous_host is not None and previous_host != host:
                reason_labels = {
                    "manual": "ручное переключение",
                    "manual_preference": "выбранный пользователем приоритет",
                    "primary_recovered": "основной VPS восстановился",
                    "active_recovery": "восстановление активного VPS",
                    "active_start_failed": "ошибка запуска активного туннеля",
                    "automatic_failover": "активный VPS недоступен",
                    "automatic": "автоматический выбор",
                    "maintenance": "перевод другого VPS в обслуживание",
                }
                self._publish_notification(
                    "vps_switched",
                    "Переключение VPS",
                    f"Туннель переключён с {previous_host} на {host}. "
                    f"Причина: {reason_labels.get(reason, reason)}."
                    + (
                        f" Код причины: {failure_reason}."
                        if failure_reason
                        else ""
                    ),
                    f"switch_{self.entry.entry_id}",
                    active_server=host,
                    previous_server=previous_host,
                    switch_reason=reason,
                    failure_reason=failure_reason,
                )
            persistent_notification.async_dismiss(
                self.hass,
                f"{DOMAIN}_manual_switch_{self.entry.entry_id}",
            )
            return True
        self._record_start_failure(host)
        local_port_conflict = bool(
            self._last_error_info
            and self._last_error_info.get("code") == "socks_port_in_use"
        )
        if (
            previous_host is not None
            and previous_host != host
            and not local_port_conflict
        ):
            self._set_switch_state("restoring", previous_host, f"Не удалось подключиться к {host}")
            _LOGGER.error(
                "Could not activate VPS %s; trying to restore %s",
                host,
                previous_host,
            )
            restored = await self._start_active(previous_host)
            if restored:
                self._clear_start_failure(previous_host)
            else:
                self._record_start_failure(previous_host)
            detail = (
                f"Не удалось переключиться на {host}; восстановлен прежний VPS {previous_host}."
                if restored
                else f"Не удалось переключиться на {host} и восстановить прежний VPS {previous_host}."
            )
        else:
            # When restarting the already-selected VPS, a second attempt against
            # the same host is not a restoration. It only delays failover to a
            # healthy alternative and can duplicate expensive SSH handshakes.
            detail = f"Не удалось подключиться к VPS {host}; активный туннель отсутствует."
        self._set_switch_state("error", host, detail)
        if reason == "manual":
            error_info = self._last_error_info or {}
            self._publish_notification(
                "manual_switch_failed",
                "Не удалось переключить активный туннель",
                f"Целевой VPS: `{host}`.\n\n"
                f"{detail}\n\n"
                f"Причина: {error_info.get('message', 'Не удалось запустить SOCKS5-туннель.')}\n\n"
                f"Что проверить: {error_info.get('suggestion', 'Проверь журнал Home Assistant.')}\n\n"
                f"Техническая причина: `{error_info.get('technical_detail', 'нет данных')}`",
                f"manual_switch_{self.entry.entry_id}",
                target_server=host,
                error_code=error_info.get("code"),
                suggestion=error_info.get("suggestion"),
                previous_server=previous_host,
                previous_server_restored=bool(previous_host and self._active_host == previous_host),
            )
        return False

    def _publish_notification(
        self,
        event_type: str,
        title: str,
        message: str,
        notification_id: str,
        **extra: Any,
    ) -> None:
        """Create/update one persistent HA notification and fire an automation event."""
        try:
            persistent_notification.async_create(
                self.hass,
                message,
                title=title,
                notification_id=f"{DOMAIN}_{notification_id}",
            )
        except Exception as err:  # noqa: BLE001 - notifications must not break tunnel checks
            _LOGGER.warning("Could not create persistent tunnel notification: %s", err)
        manual_event = (
            event_type.startswith(("manual_", "maintenance_"))
            or event_type in {
                "tunnel_restarted",
                "tunnel_restart_failed",
                "host_key_updated",
                "host_key_update_failed",
            }
            or extra.get("switch_reason") in {"manual", "manual_preference"}
        )
        self._record_event(
            event_type,
            f"{title}: {message}",
            extra.get("host")
            or extra.get("target_server")
            or extra.get("active_server")
            or extra.get("previous_server"),
            source_override="manual" if manual_event else None,
            from_server=extra.get("previous_server"),
            to_server=extra.get("active_server") or extra.get("target_server"),
            reason_code=extra.get("failure_reason") or extra.get("switch_reason"),
            duration_ms=(
                float(extra["recovery_duration_seconds"]) * 1000
                if isinstance(extra.get("recovery_duration_seconds"), (int, float))
                and not isinstance(extra.get("recovery_duration_seconds"), bool)
                and extra["recovery_duration_seconds"] >= 0
                else None
            ),
        )
        self.hass.bus.async_fire(
            f"{DOMAIN}_notification",
            {
                "type": event_type,
                "title": title,
                "message": message,
                "entry_id": self.entry.entry_id,
                "active_server": self._active_host,
                **extra,
            },
        )

    async def _update_outage_notification(self, telegram_available: bool) -> None:
        """Track recovery duration and maintain one current outage notification."""
        was_unavailable = self._outage_tracker.unavailable_since is not None
        event = self._outage_tracker.update(telegram_available, time.monotonic())
        outage_id = f"{DOMAIN}_outage_{self.entry.entry_id}"
        recovered_id = f"{DOMAIN}_recovered_{self.entry.entry_id}"
        if telegram_available:
            persistent_notification.async_dismiss(self.hass, outage_id)
            if was_unavailable:
                self._last_recovery_at = datetime.now(UTC).isoformat()
                self._last_recovery_duration_seconds = (
                    self._outage_tracker.last_outage_duration_seconds
                )
        elif not was_unavailable:
            persistent_notification.async_dismiss(self.hass, recovered_id)
        if event == "outage":
            persistent_notification.async_dismiss(self.hass, recovered_id)
            reason = self._last_error or "Причина пока не определена."
            suggestion = (
                self._last_error_info.get("suggestion", "Проверь настройки VPS.")
                if self._last_error_info
                else "Проверь состояние VPS и журнал Home Assistant."
            )
            message = (
                "Telegram API через SOCKS5 недоступен более 10 минут.\n\n"
                f"Активный VPS: {self._active_host or 'не выбран'}.\n"
                f"Причина: {reason}\n"
                f"Что проверить: {suggestion}"
            )
            self._publish_notification(
                "outage",
                "Туннель Telegram недоступен",
                message,
                f"outage_{self.entry.entry_id}",
            )
        elif event == "recovered":
            duration = self._last_recovery_duration_seconds
            duration_text = (
                f"Длительность перерыва: {duration:.1f} с.\n"
                if duration is not None
                else ""
            )
            message = (
                "Доступ к Telegram API через SOCKS5 восстановлен.\n"
                f"Активный VPS: {self._active_host or 'не выбран'}.\n"
                f"{duration_text}"
            )
            self._publish_notification(
                "recovered",
                "Туннель Telegram восстановлен",
                message,
                f"recovered_{self.entry.entry_id}",
                recovery_duration_seconds=duration,
            )

    def _update_backup_health_notification(
        self, statuses: list[dict[str, Any]]
    ) -> None:
        """Notify when a non-active VPS fails two consecutive end-to-end checks."""
        monitor = getattr(self, "_backup_health_monitor", None)
        if monitor is None:
            return
        previous = set(monitor.degraded_hosts)
        availability = {
            str(item["host"]): bool(item.get("telegram"))
            for item in statuses
            if item.get("host")
        }
        monitored_servers = [
            host for host in self.servers if host not in self._maintenance_hosts
        ]
        degraded_hosts = monitor.update(
            monitored_servers, self._active_host, availability
        )
        degraded_id = f"{DOMAIN}_backup_degraded_{self.entry.entry_id}"
        recovered_id = f"{DOMAIN}_backup_recovered_{self.entry.entry_id}"
        if not getattr(self, "_backup_notification_initialized", False):
            self._backup_notification_initialized = True
            if not degraded_hosts:
                # A persistent alert may outlive a Home Assistant restart. Clear
                # it after the first healthy startup probe, before tracking anew.
                persistent_notification.async_dismiss(self.hass, degraded_id)
        if degraded_hosts == previous:
            return
        if degraded_hosts:
            persistent_notification.async_dismiss(self.hass, recovered_id)
            details = []
            for item in statuses:
                if item.get("host") not in degraded_hosts:
                    continue
                detail = item.get("detail") or item.get("state") or "Нет данных"
                suggestion = item.get("suggestion") or "Проверь журнал Home Assistant."
                details.append(
                    f"- {item['host']}: {detail}\n  Что проверить: {suggestion}"
                )
            self._publish_notification(
                "backup_vps_degraded",
                "Снижена отказоустойчивость Telegram-туннеля",
                "Один или несколько неактивных VPS не проходят две последовательные "
                "проверки Telegram через SOCKS5. Активный туннель контролируется "
                "отдельно.\n\n"
                + "\n\n".join(details),
                f"backup_degraded_{self.entry.entry_id}",
                unavailable_servers=[
                    host for host in self.servers if host in degraded_hosts
                ],
            )
            return

        persistent_notification.async_dismiss(self.hass, degraded_id)
        if previous:
            recovered_servers = [
                host
                for host in self.servers
                if host in previous and availability.get(host, False)
            ]
            if recovered_servers:
                self._publish_notification(
                    "backup_vps_recovered",
                    "Доступность резервных VPS восстановлена",
                    "Ранее недоступные неактивные VPS снова проходят проверку "
                    "Telegram через SOCKS5.\n\n"
                    + "\n".join(f"- {host}" for host in recovered_servers),
                    f"backup_recovered_{self.entry.entry_id}",
                    recovered_servers=recovered_servers,
                )

    async def async_confirm_host_key(self, host: str) -> bool:
        """Install a user-verified host key, back up known_hosts, and retry the VPS."""
        if host not in self.servers:
            return False

        should_refresh = False
        recovered = False
        async with self._operation_lock:
            if self._shutdown:
                return False
            pending = self._pending_host_keys.get(host)
            if pending is None:
                _LOGGER.warning(
                    "Host-key confirmation ignored for %s: no candidate is pending",
                    host,
                )
                return False

            should_refresh = True
            try:
                fresh_keys, fresh_fingerprints = await self.hass.async_add_executor_job(
                    scan_host_keys, host, self.ssh_port
                )
            except HostKeyScanError as err:
                self._pending_host_keys.pop(host, None)
                self._publish_notification(
                    "host_key_scan_failed",
                    "Не удалось повторно проверить SSH fingerprint",
                    f"Перед подтверждением ключ VPS `{host}` не удалось повторно "
                    f"просканировать. Ничего не изменено. Причина: `{err}`. "
                    "Проверь доступность SSH-порта и дождись новой проверки.",
                    self._host_key_notification_id(host),
                    host=host,
                    scan_error=str(err),
                )
            else:
                if sorted(fresh_fingerprints) != sorted(pending["fingerprints"]):
                    verification_reason = pending.get("reason", "changed")
                    self._pending_host_keys[host] = {
                        "keys": fresh_keys,
                        "fingerprints": fresh_fingerprints,
                        "reason": verification_reason,
                    }
                    self._publish_host_key_pending(
                        host,
                        fresh_fingerprints,
                        note=(
                            "Отпечатки изменились после показа уведомления. "
                            "Старое подтверждение отменено; проверь новые значения."
                        ),
                        reason=verification_reason,
                    )
                else:
                    try:
                        backup_path = await self.hass.async_add_executor_job(
                            replace_host_keys,
                            self.known_hosts,
                            host,
                            self.ssh_port,
                            fresh_keys,
                        )
                    except (HostKeyUpdateError, OSError) as err:
                        self._publish_notification(
                            "host_key_update_failed",
                            "Не удалось обновить SSH known_hosts",
                            f"Новый ключ VPS `{host}` подтверждён повторным сканированием, "
                            f"но безопасно обновить файл не удалось: `{err}`. "
                            "Исходный known_hosts не заменён.",
                            self._host_key_notification_id(host),
                            host=host,
                            update_error=str(err),
                        )
                    else:
                        self._pending_host_keys.pop(host, None)
                        notification_id = self._host_key_notification_id(host)
                        persistent_notification.async_dismiss(
                            self.hass, f"{DOMAIN}_{notification_id}"
                        )
                        backup_message = (
                            f"Резервная копия: `{backup_path}`."
                            if backup_path
                            else "Предыдущий файл отсутствовал; резервная копия не требовалась."
                        )
                        self._publish_notification(
                            "host_key_updated",
                            "SSH-ключ VPS подтверждён и сохранён",
                            f"Для VPS `{host}` подтверждённый ключ записан только в "
                            f"`{self.known_hosts}`. {backup_message} "
                            "Интеграция повторно проверяет SSH и доступность Telegram.",
                            f"host_key_updated_{self.entry.entry_id}_{self.servers.index(host) + 1}",
                            host=host,
                            backup_path=backup_path,
                            fingerprints=fresh_fingerprints,
                        )
                        if self._active_host == host:
                            stopped = await self._stop_active()
                            recovered = (
                                await self._start_active(host) if stopped else False
                            )
                        else:
                            probe = await self._probe_server(
                                host, self.servers.index(host)
                            )
                            recovered = bool(probe.get("telegram"))

        if should_refresh and not self._shutdown:
            await self.async_request_refresh()
        return recovered

    def _publish_manual_diagnostics(self, **updates: Any) -> None:
        """Publish manual diagnostic progress and results to Home Assistant."""
        self._manual_diagnostics = {**self._manual_diagnostics, **updates}
        if self.data is not None:
            self.async_set_updated_data(
                {**self.data, "diagnostics": dict(self._manual_diagnostics)}
            )

    async def async_run_diagnostics(self) -> list[dict[str, Any]]:
        """Probe every configured VPS without locking persistent tunnel operations."""
        async with self._manual_diagnostics_lock:
            if self._shutdown:
                return []

            started = time.perf_counter()
            servers = list(self.servers)
            results: list[dict[str, Any]] = []
            self._publish_manual_diagnostics(
                state="running",
                summary="Проверка VPS выполняется.",
                started_at=datetime.now().astimezone().isoformat(),
                last_checked=None,
                duration_ms=None,
                completed=0,
                total=len(servers),
                current_host=servers[0] if servers else None,
                servers=[],
            )
            try:
                await self._prepare_known_hosts()
                # StrictHostKeyChecking=yes keeps every probe read-only. A private
                # snapshot still avoids races with persistent SSH and key confirmation.
                with tempfile.TemporaryDirectory(
                    prefix="zvertelegram-diagnostics-"
                ) as temp_dir:
                    diagnostic_known_hosts = str(Path(temp_dir) / "known_hosts")
                    await self.hass.async_add_executor_job(
                        shutil.copyfile, self.known_hosts, diagnostic_known_hosts
                    )
                    await self.hass.async_add_executor_job(
                        os.chmod, diagnostic_known_hosts, 0o600
                    )
                    for index, host in enumerate(servers):
                        if self._shutdown:
                            self._publish_manual_diagnostics(
                                state="cancelled",
                                summary="Проверка остановлена при выгрузке интеграции.",
                                current_host=None,
                                servers=list(results),
                            )
                            break
                        self._publish_manual_diagnostics(
                            current_host=host,
                            completed=index,
                        )
                        # Diagnostics owns only its temporary SSH child and
                        # isolated known_hosts copy; regular refresh handles key
                        # mismatch approval state without racing this operation.
                        result = await self._probe_server(
                            host,
                            index,
                            known_hosts_file=diagnostic_known_hosts,
                            handle_host_key_mismatch=False,
                        )
                        results.append(result)
                        self._publish_manual_diagnostics(
                            completed=index + 1,
                            current_host=(
                                servers[index + 1]
                                if index + 1 < len(servers)
                                else None
                            ),
                            servers=list(results),
                        )
                        _LOGGER.info(
                            "On-demand diagnostic VPS %s (%s): state=%s ssh=%s telegram=%s",
                            index + 1,
                            host,
                            result.get("state"),
                            result.get("ssh"),
                            result.get("telegram"),
                        )
            except asyncio.CancelledError:
                self._publish_manual_diagnostics(
                    state="cancelled",
                    summary="Проверка отменена.",
                    current_host=None,
                    servers=list(results),
                )
                raise
            except Exception as err:  # noqa: BLE001 - expose unexpected probe failures
                _LOGGER.exception("Manual VPS diagnostics failed")
                diagnostic = diagnose_internal_error(
                    "manual_diagnostics", f"{type(err).__name__}: {err}"
                )
                for index in range(len(results), len(servers)):
                    host = servers[index]
                    results.append(
                        {
                            "host": host,
                            "label": "Основной" if index == 0 else f"Резервный №{index}",
                            "priority": index + 1,
                            "ssh": False,
                            "telegram": False,
                            "state": diagnostic["code"],
                            "detail": diagnostic["message"],
                            "error_code": diagnostic["code"],
                            "suggestion": diagnostic["suggestion"],
                            "technical_detail": diagnostic["technical_detail"],
                        }
                    )
                self._publish_manual_diagnostics(servers=list(results))
            finally:
                duration_ms = round((time.perf_counter() - started) * 1000, 1)
                current_state = self._manual_diagnostics.get("state")
                if current_state == "running":
                    available = sum(bool(item.get("telegram")) for item in results)
                    if results and available == len(servers):
                        state = "success"
                        summary = f"Все VPS доступны ({available}/{len(servers)})."
                    elif available:
                        state = "partial"
                        summary = f"Доступны не все VPS ({available}/{len(servers)})."
                    else:
                        state = "failed"
                        summary = f"Нет доступных VPS (0/{len(servers)})."
                    self._publish_manual_diagnostics(
                        state=state,
                        summary=summary,
                    )
                self._publish_manual_diagnostics(
                    last_checked=datetime.now().astimezone().isoformat(),
                    duration_ms=duration_ms,
                    completed=len(results),
                    total=len(servers),
                    current_host=None,
                    servers=list(results),
                )
            return results


    async def async_switch_to(self, host: str) -> bool:
        """Manually switch to a configured VPS after checking it end to end."""
        if host not in self.servers:
            _LOGGER.warning("Manual VPS switch rejected: %s is not configured", host)
            return False
        if self.is_in_maintenance(host):
            _LOGGER.warning("Manual VPS switch rejected: %s is in maintenance", host)
            self._record_event(
                "manual_switch_rejected",
                "Ручное переключение отклонено: VPS находится в режиме обслуживания.",
                host,
            )
            return False

        async with self._manual_switch_lock:
            async with self._operation_lock:
                if self._shutdown or host not in self.servers:
                    return False
                if self.is_in_maintenance(host):
                    return False
                self._manual_switch_generation += 1
                manual_switch_generation = self._manual_switch_generation
                # Remember the user's choice even if the VPS is temporarily
                # unreachable. The selector must not silently jump back to Auto.
                self._manual_server = host
                await self._async_save_preferences()
                if (
                    host == self._active_host
                    and self._active_process is not None
                    and self._active_process.returncode is None
                ):
                    switched = True
                    self._set_switch_state("idle")
                    needs_probe = False
                    probe_index = self.servers.index(host)
                else:
                    self._set_switch_state("checking", host)
                    switched = False
                    needs_probe = True
                    probe_index = self.servers.index(host)
                    self._manual_switch_in_progress = True

            if needs_probe:
                try:
                    # The temporary SSH child is independent of the persistent
                    # tunnel. Do not hold the operation lock during network waits.
                    probe = await self._probe_server(
                        host,
                        probe_index,
                        handle_host_key_mismatch=False,
                    )
                    async with self._operation_lock:
                        if (
                            self._shutdown
                            or host not in self.servers
                            or self._manual_server != host
                        ):
                            return False
                        host_key_error = probe.get("_host_key_error")
                        if host_key_error:
                            await self._handle_host_key_mismatch(
                                host, host_key_error
                            )
                        if not probe.get("telegram"):
                            self._set_switch_state(
                                "error",
                                host,
                                str(
                                    probe.get("detail")
                                    or "Проверка VPS не пройдена."
                                ),
                            )
                            _LOGGER.warning(
                                "Manual switch to VPS %s was not performed: %s (%s)",
                                host,
                                probe.get("detail"),
                                probe.get("technical_detail"),
                            )
                            self._publish_notification(
                                "manual_switch_failed",
                                "Не удалось переключиться на выбранный VPS",
                                f"VPS: `{host}`.\n\n"
                                f"Причина: {probe.get('detail') or 'Проверка VPS не пройдена.'}\n\n"
                                f"Что проверить: {probe.get('suggestion') or 'Проверь журнал Home Assistant.'}\n\n"
                                f"Техническая причина: `{probe.get('technical_detail') or 'нет данных'}`",
                                f"manual_switch_{self.entry.entry_id}",
                                target_server=host,
                                error_code=probe.get("error_code"),
                                suggestion=probe.get("suggestion"),
                            )
                            switched = False
                        elif (
                            host == self._active_host
                            and self._active_process is not None
                            and self._active_process.returncode is None
                        ):
                            switched = True
                            self._set_switch_state("idle")
                        else:
                            switched = await self._switch_to(
                                host, reason="manual"
                            )
                finally:
                    async with self._operation_lock:
                        if (
                            self._manual_switch_generation
                            == manual_switch_generation
                        ):
                            self._manual_switch_in_progress = False

        await self.async_request_refresh()
        return switched

    async def async_return_primary(self) -> bool:
        """Return to automatic mode and prefer the first configured VPS."""
        async with self._manual_switch_lock:
            if not self.servers:
                return False
            primary = self.servers[0]
            if self.is_in_maintenance(primary):
                async with self._operation_lock:
                    if self._shutdown:
                        return False
                    self._manual_server = None
                    await self._async_save_preferences()
                    self._record_event(
                        "automatic_mode_enabled",
                        "Автоматический выбор включён; основной VPS пока находится в обслуживании.",
                        primary,
                    )
                await self.async_request_refresh()
                return True
            async with self._operation_lock:
                if self._shutdown or not self.servers or self.servers[0] != primary:
                    return False
                self._manual_switch_generation += 1
                manual_switch_generation = self._manual_switch_generation
                self._manual_server = None
                await self._async_save_preferences()
                if (
                    primary == self._active_host
                    and self._active_process is not None
                    and self._active_process.returncode is None
                ):
                    switched = True
                    self._set_switch_state("idle")
                    needs_probe = False
                else:
                    self._set_switch_state("checking", primary)
                    switched = False
                    needs_probe = True
                    self._manual_switch_in_progress = True

            if needs_probe:
                try:
                    probe = await self._probe_server(
                        primary,
                        0,
                        handle_host_key_mismatch=False,
                    )
                    async with self._operation_lock:
                        if (
                            self._shutdown
                            or not self.servers
                            or self.servers[0] != primary
                            or self._manual_server is not None
                        ):
                            return False
                        host_key_error = probe.get("_host_key_error")
                        if host_key_error:
                            await self._handle_host_key_mismatch(
                                primary, host_key_error
                            )
                        if probe.get("telegram"):
                            if (
                                primary == self._active_host
                                and self._active_process is not None
                                and self._active_process.returncode is None
                            ):
                                switched = True
                                self._set_switch_state("idle")
                            else:
                                switched = await self._switch_to(
                                    primary, reason="manual"
                                )
                        else:
                            self._set_switch_state(
                                "error",
                                primary,
                                str(
                                    probe.get("detail")
                                    or "Проверка основного VPS не пройдена."
                                ),
                            )
                            _LOGGER.warning(
                                "Primary VPS %s is not healthy yet; automatic selection remains enabled",
                                primary,
                            )
                            self._publish_notification(
                                "primary_vps_unavailable",
                                "Основной VPS пока недоступен",
                                f"Основной VPS: `{primary}`.\n\n"
                                f"Причина: {probe.get('detail') or 'Проверка VPS не пройдена.'}\n\n"
                                f"Что проверить: {probe.get('suggestion') or 'Проверь журнал Home Assistant.'}\n\n"
                                f"Техническая причина: `{probe.get('technical_detail') or 'нет данных'}`",
                                f"primary_vps_{self.entry.entry_id}",
                                target_server=primary,
                                error_code=probe.get("error_code"),
                                suggestion=probe.get("suggestion"),
                            )
                            switched = False
                finally:
                    async with self._operation_lock:
                        if (
                            self._manual_switch_generation
                            == manual_switch_generation
                        ):
                            self._manual_switch_in_progress = False

        await self.async_request_refresh()
        return switched

    async def async_restart_tunnel(self) -> bool:
        """Restart only the SSH process owned by this integration."""
        async with self._operation_lock:
            if self._shutdown:
                return False
            preferred_targets = [
                self._active_host,
                self._manual_server,
                *self.servers,
            ]
            target = next(
                (
                    host for host in preferred_targets
                    if host in self.servers and not self.is_in_maintenance(host)
                ),
                None,
            )
            stopped = await self._stop_active()
            restarted = False
            if target and stopped:
                restarted = await self._start_active(target)
                if restarted:
                    self._clear_start_failure(target)
                else:
                    self._record_start_failure(target)
        await self.async_request_refresh()
        if restarted:
            self._publish_notification(
                "tunnel_restarted",
                "SOCKS5-туннель перезапущен",
                f"SSH SOCKS5-туннель успешно перезапущен.\n\n"
                f"VPS: `{target}`\n"
                f"Локальный адрес: `{self.socks_host}:{self.socks_port}`",
                f"restart_{self.entry.entry_id}",
                active_server=target,
                socks_host=self.socks_host,
                socks_port=self.socks_port,
            )
            _LOGGER.info("Managed SOCKS5 tunnel restarted successfully via VPS %s", target)
        else:
            reason = self._last_error or "Не удалось запустить SOCKS5-туннель."
            self._publish_notification(
                "tunnel_restart_failed",
                "Не удалось перезапустить SOCKS5-туннель",
                f"Перезапуск не выполнен.\n\nVPS: `{target or 'не выбран'}`\n"
                f"Причина: {reason}",
                f"restart_{self.entry.entry_id}",
                active_server=target,
                error=self._last_error,
            )
            _LOGGER.error("Managed SOCKS5 tunnel restart failed via VPS %s: %s", target, reason)
        return restarted

    async def _async_update_data(self) -> dict[str, Any]:
        """Probe standby VPSs outside the tunnel-operation critical section."""
        while True:
            async with self._operation_lock:
                if self._shutdown:
                    return self.data or {}
                wait_for_manual_switch = self._manual_switch_in_progress
                if not wait_for_manual_switch:
                    manual_switch_generation = self._manual_switch_generation
                    await self._prepare_known_hosts()
                    servers = tuple(self.servers)
                    active_host = self._active_host
                    active_process = self._active_process
                    maintenance_hosts = set(self._maintenance_hosts)
                    known_hosts = self.known_hosts

            if wait_for_manual_switch:
                # A manual selection is authoritative. Wait for its probe and
                # switch result, then take a fresh snapshot rather than applying
                # standby observations collected before or during that action.
                async with self._manual_switch_lock:
                    pass
                continue

            # Temporary SSH probes may take several seconds per VPS. Keep them out
            # of the shared operation lock and isolate their known_hosts snapshot
            # from concurrent trust updates during manual switch/host-key actions.
            with tempfile.TemporaryDirectory(
                prefix="zvertelegram-refresh-"
            ) as temp_dir:
                diagnostic_known_hosts = str(Path(temp_dir) / "known_hosts")
                await self.hass.async_add_executor_job(
                    shutil.copyfile, known_hosts, diagnostic_known_hosts
                )
                await self.hass.async_add_executor_job(
                    os.chmod, diagnostic_known_hosts, 0o600
                )
                probed_statuses: dict[str, dict[str, Any]] = {}
                active_process_running = (
                    active_process is not None and active_process.returncode is None
                )
                for index, host in enumerate(servers):
                    if self._shutdown:
                        break
                    if host in maintenance_hosts and host != active_host:
                        continue
                    if host == active_host and active_process_running:
                        # The active listener is checked against its real process
                        # after reacquiring the lock; don't probe it as a standby.
                        continue
                    probed_statuses[host] = await self._probe_server(
                        host,
                        index,
                        known_hosts_file=diagnostic_known_hosts,
                        handle_host_key_mismatch=False,
                    )

            async with self._operation_lock:
                if self._shutdown:
                    return self.data or {}
                if tuple(self.servers) != servers:
                    # The config changed while probes were in flight. Discard stale
                    # observations; the next scheduled refresh uses the new options.
                    return self.data or {}
                if (
                    self._manual_switch_in_progress
                    or self._manual_switch_generation != manual_switch_generation
                ):
                    # A manual action began while these observations were in flight.
                    # Restart the refresh after that action has applied its result.
                    continue
                return await self._async_update_data_locked(
                    prechecked_statuses=probed_statuses,
                )

    async def _async_update_data_locked(
        self,
        *,
        prechecked_statuses: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Apply health observations and failover decisions while holding the lock."""
        await self._prepare_known_hosts()
        initial_active_process = self._active_process
        statuses: list[dict[str, Any]] = []
        if prechecked_statuses is None:
            # Kept for focused unit tests and internal callers that explicitly
            # require a fully serialized refresh.
            for index, host in enumerate(self.servers):
                if host in self._maintenance_hosts and host != self._active_host:
                    statuses.append({
                        "host": host,
                        "label": "Основной" if index == 0 else f"Резервный №{index}",
                        "priority": index + 1,
                        "ssh": False,
                        "telegram": False,
                        "state": "maintenance",
                        "detail": "VPS временно находится в режиме обслуживания.",
                        "error_code": None,
                        "suggestion": None,
                        "technical_detail": None,
                        "telegram_probe_duration_ms": None,
                        "check_duration_ms": None,
                    })
                    continue
                if (
                    host == self._active_host
                    and self._active_process is not None
                    and self._active_process.returncode is None
                ):
                    status = await self._check_active(host, index)
                else:
                    status = await self._probe_server(host, index)
                statuses.append(status)
        else:
            status_by_host = dict(prechecked_statuses)
            for index, host in enumerate(self.servers):
                process_is_active = (
                    host == self._active_host
                    and self._active_process is not None
                    and self._active_process.returncode is None
                )
                if host in self._maintenance_hosts and not process_is_active:
                    status_by_host[host] = {
                        "host": host,
                        "label": "Основной" if index == 0 else f"Резервный №{index}",
                        "priority": index + 1,
                        "ssh": False,
                        "telegram": False,
                        "state": "maintenance",
                        "detail": "VPS временно находится в режиме обслуживания.",
                        "error_code": None,
                        "suggestion": None,
                        "technical_detail": None,
                        "telegram_probe_duration_ms": None,
                        "check_duration_ms": None,
                    }
                elif process_is_active:
                    # Always verify the actual fixed SOCKS listener after any
                    # manual operation that may have run during standby probes.
                    status_by_host[host] = await self._check_active(host, index)
                elif host not in status_by_host:
                    # This host was active when the snapshot was taken but was
                    # switched away during probing. Fill the missing observation.
                    status_by_host[host] = await self._probe_server(host, index)
            statuses = [status_by_host[host] for host in self.servers]

        for item in statuses:
            host_key_error = item.pop("_host_key_error", None)
            if host_key_error:
                await self._handle_host_key_mismatch(item["host"], host_key_error)

        probe_at = datetime.now(UTC).isoformat()
        self._last_probe_at = probe_at
        for item in statuses:
            if item.get("state") == "maintenance":
                continue
            self._record_probe_telemetry(item, probe_at)

        for item in statuses:
            _LOGGER.debug(
                "VPS health %s (%s): SSH=%s Telegram=%s state=%s",
                item["label"],
                item["host"],
                item["ssh"],
                item["telegram"],
                item["state"],
            )
            host = item["host"]
            if item.get("state") == "maintenance":
                continue
            error_code = item.get("error_code")
            if error_code:
                signature = "|".join(
                    (
                        str(error_code),
                        str(item.get("detail") or ""),
                        str(item.get("technical_detail") or ""),
                    )
                )
                if self._server_error_signatures.get(host) != signature:
                    self._record_event(
                        "vps_unavailable",
                        f"{error_code}: {item.get('detail') or 'VPS недоступен.'}",
                        host,
                    )
                    _LOGGER.warning(
                        "VPS %s (%s) problem [%s]: %s Suggested action: %s Technical detail: %s",
                        item["label"],
                        host,
                        error_code,
                        item.get("detail"),
                        item.get("suggestion"),
                        item.get("technical_detail"),
                    )
                self._server_error_signatures[host] = signature
            elif host in self._server_error_signatures:
                _LOGGER.info("VPS %s (%s) connectivity recovered", item["label"], host)
                self._record_event(
                    "vps_recovered", "Связь с VPS восстановлена.", host
                )
                self._server_error_signatures.pop(host, None)

        status_by_host = {item["host"]: item for item in statuses}
        now = time.monotonic()
        # Do not retry the same VPS multiple times during one refresh cycle.
        attempted_hosts: set[str] = set()

        if self._active_host is None:
            candidates = statuses
            candidates = [
                item for item in candidates
                if item["host"] not in self._maintenance_hosts
            ]
            if self._manual_server and self._manual_server not in self._maintenance_hosts:
                candidates = sorted(
                    candidates,
                    key=lambda item: item["host"] != self._manual_server,
                )
            for candidate in candidates:
                candidate_host = candidate["host"]
                if candidate["telegram"]:
                    if self._start_retry_remaining(candidate_host, now) > 0:
                        continue
                    attempted_hosts.add(candidate_host)
                    if await self._start_active(candidate_host):
                        self._clear_start_failure(candidate_host)
                        break
                    self._record_start_failure(candidate_host)
                    if (
                        self._last_error_info
                        and self._last_error_info.get("code") == "socks_port_in_use"
                    ):
                        # The fixed local endpoint is shared by every VPS.
                        # Trying another server cannot resolve this local conflict.
                        break
        else:
            preferred_status = status_by_host.get(self._manual_server)
            if (
                self._manual_server
                and self._manual_server not in self._maintenance_hosts
                and preferred_status
                and preferred_status["telegram"]
                and self._manual_server != self._active_host
                and self._start_retry_remaining(self._manual_server, now) == 0
            ):
                attempted_hosts.add(self._manual_server)
                await self._switch_to(
                    self._manual_server, reason="manual_preference"
                )
            active_status = status_by_host.get(self._active_host)
            active_ok = bool(active_status and active_status["telegram"])
            process_alive = (
                self._active_process is not None
                and self._active_process.returncode is None
            )
            if not process_alive and active_ok:
                # The temporary VPS probe can succeed even when the persistent
                # SOCKS endpoint cannot be restarted. Do not treat that probe as
                # proof that the configured local tunnel is back in service.
                failed_active_host = self._active_host
                attempted_hosts.add(failed_active_host)
                await self._switch_to(
                    failed_active_host, reason="active_recovery"
                )
                process_alive = (
                    self._active_process is not None
                    and self._active_process.returncode is None
                )
                active_ok = process_alive

                # If the former active VPS passed its temporary probe but could
                # not reclaim the persistent endpoint, try another healthy VPS.
                # This is especially important after a transient local bind or
                # SSH-forward startup failure: otherwise the coordinator would
                # keep retrying the same host while an alternative is available.
                if not process_alive and not (
                    self._last_error_info
                    and self._last_error_info.get("code") == "socks_port_in_use"
                ):
                    backoff_hosts = {
                        host
                        for host in self.servers
                        if self._start_retry_remaining(host, now) > 0
                    }
                    fallback_candidates = rank_backup_candidates(
                        statuses,
                        excluded_hosts=attempted_hosts | {failed_active_host}
                        | self._maintenance_hosts,
                        backoff_hosts=backoff_hosts,
                        manual_preference=self._manual_server,
                    )
                    fallback_host = (
                        fallback_candidates[0] if fallback_candidates else None
                    )
                    if fallback_host:
                        attempted_hosts.add(fallback_host)
                        _LOGGER.warning(
                            "Could not restore the persistent tunnel via VPS %s; "
                            "trying healthy fallback VPS %s",
                            failed_active_host,
                            fallback_host,
                        )
                        await self._switch_to(
                            fallback_host,
                            reason="active_start_failed",
                            failure_reason=(
                                self._last_error_info.get("code")
                                if self._last_error_info
                                else "active_tunnel_restart_failed"
                            ),
                        )
                        process_alive = (
                            self._active_process is not None
                            and self._active_process.returncode is None
                        )
                        active_ok = process_alive
            primary_ok = bool(
                statuses
                and self.servers[0] not in self._maintenance_hosts
                and statuses[0]["telegram"]
            )

            if active_ok:
                self._consecutive_failures = 0
                if (
                    self._manual_server is None
                    and self.servers
                    and self._active_host != self.servers[0]
                    and self.servers[0] not in self._maintenance_hosts
                    and primary_ok
                ):
                    if self._primary_healthy_since is None:
                        self._primary_healthy_since = now
                    elif now - self._primary_healthy_since >= FAILBACK_STABLE_SECONDS:
                        if not await self._switch_to(
                            self.servers[0], reason="primary_recovered"
                        ):
                            # A failed failback must not be retried every refresh;
                            # require another full stability window before trying.
                            self._primary_healthy_since = now
                else:
                    self._primary_healthy_since = None
            else:
                self._primary_healthy_since = None
                self._consecutive_failures += 1
                if self._consecutive_failures >= FAILOVER_FAILURES:
                    local_port_conflict = bool(
                        self._last_error_info
                        and self._last_error_info.get("code") == "socks_port_in_use"
                    )
                    backoff_hosts = {
                        host
                        for host in self.servers
                        if self._start_retry_remaining(host, now) > 0
                    }
                    ranked_candidates = (
                        []
                        if local_port_conflict
                        else rank_backup_candidates(
                            statuses,
                            excluded_hosts=attempted_hosts | {self._active_host}
                            | self._maintenance_hosts,
                            backoff_hosts=backoff_hosts,
                            manual_preference=self._manual_server,
                        )
                    )
                    candidate = ranked_candidates[0] if ranked_candidates else None
                    if candidate:
                        attempted_hosts.add(candidate)
                        await self._switch_to(
                            candidate,
                            reason="automatic_failover",
                            failure_reason=(
                                active_status.get("error_code")
                                or active_status.get("state")
                                if active_status
                                else "active_vps_unavailable"
                            ),
                        )
                    elif (
                        self._active_process is not None
                        and self._active_process.returncode is not None
                    ):
                        await self._stop_active()

        active_process_running = (
            self._active_process is not None
            and self._active_process.returncode is None
        )
        active_row = (
            status_by_host.get(self._active_host) if self._active_host else None
        )
        if active_process_running and self._active_host in self.servers:
            active_index = self.servers.index(self._active_host)
            if self._active_process is not initial_active_process or active_row is None:
                active_row = await self._check_active(self._active_host, active_index)
                active_probe_at = datetime.now(UTC).isoformat()
                self._last_probe_at = active_probe_at
                self._record_probe_telemetry(active_row, active_probe_at)
                statuses[active_index] = active_row
        elif active_process_running and self._active_host:
            _LOGGER.error(
                "Active SSH tunnel references VPS %s, which is no longer configured",
                self._active_host,
            )

        if statuses and statuses[0].get("telegram"):
            persistent_notification.async_dismiss(
                self.hass, f"{DOMAIN}_primary_vps_{self.entry.entry_id}"
            )

        for item in statuses:
            item["start_failures"] = self._start_backoff.failure_count(item["host"])
            item["start_retry_in_seconds"] = self._start_retry_remaining(item["host"])
            pending = self._pending_host_keys.get(item["host"])
            item["host_key_update_pending"] = pending is not None
            item["host_key_fingerprints"] = (
                list(pending["fingerprints"]) if pending else []
            )

        create_task = getattr(self.hass, "async_create_task", None)
        if callable(create_task):
            create_task(self._async_save_probe_history())

        telegram_available = bool(
            active_process_running and active_row and active_row["telegram"]
        )
        if telegram_available:
            self._last_success_at = probe_at
            tunnel_status = "connected"
            self._clear_last_error()
        elif active_row and active_row.get("error_code"):
            self._set_last_error(
                {
                    "code": active_row["error_code"],
                    "message": active_row.get("detail")
                    or "Проверка туннеля завершилась ошибкой.",
                    "suggestion": active_row.get("suggestion")
                    or "Проверь журнал Home Assistant.",
                    "technical_detail": active_row.get("technical_detail") or "",
                }
            )
            tunnel_status = "degraded" if active_process_running else "disconnected"
        elif not active_process_running and active_row is None:
            failed_server = next(
                (item for item in statuses if item.get("error_code")), None
            )
            if failed_server:
                self._set_last_error(
                    {
                        "code": failed_server["error_code"],
                        "message": failed_server.get("detail") or "VPS недоступен.",
                        "suggestion": failed_server.get("suggestion")
                        or "Проверь настройки VPS.",
                        "technical_detail": failed_server.get("technical_detail") or "",
                    }
                )
            tunnel_status = "disconnected"
        elif active_process_running:
            tunnel_status = "degraded"
        else:
            tunnel_status = "disconnected"
        await self._update_outage_notification(telegram_available)
        self._update_backup_health_notification(statuses)
        data = {
            "status": tunnel_status,
            "active_server": self._active_host,
            "manual_server_preference": self._manual_server,
            "selected_server": self._manual_server,
            "switch_state": self._switch_state,
            "switch_target": self._switch_target,
            "switch_detail": self._switch_detail,
            "active_label": active_row["label"] if active_row else None,
            "tunnel_running": active_process_running,
            "telegram_available": telegram_available,
            "socks_host": self.socks_host,
            "socks_port": self.socks_port,
            "consecutive_failures": self._consecutive_failures,
            "failover_count": self._failover_count,
            "switch_count": self._switch_count,
            "last_switch": self._last_switch,
            "switch_history": list(getattr(self, "_switch_history", [])),
            "maintenance_servers": sorted(self._maintenance_hosts),
            "event_log": list(self._event_log),
            "last_switch_reason": self._last_switch_reason,
            "last_switch_from": self._last_switch_from,
            "last_switch_to": self._last_switch_to,
            "last_failover_reason": self._last_failover_reason,
            "last_failover_from": self._last_failover_from,
            "last_failover_to": self._last_failover_to,
            "last_failover_at": self._last_failover_at,
            "last_probe_at": self._last_probe_at,
            "last_success_at": self._last_success_at,
            "last_recovery_at": self._last_recovery_at,
            "last_recovery_duration_seconds": self._last_recovery_duration_seconds,
            "last_error": self._last_error,
            "last_error_code": (
                self._last_error_info.get("code") if self._last_error_info else None
            ),
            "last_error_suggestion": (
                self._last_error_info.get("suggestion")
                if self._last_error_info
                else None
            ),
            "last_error_detail": (
                self._last_error_info.get("technical_detail")
                if self._last_error_info
                else None
            ),
            "last_check": datetime.now().astimezone().isoformat(),
            "telegram_probe_duration_ms": (
                active_row.get("telegram_probe_duration_ms") if active_row else None
            ),
            "check_duration_ms": round(
                sum(float(item.get("check_duration_ms") or 0) for item in statuses), 1
            ),
            "servers": statuses,
            "diagnostics": dict(self._manual_diagnostics),
        }
        _LOGGER.debug(
            "Tunnel status=%s active_vps=%s telegram=%s socks=%s:%s",
            tunnel_status,
            self._active_host or "none",
            telegram_available,
            self.socks_host,
            self.socks_port,
        )
        return data

    async def async_shutdown(self) -> None:
        """Stop refreshes and retry managed SSH cleanup on every shutdown call."""
        if not self._shutdown:
            self._shutdown = True
            for host in tuple(self._pending_host_keys):
                persistent_notification.async_dismiss(
                    self.hass, f"{DOMAIN}_{self._host_key_notification_id(host)}"
                )
            self._pending_host_keys.clear()
            try:
                await super().async_shutdown()
            finally:
                # Even if coordinator shutdown is interrupted, make a best effort
                # to stop SSH. A later async_stop call may retry if it survives.
                try:
                    async with self._operation_lock:
                        await self._stop_active()
                finally:
                    # Manual selection probes run outside the operation lock. Wait
                    # for their temporary SSH child to finish before unload returns.
                    async with self._manual_switch_lock:
                        pass
                    if getattr(self, "_event_log_store", None) is not None:
                        await self._async_save_event_log()
                    if getattr(self, "_telemetry_store", None) is not None:
                        await self._async_save_probe_history()
            return

        # Do not repeat the parent shutdown, but retry process cleanup. This matters
        # when the first stop attempt could not safely terminate the SSH child.
        try:
            async with self._operation_lock:
                await self._stop_active()
        finally:
            async with self._manual_switch_lock:
                pass
            if getattr(self, "_event_log_store", None) is not None:
                await self._async_save_event_log()
            if getattr(self, "_telemetry_store", None) is not None:
                await self._async_save_probe_history()

    async def async_stop(self) -> None:
        """Stop the managed SSH tunnel during config-entry unload."""
        await self.async_shutdown()