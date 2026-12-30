"""Canonical host identity and SSH-compatible host formatting helpers."""

from __future__ import annotations

import ipaddress


def normalize_host_identity(host: str) -> str:
    """Canonicalize a host for duplicate detection and stable entity identity."""
    value = str(host).strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return ipaddress.ip_address(value).compressed.casefold()
    except ValueError:
        value = value.rstrip(".")
        try:
            return value.encode("idna").decode("ascii").casefold()
        except UnicodeError:
            return value.casefold()


def normalize_ssh_host(host: str) -> str:
    """Normalize an SSH target while preserving its historical known_hosts alias."""
    value = str(host).strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return value.encode("idna").decode("ascii")
    except UnicodeError:
        return value
