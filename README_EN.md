# ZverTelegram SOCKS5 VPS

[![CI](https://github.com/Zver5/ZverTelegram-socks5-VPS/actions/workflows/ci.yaml/badge.svg?branch=main)](https://github.com/Zver5/ZverTelegram-socks5-VPS/actions/workflows/ci.yaml)
[![Latest release](https://img.shields.io/github/v/release/Zver5/ZverTelegram-socks5-VPS)](https://github.com/Zver5/ZverTelegram-socks5-VPS/releases)

**ZverTelegram SOCKS5 VPS** is a Home Assistant custom integration that maintains a local SOCKS5 endpoint and automatically moves its SSH tunnel between a primary VPS and ordered backups when Telegram API connectivity is lost.

It checks the complete route to `api.telegram.org` — SSH, SOCKS5, TLS, and HTTPS — distinguishing SSH server reachability from actual Telegram API connectivity through that VPS.

**Version:** 0.7.0 · **Domain:** `zvertelegram_socks5_vps` · [Changelog](CHANGELOG.md)

| Property | Value |
|---|---|
| Version | `0.7.0` |
| Home Assistant domain | `zvertelegram_socks5_vps` |
| Default local endpoint | `127.0.0.1:1081` |
| Transport | SSH dynamic forwarding / SOCKS5 / TCP |
| Documentation | [Architecture](docs/architecture.md) · [Changelog](CHANGELOG.md) · [Русская версия](README.md) |

[![Open repository in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Zver5&repository=ZverTelegram-socks5-VPS&category=integration)

> This is a separate integration with a new domain. Migration of config entries from the previous domain is not supported.

## Contents

- [Features](#features)
- [Architecture and operation](#architecture-and-operation)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [VPS failover](#vps-failover)
- [Entities and controls](#entities-and-controls)
- [SSH security](#ssh-security)
- [Notifications and automations](#notifications-and-automations)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Development](#development)

## Features

- Primary and backup VPS servers in priority order.
- End-to-end SSH → SOCKS5 → TLS/HTTPS → Telegram API checks.
- Rolling per-VPS telemetry: the latest 20 probes, success ratio, median Telegram response time, latency stability, and a quality score.
- Hybrid backup selection: the primary remains active while healthy; backups are ranked by recent quality when failover is needed.
- Automatic failover after two consecutive failed checks.
- Persistent history of the latest 20 successful VPS switches and failover counters, retained across Home Assistant restarts.
- Backup VPS health monitoring with notifications when redundancy is degraded and when connectivity is restored.
- Primary VPS gets priority again after five minutes of stable availability.
- Bounded exponential backoff for automatic restarts of a VPS whose persistent tunnel startup keeps failing: from the health-check interval up to five minutes.
- Manual VPS selection or Auto mode. **The manual preference is persisted across Home Assistant restarts.**
- Safe management of integration-owned SSH processes and recovery after an unexpected HA shutdown.
- Verification that the SOCKS5 TCP LISTEN socket belongs to the exact SSH process.
- Compact sensor model: one overall tunnel sensor and one sensor per VPS, with detailed telemetry exposed as attributes. The all-VPS diagnostic remains a separate button.
- Rolling per-VPS telemetry: the latest 20 probes, success ratio, median Telegram response time, latency stability, and quality score, exposed as attributes on each VPS sensor.
- Stable per-VPS sensor unique IDs: changing server order does not create replacement entities or discard their history.
- Dedicated SSH `known_hosts`, explicit confirmation of changed host keys, and a backup before replacement.
- Notifications for sustained Telegram API outages, recovery, and VPS switches.

## Architecture and operation

![ZverTelegram SOCKS5 VPS overview: traffic path, health checks and failover, and main operating stages](docs/images/architecture-overview.svg)

### User traffic

A client connects to the local SOCKS5 endpoint. The Home Assistant SSH client forwards the connection to the active VPS, and the VPS opens the TCP connection to Telegram API. Use `socks5h://` where supported to resolve the destination hostname remotely.

### Health checks and failover

The active VPS is checked through the persistent SOCKS5 tunnel. Each backup VPS is checked through a temporary tunnel that is closed after the probe and never changes the endpoint used by applications.

See the [technical architecture guide](docs/architecture.md) for component responsibilities, process lifecycle, failover/failback, SSH host-key handling, and current design limitations.

## How it works

1. **Setup:** configure the primary and backup VPS servers, SSH key, and priority order.
2. **Monitoring:** the integration checks SSH, the local SOCKS5 tunnel, and Telegram API reachability through each VPS.
3. **Protection:** before changing the persistent tunnel, it verifies the identity of the managed SSH process and validates that the operation is safe.
4. **Recovery:** after two consecutive failed checks, it selects an available backup, performs a safe switch, and verifies that connectivity has recovered.

The local SOCKS5 endpoint remains unchanged, so clients do not need a new address when the active VPS changes.

## Requirements

- Home Assistant with custom integration support.
- A Linux environment with accessible `/proc`, used to verify process identity and TCP socket ownership.
- OpenSSH client `ssh` available in the Home Assistant Core environment.
- One or more VPS servers with SSH access.
- A private SSH key readable by Home Assistant Core.
- Outbound connectivity from HA to the VPS SSH port and connectivity from the VPS to `api.telegram.org:443`.
- `ssh-keyscan` and `ssh-keygen` are also required for changed-host-key confirmation.

No Telegram Bot Token is required. The integration checks the API with a regular HTTPS request.

## Installation

### Home Assistant 2026.11 and newer — Marketplace

The Marketplace is built into Home Assistant. You do not need to install HACS or another store component. See the [official Marketplace documentation](https://www.home-assistant.io/integrations/marketplace/).

1. Open **Settings → Marketplace**.
2. Select **Add from link** in the upper-right corner.
3. Enter `https://github.com/Zver5/ZverTelegram-socks5-VPS` and add the repository. Adding a custom repository requires connecting GitHub; the Marketplace only needs access to public repository data.
4. Find **ZverTelegram SOCKS5 VPS**, open its page, and select **Install**.
5. Open the integration under **Settings → Devices & services** and complete setup. On a first install, an integration with a config flow normally loads without a restart. Follow a Repair if Home Assistant asks for one.

The root `hacs.json` file intentionally keeps its historical filename: the Marketplace uses it as repository metadata. This does not mean that you need to install the old HACS integration.

If the project becomes available in the public Marketplace catalog, you can find and install it through Search without adding the link manually.

### Home Assistant 2026.10 and older — HACS

Older Home Assistant releases use the previous HACS workflow:

1. Open HACS → **Integrations**.
2. Open the three-dot menu → **Custom repositories**.
3. Add `https://github.com/Zver5/ZverTelegram-socks5-VPS` and select **Integration** as the type.
4. Find **ZverTelegram SOCKS5 VPS**, install it, and restart Home Assistant.

### Manual

1. Copy `custom_components/zvertelegram_socks5_vps` into `/config/custom_components/`.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration**.
4. Find **ZverTelegram SOCKS5 VPS** and complete the form.

No `configuration.yaml` changes are required.

## Configuration

| Field | What to enter | Example / default |
|---|---|---|
| VPS list | One address per line, in priority order | `203.0.113.10` |
| SSH username | SSH account name | `telegram-socks` |
| Private key | Key path inside HA | `/config/ssh/vps_key` |
| SOCKS5 bind host | Loopback only | `127.0.0.1` |
| SOCKS5 port | Local client port | `1081` |
| SSH port | VPS SSH port | `22` |
| Check interval | Interval in seconds | `30` (range 15–300) |

**VPS list**
- The first address is the primary server; following entries are backups.
- IPv4, IPv6, and DNS names are supported.
- SSH port and username are configured separately.
- IPv6 may be entered as `2001:db8::10` or `[2001:db8::10]`.

**SSH key**
- Use a path readable by Home Assistant Core.
- Recommended key file permissions: `600`.
- Interactive passphrase entry is not supported.
- SSH starts with `-F /dev/null`; the user's `~/.ssh/config`, including `ProxyJump` and `ProxyCommand`, is ignored.
- On each VPS, use a dedicated `telegram-socks` account with no shell or sudo access and TCP forwarding restricted to `api.telegram.org:443`. See the [least-privilege SSH setup guide](docs/ssh-server-setup.md).

**SOCKS5**
- The endpoint binds only to `127.0.0.1` and is not exposed to the LAN.
- Example client address: `socks5h://127.0.0.1:1081`.
- If the port is occupied, the integration reports an error instead of choosing another port automatically.

## VPS failover

- Health checks run every 30 seconds by default; the interval is configurable.
- The active server is checked through the persistent SSH SOCKS5 tunnel. Each non-active VPS is checked through a temporary SSH SOCKS5 tunnel and an HTTPS/TLS request to Telegram API.
- After two consecutive failures of the active tunnel, healthy backups are ranked by recent quality. A faster backup does not displace a healthy primary; configured priority breaks close-score ties.
- The previous SSH process must be confirmed stopped before a new process can bind the same port.
- If the old process cannot be stopped safely, switching is aborted and its recovery record is preserved.
- If the new VPS cannot be started, the integration attempts to restore the previous VPS.
- In Auto mode, the primary VPS becomes preferred again after five minutes of stable availability.
- With a manual VPS selected, automatic failback to the primary is disabled until Auto is selected.

If a VPS passes its probe but the persistent tunnel cannot be started, automatic startup attempts for that server enter an exponential cooldown. The initial delay is at least 15 seconds and at least the configured health-check interval, then doubles up to a 300-second maximum. This prevents repeated persistent SSH startup attempts on every refresh. Explicit manual switching bypasses the cooldown. A successful start clears the counter; cooldown state is kept in memory and resets when Home Assistant restarts. A conflict on the shared local SOCKS5 port does not create a per-VPS cooldown, because changing the remote server cannot free the local port.

The local SOCKS5 port remains fixed. Switching VPS may briefly interrupt connections, but the client endpoint does not change.

## VPS maintenance mode

Each configured VPS has its own **Maintenance: VPS address** switch. When enabled, that server is excluded from automatic selection, background health checks, and backup-degradation monitoring. Its configuration is retained. Manual selection of a VPS in maintenance is rejected.

If the VPS being placed into maintenance currently carries the active tunnel, the integration first probes the other configured servers and moves the persistent SOCKS5 tunnel to a healthy alternative. If no replacement passes the end-to-end check, maintenance is rejected and the active tunnel is left untouched. Turning maintenance off returns the VPS to automatic selection and background checks.

Maintenance preferences survive Home Assistant restarts. The manual **Check all VPS** action can still explicitly probe servers in maintenance.

## Event journal

The **Event journal** sensor shows the latest event, event count, and open-incident count. The full bounded history (up to 500 events) is stored separately and is not copied into sensor attributes on every update. Important transitions also appear in Home Assistant Activity through `logbook.log`. Repeated failures for the same VPS are grouped into one incident; recovery closes it. Events and open incidents survive Home Assistant restarts. Each journal record is fired on the Home Assistant event bus as `zvertelegram_socks5_vps_event`, with `event_id`, `timestamp`, `type`, `category`, `severity`, `source`, `result`, `message`, and optional `host`, `incident_id`, `reason_code`, `from_server`, `to_server`, and `duration_ms`. Security events do not include raw SSH fingerprints. This remains separate from `zvertelegram_socks5_vps_notification`, which is dedicated to user-facing notifications.

Example automation (triggered for every new journal record):

```yaml
automation:
  - alias: "Telegram VPS event journal"
    triggers:
      - trigger: event
        event_type: zvertelegram_socks5_vps_event
    actions:
      - action: system_log.write
        data:
          level: warning
          message: >-
            {{ trigger.event.data.type }}: {{ trigger.event.data.message }}
```

## Entities and controls

All integration entities are grouped under one Home Assistant device.

| Entity | Purpose |
|---|---|
| Tunnel status | Overall state and attributes for active VPS, selection mode, Telegram API, switching, diagnostics, errors, and latest event |
| One sensor per VPS | SSH/Telegram availability, state, priority, retries, latency, success ratio, quality score, and recent probe statistics in attributes |

The main tunnel sensor exposes overall state and diagnostics as attributes. Each VPS sensor exposes its own latency, quality score, success ratio, median latency, jitter, and sample count. Per-VPS sensor IDs do not depend on list position; legacy IDs are migrated to stable IDs when Home Assistant retains the original server name. Separate numeric sensor entities are no longer created, so these metrics are not recorded as independent Recorder statistics.

**Buttons**
- **Check all VPS without restarting the tunnel** runs separate temporary probes and leaves the active endpoint untouched. The button stores a `diagnostic_report` attribute with per-VPS priority, state, error code, SSH/Telegram reachability, and probe durations.
- **Restart the SOCKS5 tunnel** restarts only the integration-managed SSH process. If there is no active process, it uses the saved manual preference, or the primary VPS if no manual preference exists.
- **Confirm verified SSH host key** appears on first contact or after a host-key mismatch and requires an independent fingerprint check first.

**VPS selection**
- **Auto** enables automatic selection and restores primary-server priority.
- **VPS address** saves a manual preference. If that server is temporarily unavailable, the preference is retained and retried after connectivity returns.

## SSH security

See the [least-privilege SSH setup guide](docs/ssh-server-setup.md) for a dedicated forwarding-only account without an interactive shell.

### Host-key verification

The integration uses `StrictHostKeyChecking=yes`: an unknown key on first contact is **never accepted automatically**. SSH is blocked, the integration obtains candidate fingerprints with `ssh-keyscan`, and a persistent Home Assistant notification displays them. The same flow is used when a previously trusted key changes. The dedicated file `/config/zvertelegram_socks5_vps_known_hosts` is not modified until explicit confirmation.

Before confirming a first-seen or changed key:
1. Open the Home Assistant notification containing its SHA256 fingerprints.
2. Obtain the VPS fingerprints through an independent channel, such as the provider web console.
3. Compare every displayed key type. The `ssh-keyscan` output alone does not authenticate the server.
4. Press the confirmation button only if all fingerprints match. The integration scans the keys again before writing them.

On the VPS, inspect fingerprints with:

```bash
for f in /etc/ssh/ssh_host_*_key.pub; do
  [ -f "$f" ] && ssh-keygen -lf "$f"
done
```

Before writing, the integration scans the keys again and verifies that the fingerprints have not changed. Only its own `known_hosts` file is updated; the SSH app's `/data/.ssh/known_hosts` is not touched. If the original file exists, a backup is created before replacement.

Exported diagnostics redact VPS addresses, the SSH username, the private-key path, and raw SSH stderr. Sensors and diagnostic reports retain safe error codes, messages, and suggestions only.

### Process management

- The integration persists the PID, process start time, and full command line of its own SSH process.
- Process identity is rechecked before termination; pidfd is used when supported by the kernel.
- During crash recovery, an unknown or unverified process is never terminated.
- A foreign process occupying the SOCKS5 port is never killed automatically.
- If a saved process cannot be verified through `/proc`, the integration fails closed: it retains the recovery record and refuses to start a second tunnel.

**Upgrading from versions before 0.5.1:** leftover processes may not have a persisted identity record. They are not terminated automatically; a one-time manual cleanup of an old process or occupied port may be required after the first upgrade.

## Notifications and automations

A persistent notification is created after 10 minutes of continuous Telegram API outage. When connectivity returns, the outage notification is dismissed and a recovery event is sent. An unavailable backup VPS does not trigger an outage alert while the active tunnel is healthy.

The integration fires the event `zvertelegram_socks5_vps_notification`.

Main fields:
- `type` — event type;
- `title`, `message` — title and message;
- `entry_id` — integration config-entry ID;
- `active_server` — active VPS, when selected;
- additional fields depend on the event, such as target/previous VPS, error code, fingerprints, or operation result.

Event types include `outage`, `recovered`, `vps_switched`, `manual_switch_failed`, `primary_vps_unavailable`, `tunnel_restarted`, `tunnel_restart_failed`, `host_key_verification_required`, `host_key_scan_failed`, `host_key_update_failed`, and `host_key_updated`.

Example automation:

```yaml
automation:
  - alias: "Notify when Telegram VPS switches"
    triggers:
      - trigger: event
        event_type: zvertelegram_socks5_vps_notification
        event_data:
          type: vps_switched
    actions:
      - action: persistent_notification.create
        data:
          title: "Telegram VPS"
          message: "{{ trigger.event.data.message }}"
```

## Troubleshooting

| Symptom | What to check |
|---|---|
| SSH client not found | Is `ssh` available in the Home Assistant Core environment? |
| Private key missing or unreadable | Check the path, owner, and file permissions; mode `600` is recommended |
| SSH authentication failed | Check the username, matching private key, and VPS login policy |
| Host key changed | Do not confirm until the SHA256 fingerprint has been checked independently |
| Local SOCKS5 port is occupied | Identify the listener owner and stop the conflicting service through its normal controls |
| SSH works but Telegram is unavailable | Check outbound TCP/443 from the VPS, VPS DNS, network restrictions, and TLS |
| VPS switch was aborted | Check whether the previous managed SSH process exited |
| Tunnel does not recover after an HA crash | Check Linux `/proc`, the recovery record, and the local port owner |

For support, use **Settings → Devices & services → ZverTelegram SOCKS5 VPS → Download diagnostics**. The diagnostics report redacts VPS addresses and the private-key path from the configuration section.

## Limitations

- The SOCKS5 endpoint is bound to loopback `127.0.0.1`; the integration does not expose a proxy to other LAN devices.
- SSH dynamic forwarding carries TCP connections. UDP traffic is not forwarded through this tunnel.
- The local port is fixed and is not changed automatically.
- Switching VPS may briefly interrupt existing connections.
- Automatically terminating unrelated processes is intentionally unsupported.
- The integration checks Telegram API reachability; it does not validate the authorization of a particular Telegram client or bot.

## Development

Python 3.14.2 or newer is used for development:

```bash
python -m pip install --upgrade pytest ruff
python -m pytest -q
ruff check .
python -m compileall -q custom_components
```

GitHub Actions additionally runs Python tests, Ruff, integration compilation, a real OpenSSH integration test (key authentication, dynamic forwarding, SOCKS5 CONNECT, certificate-verified TLS, and an HTTP response), and Home Assistant validation through Hassfest.

See [CHANGELOG.md](CHANGELOG.md) for release history. Report bugs and request improvements through [GitHub Issues](https://github.com/Zver5/ZverTelegram-socks5-VPS/issues).
