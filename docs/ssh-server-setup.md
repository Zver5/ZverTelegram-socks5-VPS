# SSH server hardening / Защита SSH на VPS

This guide creates a dedicated account for the Home Assistant SOCKS5 tunnel. It has no interactive shell, no sudo rights, and can forward TCP only to `api.telegram.org:443`.

Эта инструкция создаёт отдельную учётную запись для SOCKS5-туннеля Home Assistant. У неё нет интерактивной оболочки и sudo; TCP-forwarding разрешён только к `api.telegram.org:443`.

## Русский

### 1. Создай ключ на Home Assistant

Выполняй на хосте Home Assistant, где доступен каталог `/config`. Если ключ уже существует, не перезаписывай его.

```bash
mkdir -p /config/ssh
ssh-keygen -t ed25519 -a 64 -N "" -f /config/ssh/vps_key -C "ha-telegram-socks"
chmod 600 /config/ssh/vps_key
```

Передай файл `/config/ssh/vps_key.pub` на VPS через доверенный канал. На VPS он далее обозначен как `/tmp/ha-vps-key.pub`.

### 2. Создай отдельного пользователя на VPS

Команды рассчитаны на Debian/Ubuntu. Выполняй от root или через sudo. Создай учётную запись один раз:

```bash
sudo useradd --system --user-group --create-home \
  --home-dir /var/lib/telegram-socks \
  --shell /usr/sbin/nologin telegram-socks

# useradd locks a new account's password by default. Give it an unknown,
# random password so sshd can accept public-key authentication on systems
# that reject locked accounts. SSH password authentication stays disabled below.
sudo sh -c 'printf "telegram-socks:%s\\n" "$(openssl rand -base64 48)" | chpasswd'

sudo install -d -o telegram-socks -g telegram-socks -m 700 \
  /var/lib/telegram-socks/.ssh

sudo touch /var/lib/telegram-socks/.ssh/authorized_keys
sudo chown telegram-socks:telegram-socks \
  /var/lib/telegram-socks/.ssh/authorized_keys
sudo chmod 600 /var/lib/telegram-socks/.ssh/authorized_keys
```

Добавь публичный ключ с ограничениями. Команда не заменяет существующие ключи в файле:

```bash
sed 's/^/restrict,port-forwarding,permitopen="api.telegram.org:443" /' \
  /tmp/ha-vps-key.pub | \
  sudo tee -a /var/lib/telegram-socks/.ssh/authorized_keys >/dev/null
```

Опции ключа означают:
- `restrict` отключает PTY, agent/X11 forwarding и пользовательский SSH rc;
- `port-forwarding` повторно разрешает TCP forwarding, необходимый для SOCKS5;
- `permitopen` ограничивает назначения только `api.telegram.org:443`.

### 3. Ограничь SSH для этой учётной записи

Добавь блок в конец `/etc/ssh/sshd_config`:

```text
Match User telegram-socks
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding local
    AllowStreamLocalForwarding no
    PermitOpen api.telegram.org:443
    PermitTTY no
    X11Forwarding no
    AllowAgentForwarding no
    PermitTunnel no
    GatewayPorts no
```

Проверь конфигурацию до перезагрузки SSH:

```bash
sudo sshd -t
sudo sshd -T -C user=telegram-socks,host="$(hostname)",addr=127.0.0.1 | \
  grep -E '^(authenticationmethods|passwordauthentication|kbdinteractiveauthentication|allowtcpforwarding|allowstreamlocalforwarding|permitopen|permittty|x11forwarding|allowagentforwarding|permittunnel|gatewayports) '
```

В выводе должны быть видны `allowtcpforwarding local`, `permitopen api.telegram.org:443`, отключённые пароли и forwarding, который не нужен интеграции. Затем перезагрузи конфигурацию:

```bash
sudo systemctl reload ssh
```

На системах, где служба называется `sshd`, используй `sudo systemctl reload sshd`.

Не добавляй этому пользователю sudo, не включай парольную аутентификацию и не меняй shell на `/bin/bash`. `/usr/sbin/nologin` не мешает работе интеграции: SSH запускается с `-N` и использует только forwarding, не запрашивая удалённую команду или shell.

### 4. Настрой интеграцию

Для новых установок имя пользователя по умолчанию — `telegram-socks`. Для уже настроенной интеграции измени поле **SSH username** в параметрах на `telegram-socks` после установки ключа и проверки конфигурации VPS.

