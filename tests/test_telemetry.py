"""Tests for bounded per-VPS probe telemetry."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT / "custom_components" / "zvertelegram_socks5_vps" / "telemetry.py"
)
SPEC = importlib.util.spec_from_file_location("zvertelegram_telemetry", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

MAX_PROBE_SAMPLES = MODULE.MAX_PROBE_SAMPLES
normalize_probe_history = MODULE.normalize_probe_history
record_probe_sample = MODULE.record_probe_sample
summarize_probe_history = MODULE.summarize_probe_history


def test_history_is_bounded_and_does_not_mutate_input() -> None:
    history = {}
    for index in range(MAX_PROBE_SAMPLES + 4):
        history = record_probe_sample(
            history, "vps-a", f"2027-01-01T10:{index:02d}:00Z", True, 50 + index
        )
    assert len(history["vps-a"]) == MAX_PROBE_SAMPLES
    assert history["vps-a"][0]["latency_ms"] == 54


def test_quality_requires_enough_real_samples() -> None:
    samples = [
        {"timestamp": "t1", "success": True, "latency_ms": 50},
        {"timestamp": "t2", "success": True, "latency_ms": 55},
    ]
    assert summarize_probe_history(samples)["quality_score"] is None
    samples.append({"timestamp": "t3", "success": False, "latency_ms": None})
    summary = summarize_probe_history(samples)
    assert summary["sample_count"] == 3
    assert summary["success_ratio"] == 66.7
    assert summary["quality_score"] is not None


def test_missing_latency_is_not_interpreted_as_zero() -> None:
    summary = summarize_probe_history([
        {"timestamp": "t1", "success": True, "latency_ms": None},
        {"timestamp": "t2", "success": False, "latency_ms": None},
        {"timestamp": "t3", "success": True, "latency_ms": None},
    ])
    assert summary["median_latency_ms"] is None
    assert summary["quality_score"] is None


def test_restore_filters_unknown_hosts_and_malformed_samples() -> None:
    restored = normalize_probe_history(
        {
            "known": [{"timestamp": "t", "success": True, "latency_ms": 12}],
            "removed": [{"timestamp": "t", "success": True, "latency_ms": 10}],
            "bad": [{"timestamp": 1, "success": "yes", "latency_ms": -2}],
        },
        ["known"],
    )
    assert list(restored) == ["known"]
    assert restored["known"][0]["latency_ms"] == 12


def test_non_finite_latency_is_discarded() -> None:
    history = record_probe_sample(
        {}, "vps-a", "2027-01-01T10:00:00Z", True, float("inf")
    )
    assert history["vps-a"][0]["latency_ms"] is None


def test_minimum_sample_threshold_can_be_tuned() -> None:
    samples = [
        {"timestamp": f"t{index}", "success": True, "latency_ms": 40 + index}
        for index in range(4)
    ]
    assert summarize_probe_history(samples, min_samples=5)["quality_score"] is None
    samples.append({"timestamp": "t5", "success": True, "latency_ms": 44})
    assert summarize_probe_history(samples, min_samples=5)["quality_score"] is not None
