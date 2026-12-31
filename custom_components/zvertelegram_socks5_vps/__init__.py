"""ZverTelegram SOCKS5 VPS integration setup."""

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
    DEFAULT_SOCKS_HOST,
    DOMAIN,
)
from .coordinator import TunnelManagerCoordinator

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.SELECT, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the tunnel manager and its diagnostic entities."""
    if entry.title != "ZverTelegram SOCKS5 VPS":
        hass.config_entries.async_update_entry(
            entry, title="ZverTelegram SOCKS5 VPS"
        )
    options = {**entry.data, **entry.options}
    ssh_path = shutil.which("ssh")
    if ssh_path is None:
        raise ConfigEntryNotReady(
            "OpenSSH client was not found in the HA Core environment"
        )

    socks_host = options.get(CONF_SOCKS_HOST, DEFAULT_SOCKS_HOST)
    if socks_host != "127.0.0.1":
        raise ConfigEntryNotReady("SOCKS5 must bind to 127.0.0.1 only")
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
        "Starting ZverTelegram SOCKS5 VPS: ssh=%s, private_key=available",
        ssh_path,
    )
    coordinator = TunnelManagerCoordinator(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    try:
        await coordinator.async_load_preferences()
        await coordinator.async_config_entry_first_refresh()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # CancelledError is not an Exception on supported Python versions.
        # Always stop the partially initialized coordinator before propagating.
        try:
            await coordinator.async_stop()
        finally:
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
        domain_data = hass.data.get(DOMAIN)
        coordinator: TunnelManagerCoordinator | None = (
            domain_data.get(entry.entry_id) if domain_data is not None else None
        )
        if coordinator:
            # Keep the coordinator registered until cleanup succeeds. If stopping
            # the managed SSH process is interrupted or fails, Home Assistant can
            # retry unload without losing the only owner of its recovery state.
            await coordinator.async_stop()
            if domain_data.get(entry.entry_id) is coordinator:
                domain_data.pop(entry.entry_id)
    return unload_ok
