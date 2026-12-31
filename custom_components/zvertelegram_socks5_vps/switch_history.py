"""Bounded, validated persistence helpers for VPS switch history."""

from __future__ import annotations

from typing import Any

MAX_SWITCH_HISTORY = 20
_MAX_TEXT_LENGTH = 253


def normalize_switch_history(value: Any) -> list[dict[str, str]]:
    """Return a bounded list containing only safe, supported switch fields."""
    if not isinstance(value, list):
        return []

    events: list[dict[str, str]] = []
    for item in value[-MAX_SWITCH_HISTORY:]:
        if not isinstance(item, dict):
            continue
        timestamp = item.get("timestamp")
        from_server = item.get("from_server")
        to_server = item.get("to_server")
        reason = item.get("reason")
        if not all(
            isinstance(field, str) and field
            for field in (timestamp, from_server, to_server, reason)
        ):
            continue

        event = {
            "timestamp": timestamp[:64],
            "from_server": from_server[:_MAX_TEXT_LENGTH],
            "to_server": to_server[:_MAX_TEXT_LENGTH],
            "reason": reason[:64],
        }
        failure_reason = item.get("failure_reason")
        if isinstance(failure_reason, str) and failure_reason:
            event["failure_reason"] = failure_reason[:128]
        events.append(event)

    return events[-MAX_SWITCH_HISTORY:]


def append_switch_event(
    history: Any, event: dict[str, Any]
) -> list[dict[str, str]]:
    """Append one validated event and retain only the newest entries."""
    normalized = normalize_switch_history(history)
    return normalize_switch_history([*normalized, event])
