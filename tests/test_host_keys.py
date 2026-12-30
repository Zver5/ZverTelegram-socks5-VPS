"""Tests for safe SSH host-key recovery helpers."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]
PACKAGE_PATH = ROOT / "custom_components" / "zvertelegram_socks5_vps"
for package_name, package_path in (
    ("custom_components", ROOT / "custom_components"),
    ("custom_components.zvertelegram_socks5_vps", PACKAGE_PATH),
):
    package = types.ModuleType(package_name)
    package.__path__ = [str(package_path)]  # type: ignore[attr-defined]
    sys.modules[package_name] = package

_HOSTS_SPEC = importlib.util.spec_from_file_location(
    "custom_components.zvertelegram_socks5_vps.hosts", PACKAGE_PATH / "hosts.py"
)
assert _HOSTS_SPEC is not None and _HOSTS_SPEC.loader is not None
_HOSTS_MODULE = importlib.util.module_from_spec(_HOSTS_SPEC)
sys.modules[_HOSTS_SPEC.name] = _HOSTS_MODULE
_HOSTS_SPEC.loader.exec_module(_HOSTS_MODULE)

HOST_KEYS_PATH = PACKAGE_PATH / "host_keys.py"
_SPEC = importlib.util.spec_from_file_location(
    "custom_components.zvertelegram_socks5_vps.host_keys", HOST_KEYS_PATH
)
assert _SPEC is not None and _SPEC.loader is not None
_HOST_KEYS = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _HOST_KEYS
sys.modules["tunnel_host_keys"] = _HOST_KEYS
_SPEC.loader.exec_module(_HOST_KEYS)

HostKeyScanError = _HOST_KEYS.HostKeyScanError
HostKeyUpdateError = _HOST_KEYS.HostKeyUpdateError
host_key_alias = _HOST_KEYS.host_key_alias
is_host_key_changed_error = _HOST_KEYS.is_host_key_changed_error
is_host_key_unknown_error = _HOST_KEYS.is_host_key_unknown_error
is_host_key_verification_error = _HOST_KEYS.is_host_key_verification_error
parse_host_keyscan_output = _HOST_KEYS.parse_host_keyscan_output
replace_host_keys = _HOST_KEYS.replace_host_keys
scan_host_keys = _HOST_KEYS.scan_host_keys
ensure_known_hosts_file = _HOST_KEYS.ensure_known_hosts_file


def test_host_key_mismatch_detection_is_specific() -> None:
    assert is_host_key_changed_error("WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!")
    assert is_host_key_changed_error(
        "Host key verification failed. Offending ED25519 key in known_hosts"
    )
    assert not is_host_key_changed_error("Permission denied (publickey).")
    assert not is_host_key_changed_error("Connection timed out")


def test_unknown_first_contact_key_is_detected_separately_from_a_changed_key() -> None:
    detail = (
        "No ED25519 host key is known for vps.example and you have requested strict checking.\n"
        "Host key verification failed."
    )
    assert is_host_key_unknown_error(detail)
    assert is_host_key_verification_error(detail)
    assert not is_host_key_changed_error(detail)
    assert is_host_key_verification_error(
        "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!"
    )
    assert not is_host_key_unknown_error("Permission denied (publickey).")


def test_host_key_alias_uses_non_default_ssh_port() -> None:
    assert host_key_alias("192.0.2.10", 22) == "192.0.2.10"
    assert host_key_alias("192.0.2.10", 2222) == "[192.0.2.10]:2222"
    assert host_key_alias("[2001:db8::10]", 2222) == "[2001:db8::10]:2222"


def test_keyscan_parser_keeps_only_keys_for_the_selected_vps() -> None:
    output = (
        "# 192.0.2.10:2222 SSH-2.0-OpenSSH\n"
        "[192.0.2.10]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA==\n"
        "[192.0.2.10]:2222 ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQ==\n"
        "[192.0.2.11]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA==\n"
        "[192.0.2.10]:2222 ssh-dss AAAAB3NzaC1kc3MAAA==\n"
        "[192.0.2.10]:2222 ssh-ed25519 not-base64!\n"
    )
    keys = parse_host_keyscan_output(output, "192.0.2.10", 2222)
    assert len(keys) == 2
    assert all(line.startswith("[192.0.2.10]:2222 ") for line in keys)
    assert {line.split()[1] for line in keys} == {"ssh-ed25519", "ssh-rsa"}


def test_keyscan_parser_handles_default_port_ipv6() -> None:
    output = "2001:db8::10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA==\n"
    assert parse_host_keyscan_output(output, "[2001:db8::10]", 22) == [
        "2001:db8::10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="
    ]


def test_scan_host_keys_returns_sha256_fingerprints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key_line = "192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="
    calls: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(command)
        if command[0] == "/usr/bin/ssh-keyscan":
            return SimpleNamespace(
                stdout=key_line + "\n",
                stderr="",
                returncode=0,
            )
        return SimpleNamespace(
            stdout="256 SHA256:AbCdEf1234567890 key (ED25519)\n",
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(
        "tunnel_host_keys.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    monkeypatch.setattr("tunnel_host_keys.subprocess.run", fake_run)

    keys, fingerprints = scan_host_keys("192.0.2.10", 22)
    assert keys == [key_line]
    assert fingerprints == ["ED25519 SHA256:AbCdEf1234567890"]
    assert calls[0][0] == "/usr/bin/ssh-keyscan"
    assert calls[1][1] == "-lf"
    assert calls[1][3:] == ["-E", "sha256"]


def test_scan_host_keys_rejects_an_empty_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "tunnel_host_keys.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    monkeypatch.setattr(
        "tunnel_host_keys.subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(
            stdout="# no keys\n",
            stderr="connection timed out",
            returncode=1,
        ),
    )
    with pytest.raises(HostKeyScanError, match="No valid host keys"):
        scan_host_keys("192.0.2.10", 22)


def test_replace_host_keys_backs_up_and_changes_only_selected_vps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known_hosts = tmp_path / "zvertelegram_socks5_vps_known_hosts"
    original = (
        "192.0.2.10 ssh-ed25519 OLDKEYDATA\n"
        "192.0.2.11 ssh-ed25519 OTHERKEYDATA\n"
    )
    known_hosts.write_text(original, encoding="utf-8")
    new_key = "192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(command)
        temporary = Path(command[-1])
        alias = command[command.index("-R") + 1]
        lines = temporary.read_text(encoding="utf-8").splitlines()
        temporary.write_text(
            "".join(
                f"{line}\n"
                for line in lines
                if not line.split() or line.split()[0] != alias
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        "tunnel_host_keys.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )
    monkeypatch.setattr("tunnel_host_keys.subprocess.run", fake_run)

    backup = replace_host_keys(known_hosts, "192.0.2.10", 22, [new_key])
    updated = known_hosts.read_text(encoding="utf-8")

    assert backup is not None
    assert Path(backup).read_text(encoding="utf-8") == original
    assert "OLDKEYDATA" not in updated
    assert "OTHERKEYDATA" in updated
    assert new_key in updated
    assert known_hosts.stat().st_mode & 0o777 == 0o600
    assert Path(backup).stat().st_mode & 0o777 == 0o600
    assert commands[0][commands[0].index("-R") + 1] == "192.0.2.10"


def test_replace_host_keys_refuses_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "actual_known_hosts"
    target.write_text("", encoding="utf-8")
    link = tmp_path / "known_hosts_link"
    link.symlink_to(target)
    with pytest.raises(HostKeyUpdateError, match="must not be a symlink"):
        replace_host_keys(
            link,
            "192.0.2.10",
            22,
            ["192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="],
        )


def test_replace_host_keys_preserves_original_when_ssh_keygen_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known_hosts = tmp_path / "zvertelegram_socks5_vps_known_hosts"
    original = "192.0.2.10 ssh-ed25519 OLDKEYDATA\\n"
    known_hosts.write_text(original, encoding="utf-8")

    def fail_remove(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="simulated ssh-keygen failure",
        )

    monkeypatch.setattr(
        "tunnel_host_keys.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )
    monkeypatch.setattr("tunnel_host_keys.subprocess.run", fail_remove)

    with pytest.raises(HostKeyUpdateError, match="simulated ssh-keygen failure"):
        replace_host_keys(
            known_hosts,
            "192.0.2.10",
            22,
            ["192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="],
        )

    assert known_hosts.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob("*.before-host-key-update-*")) == []



def test_ensure_known_hosts_file_creates_private_regular_file(
    tmp_path: Path,
) -> None:
    known_hosts = tmp_path / "nested" / "zvertelegram_known_hosts"

    ensure_known_hosts_file(known_hosts)

    assert known_hosts.is_file()
    assert not known_hosts.is_symlink()
    assert known_hosts.stat().st_mode & 0o777 == 0o600


def test_ensure_known_hosts_file_refuses_symlink(
    tmp_path: Path,
) -> None:
    target = tmp_path / "outside"
    target.write_text("do not modify", encoding="utf-8")
    link = tmp_path / "known_hosts"
    link.symlink_to(target)

    with pytest.raises(HostKeyUpdateError):
        ensure_known_hosts_file(link)

    assert target.read_text(encoding="utf-8") == "do not modify"


def test_replace_host_keys_refuses_non_regular_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known_hosts = tmp_path / "known_hosts"
    known_hosts.mkdir()
    monkeypatch.setattr(
        "tunnel_host_keys.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )

    with pytest.raises(HostKeyUpdateError, match="not a regular file"):
        replace_host_keys(
            known_hosts,
            "192.0.2.10",
            22,
            ["192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="],
        )



def test_ensure_known_hosts_file_refuses_hard_link(
    tmp_path: Path,
) -> None:
    target = tmp_path / "outside"
    target.write_text("do not modify", encoding="utf-8")
    known_hosts = tmp_path / "known_hosts"
    known_hosts.hardlink_to(target)

    with pytest.raises(HostKeyUpdateError, match="hard links"):
        ensure_known_hosts_file(known_hosts)

    assert target.read_text(encoding="utf-8") == "do not modify"
    assert target.stat().st_mode & 0o777 != 0o600
