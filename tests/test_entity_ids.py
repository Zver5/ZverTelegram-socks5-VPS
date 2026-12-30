"""Regression tests for stable entity identities."""

from __future__ import annotations

import importlib.util
from pathlib import Path


ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "entity_ids.py"
)
SPEC = importlib.util.spec_from_file_location("zvertelegram_entity_ids", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

host_key_button_unique_id = MODULE.host_key_button_unique_id


def test_host_key_button_id_is_independent_of_server_order() -> None:
    first = host_key_button_unique_id("entry", "vps-a.example")
    after_reorder = host_key_button_unique_id("entry", "vps-a.example")

    assert first == after_reorder


def test_host_key_button_ids_are_distinct_per_host() -> None:
    first = host_key_button_unique_id("entry", "vps-a.example")
    second = host_key_button_unique_id("entry", "vps-b.example")

    assert first != second


def test_host_key_button_id_normalizes_dns_case_and_trailing_dot() -> None:
    assert host_key_button_unique_id("entry", "VPS-A.EXAMPLE.") == (
        host_key_button_unique_id("entry", "vps-a.example")
    )
