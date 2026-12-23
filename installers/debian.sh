#!/usr/bin/env bash
# StackSentry — локальный установщик для Debian, Ubuntu и производных.
#
#   sudo bash installers/debian.sh            # из клона репозитория
#   sudo bash /tmp/stacksentry-debian.sh      # скачанный файл
#
# Ставит базовые пакеты (Python, venv, curl) и запускает основной install.sh
# из релизной ветки. Все аргументы передаются install.sh как есть.
set -euo pipefail

REF="${STACKSENTRY_REF:-release}"
REPO="${STACKSENTRY_REPO:-Hijackery/stacksentry}"
INSTALLER_URL="${STACKSENTRY_INSTALLER_URL:-https://raw.githubusercontent.com/${REPO}/${REF}/install.sh}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say() { printf '%s\n' "$*"; }
fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
        exec sudo bash "$0" "$@"
    fi
    fail "нужен root: запустите через sudo"
fi

[ -r /etc/os-release ] || fail "не найден /etc/os-release — это не Debian/Ubuntu"
# shellcheck disable=SC1091
. /etc/os-release
case " ${ID:-} ${ID_LIKE:-} " in
    *" debian "* | *" ubuntu "*) ;;
    *) fail "установщик для Debian/Ubuntu, а здесь ${PRETTY_NAME:-неизвестная система}. Используйте install.sh или установщик для своей ОС." ;;
esac

HAS_LOCAL=0
if [ -f "$SCRIPT_DIR/../stacksentry/app.py" ] && [ -f "$SCRIPT_DIR/../install.sh" ]; then
    HAS_LOCAL=1
fi
HAS_PYTHON=0
if command -v python3 >/dev/null 2>&1 \
    && python3 -c 'import venv, ensurepip' >/dev/null 2>&1; then
    HAS_PYTHON=1
fi

if [ "$HAS_LOCAL" -eq 1 ] && [ "$HAS_PYTHON" -eq 1 ]; then
    say "Локальная копия и Python с venv уже есть — пакеты из сети не ставлю."
else
    export DEBIAN_FRONTEND=noninteractive
    say "Обновляю список пакетов и ставлю Python, venv, curl…"
    apt-get update -qq
    apt-get install -y --no-install-recommends \
        python3 python3-venv ca-certificates curl tar gzip
fi

if [ "$HAS_LOCAL" -eq 1 ]; then
    say "Использую локальную копию install.sh из репозитория."
    exec bash "$SCRIPT_DIR/../install.sh" "$@"
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
say "Скачиваю установщик из ветки $REF…"
curl -fsSL "$INSTALLER_URL" -o "$tmp/install.sh" \
    || fail "не удалось скачать $INSTALLER_URL"
bash "$tmp/install.sh" "$@"
