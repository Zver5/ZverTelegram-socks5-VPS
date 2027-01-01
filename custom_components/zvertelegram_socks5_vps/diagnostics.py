"""Validation and human-readable diagnostics for SSH and Telegram probes."""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any


def _result(
    code: str, message: str, suggestion: str, technical_detail: str = ""
) -> dict[str, str]:
    """Build a stable diagnostic payload safe to expose as entity attributes."""
    return {
        "code": code,
        "message": message,
        "suggestion": suggestion,
        "technical_detail": technical_detail.strip()[-800:],
    }


def safe_server_diagnostic(item: dict[str, Any], index: int) -> dict[str, Any]:
    """Build an allowlisted server row without hostnames or raw SSH stderr."""
    return {
        "label": f"VPS {index + 1}",
        "priority": item.get("priority"),
        "state": item.get("state"),
        "ssh": item.get("ssh"),
        "telegram": item.get("telegram"),
        "error_code": item.get("error_code"),
        "detail": item.get("detail"),
        "suggestion": item.get("suggestion"),
        "telegram_probe_duration_ms": item.get("telegram_probe_duration_ms"),
        "check_duration_ms": item.get("check_duration_ms"),
        "start_failures": item.get("start_failures"),
        "start_retry_in_seconds": item.get("start_retry_in_seconds"),
        "host_key_update_pending": item.get("host_key_update_pending"),
        "last_probe_at": item.get("last_probe_at"),
        "last_success_at": item.get("last_success_at"),
        "last_failure_at": item.get("last_failure_at"),
        "last_failure_code": item.get("last_failure_code"),
        "sample_count": item.get("sample_count"),
        "success_ratio": item.get("success_ratio"),
        "median_latency_ms": item.get("median_latency_ms"),
        "latency_jitter_ms": item.get("latency_jitter_ms"),
        "quality_score": item.get("quality_score"),
    }


def validate_server_address(value: str) -> bool:
    """Return whether value is a plain IP address or DNS hostname."""
    host = str(value).strip()
    if not host or any(char.isspace() for char in host) or any(
        char in host for char in "/\\@?#"
    ):
        return False

    bracketed = host.startswith("[") or host.endswith("]")
    if bracketed:
        if not (host.startswith("[") and host.endswith("]")):
            return False
        try:
            return isinstance(
                ipaddress.ip_address(host[1:-1]), ipaddress.IPv6Address
            )
        except ValueError:
            return False

    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        if re.fullmatch(r"[0-9.]+", host):
            return False

    if ":" in host or len(host) > 253:
        return False

    try:
        ascii_host = host.rstrip(".").encode("idna").decode("ascii")
    except UnicodeError:
        return False

    if not ascii_host:
        return False
    labels = ascii_host.split(".")
    return all(
        0 < len(label) <= 63
        and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
        is not None
        for label in labels
    )


def validate_ssh_username(value: str) -> bool:
    """Validate an SSH account name without accepting command-line syntax."""
    username = str(value).strip()
    return re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\$?", username) is not None


