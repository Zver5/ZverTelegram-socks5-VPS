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
    servers_before = ["vps-a.example", "vps-b.example", "vps-c.example"]
    servers_after = ["vps-c.example", "vps-a.example", "vps-b.example"]

    ids_before = {
        host: host_key_button_unique_id("entry", host) for host in servers_before
    }
    ids_after = {
        host: host_key_button_unique_id("entry", host) for host in servers_after
    }

    assert servers_before != servers_after
    assert ids_before == ids_after
    assert [ids_before[host] for host in servers_before] != [
        ids_after[host] for host in servers_after
    ]


def test_host_key_button_ids_are_distinct_per_host() -> None:
    first = host_key_button_unique_id("entry", "vps-a.example")
    second = host_key_button_unique_id("entry", "vps-b.example")

    assert first != second


def test_host_key_button_id_normalizes_dns_case_and_trailing_dot() -> None:
    assert host_key_button_unique_id("entry", "VPS-A.EXAMPLE.") == (
        host_key_button_unique_id("entry", "vps-a.example")
    )


def test_cleanup_preserves_pending_ids_and_removes_only_stale_confirmations() -> None:
    active_id = host_key_button_unique_id("entry", "vps-a.example")
    stale_id = host_key_button_unique_id("entry", "vps-b.example")
    legacy_id = "entry_button_confirm_host_key_2"
    unrelated_id = "entry_button_restart_tunnel"

    obsolete = MODULE.obsolete_host_key_button_unique_ids(
        "entry",
        [active_id, stale_id, legacy_id, unrelated_id],
        ["vps-a.example"],
    )

    assert obsolete == {stale_id, legacy_id}
