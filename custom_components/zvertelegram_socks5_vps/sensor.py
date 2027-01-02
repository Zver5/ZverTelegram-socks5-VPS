"""Diagnostic sensors for ZverTelegram SOCKS5 VPS."""

from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TunnelManagerCoordinator
from .diagnostics import safe_server_diagnostic
from .event_journal import MAX_EVENT_LOG
from .hosts import normalize_host_identity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create summary, diagnostics, journal, and per-VPS metric sensors."""
    coordinator: TunnelManagerCoordinator = hass.data[DOMAIN][entry.entry_id]
    _migrate_legacy_server_unique_ids(hass, entry, coordinator.servers)
    registry = entity_registry.async_get(hass)
    # Keep useful standalone sensors registered: they power history graphs,
    # automations, and dashboard cards. Only remove legacy entities that are
    # intentionally represented by the main status sensor or selector.
    obsolete_types = {
        "active", "selected", "switch", "telegram", "error",
    }
    obsolete_unique_ids = {
        f"{entry.entry_id}_{sensor_type}" for sensor_type in obsolete_types
    }
    for registered in tuple(registry.entities.values()):
        if (
            registered.config_entry_id == entry.entry_id
            and registered.platform == DOMAIN
            and registered.domain == "sensor"
            and registered.unique_id in obsolete_unique_ids
        ):
            registry.async_remove(registered.entity_id)

    entities: list[TunnelManagerSensor] = [
        # Overall connection and active Telegram response time.
        TunnelManagerSensor(coordinator, entry, "status"),
        TunnelManagerSensor(coordinator, entry, "active_latency"),
        # Operational visibility without forcing users to inspect attributes.
        TunnelManagerSensor(coordinator, entry, "diagnostics"),
        TunnelManagerSensor(coordinator, entry, "journal"),
    ]
    for index, _host in enumerate(coordinator.servers):
        # One availability entity plus two numeric, history-friendly metrics
        # for each VPS. Stable IDs are based on the host, not its list position.
        entities.extend(
            (
                TunnelManagerSensor(coordinator, entry, "server", index=index),
                TunnelManagerSensor(
                    coordinator, entry, "server_latency", index=index
                ),
                TunnelManagerSensor(
                    coordinator, entry, "server_quality", index=index
                ),
            )
        )
    async_add_entities(entities)


def _server_unique_id(entry_id: str, host: str) -> str:
    """Build a stable per-VPS unique ID independent of list position."""
    digest = hashlib.sha256(normalize_host_identity(host).encode("utf-8")).hexdigest()[:16]
    return f"{entry_id}_server_{digest}"


def _migrate_legacy_server_unique_ids(
    hass: HomeAssistant, entry: ConfigEntry, servers: list[str]
) -> None:
    """Migrate index IDs and pre-canonical stable IDs when the original host is known."""
    registry = entity_registry.async_get(hass)
    configured_hosts = {normalize_host_identity(host): host for host in servers}
    legacy_prefix = f"{entry.entry_id}_server_"

    for registered in tuple(registry.entities.values()):
        if (
            registered.config_entry_id != entry.entry_id
            or registered.platform != DOMAIN
            or not registered.unique_id.startswith(legacy_prefix)
            or not registered.original_name
        ):
            continue

        host = configured_hosts.get(normalize_host_identity(registered.original_name))
        if host is None:
            continue
        legacy_host = registered.original_name.rstrip(".").casefold()
        legacy_digest = hashlib.sha256(legacy_host.encode("utf-8")).hexdigest()[:16]
        legacy_stable_id = f"{legacy_prefix}{legacy_digest}"
        legacy_suffix = registered.unique_id.removeprefix(legacy_prefix)
        if (
            not legacy_suffix.isdecimal()
            and registered.unique_id != legacy_stable_id
        ):
            continue

        stable_unique_id = _server_unique_id(entry.entry_id, host)
        if registered.unique_id == stable_unique_id:
            continue
        existing_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, stable_unique_id
        )
        if existing_entity_id is None:
            # Keep the existing entity_id and its history while changing identity.
            registry.async_update_entity(
                registered.entity_id, new_unique_id=stable_unique_id
            )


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
        if sensor_type in {"server_latency", "server_quality"}:
            self._attr_has_entity_name = False
        suffix = f"_{index + 1}" if index is not None else ""
        if sensor_type in {"server", "server_latency", "server_quality"} and index is not None:
            stable_id = _server_unique_id(entry.entry_id, coordinator.servers[index])
            self._attr_unique_id = (
                stable_id if sensor_type == "server" else f"{stable_id}_{sensor_type}"
            )
        else:
            self._attr_unique_id = f"{entry.entry_id}_{sensor_type}{suffix}"
        self._attr_translation_key = sensor_type
        if sensor_type == "server" and index is not None:
            # Show the configured VPS address as the sensor name.
            host = coordinator.servers[index]
            self._attr_name = host
            # Keep the translation key: disabling it to show the host as the
            # entity name also disables localized translations for sensor states.
        elif sensor_type in {"server_latency", "server_quality"} and index is not None:
            host = coordinator.servers[index]
            metric = "Telegram latency" if sensor_type == "server_latency" else "quality"
            self._attr_name = f"{host} {metric}"
        # Prefer Home Assistant icon translations for Telegram so the icon is
        # resolved consistently in the entity list, more-info dialog, and history.
        if sensor_type != "telegram":
            self._attr_icon = {
                "status": "mdi:vpn",
                "active": "mdi:server-network",
                "selected": "mdi:server",
                "switch": "mdi:swap-horizontal",
                "error": "mdi:alert-circle-outline",
                "diagnostics": "mdi:stethoscope",
                "journal": "mdi:clipboard-text-clock",
                "server": "mdi:server",
                "active_latency": "mdi:speedometer",
                "server_latency": "mdi:speedometer",
                "server_quality": "mdi:gauge",
            }[sensor_type]
        if sensor_type in {"active_latency", "server_latency"}:
            self._attr_native_unit_of_measurement = "ms"
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif sensor_type == "server_quality":
            self._attr_native_unit_of_measurement = "%"
            self._attr_state_class = SensorStateClass.MEASUREMENT
        # Keep every integration sensor grouped under the same Home Assistant device.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="ZverTelegram SOCKS5 VPS",
            manufacturer="Zver5",
            model="SSH SOCKS5 failover manager",
        )

    @property
    def native_value(self) -> str | int | float | None:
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
        if self.sensor_type == "diagnostics":
            return str(data.get("diagnostics", {}).get("state", "idle"))
        if self.sensor_type == "journal":
            events = data.get("event_log", [])
            return str(events[-1].get("message", "empty"))[:253] if events else "empty"
        if self.sensor_type == "active_latency":
            value = data.get("telegram_probe_duration_ms")
            if not data.get("telegram_available"):
                return None
            return round(float(value), 1) if isinstance(value, (int, float)) else None

        servers = data.get("servers", [])
        if self.index is None or self.index >= len(servers):
            return "unknown" if self.sensor_type == "server" else None
        server = servers[self.index]
        if self.sensor_type == "server_latency":
            value = server.get("telegram_probe_duration_ms")
            if not server.get("telegram"):
                return None
            return round(float(value), 1) if isinstance(value, (int, float)) else None
        if self.sensor_type == "server_quality":
            value = server.get("quality_score")
            return round(float(value), 1) if isinstance(value, (int, float)) else None
        return str(server.get("state", "unknown"))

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
                "socks_endpoint": "{}:{}".format(
                    data.get("socks_host", "127.0.0.1"),
                    data.get("socks_port", 1081),
                ),
                "consecutive_failures": data.get("consecutive_failures", 0),
                "failover_count": data.get("failover_count", 0),
                "switch_count": data.get("switch_count", 0),
                "recent_switches": data.get("switch_history", []),
                "maintenance_servers": data.get("maintenance_servers", []),
                "last_switch": data.get("last_switch"),
                "last_error": data.get("last_error"),
                "last_error_code": data.get("last_error_code"),
                "last_error_suggestion": data.get("last_error_suggestion"),
                "last_check": data.get("last_check"),
                "last_probe_at": data.get("last_probe_at"),
                "last_success_at": data.get("last_success_at"),
                "last_recovery_at": data.get("last_recovery_at"),
                "last_recovery_duration_seconds": data.get(
                    "last_recovery_duration_seconds"
                ),
                "last_switch_reason": data.get("last_switch_reason"),
                "last_switch_from": data.get("last_switch_from"),
                "last_switch_to": data.get("last_switch_to"),
                "last_failover_reason": data.get("last_failover_reason"),
                "last_failover_from": data.get("last_failover_from"),
                "last_failover_to": data.get("last_failover_to"),
                "last_failover_at": data.get("last_failover_at"),
                "telegram_probe_duration_ms": data.get("telegram_probe_duration_ms"),
                "check_duration_ms": data.get("check_duration_ms"),
                "telegram_available": data.get("telegram_available", False),
                "telegram_state": (
                    "available" if data.get("telegram_available") else "unavailable"
                ),
                "selection_mode": (
                    "manual" if data.get("selected_server") else "automatic"
                ),
                "diagnostics_state": data.get("diagnostics", {}).get("state", "idle"),
                "diagnostics_summary": data.get("diagnostics", {}).get("summary"),
                "diagnostics_completed": data.get("diagnostics", {}).get("completed", 0),
                "diagnostics_total": data.get(
                    "diagnostics", {}
                ).get("total", len(self.coordinator.servers)),
                "journal_last_event": (
                    dict(data.get("event_log", [])[-1])
                    if data.get("event_log")
                    else None
                ),
                "journal_event_count": len(data.get("event_log", [])),
                "open_incident_count": (
                    getattr(self.coordinator, "_incident_manager", None).open_count
                    if getattr(self.coordinator, "_incident_manager", None) is not None
                    else 0
                ),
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
                "last_switch": data.get("last_switch"),
                "switch_count": data.get("switch_count", 0),
                "recent_switches": data.get("switch_history", []),
                "failover_count": data.get("failover_count", 0),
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
            }
        if self.sensor_type == "active_latency":
            active = data.get("active_server")
            active_row = next(
                (
                    item
                    for item in data.get("servers", [])
                    if item.get("host") == active
                ),
                {},
            )
            return {
                "active_server": active,
                "sample_count": active_row.get("sample_count", 0),
                "success_ratio": active_row.get("success_ratio"),
                "median_latency_ms": active_row.get("median_latency_ms"),
            }
        if self.sensor_type in {"server_latency", "server_quality"}:
            servers = data.get("servers", [])
            if self.index is None or self.index >= len(servers):
                return {}
            server = servers[self.index]
            return {
                "host": server.get("host"),
                "sample_count": server.get("sample_count", 0),
                "success_ratio": server.get("success_ratio"),
                "median_latency_ms": server.get("median_latency_ms"),
                "latency_jitter_ms": server.get("latency_jitter_ms"),
                "quality_score": server.get("quality_score"),
                "last_probe_at": server.get("last_probe_at"),
            }
        if self.sensor_type == "journal":
            events = data.get("event_log", [])
            incident_manager = getattr(self.coordinator, "_incident_manager", None)
            return {
                "event_count": len(events),
                "last_event": dict(events[-1]) if events else None,
                "max_events": MAX_EVENT_LOG,
                "open_incident_count": (
                    incident_manager.open_count if incident_manager is not None else 0
                ),
            }
        if self.sensor_type == "diagnostics":
            diagnostic = data.get("diagnostics", {})
            current_host = diagnostic.get("current_host")
            current_index = (
                self.coordinator.servers.index(current_host) + 1
                if current_host in self.coordinator.servers
                else None
            )
            return {
                "summary": diagnostic.get("summary"),
                "started_at": diagnostic.get("started_at"),
                "last_checked": diagnostic.get("last_checked"),
                "duration_ms": diagnostic.get("duration_ms"),
                "completed": diagnostic.get("completed", 0),
                "total": diagnostic.get("total", len(self.coordinator.servers)),
                "current_vps": f"VPS {current_index}" if current_index else None,
                "servers": [
                    safe_server_diagnostic(item, index)
                    for index, item in enumerate(diagnostic.get("servers", []))
                ],
            }
        if self.sensor_type == "error":
            return {
                "error_code": data.get("last_error_code"),
                "what_to_check": data.get("last_error_suggestion"),
                "active_server": data.get("active_server"),
                "last_check": data.get("last_check"),
            }
        servers = data.get("servers", [])
        if self.index is None or self.index >= len(servers):
            return {}
        server = servers[self.index]
        diagnostic = safe_server_diagnostic(server, self.index)
        diagnostic.update(
            {
                "telegram_latency_ms": server.get("telegram_probe_duration_ms"),
                "quality_score": server.get("quality_score"),
                "median_latency_ms": server.get("median_latency_ms"),
                "latency_jitter_ms": server.get("latency_jitter_ms"),
                "sample_count": server.get("sample_count", 0),
                "success_ratio": server.get("success_ratio"),
                "maintenance": self.coordinator.is_in_maintenance(
                    self.coordinator.servers[self.index]
                ),
            }
        )
        return diagnostic
