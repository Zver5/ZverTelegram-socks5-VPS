"""Constants for HA Tunnel Manager Telegram."""

DOMAIN = "ha_tunnel_manager_telegram"

CONF_SERVERS = "servers"
CONF_USERNAME = "username"
CONF_PRIVATE_KEY = "private_key"
CONF_SOCKS_HOST = "socks_host"
CONF_SOCKS_PORT = "socks_port"
CONF_SSH_PORT = "ssh_port"
CONF_CHECK_INTERVAL = "check_interval"
CONF_MANUAL_SERVER = "manual_server"

DEFAULT_SERVERS = ""
DEFAULT_USERNAME = "root"
DEFAULT_PRIVATE_KEY = ""
DEFAULT_SOCKS_HOST = "127.0.0.1"
# Port 1080 is intentionally reserved for the user's existing tunnel.
DEFAULT_SOCKS_PORT = 1081
DEFAULT_SSH_PORT = 22
DEFAULT_CHECK_INTERVAL = 30

KNOWN_HOSTS_FILE = "ha_tunnel_manager_telegram_known_hosts"
