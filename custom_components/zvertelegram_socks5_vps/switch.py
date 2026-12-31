"""Per-VPS maintenance controls for the SSH SOCKS5 tunnel."""

from __future__ import annotations

import hashlib

from homeassistant.components.switch import SwitchEntity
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
    """Create one maintenance switch for every configured VPS."""
    coordinator: TunnelManagerCoordinator = hass.data[DOMAIN][entry.entry_id]
    valid_unique_ids = {
        f"{entry.entry_id}_maintenance_"
        + hashlib.sha256(host.casefold().encode("utf-8")).hexdigest()[:16]
        for host in coordinator.servers
    }
    registry = entity_registry.async_get(hass)
    for registered in tuple(registry.entities.values()):
        if (
            registered.config_entry_id == entry.entry_id
            and registered.platform == DOMAIN
            and registered.unique_id.startswith(f"{entry.entry_id}_maintenance_")
            and registered.unique_id not in valid_unique_ids
        ):
            registry.async_remove(registered.entity_id)
    async_add_entities(
        [VpsMaintenanceSwitch(coordinator, entry, host) for host in coordinator.servers]
    )


class VpsMaintenanceSwitch(CoordinatorEntity[TunnelManagerCoordinator], SwitchEntity):
    """Temporarily exclude one VPS from automatic selection and health checks."""

    _attr_has_entity_name = True
    _attr_translation_key = "maintenance"
    _attr_icon = "mdi:tools"

    def __init__(
        self,
        coordinator: TunnelManagerCoordinator,
        entry: ConfigEntry,
        host: str,
    ) -> None:
        super().__init__(coordinator)
        self.host = host
        digest = hashlib.sha256(host.casefold().encode("utf-8")).hexdigest()[:16]
        self._attr_unique_id = f"{entry.entry_id}_maintenance_{digest}"
        self._attr_translation_placeholders = {"host": host}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="ZverTelegram SOCKS5 VPS",
            manufacturer="Zver5",
            model="SSH SOCKS5 failover manager",
        )

    @property
    def is_on(self) -> bool:
        """Return whether this VPS is in maintenance mode."""
        return self.coordinator.is_in_maintenance(self.host)

    async def async_turn_on(self, **kwargs: object) -> None:
        """Enable maintenance only when the active tunnel can be moved safely."""
        await self.coordinator.async_set_maintenance(self.host, True)

    async def async_turn_off(self, **kwargs: object) -> None:
        """Return this VPS to automatic health checks and selection."""
        await self.coordinator.async_set_maintenance(self.host, False)
