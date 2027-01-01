"""Executable tests for coordinator failover and tunnel startup safety.

Home Assistant is intentionally stubbed here: these tests exercise the real
coordinator methods without requiring a full Home Assistant installation.
"""

# Ruff's import sorter classifies pytest inconsistently with the test-only HA stubs.
# Keep the explicit standard-library/third-party grouping below.
# ruff: noqa: I001

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import socket
import subprocess
import ssl
import sys
import time
import types
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest


ROOT = Path(__file__).parents[1]
PACKAGE_PATH = ROOT / "custom_components" / "zvertelegram_socks5_vps"
MODULE_NAME = "custom_components.zvertelegram_socks5_vps.coordinator"


def _module(name: str, *, package: bool = False, **attributes: object) -> types.ModuleType:
    result = types.ModuleType(name)
    if package:
        result.__path__ = []  # type: ignore[attr-defined]
    for key, value in attributes.items():
        setattr(result, key, value)
    return result


class _StubCoordinator:
    def __class_getitem__(cls, item: object) -> type[_StubCoordinator]:
        return cls

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.data = None

    async def async_shutdown(self) -> None:
        return None


class _StubStore:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    async def async_load(self) -> None:
        return None

    async def async_save(self, value: object) -> None:
        return None

    async def async_remove(self) -> None:
        return None


