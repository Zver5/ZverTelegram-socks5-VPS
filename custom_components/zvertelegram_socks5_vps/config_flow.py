"""Config flow for ZverTelegram SOCKS5 VPS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_CHECK_INTERVAL,
    CONF_PRIVATE_KEY,
    CONF_SERVERS,
    CONF_SOCKS_HOST,
    CONF_SOCKS_PORT,
    CONF_SSH_PORT,
    CONF_USERNAME,
    DEFAULT_CHECK_INTERVAL,
    DEFAULT_PRIVATE_KEY,
    DEFAULT_SERVERS,
    DEFAULT_SOCKS_HOST,
    DEFAULT_SOCKS_PORT,
    DEFAULT_SSH_PORT,
    DEFAULT_USERNAME,
    DOMAIN,
)
from .diagnostics import (
    validate_private_key_file,
    validate_server_address,
    validate_ssh_username,
)


def _schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the initial and options forms from the same field schema."""
    defaults = defaults or {}
    servers_default = defaults.get(CONF_SERVERS, DEFAULT_SERVERS)
    if isinstance(servers_default, (list, tuple)):
        servers_default = "\n".join(str(item) for item in servers_default)

    return vol.Schema(
        {
            vol.Required(
                CONF_SERVERS,
                default=servers_default,
            ): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
            vol.Required(
                CONF_USERNAME,
                default=defaults.get(CONF_USERNAME, DEFAULT_USERNAME),
            ): str,
            vol.Required(
                CONF_PRIVATE_KEY,
                default=defaults.get(CONF_PRIVATE_KEY, DEFAULT_PRIVATE_KEY),
            ): str,
            vol.Required(
                CONF_SOCKS_HOST,
                default=defaults.get(CONF_SOCKS_HOST, DEFAULT_SOCKS_HOST),
            ): str,
            vol.Required(
                CONF_SOCKS_PORT,
                default=defaults.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required(
                CONF_SSH_PORT,
                default=defaults.get(CONF_SSH_PORT, DEFAULT_SSH_PORT),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required(
                CONF_CHECK_INTERVAL,
                default=defaults.get(CONF_CHECK_INTERVAL, DEFAULT_CHECK_INTERVAL),
            ): vol.All(vol.Coerce(int), vol.Range(min=15, max=300)),
        }
    )


async def _validate_input(
    hass: Any, user_input: dict[str, Any]
) -> tuple[dict[str, str], dict[str, Any]]:
    """Validate values before saving them; never perform network probes here."""
    errors: dict[str, str] = {}
    updated = dict(user_input)
    try:
        socks_port = int(user_input.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT))
        if not 1 <= socks_port <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        errors[CONF_SOCKS_PORT] = "invalid_socks_port"
    else:
        updated[CONF_SOCKS_PORT] = socks_port

    raw_servers = str(user_input.get(CONF_SERVERS, ""))
    servers = [line.strip() for line in raw_servers.splitlines() if line.strip()]
    comparison_hosts = [
        host[1:-1] if host.startswith("[") and host.endswith("]") else host
        for host in servers
    ]
    normalized_hosts = [host.rstrip(".").casefold() for host in comparison_hosts]
    if not servers:
        errors[CONF_SERVERS] = "no_servers"
    elif len(set(normalized_hosts)) != len(normalized_hosts):
        errors[CONF_SERVERS] = "duplicate_servers"
    elif any(not validate_server_address(host) for host in servers):
        errors[CONF_SERVERS] = "invalid_server_address"

    username = str(user_input.get(CONF_USERNAME, "")).strip()
    if not username or not validate_ssh_username(username):
        errors[CONF_USERNAME] = "invalid_username"
    else:
        updated[CONF_USERNAME] = username

    socks_host = str(user_input.get(CONF_SOCKS_HOST, "")).strip()
    if socks_host != "127.0.0.1":
        errors[CONF_SOCKS_HOST] = "invalid_socks_host"
    else:
        updated[CONF_SOCKS_HOST] = socks_host

    raw_key = str(user_input.get(CONF_PRIVATE_KEY, "")).strip()
    normalized_key = str(Path(raw_key).expanduser()) if raw_key else raw_key
    key_error = await hass.async_add_executor_job(
        validate_private_key_file, normalized_key
    )
    if key_error:
        errors[CONF_PRIVATE_KEY] = key_error
    else:
        updated[CONF_PRIVATE_KEY] = normalized_key

    if not errors:
        # Strip optional IPv6 brackets; OpenSSH expects the literal address.
        updated[CONF_SERVERS] = [
            host[1:-1] if host.startswith("[") and host.endswith("]") else host
            for host in servers
        ]

    return errors, updated


class TunnelManagerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for the integration."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Configure VPS targets and the local SOCKS endpoint."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors, updated = await _validate_input(self.hass, user_input)
            if not errors:
                await self.async_set_unique_id("zvertelegram_socks5_vps")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="ZverTelegram SOCKS5 VPS",
                    data=updated,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_schema(user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow; Home Assistant injects config_entry."""
        return TunnelManagerOptionsFlow()


class TunnelManagerOptionsFlow(config_entries.OptionsFlow):
    """Handle integration options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        if user_input is not None:
            errors, updated = await _validate_input(self.hass, user_input)
            if errors:
                return self.async_show_form(
                    step_id="init",
                    data_schema=_schema(user_input),
                    errors=errors,
                )
            return self.async_create_entry(title="", data=updated)

        current = {**self.config_entry.data, **self.config_entry.options}
        current_servers = current.get(CONF_SERVERS, [])
        if isinstance(current_servers, (list, tuple)):
            current[CONF_SERVERS] = "\n".join(current_servers)
        else:
            current[CONF_SERVERS] = str(current_servers)
        current.setdefault(CONF_CHECK_INTERVAL, DEFAULT_CHECK_INTERVAL)
        return self.async_show_form(step_id="init", data_schema=_schema(current))