Ограничение `PermitOpen` сравнивает имя назначения буквально. Клиент должен передавать доменное имя через SOCKS5, а не разрешать его локально и передавать IP-адрес. Если приложение поддерживает, используй `socks5h://127.0.0.1:1081`. При подключении к IP-адресу или другому домену сервер отклонит forwarding — это ожидаемая защита.

После успешной проверки туннеля можно удалить старый ключ root-доступа, если он больше нигде не используется. Не удаляй его до проверки нового подключения.

## English

### 1. Generate a key on the Home Assistant host

Run this where the `/config` directory is available. Do not overwrite an existing key:

```bash
mkdir -p /config/ssh
ssh-keygen -t ed25519 -a 64 -N "" -f /config/ssh/vps_key -C "ha-telegram-socks"
chmod 600 /config/ssh/vps_key
```

Transfer `/config/ssh/vps_key.pub` to the VPS through a trusted channel. The commands below assume it is available as `/tmp/ha-vps-key.pub`.

### 2. Create a dedicated VPS account

The commands below target Debian/Ubuntu. Run them as root or through sudo. Create the account once:

```bash
sudo useradd --system --user-group --create-home \
  --home-dir /var/lib/telegram-socks \
  --shell /usr/sbin/nologin telegram-socks

# useradd locks a new account's password by default. Set an unknown random
# password so sshd can accept public-key authentication on systems that reject
# locked accounts. SSH password authentication remains disabled below.
sudo sh -c 'printf "telegram-socks:%s\\n" "$(openssl rand -base64 48)" | chpasswd'

sudo install -d -o telegram-socks -g telegram-socks -m 700 \
  /var/lib/telegram-socks/.ssh

sudo touch /var/lib/telegram-socks/.ssh/authorized_keys
sudo chown telegram-socks:telegram-socks \
  /var/lib/telegram-socks/.ssh/authorized_keys
sudo chmod 600 /var/lib/telegram-socks/.ssh/authorized_keys
```

Append the public key with per-key restrictions. This does not overwrite existing authorized keys:

```bash
sed 's/^/restrict,port-forwarding,permitopen="api.telegram.org:443" /' \
  /tmp/ha-vps-key.pub | \
  sudo tee -a /var/lib/telegram-socks/.ssh/authorized_keys >/dev/null
```

The key options mean:
- `restrict` disables PTY, agent/X11 forwarding, and the user's SSH rc;
- `port-forwarding` re-enables the TCP forwarding required by SOCKS5;
- `permitopen` limits destinations to `api.telegram.org:443`.

### 3. Restrict SSH for this account

Append this block to the end of `/etc/ssh/sshd_config`:

```text
Match User telegram-socks
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding local
    AllowStreamLocalForwarding no
    PermitOpen api.telegram.org:443
    PermitTTY no
    X11Forwarding no
    AllowAgentForwarding no
    PermitTunnel no
    GatewayPorts no
```

Validate before reloading SSH:

```bash
sudo sshd -t
sudo sshd -T -C user=telegram-socks,host="$(hostname)",addr=127.0.0.1 | \
  grep -E '^(authenticationmethods|passwordauthentication|kbdinteractiveauthentication|allowtcpforwarding|allowstreamlocalforwarding|permitopen|permittty|x11forwarding|allowagentforwarding|permittunnel|gatewayports) '
```

The effective configuration should show `allowtcpforwarding local`, `permitopen api.telegram.org:443`, password authentication disabled, and unrelated forwarding features disabled. Then reload SSH:

```bash
sudo systemctl reload ssh
```

On systems where the service is named `sshd`, use `sudo systemctl reload sshd`.

Do not grant this account sudo, enable password authentication, or change its shell to `/bin/bash`. The `/usr/sbin/nologin` shell does not prevent this integration from working: it starts SSH with `-N` and requests forwarding only, not a remote command or interactive shell.

### 4. Configure the integration

New installations default to the `telegram-socks` username. For an existing installation, change **SSH username** in the integration options after installing the key and validating the VPS configuration.

`PermitOpen` compares the requested destination name literally. The SOCKS5 client must send the hostname through the proxy instead of resolving it locally and sending an IP address. If supported by the client, use `socks5h://127.0.0.1:1081`. Connections to an IP address or another hostname will be rejected by the VPS; this is intentional.

After the new tunnel works, you may remove the old root key if it is no longer used elsewhere. Do not remove it before verifying the new account.
