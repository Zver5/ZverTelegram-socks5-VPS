"""Tests for rate-limited persistent tunnel notifications."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

MODULE_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "notifications.py"
)
SPEC = importlib.util.spec_from_file_location("tunnel_notifications", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)
TunnelOutageTracker = MODULE.TunnelOutageTracker


@pytest.mark.parametrize("started_at", [0.0, 10.0])
def test_short_outage_does_not_notify_or_create_recovery_notice(
    started_at: float,
) -> None:
    tracker = TunnelOutageTracker(threshold_seconds=600)
    assert tracker.update(False, started_at) is None
    assert tracker.update(False, started_at + 599.9) is None
    assert tracker.update(True, started_at + 600.0) is None


def test_sustained_outage_notifies_once() -> None:
    tracker = TunnelOutageTracker(threshold_seconds=600)
    assert tracker.update(False, 0.0) is None
    assert tracker.update(False, 599.0) is None
    assert tracker.update(False, 600.0) == "outage"
    assert tracker.update(False, 900.0) is None


def test_recovery_is_emitted_once_after_alerted_outage() -> None:
    tracker = TunnelOutageTracker(threshold_seconds=600)
    tracker.update(False, 10.0)
    assert tracker.update(False, 610.0) == "outage"
    assert tracker.update(True, 611.0) == "recovered"
    assert tracker.update(True, 612.0) is None


def test_outage_duration_is_recorded_even_when_no_alert_was_sent() -> None:
    tracker = TunnelOutageTracker(threshold_seconds=600)
    assert tracker.update(False, 10.0) is None
    assert tracker.update(True, 13.5) is None
    assert tracker.last_outage_duration_seconds == 3.5


def test_sustained_outage_duration_is_available_on_recovery() -> None:
    tracker = TunnelOutageTracker(threshold_seconds=10)
    assert tracker.update(False, 1.0) is None
    assert tracker.update(False, 11.0) == "outage"
    assert tracker.update(True, 16.25) == "recovered"
    assert tracker.last_outage_duration_seconds == 15.25


def test_new_outage_after_recovery_gets_a_new_timer() -> None:
    tracker = TunnelOutageTracker(threshold_seconds=10)
    tracker.update(False, 0.0)
    assert tracker.update(False, 10.0) == "outage"
    assert tracker.update(True, 11.0) == "recovered"
    assert tracker.last_outage_duration_seconds == 11.0
    assert tracker.update(False, 100.0) is None
    assert tracker.last_outage_duration_seconds is None
    assert tracker.update(False, 109.9) is None
    assert tracker.update(False, 110.0) == "outage"
