# ZverTelegram SOCKS5 VPS

A Home Assistant custom integration that manages an SSH SOCKS5 tunnel to Telegram through a primary VPS and ordered backups.

It checks SSH connectivity and access to `api.telegram.org` through SOCKS5. If the active server fails, the integration selects the next available VPS according to the configured priority.

**Version:** 0.5.0 · **Domain:** `zvertelegram_socks5_vps` · [Changelog](CHANGELOG.md)

> This is a separate integration with a new domain. Migration of config entries from the previous domain is not supported.

## Features

- Primary and backup VPS servers with automatic failover.
- Switches after two consecutive failed checks; prefers the primary again after five minutes of stable Telegram connectivity.
- Manual VPS selection or automatic priority mode. The manual preference is persisted across Home Assistant restarts.
- Separate **selected VPS**, **active VPS**, and **switching state** sensors: checking, connecting, restoring, or error.
- Local SOCKS5 endpoint on `127.0.0.1`; the port is configurable in setup and defaults to `1081`.
- Sensors for tunnel status, Telegram API, errors, and each VPS. All entities belong to one Home Assistant device.
- Notification after 10 minutes of continuous Telegram API outage and on recovery.
- `zvertelegram_socks5_vps_notification` events for automations.
- Diagnostics for SSH, network, SOCKS5, Telegram API, and TLS.
- Dedicated `known_hosts`; changed SSH host keys are never accepted automatically.
- Manages only SSH processes started by this integration.

## Failure recovery

The integration checks more than SSH port reachability: it starts a temporary SSH SOCKS5 tunnel for each VPS and performs an HTTPS/TLS request to `api.telegram.org` through it. Before probing, it verifies that the temporary TCP LISTEN socket belongs to that exact SSH process; the active tunnel receives the same ownership check on every health-check cycle. A bounded retry handles transient SOCKS closure while SSH authentication completes; permanent failures and an exited SSH process are not masked. A foreign listener cannot be mistaken for a healthy proxy.

After two consecutive failed checks, the integration selects the first verified backup VPS. If the persistent SSH tunnel has exited but a temporary VPS probe succeeds, it first attempts to restore the previous tunnel and then tries another verified backup if restoration fails. If the old SSH process cannot be stopped safely, switching is aborted: the process remains tracked and its recovery record is preserved. After an unexpected Home Assistant shutdown, the integration validates the saved PID, process start time, and complete SSH command line before terminating a leftover process. If /proc is temporarily inaccessible and process identity cannot be verified, the recovery record is retained and no new tunnel is started. It never automatically terminates an unrelated process. Processes left behind by versions before 0.4.9 also lack a persisted identity record and therefore will not be terminated automatically; the first upgrade may require a one-time manual cleanup. If another service owns the configured port, diagnostics report its PID and command; the port must be freed through that service's normal controls.

The local SOCKS5 port remains fixed for clients. The integration deliberately does not choose another port automatically, because clients would continue using the old endpoint. Switching VPS on the same port can cause a brief connection interruption.

## Requirements

- Home Assistant with custom integration support.
- OpenSSH client (`ssh`) available in the Home Assistant Core environment.
- One or more VPS servers with SSH access.
- A private SSH key readable by Home Assistant Core.
- Outbound connectivity to the VPS and VPS access to `api.telegram.org:443`.

No Telegram Bot Token is required. The integration checks the API with an HTTPS request through SOCKS5.

## Installation

**Manual**
1. Copy `custom_components/zvertelegram_socks5_vps` into `/config/custom_components/`.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration**.
4. Find **ZverTelegram SOCKS5 VPS** and complete the form.

**HACS:** add this repository URL as a custom repository in the Integration category, install it, and restart Home Assistant.

No `configuration.yaml` changes are required.

## Configuration

- **VPS list:** enter one address per line, in priority order. The first is primary. IPv4, IPv6, and DNS names are supported; do not include a port or username in the address.
- **SSH:** configure the port separately. Set the private key path inside Home Assistant, for example `/config/ssh/vps_key`. The key must be readable by Home Assistant Core, have file mode `600`, and must not require interactive passphrase entry. SSH is launched with an isolated configuration; the user's `~/.ssh/config`, including `ProxyJump` and `ProxyCommand`, is not applied.
- **SOCKS5:** listens on `127.0.0.1` using the selected local port (default `1081`). Configure clients with `socks5h://127.0.0.1:<port>` where supported. The proxy is bound to loopback and is not exposed to the LAN.

If the configured local port is already in use, the integration reports an error instead of silently choosing another port.

## Failover and controls

Health checks run every 30 seconds by default (the interval is configurable). After two consecutive failures, the integration searches the priority list for a VPS with working Telegram access. The primary server becomes preferred again after five minutes of stable connectivity.

Use the **VPS selection** entity to choose a server or **Auto**. Manual selection is persisted across Home Assistant restarts. If the selected server is temporarily unavailable, the preference remains in place and the integration retries it when connectivity returns.

When switching, the old SSH tunnel must be confirmed stopped before the new one binds to the same local port. If it cannot be stopped safely, switching is cancelled and the previous process remains tracked. A brief interruption is possible, but the SOCKS5 endpoint used by clients does not change.

**Restart the SOCKS5 tunnel** restarts the integration-managed SSH process, not the VPS. The SSH host-key confirmation button appears only when a host-key mismatch has been detected.

## Sensors and SSH security

The main sensors show tunnel status, active VPS, selected VPS, VPS switching, the Telegram API tunnel, and connection problems. Each VPS also has a diagnostic sensor; all entities are grouped under one integration device. Additional attributes provide the target server, switch details, check durations, and diagnostic information.

On first connection, an unknown host key is stored in a dedicated file (`accept-new`, TOFU). Any later mismatch blocks the connection. The integration displays SHA256 fingerprints for candidate keys but does not install them automatically.

Before confirming a key, compare its fingerprint through an independent channel, such as the provider web console or the VPS local console. On the VPS, inspect fingerprints with:

```bash
for f in /etc/ssh/ssh_host_*_key.pub; do
  [ -f "$f" ] && ssh-keygen -lf "$f"
done
```

After confirmation, the integration scans the keys again, backs up its own `/config/zvertelegram_socks5_vps_known_hosts` file, and updates only the selected VPS entry. The SSH add-on's `/data/.ssh/known_hosts` is never modified.

## Notifications and automations

A persistent notification is created after 10 minutes of continuous Telegram API outage through the tunnel. It is dismissed and a recovery notification is sent when connectivity returns. Backup VPS failures do not trigger an outage alert while the active tunnel remains healthy.

The `zvertelegram_socks5_vps_notification` event contains:
- `type`: `outage`, `recovered`, or `vps_switched`;
- `message`, `active_server`, `previous_server`, and `entry_id`.

## Development

Python 3.14.2 or newer is required:

```bash
python -m pytest -q
ruff check .
python -m compileall -q custom_components
```

GitHub Actions also runs Hassfest.
