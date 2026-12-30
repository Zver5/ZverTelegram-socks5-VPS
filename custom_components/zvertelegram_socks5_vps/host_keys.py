"""Safe, explicit SSH host-key scanning and known_hosts replacement helpers."""

from __future__ import annotations

import base64
import binascii
import errno
import os
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from .hosts import normalize_host_identity, normalize_ssh_host


class HostKeyScanError(RuntimeError):
    """Raised when a fresh SSH host key cannot be scanned and fingerprinted."""


class HostKeyUpdateError(RuntimeError):
    """Raised when the dedicated known_hosts file cannot be safely updated."""


def host_key_alias(host: str, port: int) -> str:
    """Return the OpenSSH known_hosts identity for the configured host and port."""
    normalised = normalize_ssh_host(host)
    return normalised if port == 22 else f"[{normalised}]:{port}"


def is_host_key_changed_error(detail: str | None) -> bool:
    """Recognise an explicit mismatch with a previously trusted host key."""
    text = (detail or "").lower()
    return "remote host identification has changed" in text or (
        "host key verification failed" in text
        and ("offending" in text or "changed" in text)
    )


def is_host_key_unknown_error(detail: str | None) -> bool:
    """Recognise a first-contact key rejected by StrictHostKeyChecking=yes."""
    text = (detail or "").lower()
    return "host key is known for" in text and "strict checking" in text


def is_host_key_verification_error(detail: str | None) -> bool:
    """Return whether OpenSSH refused a host key because it is not trusted."""
    return is_host_key_changed_error(detail) or is_host_key_unknown_error(detail)


def parse_host_keyscan_output(output: str, host: str, port: int) -> list[str]:
    """Keep only valid key records returned for this exact configured endpoint."""
    normalised = normalize_ssh_host(host)
    aliases = {
        host.strip().casefold(),
        normalised.casefold(),
        normalize_host_identity(host).casefold(),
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
                normalize_ssh_host(host),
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


def ensure_known_hosts_file(known_hosts_path: str | Path) -> None:
    """Create/open the dedicated file without following a final-component symlink."""
    requested_path = Path(known_hosts_path)
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise HostKeyUpdateError("This platform does not support safe no-follow file access")
    try:
        requested_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = requested_path.parent.resolve(strict=True)
        if not parent.is_dir():
            raise HostKeyUpdateError("The known_hosts parent path is not a directory")
        path = parent / requested_path.name
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | nofollow
        descriptor = os.open(path, flags, 0o600)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise HostKeyUpdateError(
                    "The integration known_hosts path is not a regular file"
                )
            if info.st_nlink != 1:
                raise HostKeyUpdateError(
                    "The integration known_hosts file must not have hard links"
                )
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
    except HostKeyUpdateError:
        raise
    except OSError as err:
        if err.errno == errno.ELOOP:
            raise HostKeyUpdateError(
                "The integration known_hosts path must not be a symlink"
            ) from err
        raise HostKeyUpdateError(
            f"Could not safely prepare the integration known_hosts file: {err}"
        ) from err


def replace_host_keys(
    known_hosts_path: str | Path,
    host: str,
    port: int,
    keys: list[str],
) -> str | None:
    """Atomically replace one VPS identity without following a known_hosts symlink."""
    canonical_keys = parse_host_keyscan_output("\n".join(keys), host, port)
    if not canonical_keys or len(canonical_keys) != len(set(keys)):
        raise HostKeyUpdateError("The candidate keys do not match the configured VPS")

    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        raise HostKeyUpdateError("ssh-keygen is not installed")

    requested_path = Path(known_hosts_path)
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise HostKeyUpdateError("This platform does not support safe no-follow file access")
    try:
        requested_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = requested_path.parent.resolve(strict=True)
        if not parent.is_dir():
            raise HostKeyUpdateError("The known_hosts parent path is not a directory")
        path = parent / requested_path.name
        directory_fd = os.open(
            parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_CLOEXEC,
        )
    except HostKeyUpdateError:
        raise
    except OSError as err:
        raise HostKeyUpdateError(f"Could not safely open known_hosts directory: {err}") from err

    temporary_path: Path | None = None
    backup_path: Path | None = None
    backup_created = False
    replaced = False
    try:
        original_content: bytes | None = None
        try:
            source_fd = os.open(
                path.name,
                os.O_RDONLY | os.O_CLOEXEC | nofollow,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            source_fd = None
        except OSError as err:
            if err.errno == errno.ELOOP:
                raise HostKeyUpdateError(
                    "The integration known_hosts path must not be a symlink"
                ) from err
            raise HostKeyUpdateError(
                f"The integration known_hosts path is not a safe regular file: {err}"
            ) from err

        if source_fd is not None:
            try:
                info = os.fstat(source_fd)
                if not stat.S_ISREG(info.st_mode):
                    raise HostKeyUpdateError(
                        "The integration known_hosts path is not a regular file"
                    )
                if info.st_nlink != 1:
                    raise HostKeyUpdateError(
                        "The integration known_hosts file must not have hard links"
                    )
                source = os.fdopen(source_fd, "rb")
                source_fd = -1
                with source:
                    original_content = source.read()
            finally:
                if source_fd >= 0:
                    os.close(source_fd)

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=parent
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as temporary:
            temporary.write(original_content or b"")
            temporary.flush()
            os.fsync(temporary.fileno())
            os.fchmod(temporary.fileno(), 0o600)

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
            raise HostKeyUpdateError(
                f"Could not remove the old host entry: {err}"
            ) from err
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

        if original_content is not None:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            backup_name = f"{path.name}.before-host-key-update-{stamp}"
            backup_fd = os.open(
                backup_name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_CLOEXEC
                | nofollow,
                0o600,
                dir_fd=directory_fd,
            )
            backup_path = parent / backup_name
            backup_created = True
            try:
                with os.fdopen(backup_fd, "wb") as backup:
                    backup.write(original_content)
                    backup.flush()
                    os.fsync(backup.fileno())
                    os.fchmod(backup.fileno(), 0o600)
            except Exception:
                backup_path.unlink(missing_ok=True)
                backup_created = False
                raise

        os.replace(
            temporary_path.name,
            path.name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
        replaced = True
        os.fsync(directory_fd)
        return str(backup_path) if backup_path else None
    except HostKeyUpdateError:
        raise
    except (OSError, shutil.Error) as err:
        raise HostKeyUpdateError(f"Could not safely update known_hosts: {err}") from err
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        if backup_created and not replaced and backup_path is not None:
            try:
                backup_path.unlink(missing_ok=True)
            except OSError:
                pass
        os.close(directory_fd)
