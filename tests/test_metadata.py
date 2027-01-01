"""Tests for Home Assistant integration metadata and translations."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
INTEGRATION = ROOT / "custom_components" / "zvertelegram_socks5_vps"


def _key_tree(value: object) -> object:
    if isinstance(value, dict):
        return {key: _key_tree(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_key_tree(child) for child in value]
    return None


def test_english_source_matches_english_translation() -> None:
    source = json.loads((INTEGRATION / "strings.json").read_text(encoding="utf-8"))
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    assert source == english


def test_russian_translation_has_the_same_keys() -> None:
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    assert _key_tree(english) == _key_tree(russian)


def test_manifest_and_hacs_metadata_match_integration_name() -> None:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "zvertelegram_socks5_vps"
    assert manifest["name"] == hacs["name"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert manifest["issue_tracker"].endswith("/issues")
    russian_readme = (ROOT / "README.md").read_text(encoding="utf-8")
    english_readme = (ROOT / "README_EN.md").read_text(encoding="utf-8")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"**Версия:** {manifest['version']}" in russian_readme
    assert f"**Version:** {manifest['version']}" in english_readme
    assert f"## {manifest['version']}" in changelog


def test_dedicated_error_sensor_is_present_in_both_languages() -> None:
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    assert english["entity"]["sensor"]["error"]["name"] == "Connection problem"
    assert russian["entity"]["sensor"]["error"]["name"] == "Проблема подключений"
    assert english["entity"]["sensor"]["switch"]["name"] == "VPS switching"
    assert russian["entity"]["sensor"]["switch"]["name"] == "Переключение VPS"


def test_socks_port_defaults_to_1081_and_is_configurable() -> None:
    constants = (INTEGRATION / "const.py").read_text(encoding="utf-8")
    flow = (INTEGRATION / "config_flow.py").read_text(encoding="utf-8")
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    schema = flow.split("def _schema", 1)[1].split("async def _validate_input", 1)[0]
    assert "DEFAULT_SOCKS_PORT = 1081" in constants
    assert "CONF_SOCKS_PORT" in schema
    assert "default=defaults.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT)" in schema
    assert "vol.Range(min=1, max=65535)" in schema
    assert "updated[CONF_SOCKS_PORT] = socks_port" in flow
    assert 'errors[CONF_SOCKS_PORT] = "invalid_socks_port"' in flow
    assert "options.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT)" in coordinator
    assert "self.socks_port = DEFAULT_SOCKS_PORT" not in coordinator
    assert "socks_port == 1080" not in coordinator

def test_setup_forms_have_no_extra_descriptions_or_legacy_port_text() -> None:
    for filename in ("strings.json", "translations/ru.json", "translations/en.json"):
        translations = json.loads(
            (INTEGRATION / filename).read_text(encoding="utf-8")
        )
        assert "description" not in translations["config"]["step"]["user"]
        assert "description" not in translations["options"]["step"]["init"]
        assert "socks_port" in translations["config"]["step"]["user"]["data"]
        assert "socks_port" in translations["options"]["step"]["init"]["data"]
        form_text = json.dumps(
            {
                "user": translations["config"]["step"]["user"],
                "options": translations["options"]["step"]["init"],
            },
            ensure_ascii=False,
        )
        assert "1080" not in form_text


def test_local_socks_port_is_saved_and_used_by_tunnel() -> None:
    flow = (INTEGRATION / "config_flow.py").read_text(encoding="utf-8")
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    assert "updated[CONF_SOCKS_PORT] = socks_port" in flow
    assert "self.socks_port = int(options.get(CONF_SOCKS_PORT, DEFAULT_SOCKS_PORT))" in coordinator
    assert "DEFAULT_SOCKS_PORT = 1081" in (INTEGRATION / "const.py").read_text(encoding="utf-8")


def test_telegram_availability_is_only_exposed_as_localised_sensor() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    assert '"telegram_available": data.get("telegram_available"' not in sensor
    assert 'TunnelManagerSensor(coordinator, entry, "telegram")' in sensor
    assert english["entity"]["sensor"]["telegram"]["name"] == "Telegram API tunnel"
    assert russian["entity"]["sensor"]["telegram"]["name"] == "Туннель Telegram API"
    assert "telegram_available" not in english["entity"]["sensor"]["status"]["state_attributes"]
    assert "telegram_available" not in russian["entity"]["sensor"]["status"]["state_attributes"]


def test_new_installation_uses_empty_vps_list_and_default_ha_ssh_key() -> None:
    constants = (INTEGRATION / "const.py").read_text(encoding="utf-8")
    assert 'DEFAULT_SERVERS = ""' in constants
    assert 'DEFAULT_PRIVATE_KEY = "/config/ssh/vps_key"' in constants


def test_manifest_domain_matches_package_and_display_name() -> None:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    setup = (INTEGRATION / "__init__.py").read_text(encoding="utf-8")
    assert manifest["domain"] == "zvertelegram_socks5_vps"
    assert 'title="ZverTelegram SOCKS5 VPS"' in setup


def test_per_vps_sensor_name_keeps_state_translations() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert 'self._attr_name = host' in sensor
    assert 'self._attr_translation_key = None' not in sensor
    assert 'self._attr_translation_key = sensor_type' in sensor
    assert "disables localized translations for sensor states" in sensor


def test_selected_vps_sensor_uses_a_supported_server_icon() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert '"selected": "mdi:server"' in sensor


def test_all_vps_state_codes_have_russian_and_english_translations() -> None:
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    ru_states = russian["entity"]["sensor"]["server"]["state"]
    en_states = english["entity"]["sensor"]["server"]["state"]
    expected = {
        "telegram_available",
        "telegram_unreachable",
        "ssh_host_key_changed",
        "ssh_auth_failed",
        "ssh_connection_timeout",
        "ssh_connection_refused",
        "ssh_dns_failed",
        "ssh_key_invalid_format",
        "ssh_process_stopped",
    }
    assert expected <= ru_states.keys()
    assert expected <= en_states.keys()
    assert all(ru_states[key] and en_states[key] for key in expected)


def test_per_vps_sensor_identity_is_stable_when_server_order_changes() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert "hashlib.sha256(normalize_host_identity(host).encode(\"utf-8\"))" in sensor
    assert "_server_unique_id(entry.entry_id, coordinator.servers[index])" in sensor
    assert "registered.original_name" in sensor
    assert "new_unique_id=stable_unique_id" in sensor
    assert "legacy_suffix.isdecimal()" in sensor
    assert "legacy_stable_id" in sensor


def test_per_vps_sensor_uses_ip_as_its_display_name() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert 'self._attr_has_entity_name = sensor_type != "server"' in sensor
    assert 'self._attr_name = host' in sensor


def test_vps_selector_and_safe_manual_controls_are_present() -> None:
    setup = (INTEGRATION / "__init__.py").read_text(encoding="utf-8")
    buttons = (INTEGRATION / "button.py").read_text(encoding="utf-8")
    selector = (INTEGRATION / "select.py").read_text(encoding="utf-8")
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    assert "Platform.BUTTON" in setup and "Platform.SELECT" in setup
    assert "async_restart_tunnel" in buttons
    assert "async_confirm_host_key" in buttons and "has_pending_host_key" in buttons
    assert "async_switch_to" in selector and "async_return_primary" in selector
    assert "AUTO_OPTION" in selector and "coordinator.servers" in selector
    assert "async with self._operation_lock" in coordinator


def test_notifications_are_rate_limited_and_exposed_as_ha_events() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    notifications = (INTEGRATION / "notifications.py").read_text(encoding="utf-8")
    assert "threshold_seconds=600" in coordinator
    assert 'f"{DOMAIN}_notification"' in coordinator
    assert "persistent_notification.async_create" in coordinator
    assert "persistent_notification.async_dismiss" in coordinator
    assert "self._outage_tracker.update" in coordinator
    assert "600.0" in notifications


def test_health_timing_fields_are_exposed() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert '"telegram_probe_duration_ms"' in coordinator
    assert '"check_duration_ms"' in coordinator
    assert '"telegram_probe_duration_ms"' in sensor


def test_outage_notification_is_dismissed_using_the_same_identifier() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    assert 'f"outage_{self.entry.entry_id}"' in coordinator
    assert 'f"{DOMAIN}_{notification_id}"' in coordinator
    assert 'f"{DOMAIN}_outage_{self.entry.entry_id}"' in coordinator


def test_manual_vps_preference_lifetime_is_documented() -> None:
    russian = (ROOT / "README.md").read_text(encoding="utf-8")
    english = (ROOT / "README_EN.md").read_text(encoding="utf-8")
    assert "Ручное предпочтение сохраняется между перезапусками Home Assistant" in russian
    assert "The manual preference is persisted across Home Assistant restarts" in english


def test_stale_outage_notification_is_cleared_when_tunnel_is_healthy() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    assert "if telegram_available:" in coordinator
    assert "persistent_notification.async_dismiss(self.hass, outage_id)" in coordinator


def test_every_configured_vps_is_available_in_the_selector() -> None:
    selector = (INTEGRATION / "select.py").read_text(encoding="utf-8")
    assert "options" in selector
    assert "host for host in self.coordinator.servers" in selector
    assert "if not self.coordinator.is_in_maintenance(host)" in selector
    assert "async_switch_to(option)" in selector
    assert "async_return_primary()" in selector


def test_telegram_sensor_has_a_home_assistant_icon_translation() -> None:
    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))
    assert icons["entity"]["sensor"]["telegram"]["default"] == "mdi:send-circle"
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert 'if sensor_type != "telegram"' in sensor



def test_vps_labels_and_controls_are_localised_with_dynamic_hosts() -> None:
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    assert english["entity"]["sensor"]["server_primary"]["name"] == "{host}"
    assert russian["entity"]["sensor"]["server_primary"]["name"] == "{host}"
    assert english["entity"]["sensor"]["server_backup"]["name"] == "{host}"
    assert russian["entity"]["sensor"]["server_backup"]["name"] == "{host}"
    assert english["entity"]["button"]["restart_tunnel"]["name"] == "Restart the SOCKS5 tunnel"
    assert russian["entity"]["button"]["restart_tunnel"]["name"] == "Перезапустить SOCKS5-туннель"
    assert "confirm_host_key" in english["entity"]["button"]
    assert "confirm_host_key" in russian["entity"]["button"]
    assert english["entity"]["select"]["vps_selection"]["name"] == "VPS selection"
    assert russian["entity"]["select"]["vps_selection"]["name"] == "Выбор VPS"


def test_host_key_confirmation_is_explicit_and_scoped_to_integration_file() -> None:
    buttons = (INTEGRATION / "button.py").read_text(encoding="utf-8")
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    assert '"confirm_host_key"' in buttons
    assert "self.coordinator.has_pending_host_key(self.host)" in buttons
    assert "async_confirm_host_key(self.host)" in buttons
    assert "replace_host_keys" in coordinator
    assert "scan_host_keys" in coordinator
    assert "self.known_hosts" in coordinator
    assert "/data/.ssh/known_hosts" not in coordinator
    assert "StrictHostKeyChecking=yes" in coordinator
    host_keys = (INTEGRATION / "host_keys.py").read_text(encoding="utf-8")
    assert "is_host_key_unknown_error" in host_keys
    assert "is_host_key_verification_error" in host_keys

def test_sensor_attributes_do_not_expose_raw_ssh_stderr() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert "safe_server_diagnostic" in sensor
    assert 'data.get("last_error_detail")' not in sensor
    assert 'data.get("technical_detail")' not in sensor
    assert '"current_host": diagnostic.get("current_host")' not in sensor


def test_brand_icon_is_present() -> None:
    # Home Assistant uses icon.png for both themes when no dark override exists.
    assert (INTEGRATION / "brand" / "icon.png").is_file()



def test_manual_vps_selection_is_persisted_and_selector_reads_coordinator_preference() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    selector = (INTEGRATION / "select.py").read_text(encoding="utf-8")
    setup = (INTEGRATION / "__init__.py").read_text(encoding="utf-8")
    assert "_preferences_store = Store(" in coordinator
    assert "async_load_preferences()" in setup
    assert "await self._async_save_preferences()" in coordinator
    assert "preferred = self.coordinator.manual_server" in selector


def test_host_key_confirmation_button_is_created_only_for_pending_host() -> None:
    buttons = (INTEGRATION / "button.py").read_text(encoding="utf-8")
    assert "if pending and existing is None" in buttons
    assert "existing.async_remove(force_remove=True)" in buttons
    assert "async_add_entities([entity])" in buttons


def test_all_vps_sensors_remain_on_one_integration_device() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert 'identifiers={(DOMAIN, entry.entry_id)}' in sensor
    assert 'identifiers={(DOMAIN, f"{entry.entry_id}_vps_{host}")}' not in sensor
    assert 'self._attr_name = host' in sensor


def test_diagnostic_reports_include_retry_and_per_vps_error_context() -> None:
    button = (INTEGRATION / "button.py").read_text(encoding="utf-8")
    diagnostics = (INTEGRATION / "diagnostics.py").read_text(encoding="utf-8")
    assert '"error_code": item.get("error_code")' in button
    assert '"priority": item.get("priority")' in button
    assert '"telegram_probe_duration_ms": item.get(' in button
    assert '"start_failures": item.get("start_failures")' in diagnostics
    assert '"start_retry_in_seconds": item.get("start_retry_in_seconds")' in diagnostics


def test_restart_action_reports_success_or_failure() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    buttons = (INTEGRATION / "button.py").read_text(encoding="utf-8")
    assert '"tunnel_restarted"' in coordinator
    assert '"tunnel_restart_failed"' in coordinator
    assert '"result": self._last_result' in buttons


def test_vps_sensors_use_ip_names_without_splitting_the_device() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert 'self._attr_name = host' in sensor
    assert 'identifiers={(DOMAIN, entry.entry_id)}' in sensor



def test_switch_sensor_exposes_last_successful_switch_history() -> None:
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    assert '"last_switch": data.get("last_switch")' in sensor
    assert '"switch_count": data.get("switch_count", 0)' in sensor
    assert '"failover_count": data.get("failover_count", 0)' in sensor
    switch_translation = russian["entity"]["sensor"]["switch"]
    assert switch_translation["state"]["idle"] == "Ожидание"
    assert "last_switch" in switch_translation["state_attributes"]
    assert "switch_count" in switch_translation["state_attributes"]
    assert "failover_count" in switch_translation["state_attributes"]


def test_selected_active_and_switching_states_are_exposed_separately() -> None:
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    assert '"selected_server": self._manual_server' in coordinator
    assert '"switch_state": self._switch_state' in coordinator
    assert 'self._set_switch_state("checking", host)' in coordinator
    assert 'self._set_switch_state("connecting", host)' in coordinator
    assert 'self._set_switch_state("restoring", previous_host' in coordinator
    assert 'self._set_switch_state("error", host, detail)' in coordinator
    assert 'TunnelManagerSensor(coordinator, entry, "selected")' in sensor
    assert 'TunnelManagerSensor(coordinator, entry, "switch")' in sensor



def test_manual_vps_diagnostics_sensor_is_registered_and_localised() -> None:
    setup = (INTEGRATION / "__init__.py").read_text(encoding="utf-8")
    sensor = (INTEGRATION / "sensor.py").read_text(encoding="utf-8")
    coordinator = (INTEGRATION / "coordinator.py").read_text(encoding="utf-8")
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    russian = json.loads(
        (INTEGRATION / "translations" / "ru.json").read_text(encoding="utf-8")
    )
    assert "Platform.SENSOR" in setup
    assert 'TunnelManagerSensor(coordinator, entry, "diagnostics")' in sensor
    assert 'data.get("diagnostics", {}).get("state", "idle")' in sensor
    assert '"diagnostics": dict(self._manual_diagnostics)' in coordinator
    assert english["entity"]["sensor"]["diagnostics"]["state"]["running"] == "Running"
    assert russian["entity"]["sensor"]["diagnostics"]["name"] == "Диагностика VPS"
    assert set(english["entity"]["sensor"]["diagnostics"]["state"]) == set(
        russian["entity"]["sensor"]["diagnostics"]["state"]
    )


def test_diagnostics_expose_safe_rolling_quality_and_incident_history() -> None:
    diagnostics = (INTEGRATION / "diagnostics.py").read_text(encoding="utf-8")
    assert '"quality_score": item.get("quality_score")' in diagnostics
    assert '"median_latency_ms": item.get("median_latency_ms")' in diagnostics
    assert '"recent_events": safe_events' in diagnostics
    assert '"recent_incidents": safe_incidents' in diagnostics
    assert '"open_incident_count"' in diagnostics
    assert "server_positions" in diagnostics
    assert "host_key requires independent verification" not in diagnostics
    assert "no key was trusted automatically" in diagnostics
