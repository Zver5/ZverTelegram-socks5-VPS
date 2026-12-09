"""Constants for ZverTelegram SOCKS5 VPS."""

DOMAIN = "zvertelegram_socks5_vps"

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
DEFAULT_PRIVATE_KEY = "/config/ssh/vps_key"
DEFAULT_SOCKS_HOST = "127.0.0.1"
# Port 1080 is intentionally reserved for the user's existing tunnel.
DEFAULT_SOCKS_PORT = 1081
DEFAULT_SSH_PORT = 22
DEFAULT_CHECK_INTERVAL = 30

KNOWN_HOSTS_FILE = "zvertelegram_socks5_vps_known_hosts"
