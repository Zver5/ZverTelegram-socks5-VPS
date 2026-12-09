"""HA Tunnel Manager Telegram integration setup."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_PRIVATE_KEY,
    CONF_SOCKS_HOST,
    CONF_SOCKS_PORT,
    DEFAULT_SOCKS_HOST,
    DEFAULT_SOCKS_PORT,
    DOMAIN,
)
from .coordinator import TunnelManagerCoordinator

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.SELECT]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the tunnel manager and its diagnostic entities."""
    if entry.title != "HA Telegram SOCKS5 Tunnel":
        hass.config_entries.async_update_entry(
            entry, title="HA Telegram SOCKS5 Tunnel"
        )
    options = {**entry.data, **entry.options}
    ssh_path = shutil.which("ssh")
    if ssh_path is None:
        raise ConfigEntryNotReady(
            "OpenSSH client was not found in the HA Core environment"
        )

    socks_host = options.get(CONF_SOCKS_HOST, DEFAULT_SOCKS_HOST)
    socks_port = int(options.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT))
    if socks_host != "127.0.0.1":
        raise ConfigEntryNotReady("SOCKS5 must bind to 127.0.0.1 only")
    if socks_port == 1080:
        raise ConfigEntryNotReady("Port 1080 is reserved for the existing tunnel")

    key_path = Path(options[CONF_PRIVATE_KEY]).expanduser()
    key_exists = await hass.async_add_executor_job(key_path.is_file)
    if not key_exists:
        raise ConfigEntryNotReady(f"SSH private key not found: {key_path}")
    key_readable = await hass.async_add_executor_job(os.access, key_path, os.R_OK)
    if not key_readable:
        raise ConfigEntryNotReady(
            "SSH private key exists but is not readable by Home Assistant Core; "
            "check file owner and read permissions"
        )
    try:
        key_mode = await hass.async_add_executor_job(lambda: key_path.stat().st_mode)
    except OSError as err:
        raise ConfigEntryNotReady(
            f"Could not inspect SSH private key permissions: {err}"
        ) from err
    if key_mode & 0o077:
        raise ConfigEntryNotReady(
            "SSH private key permissions are too open; set the key mode to 600"
        )

    _LOGGER.info(
        "Starting HA Telegram SOCKS5 Tunnel: ssh=%s, private_key=available",
        ssh_path,
    )
    coordinator = TunnelManagerCoordinator(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    try:
        await coordinator.async_load_preferences()
        await coordinator.async_config_entry_first_refresh()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await coordinator.async_stop()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_reload_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Reload the integration after options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload platforms and stop the managed SSH tunnel."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: TunnelManagerCoordinator | None = hass.data[DOMAIN].pop(
            entry.entry_id, None
        )
        if coordinator:
            await coordinator.async_stop()
    return unload_ok
