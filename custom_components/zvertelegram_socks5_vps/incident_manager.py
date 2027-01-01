"""Small persistent incident lifecycle for VPS connectivity events."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

MAX_INCIDENTS = 100

_OPEN_EVENT_SPECS: dict[str, tuple[str, str]] = {
    "vps_unavailable": ("connectivity", "warning"),
    "tunnel_error": ("tunnel", "critical"),
    "host_key_verification_required": ("security", "critical"),
    "manual_switch_failed": ("switch", "warning"),
    "tunnel_restart_failed": ("tunnel", "warning"),
    "tunnel_outage": ("tunnel", "critical"),
    "outage": ("tunnel", "critical"),
    "backup_vps_degraded": ("redundancy", "warning"),
    "primary_vps_unavailable": ("connectivity", "warning"),
    "host_key_scan_failed": ("security", "warning"),
    "host_key_update_failed": ("security", "critical"),
}
_RESOLVE_EVENT_SPECS: dict[str, str] = {
    "vps_recovered": "connectivity",
    "tunnel_recovered": "tunnel",
    "host_key_verified": "security",
    "host_key_updated": "security",
    "recovered": "tunnel",
    "backup_vps_recovered": "redundancy",
    "vps_switched": "switch",
    "tunnel_restarted": "tunnel",
}


def normalize_incidents(value: Any) -> list[dict[str, Any]]:
    """Validate persisted incident records without trusting stored data."""
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        fields = (
            item.get("incident_id"), item.get("category"), item.get("status"),
            item.get("first_seen"), item.get("last_seen"),
        )
        if not all(isinstance(field, str) and field for field in fields):
            continue
        incident_id, category, status, first_seen, last_seen = fields
        if status not in {"open", "resolved"}:
            continue
        occurrences = item.get("occurrences", 1)
        if not isinstance(occurrences, int) or isinstance(occurrences, bool):
            occurrences = 1
        incident: dict[str, Any] = {
            "incident_id": incident_id[:64], "category": category[:32],
            "status": status, "first_seen": first_seen[:64],
            "last_seen": last_seen[:64], "occurrences": max(1, occurrences),
        }
        for field in ("host", "severity", "summary", "reason_code", "resolved_at"):
            value_text = item.get(field)
            if isinstance(value_text, str) and value_text:
                incident[field] = value_text[:253]
        normalized.append(incident)
    open_items = [item for item in normalized if item["status"] == "open"]
    resolved_items = [item for item in normalized if item["status"] == "resolved"]
    remaining = max(0, MAX_INCIDENTS - len(open_items))
    return open_items + resolved_items[-remaining:] if remaining else open_items


class IncidentManager:
    """Deduplicate repeated failures and close incidents on matching recovery."""

    def __init__(self, incidents: Any = None) -> None:
        self._incidents = normalize_incidents(incidents)

    @property
    def incidents(self) -> list[dict[str, Any]]:
        """Return a defensive snapshot of retained incidents."""
        return [dict(item) for item in self._incidents]

    @property
    def open_count(self) -> int:
        """Return the number of unresolved incidents."""
        return sum(item["status"] == "open" for item in self._incidents)

    def apply(self, event: dict[str, Any]) -> str | None:
        """Attach an incident ID to an event and update the incident lifecycle."""
        event_type = event.get("type")
        host = event.get("host")
        timestamp = event.get("timestamp")
        if not isinstance(timestamp, str):
            return None
        if event_type in _OPEN_EVENT_SPECS:
            category, default_severity = _OPEN_EVENT_SPECS[event_type]
            incident = next((
                item for item in reversed(self._incidents)
                if item["status"] == "open" and item["category"] == category
                and item.get("host") == host
            ), None)
            if incident is None:
                incident = {
                    "incident_id": uuid4().hex, "category": category,
                    "status": "open", "first_seen": timestamp,
                    "last_seen": timestamp, "occurrences": 0,
                    "severity": event.get("severity", default_severity),
                }
                if isinstance(host, str) and host:
                    incident["host"] = host[:253]
                self._incidents.append(incident)
            incident["last_seen"] = timestamp
            incident["occurrences"] += 1
            incident["summary"] = str(event.get("message", ""))[:253]
            reason_code = event.get("reason_code")
            if isinstance(reason_code, str) and reason_code:
                incident["reason_code"] = reason_code[:64]
            event["incident_id"] = incident["incident_id"]
            self._trim()
            return incident["incident_id"]
        category = _RESOLVE_EVENT_SPECS.get(event_type)
        if category is None:
            return None
        incident = next((
            item for item in reversed(self._incidents)
            if item["status"] == "open" and item["category"] == category
            and item.get("host") == host
        ), None)
        if incident is None:
            return None
        incident["status"] = "resolved"
        incident["last_seen"] = timestamp
        incident["resolved_at"] = timestamp
        event["incident_id"] = incident["incident_id"]
        self._trim()
        return incident["incident_id"]

    def _trim(self) -> None:
        """Keep all open incidents and only the newest resolved records."""
        open_items = [item for item in self._incidents if item["status"] == "open"]
        resolved_items = [
            item for item in self._incidents if item["status"] == "resolved"
        ]
        remaining = max(0, MAX_INCIDENTS - len(open_items))
        self._incidents = (
            open_items + resolved_items[-remaining:] if remaining else open_items
        )
