"""Tests for bounded and defensive VPS event journal."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "event_journal.py"
)
SPEC = importlib.util.spec_from_file_location("zvertelegram_event_journal", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

MAX_EVENT_LOG = MODULE.MAX_EVENT_LOG
append_event_log = MODULE.append_event_log
normalize_event_log = MODULE.normalize_event_log


def _event(index: int) -> dict[str, str]:
    return {
        "timestamp": f"2026-12-31T00:{index:02d}:00+00:00",
        "type": "vps_switched",
        "message": f"Переключение {index}",
        "host": f"vps-{index}.example",
    }


def test_normalize_rejects_malformed_entries_and_limits_fields() -> None:
    assert normalize_event_log([None, {"timestamp": "now"}, _event(1)]) == [
        _event(1)
    ]


def test_event_log_is_bounded_to_newest_entries() -> None:
    events = [_event(index) for index in range(MAX_EVENT_LOG + 5)]
    normalized = normalize_event_log(events)
    assert len(normalized) == MAX_EVENT_LOG
    assert normalized[0] == _event(5)
    assert normalized[-1] == _event(MAX_EVENT_LOG + 4)


def test_append_does_not_mutate_input() -> None:
    original = [_event(index) for index in range(MAX_EVENT_LOG)]
    snapshot = list(original)
    updated = append_event_log(original, _event(99))
    assert original == snapshot
    assert len(updated) == MAX_EVENT_LOG
    assert updated[-1] == _event(99)


def test_normalize_ignores_non_list_storage() -> None:
    assert normalize_event_log(None) == []
    assert normalize_event_log({"events": [_event(1)]}) == []


def test_structured_fields_are_preserved_and_sanitized() -> None:
    event = {
        **_event(1),
        "event_id": "abc123",
        "incident_id": "incident123",
        "severity": "warning",
        "category": "connectivity",
        "source": "automatic",
        "result": "failed",
        "reason_code": "timeout",
        "duration_ms": 12.345,
    }
    normalized = normalize_event_log([event])
    assert normalized[0]["event_id"] == "abc123"
    assert normalized[0]["incident_id"] == "incident123"
    assert normalized[0]["severity"] == "warning"
    assert normalized[0]["duration_ms"] == 12.3


def test_legacy_event_shape_remains_compatible() -> None:
    legacy = _event(7)
    assert normalize_event_log([legacy]) == [legacy]


def test_host_key_events_never_persist_raw_fingerprints() -> None:
    event = {
        "timestamp": "2027-01-01T10:00:00+00:00",
        "type": "host_key_verification_required",
        "message": "Fingerprint SHA256:private-looking-value",
        "host": "vps.example",
    }
    normalized = normalize_event_log([event])
    assert "private-looking-value" not in normalized[0]["message"]
    assert "independent verification" in normalized[0]["message"]
