"""Small, testable state machine for tunnel outage notifications."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class TunnelOutageTracker:
    """Emit one alert after a sustained outage and one recovery event."""

    threshold_seconds: float = 600.0
    unavailable_since: float | None = None
    notified: bool = False

    def update(self, available: bool, now: float) -> str | None:
        """Return ``outage`` or ``recovered`` only on state transitions."""
        if available:
            event = "recovered" if self.notified else None
            self.unavailable_since = None
            self.notified = False
            return event

        if self.unavailable_since is None:
            self.unavailable_since = now

        if not self.notified and now - self.unavailable_since >= self.threshold_seconds:
            self.notified = True
            return "outage"
        return None
