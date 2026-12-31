"""VPS selection control for the SSH SOCKS5 tunnel."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TunnelManagerCoordinator

AUTO_OPTION = "Авто"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create one selector for automatic or manual VPS selection."""
    coordinator: TunnelManagerCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([VpsSelection(coordinator, entry)])


class VpsSelection(CoordinatorEntity[TunnelManagerCoordinator], SelectEntity):
    """Select a configured VPS or return to automatic priority selection."""

    _attr_has_entity_name = True
    _attr_translation_key = "vps_selection"
    _attr_icon = "mdi:server-network"

    def __init__(
        self, coordinator: TunnelManagerCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_select_vps_selection"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="ZverTelegram SOCKS5 VPS",
            manufacturer="Zver5",
            model="SSH SOCKS5 failover manager",
        )

    @property
    def options(self) -> list[str]:
        """Offer automatic mode followed by every configured VPS."""
        return [
            AUTO_OPTION,
            *(
                host for host in self.coordinator.servers
                if not self.coordinator.is_in_maintenance(host)
            ),
        ]

    @property
    def current_option(self) -> str:
        """Show the manually preferred server, or automatic mode."""
        preferred = self.coordinator.manual_server
        return preferred if preferred in self.coordinator.servers else AUTO_OPTION

    async def async_select_option(self, option: str) -> None:
        """Apply a manual VPS preference or restore automatic selection."""
        if option == AUTO_OPTION:
            await self.coordinator.async_return_primary()
        elif option in self.coordinator.servers:
            await self.coordinator.async_switch_to(option)
        self.async_write_ha_state()
