"""Tests for safe SSH process ownership and stale-process cleanup."""

from __future__ import annotations

import importlib.util
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

MODULE_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "zvertelegram_socks5_vps"
    / "process.py"
)
SPEC = importlib.util.spec_from_file_location("tunnel_process", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

read_process_identity = MODULE.read_process_identity
process_matches = MODULE.process_matches
process_identity_matches = MODULE.process_identity_matches
terminate_managed_process = MODULE.terminate_managed_process
find_listener_processes = MODULE.find_listener_processes
process_owns_listener = MODULE.process_owns_listener


def _write_process(
    root: Path, pid: int, argv: list[str], start_time: str = "98765"
) -> Path:
    process_dir = root / str(pid)
    process_dir.mkdir(parents=True)
    # /proc/PID/stat fields after comm start at field 3; starttime is field 22.
    fields = ["S"] + ["0"] * 18 + [start_time]
    (process_dir / "stat").write_text(
        f"{pid} (ssh worker) " + " ".join(fields), encoding="utf-8"
    )
    (process_dir / "cmdline").write_bytes(
        b"\0".join(item.encode() for item in argv) + b"\0"
    )
    (process_dir / "fd").mkdir()
    return process_dir


def test_process_identity_uses_start_time_and_complete_argv(tmp_path: Path) -> None:
    argv = ["ssh", "-N", "-D", "127.0.0.1:1081", "root@vps"]
    _write_process(tmp_path, 321, argv)

    assert read_process_identity(321, tmp_path) == {
        "start_time": "98765",
        "argv": argv,
    }
    assert process_matches(321, "98765", argv, tmp_path)
    assert not process_matches(321, "98764", argv, tmp_path)
    assert not process_matches(321, "98765", argv + ["extra"], tmp_path)


def test_missing_or_malformed_process_is_not_considered_managed(
    tmp_path: Path,
) -> None:
    assert read_process_identity(404, tmp_path) is None
    process_dir = tmp_path / "405"
    process_dir.mkdir()
    (process_dir / "stat").write_text("malformed", encoding="utf-8")
    (process_dir / "cmdline").write_bytes(b"ssh\0")
    assert read_process_identity(405, tmp_path) is None


def test_listener_lookup_reports_pid_and_command(tmp_path: Path) -> None:
    (tmp_path / "net").mkdir()
    (tmp_path / "net" / "tcp").write_text(
        "sl local_address rem_address st tx_queue tr retrnsmt uid timeout inode\n"
        "0: 0100007F:0439 00000000:0000 0A 00000000:00000000 00:00000000 "
        "00000000 1000 0 4242\n",
        encoding="ascii",
    )
    argv = ["ssh", "-N", "-D", "127.0.0.1:1081", "root@vps"]
    process_dir = _write_process(tmp_path, 321, argv)
    (process_dir / "fd" / "5").symlink_to("socket:[4242]")

    assert find_listener_processes("127.0.0.1", 1081, tmp_path) == [
        {"pid": 321, "command": "ssh -N -D 127.0.0.1:1081"}
    ]
    assert find_listener_processes("127.0.0.1", 1082, tmp_path) == []
    assert process_owns_listener(321, "127.0.0.1", 1081, tmp_path)
    assert not process_owns_listener(322, "127.0.0.1", 1081, tmp_path)


def test_time_wait_socket_is_not_reported_as_a_listener(tmp_path: Path) -> None:
    (tmp_path / "net").mkdir()
    (tmp_path / "net" / "tcp").write_text(
        "sl local_address rem_address st tx_queue tr retrnsmt uid timeout inode\n"
        "0: 0100007F:0439 00000000:0000 06 00000000:00000000 00:00000000 "
        "00000000 1000 0 4242\n",
        encoding="ascii",
    )

    assert find_listener_processes("127.0.0.1", 1081, tmp_path) == []


def test_termination_refuses_pid_reuse_or_command_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = ["ssh", "-N", "-D", "127.0.0.1:1081", "root@vps"]
    _write_process(tmp_path, 321, argv)
    killed: list[tuple[int, int]] = []

    monkeypatch.setattr(MODULE.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert not terminate_managed_process(321, "98764", argv, proc_root=tmp_path)
    assert not terminate_managed_process(
        321, "98765", argv + ["not-ours"], proc_root=tmp_path
    )
    assert killed == []


@pytest.mark.parametrize("ignore_sigterm", [False, True])
def test_termination_handles_a_real_process_and_sigkill_escalation(
    ignore_sigterm: bool,
) -> None:
    code = "import signal, time; "
    if ignore_sigterm:
        code += "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    code += "time.sleep(60)"
    child = subprocess.Popen([sys.executable, "-c", code])
    try:
        # /proc/PID/cmdline may be empty briefly between fork and exec.
        # Wait for the child to finish interpreter startup instead of making
        # this process-identity test depend on scheduler timing.
        deadline = time.monotonic() + 2.0
        identity = None
        while time.monotonic() < deadline:
            identity = read_process_identity(child.pid)
            if identity is not None:
                break
            if child.poll() is not None:
                break
            time.sleep(0.01)
        assert identity is not None
        assert terminate_managed_process(
            child.pid,
            identity["start_time"],
            identity["argv"],
            timeout=0.1,
        )
        assert child.wait(timeout=2) is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)


def test_termination_sends_sigterm_only_to_verified_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = ["ssh", "-N", "-D", "127.0.0.1:1081", "root@vps"]
    process_dir = _write_process(tmp_path, 321, argv)
    killed: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        killed.append((pid, sig))
        if sig == signal.SIGTERM:
            shutil.rmtree(process_dir)

    monkeypatch.setattr(MODULE.os, "kill", fake_kill)
    assert terminate_managed_process(321, "98765", argv, proc_root=tmp_path)
    assert killed == [(321, signal.SIGTERM)]



def test_process_identity_status_distinguishes_absent_and_reused_pids(
    tmp_path: Path,
) -> None:
    argv = ["ssh", "-N", "-D", "127.0.0.1:1081", "root@vps"]
    _write_process(tmp_path, 321, argv)

    assert process_identity_matches(404, "98765", argv, tmp_path) is False
    assert process_identity_matches(321, "98764", argv, tmp_path) is False
    assert process_identity_matches(321, "98765", argv, tmp_path) is True


def test_process_identity_status_fails_closed_when_proc_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = ["ssh", "-N", "-D", "127.0.0.1:1081", "root@vps"]
    _write_process(tmp_path, 321, argv)

    monkeypatch.setattr(MODULE, "read_process_identity", lambda *_args: None)

    assert process_identity_matches(321, "98765", argv, tmp_path) is None



def test_listener_lookup_detects_ipv4_wildcard_bind_conflict(
    tmp_path: Path,
) -> None:
    (tmp_path / "net").mkdir()
    (tmp_path / "net" / "tcp").write_text(
        "sl local_address rem_address st tx_queue tr retrnsmt uid timeout inode\n"
        "0: 00000000:0439 00000000:0000 0A 00000000:00000000 00:00000000 "
        "00000000 1000 0 4242\n",
        encoding="ascii",
    )
    argv = ["python", "-m", "foreign_proxy"]
    process_dir = _write_process(tmp_path, 321, argv)
    (process_dir / "fd" / "5").symlink_to("socket:[4242]")

    assert find_listener_processes("127.0.0.1", 1081, tmp_path) == [
        {"pid": 321, "command": "python -m foreign_proxy"}
    ]
    # A wildcard listener is a conflict, not proof that our loopback SSH
    # process owns the specifically configured 127.0.0.1 endpoint.
    assert not process_owns_listener(321, "127.0.0.1", 1081, tmp_path)
