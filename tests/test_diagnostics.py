"""Unit tests for user-facing input and connection diagnostics."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import subprocess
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

DIAGNOSTICS_PATH = PACKAGE_PATH / "diagnostics.py"
_SPEC = importlib.util.spec_from_file_location(
    "custom_components.zvertelegram_socks5_vps.diagnostics", DIAGNOSTICS_PATH
)
assert _SPEC is not None and _SPEC.loader is not None
_DIAGNOSTICS = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _DIAGNOSTICS
sys.modules["tunnel_diagnostics"] = _DIAGNOSTICS
_SPEC.loader.exec_module(_DIAGNOSTICS)

diagnose_ssh_error = _DIAGNOSTICS.diagnose_ssh_error
diagnose_internal_error = _DIAGNOSTICS.diagnose_internal_error
diagnose_telegram_error = _DIAGNOSTICS.diagnose_telegram_error
format_error = _DIAGNOSTICS.format_error
safe_server_diagnostic = _DIAGNOSTICS.safe_server_diagnostic
validate_private_key_file = _DIAGNOSTICS.validate_private_key_file
validate_server_address = _DIAGNOSTICS.validate_server_address
validate_ssh_username = _DIAGNOSTICS.validate_ssh_username


@pytest.mark.parametrize(
    "address",
    [
        "192.0.2.15",
        "2001:db8::15",
        "[2001:db8::15]",
        "vpn.example.net",
        "vps-01.example.net",
        "сервер.example",
    ],
)
def test_valid_server_addresses(address: str) -> None:
    assert validate_server_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "192.0.2.1:22",
        "192.0.2.999",
        "[192.0.2.15]",
        "[vpn.example.net]",
        "ssh://192.0.2.1",
        "root@192.0.2.1",
        "vpn server.example",
        "-invalid.example",
        "https://example.com",
        "example.com/path",
    ],
)
def test_invalid_server_addresses(address: str) -> None:
    assert not validate_server_address(address)


@pytest.mark.parametrize("username", ["root", "home-assistant", "ha_user", "user.name", "svc$"])
def test_valid_ssh_usernames(username: str) -> None:
    assert validate_ssh_username(username)


@pytest.mark.parametrize("username", ["", "root@host", "user name", "-user", "user;id"])
def test_invalid_ssh_usernames(username: str) -> None:
    assert not validate_ssh_username(username)


def test_private_key_must_exist(tmp_path: Path) -> None:
    assert validate_private_key_file(str(tmp_path / "missing_key")) == "key_not_found"


def test_private_key_permissions_must_be_restricted(tmp_path: Path) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("not inspected", encoding="utf-8")
    key.chmod(0o644)
    assert validate_private_key_file(str(key)) == "key_permissions"


def test_valid_private_key_uses_ssh_keygen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("dummy private key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setattr(
        "tunnel_diagnostics.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )
    monkeypatch.setattr(
        "tunnel_diagnostics.subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    assert validate_private_key_file(str(key)) is None


def test_invalid_private_key_format_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("not a private key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setattr(
        "tunnel_diagnostics.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )
    monkeypatch.setattr(
        "tunnel_diagnostics.subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="Load key: invalid format"
        ),
    )
    assert validate_private_key_file(str(key)) == "key_invalid_format"


def test_encrypted_private_key_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("encrypted key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setattr(
        "tunnel_diagnostics.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )
    monkeypatch.setattr(
        "tunnel_diagnostics.subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="incorrect passphrase supplied"
        ),
    )
    assert validate_private_key_file(str(key)) == "key_passphrase_required"


def test_known_hosts_permissions_are_not_misreported_as_auth_failure() -> None:
    result = diagnose_ssh_error(
        "Could not open UserKnownHostsFile /config/known_hosts: Permission denied"
    )
    assert result["code"] == "ssh_known_hosts_not_writable"


def test_ssh_auth_error_names_user_or_key_problem() -> None:
    result = diagnose_ssh_error("root@192.0.2.1: Permission denied (publickey).")
    assert result["code"] == "ssh_auth_failed"
    assert "пользователя или ключ" in result["message"]
    assert "authorized_keys" in result["suggestion"]


def test_ssh_dns_typo_is_specific() -> None:
    result = diagnose_ssh_error(
        "ssh: Could not resolve hostname vsp.example: Name or service not known"
    )
    assert result["code"] == "ssh_dns_failed"
    assert "DNS" in result["suggestion"]


def test_changed_host_key_is_security_error() -> None:
    result = diagnose_ssh_error(
        "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!"
    )
    assert result["code"] == "ssh_host_key_changed"
    assert "безопасности" in result["message"]


def test_unknown_first_contact_host_key_requires_explicit_verification() -> None:
    result = diagnose_ssh_error(
        "No ED25519 host key is known for vps.example and you have requested strict checking. "
        "Host key verification failed."
    )
    assert result["code"] == "ssh_host_key_unverified"
    assert "не подтверждён" in result["message"]
    assert "независимой консоли" in result["suggestion"]


def test_safe_server_diagnostic_omits_host_and_raw_ssh_details() -> None:
    raw_detail = (
        "root@203.0.113.8: Permission denied; "
        "Identity file /config/ssh/id_ed25519"
    )
    result = safe_server_diagnostic(
        {
            "host": "203.0.113.8",
            "priority": 1,
            "state": "ssh_auth_failed",
            "ssh": False,
            "telegram": False,
            "error_code": "ssh_auth_failed",
            "detail": "SSH authentication failed.",
            "suggestion": "Check the SSH key and authorized_keys.",
            "technical_detail": raw_detail,
            "host_key_fingerprints": ["SHA256:private-test-fingerprint"],
        },
        0,
    )
    serialized = json.dumps(result)

    assert result["label"] == "VPS 1"
    assert result["detail"] == "SSH authentication failed."
    assert "203.0.113.8" not in serialized
    assert "root@" not in serialized
    assert "/config/ssh" not in serialized
    assert "private-test-fingerprint" not in serialized
    assert raw_detail not in serialized


def test_config_entry_diagnostics_redacts_credentials_and_raw_runtime_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []  # type: ignore[attr-defined]
    components = types.ModuleType("homeassistant.components")
    components.__path__ = []  # type: ignore[attr-defined]
    diagnostics_component = types.ModuleType("homeassistant.components.diagnostics")

    def redact(data: dict[str, object], keys: set[str]) -> dict[str, object]:
        return {
            key: "[redacted]" if key in keys else value
            for key, value in data.items()
        }

    diagnostics_component.async_redact_data = redact
    monkeypatch.setitem(sys.modules, "homeassistant", homeassistant)
    monkeypatch.setitem(sys.modules, "homeassistant.components", components)
    monkeypatch.setitem(
        sys.modules, "homeassistant.components.diagnostics", diagnostics_component
    )

    const_module = importlib.import_module(
        "custom_components.zvertelegram_socks5_vps.const"
    )
    host = "203.0.113.8"
    private_key_path = "/config/ssh/id_ed25519"
    raw_detail = f"root@{host}: Permission denied; Identity file {private_key_path}"
    coordinator = SimpleNamespace(
        servers=[host],
        _active_host=host,
        data={
            "status": "disconnected",
            "active_server": host,
            "tunnel_running": False,
            "telegram_available": False,
            "manual_server_preference": None,
            "switch_state": "idle",
            "last_error": "SSH authentication failed.",
            "last_error_code": "ssh_auth_failed",
            "last_error_suggestion": "Check the SSH key.",
            "last_check": "2026-12-31T00:00:00+00:00",
            "last_probe_at": "2026-12-31T00:00:00+00:00",
            "last_success_at": "2026-12-30T23:59:00+00:00",
            "last_recovery_at": "2026-12-30T23:58:00+00:00",
            "last_recovery_duration_seconds": 18.5,
            "last_switch_reason": "automatic_failover",
            "last_switch_from": host,
            "last_switch_to": host,
            "last_failover_reason": "ssh_connect_timeout",
            "last_failover_from": host,
            "last_failover_to": host,
            "last_failover_at": "2026-12-30T23:57:00+00:00",
            "check_duration_ms": 10,
            "servers": [
                {
                    "host": host,
                    "priority": 1,
                    "state": "ssh_auth_failed",
                    "ssh": False,
                    "telegram": False,
                    "error_code": "ssh_auth_failed",
                    "detail": "SSH authentication failed.",
                    "suggestion": "Check the SSH key.",
                    "technical_detail": raw_detail,
                    "host_key_fingerprints": ["SHA256:private-test-fingerprint"],
                }
            ],
        },
    )
    entry = SimpleNamespace(
        entry_id="diagnostics-test",
        data={
            const_module.CONF_PRIVATE_KEY: private_key_path,
            const_module.CONF_SERVERS: [host],
            const_module.CONF_USERNAME: "root",
        },
        options={},
    )
    hass = SimpleNamespace(
        data={const_module.DOMAIN: {entry.entry_id: coordinator}}
    )

    report = asyncio.run(
        _DIAGNOSTICS.async_get_config_entry_diagnostics(hass, entry)
    )
    serialized = json.dumps(report)

    assert report["config"][const_module.CONF_PRIVATE_KEY] == "[redacted]"
    assert report["config"][const_module.CONF_SERVERS] == "[redacted]"
    assert report["config"][const_module.CONF_USERNAME] == "[redacted]"
    assert report["runtime"]["active_vps"] == "VPS 1"
    assert "203.0.113.8" not in serialized
    assert "root@" not in serialized
    assert private_key_path not in serialized
    assert raw_detail not in serialized
    assert "private-test-fingerprint" not in serialized


def test_private_key_format_error_is_specific() -> None:
    result = diagnose_ssh_error("Load key \"/config/key\": error in libcrypto")
    assert result["code"] == "ssh_key_invalid_format"


def test_local_socks_port_conflict_is_specific() -> None:
    result = diagnose_ssh_error(
        "Configured SOCKS endpoint 127.0.0.1:1081 is already in use; "
        "listener owner PID 123 (ssh -N -D)"
    )
    assert result["code"] == "socks_port_in_use"
    assert "PID" in result["technical_detail"]
    assert "штатно" in result["suggestion"]


def test_ssh_connection_refused_is_specific() -> None:
    result = diagnose_ssh_error("ssh: connect to host 192.0.2.1 port 22: Connection refused")
    assert result["code"] == "ssh_connection_refused"


def test_local_socks_listener_refused_is_not_misreported_as_telegram_refused() -> None:
    result = diagnose_telegram_error(
        "Local SOCKS5 listener connection refused: [Errno 111] Connection refused"
    )
    assert result["code"] == "socks_listener_unavailable"


def test_telegram_dns_resolution_failed_is_classified_as_dns() -> None:
    result = diagnose_telegram_error(
        "DNS resolution failed: [Errno -3] Temporary failure in name resolution"
    )
    assert result["code"] == "telegram_dns_failed"
    assert "DNS" in result["suggestion"]


@pytest.mark.parametrize(
    ("detail", "expected_code"),
    [
        ("ssh: connect to host vps.example port 22: Connection refused", "ssh_connection_refused"),
        ("ssh: connect to host vps.example port 22: Connection timed out", "ssh_connection_timeout"),
        ("root@vps.example: Permission denied (publickey).", "ssh_auth_failed"),
        ("ssh: Could not resolve hostname vps.example: Name or service not known", "ssh_dns_failed"),
        ("Could not request local forwarding.", "ssh_forward_failed"),
    ],
)
def test_common_ssh_failures_have_specific_guidance(
    detail: str, expected_code: str
) -> None:
    result = diagnose_ssh_error(detail)
    assert result["code"] == expected_code
    assert result["message"]
    assert result["suggestion"]


@pytest.mark.parametrize(
    ("detail", "expected_code"),
    [
        ("DNS resolution failed: [Errno -3] Temporary failure", "telegram_dns_failed"),
        ("Telegram connection timed out", "telegram_timeout"),
        ("TLS handshake failed: wrong version number", "telegram_tls_handshake_failed"),
        ("SOCKS5 authentication negotiation failed", "socks_auth_failed"),
        ("SOCKS5 connect rejected: connection refused (reply code 5)", "telegram_connection_refused"),
    ],
)
def test_common_telegram_failures_have_specific_guidance(
    detail: str, expected_code: str
) -> None:
    result = diagnose_telegram_error(detail)
    assert result["code"] == expected_code
    assert result["message"]
    assert result["suggestion"]


def test_telegram_tls_certificate_error_is_specific() -> None:
    result = diagnose_telegram_error(
        "TLS certificate verification failed: certificate verify failed"
    )
    assert result["code"] == "telegram_tls_certificate_error"
    assert "не отключает" in result["suggestion"]


def test_telegram_host_unreachable_is_specific() -> None:
    result = diagnose_telegram_error(
        "SOCKS5 connect rejected: host unreachable (reply code 4)"
    )
    assert result["code"] == "telegram_host_unreachable"


def test_unknown_ssh_error_keeps_original_detail() -> None:
    result = diagnose_ssh_error("unusual OpenSSH failure text")
    assert result["code"] == "ssh_error_unknown"
    assert result["technical_detail"] == "unusual OpenSSH failure text"
    assert "unusual OpenSSH failure text" not in format_error(result)


def test_key_validation_timeout_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("dummy", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setattr(
        "tunnel_diagnostics.shutil.which",
        lambda _name: "/usr/bin/ssh-keygen",
    )

    def raise_timeout(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired("ssh-keygen", 8)

    monkeypatch.setattr(
        "tunnel_diagnostics.subprocess.run",
        raise_timeout,
    )
    assert validate_private_key_file(str(key)) == "key_validation_timeout"


@pytest.mark.parametrize(
    ("context", "expected_phrase"),
    [
        ("probe", "проверки VPS"),
        ("active_probe", "активного туннеля"),
        ("known_hosts", "подготовки SSH known_hosts"),
        ("unknown", "внутренней операции интеграции"),
    ],
)
def test_unexpected_runtime_error_has_actionable_diagnosis(
    context: str, expected_phrase: str
) -> None:
    result = diagnose_internal_error(context, "RuntimeError: simulated failure")
    assert result["code"] == "integration_internal_error"
    assert expected_phrase in result["message"]
    assert "журнал Home Assistant" in result["suggestion"]
    assert result["technical_detail"] == "RuntimeError: simulated failure"


def test_error_summary_is_short_and_does_not_duplicate_suggestion() -> None:
    result = {
        "message": "Ошибка подключения",
        "suggestion": "Проверь адрес и порт",
        "technical_detail": "Connection timed out",
    }
    assert format_error(result) == "Ошибка подключения"
    assert len(format_error({"message": "x" * 500})) <= 240


def test_ssh_missing_key_file_is_not_confused_with_authentication() -> None:
    result = diagnose_ssh_error(
        "Warning: Identity file /config/ssh/id_ed25519 not accessible: No such file or directory."
    )
    assert result["code"] == "ssh_key_missing"


def test_ssh_unreadable_key_file_has_a_specific_diagnosis() -> None:
    result = diagnose_ssh_error(
        "Warning: Identity file /config/ssh/id_ed25519 not accessible: Permission denied"
    )
    assert result["code"] == "ssh_key_not_readable"
