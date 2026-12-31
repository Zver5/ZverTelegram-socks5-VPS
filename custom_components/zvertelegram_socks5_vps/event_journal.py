"""Bounded and validated persistent event journal for VPS operations."""

from __future__ import annotations

from typing import Any

MAX_EVENT_LOG = 100
_MAX_TEXT_LENGTH = 253


def normalize_event_log(value: Any) -> list[dict[str, str]]:
    """Return only supported, bounded event records from storage."""
    if not isinstance(value, list):
        return []
    events: list[dict[str, str]] = []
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
        event = {
            "timestamp": timestamp[:64],
            "type": event_type[:64],
            "message": message[:_MAX_TEXT_LENGTH],
        }
        host = item.get("host")
        if isinstance(host, str) and host:
            event["host"] = host[:_MAX_TEXT_LENGTH]
        events.append(event)
    return events[-MAX_EVENT_LOG:]


def append_event_log(history: Any, event: dict[str, Any]) -> list[dict[str, str]]:
    """Append one event without mutating input and retain the newest records."""
    return normalize_event_log([*normalize_event_log(history), event])
