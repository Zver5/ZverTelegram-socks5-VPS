"""Stable Home Assistant entity identity helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from .hosts import normalize_host_identity


def host_key_button_unique_id(entry_id: str, host: str) -> str:
    """Return an order-independent ID for a host-key confirmation button."""
    normalized_host = normalize_host_identity(host)
    digest = hashlib.sha256(normalized_host.encode("utf-8")).hexdigest()[:16]
    return f"{entry_id}_button_confirm_host_key_{digest}"



def obsolete_host_key_button_unique_ids(
    entry_id: str,
    registered_unique_ids: Iterable[str],
    pending_hosts: Iterable[str],
) -> set[str]:
    """Return registered host-key button IDs that are no longer needed."""
    prefix = f"{entry_id}_button_confirm_host_key_"
    pending_unique_ids = {
        host_key_button_unique_id(entry_id, host) for host in pending_hosts
    }
    return {
        unique_id
        for unique_id in registered_unique_ids
        if unique_id.startswith(prefix) and unique_id not in pending_unique_ids
    }