@pytest.fixture
def coordinator_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Import the production coordinator against minimal HA API stubs."""
    persistent_notification = types.SimpleNamespace(
        async_create=Mock(), async_dismiss=Mock()
    )
    modules = {
        "homeassistant": _module("homeassistant", package=True),
        "homeassistant.components": _module(
            "homeassistant.components",
            package=True,
            persistent_notification=persistent_notification,
        ),
        "homeassistant.config_entries": _module(
            "homeassistant.config_entries", ConfigEntry=type("ConfigEntry", (), {})
        ),
        "homeassistant.core": _module(
            "homeassistant.core", HomeAssistant=type("HomeAssistant", (), {})
        ),
        "homeassistant.helpers": _module("homeassistant.helpers", package=True),
        "homeassistant.helpers.storage": _module(
            "homeassistant.helpers.storage", Store=_StubStore
        ),
        "homeassistant.helpers.update_coordinator": _module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=_StubCoordinator,
        ),
        "custom_components": _module(
            "custom_components", package=True
        ),
        "custom_components.zvertelegram_socks5_vps": _module(
            "custom_components.zvertelegram_socks5_vps",
            package=True,
        ),
    }
    modules["custom_components"].__path__ = [str(ROOT / "custom_components")]  # type: ignore[attr-defined]
    modules["custom_components.zvertelegram_socks5_vps"].__path__ = [
        str(PACKAGE_PATH)
    ]  # type: ignore[attr-defined]
    for name, value in modules.items():
        monkeypatch.setitem(sys.modules, name, value)

    spec = importlib.util.spec_from_file_location(
        MODULE_NAME, PACKAGE_PATH / "coordinator.py"
    )
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, MODULE_NAME, loaded)
    spec.loader.exec_module(loaded)
    return loaded


def _bare_coordinator(module: types.ModuleType) -> object:
    coordinator = module.TunnelManagerCoordinator.__new__(
        module.TunnelManagerCoordinator
    )
    coordinator.servers = ["primary.example", "backup.example"]
    coordinator._active_host = "primary.example"
    coordinator._active_process = types.SimpleNamespace(returncode=None, pid=123)
    coordinator._switch_count = 0
    coordinator._failover_count = 0
    coordinator._last_switch = None
    coordinator._last_switch_reason = None
    coordinator._last_switch_from = None
    coordinator._last_switch_to = None
    coordinator._last_failover_reason = None
    coordinator._last_failover_from = None
    coordinator._last_failover_to = None
    coordinator._last_failover_at = None
    coordinator._last_probe_at = None
    coordinator._last_success_at = None
    coordinator._last_recovery_at = None
    coordinator._last_recovery_duration_seconds = None
    coordinator._server_telemetry = {}
    coordinator._outage_tracker = module.TunnelOutageTracker()
    coordinator._last_error_signature = None
    coordinator._server_error_signatures = {}
    coordinator._last_error = None
    coordinator._manual_server = None
    coordinator._pending_host_keys = {}
    coordinator.hass = types.SimpleNamespace(
        bus=types.SimpleNamespace(async_fire=Mock())
    )
    coordinator._consecutive_failures = 3
    coordinator._last_error_info = None
    coordinator._start_backoff = module.ServerStartBackoff()
    coordinator.check_interval = 30
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator.ssh_port = 22
    coordinator._primary_healthy_since = 123.0
    coordinator._shutdown = False
    coordinator.data = None
    coordinator._maintenance_hosts = set()
    coordinator._event_log = []
    coordinator._manual_diagnostics = {
        "state": "idle",
        "summary": "Проверка ещё не запускалась.",
        "started_at": None,
        "last_checked": None,
        "duration_ms": None,
        "completed": 0,
        "total": len(coordinator.servers),
        "current_host": None,
        "servers": [],
    }
    coordinator._switch_state = "idle"
    coordinator._switch_target = None
    coordinator._switch_detail = None
    coordinator._operation_lock = asyncio.Lock()
    coordinator._manual_switch_lock = asyncio.Lock()
    coordinator._manual_switch_generation = 0
    coordinator._manual_switch_in_progress = False

    def set_switch_state(
        state: str, target: str | None = None, detail: str | None = None
    ) -> None:
        coordinator._switch_state = state
        coordinator._switch_target = target
        coordinator._switch_detail = detail

    coordinator._set_switch_state = Mock(side_effect=set_switch_state)
    coordinator._stop_active = AsyncMock()
    coordinator._start_active = AsyncMock()
    coordinator._publish_notification = Mock()
    coordinator.entry = types.SimpleNamespace(entry_id="test-entry")
    return coordinator



def test_production_constructor_backoff_state_survives_full_refresh(
    coordinator_module: types.ModuleType,
) -> None:
    options = {
        "servers": ["primary.example"],
        "username": "root",
        "private_key": "/config/ssh/test_key",
        "socks_host": "127.0.0.1",
        "socks_port": 1081,
        "ssh_port": 22,
        "check_interval": 30,
    }
    hass = types.SimpleNamespace(
        config=types.SimpleNamespace(path=lambda filename: f"/config/{filename}")
    )
    entry = types.SimpleNamespace(
        data=options,
        options={},
        entry_id="production-constructor-test",
    )
    coordinator = coordinator_module.TunnelManagerCoordinator(hass, entry)
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._update_outage_notification = AsyncMock()

    healthy_status = {
        "host": "primary.example",
        "label": "Основной",
        "priority": 1,
        "ssh": True,
        "telegram": True,
        "state": "telegram_available",
        "detail": "HTTP/1.1 200 OK",
        "error_code": None,
        "suggestion": None,
        "technical_detail": None,
        "telegram_probe_duration_ms": 10.0,
        "check_duration_ms": 20.0,
    }
    coordinator._probe_server = AsyncMock(return_value=healthy_status)
    coordinator._check_active = AsyncMock(return_value=healthy_status)

    async def start_active(host: str) -> bool:
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(
            returncode=None, pid=456
        )
        return True

    coordinator._start_active = AsyncMock(side_effect=start_active)

    data = asyncio.run(coordinator._async_update_data_locked())

    assert data["status"] == "connected"
    assert data["active_server"] == "primary.example"
    assert data["servers"][0]["start_failures"] == 0
    assert data["servers"][0]["start_retry_in_seconds"] == 0
    coordinator._start_active.assert_awaited_once_with("primary.example")


def test_automatic_start_backoff_grows_exponentially_and_is_bounded(
    coordinator_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    monkeypatch.setattr(coordinator_module.time, "monotonic", lambda: 100.0)

    expected_delays = [30, 60, 120, 240, 300, 300]
    for failure_count, expected_delay in enumerate(expected_delays, start=1):
        coordinator._record_start_failure("primary.example")
        assert coordinator._start_backoff.failure_count("primary.example") == failure_count
        assert coordinator._start_retry_remaining("primary.example") == expected_delay

    coordinator._clear_start_failure("primary.example")
    assert coordinator._start_retry_remaining("primary.example") == 0
    assert coordinator._start_backoff.failure_count("primary.example") == 0


def test_local_socks_port_conflict_does_not_create_per_vps_backoff(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._last_error_info = {"code": "socks_port_in_use"}

    coordinator._record_start_failure("primary.example")

    assert coordinator._start_backoff.failure_count("primary.example") == 0
    assert coordinator._start_retry_remaining("primary.example") == 0


def test_switch_to_backup_stops_old_tunnel_before_starting_new_one(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    calls: list[str] = []

    async def stop_old() -> bool:
        calls.append("stop")
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def start_new(host: str) -> bool:
        calls.append(f"start:{host}")
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(
            returncode=None, pid=456
        )
        return True

    coordinator._stop_active.side_effect = stop_old
    coordinator._start_active.side_effect = start_new

    assert asyncio.run(coordinator._switch_to("backup.example")) is True
    assert calls == ["stop", "start:backup.example"]
    assert coordinator._active_host == "backup.example"
    assert coordinator._switch_count == 1
    assert coordinator._failover_count == 1
    assert coordinator._consecutive_failures == 0
    coordinator._publish_notification.assert_called_once()


def test_manual_preference_switch_is_not_counted_as_failover(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)

    async def stop_old() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def start_new(host: str) -> bool:
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(returncode=None, pid=456)
        return True

    coordinator._stop_active = AsyncMock(side_effect=stop_old)
    coordinator._start_active = AsyncMock(side_effect=start_new)

    assert asyncio.run(
        coordinator._switch_to("backup.example", reason="manual_preference")
    )
    assert coordinator._switch_count == 1
    assert coordinator._failover_count == 0
    assert coordinator._last_switch_reason == "manual_preference"
    assert coordinator._last_failover_reason is None


def test_failed_failover_restores_previous_vps(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    attempts: list[str] = []

    async def stop_old() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def start(host: str) -> bool:
        attempts.append(host)
        if host == "primary.example":
            coordinator._active_host = host
            coordinator._active_process = types.SimpleNamespace(
                returncode=None, pid=789
            )
            return True
        return False

    coordinator._stop_active.side_effect = stop_old
    coordinator._start_active.side_effect = start

    assert asyncio.run(coordinator._switch_to("backup.example")) is False
    assert attempts == ["backup.example", "primary.example"]
    assert coordinator._active_host == "primary.example"
    assert coordinator._active_process is not None
    assert coordinator._switch_state == "error"
    assert "восстановлен прежний VPS" in coordinator._switch_detail
    coordinator._set_switch_state.assert_any_call(
        "restoring",
        "primary.example",
        "Не удалось подключиться к backup.example",
    )
    coordinator._set_switch_state.assert_any_call(
        "error",
        "backup.example",
        "Не удалось переключиться на backup.example; восстановлен прежний VPS primary.example.",
    )
    coordinator._publish_notification.assert_not_called()


def test_local_port_conflict_skips_useless_restore_and_server_backoff(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, coordinator
    )

    async def stop_active() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def fail_start(host: str) -> bool:
        coordinator._last_error_info = {"code": "socks_port_in_use"}
        return False

    coordinator._stop_active = AsyncMock(side_effect=stop_active)
    coordinator._start_active = AsyncMock(side_effect=fail_start)

    assert asyncio.run(coordinator._switch_to("backup.example")) is False

    coordinator._start_active.assert_awaited_once_with("backup.example")
    assert coordinator._start_backoff.failure_count("backup.example") == 0
    assert coordinator._start_retry_remaining("backup.example") == 0
    assert coordinator._active_host is None
    assert coordinator._switch_state == "error"
    assert "активный туннель отсутствует" in coordinator._switch_detail


def test_refresh_discards_standby_results_invalidated_by_manual_switch(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator.known_hosts = "/unused/known_hosts"
    coordinator.data = {"status": "previous"}

    async def executor(_function: object, *_args: object) -> None:
        return None

    coordinator.hass.async_add_executor_job = executor
    coordinator._async_update_data_locked = AsyncMock(
        return_value={"status": "fresh"}
    )
    coordinator._async_save_preferences = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    refresh_probe_started = asyncio.Event()
    release_refresh_probe = asyncio.Event()
    manual_probe_started = asyncio.Event()
    release_manual_probe = asyncio.Event()
    refresh_probe_calls = 0

    async def probe(
        host: str, _index: int, **kwargs: object
    ) -> dict[str, object]:
        nonlocal refresh_probe_calls
        if "known_hosts_file" in kwargs:
            refresh_probe_calls += 1
            if refresh_probe_calls == 1:
                refresh_probe_started.set()
                await release_refresh_probe.wait()
            return {"host": host, "telegram": True}
        manual_probe_started.set()
        await release_manual_probe.wait()
        return {"host": host, "telegram": True, "_host_key_error": None}

    coordinator._probe_server = AsyncMock(side_effect=probe)

    async def switch_to(host: str, *, reason: str) -> bool:
        assert reason == "manual"
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(
            returncode=None, pid=456
        )
        return True

    coordinator._switch_to = AsyncMock(side_effect=switch_to)

    async def exercise() -> dict[str, object]:
        refresh_task = asyncio.create_task(coordinator._async_update_data())
        await asyncio.wait_for(refresh_probe_started.wait(), timeout=1)
        switch_task = asyncio.create_task(
            coordinator.async_switch_to("backup.example")
        )
        await asyncio.wait_for(manual_probe_started.wait(), timeout=1)

        release_refresh_probe.set()
        await asyncio.sleep(0)
        assert coordinator._async_update_data_locked.await_count == 0
        assert refresh_task.done() is False

        release_manual_probe.set()
        assert await switch_task is True
        return await refresh_task

    result = asyncio.run(exercise())

    assert result == {"status": "fresh"}
    coordinator._async_update_data_locked.assert_awaited_once()
    prechecked = coordinator._async_update_data_locked.await_args.kwargs[
        "prechecked_statuses"
    ]
    assert set(prechecked) == {"primary.example"}
    coordinator._switch_to.assert_awaited_once_with(
        "backup.example", reason="manual"
    )


def test_manual_switch_probe_does_not_hold_tunnel_operation_lock(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._async_save_preferences = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator._switch_to = AsyncMock(return_value=True)
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe(*_args: object, **_kwargs: object) -> dict[str, object]:
        probe_started.set()
        await release_probe.wait()
        return {"telegram": True, "_host_key_error": None}

    coordinator._probe_server = AsyncMock(side_effect=slow_probe)

    async def exercise() -> bool:
        switch_task = asyncio.create_task(
            coordinator.async_switch_to("backup.example")
        )
        await asyncio.wait_for(probe_started.wait(), timeout=1)
        acquired = await asyncio.wait_for(
            coordinator._operation_lock.acquire(), timeout=0.2
        )
        if acquired:
            coordinator._operation_lock.release()
        release_probe.set()
        return await switch_task

    assert asyncio.run(exercise()) is True
    coordinator._probe_server.assert_awaited_once_with(
        "backup.example", 1, handle_host_key_mismatch=False
    )
    coordinator._switch_to.assert_awaited_once_with(
        "backup.example", reason="manual"
    )
    coordinator._async_save_preferences.assert_awaited_once()
    coordinator.async_request_refresh.assert_awaited_once()


def test_return_primary_probe_does_not_hold_tunnel_operation_lock(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._active_host = "backup.example"
    coordinator._manual_server = "backup.example"
    coordinator._async_save_preferences = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator._switch_to = AsyncMock(return_value=True)
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe(*_args: object, **_kwargs: object) -> dict[str, object]:
        probe_started.set()
        await release_probe.wait()
        return {"telegram": True, "_host_key_error": None}

    coordinator._probe_server = AsyncMock(side_effect=slow_probe)

    async def exercise() -> bool:
        switch_task = asyncio.create_task(coordinator.async_return_primary())
        await asyncio.wait_for(probe_started.wait(), timeout=1)
        acquired = await asyncio.wait_for(
            coordinator._operation_lock.acquire(), timeout=0.2
        )
        if acquired:
            coordinator._operation_lock.release()
        release_probe.set()
        return await switch_task

    assert asyncio.run(exercise()) is True
    coordinator._probe_server.assert_awaited_once_with(
        "primary.example", 0, handle_host_key_mismatch=False
    )
    coordinator._switch_to.assert_awaited_once_with(
        "primary.example", reason="manual"
    )
    assert coordinator._manual_server is None
    coordinator._async_save_preferences.assert_awaited_once()
    coordinator.async_request_refresh.assert_awaited_once()


def test_shutdown_waits_for_temporary_manual_probe_cleanup(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._async_save_preferences = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator._switch_to = AsyncMock(return_value=True)
    coordinator._stop_active = AsyncMock()
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe(*_args: object, **_kwargs: object) -> dict[str, object]:
        probe_started.set()
        await release_probe.wait()
        return {"telegram": True, "_host_key_error": None}

    coordinator._probe_server = AsyncMock(side_effect=slow_probe)

    async def exercise() -> None:
        switch_task = asyncio.create_task(
            coordinator.async_switch_to("backup.example")
        )
        await asyncio.wait_for(probe_started.wait(), timeout=1)
        shutdown_task = asyncio.create_task(coordinator.async_shutdown())
        await asyncio.sleep(0)
        assert coordinator._shutdown is True
        assert shutdown_task.done() is False

        release_probe.set()
        assert await switch_task is False
        await shutdown_task

    asyncio.run(exercise())

    coordinator._stop_active.assert_awaited_once()
    coordinator._probe_server.assert_awaited_once()
    assert coordinator._manual_switch_lock.locked() is False


def test_automatic_switch_respects_retry_cooldown_but_manual_switch_bypasses_it(
    coordinator_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coordinator_module.time, "monotonic", lambda: 100.0)

    automatic = _bare_coordinator(coordinator_module)
    automatic._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, automatic
    )
    automatic._start_backoff.record_failure(
        "backup.example", base_delay=30, max_delay=300, now=100.0
    )
    automatic._stop_active = AsyncMock(return_value=True)
    automatic._start_active = AsyncMock(return_value=True)

    assert asyncio.run(automatic._switch_to("backup.example")) is False
    automatic._stop_active.assert_not_awaited()
    automatic._start_active.assert_not_awaited()

    manual = _bare_coordinator(coordinator_module)
    manual._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, manual
    )
    manual._start_backoff.record_failure(
        "backup.example", base_delay=30, max_delay=300, now=100.0
    )

    async def stop_active() -> bool:
        manual._active_host = None
        manual._active_process = None
        return True

    async def start_active(host: str) -> bool:
        manual._active_host = host
        manual._active_process = types.SimpleNamespace(returncode=None, pid=456)
        return True

    manual._stop_active = AsyncMock(side_effect=stop_active)
    manual._start_active = AsyncMock(side_effect=start_active)

    assert asyncio.run(manual._switch_to("backup.example", reason="manual")) is True
    manual._stop_active.assert_awaited_once()
    manual._start_active.assert_awaited_once_with("backup.example")
    assert manual._start_retry_remaining("backup.example") == 0



def test_server_probe_telemetry_preserves_last_success_and_records_failure(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator.servers = ["primary.example"]
    coordinator._active_host = None
    coordinator._active_process = None
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._start_active = AsyncMock(return_value=False)
    coordinator._record_start_failure = Mock()
    coordinator._start_retry_remaining = Mock(return_value=0)

    success_status = {
        "host": "primary.example",
        "label": "VPS 1",
        "priority": 1,
        "state": "telegram_available",
        "ssh": True,
        "telegram": True,
        "error_code": None,
        "detail": "HTTP/1.1 200 OK",
        "suggestion": None,
        "technical_detail": "",
        "check_duration_ms": 12.0,
        "telegram_probe_duration_ms": 5.0,
    }
    first = asyncio.run(
        coordinator._async_update_data_locked(
            prechecked_statuses={"primary.example": dict(success_status)}
        )
    )
    first_row = first["servers"][0]
    last_success = first_row["last_success_at"]
    assert first_row["last_probe_at"] is not None
    assert last_success is not None
    assert first["last_probe_at"] is not None

    failure_status = {
        **success_status,
        "state": "ssh_connect_timeout",
        "ssh": False,
        "telegram": False,
        "error_code": "ssh_connect_timeout",
        "detail": "SSH connection timed out.",
        "technical_detail": "root@primary.example: connect timed out",
    }
    second = asyncio.run(
        coordinator._async_update_data_locked(
            prechecked_statuses={"primary.example": failure_status}
        )
    )
    second_row = second["servers"][0]

    assert second_row["last_probe_at"] is not None
    assert second_row["last_success_at"] == last_success
    assert second_row["last_failure_at"] is not None
    assert second_row["last_failure_code"] == "ssh_connect_timeout"


def test_successful_active_probe_updates_global_last_success(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator.servers = ["primary.example"]
    coordinator._active_host = "primary.example"
    coordinator._active_process = types.SimpleNamespace(returncode=None, pid=123)
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._check_active = AsyncMock(
        return_value={
            "host": "primary.example",
            "label": "VPS 1",
            "priority": 1,
            "state": "telegram_available",
            "ssh": True,
            "telegram": True,
            "error_code": None,
            "detail": "HTTP/1.1 200 OK",
            "suggestion": None,
            "technical_detail": "",
            "check_duration_ms": 12.0,
            "telegram_probe_duration_ms": 5.0,
        }
    )

    data = asyncio.run(coordinator._async_update_data_locked(prechecked_statuses={}))

    assert data["last_probe_at"] is not None
    assert data["last_success_at"] == data["last_probe_at"]
    assert data["servers"][0]["last_success_at"] == data["last_probe_at"]

def test_switch_to_records_structured_failover_reason(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._active_host = "primary.example"
    coordinator._active_process = types.SimpleNamespace(returncode=None, pid=123)

    async def stop_active() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def start_active(host: str) -> bool:
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(returncode=None, pid=456)
        return True

    coordinator._stop_active = AsyncMock(side_effect=stop_active)
    coordinator._start_active = AsyncMock(side_effect=start_active)

    assert asyncio.run(
        coordinator._switch_to(
            "backup.example",
            reason="automatic_failover",
            failure_reason="ssh_connect_timeout",
        )
    ) is True

    assert coordinator._last_switch_reason == "automatic_failover"
    assert coordinator._last_switch_from == "primary.example"
    assert coordinator._last_switch_to == "backup.example"
    assert coordinator._last_failover_reason == "ssh_connect_timeout"
    assert coordinator._last_failover_from == "primary.example"
    assert coordinator._last_failover_to == "backup.example"
    assert coordinator._last_failover_at is not None


def test_failed_restart_does_not_retry_same_vps_as_restoration(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, coordinator
    )
    coordinator._active_process = types.SimpleNamespace(returncode=1, pid=123)

    async def stop_active() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    coordinator._stop_active = AsyncMock(side_effect=stop_active)
    coordinator._start_active = AsyncMock(return_value=False)

    assert asyncio.run(coordinator._switch_to("primary.example")) is False

    coordinator._stop_active.assert_awaited_once()
    coordinator._start_active.assert_awaited_once_with("primary.example")
    assert coordinator._active_host is None
    assert coordinator._switch_state == "error"
    assert coordinator._switch_detail == (
        "Не удалось подключиться к VPS primary.example; активный туннель отсутствует."
    )


def test_failed_failover_and_failed_restore_leave_no_false_active_state(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    attempts: list[str] = []

    async def stop_old() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def fail_start(host: str) -> bool:
        attempts.append(host)
        return False

    coordinator._stop_active.side_effect = stop_old
    coordinator._start_active.side_effect = fail_start

    assert asyncio.run(coordinator._switch_to("backup.example")) is False
    assert attempts == ["backup.example", "primary.example"]
    assert coordinator._active_host is None
    assert coordinator._active_process is None
    coordinator._set_switch_state.assert_any_call(
        "error",
        "backup.example",
        "Не удалось переключиться на backup.example и восстановить прежний VPS primary.example.",
    )


def test_start_active_refuses_known_port_conflict_without_spawning_ssh(
    coordinator_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._start_active = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._start_active, coordinator
    )
    coordinator._active_process = None
    coordinator._active_host = None
    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock(
            side_effect=lambda function, *args: function(*args)
        )
    )
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._recover_stale_active_process = AsyncMock(return_value=True)
    coordinator._handle_host_key_mismatch = AsyncMock()
    coordinator._set_last_error = Mock()
    coordinator._start_forward = AsyncMock()

    def port_is_busy(host: str, port: int) -> None:
        raise OSError(f"{host}:{port} is already occupied by another process")

    monkeypatch.setattr(coordinator_module, "_assert_local_port_free", port_is_busy)

    assert asyncio.run(coordinator._start_active("backup.example")) is False
    coordinator._start_forward.assert_not_awaited()
    coordinator._set_last_error.assert_called_once()
    assert coordinator._active_process is None
    assert coordinator._active_host is None



def test_start_active_fails_closed_when_stale_process_cannot_be_stopped(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._start_active = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._start_active, coordinator
    )
    coordinator._active_process = None
    coordinator._active_host = None
    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock()
    )
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._recover_stale_active_process = AsyncMock(return_value=False)
    coordinator._set_last_error = Mock()
    coordinator._start_forward = AsyncMock()

    assert asyncio.run(coordinator._start_active("backup.example")) is False
    coordinator._recover_stale_active_process.assert_awaited_once()
    coordinator._start_forward.assert_not_awaited()
    coordinator._set_last_error.assert_called_once()
    assert coordinator._active_process is None
    assert coordinator._active_host is None


def test_stop_active_preserves_recovery_record_if_child_may_still_run(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._stop_active = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._stop_active, coordinator
    )
    process = types.SimpleNamespace(returncode=None, pid=456)
    coordinator._active_process = process
    coordinator._active_host = "primary.example"
    coordinator._active_process_store = types.SimpleNamespace(
        async_remove=AsyncMock()
    )
    coordinator._stop_process = AsyncMock()
    coordinator._set_last_error = Mock()

    assert asyncio.run(coordinator._stop_active()) is False

    coordinator._stop_process.assert_awaited_once_with(process)
    coordinator._active_process_store.async_remove.assert_not_awaited()
    assert coordinator._active_process is process
    assert coordinator._active_host == "primary.example"
    coordinator._set_last_error.assert_called_once()


def test_stop_active_removes_recovery_record_only_after_child_exits(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._stop_active = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._stop_active, coordinator
    )
    process = types.SimpleNamespace(returncode=0, pid=456)
    coordinator._active_process = process
    coordinator._active_host = "primary.example"
    coordinator._active_process_store = types.SimpleNamespace(
        async_remove=AsyncMock()
    )
    coordinator._stop_process = AsyncMock()

    assert asyncio.run(coordinator._stop_active()) is True

    coordinator._active_process_store.async_remove.assert_awaited_once()
    assert coordinator._active_process is None
    assert coordinator._active_host is None



def test_dead_active_tunnel_uses_healthy_backup_if_same_vps_cannot_restart(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._active_host = "primary.example"
    coordinator._active_process = types.SimpleNamespace(returncode=1, pid=123)
    coordinator._primary_healthy_since = None
    coordinator._manual_server = None
    coordinator._server_error_signatures = {}
    coordinator._pending_host_keys = {}
    coordinator._last_error = None
    coordinator._last_error_info = None
    coordinator._last_error_signature = None
    coordinator._switch_state = "idle"
    coordinator._switch_target = None
    coordinator._switch_detail = None
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._update_outage_notification = AsyncMock()
    coordinator._clear_last_error = Mock()
    coordinator._outage_tracker = types.SimpleNamespace(
        update=Mock(return_value=None)
    )

    def healthy_status(host: str, index: int) -> dict[str, object]:
        return {
            "host": host,
            "label": "Основной" if index == 0 else "Резервный №1",
            "priority": index + 1,
            "ssh": True,
            "telegram": True,
            "state": "telegram_available",
            "detail": "HTTP/1.1 200 OK",
            "error_code": None,
            "suggestion": None,
            "technical_detail": None,
            "telegram_probe_duration_ms": 10.0,
            "check_duration_ms": 20.0,
        }

    coordinator._probe_server = AsyncMock(side_effect=healthy_status)
    coordinator._check_active = AsyncMock(
        return_value=healthy_status("backup.example", 1)
    )
    switch_attempts: list[str] = []

    async def switch(host: str, **_kwargs: object) -> bool:
        switch_attempts.append(host)
        if host == "primary.example":
            # Simulate both the first restart and restoration attempt failing.
            coordinator._active_host = None
            coordinator._active_process = None
            return False
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(
            returncode=None, pid=456
        )
        coordinator._primary_healthy_since = None
        return True

    coordinator._switch_to = AsyncMock(side_effect=switch)

    data = asyncio.run(coordinator._async_update_data_locked())

    assert switch_attempts == ["primary.example", "backup.example"]
    assert coordinator._active_host == "backup.example"
    assert coordinator._active_process.returncode is None
    assert data["status"] == "connected"
    assert data["active_server"] == "backup.example"
    assert data["tunnel_running"] is True
    coordinator._check_active.assert_awaited_once_with("backup.example", 1)



def test_local_socks_port_conflict_does_not_trigger_vps_failover(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._active_host = "primary.example"
    coordinator._active_process = types.SimpleNamespace(returncode=1, pid=123)
    coordinator._manual_server = None
    coordinator._server_error_signatures = {}
    coordinator._pending_host_keys = {}
    coordinator._last_error = None
    coordinator._last_error_info = None
    coordinator._last_error_signature = None
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._update_outage_notification = AsyncMock()
    coordinator._clear_last_error = Mock()
    coordinator._outage_tracker = types.SimpleNamespace(
        update=Mock(return_value=None)
    )

    def healthy_status(host: str, index: int) -> dict[str, object]:
        return {
            "host": host,
            "label": "Основной" if index == 0 else "Резервный №1",
            "priority": index + 1,
            "ssh": True,
            "telegram": True,
            "state": "telegram_available",
            "detail": "HTTP/1.1 200 OK",
            "error_code": None,
            "suggestion": None,
            "technical_detail": None,
            "telegram_probe_duration_ms": 10.0,
            "check_duration_ms": 20.0,
        }

    coordinator._probe_server = AsyncMock(side_effect=healthy_status)
    coordinator._check_active = AsyncMock()
    switch_attempts: list[str] = []

    async def fail_for_port_conflict(
        host: str, **_kwargs: object
    ) -> bool:
        switch_attempts.append(host)
        coordinator._active_host = None
        coordinator._active_process = None
        coordinator._last_error = "Локальный SOCKS5-порт уже занят"
        coordinator._last_error_info = {"code": "socks_port_in_use"}
        return False

    coordinator._switch_to = AsyncMock(side_effect=fail_for_port_conflict)

    data = asyncio.run(coordinator._async_update_data_locked())

    assert switch_attempts == ["primary.example"]
    assert coordinator._active_host is None
    assert data["status"] == "disconnected"
    assert data["tunnel_running"] is False
    assert data["last_error_code"] == "socks_port_in_use"
    coordinator._check_active.assert_not_awaited()



def test_automatic_failover_waits_for_threshold_then_switches_to_backup(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._consecutive_failures = 0
    coordinator._primary_healthy_since = None
    coordinator._manual_server = None
    coordinator._server_error_signatures = {}
    coordinator._pending_host_keys = {}
    coordinator._last_error = None
    coordinator._last_error_info = None
    coordinator._last_error_signature = None
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._update_outage_notification = AsyncMock()
    coordinator._set_last_error = Mock()
    coordinator._clear_last_error = Mock()
    coordinator._outage_tracker = types.SimpleNamespace(
        update=Mock(return_value=None)
    )

    primary_failure = {
        "host": "primary.example",
        "label": "Основной",
        "priority": 1,
        "ssh": True,
        "telegram": False,
        "state": "telegram_timeout",
        "detail": "Telegram probe timed out",
        "error_code": "telegram_timeout",
        "suggestion": "Check the VPS network",
        "technical_detail": "timeout",
        "telegram_probe_duration_ms": 8000.0,
        "check_duration_ms": 8010.0,
    }
    backup_healthy = {
        "host": "backup.example",
        "label": "Резервный №1",
        "priority": 2,
        "ssh": True,
        "telegram": True,
        "state": "telegram_available",
        "detail": "HTTP/1.1 200 OK",
        "error_code": None,
        "suggestion": None,
        "technical_detail": None,
        "telegram_probe_duration_ms": 10.0,
        "check_duration_ms": 20.0,
    }
    coordinator._check_active = AsyncMock(
        side_effect=[
            primary_failure,
            primary_failure,
            backup_healthy,
        ]
    )
    coordinator._probe_server = AsyncMock(return_value=backup_healthy)
    switch_attempts: list[str] = []

    async def switch(host: str, **_kwargs: object) -> bool:
        switch_attempts.append(host)
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(
            returncode=None, pid=456
        )
        return True

    coordinator._switch_to = AsyncMock(side_effect=switch)

    first = asyncio.run(coordinator._async_update_data_locked())
    assert first["active_server"] == "primary.example"
    assert first["status"] == "degraded"
    assert coordinator._consecutive_failures == 1
    assert switch_attempts == []

    second = asyncio.run(coordinator._async_update_data_locked())
    assert switch_attempts == ["backup.example"]
    assert second["active_server"] == "backup.example"
    assert second["status"] == "connected"
    assert second["tunnel_running"] is True



def test_stop_process_finishes_cleanup_before_propagating_cancellation(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._forward_stderr_tasks = {}
    coordinator._forward_stderr_buffers = {}
    coordinator._stop_process = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._stop_process, coordinator
    )
    coordinator._stop_process_impl = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._stop_process_impl, coordinator
    )
    wait_started = asyncio.Event()
    allow_exit = asyncio.Event()

    class BlockingProcess:
        pid = 321
        returncode: int | None = None
        stderr = None

        def terminate(self) -> None:
            return None

        async def wait(self) -> int:
            wait_started.set()
            await allow_exit.wait()
            self.returncode = 0
            return 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    process = BlockingProcess()

    async def cancel_during_cleanup() -> None:
        task = asyncio.create_task(coordinator._stop_process(process))
        await wait_started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        # Repeated cancellation must not interrupt the shielded cleanup task.
        allow_exit.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_during_cleanup())
    assert process.returncode == 0


def test_recovery_keeps_record_when_live_process_identity_is_unverifiable(
    coordinator_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._recover_stale_active_process = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._recover_stale_active_process,
        coordinator,
    )
    coordinator.known_hosts = "/config/zvertelegram_known_hosts"
    argv = [
        "ssh",
        "-N",
        "-D",
        "127.0.0.1:1081",
        "-o",
        f"UserKnownHostsFile={coordinator.known_hosts}",
        "root@primary.example",
    ]
    record = {
        "pid": 123,
        "start_time": "98765",
        "host": "primary.example",
        "username": "root",
        "bind_host": "127.0.0.1",
        "port": 1081,
        "argv": argv,
    }
    coordinator._active_process_store = types.SimpleNamespace(
        async_load=AsyncMock(return_value=record),
        async_remove=AsyncMock(),
    )
    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock(
            side_effect=lambda function, *args: function(*args)
        )
    )
    monkeypatch.setattr(
        coordinator_module,
        "process_identity_matches",
        lambda *_args: None,
    )

    assert asyncio.run(coordinator._recover_stale_active_process()) is False
    coordinator._active_process_store.async_remove.assert_not_awaited()



def test_temporary_probe_rejects_listener_not_owned_by_its_ssh_process(
    coordinator_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._probe_server = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._probe_server, coordinator
    )
    process = types.SimpleNamespace(pid=321, returncode=None)
    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock(
            side_effect=lambda function, *args: function(*args)
        )
    )
    coordinator._start_forward = AsyncMock(return_value=process)
    coordinator._wait_for_listener = AsyncMock(return_value=(True, None))
    coordinator._handle_host_key_mismatch = AsyncMock()
    coordinator._stop_process = AsyncMock()
    coordinator._telegram_probe = AsyncMock(return_value=(True, "HTTP/1.1 200 OK"))
    probe_module = sys.modules[coordinator_module.ServerProbe.__module__]
    monkeypatch.setattr(probe_module, "_free_local_port", lambda: 12345)
    monkeypatch.setattr(probe_module, "process_owns_listener", lambda *_args: False)
    monkeypatch.setattr(probe_module, "find_listener_processes", lambda *_args: [
        {"pid": 999, "command": "foreign-proxy"}
    ])
    result = asyncio.run(coordinator._probe_server("backup.example", 1))

    assert result["error_code"] == "socks_port_in_use"
    assert result["telegram"] is False
    coordinator._telegram_probe.assert_not_awaited()
    coordinator._stop_process.assert_awaited_once_with(process)



def test_switch_aborts_if_previous_ssh_process_cannot_be_stopped(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, coordinator
    )
    coordinator._stop_active = AsyncMock(return_value=False)
    coordinator._start_active = AsyncMock(return_value=True)
    coordinator._last_error_info = {
        "code": "integration_internal_error",
        "message": "SSH process could not be stopped",
        "technical_detail": "permission denied",
    }

    assert asyncio.run(
        coordinator._switch_to("backup.example", reason="manual")
    ) is False

    coordinator._stop_active.assert_awaited_once()
    coordinator._start_active.assert_not_awaited()
    assert coordinator._active_host == "primary.example"
    assert coordinator._active_process is not None
    assert coordinator._switch_state == "error"
    coordinator._publish_notification.assert_called_once()



def test_repeated_shutdown_retries_ssh_cleanup_without_repeating_parent_shutdown(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._pending_host_keys = {}
    coordinator._operation_lock = asyncio.Lock()
    coordinator._stop_active = AsyncMock(side_effect=[False, True])

    async def shutdown_twice() -> None:
        await coordinator.async_shutdown()
        await coordinator.async_shutdown()

    asyncio.run(shutdown_twice())

    assert coordinator._shutdown is True
    assert coordinator._stop_active.await_count == 2



def test_start_active_refuses_to_spawn_ssh_when_procfs_is_unavailable(
    coordinator_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._start_active = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._start_active, coordinator
    )
    coordinator._active_process = None
    coordinator._active_host = None
    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock(
            side_effect=lambda function, *args: function(*args)
        )
    )
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._recover_stale_active_process = AsyncMock(return_value=True)
    coordinator._handle_host_key_mismatch = AsyncMock()
    coordinator._set_last_error = Mock()
    coordinator._start_forward = AsyncMock()

    monkeypatch.setattr(coordinator_module, "read_process_identity", lambda *_args: None)

    assert asyncio.run(coordinator._start_active("backup.example")) is False
    coordinator._start_forward.assert_not_awaited()
    coordinator._set_last_error.assert_called_once()



def test_failed_failback_waits_for_a_new_stability_window(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._active_host = "backup.example"
    coordinator._active_process = types.SimpleNamespace(returncode=None, pid=456)
    coordinator._primary_healthy_since = (
        coordinator_module.time.monotonic()
        - coordinator_module.FAILBACK_STABLE_SECONDS
        - 1
    )
    coordinator._manual_server = None
    coordinator._server_error_signatures = {}
    coordinator._pending_host_keys = {}
    coordinator._last_error = None
    coordinator._last_error_info = None
    coordinator._last_error_signature = None
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._prepare_known_hosts = AsyncMock()
    coordinator._update_outage_notification = AsyncMock()
    coordinator._clear_last_error = Mock()
    coordinator._outage_tracker = types.SimpleNamespace(
        update=Mock(return_value=None)
    )

    primary_healthy = {
        "host": "primary.example",
        "label": "Основной",
        "priority": 1,
        "ssh": True,
        "telegram": True,
        "state": "telegram_available",
        "detail": "HTTP/1.1 200 OK",
        "error_code": None,
        "suggestion": None,
        "technical_detail": None,
        "telegram_probe_duration_ms": 10.0,
        "check_duration_ms": 20.0,
    }
    backup_healthy = {
        **primary_healthy,
        "host": "backup.example",
        "label": "Резервный №1",
        "priority": 2,
    }
    coordinator._probe_server = AsyncMock(return_value=primary_healthy)
    coordinator._check_active = AsyncMock(return_value=backup_healthy)
    coordinator._switch_to = AsyncMock(return_value=False)

    asyncio.run(coordinator._async_update_data_locked())
    first_attempt_time = coordinator._primary_healthy_since
    asyncio.run(coordinator._async_update_data_locked())

    coordinator._switch_to.assert_awaited_once_with(
        "primary.example", reason="primary_recovered"
    )
    assert first_attempt_time is not None
    assert coordinator._primary_healthy_since >= first_attempt_time
    assert coordinator._active_host == "backup.example"
    assert coordinator._active_process.returncode is None



def test_real_openssh_dynamic_forward_is_started_and_stopped(
    coordinator_module: types.ModuleType, tmp_path: Path
) -> None:
    if os.environ.get("RUN_SSH_INTEGRATION") != "1":
        pytest.skip("Run this privileged test in the dedicated OpenSSH CI job")
    sshd = shutil.which("sshd") or "/usr/sbin/sshd"
    if sys.platform != "linux" or not Path(sshd).exists() or not shutil.which("sudo"):
        pytest.skip("A privileged local OpenSSH server is required")

    username = f"zver-ssh-{uuid.uuid4().hex[:8]}"
    client_key = tmp_path / "client_key"
    host_key = tmp_path / "host_key"
    user_home = Path("/home") / username
    authorized_keys = user_home / ".ssh" / "authorized_keys"
    known_hosts = tmp_path / "known_hosts"
    pid_file = tmp_path / "sshd.pid"
    sshd_log = tmp_path / "sshd.log"
    config_file = tmp_path / "sshd_config"

    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(client_key)],
        check=True,
    )
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(host_key)],
        check=True,
    )
    known_hosts.touch(mode=0o600)
    known_hosts.chmod(0o600)

    def free_port() -> int:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            return int(listener.getsockname()[1])

    ssh_port = free_port()
    socks_port = free_port()
    while socks_port == ssh_port:
        socks_port = free_port()
    target_port = free_port()
    while target_port in {ssh_port, socks_port}:
        target_port = free_port()
    blocked_port = free_port()
    while blocked_port in {ssh_port, socks_port, target_port}:
        blocked_port = free_port()
    config_file.write_text(
        "\n".join(
            [
                f"Port {ssh_port}",
                "ListenAddress 127.0.0.1",
                f"HostKey {host_key}",
                f"PidFile {pid_file}",
                f"AuthorizedKeysFile {authorized_keys}",
                "PasswordAuthentication no",
                "KbdInteractiveAuthentication no",
                "UsePAM no",
                "PermitRootLogin no",
                "PubkeyAuthentication yes",
                "AuthenticationMethods publickey",
                "StrictModes no",
                f"AllowUsers {username}",
                "AllowTcpForwarding local",
                "AllowStreamLocalForwarding no",
                "GatewayPorts no",
                f"PermitOpen 127.0.0.1:{target_port}",
                "PermitTTY no",
                "X11Forwarding no",
                "AllowAgentForwarding no",
                "PermitTunnel no",
                "UseDNS no",
                "LogLevel ERROR",
                "",
            ]
        ),
        encoding="utf-8",
    )

    subprocess.run(["sudo", "-n", "mkdir", "-p", "/run/sshd"], check=True)
    subprocess.run(["sudo", "-n", sshd, "-t", "-f", str(config_file)], check=True)

    try:
        subprocess.run(
            ["sudo", "-n", "useradd", "--create-home", "--shell", "/usr/sbin/nologin", username],
            check=True,
        )
        password_hash = subprocess.run(
            ["openssl", "passwd", "-6", uuid.uuid4().hex],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        subprocess.run(
            ["sudo", "-n", "usermod", "-p", password_hash, username], check=True
        )
        subprocess.run(
            [
                "sudo",
                "-n",
                "install",
                "-d",
                "-o",
                username,
                "-g",
                username,
                "-m",
                "700",
                str(authorized_keys.parent),
            ],
            check=True,
        )
        public_key = client_key.with_suffix(".pub").read_text(encoding="utf-8").strip()
        restricted_authorized_keys = tmp_path / "authorized_keys"
        restricted_authorized_keys.write_text(
            f'restrict,port-forwarding,permitopen="127.0.0.1:{target_port}" {public_key}\n',
            encoding="utf-8",
        )
        subprocess.run(
            [
                "sudo",
                "-n",
                "install",
                "-o",
                username,
                "-g",
                username,
                "-m",
                "600",
                str(restricted_authorized_keys),
                str(authorized_keys),
            ],
            check=True,
        )
        subprocess.run(
            ["sudo", "-n", sshd, "-E", str(sshd_log), "-f", str(config_file)],
            check=True,
        )
        subprocess.run(
            ["sudo", "-n", "chmod", "644", str(sshd_log)], check=False
        )

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if pid_file.exists():
                try:
                    with socket.create_connection(
                        ("127.0.0.1", ssh_port), timeout=0.2
                    ):
                        break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            pytest.fail("The temporary OpenSSH server did not start")

        first_contact = subprocess.run(
            [
                "ssh",
                "-F",
                "/dev/null",
                "-N",
                "-D",
                f"127.0.0.1:{socks_port}",
                "-i",
                str(client_key),
                "-p",
                str(ssh_port),
                "-o",
                "BatchMode=yes",
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                f"UserKnownHostsFile={known_hosts}",
                "-o",
                "GlobalKnownHostsFile=/dev/null",
                "-o",
                "ConnectTimeout=5",
                f"{username}@127.0.0.1",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert first_contact.returncode != 0
        assert "host key is known for" in first_contact.stderr.lower()
        assert known_hosts.read_text(encoding="utf-8") == ""

        scanned_host_key = subprocess.run(
            [
                "ssh-keyscan",
                "-T",
                "8",
                "-p",
                str(ssh_port),
                "-t",
                "ed25519",
                "127.0.0.1",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert scanned_host_key.stdout.strip()
        known_hosts.write_text(scanned_host_key.stdout, encoding="utf-8")
        known_hosts.chmod(0o600)

        coordinator = _bare_coordinator(coordinator_module)
        coordinator.servers = ["127.0.0.1"]
        coordinator._active_host = None
        coordinator._active_process = None
        coordinator.private_key = str(client_key)
        coordinator.username = username
        coordinator.ssh_port = ssh_port
        coordinator.known_hosts = str(known_hosts)
        coordinator.socks_host = "127.0.0.1"
        coordinator.socks_port = socks_port
        coordinator._forward_stderr_tasks = {}
        coordinator._forward_stderr_buffers = {}
        coordinator.hass = types.SimpleNamespace(
            async_add_executor_job=AsyncMock(
                side_effect=lambda function, *args: function(*args)
            )
        )
        coordinator._active_process_store = types.SimpleNamespace(
            async_load=AsyncMock(return_value=None),
            async_save=AsyncMock(),
            async_remove=AsyncMock(),
        )
        coordinator._recover_stale_active_process = types.MethodType(
            coordinator_module.TunnelManagerCoordinator._recover_stale_active_process,
            coordinator,
        )
        coordinator._start_active = types.MethodType(
            coordinator_module.TunnelManagerCoordinator._start_active, coordinator
        )
        coordinator._start_forward = types.MethodType(
            coordinator_module.TunnelManagerCoordinator._start_forward, coordinator
        )
        original_ssh_args = coordinator._ssh_args

        def verbose_ssh_args(host: str, dynamic_forward: str) -> list[str]:
            args = original_ssh_args(host, dynamic_forward)
            args.insert(1, "-vvv")
            return args

        coordinator._ssh_args = verbose_ssh_args
        coordinator._wait_for_listener = types.MethodType(
            coordinator_module.TunnelManagerCoordinator._wait_for_listener, coordinator
        )
        coordinator._stop_process = types.MethodType(
            coordinator_module.TunnelManagerCoordinator._stop_process, coordinator
        )
        coordinator._stop_active = types.MethodType(
            coordinator_module.TunnelManagerCoordinator._stop_active, coordinator
        )
        coordinator._handle_host_key_mismatch = AsyncMock()
        coordinator._set_last_error = Mock()
        coordinator._clear_last_error = Mock()

        tls_key = tmp_path / "tls_key"
        tls_cert = tmp_path / "tls_cert"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(tls_key),
                "-out",
                str(tls_cert),
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        async def exercise_tunnel() -> None:
            server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_context.load_cert_chain(
                certfile=str(tls_cert), keyfile=str(tls_key)
            )
            client_context = ssl.create_default_context(cafile=str(tls_cert))

            async def tls_handler(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                try:
                    request = await reader.readuntil(b"\r\n\r\n")
                    assert request.startswith(b"HEAD / HTTP/1.1")
                    writer.write(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Length: 0\r\n"
                        b"Connection: close\r\n\r\n"
                    )
                    await writer.drain()
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except (ConnectionError, ssl.SSLError):
                        pass

            tls_server = await asyncio.start_server(
                tls_handler,
                "127.0.0.1",
                target_port,
                ssl=server_context,
            )
            assert int(tls_server.sockets[0].getsockname()[1]) == target_port

            async def probe_tls(
                proxy_host: str, proxy_port: int
            ) -> tuple[bool, str]:
                return await asyncio.to_thread(
                    coordinator_module.probe._probe_telegram_via_socks,
                    proxy_host,
                    proxy_port,
                    "127.0.0.1",
                    target_port,
                    client_context,
                )

            coordinator._telegram_probe = probe_tls
            try:
                started = await coordinator._start_active("127.0.0.1")
                if not started:
                    pytest.fail(
                        f"Real SSH/TLS tunnel startup failed: {coordinator._set_last_error.call_args}; "
                        f"sshd log: {sshd_log.read_text(encoding='utf-8') if sshd_log.exists() else 'missing'}"
                    )
                process = coordinator._active_process
                assert process is not None and process.returncode is None
                assert coordinator._active_host == "127.0.0.1"
                assert coordinator_module.process_owns_listener(
                    process.pid, "127.0.0.1", socks_port
                )
                allowed_probe = await probe_tls("127.0.0.1", socks_port)
                assert allowed_probe[0] is True, allowed_probe
                blocked_local_probe = await asyncio.to_thread(
                    coordinator_module.probe._probe_telegram_via_socks,
                    "127.0.0.1",
                    socks_port,
                    "127.0.0.1",
                    blocked_port,
                    client_context,
                )
                assert blocked_local_probe[0] is False
                assert blocked_local_probe[1]
                blocked_probe = await asyncio.to_thread(
                    coordinator_module.probe._probe_telegram_via_socks,
                    "127.0.0.1",
                    socks_port,
                    "api.telegram.org",
                    443,
                    client_context,
                )
                assert blocked_probe[0] is False
                assert blocked_probe[1]
                assert await coordinator._stop_active() is True
                assert process.returncode is not None
                assert coordinator._active_process_store.async_remove.await_count == 1

                # A foreign listener on the fixed endpoint must block restart
                # without being terminated or overwritten by another SSH child.
                with socket.socket() as foreign_listener:
                    foreign_listener.setsockopt(
                        socket.SOL_SOCKET, socket.SO_REUSEADDR, 1
                    )
                    foreign_listener.bind(("127.0.0.1", socks_port))
                    foreign_listener.listen()
                    assert await coordinator._start_active("127.0.0.1") is False
                    assert foreign_listener.fileno() >= 0
                    assert coordinator._active_process is None
                    assert coordinator._active_process_store.async_save.await_count == 1
            finally:
                if coordinator._active_process is not None:
                    await coordinator._stop_active()
                tls_server.close()
                await tls_server.wait_closed()

        asyncio.run(exercise_tunnel())
    finally:
        if pid_file.exists():
            try:
                sshd_pid = pid_file.read_text(encoding="ascii").strip()
                if sshd_pid.isdigit():
                    subprocess.run(
                        ["sudo", "-n", "kill", "-TERM", sshd_pid], check=False
                    )
                    for _attempt in range(50):
                        if not Path(f"/proc/{sshd_pid}").exists():
                            break
                        time.sleep(0.1)
            except OSError:
                pass
        subprocess.run(["sudo", "-n", "userdel", "-r", username], check=False)



def test_telegram_probe_retries_transient_socks_startup_failure(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    probe = coordinator_module.ServerProbe(coordinator)
    coordinator._telegram_probe = AsyncMock(
        side_effect=[
            ConnectionError("SOCKS5 peer closed during method negotiation"),
            (True, "SOCKS5 echo verified"),
        ]
    )

    result = asyncio.run(probe._probe_telegram_with_retry("127.0.0.1", 1081))

    assert result == (True, "SOCKS5 echo verified")
    assert coordinator._telegram_probe.await_count == 2


def test_telegram_probe_does_not_retry_permanent_tls_failure(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    probe = coordinator_module.ServerProbe(coordinator)
    coordinator._telegram_probe = AsyncMock(
        return_value=(False, "TLS certificate verification failed")
    )

    result = asyncio.run(probe._probe_telegram_with_retry("127.0.0.1", 1081))

    assert result == (False, "TLS certificate verification failed")
    coordinator._telegram_probe.assert_awaited_once()



def test_telegram_probe_stops_retrying_when_ssh_process_exits(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    probe = coordinator_module.ServerProbe(coordinator)
    coordinator._telegram_probe = AsyncMock(
        side_effect=ConnectionError("SOCKS5 peer closed during method negotiation")
    )
    process = types.SimpleNamespace(returncode=255)

    result = asyncio.run(
        probe._probe_telegram_with_retry("127.0.0.1", 1081, process)
    )

    assert result[0] is False
    coordinator._telegram_probe.assert_awaited_once()


def test_ssh_arguments_ignore_user_ssh_configuration(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator.username = "root"
    coordinator.private_key = "/config/ssh/test_key"
    coordinator.ssh_port = 2222
    coordinator.known_hosts = "/config/known_hosts"

    args = coordinator._ssh_args("vps.example", "127.0.0.1:1081")

    assert args[:4] == ["ssh", "-F", "/dev/null", "-N"]


@pytest.mark.parametrize(
    ("active_host", "manual_server", "expected_host"),
    [
        ("primary.example", "backup.example", "primary.example"),
        (None, "backup.example", "backup.example"),
        (None, None, "primary.example"),
    ],
)
def test_restart_tunnel_uses_active_then_manual_then_primary_vps(
    coordinator_module: types.ModuleType,
    active_host: str | None,
    manual_server: str | None,
    expected_host: str,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator.servers = ["primary.example", "backup.example"]
    coordinator._active_host = active_host
    coordinator._manual_server = manual_server
    coordinator._operation_lock = asyncio.Lock()
    coordinator._shutdown = False
    coordinator._stop_active = AsyncMock(return_value=True)
    coordinator._start_active = AsyncMock(return_value=True)
    coordinator.async_request_refresh = AsyncMock()
    coordinator._last_error = None
    coordinator.socks_host = "127.0.0.1"
    coordinator.socks_port = 1081
    coordinator._start_backoff.record_failure(
        expected_host, base_delay=30, max_delay=300
    )
    coordinator._start_backoff.record_failure(
        expected_host, base_delay=30, max_delay=300
    )

    succeeded = asyncio.run(coordinator.async_restart_tunnel())

    assert succeeded
    coordinator._stop_active.assert_awaited_once_with()
    coordinator._start_active.assert_awaited_once_with(expected_host)
    coordinator.async_request_refresh.assert_awaited_once_with()
    assert coordinator._start_backoff.failure_count(expected_host) == 0
    assert coordinator._start_retry_remaining(expected_host) == 0

@pytest.mark.parametrize(
    ("reply", "expected_valid"),
    [
        (b"\x05\x00\x00\x01", True),
        (b"\x04\x00\x00\x01", False),
        (b"\x05\x00\x01\x01", False),
        (b"\x05\x05\x00\x01", False),
        (b"\x05\x00\x00\x09", False),
    ],
)
def test_socks5_connect_reply_header_is_validated(
    coordinator_module: types.ModuleType,
    reply: bytes,
    expected_valid: bool,
) -> None:
    valid, _error = coordinator_module.probe._validate_socks5_connect_reply(reply)
    assert valid is expected_valid


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (b"HTTP/1.1 200 OK\r\n", "HTTP/1.1 200 OK"),
        (b"HTTP/1.0 404 Not Found\r\n", "HTTP/1.0 404 Not Found"),
        (b"HTTP/1.1 503\r\n", "HTTP/1.1 503"),
        (b"HTTP/1.1 199 Early Hint\r\n", None),
        (b"HTTP/1.1 700 Invalid\r\n", None),
        (b"HTTP/1.1 abc Invalid\r\n", None),
        (b"HTTP/2 200 OK\r\n", None),
        (b"HTTP/1.1 200 OK\n", None),
        (b"HTTP/1.1 200", None),
        (b"not an HTTP response\r\n", None),
    ],
)
def test_http_probe_requires_a_complete_valid_status_line(
    coordinator_module: types.ModuleType,
    response: bytes,
    expected: str | None,
) -> None:
    assert coordinator_module.probe._parse_http_status_line(response) == expected

@pytest.mark.parametrize(
    ("reason", "expected_failovers"),
    [("automatic", 1), ("manual", 0)],
)
def test_failover_counter_excludes_manual_switches(
    coordinator_module: types.ModuleType,
    reason: str,
    expected_failovers: int,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, coordinator
    )

    async def stop_active() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def start_active(host: str) -> bool:
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(returncode=None, pid=456)
        return True

    coordinator._stop_active = AsyncMock(side_effect=stop_active)
    coordinator._start_active = AsyncMock(side_effect=start_active)

    assert asyncio.run(coordinator._switch_to("backup.example", reason=reason))
    assert coordinator._switch_count == 1
    assert coordinator._failover_count == expected_failovers


def test_failed_restore_records_backoff_for_both_vps(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._switch_to = types.MethodType(
        coordinator_module.TunnelManagerCoordinator._switch_to, coordinator
    )

    async def stop_active() -> bool:
        coordinator._active_host = None
        coordinator._active_process = None
        return True

    async def fail_start(host: str) -> bool:
        coordinator._last_error_info = {"code": "ssh_connection_timeout"}
        return False

    coordinator._stop_active = AsyncMock(side_effect=stop_active)
    coordinator._start_active = AsyncMock(side_effect=fail_start)

    assert asyncio.run(coordinator._switch_to("backup.example")) is False
    assert coordinator._start_backoff.failure_count("backup.example") == 1
    assert coordinator._start_backoff.failure_count("primary.example") == 1


def test_manual_tunnel_restart_records_backoff_when_start_fails(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._operation_lock = asyncio.Lock()
    coordinator._active_host = None
    coordinator._manual_server = "backup.example"
    coordinator._stop_active = AsyncMock(return_value=True)

    async def fail_start(host: str) -> bool:
        coordinator._last_error_info = {"code": "ssh_connection_timeout"}
        coordinator._last_error = "SSH connection timed out"
        return False

    coordinator._start_active = AsyncMock(side_effect=fail_start)
    coordinator.async_request_refresh = AsyncMock()

    assert asyncio.run(coordinator.async_restart_tunnel()) is False
    coordinator._start_active.assert_awaited_once_with("backup.example")
    assert coordinator._start_backoff.failure_count("backup.example") == 1
    assert coordinator._start_retry_remaining("backup.example") > 0



def test_manual_diagnostics_does_not_hold_tunnel_operation_lock(
    coordinator_module: types.ModuleType, tmp_path: Path
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._operation_lock = asyncio.Lock()
    coordinator._manual_diagnostics_lock = asyncio.Lock()
    coordinator.data = None
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("existing-host-key\\n", encoding="utf-8")
    coordinator.known_hosts = str(known_hosts)
    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock(
            side_effect=lambda function, *args: function(*args)
        )
    )
    coordinator._prepare_known_hosts = AsyncMock()
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()
    diagnostic_paths: list[str] = []
    mismatch_flags: list[bool] = []

    async def probe(
        host: str,
        index: int,
        *,
        known_hosts_file: str | None = None,
        handle_host_key_mismatch: bool = True,
    ) -> dict[str, object]:
        diagnostic_paths.append(str(known_hosts_file))
        mismatch_flags.append(handle_host_key_mismatch)
        if index == 0:
            probe_started.set()
            await release_probe.wait()
        return {
            "host": host,
            "label": "Основной" if index == 0 else f"Резервный №{index}",
            "priority": index + 1,
            "ssh": True,
            "telegram": True,
            "state": "telegram_available",
        }

    coordinator._probe_server = AsyncMock(side_effect=probe)

    async def exercise() -> None:
        task = asyncio.create_task(coordinator.async_run_diagnostics())
        await asyncio.wait_for(probe_started.wait(), timeout=2)
        # Control operations can acquire the shared lock while diagnostics waits.
        await asyncio.wait_for(coordinator._operation_lock.acquire(), timeout=0.2)
        coordinator._operation_lock.release()
        release_probe.set()
        results = await task
        assert len(results) == 2
        assert coordinator._manual_diagnostics["state"] == "success"
        assert len(set(diagnostic_paths)) == 1
        assert diagnostic_paths[0] != str(known_hosts)
        assert not Path(diagnostic_paths[0]).exists()
        assert mismatch_flags == [False, False]
        assert known_hosts.read_text(encoding="utf-8") == "existing-host-key\\n"

    asyncio.run(exercise())


def test_background_refresh_probes_standby_vps_outside_operation_lock(
    coordinator_module: types.ModuleType, tmp_path: Path
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._operation_lock = asyncio.Lock()
    coordinator._shutdown = False
    coordinator.data = None
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("persistent-host-key\\n", encoding="utf-8")
    coordinator.known_hosts = str(known_hosts)
    coordinator._prepare_known_hosts = AsyncMock()

    async def run_executor(function: object, *args: object) -> object:
        return function(*args)  # type: ignore[operator]

    coordinator.hass = types.SimpleNamespace(
        async_add_executor_job=AsyncMock(side_effect=run_executor)
    )
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()
    probe_paths: list[str] = []

    async def probe(
        host: str,
        index: int,
        *,
        known_hosts_file: str | None = None,
        handle_host_key_mismatch: bool = True,
    ) -> dict[str, object]:
        probe_paths.append(str(known_hosts_file))
        assert host == "backup.example"
        assert index == 1
        assert handle_host_key_mismatch is False
        probe_started.set()
        await release_probe.wait()
        return {
            "host": host,
            "label": "Резервный №1",
            "priority": 2,
            "ssh": True,
            "telegram": True,
            "state": "telegram_available",
            "error_code": None,
        }

    coordinator._probe_server = AsyncMock(side_effect=probe)
    coordinator._async_update_data_locked = AsyncMock(return_value={"ok": True})

    async def exercise() -> None:
        task = asyncio.create_task(coordinator._async_update_data())
        await asyncio.wait_for(probe_started.wait(), timeout=2)

        # A manual switch/restart can acquire the shared lock while a standby
        # VPS probe is waiting for its SSH/TLS response.
        await asyncio.wait_for(coordinator._operation_lock.acquire(), timeout=0.2)
        coordinator._operation_lock.release()
        release_probe.set()

        result = await task
        assert result == {"ok": True}
        coordinator._async_update_data_locked.assert_awaited_once()
        kwargs = coordinator._async_update_data_locked.await_args.kwargs
        assert set(kwargs["prechecked_statuses"]) == {"backup.example"}
        assert len(probe_paths) == 1
        assert probe_paths[0] != str(known_hosts)
        assert not Path(probe_paths[0]).exists()
        assert known_hosts.read_text(encoding="utf-8") == "persistent-host-key\\n"

    asyncio.run(exercise())

def test_active_vps_maintenance_moves_tunnel_before_excluding_server(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._maintenance_hosts = set()
    coordinator._async_save_preferences = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator._probe_server = AsyncMock(
        return_value={"telegram": True}
    )

    async def switch(host: str, reason: str) -> bool:
        assert reason == "maintenance"
        coordinator._active_host = host
        coordinator._active_process = types.SimpleNamespace(returncode=None, pid=456)
        return True

    coordinator._switch_to = AsyncMock(side_effect=switch)

    result = asyncio.run(
        coordinator.async_set_maintenance("primary.example", True)
    )

    assert result is True
    assert coordinator._active_host == "backup.example"
    assert coordinator.is_in_maintenance("primary.example")
    coordinator._switch_to.assert_awaited_once_with(
        "backup.example", reason="maintenance"
    )
    coordinator._async_save_preferences.assert_awaited_once()
    coordinator.async_request_refresh.assert_awaited_once()


def test_active_vps_maintenance_is_rejected_without_healthy_replacement(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._maintenance_hosts = set()
    coordinator._async_save_preferences = AsyncMock()
    coordinator._probe_server = AsyncMock(
        return_value={"telegram": False}
    )

    result = asyncio.run(
        coordinator.async_set_maintenance("primary.example", True)
    )

    assert result is False
    assert coordinator._active_host == "primary.example"
    assert not coordinator.is_in_maintenance("primary.example")
    coordinator._probe_server.assert_awaited_once()
    coordinator._async_save_preferences.assert_not_awaited()



def test_record_event_fires_home_assistant_journal_event(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)

    coordinator._record_event("vps_switched", "Переключение VPS", "backup.example")

    coordinator.hass.bus.async_fire.assert_called_once()
    event_name, event_data = coordinator.hass.bus.async_fire.call_args.args
    assert event_name == "zvertelegram_socks5_vps_event"
    assert event_data["type"] == "vps_switched"
    assert event_data["message"] == "Переключение VPS"
    assert event_data["host"] == "backup.example"
    assert event_data["timestamp"]


def test_important_event_is_published_to_home_assistant_activity(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    services = types.SimpleNamespace(
        has_service=Mock(return_value=True),
        async_call=AsyncMock(),
    )
    coordinator.hass = types.SimpleNamespace(services=services)

    asyncio.run(
        coordinator._async_publish_activity(
            {"severity": "warning", "message": "Backup VPS unavailable"}
        )
    )

    services.async_call.assert_awaited_once()
    args, kwargs = services.async_call.await_args
    assert args[0:2] == ("logbook", "log")
    assert args[2]["name"] == "ZverTelegram SOCKS5 VPS"
    assert "[WARNING] Backup VPS unavailable" == args[2]["message"]
    assert kwargs == {"blocking": False}


def test_activity_failure_is_skipped_when_logbook_service_is_unavailable(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    services = types.SimpleNamespace(
        has_service=Mock(return_value=False),
        async_call=AsyncMock(),
    )
    coordinator.hass = types.SimpleNamespace(services=services)

    asyncio.run(
        coordinator._async_publish_activity(
            {"severity": "critical", "message": "Tunnel unavailable"}
        )
    )

    services.async_call.assert_not_awaited()


def test_journal_event_contains_structured_metadata_and_manual_source(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._event_log = []
    coordinator._incident_manager = coordinator_module.IncidentManager()

    coordinator._record_event(
        "vps_switched",
        "Tunnel switched to backup",
        "backup.example",
        source_override="manual",
        from_server="primary.example",
        to_server="backup.example",
        reason_code="manual",
        duration_ms=1250.0,
    )

    payload = coordinator.hass.bus.async_fire.call_args.args[1]
    assert payload["event_id"]
    assert payload["category"] == "switch"
    assert payload["severity"] == "info"
    assert payload["source"] == "manual"
    assert payload["result"] == "success"
    assert payload["host"] == "backup.example"
    assert payload["from_server"] == "primary.example"
    assert payload["to_server"] == "backup.example"
    assert payload["reason_code"] == "manual"
    assert payload["duration_ms"] == 1250.0


def test_host_key_fingerprint_is_redacted_before_event_bus_publication(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._event_log = []
    coordinator._incident_manager = coordinator_module.IncidentManager()

    coordinator._record_event(
        "host_key_verification_required",
        "Fingerprint SHA256:must-not-be-published",
        "backup.example",
    )

    payload = coordinator.hass.bus.async_fire.call_args.args[1]
    assert "must-not-be-published" not in payload["message"]
    assert payload["category"] == "security"
    assert payload["severity"] == "critical"


def test_vps_connectivity_incident_opens_after_two_failures_and_resolves(
    coordinator_module: types.ModuleType,
) -> None:
    coordinator = _bare_coordinator(coordinator_module)
    coordinator._probe_history = {}
    coordinator._server_telemetry = {}
    coordinator._event_log = []
    coordinator._incident_manager = coordinator_module.IncidentManager()

    failure = {
        "host": "backup.example",
        "telegram": False,
        "state": "telegram_timeout",
        "error_code": "telegram_timeout",
        "telegram_probe_duration_ms": 8000.0,
    }
    coordinator._record_probe_telemetry(
        dict(failure), "2027-01-01T10:00:00+00:00"
    )
    assert coordinator._event_log == []

    coordinator._record_probe_telemetry(
        dict(failure), "2027-01-01T10:01:00+00:00"
    )
    assert [event["type"] for event in coordinator._event_log] == [
        "vps_unavailable"
    ]
    assert coordinator._incident_manager.open_count == 1

    coordinator._record_probe_telemetry(
        {
            **failure,
            "telegram": True,
            "state": "telegram_available",
            "error_code": None,
            "telegram_probe_duration_ms": 45.0,
        },
        "2027-01-01T10:02:00+00:00",
    )
    assert [event["type"] for event in coordinator._event_log] == [
        "vps_unavailable",
        "vps_recovered",
    ]
    assert coordinator._incident_manager.open_count == 0
