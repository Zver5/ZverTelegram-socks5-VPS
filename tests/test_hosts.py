"""Tests for canonical host identity and SSH target normalization."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HOSTS_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "hosts.py"
)
_SPEC = importlib.util.spec_from_file_location("zvertelegram_hosts", HOSTS_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_HOSTS = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _HOSTS
_SPEC.loader.exec_module(_HOSTS)

normalize_host_identity = _HOSTS.normalize_host_identity
normalize_ssh_host = _HOSTS.normalize_ssh_host


def test_normalize_dns_case_and_trailing_dot() -> None:
    assert normalize_host_identity("VPS-A.EXAMPLE.") == "vps-a.example"


def test_normalize_idna_equivalence() -> None:
    assert normalize_host_identity("сервер.рф") == "xn--b1afb6bcb.xn--p1ai"


def test_normalize_ipv6_compresses_and_removes_brackets() -> None:
    assert normalize_host_identity("[2001:0db8:0:0::15]") == "2001:db8::15"


def test_normalize_ipv4_uses_ipaddress_canonical_form() -> None:
    assert normalize_host_identity("192.0.2.15") == "192.0.2.15"


def test_ssh_normalization_preserves_known_hosts_alias_format() -> None:
    assert normalize_ssh_host("[2001:0db8:0:0::15]") == "2001:0db8:0:0::15"
    assert normalize_ssh_host("VPS-A.EXAMPLE.") == "VPS-A.EXAMPLE."
