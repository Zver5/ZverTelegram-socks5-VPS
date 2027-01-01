"""Tests for hybrid backup VPS ranking."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT / "custom_components" / "zvertelegram_socks5_vps" / "selection.py"
)
SPEC = importlib.util.spec_from_file_location("zvertelegram_selection", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

rank_backup_candidates = MODULE.rank_backup_candidates


def _status(host: str, priority: int, score: float | None = None) -> dict:
    return {
        "host": host,
        "priority": priority,
        "telegram": True,
        "state": "telegram_available",
        "quality_score": score,
    }


def test_better_recent_quality_ranks_backup_first() -> None:
    ranked = rank_backup_candidates([
        _status("backup-a", 2, 62.0),
        _status("backup-b", 3, 88.0),
    ])
    assert ranked == ["backup-b", "backup-a"]


def test_close_scores_preserve_configured_priority() -> None:
    ranked = rank_backup_candidates([
        _status("backup-a", 2, 82.0),
        _status("backup-b", 3, 84.0),
    ])
    assert ranked == ["backup-a", "backup-b"]


def test_unknown_quality_is_neutral_not_zero() -> None:
    ranked = rank_backup_candidates([
        _status("backup-a", 2, 10.0),
        _status("backup-b", 3, None),
    ])
    assert ranked == ["backup-b", "backup-a"]


def test_unusable_and_backoff_hosts_are_excluded() -> None:
    maintenance = _status("maintenance", 2, 99.0)
    maintenance["state"] = "maintenance"
    untrusted = _status("untrusted", 3, 99.0)
    untrusted["host_key_update_pending"] = True
    ranked = rank_backup_candidates(
        [_status("healthy", 4, 70.0), maintenance, untrusted,
         _status("retry", 5, 95.0)],
        backoff_hosts={"retry"},
    )
    assert ranked == ["healthy"]


def test_manual_preference_overrides_quality_ranking() -> None:
    ranked = rank_backup_candidates(
        [_status("preferred", 2, 30.0), _status("best", 3, 95.0)],
        manual_preference="preferred",
    )
    assert ranked[0] == "preferred"


def test_sensitivity_controls_score_band_width() -> None:
    statuses = [
        _status("backup-a", 2, 82.0),
        _status("backup-b", 3, 84.0),
    ]
    assert rank_backup_candidates(statuses, sensitivity="low") == [
        "backup-a", "backup-b"
    ]
    assert rank_backup_candidates(statuses, sensitivity="high") == [
        "backup-b", "backup-a"
    ]
