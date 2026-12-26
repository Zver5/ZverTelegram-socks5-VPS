"""Safe identification and cleanup of integration-owned SSH processes."""

from __future__ import annotations

import os
import signal
import socket
import time
from pathlib import Path
from typing import Any


def read_process_identity(
    pid: int, proc_root: str | Path = "/proc"
) -> dict[str, Any] | None:
    """Read Linux process start time and argv without trusting a PID alone."""
    process_dir = Path(proc_root) / str(pid)
    try:
        stat = (process_dir / "stat").read_text(encoding="utf-8")
        closing_paren = stat.rfind(")")
        if closing_paren < 0:
            return None
        fields = stat[closing_paren + 2 :].split()
        if len(fields) <= 19:
            return None
        start_time = fields[19]
        raw_cmdline = (process_dir / "cmdline").read_bytes()
        argv = [
            item.decode("utf-8", errors="surrogateescape")
            for item in raw_cmdline.split(b"\0")
            if item
        ]
        if not argv:
            return None
        return {"start_time": start_time, "argv": argv}
    except (OSError, ValueError):
        return None


def process_matches(
    pid: int,
    start_time: str,
    expected_argv: list[str],
    proc_root: str | Path = "/proc",
) -> bool:
    """Return true only when PID, kernel start time and complete argv match."""
    identity = read_process_identity(pid, proc_root)
    return bool(
        identity
        and identity["start_time"] == str(start_time)
        and identity["argv"] == expected_argv
    )


def process_identity_matches(
    pid: int,
    start_time: str,
    expected_argv: list[str],
    proc_root: str | Path = "/proc",
) -> bool | None:
    """Compare process identity, distinguishing absence from unverifiable state.

    False means the PID is definitely absent or belongs to a different process.
    None means the process exists but its identity cannot currently be verified;
    callers must fail closed and retain any recovery metadata.
    """
    process_dir = Path(proc_root) / str(pid)
    try:
        process_dir.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return None

    identity = read_process_identity(pid, proc_root)
    if identity is None:
        # The process may have exited between stat() and reading /proc, or /proc
        # may be temporarily inaccessible. Recheck the directory to distinguish
        # a confirmed exit from an unverifiable live process.
        try:
            process_dir.stat()
        except FileNotFoundError:
            return False
        except OSError:
            return None
        return None

    return (
        identity["start_time"] == str(start_time)
        and identity["argv"] == expected_argv
    )


def terminate_managed_process(
    pid: int,
    start_time: str,
    expected_argv: list[str],
    timeout: float = 4.0,
    proc_root: str | Path = "/proc",
) -> bool:
    """Terminate a process only while its full persisted identity still matches."""
    if not process_matches(pid, start_time, expected_argv, proc_root):
        return False

    # pidfd pins the kernel process identity, eliminating the PID-reuse race
    # between checking /proc and sending a signal.
    pidfd: int | None = None
    if (
        str(proc_root) == "/proc"
        and hasattr(os, "pidfd_open")
        and hasattr(signal, "pidfd_send_signal")
    ):
        try:
            pidfd = os.pidfd_open(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        except OSError:
            # Older kernels may expose the Python API without supporting pidfds.
            pidfd = None

    def send_process_signal(sig: int) -> None:
        if pidfd is not None:
            signal.pidfd_send_signal(pidfd, sig)
        else:
            os.kill(pid, sig)

    try:
        if not process_matches(pid, start_time, expected_argv, proc_root):
            return True
        try:
            send_process_signal(signal.SIGTERM)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not process_matches(pid, start_time, expected_argv, proc_root):
                return True
            time.sleep(0.1)

        # Revalidate before escalation; pidfd still targets only the original process.
        if not process_matches(pid, start_time, expected_argv, proc_root):
            return True
        try:
            send_process_signal(signal.SIGKILL)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if not process_matches(pid, start_time, expected_argv, proc_root):
                return True
            time.sleep(0.05)
        return not process_matches(pid, start_time, expected_argv, proc_root)
    finally:
        if pidfd is not None:
            os.close(pidfd)


def process_owns_listener(
    pid: int, host: str, port: int, proc_root: str | Path = "/proc"
) -> bool:
    """Check only the supplied PID for ownership of the configured listener."""
    try:
        address = socket.inet_aton(host)[::-1].hex().upper()
    except OSError:
        return False

    root = Path(proc_root)
    inodes: set[str] = set()
    try:
        rows = (root / "net" / "tcp").read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return False
    for row in rows:
        fields = row.split()
        if len(fields) < 10 or fields[3] != "0A":
            continue
        local_address, local_port = fields[1].split(":")
        if local_address == address and int(local_port, 16) == port:
            inodes.add(fields[9])
    if not inodes:
        return False

    try:
        for fd in (root / str(pid) / "fd").iterdir():
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.startswith("socket:[") and target[8:-1] in inodes:
                return True
    except OSError:
        return False
    return False


def find_listener_processes(
    host: str, port: int, proc_root: str | Path = "/proc"
) -> list[dict[str, Any]]:
    """Find Linux processes owning an IPv4 TCP LISTEN socket for host:port."""
    try:
        address = socket.inet_aton(host)[::-1].hex().upper()
    except OSError:
        return []

    root = Path(proc_root)
    inodes: set[str] = set()
    try:
        rows = (root / "net" / "tcp").read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return []

    for row in rows:
        fields = row.split()
        if len(fields) < 10 or fields[3] != "0A":
            continue
        local_address, local_port = fields[1].split(":")
        # An IPv4 wildcard listener also occupies a specific IPv4 loopback
        # address on the same port, so include 0.0.0.0 when finding conflicts.
        if local_address in {address, "00000000"} and int(local_port, 16) == port:
            inodes.add(fields[9])
    if not inodes:
        return []

    owners: list[dict[str, Any]] = []
    try:
        process_dirs = (
            item for item in root.iterdir() if item.name.isdigit() and item.is_dir()
        )
        for process_dir in process_dirs:
            try:
                for fd in (process_dir / "fd").iterdir():
                    try:
                        target = os.readlink(fd)
                    except OSError:
                        continue
                    if target.startswith("socket:[") and target[8:-1] in inodes:
                        pid = int(process_dir.name)
                        identity = read_process_identity(pid, root)
                        argv = identity["argv"] if identity else []
                        owners.append(
                            {
                                "pid": pid,
                                "command": " ".join(argv[:4]) if argv else "unknown",
                            }
                        )
                        break
            except OSError:
                continue
    except OSError:
        return []
    return owners
