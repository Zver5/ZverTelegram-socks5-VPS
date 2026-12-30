"""Tests for independent per-VPS start retry backoff."""

from __future__ import annotations

import importlib.util
from pathlib import Path


ROOT = Path(__file__).parents[1]
MODULE_PATH = ROOT / "custom_components" / "zvertelegram_socks5_vps" / "retry.py"
SPEC = importlib.util.spec_from_file_location("zvertelegram_retry", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

ServerStartBackoff = MODULE.ServerStartBackoff


def test_backoff_grows_exponentially_and_is_capped() -> None:
    backoff = ServerStartBackoff()

    assert backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100) == (1, 30)
    assert backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100) == (2, 60)
    assert backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100) == (3, 120)
    assert backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100) == (4, 240)
    assert backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100) == (5, 300)


def test_backoff_is_independent_per_server() -> None:
    backoff = ServerStartBackoff()
    backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100)

    assert backoff.remaining("vps-a", now=100) == 30
    assert backoff.remaining("vps-b", now=100) == 0


def test_backoff_remaining_rounds_up_and_expires() -> None:
    backoff = ServerStartBackoff()
    backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100)

    assert backoff.remaining("vps-a", now=100.1) == 30
    assert backoff.remaining("vps-a", now=129.1) == 1
    assert backoff.remaining("vps-a", now=130) == 0


def test_success_clears_failure_history() -> None:
    backoff = ServerStartBackoff()
    backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100)
    backoff.clear("vps-a")

    assert backoff.remaining("vps-a", now=100) == 0
    assert backoff.record_failure("vps-a", base_delay=30, max_delay=300, now=100) == (1, 30)
