"""Tests for persistent, deduplicated VPS incident lifecycle."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT / "custom_components" / "zvertelegram_socks5_vps" / "incident_manager.py"
)
SPEC = importlib.util.spec_from_file_location("zvertelegram_incident_manager", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

IncidentManager = MODULE.IncidentManager


def _event(event_type: str, timestamp: str, host: str = "vps-a.example") -> dict:
    return {
        "type": event_type, "timestamp": timestamp, "host": host,
        "message": event_type, "severity": "warning",
    }


def test_repeated_failure_updates_one_open_incident() -> None:
    manager = IncidentManager()
    first = _event("vps_unavailable", "2027-01-01T10:00:00+00:00")
    second = _event("vps_unavailable", "2027-01-01T10:01:00+00:00")
    first_id = manager.apply(first)
    second_id = manager.apply(second)
    assert first_id == second_id
    assert first["incident_id"] == second["incident_id"]
    assert manager.open_count == 1
    assert manager.incidents[0]["occurrences"] == 2


def test_recovery_closes_matching_incident() -> None:
    manager = IncidentManager()
    opened = _event("vps_unavailable", "2027-01-01T10:00:00+00:00")
    recovered = _event("vps_recovered", "2027-01-01T10:05:00+00:00")
    incident_id = manager.apply(opened)
    assert manager.apply(recovered) == incident_id
    assert recovered["incident_id"] == incident_id
    assert manager.open_count == 0
    assert manager.incidents[0]["status"] == "resolved"


def test_incidents_are_isolated_by_host() -> None:
    manager = IncidentManager()
    first = manager.apply(_event("vps_unavailable", "2027-01-01T10:00:00+00:00"))
    second = manager.apply(
        _event("vps_unavailable", "2027-01-01T10:00:00+00:00", "vps-b.example")
    )
    assert first != second
    assert manager.open_count == 2


def test_open_incidents_survive_storage_restore() -> None:
    original = IncidentManager()
    original.apply(_event("vps_unavailable", "2027-01-01T10:00:00+00:00"))
    restored = IncidentManager(original.incidents)
    assert restored.open_count == 1
    assert restored.incidents[0]["status"] == "open"
