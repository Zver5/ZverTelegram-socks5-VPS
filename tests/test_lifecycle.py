"""Home Assistant config-entry lifecycle tests for the integration."""

from __future__ import annotations

# Ruff sorts pytest inconsistently with this test-only Home Assistant stub setup.
# ruff: noqa: I001

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest


ROOT = Path(__file__).parents[1]
PACKAGE_PATH = ROOT / "custom_components" / "zvertelegram_socks5_vps"
MODULE_PATH = PACKAGE_PATH / "__init__.py"
MODULE_NAME = "custom_components.zvertelegram_socks5_vps"


@pytest.fixture
def integration_module(monkeypatch: pytest.MonkeyPatch) -> tuple[types.ModuleType, type]:
    """Load the real integration entry point with a controlled HA boundary."""

    class FakeCoordinator:
        instances: list[FakeCoordinator] = []
        first_refresh_error: BaseException | None = None
        stop_error: BaseException | None = None

        def __init__(self, hass: object, entry: object) -> None:
            self.hass = hass
            self.entry = entry
            self.calls: list[str] = []
            type(self).instances.append(self)

        async def async_load_preferences(self) -> None:
            self.calls.append("load_preferences")

        async def async_config_entry_first_refresh(self) -> None:
            self.calls.append("first_refresh")
            error = type(self).first_refresh_error
            if error is not None:
                raise error

        async def async_stop(self) -> None:
            self.calls.append("stop")
            error = type(self).stop_error
            if error is not None:
                raise error

    FakeCoordinator.instances = []
    FakeCoordinator.first_refresh_error = None
    FakeCoordinator.stop_error = None

    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []  # type: ignore[attr-defined]
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = type("ConfigEntry", (), {})
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = type("HomeAssistant", (), {})
    const = types.ModuleType("homeassistant.const")
    const.Platform = types.SimpleNamespace(
        SENSOR="sensor", BUTTON="button", SELECT="select", SWITCH="switch"
    )
    exceptions = types.ModuleType("homeassistant.exceptions")
    exceptions.ConfigEntryNotReady = type("ConfigEntryNotReady", (Exception,), {})

    custom_components = types.ModuleType("custom_components")
    custom_components.__path__ = [str(ROOT / "custom_components")]  # type: ignore[attr-defined]
    integration_package = types.ModuleType(MODULE_NAME)
    integration_package.__path__ = [str(PACKAGE_PATH)]  # type: ignore[attr-defined]
    coordinator_module = types.ModuleType(f"{MODULE_NAME}.coordinator")
    coordinator_module.TunnelManagerCoordinator = FakeCoordinator

    modules = {
        "homeassistant": homeassistant,
        "homeassistant.config_entries": config_entries,
        "homeassistant.core": core,
        "homeassistant.const": const,
        "homeassistant.exceptions": exceptions,
        "custom_components": custom_components,
        MODULE_NAME: integration_package,
        f"{MODULE_NAME}.coordinator": coordinator_module,
    }
    for name, value in modules.items():
        monkeypatch.setitem(sys.modules, name, value)

    spec = importlib.util.spec_from_file_location(MODULE_NAME, MODULE_PATH)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, MODULE_NAME, loaded)
    spec.loader.exec_module(loaded)
    monkeypatch.setattr(loaded.shutil, "which", lambda _name: "/usr/bin/ssh")
    return loaded, FakeCoordinator


def _entry(key_path: Path) -> types.SimpleNamespace:
    callbacks: list[object] = []
    return types.SimpleNamespace(
        title="Old title",
        data={
            "servers": ["primary.example"],
            "username": "ha",
            "private_key": str(key_path),
            "socks_host": "127.0.0.1",
            "socks_port": 1081,
            "ssh_port": 22,
            "check_interval": 30,
        },
        options={},
        entry_id="lifecycle-test",
        async_on_unload=callbacks.append,
        add_update_listener=Mock(return_value=lambda: None),
        unload_callbacks=callbacks,
    )


def _hass() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        data={},
        config=types.SimpleNamespace(path=lambda filename: f"/config/{filename}"),
        config_entries=types.SimpleNamespace(
            async_update_entry=Mock(),
            async_forward_entry_setups=AsyncMock(),
            async_unload_platforms=AsyncMock(return_value=True),
            async_reload=AsyncMock(),
        ),
        async_add_executor_job=AsyncMock(
            side_effect=lambda function, *args: function(*args)
        ),
    )


def _private_key(tmp_path: Path) -> Path:
    key = tmp_path / "id_ed25519"
    key.write_text("test-only-key", encoding="utf-8")
    key.chmod(0o600)
    return key


def test_setup_entry_loads_coordinator_before_forwarding_platforms(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    hass = _hass()
    entry = _entry(_private_key(tmp_path))

    async def exercise() -> None:
        assert await integration.async_setup_entry(hass, entry) is True

    asyncio.run(exercise())

    coordinator = coordinator_type.instances[-1]
    assert coordinator.calls == ["load_preferences", "first_refresh"]
    assert hass.data[integration.DOMAIN][entry.entry_id] is coordinator
    hass.config_entries.async_update_entry.assert_called_once_with(
        entry, title="ZverTelegram SOCKS5 VPS"
    )
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
        entry, integration.PLATFORMS
    )
    assert len(entry.unload_callbacks) == 1
    entry.add_update_listener.assert_called_once_with(integration.async_reload_entry)


