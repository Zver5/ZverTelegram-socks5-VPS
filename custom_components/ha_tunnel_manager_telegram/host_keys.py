"""Safe, explicit SSH host-key scanning and known_hosts replacement helpers."""

from __future__ import annotations

import base64
import binascii
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path


class HostKeyScanError(RuntimeError):
    """Raised when a fresh SSH host key cannot be scanned and fingerprinted."""


class HostKeyUpdateError(RuntimeError):
    """Raised when the dedicated known_hosts file cannot be safely updated."""


def _normalise_host(host: str) -> str:
    """Remove IPv6 display brackets and convert Unicode DNS names to IDNA."""
    value = host.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return value.encode("idna").decode("ascii")
    except UnicodeError:
        return value


def host_key_alias(host: str, port: int) -> str:
    """Return the OpenSSH known_hosts identity for the configured host and port."""
    normalised = _normalise_host(host)
    return normalised if port == 22 else f"[{normalised}]:{port}"


def is_host_key_changed_error(detail: str | None) -> bool:
    """Recognise only an explicit OpenSSH host-identity mismatch."""
    text = (detail or "").lower()
    return "remote host identification has changed" in text or (
        "host key verification failed" in text
        and ("offending" in text or "changed" in text)
    )


def parse_host_keyscan_output(output: str, host: str, port: int) -> list[str]:
    """Keep only valid key records returned for this exact configured endpoint."""
    normalised = _normalise_host(host)
    aliases = {
        host.strip().casefold(),
        normalised.casefold(),
        host_key_alias(host, port).casefold(),
        f"[{normalised}]:{port}".casefold(),
        f"{normalised}:{port}".casefold(),
    }
    if port == 22:
        aliases.add(f"[{normalised}]:22".casefold())

    accepted_types = {
        "ssh-ed25519",
        "ssh-rsa",
        "ecdsa-sha2-nistp256",
        "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521",
    }
    records: dict[tuple[str, str], str] = {}
    canonical_alias = host_key_alias(host, port)

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3 or parts[0].casefold() not in aliases:
            continue
        key_type, key_data = parts[1], parts[2]
        if key_type not in accepted_types:
            continue
        try:
            base64.b64decode(key_data, validate=True)
        except (ValueError, binascii.Error):
            continue
        records[(key_type, key_data)] = f"{canonical_alias} {key_type} {key_data}"

    return [records[key] for key in sorted(records)]


def scan_host_keys(host: str, port: int) -> tuple[list[str], list[str]]:
    """Collect and fingerprint candidate keys without adding them to known_hosts."""
    ssh_keyscan = shutil.which("ssh-keyscan")
    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keyscan is None or ssh_keygen is None:
        raise HostKeyScanError("ssh-keyscan or ssh-keygen is not installed")

    try:
        scanned = subprocess.run(
            [
                ssh_keyscan,
                "-T",
                "8",
                "-p",
                str(port),
                "-t",
                "ed25519,ecdsa,rsa",
                _normalise_host(host),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired as err:
        raise HostKeyScanError("ssh-keyscan timed out") from err
    except OSError as err:
        raise HostKeyScanError(f"ssh-keyscan failed: {err}") from err

    keys = parse_host_keyscan_output(scanned.stdout, host, port)
    if not keys:
        detail = scanned.stderr.strip()[-400:] or f"ssh-keyscan exit code {scanned.returncode}"
        raise HostKeyScanError(f"No valid host keys were returned: {detail}")

    try:
        with tempfile.TemporaryDirectory(prefix="ha-tunnel-hostkeys-") as directory:
            key_file = Path(directory) / "candidate_known_hosts"
            key_file.write_text("\n".join(keys) + "\n", encoding="utf-8")
            fingerprint_result = subprocess.run(
                [ssh_keygen, "-lf", str(key_file), "-E", "sha256"],
                check=False,
                capture_output=True,
                text=True,
                timeout=8,
            )
    except (OSError, subprocess.SubprocessError) as err:
        raise HostKeyScanError(f"ssh-keygen failed: {err}") from err

    if fingerprint_result.returncode != 0:
        detail = fingerprint_result.stderr.strip()[-400:] or "ssh-keygen rejected scanned keys"
        raise HostKeyScanError(detail)

    fingerprints: set[str] = set()
    for line in fingerprint_result.stdout.splitlines():
        fingerprint = re.search(r"SHA256:[A-Za-z0-9+/]+", line)
        key_type = re.search(r"\(([^)]+)\)\s*$", line)
        if fingerprint and key_type:
            fingerprints.add(f"{key_type.group(1).upper()} {fingerprint.group(0)}")

    if not fingerprints:
        raise HostKeyScanError("ssh-keygen did not return any SHA256 fingerprints")

    return keys, sorted(fingerprints)


def replace_host_keys(
    known_hosts_path: str | Path,
    host: str,
    port: int,
    keys: list[str],
) -> str | None:
    """Atomically replace only one VPS identity and back up the original file."""
    path = Path(known_hosts_path)
    if path.is_symlink():
        raise HostKeyUpdateError("The integration known_hosts path must not be a symlink")
    if path.exists() and not path.is_file():
        raise HostKeyUpdateError("The integration known_hosts path is not a regular file")

    canonical_keys = parse_host_keyscan_output("\n".join(keys), host, port)
    if not canonical_keys or len(canonical_keys) != len(set(keys)):
        raise HostKeyUpdateError("The candidate keys do not match the configured VPS")

    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        raise HostKeyUpdateError("ssh-keygen is not installed")

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    old_temporary_path = Path(f"{temporary_name}.old")
    backup_path: Path | None = None

    try:
        if path.exists():
            shutil.copyfile(path, temporary_path)
        else:
            temporary_path.write_text("", encoding="utf-8")
        temporary_path.chmod(0o600)

        try:
            removed = subprocess.run(
                [
                    ssh_keygen,
                    "-R",
                    host_key_alias(host, port),
                    "-f",
                    str(temporary_path),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=8,
            )
        except (OSError, subprocess.SubprocessError) as err:
            raise HostKeyUpdateError(f"Could not remove the old host entry: {err}") from err
        if removed.returncode != 0:
            detail = removed.stderr.strip()[-400:] or "ssh-keygen -R failed"
            raise HostKeyUpdateError(detail)

        with temporary_path.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b"\n":
                    stream.seek(0, os.SEEK_END)
                    stream.write(b"\n")
            stream.seek(0, os.SEEK_END)
            stream.write(("".join(f"{line}\n" for line in canonical_keys)).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())

        if path.exists():
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            backup_path = path.with_name(f"{path.name}.before-host-key-update-{stamp}")
            shutil.copy2(path, backup_path)
            backup_path.chmod(0o600)

        temporary_path.chmod(0o600)
        os.replace(temporary_path, path)
        return str(backup_path) if backup_path else None
    except (OSError, shutil.Error) as err:
        raise HostKeyUpdateError(f"Could not safely update known_hosts: {err}") from err
    finally:
        for temporary in (temporary_path, old_temporary_path):
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
