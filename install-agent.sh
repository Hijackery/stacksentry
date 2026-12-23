#!/usr/bin/env bash
# Установка лёгкого агента StackSentry на удалённый сервер.
# Запуск: sudo bash install-agent.sh --central https://panel.example.com --token TOKEN --node vps2
set -euo pipefail

REPO_OWNER="${REPO_OWNER:-Hijackery}"
REPO_NAME="${REPO_NAME:-stacksentry}"
REPO_REF="${REPO_REF:-release}"
PREFIX="${PREFIX:-/opt/stacksentry-agent}"
ENV_FILE="${ENV_FILE:-/etc/stacksentry-agent.env}"
SERVICE_USER="${SERVICE_USER:-stacksentry-agent}"
SERVICE_NAME="${SERVICE_NAME:-stacksentry-agent}"
CENTRAL_URL="${AGENT_CENTRAL_URL:-}"
TOKEN="${AGENT_TOKEN:-}"
NODE="${AGENT_NODE_NAME:-$(hostname 2>/dev/null || echo agent)}"
INTERVAL="${AGENT_INTERVAL:-60}"
SERVICES="${AGENT_SERVICES:-x-ui,fail2ban}"
DISK_PATH="${AGENT_DISK_PATH:-/}"
VERIFY_TLS="${AGENT_VERIFY_TLS:-true}"
CA_BUNDLE="${AGENT_CA_BUNDLE:-}"

usage() {
    cat <<'EOF'
Установка лёгкого агента StackSentry.

Использование:
  sudo bash install-agent.sh --central URL --token TOKEN [опции]

Обязательные параметры:
  --central URL       адрес центрального StackSentry (https://...)
  --token TOKEN       токен узла из AGENT_TOKENS центрального сервера
                      (можно задать переменной окружения AGENT_TOKEN)

Опции:
  --node NAME         имя узла на центральном сервере (по умолчанию hostname)
  --interval SEC      как часто отправлять снимок, секунд (минимум 15)
  --services LIST     службы через запятую (по умолчанию x-ui,fail2ban)
  --disk-path PATH    каталог для проверки диска (по умолчанию /)
  --ca-bundle FILE    свой CA-сертификат (PEM) для проверки центра
  --no-verify-tls     не проверять TLS (только для localhost)
  --prefix DIR        каталог установки (по умолчанию /opt/stacksentry-agent)
  --env-file FILE     файл настроек (по умолчанию /etc/stacksentry-agent.env)
  --ref REF           ветка или тег репозитория (по умолчанию release)
  -h, --help          эта справка

Пример:
  sudo bash install-agent.sh --central https://panel.example.com \
    --token 'длинный-случайный-токен' --node vps2
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --central) CENTRAL_URL="${2:?--central требует URL}"; shift 2 ;;
        --token) TOKEN="${2:?--token требует токен}"; shift 2 ;;
        --node) NODE="${2:?--node требует имя}"; shift 2 ;;
        --interval) INTERVAL="${2:?--interval требует число}"; shift 2 ;;
        --services) SERVICES="${2:?--services требует список}"; shift 2 ;;
        --disk-path) DISK_PATH="${2:?--disk-path требует путь}"; shift 2 ;;
        --ca-bundle) CA_BUNDLE="${2:?--ca-bundle требует путь}"; shift 2 ;;
        --no-verify-tls) VERIFY_TLS="false"; shift ;;
        --prefix) PREFIX="${2:?--prefix требует каталог}"; shift 2 ;;
        --env-file) ENV_FILE="${2:?--env-file требует путь}"; shift 2 ;;
        --ref) REPO_REF="${2:?--ref требует ветку или тег}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *)
            printf 'Неизвестная опция: %s (см. --help)\n' "$1" >&2
            exit 2
            ;;
    esac
done

