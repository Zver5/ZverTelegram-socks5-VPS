"""Tests for the isolated temporary VPS probe service."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.zvertelegram_socks5_vps import server_probe


class _Runtime:
    def __init__(self) -> None:
        self.process = SimpleNamespace(pid=4242, returncode=None)
        self.hass = SimpleNamespace(async_add_executor_job=self._run_executor)
        self._start_forward = AsyncMock(return_value=self.process)
        self._wait_for_listener = AsyncMock(return_value=(True, None))
        self._stop_process = AsyncMock()
        self._forward_stderr_text = AsyncMock(return_value="")
        self._handle_host_key_mismatch = AsyncMock()

    @staticmethod
    async def _run_executor(function, *args):
        return function(*args)


def test_server_probe_success_uses_temporary_forward_and_cleans_it_up(
    monkeypatch,
) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(server_probe, "_free_local_port", lambda: 23456)
    monkeypatch.setattr(server_probe, "process_owns_listener", lambda *args: True)
    monkeypatch.setattr(
        server_probe,
        "_probe_telegram_via_socks",
        lambda *args: (True, "HTTP/1.1 200 OK"),
    )

    result = asyncio.run(server_probe.ServerProbe(runtime).async_probe(
        "vps.example", 0
    ))

    assert result["ssh"] is True
    assert result["telegram"] is True
    assert result["state"] == "telegram_available"
    assert result["detail"] == "HTTP/1.1 200 OK"
    runtime._start_forward.assert_awaited_once_with(
        "vps.example", "127.0.0.1", 23456, None
    )
    runtime._stop_process.assert_awaited_once_with(runtime.process)
    runtime._handle_host_key_mismatch.assert_not_awaited()


def test_server_probe_defers_host_key_handling_when_requested(
    monkeypatch,
) -> None:
    runtime = _Runtime()
    runtime._wait_for_listener = AsyncMock(
        return_value=(False, "Host key verification failed")
    )
    monkeypatch.setattr(server_probe, "_free_local_port", lambda: 23457)

    result = asyncio.run(server_probe.ServerProbe(runtime).async_probe(
        "backup.example",
        1,
        handle_host_key_mismatch=False,
    ))

    assert result["ssh"] is False
    assert result["telegram"] is False
    assert result["_host_key_error"] == "Host key verification failed"
    runtime._handle_host_key_mismatch.assert_not_awaited()
    runtime._stop_process.assert_awaited_once_with(runtime.process)


def test_server_probe_checks_listener_ownership_before_telegram(
    monkeypatch,
) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(server_probe, "_free_local_port", lambda: 23458)
    monkeypatch.setattr(server_probe, "process_owns_listener", lambda *args: False)
    monkeypatch.setattr(
        server_probe,
        "find_listener_processes",
        lambda *args: [{"pid": 99, "command": "unrelated-process"}],
    )
    telegram_probe = AsyncMock()
    monkeypatch.setattr(runtime, "_probe_telegram_with_retry", telegram_probe, raising=False)

    result = asyncio.run(server_probe.ServerProbe(runtime).async_probe(
        "vps.example", 0
    ))

    assert result["ssh"] is False
    assert result["telegram"] is False
    assert result["error_code"] == "socks_port_in_use"
    telegram_probe.assert_not_awaited()
    runtime._stop_process.assert_awaited_once_with(runtime.process)
