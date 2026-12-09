"""Safe manual controls for the SSH SOCKS5 tunnel."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TunnelManagerCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the tunnel restart and guarded host-key confirmation controls."""
    coordinator: TunnelManagerCoordinator = hass.data[DOMAIN][entry.entry_id]

    # Remove obsolete v0.3.x controls from the entity registry on upgrade.
    registry = entity_registry.async_get(hass)
    for registered in list(registry.entities.values()):
        if registered.config_entry_id != entry.entry_id:
            continue
        unique_id = registered.unique_id
        obsolete = (
            unique_id == f"{entry.entry_id}_button_check_now"
            or unique_id == f"{entry.entry_id}_button_return_primary"
            or unique_id.startswith(f"{entry.entry_id}_button_switch_server_")
        )
        if obsolete:
            registry.async_remove(registered.entity_id)

    entities: list[TunnelManagerButton] = [
        TunnelManagerButton(coordinator, entry, "restart_tunnel"),
    ]
    entities.extend(
        TunnelManagerButton(
            coordinator, entry, "confirm_host_key", host=host, index=index
        )
        for index, host in enumerate(coordinator.servers)
    )
    async_add_entities(entities)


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
        suffix = f"_{index + 1}" if index is not None else ""
        self._attr_unique_id = f"{entry.entry_id}_button_{button_type}{suffix}"
        self._attr_translation_key = button_type
        if host is not None:
            self._attr_translation_placeholders = {
                "host": host,
                "number": str(index) if index is not None else "1",
            }
        self._attr_icon = {
            "restart_tunnel": "mdi:restart",
            "confirm_host_key": "mdi:shield-check",
        }[button_type]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="HA Telegram SOCKS5 Tunnel",
            manufacturer="Zver5",
            model="SSH SOCKS5 failover manager",
        )

    @property
    def available(self) -> bool:
        """Expose host-key confirmation only while a candidate awaits approval."""
        if self.button_type == "confirm_host_key":
            return (
                super().available
                and self.host is not None
                and self.coordinator.has_pending_host_key(self.host)
            )
        return super().available

    async def async_press(self) -> None:
        """Run the selected operation without touching unrelated processes."""
        if self.button_type == "restart_tunnel":
            await self.coordinator.async_restart_tunnel()
        elif self.button_type == "confirm_host_key" and self.host is not None:
            await self.coordinator.async_confirm_host_key(self.host)