[ "$(id -u)" -eq 0 ] || {
    echo "Нужен root: sudo bash install-agent.sh ..." >&2
    exit 1
}
[ -n "$CENTRAL_URL" ] || {
    echo "Не задан --central URL (см. --help)" >&2
    exit 2
}
[ -n "$TOKEN" ] || {
    echo "Не задан --token TOKEN или AGENT_TOKEN (см. --help)" >&2
    exit 2
}
case "$CENTRAL_URL" in
    https://*) ;;
    http://localhost*|http://127.0.0.1*) ;;
    *)
        echo "--central должен начинаться с https:// (http только для localhost)" >&2
        exit 2
        ;;
esac
command -v python3 >/dev/null 2>&1 || {
    echo "Нужен python3 (пакет python3)" >&2
    exit 1
}
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || {
    echo "Нужен Python 3.10 или новее" >&2
    exit 1
}
command -v curl >/dev/null 2>&1 || {
    echo "Нужен curl" >&2
    exit 1
}
command -v tar >/dev/null 2>&1 || {
    echo "Нужен tar" >&2
    exit 1
}

TMP="$(mktemp -d)"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT
TARBALL_URL="${TARBALL_URL:-https://codeload.github.com/${REPO_OWNER}/${REPO_NAME}/tar.gz/refs/heads/${REPO_REF}}"
echo "Скачиваю код: $TARBALL_URL"
curl -fsSL "$TARBALL_URL" -o "$TMP/repo.tar.gz"
mkdir -p "$PREFIX"
tar -xzf "$TMP/repo.tar.gz" -C "$PREFIX" --strip-components=1

if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    if command -v useradd >/dev/null 2>&1; then
        useradd --system --no-create-home --home-dir "$PREFIX" \
            --shell /usr/sbin/nologin "$SERVICE_USER"
    elif command -v adduser >/dev/null 2>&1; then
        adduser -S -D -H -h "$PREFIX" -s /sbin/nologin "$SERVICE_USER"
    else
        echo "Не удалось создать пользователя $SERVICE_USER: нет useradd/adduser" >&2
        exit 1
    fi
fi

echo "Ставлю зависимости в $PREFIX/.venv (нужен пакет python3-venv)"
python3 -m venv "$PREFIX/.venv" || {
    echo "Не удалось создать venv: установите пакет python3-venv" >&2
    exit 1
}
"$PREFIX/.venv/bin/pip" install -q --upgrade pip
"$PREFIX/.venv/bin/pip" install -q -r "$PREFIX/requirements.txt"

umask 027
{
    printf 'AGENT_CENTRAL_URL=%s\n' "$CENTRAL_URL"
    printf 'AGENT_TOKEN=%s\n' "$TOKEN"
    printf 'AGENT_NODE_NAME=%s\n' "$NODE"
    printf 'AGENT_INTERVAL=%s\n' "$INTERVAL"
    printf 'AGENT_SERVICES=%s\n' "$SERVICES"
    printf 'AGENT_DISK_PATH=%s\n' "$DISK_PATH"
    printf 'AGENT_VERIFY_TLS=%s\n' "$VERIFY_TLS"
    printf 'AGENT_CA_BUNDLE=%s\n' "$CA_BUNDLE"
} > "$ENV_FILE"
chown root:"$SERVICE_USER" "$ENV_FILE" 2>/dev/null || true
chmod 640 "$ENV_FILE"

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=StackSentry agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$PREFIX
EnvironmentFile=$ENV_FILE
ExecStart=$PREFIX/.venv/bin/python -m stacksentry.agent
Restart=always
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now "$SERVICE_NAME"
    sleep 2
    if systemctl is-active --quiet "$SERVICE_NAME"; then
        echo "Готово: служба $SERVICE_NAME запущена."
    else
        echo "Служба $SERVICE_NAME не запустилась. Журнал:" >&2
        echo "  journalctl -u $SERVICE_NAME -n 50" >&2
        exit 1
    fi
else
    echo "systemd не найден. Добавьте запуск в cron, например:"
    echo "  * * * * * $PREFIX/.venv/bin/python -m stacksentry.agent --once"
fi

echo "Проверка настроек: $PREFIX/.venv/bin/python -m stacksentry.agent --print-config"
