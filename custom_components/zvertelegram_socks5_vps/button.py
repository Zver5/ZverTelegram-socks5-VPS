"""Safe manual controls for the SSH SOCKS5 tunnel."""

from __future__ import annotations

import json

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import TunnelManagerCoordinator
from .entity_ids import (
    host_key_button_unique_id,
    obsolete_host_key_button_unique_ids,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the restart control and expose key confirmation only when needed."""
    coordinator: TunnelManagerCoordinator = hass.data[DOMAIN][entry.entry_id]
    pending_hosts = {
        host for host in coordinator.servers if coordinator.has_pending_host_key(host)
    }
    pending_unique_ids = {
        host_key_button_unique_id(entry.entry_id, host) for host in pending_hosts
    }

    registry = entity_registry.async_get(hass)
    entry_entities = [
        registered
        for registered in registry.entities.values()
        if registered.config_entry_id == entry.entry_id
    ]
    stale_confirmation_ids = obsolete_host_key_button_unique_ids(
        entry.entry_id,
        (registered.unique_id for registered in entry_entities),
        pending_hosts,
    )
    for registered in entry_entities:
        unique_id = registered.unique_id
        obsolete = (
            unique_id == f"{entry.entry_id}_button_check_now"
            or unique_id == f"{entry.entry_id}_button_return_primary"
            or unique_id.startswith(f"{entry.entry_id}_button_switch_server_")
        )
        # Keep active stable IDs so custom entity_ids and history survive reloads.
        # Remove legacy index-based IDs and confirmations that are no longer pending.
        confirmation_prefix = f"{entry.entry_id}_button_confirm_host_key_"
        stale_confirmation = (
            unique_id.startswith(confirmation_prefix)
            and unique_id not in pending_unique_ids
        )
        if obsolete or stale_confirmation:
            registry.async_remove(registered.entity_id)

    async_add_entities([
        TunnelManagerButton(coordinator, entry, "restart_tunnel"),
        TunnelManagerButton(coordinator, entry, "run_diagnostics"),
    ])

    pending_entities: dict[str, TunnelManagerButton] = {}

    def sync_confirmation_entities() -> None:
        """Add a confirmation button only while a changed host key is pending."""
        for index, host in enumerate(coordinator.servers):
            pending = coordinator.has_pending_host_key(host)
            existing = pending_entities.get(host)
            if pending and existing is None:
                entity = TunnelManagerButton(
                    coordinator, entry, "confirm_host_key", host=host, index=index
                )
                pending_entities[host] = entity
                async_add_entities([entity])
            elif not pending and existing is not None:
                pending_entities.pop(host, None)
                hass.async_create_task(existing.async_remove(force_remove=True))

    entry.async_on_unload(coordinator.async_add_listener(sync_confirmation_entities))
    sync_confirmation_entities()


class TunnelManagerButton(CoordinatorEntity[TunnelManagerCoordinator], ButtonEntity):
    """Expose a safe tunnel-manager operation as a Home Assistant button."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TunnelManagerCoordinator,
        entry: ConfigEntry,
        button_type: str,
        host: str | None = None,
        index: int | None = None,
    ) -> None:
        super().__init__(coordinator)
        self.button_type = button_type
        self.host = host
        self._last_result: str | None = None
        self._last_report: str | None = None
        self._last_checked: str | None = None
        if button_type == "confirm_host_key" and host is not None:
            self._attr_unique_id = host_key_button_unique_id(entry.entry_id, host)
        else:
            self._attr_unique_id = f"{entry.entry_id}_button_{button_type}"
        self._attr_translation_key = button_type
        if host is not None:
            self._attr_translation_placeholders = {
                "host": host,
                "number": str(index) if index is not None else "1",
            }
        self._attr_icon = {
            "restart_tunnel": "mdi:restart",
            "confirm_host_key": "mdi:shield-check",
            "run_diagnostics": "mdi:stethoscope",
        }[button_type]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="ZverTelegram SOCKS5 VPS",
            manufacturer="Zver5",
            model="SSH SOCKS5 failover manager",
        )

    @property
    def available(self) -> bool:
        """Expose confirmation only while a candidate awaits approval."""
        if self.button_type == "confirm_host_key":
            return (
                super().available
                and self.host is not None
                and self.coordinator.has_pending_host_key(self.host)
            )
        return super().available

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Expose the outcome of the last manual operation."""
        return {
            "result": self._last_result,
            "vps": self.host or self.coordinator.data.get("active_server")
            if self.coordinator.data
            else self.host,
            "last_checked": self._last_checked,
            "diagnostic_report": self._last_report,
        }

    async def async_press(self) -> None:
        """Run the selected operation without touching unrelated processes."""
        if self.button_type == "restart_tunnel":
            succeeded = await self.coordinator.async_restart_tunnel()
        elif self.button_type == "confirm_host_key" and self.host is not None:
            succeeded = await self.coordinator.async_confirm_host_key(self.host)
        elif self.button_type == "run_diagnostics":
            results = await self.coordinator.async_run_diagnostics()
            succeeded = bool(results) and all(item.get("telegram") for item in results)
            self._last_report = json.dumps(
                [
                    {
                        "vps": f"VPS {index + 1}",
                        "priority": item.get("priority"),
                        "state": item.get("state"),
                        "error_code": item.get("error_code"),
                        "message": item.get("detail"),
                        "suggestion": item.get("suggestion"),
                        "ssh": bool(item.get("ssh")),
                        "telegram": bool(item.get("telegram")),
                        "telegram_probe_duration_ms": item.get(
                            "telegram_probe_duration_ms"
                        ),
                        "check_duration_ms": item.get("check_duration_ms"),
                    }
                    for index, item in enumerate(results)
                ],
                ensure_ascii=False,
            )
            self._last_result = "success" if succeeded else "issues_found"
            self._last_checked = dt_util.utcnow().isoformat()
            self._attr_last_pressed = dt_util.utcnow()
            self.async_write_ha_state()
            return
        else:
            succeeded = False
        self._last_result = "success" if succeeded else "failed"
        self._attr_last_pressed = dt_util.utcnow()
        self.async_write_ha_state()
