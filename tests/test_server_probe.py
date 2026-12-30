"""Tests for the isolated temporary VPS probe service."""

from __future__ import annotations

# Ruff's import sorter classifies pytest inconsistently with test-only package stubs.
# Keep the explicit standard-library/third-party grouping below.
# ruff: noqa: I001

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest


ROOT = Path(__file__).parents[1]
PACKAGE_PATH = ROOT / "custom_components" / "zvertelegram_socks5_vps"
PACKAGE_NAME = "custom_components.zvertelegram_socks5_vps"


@pytest.fixture
def probe_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Load the service with a lightweight package, without Home Assistant."""
    root_package = types.ModuleType("custom_components")
    root_package.__path__ = [str(ROOT / "custom_components")]  # type: ignore[attr-defined]
    package = types.ModuleType(PACKAGE_NAME)
    package.__path__ = [str(PACKAGE_PATH)]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "custom_components", root_package)
    monkeypatch.setitem(sys.modules, PACKAGE_NAME, package)

    spec = importlib.util.spec_from_file_location(
        f"{PACKAGE_NAME}.server_probe", PACKAGE_PATH / "server_probe.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class _Runtime:
    def __init__(self) -> None:
        self.process = types.SimpleNamespace(pid=4242, returncode=None)
        self.hass = types.SimpleNamespace(async_add_executor_job=self._run_executor)
        self._start_forward = AsyncMock(return_value=self.process)
        self._wait_for_listener = AsyncMock(return_value=(True, None))
        self._stop_process = AsyncMock()
        self._forward_stderr_text = AsyncMock(return_value="")
        self._handle_host_key_mismatch = AsyncMock()

    @staticmethod
    async def _run_executor(function, *args):
        return function(*args)


def test_server_probe_success_uses_temporary_forward_and_cleans_it_up(
    probe_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(probe_module, "_free_local_port", lambda: 23456)
    monkeypatch.setattr(probe_module, "process_owns_listener", lambda *args: True)
    monkeypatch.setattr(
        probe_module,
        "_probe_telegram_via_socks",
        lambda *args: (True, "HTTP/1.1 200 OK"),
    )

    result = asyncio.run(probe_module.ServerProbe(runtime).async_probe(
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
    probe_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _Runtime()
    runtime._wait_for_listener = AsyncMock(
        return_value=(False, "Host key verification failed")
    )
    monkeypatch.setattr(probe_module, "_free_local_port", lambda: 23457)

    result = asyncio.run(probe_module.ServerProbe(runtime).async_probe(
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
    probe_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(probe_module, "_free_local_port", lambda: 23458)
    monkeypatch.setattr(probe_module, "process_owns_listener", lambda *args: False)
    monkeypatch.setattr(
        probe_module,
        "find_listener_processes",
        lambda *args: [{"pid": 99, "command": "unrelated-process"}],
    )
    monkeypatch.setattr(
        probe_module,
        "_probe_telegram_via_socks",
        lambda *args: (_ for _ in ()).throw(AssertionError("probe must not run")),
    )

    result = asyncio.run(probe_module.ServerProbe(runtime).async_probe(
        "vps.example", 0
    ))

    assert result["ssh"] is False
    assert result["telegram"] is False
    assert result["error_code"] == "socks_port_in_use"
    runtime._stop_process.assert_awaited_once_with(runtime.process)
