"""Bounded, backward-compatible event journal for VPS operations."""

from __future__ import annotations

import math
from typing import Any

MAX_EVENT_LOG = 500
_MAX_TEXT_LENGTH = 253

_OPTIONAL_TEXT_FIELDS = (
    "event_id", "incident_id", "severity", "category", "reason_code",
    "source", "result", "from_server", "to_server",
)


def normalize_event_log(value: Any) -> list[dict[str, Any]]:
    """Return supported, bounded event records from old or current storage."""
    if not isinstance(value, list):
        return []
    events: list[dict[str, Any]] = []
    for item in value[-MAX_EVENT_LOG:]:
        if not isinstance(item, dict):
            continue
        timestamp = item.get("timestamp")
        event_type = item.get("type")
        message = item.get("message")
        if not all(
            isinstance(field, str) and field
            for field in (timestamp, event_type, message)
        ):
            continue
        safe_message = message
        if "host_key" in event_type.casefold():
            safe_message = (
                "SSH host key requires independent verification; "
                "no key was trusted automatically."
            )
        event: dict[str, Any] = {
            "timestamp": timestamp[:64],
            "type": event_type[:64],
            "message": safe_message[:_MAX_TEXT_LENGTH],
        }
        for field in _OPTIONAL_TEXT_FIELDS:
            field_value = item.get(field)
            if isinstance(field_value, str) and field_value:
                event[field] = field_value[:_MAX_TEXT_LENGTH]
        host = item.get("host")
        if isinstance(host, str) and host:
            event["host"] = host[:_MAX_TEXT_LENGTH]
        duration_ms = item.get("duration_ms")
        if (
            isinstance(duration_ms, (int, float))
            and not isinstance(duration_ms, bool)
            and duration_ms >= 0
            and math.isfinite(float(duration_ms))
        ):
            event["duration_ms"] = round(duration_ms, 1)
        events.append(event)
    return events[-MAX_EVENT_LOG:]


def append_event_log(history: Any, event: dict[str, Any]) -> list[dict[str, Any]]:
    """Append one event without mutating input and retain the newest records."""
    return normalize_event_log([*normalize_event_log(history), event])
