"""Per-server retry backoff for managed SSH tunnel starts."""

from __future__ import annotations

import time


class ServerStartBackoff:
    """Track independent exponential retry windows for each configured VPS."""

    def __init__(self) -> None:
        self._failures: dict[str, int] = {}
        self._retry_after: dict[str, float] = {}

    def failure_count(self, host: str) -> int:
        """Return the number of consecutive failed starts for one VPS."""
        return self._failures.get(host, 0)

    def remaining(self, host: str, now: float | None = None) -> int:
        """Return the rounded-up retry delay in seconds."""
        retry_after = self._retry_after.get(host)
        if retry_after is None:
            return 0
        current = time.monotonic() if now is None else now
        return max(0, int(retry_after - current + 0.999))

    def record_failure(
        self,
        host: str,
        *,
        base_delay: int,
        max_delay: int,
        now: float | None = None,
    ) -> tuple[int, int]:
        """Record a failed start and return (failure count, next delay)."""
        failures = self._failures.get(host, 0) + 1
        self._failures[host] = failures
        delay = min(base_delay * (2 ** min(failures - 1, 10)), max_delay)
        current = time.monotonic() if now is None else now
        self._retry_after[host] = current + delay
        return failures, delay

    def clear(self, host: str) -> None:
        """Clear retry state after a successful persistent tunnel start."""
        self._failures.pop(host, None)
        self._retry_after.pop(host, None)
