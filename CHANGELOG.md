# Changelog

## 0.4.1

- Persist the manual VPS selector preference and keep the selected option visible even when that VPS is temporarily unreachable.
- Create SSH host-key confirmation buttons dynamically only while a changed key is pending; remove them after confirmation.
- Report managed SOCKS5 restart success or failure through a persistent Home Assistant notification and button attributes.
- Place each per-VPS health sensor on a separate Home Assistant device named with the configured VPS address; use the address as the visible sensor name.
- Rename the integration display name to ZverTelegram SOCKS5 VPS while preserving the existing integration domain and entity identifiers.
- Keep the SOCKS5 endpoint fixed; automatic VPS failover never changes the configured local port.

## 0.4.0

- Add a single VPS selector with automatic mode and all configured servers; remove redundant per-server switch buttons and the separate return-to-primary control.
- Keep only the managed SOCKS5 restart action; remove the redundant all-VPS manual check button.
- Remove obsolete control entities from the entity registry during upgrade.
- Keep per-VPS SSH host-key confirmation unavailable until a changed key is independently verified.
- Update public repository links and add tag-based release automation.


## 0.3.0

- Add explicit SSH host-key recovery: show SHA256 fingerprints, require independent out-of-band verification, and confirm the replacement per VPS.
- Back up and atomically replace only the selected VPS entry in the integration-owned known_hosts file; never modify the SSH add-on's known_hosts.
- Show primary/backup roles and configured addresses in VPS sensors and controls.
- Add a dedicated confirmation control for each configured VPS and repeat the host-key scan before accepting a candidate.

## 0.2.7

- Add a dedicated Home Assistant brand icon and dark-theme icon for the integration.
- Define the Telegram API sensor icon through Home Assistant icon translations (`mdi:send-circle`).
- Create a VPS selection button for every configured server, including the primary server.
- Keep "Return to primary VPS" as a separate action that clears manual preference and restores automatic failback.
- Update dynamic selection button names to "Select VPS {host}" / "Выбрать VPS {host}".

## 0.2.6

- Keep each per-VPS sensor's visible name to the configured IP address or hostname only.
- Provide manual backup selection, a one-click return to the primary VPS, an immediate health check, and a managed-tunnel restart button.
- Serialize background checks and manual actions to prevent overlapping SSH process changes.
- Send one persistent Home Assistant notification after a continuous Telegram tunnel outage of 10 minutes and a recovery notice when service returns.
- Dismiss stale outage notifications after recovery, including when Home Assistant restarted during the outage.
- Notify on VPS switches and expose a Home Assistant event for automations.
- Report the duration of the Telegram connectivity check without mislabeling the HTTPS/TLS probe as a raw network ping.
- Keep manually selected backup preference until return-to-primary or integration/Home Assistant restart; resume automatic priority selection after restart.
- Keep strict SSH host-key verification; manual switch actions never bypass a changed host key.

## 0.2.5

- Show each per-VPS sensor using only its configured IP address or hostname.
- Add manual buttons to check all VPS, restart the managed tunnel, prefer a selected backup VPS, and return to automatic primary selection.
- Serialize background checks and manual control operations to avoid SSH process races.
- Add Home Assistant persistent notifications after a continuous tunnel outage of more than 10 minutes, and one recovery notification.
- Fire `ha_tunnel_manager_telegram_notification` events for outage, recovery, and VPS-switch automations.
- Replace repeated VPS-switch notices instead of accumulating notification spam.
- Expose Telegram connectivity-check duration and total VPS check duration in sensor attributes; name the measurement accurately rather than implying a pure network ping.
- Document that manual VPS preference resets to automatic priority selection after an integration or Home Assistant restart.
- Fix the outage notification identifier so the persistent alert is dismissed correctly on recovery.
- Preserve the reserved SOCKS5 port 1080 and the configured local endpoint.
- Keep SSH host-key verification strict; no action automatically accepts a changed server key.

## 0.2.4

- Localize all per-VPS connection and diagnostic states in Russian and English.
- Name each VPS sensor with its configured IP address or hostname instead of a numeric index.
- Keep existing entity unique IDs and the integration domain unchanged.
- Keep configured VPS addresses dynamic; no personal VPS addresses are embedded in defaults.

## 0.2.3

- Added detailed SSH, key-file, DNS, network, SOCKS5, and Telegram/TLS diagnostics.
- Added a dedicated Home Assistant sensor for the latest tunnel error.
- Added private-key validation for file existence, readability, permissions, OpenSSH format, and passphrase requirements.
- Added validation for VPS addresses and SSH usernames.
- Drained persistent SSH stderr continuously to avoid a blocked SSH process when its pipe buffer fills.
- Reduced repeated health-check logging and avoided an unnecessary second Telegram probe on every polling cycle.
- Added Russian translations and rewrote the Russian and English documentation.
- Updated the existing config-entry display name without changing the integration domain or existing entity IDs.
- Added unit tests, CI, Hassfest validation, and Marketplace metadata.
- Kept the integration domain unchanged and reserved local SOCKS5 port 1080.
