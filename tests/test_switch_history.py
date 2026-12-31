"""Tests for bounded and defensive VPS switch history."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "switch_history.py"
)
SPEC = importlib.util.spec_from_file_location(
    "zvertelegram_switch_history", MODULE_PATH
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

MAX_SWITCH_HISTORY = MODULE.MAX_SWITCH_HISTORY
append_switch_event = MODULE.append_switch_event
normalize_switch_history = MODULE.normalize_switch_history


def _event(index: int) -> dict[str, str]:
    return {
        "timestamp": f"2026-12-31T00:{index:02d}:00+00:00",
        "from_server": f"vps-{index}",
        "to_server": f"vps-{index + 1}",
        "reason": "automatic_failover",
        "failure_reason": "telegram_timeout",
    }


def test_normalize_rejects_malformed_entries_and_limits_fields() -> None:
    normalized = normalize_switch_history(
        [
            None,
            {"timestamp": "now", "from_server": "a"},
            _event(1),
        ]
    )

    assert normalized == [_event(1)]


def test_history_is_bounded_to_newest_events() -> None:
    history = [_event(index) for index in range(MAX_SWITCH_HISTORY + 5)]

    normalized = normalize_switch_history(history)

    assert len(normalized) == MAX_SWITCH_HISTORY
    assert normalized[0] == _event(5)
    assert normalized[-1] == _event(MAX_SWITCH_HISTORY + 4)


def test_append_keeps_newest_event_and_does_not_mutate_input() -> None:
    original = [_event(index) for index in range(MAX_SWITCH_HISTORY)]
    snapshot = list(original)

    updated = append_switch_event(original, _event(99))

    assert original == snapshot
    assert len(updated) == MAX_SWITCH_HISTORY
    assert updated[-1] == _event(99)
    assert updated[0] == _event(1)


def test_normalize_ignores_non_list_storage() -> None:
    assert normalize_switch_history(None) == []
    assert normalize_switch_history({"events": [_event(1)]}) == []
