"""Diagnostic sensors for ZverTelegram SOCKS5 VPS."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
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
    """Create overall, active VPS, Telegram, and per-VPS sensors."""
    coordinator: TunnelManagerCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[TunnelManagerSensor] = [
        TunnelManagerSensor(coordinator, entry, "status"),
        TunnelManagerSensor(coordinator, entry, "active"),
        TunnelManagerSensor(coordinator, entry, "selected"),
        TunnelManagerSensor(coordinator, entry, "switch"),
        TunnelManagerSensor(coordinator, entry, "telegram"),
        TunnelManagerSensor(coordinator, entry, "error"),
    ]
    entities.extend(
        TunnelManagerSensor(coordinator, entry, "server", index=index)
        for index, _host in enumerate(coordinator.servers)
    )
    async_add_entities(entities)


class TunnelManagerSensor(CoordinatorEntity[TunnelManagerCoordinator], SensorEntity):
    """Represent a tunnel manager health value as a Home Assistant sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TunnelManagerCoordinator,
        entry: ConfigEntry,
        sensor_type: str,
        index: int | None = None,
    ) -> None:
        super().__init__(coordinator)
        self.sensor_type = sensor_type
        self.index = index
        self._attr_has_entity_name = sensor_type != "server"
        suffix = f"_{index + 1}" if index is not None else ""
        self._attr_unique_id = f"{entry.entry_id}_{sensor_type}{suffix}"
        self._attr_translation_key = sensor_type
        if sensor_type == "server" and index is not None:
            self._attr_translation_key = (
                "server_primary" if index == 0 else "server_backup"
            )
            # Keep the entity ID stable while localising the role and inserting
            # the address supplied by the user's current integration config.
            host = coordinator.servers[index]
            self._attr_translation_placeholders = {
                "host": host,
                "number": str(index),
            }
        # Prefer Home Assistant icon translations for Telegram so the icon is
        # resolved consistently in the entity list, more-info dialog, and history.
        if sensor_type != "telegram":
            self._attr_icon = {
                "status": "mdi:vpn",
                "active": "mdi:server-network",
                "selected": "mdi:server-check",
                "switch": "mdi:swap-horizontal",
                "error": "mdi:alert-circle-outline",
                "server": "mdi:server",
            }[sensor_type]
        if sensor_type == "server" and index is not None:
            # Give every configured VPS its own device, named by its address.
            # This keeps the server diagnostics identifiable in Home Assistant.
            host = coordinator.servers[index]
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{entry.entry_id}_vps_{host}")},
                name=host,
                manufacturer="Zver5",
                model="VPS health monitor",
            )
        else:
            # General tunnel sensors belong to the integration-level device.
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, entry.entry_id)},
                name="ZverTelegram SOCKS5 VPS",
                manufacturer="Zver5",
                model="SSH SOCKS5 failover manager",
            )

    @property
    def native_value(self) -> str:
        """Return the current state represented by this sensor."""
        data: dict[str, Any] = self.coordinator.data or {}
        if self.sensor_type == "status":
            return str(data.get("status", "starting"))
        if self.sensor_type == "active":
            return str(data.get("active_server") or "none")
        if self.sensor_type == "selected":
            return str(data.get("selected_server") or "auto")
        if self.sensor_type == "switch":
            return str(data.get("switch_state", "idle"))
        if self.sensor_type == "telegram":
            return "available" if data.get("telegram_available") else "unavailable"
        if self.sensor_type == "error":
            return str(data.get("last_error") or "none")
        servers = data.get("servers", [])
        if self.index is None or self.index >= len(servers):
            return "unknown"
        return str(servers[self.index].get("state", "unknown"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose diagnostic details for dashboards and automations."""
        data: dict[str, Any] = self.coordinator.data or {}
        if self.sensor_type == "status":
            return {
                "active_server": data.get("active_server"),
                "manual_server_preference": data.get("manual_server_preference"),
                "selected_server": data.get("selected_server"),
                "switch_state": data.get("switch_state", "idle"),
                "switch_target": data.get("switch_target"),
                "switch_detail": data.get("switch_detail"),
                "active_label": data.get("active_label"),
                "tunnel_running": data.get("tunnel_running", False),
                "telegram_available": data.get("telegram_available", False),
                "socks_endpoint": "{}:{}".format(
                    data.get("socks_host", "127.0.0.1"),
                    data.get("socks_port", 1081),
                ),
                "consecutive_failures": data.get("consecutive_failures", 0),
                "failover_count": data.get("failover_count", 0),
                "switch_count": data.get("switch_count", 0),
                "last_switch": data.get("last_switch"),
                "last_error": data.get("last_error"),
                "last_error_code": data.get("last_error_code"),
                "last_error_suggestion": data.get("last_error_suggestion"),
                "last_error_detail": data.get("last_error_detail"),
                "last_check": data.get("last_check"),
                "telegram_probe_duration_ms": data.get("telegram_probe_duration_ms"),
                "check_duration_ms": data.get("check_duration_ms"),
            }
        if self.sensor_type == "selected":
            return {
                "manual_selection": data.get("selected_server") is not None,
                "selection_mode": "manual" if data.get("selected_server") else "automatic",
            }
        if self.sensor_type == "switch":
            return {
                "target_server": data.get("switch_target"),
                "detail": data.get("switch_detail"),
                "active_server": data.get("active_server"),
                "tunnel_running": data.get("tunnel_running", False),
            }
        if self.sensor_type == "active":
            return {
                "label": data.get("active_label"),
                "tunnel_running": data.get("tunnel_running", False),
                "socks_host": data.get("socks_host"),
                "socks_port": data.get("socks_port"),
                "telegram_probe_duration_ms": data.get("telegram_probe_duration_ms"),
            }
        if self.sensor_type == "telegram":
            return {
                "active_server": data.get("active_server"),
                "last_check": data.get("last_check"),
                "last_error": data.get("last_error"),
                "last_error_code": data.get("last_error_code"),
                "last_error_suggestion": data.get("last_error_suggestion"),
                "last_error_detail": data.get("last_error_detail"),
            }
        if self.sensor_type == "error":
            return {
                "error_code": data.get("last_error_code"),
                "what_to_check": data.get("last_error_suggestion"),
                "technical_detail": data.get("last_error_detail"),
                "active_server": data.get("active_server"),
                "last_check": data.get("last_check"),
            }
        servers = data.get("servers", [])
        if self.index is None or self.index >= len(servers):
            return {}
        return dict(servers[self.index])
