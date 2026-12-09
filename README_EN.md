# ZverTelegram SOCKS5 VPS

A Home Assistant custom integration that manages an SSH SOCKS5 tunnel to Telegram through a primary VPS and ordered backups.

The integration checks SSH access, starts a local SOCKS5 proxy, and verifies HTTPS access to api.telegram.org through it. If the active VPS stops providing Telegram connectivity, a healthy server from the priority list is selected automatically.

The internal integration domain remains ha_tunnel_manager_telegram so upgrades do not create a new config entry or change existing entity IDs. Current version: **0.4.1**. See [CHANGELOG.md](CHANGELOG.md).

## Features

- Persistent SSH SOCKS5 tunnel at the fixed local endpoint 127.0.0.1:1081.
- Primary VPS and ordered backup servers.
- Failover after two consecutive failed checks of the active connection.
- Failback to the primary after five minutes of stable Telegram connectivity.
- SSH authentication and Telegram API checks through SOCKS5.
- Sensors for tunnel status, active VPS, Telegram API, the latest error, and each server.
- Actionable diagnostics with an error code, explanation, suggested action, and technical cause.
- Each VPS sensor belongs to a separate device named with that VPS IP address or hostname; its role remains available as an attribute.
- One VPS selector with an Auto option and every configured server; one action button to restart only the managed SOCKS5 tunnel.
- Home Assistant notification after 10 minutes of continuous tunnel outage and on recovery.
- ha_tunnel_manager_telegram_notification events for automations.
- Dedicated known_hosts; a changed SSH host key is never accepted automatically.
- Stops only SSH processes started by this integration.

## Requirements

- Home Assistant with custom integration support.
- OpenSSH client (ssh) available in the Home Assistant Core environment.
- One or more VPS servers running SSH.
- A private SSH key readable by Home Assistant Core.
- Outbound connectivity to the VPS and access from the VPS to api.telegram.org:443.

No Telegram Bot Token is required for the health check; the integration performs an HTTPS request through SOCKS5.

## Installation

1. Copy custom_components/ha_tunnel_manager_telegram into /config/custom_components/.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration**.
4. Select **ZverTelegram SOCKS5 VPS** and complete the form.

No configuration.yaml changes are required. The repository is public. Add its URL to HACS as a custom Integration repository.

## Configuration

Enter VPS IP addresses or DNS names one per line in priority order. The first server is primary. Do not include an SSH port or username in the address; the SSH port has its own setting.

Set the private key path inside Home Assistant, for example /config/ssh/vps_key. The key must be readable, use file mode 600, and must not require interactive passphrase entry.

The local SOCKS5 proxy listens on 127.0.0.1:1081 by default. Configure supported clients with socks5h://127.0.0.1:1081. The unauthenticated proxy is bound to loopback and is not exposed to the LAN.

**Port 1080 is reserved for the user's existing tunnel.** This integration does not use it, stop its process, or change its settings. If the configured port is occupied, the integration reports an error instead of silently choosing another port.

## Failover behavior

- Health checks run every 30 seconds by default (the interval is configurable).
- Two consecutive failures are required before leaving the active VPS.
- The first server with working Telegram API access is selected.
- The primary VPS is preferred again after five minutes of stable availability.
- The local SOCKS5 endpoint remains unchanged across VPS switches.
- The old SSH process is stopped before the new one binds to the same port, so a short proxy interruption is possible.

## Sensors and diagnostics

The integration creates sensors for tunnel status, active VPS, Telegram API, the latest tunnel error, and each configured VPS. Attributes include an error code, explanation, suggested action, technical cause, and check duration.

Diagnostics distinguish DNS errors, SSH-port and network failures, authentication, private-key problems, SSH host-key changes, local SOCKS5 failures, Telegram connectivity, and TLS errors. OpenSSH's Permission denied (publickey) response cannot distinguish a bad username from a mismatched key; the integration names both likely causes.

On the first connection to a VPS with no entry in the dedicated known_hosts file, OpenSSH uses accept-new: the first-seen host key is stored automatically (TOFU). Any subsequent mismatch is blocked and requires manual verification. For ssh_host_key_changed, the integration collects candidate keys with ssh-keyscan, displays their SHA256 fingerprints in a persistent notification, and **does not install them automatically**. Verify the fingerprints through an independent channel, such as the provider web console or the VPS local console. On the VPS, run `for f in /etc/ssh/ssh_host_*_key.pub; do [ -f "$f" ] && ssh-keygen -lf "$f"; done`. Only after every fingerprint matches should you press the separate confirmation button for that VPS. Before replacing the entry, the integration scans the keys again, backs up its own `/config/ha_tunnel_manager_telegram_known_hosts` file, and changes only the selected server's entry. It never touches the SSH add-on's `/data/.ssh/known_hosts`. Confirmation is cancelled if the keys changed after the notification was shown.

## Controls and notifications

Use the single **VPS selection** entity to choose **Auto** or any server configured in the integration. A manual selection is checked end to end before switching. Choosing Auto clears the manual preference and restores automatic priority selection with the primary VPS preferred. The manual preference is persisted across Home Assistant restarts. If the selected VPS is temporarily unreachable, the selection remains fixed and the integration switches to it when it recovers. Choosing Auto clears the manual preference.

The only routine action button is **Restart only the SOCKS5 tunnel**. It restarts only the SSH process managed by this integration, never the VPS itself. A success or failure notification identifies the VPS and reports the result. A host-key confirmation button is created dynamically only for a VPS with a detected host-key mismatch awaiting independent verification. No such buttons are shown during normal operation. On upgrade, obsolete check-all, per-server switch, and return-to-primary buttons are removed from the entity registry.
One persistent Home Assistant notification is created after 10 minutes of continuous Telegram API outage through the tunnel. It is dismissed and a recovery notice is created when connectivity returns. Backup VPS failures do not trigger a tunnel-outage alert while the active tunnel remains healthy.

The ha_tunnel_manager_telegram_notification event contains type (outage, recovered, or vps_switched), message, active_server, previous_server, and entry_id. Use it in an automation to send mobile push notifications.

## Development

Use Python 3.14.2 or newer:

    python -m pytest -q
    ruff check .
    python -m compileall -q custom_components

GitHub Actions run pytest, Ruff, compileall, and Hassfest.
