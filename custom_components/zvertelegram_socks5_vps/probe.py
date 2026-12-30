"""SOCKS5 and HTTPS reachability probe helpers.

The HTTPS probe performs blocking network I/O and must run through the Home
Assistant executor. The ephemeral-port helper only binds to loopback briefly.
"""

from __future__ import annotations

import socket
import ssl
import struct

TELEGRAM_HOST = "api.telegram.org"
TELEGRAM_PORT = 443
SOCKS_PROBE_TIMEOUT = 8


def _free_local_port() -> int:
    """Return an available local TCP port for a temporary probe tunnel."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    """Read exactly count bytes from a socket."""
    result = bytearray()
    while len(result) < count:
        chunk = sock.recv(count - len(result))
        if not chunk:
            raise OSError("Connection closed during SOCKS5 handshake")
        result.extend(chunk)
    return bytes(result)


def _validate_socks5_connect_reply(response: bytes) -> tuple[bool, str | None]:
    """Validate the fixed SOCKS5 CONNECT reply header."""
    if len(response) != 4:
        return False, "Incomplete SOCKS5 CONNECT reply"
    if response[0] != 5:
        return False, "Invalid SOCKS5 reply version"
    if response[2] != 0:
        return False, "Invalid SOCKS5 reserved field"

    reply_names = {
        1: "general failure",
        2: "connection not allowed by ruleset",
        3: "network unreachable",
        4: "host unreachable",
        5: "connection refused",
        6: "TTL expired",
        7: "command not supported",
        8: "address type not supported",
    }
    if response[1] != 0:
        description = reply_names.get(response[1], "unknown SOCKS5 error")
        return (
            False,
            f"SOCKS5 connect rejected: {description} (reply code {response[1]})",
        )
    if response[3] not in (1, 3, 4):
        return False, "Invalid SOCKS5 bound address type"
    return True, None


def _parse_http_status_line(response: bytes) -> str | None:
    """Return a valid HTTP/1.x final status line, or None for invalid input."""
    if not response.endswith(b"\r\n"):
        return None
    status_line = response[:-2].decode("iso-8859-1")
    parts = status_line.split(" ", 2)
    if (
        len(parts) < 2
        or parts[0] not in ("HTTP/1.0", "HTTP/1.1")
        or len(parts[1]) != 3
        or not parts[1].isdigit()
        or not 200 <= int(parts[1]) <= 599
    ):
        return None
    return status_line


def _probe_telegram_via_socks(
    proxy_host: str,
    proxy_port: int,
    target_host: str = TELEGRAM_HOST,
    target_port: int = TELEGRAM_PORT,
    ssl_context: ssl.SSLContext | None = None,
) -> tuple[bool, str]:
    """Check HTTPS through SOCKS5, resolving the target host remotely."""
    try:
        with socket.create_connection(
            (proxy_host, proxy_port), timeout=SOCKS_PROBE_TIMEOUT
        ) as raw_sock:
            raw_sock.settimeout(SOCKS_PROBE_TIMEOUT)
            raw_sock.sendall(b"\x05\x01\x00")
            if _recv_exact(raw_sock, 2) != b"\x05\x00":
                return False, "SOCKS5 authentication negotiation failed"

            host_bytes = target_host.encode("idna")
            request = (
                b"\x05\x01\x00\x03"
                + bytes((len(host_bytes),))
                + host_bytes
                + struct.pack("!H", target_port)
            )
            raw_sock.sendall(request)
            response = _recv_exact(raw_sock, 4)
            valid_reply, reply_error = _validate_socks5_connect_reply(response)
            if not valid_reply:
                return False, reply_error or "Invalid SOCKS5 CONNECT reply"

            address_type = response[3]
            if address_type == 1:
                _recv_exact(raw_sock, 6)
            elif address_type == 3:
                domain_length = _recv_exact(raw_sock, 1)[0]
                _recv_exact(raw_sock, domain_length + 2)
            elif address_type == 4:
                _recv_exact(raw_sock, 18)
            else:
                return False, "Invalid SOCKS5 address type"

            context = ssl_context or ssl.create_default_context()
            with context.wrap_socket(
                raw_sock, server_hostname=target_host
            ) as tls_sock:
                request = (
                    f"HEAD / HTTP/1.1\r\nHost: {target_host}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                tls_sock.sendall(request)
                response_line = bytearray()
                while b"\r\n" not in response_line and len(response_line) < 1024:
                    chunk = tls_sock.recv(1)
                    if not chunk:
                        break
                    response_line.extend(chunk)

            status_line = _parse_http_status_line(bytes(response_line))
            if status_line is None:
                return False, "Telegram API returned no valid HTTP response"
            return True, status_line
    except ConnectionRefusedError as err:
        return False, f"Local SOCKS5 listener connection refused: {err}"
    except ssl.SSLCertVerificationError as err:
        return False, f"TLS certificate verification failed: {err}"
    except ssl.SSLError as err:
        return False, f"TLS handshake failed: {err}"
    except socket.gaierror as err:
        return False, f"DNS resolution failed: {err}"
    except TimeoutError as err:
        return False, f"Telegram connection timed out: {err}"
    except OSError as err:
        return False, f"{type(err).__name__}: {err}"