def validate_private_key_file(value: str) -> str | None:
    """Validate key existence, readability, permissions, and OpenSSH format."""
    raw_path = str(value).strip()
    if not raw_path:
        return "key_path_empty"

    path = Path(raw_path).expanduser()
    try:
        if not path.exists() or not path.is_file():
            return "key_not_found"
        if not os.access(path, os.R_OK):
            return "key_not_readable"
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return "key_not_readable"

    if mode & 0o077:
        return "key_permissions"

    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        return None

    try:
        completed = subprocess.run(
            [ssh_keygen, "-y", "-P", "", "-f", str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except subprocess.TimeoutExpired:
        return "key_validation_timeout"
    except OSError:
        return "key_not_readable"

    if completed.returncode == 0:
        return None

    detail = f"{completed.stdout}\n{completed.stderr}".lower()
    if "passphrase" in detail or "incorrect passphrase" in detail:
        return "key_passphrase_required"
    if "permission denied" in detail or "could not open" in detail:
        return "key_not_readable"
    if "not a public key file" in detail or "invalid format" in detail:
        return "key_invalid_format"
    if "error in libcrypto" in detail:
        return "key_invalid_format"
    return "key_invalid_format"


def diagnose_ssh_error(detail: str | None) -> dict[str, str]:
    """Translate OpenSSH stderr into an actionable diagnosis."""
    raw = (detail or "").strip()
    text = raw.lower()

    if "host key is known for" in text and "strict checking" in text:
        return _result(
            "ssh_host_key_unverified",
            "Первый SSH host key этого VPS ещё не подтверждён.",
            "Сверь SHA256 fingerprint из уведомления с отпечатком из независимой консоли провайдера. Подтверждай ключ только при полном совпадении всех типов ключей.",
            raw,
        )
    if "remote host identification has changed" in text or (
        "host key verification failed" in text
        and ("offending" in text or "changed" in text)
    ):
        return _result(
            "ssh_host_key_changed",
            "SSH-ключ сервера изменился. Подключение остановлено из соображений безопасности.",
            "Открой постоянное уведомление интеграции и сравни показанные fingerprint с отпечатками из панели провайдера или локальной консоли VPS. Подтверждай новый ключ только после полного совпадения; не удаляй запись known_hosts вручную.",
            raw,
        )
    if "known_hosts" in text or "known hosts" in text:
        if (
            "permission denied" in text
            or "could not open" in text
            or "failed to add the host" in text
        ):
            return _result(
                "ssh_known_hosts_not_writable",
                "Не удалось прочитать или обновить файл SSH known_hosts.",
                "Проверь, что Home Assistant может создавать и изменять отдельный файл /config/zvertelegram_socks5_vps_known_hosts и его родительский каталог.",
                raw,
            )
    if "host key verification failed" in text:
        return _result(
            "ssh_host_key_rejected",
            "Home Assistant не смог подтвердить SSH-ключ VPS.",
            "Проверь доступность файла known_hosts и отпечаток SSH-ключа сервера. Не отключай проверку host key.",
            raw,
        )
    if "bad permissions" in text or "too open" in text:
        return _result(
            "ssh_key_permissions",
            "У приватного SSH-ключа слишком открытые права доступа.",
            "Ограничь права файла ключа до 600 и проверь владельца файла.",
            raw,
        )
    if "identity file" in text and (
        "no such file" in text or "not found" in text
    ):
        return _result(
            "ssh_key_missing",
            "Файл приватного SSH-ключа не найден.",
            "Проверь полный путь к ключу внутри Home Assistant и убедись, что файл существует.",
            raw,
        )
    if "identity file" in text and (
        "permission denied" in text or "not accessible" in text
    ):
        return _result(
            "ssh_key_not_readable",
            "SSH-клиент не может прочитать файл приватного ключа.",
            "Проверь владельца файла, права чтения и доступность каталога для Home Assistant Core.",
            raw,
        )
    if (
        "incorrect passphrase" in text
        or "passphrase" in text
        or "read_passphrase" in text
    ):
        return _result(
            "ssh_key_passphrase_required",
            "SSH-ключ зашифрован паролем, но интеграция не может запросить пароль интерактивно.",
            "Создай отдельный приватный SSH-ключ без парольной фразы и установи права 600. Текущая версия интеграции не поддерживает ввод парольной фразы при запуске.",
            raw,
        )
    if (
        "invalid format" in text
        or "error in libcrypto" in text
        or "load key" in text
    ):
        return _result(
            "ssh_key_invalid_format",
            "Файл не удалось прочитать как приватный SSH-ключ OpenSSH.",
            "Проверь, что указан именно приватный ключ, а не .pub-файл, и что файл не повреждён и не содержит лишних символов.",
            raw,
        )
    if "permission denied" in text and (
        "publickey" in text or "authentication" in text or "denied" in text
    ):
        return _result(
            "ssh_auth_failed",
            "VPS отклонил SSH-аутентификацию: имя пользователя или ключ не подошли.",
            "Проверь SSH-имя пользователя, соответствие приватного ключа публичному ключу в ~/.ssh/authorized_keys на VPS и разрешение входа для этого пользователя. Если используется root, проверь PermitRootLogin.",
            raw,
        )
    if (
        "could not resolve hostname" in text
        or "name or service not known" in text
        or "temporary failure in name resolution" in text
    ):
        return _result(
            "ssh_dns_failed",
            "Не удалось определить адрес VPS по указанному имени.",
            "Проверь IP-адрес или написание доменного имени, DNS Home Assistant и наличие лишних пробелов.",
            raw,
        )
    if "timed out waiting for the local socks5 listener" in text:
        return _result(
            "ssh_forward_start_timeout",
            "SSH-процесс запущен, но локальный SOCKS5-порт не начал принимать подключения.",
            "Проверь, не завершился ли SSH-процесс, корректность локального адреса/порта и разрешение TCP forwarding на VPS.",
            raw,
        )
    if "bad port" in text or "invalid port" in text:
        return _result(
            "ssh_invalid_port",
            "Указан некорректный SSH-порт.",
            "Укажи номер TCP-порта от 1 до 65535 и проверь, что на VPS SSH слушает именно его.",
            raw,
        )
    if "connection timed out" in text or "operation timed out" in text or "timed out" in text:
        return _result(
            "ssh_connection_timeout",
            "Истекло время ожидания подключения к SSH на VPS.",
            "Проверь IP, SSH-порт, доступность VPS, firewall/security group и ограничения провайдера. Убедись, что TCP-порт SSH доступен из Home Assistant.",
            raw,
        )
    if "connection refused" in text:
        return _result(
            "ssh_connection_refused",
            "VPS доступен по сети, но отклоняет подключение к указанному SSH-порту.",
            "Проверь SSH-порт, состояние ssh/sshd на VPS и правила firewall. Возможно, указан неверный порт.",
            raw,
        )
    if "no route to host" in text or "network is unreachable" in text:
        return _result(
            "ssh_network_unreachable",
            "Из Home Assistant нет сетевого маршрута до VPS.",
            "Проверь интернет на Home Assistant, шлюз, маршруты, VPN и сетевые правила между Home Assistant и VPS.",
            raw,
        )
    if "connection reset" in text or "connection closed" in text or "broken pipe" in text:
        return _result(
            "ssh_connection_reset",
            "SSH-соединение было неожиданно сброшено или закрыто удалённой стороной.",
            "Проверь состояние VPS, sshd, firewall, сетевые потери и лимиты подключений на сервере.",
            raw,
        )
    if "kex_exchange_identification" in text or "banner exchange" in text or "no matching" in text:
        return _result(
            "ssh_handshake_failed",
            "Не удалось согласовать SSH-соединение с сервером.",
            "Проверь, что на указанном порту действительно работает SSH, а версии/алгоритмы SSH-клиента и сервера совместимы. Также проверь лимиты подключений sshd.",
            raw,
        )
    if (
        "address already in use" in text
        or "already in use" in text
        or "cannot bind" in text
    ):
        return _result(
            "socks_port_in_use",
            "Локальный SOCKS5-порт уже занят другим процессом.",
            "Проверь техническую подробность: там указан PID и команда владельца порта, если их удалось определить. Останови чужое приложение штатно или освободи порт; интеграция не завершает непроверенные процессы и не меняет endpoint.",
            raw,
        )
    if "could not request local forwarding" in text or "remote port forwarding failed" in text:
        return _result(
            "ssh_forward_failed",
            "SSH-подключение установлено, но сервер не разрешил создать SOCKS5-перенаправление.",
            "Проверь настройки sshd на VPS, разрешение TCP forwarding и доступность локального порта.",
            raw,
        )
    if "authentication agent" in text or "agent refused" in text:
        return _result(
            "ssh_agent_unavailable",
            "SSH-клиент не смог получить ключ из SSH-agent.",
            "Проверь SSH-agent и загруженные ключи. Для интеграции предпочтителен отдельный ключ, который доступен Home Assistant без интерактивного ввода.",
            raw,
        )

    return _result(
        "ssh_error_unknown",
        "Не удалось подключиться к VPS по SSH; причина не распознана автоматически.",
        "Открой техническую подробность ошибки ниже и проверь журнал Home Assistant. Полный текст SSH-ошибки сохранён для диагностики.",
        raw,
    )


def diagnose_telegram_error(detail: str | None) -> dict[str, str]:
    """Translate SOCKS5, TLS, and Telegram connectivity failures."""
    raw = (detail or "").strip()
    text = raw.lower()

    if "local socks5 listener connection refused" in text:
        return _result(
            "socks_listener_unavailable",
            "Локальный SOCKS5-порт не принимает подключения: прокси не запущен или завершился.",
            "Проверь состояние туннеля и порт SOCKS5. Убедись, что выбранный порт не занят другим приложением.",
            raw,
        )
    if "socks5 authentication negotiation failed" in text:
        return _result(
            "socks_auth_failed",
            "Локальный SOCKS5-сервер не согласовал способ аутентификации.",
            "Проверь, что на настроенном порту работает именно SOCKS5-прокси, а не HTTP-прокси или другой сервис.",
            raw,
        )
    if "socks5 connect rejected" in text:
        if "network unreachable" in text or "reply code 3" in text:
            return _result(
                "telegram_network_unreachable",
                "VPS не может установить сетевое соединение с Telegram API.",
                "Проверь исходящие маршруты, firewall VPS и доступность api.telegram.org:443 с самого VPS.",
                raw,
            )
        if "host unreachable" in text or "reply code 4" in text:
            return _result(
                "telegram_host_unreachable",
                "VPS не смог найти или достичь api.telegram.org.",
                "Проверь DNS на VPS и возможность открыть api.telegram.org:443 с VPS.",
                raw,
            )
        if "connection refused" in text or "reply code 5" in text:
            return _result(
                "telegram_connection_refused",
                "Соединение с api.telegram.org:443 было отклонено.",
                "Проверь блокировку Telegram, исходящий firewall и сетевые ограничения провайдера VPS.",
                raw,
            )
        return _result(
            "telegram_socks_rejected",
            "SOCKS5-сервер отклонил подключение к Telegram API.",
            "Проверь исходящий доступ VPS к api.telegram.org на TCP-порту 443 и ограничения сети провайдера.",
            raw,
        )
    if "certificate verify failed" in text or "certificate verification" in text:
        return _result(
            "telegram_tls_certificate_error",
            "TLS-сертификат при подключении к Telegram API не прошёл проверку.",
            "Проверь дату и время Home Assistant, системные корневые сертификаты и отсутствие TLS-перехвата. Проверку сертификата интеграция не отключает.",
            raw,
        )
    if "timed out" in text or "timeout" in text:
        return _result(
            "telegram_timeout",
            "Истекло время ожидания ответа от Telegram API через SOCKS5.",
            "Проверь качество сети VPS, задержки, потери пакетов и доступность api.telegram.org:443.",
            raw,
        )
    if "network is unreachable" in text or "no route to host" in text:
        return _result(
            "telegram_network_unreachable",
            "У VPS нет сетевого маршрута до Telegram API.",
            "Проверь маршруты, исходящий firewall и доступность api.telegram.org:443 с VPS.",
            raw,
        )
    if "tls handshake failed" in text or "sslerror" in text:
        return _result(
            "telegram_tls_handshake_failed",
            "Не удалось завершить TLS-рукопожатие с Telegram API.",
            "Проверь системное время, TLS-библиотеки, фильтрацию трафика и сетевой маршрут VPS.",
            raw,
        )
    if "connection refused" in text:
        return _result(
            "telegram_connection_refused",
            "Подключение к Telegram API отклонено.",
            "Проверь исходящий firewall VPS и доступность api.telegram.org:443.",
            raw,
        )
    if (
        "dns resolution failed" in text
        or "name or service not known" in text
        or "temporary failure in name resolution" in text
        or "getaddrinfo failed" in text
    ):
        return _result(
            "telegram_dns_failed",
            "Не удалось разрешить DNS-имя Telegram API.",
            "Проверь DNS на VPS и возможность разрешить api.telegram.org с самого сервера.",
            raw,
        )
    if "connection reset" in text or "unexpected eof" in text or "eof occurred" in text:
        return _result(
            "telegram_connection_reset",
            "Соединение с Telegram API было сброшено во время TLS/HTTPS-подключения.",
            "Проверь сетевые ограничения VPS, DPI/фильтрацию, firewall и стабильность маршрута до Telegram.",
            raw,
        )
    if "invalid http response" in text or "no valid http" in text:
        return _result(
            "telegram_invalid_response",
            "Через SOCKS5 получен некорректный HTTP-ответ вместо ответа Telegram API.",
            "Проверь, что SOCKS5-порт принадлежит этой интеграции и запрос не перехватывает другой прокси.",
            raw,
        )

    return _result(
        "telegram_probe_failed",
        "Не удалось проверить HTTPS-доступность Telegram API через SOCKS5.",
        "Проверь SOCKS5-туннель и исходящий доступ VPS к api.telegram.org:443. Техническая причина приведена ниже.",
        raw,
    )


def diagnose_internal_error(context: str, detail: str | None = None) -> dict[str, str]:
    """Provide a safe, actionable diagnosis for an unexpected integration failure."""
    labels = {
        "probe": "проверки VPS",
        "active_probe": "проверки активного туннеля",
        "known_hosts": "подготовки SSH known_hosts",
    }
    operation = labels.get(context, "внутренней операции интеграции")
    technical = (detail or "No additional exception detail").strip()
    return _result(
        "integration_internal_error",
        f"Произошла непредвиденная ошибка во время {operation}.",
        "Открой журнал Home Assistant и найди запись ZverTelegram SOCKS5 VPS с тем же временем. "
        "Проверь системные ресурсы и доступность файлов конфигурации. Если ошибка повторяется, "
        "сохрани журнал и диагностические данные интеграции для сообщения об ошибке.",
        technical,
    )


def format_error(info: dict[str, Any]) -> str:
    """Create a concise error summary suitable for a Home Assistant sensor state."""
    return str(info.get("message") or "Неизвестная ошибка")[:240]



async def async_get_config_entry_diagnostics(hass: Any, entry: Any) -> dict[str, Any]:
    """Return a privacy-conscious support report for Home Assistant diagnostics."""
    from homeassistant.components.diagnostics import async_redact_data

    from .const import CONF_PRIVATE_KEY, CONF_SERVERS, CONF_USERNAME, DOMAIN

    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    options = {**entry.data, **entry.options}
    report: dict[str, Any] = {
        "config": async_redact_data(
            options, {CONF_PRIVATE_KEY, CONF_SERVERS, CONF_USERNAME}
        ),
        "runtime": None,
    }
    if coordinator is None:
        return report

    data = coordinator.data or {}
    server_rows = []
    for index, item in enumerate(data.get("servers", [])):
        safe_item = safe_server_diagnostic(item, index)
        server_rows.append(
            {
                "label": safe_item["label"],
                "priority": safe_item["priority"],
                "state": safe_item["state"],
                "ssh": safe_item["ssh"],
                "telegram": safe_item["telegram"],
                "error_code": safe_item["error_code"],
                "message": safe_item["detail"],
                "suggestion": safe_item["suggestion"],
                "telegram_probe_duration_ms": safe_item["telegram_probe_duration_ms"],
                "check_duration_ms": safe_item["check_duration_ms"],
                "start_failures": safe_item["start_failures"],
                "start_retry_in_seconds": safe_item["start_retry_in_seconds"],
                "host_key_update_pending": safe_item["host_key_update_pending"],
                "sample_count": safe_item["sample_count"],
                "success_ratio": safe_item["success_ratio"],
                "median_latency_ms": safe_item["median_latency_ms"],
                "latency_jitter_ms": safe_item["latency_jitter_ms"],
                "quality_score": safe_item["quality_score"],
                "last_probe_at": safe_item["last_probe_at"],
                "last_success_at": safe_item["last_success_at"],
            }
        )

    active_index = None
    active_host = getattr(coordinator, "_active_host", None)
    if active_host in getattr(coordinator, "servers", []):
        active_index = coordinator.servers.index(active_host) + 1

    server_positions = {
        host: index + 1
        for index, host in enumerate(getattr(coordinator, "servers", []))
    }

    def safe_history_item(item: Any, *, incident: bool = False) -> dict[str, Any]:
        if not isinstance(item, dict):
            return {}
        host = item.get("host")
        position = server_positions.get(host)
        category = str(item.get("category") or "")
        event_type = str(item.get("type") or "")
        if incident:
            summaries = {
                "security": "SSH host-key verification incident.",
                "connectivity": "VPS connectivity incident.",
                "tunnel": "Telegram SOCKS5 tunnel incident.",
                "redundancy": "Backup VPS redundancy incident.",
                "switch": "VPS switching incident.",
            }
            summary = summaries.get(category, "VPS incident.")
        else:
            summaries = {
                "vps_switched": "The persistent tunnel switched to another VPS.",
                "vps_unavailable": "A VPS failed its Telegram API probe.",
                "vps_recovered": "A VPS passed its Telegram API probe again.",
                "primary_vps_unavailable": "The primary VPS is unavailable.",
                "outage": "The Telegram API tunnel became unavailable.",
                "recovered": "The Telegram API tunnel recovered.",
                "backup_vps_degraded": "Backup VPS redundancy is degraded.",
                "backup_vps_recovered": "Backup VPS availability recovered.",
                "manual_switch_failed": "A manual VPS switch failed.",
                "tunnel_restart_failed": "The SOCKS5 tunnel restart failed.",
                "tunnel_restarted": "The SOCKS5 tunnel restarted successfully.",
                "host_key_verification_required": (
                    "SSH host key requires independent verification; "
                    "no key was trusted automatically."
                ),
                "host_key_scan_failed": "SSH host-key scan failed.",
                "host_key_update_failed": "SSH host-key update failed.",
                "host_key_updated": "SSH host key was verified and updated.",
            }
            summary = summaries.get(event_type, event_type.replace("_", " ")[:120])
        result = {
            "timestamp": item.get("timestamp") or item.get("first_seen"),
            "type": event_type or category,
            "category": category,
            "severity": item.get("severity"),
            "status": item.get("status"),
            "result": item.get("result"),
            "summary": summary,
            "vps": f"VPS {position}" if position else None,
            "occurrences": item.get("occurrences") if incident else None,
            "resolved_at": item.get("resolved_at") if incident else None,
        }
        return {key: value for key, value in result.items() if value is not None}

    event_history = getattr(coordinator, "_event_log", [])
    incident_manager = getattr(coordinator, "_incident_manager", None)
    incidents = incident_manager.incidents if incident_manager is not None else []
    safe_events = [
        safe_history_item(item)
        for item in event_history[-20:]
        if isinstance(item, dict)
    ]
    open_incidents = [
        item for item in incidents if item.get("status") == "open"
    ][-10:]
    resolved_incidents = [
        item for item in incidents if item.get("status") == "resolved"
    ][-10:]
    safe_incidents = [
        safe_history_item(item, incident=True)
        for item in [*open_incidents, *resolved_incidents]
    ]

    report["runtime"] = {
        "status": data.get("status"),
        "active_vps": f"VPS {active_index}" if active_index else None,
        "tunnel_running": data.get("tunnel_running"),
        "telegram_available": data.get("telegram_available"),
        "selection_mode": "manual" if data.get("manual_server_preference") else "automatic",
        "switch_state": data.get("switch_state"),
        "consecutive_failures": data.get("consecutive_failures"),
        "failover_count": data.get("failover_count"),
        "switch_count": data.get("switch_count"),
        "last_switch": data.get("last_switch"),
        "last_error": data.get("last_error"),
        "last_error_code": data.get("last_error_code"),
        "last_error_suggestion": data.get("last_error_suggestion"),
        "last_check": data.get("last_check"),
        "last_probe_at": data.get("last_probe_at"),
        "last_success_at": data.get("last_success_at"),
        "last_recovery_at": data.get("last_recovery_at"),
        "last_recovery_duration_seconds": data.get(
            "last_recovery_duration_seconds"
        ),
        "last_switch_reason": data.get("last_switch_reason"),
        "last_failover_reason": data.get("last_failover_reason"),
        "last_failover_at": data.get("last_failover_at"),
        "check_duration_ms": data.get("check_duration_ms"),
        "servers": server_rows,
        "open_incident_count": (
            incident_manager.open_count if incident_manager is not None else 0
        ),
        "recent_events": safe_events,
        "recent_incidents": safe_incidents,
    }
    return report
