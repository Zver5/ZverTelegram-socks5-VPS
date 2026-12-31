"""Tests for backup VPS degradation tracking."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "backup_health.py"
)
SPEC = importlib.util.spec_from_file_location("zvertelegram_backup_health", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

BackupHealthMonitor = MODULE.BackupHealthMonitor


def test_backup_is_degraded_only_after_consecutive_failures() -> None:
    monitor = BackupHealthMonitor(failure_threshold=2)

    assert monitor.update(["primary", "backup"], "primary", {"backup": False}) == set()
    assert monitor.update(["primary", "backup"], "primary", {"backup": False}) == {
        "backup"
    }


def test_recovery_clears_degraded_state_and_failure_count() -> None:
    monitor = BackupHealthMonitor(failure_threshold=2)
    monitor.update(["primary", "backup"], "primary", {"backup": False})
    monitor.update(["primary", "backup"], "primary", {"backup": False})

    assert monitor.update(["primary", "backup"], "primary", {"backup": True}) == set()
    assert monitor.update(["primary", "backup"], "primary", {"backup": False}) == set()


def test_active_vps_is_not_reported_as_degraded_backup() -> None:
    monitor = BackupHealthMonitor(failure_threshold=1)

    assert monitor.update(
        ["primary", "backup"], "backup", {"primary": False, "backup": False}
    ) == {"primary"}


def test_removed_hosts_are_removed_from_monitoring_state() -> None:
    monitor = BackupHealthMonitor(failure_threshold=1)
    monitor.update(["primary", "backup"], "primary", {"backup": False})

    assert monitor.update(["primary"], "primary", {}) == set()
    assert monitor._failure_counts == {}


def test_invalid_failure_threshold_is_rejected() -> None:
    try:
        BackupHealthMonitor(failure_threshold=0)
    except ValueError as err:
        assert "at least one" in str(err)
    else:
        raise AssertionError("Expected ValueError")
