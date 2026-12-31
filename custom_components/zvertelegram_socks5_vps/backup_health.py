"""Track consecutive health-check failures for non-active VPS instances."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


class BackupHealthMonitor:
    """Mark non-active VPS instances degraded after consecutive failed probes."""

    def __init__(self, failure_threshold: int = 2) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least one")
        self.failure_threshold = failure_threshold
        self._failure_counts: dict[str, int] = {}
        self.degraded_hosts: set[str] = set()

    def update(
        self,
        hosts: Sequence[str],
        active_host: str | None,
        availability: Mapping[str, bool],
    ) -> set[str]:
        """Update non-active VPS health and return the currently degraded hosts."""
        monitored_hosts = set(hosts)
        if active_host is not None:
            monitored_hosts.discard(active_host)

        for host in self._failure_counts.keys() - monitored_hosts:
            self._failure_counts.pop(host, None)
        self.degraded_hosts.intersection_update(monitored_hosts)

        for host in monitored_hosts:
            if availability.get(host, False):
                self._failure_counts.pop(host, None)
                self.degraded_hosts.discard(host)
                continue

            failures = self._failure_counts.get(host, 0) + 1
            self._failure_counts[host] = failures
            if failures >= self.failure_threshold:
                self.degraded_hosts.add(host)

        return set(self.degraded_hosts)
