"""Stable Home Assistant entity identity helpers."""

from __future__ import annotations

import hashlib


def host_key_button_unique_id(entry_id: str, host: str) -> str:
    """Return an order-independent ID for a host-key confirmation button."""
    normalized_host = host.rstrip(".").casefold()
    digest = hashlib.sha256(normalized_host.encode("utf-8")).hexdigest()[:16]
    return f"{entry_id}_button_confirm_host_key_{digest}"
