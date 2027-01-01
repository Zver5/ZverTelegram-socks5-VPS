"""Deterministic hybrid policy for selecting a healthy backup VPS."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


def rank_backup_candidates(
    statuses: Sequence[Mapping[str, Any]],
    *,
    excluded_hosts: Iterable[str] = (),
    backoff_hosts: Iterable[str] = (),
    manual_preference: str | None = None,
    sensitivity: str = "balanced",
) -> list[str]:
    """Rank usable backups by recent quality, then configured priority.

    Unknown quality is treated as neutral, not as zero availability or zero
    latency. Five-point score bands prevent tiny score changes from
    unnecessarily overriding the user's configured VPS order.
    """
    excluded = set(excluded_hosts) | set(backoff_hosts)
    candidates: list[Mapping[str, Any]] = []
    for item in statuses:
        host = item.get("host")
        if not isinstance(host, str) or not host or host in excluded:
            continue
        if not item.get("telegram") or item.get("state") == "maintenance":
            continue
        if item.get("host_key_update_pending"):
            continue
        candidates.append(item)

    band_size = {"low": 10.0, "balanced": 5.0, "high": 2.0}.get(
        sensitivity, 5.0
    )

    def sort_key(item: Mapping[str, Any]) -> tuple[int, int]:
        score = item.get("quality_score")
        if (
            isinstance(score, (int, float))
            and not isinstance(score, bool)
            and math.isfinite(float(score))
        ):
            score_band = int(max(0.0, min(100.0, float(score))) // band_size)
        else:
            score_band = 10  # neutral 50/100 while there is insufficient history
        priority = item.get("priority")
        if not isinstance(priority, int) or isinstance(priority, bool):
            priority = 10_000
        return -score_band, priority

    ranked = sorted(candidates, key=sort_key)
    ordered = [str(item["host"]) for item in ranked]
    if manual_preference in ordered:
        ordered.remove(manual_preference)
        ordered.insert(0, manual_preference)
    return ordered
