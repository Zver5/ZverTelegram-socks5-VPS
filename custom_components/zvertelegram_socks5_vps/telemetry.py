"""Bounded rolling probe telemetry and quality measurements."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from statistics import median
from typing import Any

MAX_PROBE_SAMPLES = 20
MIN_QUALITY_SAMPLES = 3


def normalize_probe_history(
    value: Any, hosts: Sequence[str] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Validate persisted per-host samples and retain only configured hosts."""
    if not isinstance(value, Mapping):
        return {}
    allowed = set(hosts) if hosts is not None else None
    history: dict[str, list[dict[str, Any]]] = {}
    for host, samples in value.items():
        if not isinstance(host, str) or not host:
            continue
        if allowed is not None and host not in allowed:
            continue
        if not isinstance(samples, list):
            continue
        clean: list[dict[str, Any]] = []
        for sample in samples[-MAX_PROBE_SAMPLES:]:
            if not isinstance(sample, Mapping):
                continue
            timestamp = sample.get("timestamp")
            success = sample.get("success")
            latency = sample.get("latency_ms")
            if not isinstance(timestamp, str) or not isinstance(success, bool):
                continue
            if latency is not None and (
                not isinstance(latency, (int, float))
                or isinstance(latency, bool)
                or latency < 0
                or not math.isfinite(float(latency))
            ):
                latency = None
            clean.append({
                "timestamp": timestamp[:64],
                "success": success,
                "latency_ms": round(latency, 1) if latency is not None else None,
            })
        if clean:
            history[host] = clean
    return history


def record_probe_sample(
    history: Any,
    host: str,
    timestamp: str,
    success: bool,
    latency_ms: Any,
) -> dict[str, list[dict[str, Any]]]:
    """Return a new history with one bounded, validated sample appended."""
    normalized = normalize_probe_history(history)
    if not host or not isinstance(timestamp, str) or not timestamp:
        return normalized
    latency = (
        round(float(latency_ms), 1)
        if isinstance(latency_ms, (int, float))
        and not isinstance(latency_ms, bool)
        and latency_ms >= 0
        and math.isfinite(float(latency_ms))
        else None
    )
    samples = list(normalized.get(host, []))
    samples.append({
        "timestamp": timestamp[:64],
        "success": bool(success),
        "latency_ms": latency if success else None,
    })
    normalized[host] = samples[-MAX_PROBE_SAMPLES:]
    return normalized


def summarize_probe_history(
    samples: Any, min_samples: int = MIN_QUALITY_SAMPLES
) -> dict[str, Any]:
    """Return recent success ratio, median latency, jitter, and a cautious score."""
    if not isinstance(samples, list):
        samples = []
    valid = [
        item for item in samples
        if isinstance(item, Mapping) and isinstance(item.get("success"), bool)
    ]
    count = len(valid)
    successes = sum(item["success"] for item in valid)
    success_ratio = round(successes * 100.0 / count, 1) if count else None
    latencies = [
        float(item["latency_ms"])
        for item in valid
        if item.get("success")
        and isinstance(item.get("latency_ms"), (int, float))
        and not isinstance(item.get("latency_ms"), bool)
    ]
    median_latency = median(latencies) if latencies else None
    jitter = (
        median([abs(value - median_latency) for value in latencies])
        if median_latency is not None
        else None
    )
    quality = None
    if count >= max(1, min_samples) and median_latency is not None:
        latency_score = max(
            0.0, 100.0 * (1.0 - min(median_latency, 1000.0) / 1000.0)
        )
        consistency_score = max(
            0.0, 100.0 * (1.0 - min(jitter or 0.0, 250.0) / 250.0)
        )
        quality = round(
            0.5 * (success_ratio or 0.0)
            + 0.3 * latency_score
            + 0.2 * consistency_score,
            1,
        )
    return {
        "sample_count": count,
        "success_ratio": success_ratio,
        "median_latency_ms": (
            round(median_latency, 1) if median_latency is not None else None
        ),
        "latency_jitter_ms": round(jitter, 1) if jitter is not None else None,
        "quality_score": quality,
    }