def test_setup_failure_stops_coordinator_and_removes_partial_entry(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    coordinator_type.first_refresh_error = RuntimeError("initial refresh failed")
    hass = _hass()
    entry = _entry(_private_key(tmp_path))

    async def exercise() -> None:
        with pytest.raises(RuntimeError, match="initial refresh failed"):
            await integration.async_setup_entry(hass, entry)

    asyncio.run(exercise())

    coordinator = coordinator_type.instances[-1]
    assert coordinator.calls == ["load_preferences", "first_refresh", "stop"]
    assert integration.DOMAIN not in hass.data or entry.entry_id not in hass.data[integration.DOMAIN]
    hass.config_entries.async_forward_entry_setups.assert_not_awaited()


def test_setup_cancellation_stops_coordinator_and_removes_partial_entry(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    coordinator_type.first_refresh_error = asyncio.CancelledError()
    hass = _hass()
    entry = _entry(_private_key(tmp_path))

    async def exercise() -> None:
        with pytest.raises(asyncio.CancelledError):
            await integration.async_setup_entry(hass, entry)

    asyncio.run(exercise())

    coordinator = coordinator_type.instances[-1]
    assert coordinator.calls == ["load_preferences", "first_refresh", "stop"]
    assert integration.DOMAIN not in hass.data or entry.entry_id not in hass.data[integration.DOMAIN]


def test_unload_stops_coordinator_only_after_platforms_unload(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    hass = _hass()
    entry = _entry(_private_key(tmp_path))
    coordinator = coordinator_type(hass, entry)
    hass.data[integration.DOMAIN] = {entry.entry_id: coordinator}

    async def exercise() -> None:
        assert await integration.async_unload_entry(hass, entry) is True

    asyncio.run(exercise())

    hass.config_entries.async_unload_platforms.assert_awaited_once_with(
        entry, integration.PLATFORMS
    )
    assert coordinator.calls == ["stop"]
    assert entry.entry_id not in hass.data[integration.DOMAIN]


def test_platform_setup_failure_stops_coordinator_and_removes_partial_entry(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    hass = _hass()
    hass.config_entries.async_forward_entry_setups.side_effect = RuntimeError(
        "platform setup failed"
    )
    entry = _entry(_private_key(tmp_path))

    async def exercise() -> None:
        with pytest.raises(RuntimeError, match="platform setup failed"):
            await integration.async_setup_entry(hass, entry)

    asyncio.run(exercise())

    coordinator = coordinator_type.instances[-1]
    assert coordinator.calls == ["load_preferences", "first_refresh", "stop"]
    assert entry.entry_id not in hass.data[integration.DOMAIN]


def test_unload_stop_failure_keeps_coordinator_registered_for_retry(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    coordinator_type.stop_error = RuntimeError("SSH cleanup failed")
    hass = _hass()
    entry = _entry(_private_key(tmp_path))
    coordinator = coordinator_type(hass, entry)
    hass.data[integration.DOMAIN] = {entry.entry_id: coordinator}

    async def failed_unload() -> None:
        with pytest.raises(RuntimeError, match="SSH cleanup failed"):
            await integration.async_unload_entry(hass, entry)

    asyncio.run(failed_unload())

    assert coordinator.calls == ["stop"]
    assert hass.data[integration.DOMAIN][entry.entry_id] is coordinator

    coordinator_type.stop_error = None

    async def retry_unload() -> None:
        assert await integration.async_unload_entry(hass, entry) is True

    asyncio.run(retry_unload())

    assert coordinator.calls == ["stop", "stop"]
    assert entry.entry_id not in hass.data[integration.DOMAIN]


def test_failed_platform_unload_preserves_coordinator_and_tunnel(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    hass = _hass()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)
    entry = _entry(_private_key(tmp_path))
    coordinator = coordinator_type(hass, entry)
    hass.data[integration.DOMAIN] = {entry.entry_id: coordinator}

    async def exercise() -> None:
        assert await integration.async_unload_entry(hass, entry) is False

    asyncio.run(exercise())

    assert coordinator.calls == []
    assert hass.data[integration.DOMAIN][entry.entry_id] is coordinator


def test_reload_entry_delegates_to_home_assistant_config_entries(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, _coordinator_type = integration_module
    hass = _hass()
    entry = _entry(_private_key(tmp_path))

    async def exercise() -> None:
        await integration.async_reload_entry(hass, entry)

    asyncio.run(exercise())

    hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)


def test_setup_rejects_private_key_with_group_or_world_permissions(
    integration_module: tuple[types.ModuleType, type], tmp_path: Path
) -> None:
    integration, coordinator_type = integration_module
    key = _private_key(tmp_path)
    key.chmod(0o640)
    hass = _hass()
    entry = _entry(key)

    async def exercise() -> None:
        with pytest.raises(
            integration.ConfigEntryNotReady, match="permissions are too open"
        ):
            await integration.async_setup_entry(hass, entry)

    asyncio.run(exercise())

    assert coordinator_type.instances == []
    assert hass.data == {}

def test_new_config_flow_defaults_to_restricted_ssh_account(
    integration_module: tuple[types.ModuleType, type],
) -> None:
    integration, _coordinator_type = integration_module
    const_module = importlib.import_module(f"{MODULE_NAME}.const")

    assert const_module.DEFAULT_USERNAME == "telegram-socks"
    assert integration.DOMAIN == "zvertelegram_socks5_vps"
