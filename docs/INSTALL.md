# Установка StackSentry

Подробная инструкция по установке. Короткая версия и обзор проекта —
в [README](../README.md). Совместимость с ОС и панелями — в
[COMPATIBILITY.md](COMPATIBILITY.md).

## Что понадобится

- сервер с Linux (VPS или выделенная машина) и root/sudo;
- Python 3.10+ (установщик поставит его сам, если пакетного менеджера есть);
- токен Telegram-бота от [@BotFather](https://t.me/BotFather);
- ваш numeric Telegram ID (например, [@userinfobot](https://t.me/userinfobot));
- по желанию — доступ к панели: токен (3X-UI, Remnawave, S-UI, Hiddify),
  логин и пароль (Marzban, Marzneshin, PasarGuard) или секретный путь
  (Outline).

> StackSentry — серверный продукт для Linux. Windows и macOS как сервер не
> поддерживаются: бот использует systemd/OpenRC/SysVinit и пакетные
> менеджеры Linux. Mini App и веб-терминал открываются в любом браузере,
> в том числе на телефоне.

## Какая ветка ставится

| Ветка | Назначение |
|---|---|
| `release` | Стабильная версия. Её ставят пользователи и из неё приходят обновления. Обновляется автоматически после зелёного CI в `main`. |
| `main` | Разработка. Новые изменения сначала попадают сюда, затем в `release`. |

Все команды ниже по умолчанию используют `release`. Другую ветку можно
выбрать флагом `--ref` или переменной `REPO_REF`.

## Быстрая установка

Одна команда на любом поддерживаемом Linux:

```bash
bash <(curl -Ls https://raw.githubusercontent.com/Hijackery/stacksentry/release/install.sh)
```

Или через пайп (так можно с `sudo`):

```bash
curl -fsSL https://raw.githubusercontent.com/Hijackery/stacksentry/release/install.sh | sudo bash
```

> Не добавляйте `sudo` к форме `bash <(curl …)`: sudo закрывает файловый
> дескриптор process substitution. Либо запускайте `bash <(…)` уже от root,
> либо используйте пайп `curl … | sudo bash`.

Если не хочется запускать скачанный скрипт сразу:

```bash
curl -fsSLo /tmp/stacksentry-install.sh \
  https://raw.githubusercontent.com/Hijackery/stacksentry/release/install.sh
sudo bash /tmp/stacksentry-install.sh
```

## Локальные установщики по ОС

Установщики лежат в каталоге [`installers/`](../installers). Каждый скрипт
проверяет дистрибутив, ставит базовые пакеты (Python, venv, curl, tar) и
запускает основной `install.sh`. Аргументы передаются ему как есть.

| ОС | Файл | Команда |
|---|---|---|
| Debian и производные | `installers/debian.sh` | `sudo bash installers/debian.sh` |
| Ubuntu и производные | `installers/ubuntu.sh` | `sudo bash installers/ubuntu.sh` |
| Fedora, RHEL, Rocky, AlmaLinux | `installers/fedora.sh` | `sudo bash installers/fedora.sh` |
| Arch Linux, Manjaro | `installers/arch.sh` | `sudo bash installers/arch.sh` |
| Alpine Linux | `installers/alpine.sh` | `sudo bash installers/alpine.sh` |
| openSUSE, SLES | `installers/opensuse.sh` | `sudo bash installers/opensuse.sh` |
| Void Linux | `installers/void.sh` | `sudo bash installers/void.sh` |
| Gentoo | `installers/gentoo.sh` | `sudo bash installers/gentoo.sh` |
| Solus | `installers/solus.sh` | `sudo bash installers/solus.sh` |

Из клона репозитория:

```bash
git clone https://github.com/Hijackery/stacksentry.git
cd stacksentry
sudo bash installers/debian.sh        # подставьте файл своей ОС
```

Без клонирования — скачайте нужный файл и запустите:

```bash
curl -fsSLo /tmp/stacksentry-debian.sh \
  https://raw.githubusercontent.com/Hijackery/stacksentry/release/installers/debian.sh
sudo bash /tmp/stacksentry-debian.sh
```

Переменные установщиков:

| Переменная | По умолчанию | Что задаёт |
|---|---|---|
| `STACKSENTRY_REF` | `release` | Ветка или тег, откуда скачивается `install.sh` |
| `STACKSENTRY_REPO` | `Hijackery/stacksentry` | Репозиторий `owner/name` |
| `STACKSENTRY_INSTALLER_URL` | адрес `install.sh` в ветке | Прямой URL основного установщика |

Все остальные дистрибутивы ставятся универсальным `install.sh`: он сам
определяет пакетный менеджер и менеджер служб.

## Офлайн-установка из GitHub Releases

Если серверу нельзя (или не хочется) скачивать пакеты Python из интернета,
возьмите готовый офлайн-архив со страницы
[GitHub Releases](https://github.com/Hijackery/stacksentry/releases).
Тег релиза — `v<версия>`. В архиве есть код, установщики и папка `wheels/` с
Python-пакетами: для glibc — Python 3.10–3.13, для Alpine (musl) — 3.11–3.13.

| ОС | Файл |
|---|---|
| Debian и производные | `stacksentry-<версия>-debian-x86_64.tar.gz` |
| Ubuntu и производные | `stacksentry-<версия>-ubuntu-x86_64.tar.gz` |
| Fedora, RHEL, Rocky, AlmaLinux | `stacksentry-<версия>-fedora-x86_64.tar.gz` |
| Arch Linux, Manjaro | `stacksentry-<версия>-arch-x86_64.tar.gz` |
| openSUSE, SLES | `stacksentry-<версия>-opensuse-x86_64.tar.gz` |
| Void Linux | `stacksentry-<версия>-void-x86_64.tar.gz` |
| Gentoo | `stacksentry-<версия>-gentoo-x86_64.tar.gz` |
| Solus | `stacksentry-<версия>-solus-x86_64.tar.gz` |
| Alpine Linux | `stacksentry-<версия>-alpine-x86_64.tar.gz` |

Установка (пример для Debian/Ubuntu):

```bash
# скачайте в одну папку архив для своей ОС, SHA256SUMS и файл .sha256
sha256sum -c SHA256SUMS --ignore-missing
tar -xzf stacksentry-1.28.0-debian-x86_64.tar.gz
cd stacksentry-1.28.0-debian-x86_64
sudo bash installers/debian.sh
```

Что важно знать:

- Сверяйте SHA-256: общий файл `SHA256SUMS` и отдельный
  `<архив>.tar.gz.sha256`. Если сумма не совпала, архив не ставьте.
- Нужен Python 3.10+ с модулем `venv` (в Debian/Ubuntu это пакет
  `python3-venv`). Офлайн-режим не ставит системные пакеты из сети: если
  Python или `venv` нет, установите их заранее.
- Если локальная копия и Python с `venv` уже есть, установщик дистрибутива
  пропускает `apt`/`dnf`/`pacman`/`apk`/`zypper` и сразу запускает
  `install.sh`. Python-пакеты ставятся из `wheels/` через
  `pip --no-index --find-links` без интернета.
- На Alpine `uvicorn` ставится без extras (`uvloop` и `httptools`), Mini App
  работает на стандартном `h11`.
- Telegram API всё равно нужен: без сети бот работать не может.

## Что спросит мастер

Мастер задаёт вопросы до установки зависимостей, читает их с терминала
(`/dev/tty`), поэтому диалог работает и при запуске через пайп.

1. Токен бота и ID администраторов (токен сразу проверяется через Telegram).
2. 2FA (TOTP) опционально: код нужен для входа в Mini App и опасных действий.
3. Адрес панели, `webBasePath` и API-токен (адрес проверяется).
4. Список служб под наблюдением.
5. Необязательный чат для алертов.
6. Для Mini App HTTPS настраивается автоматически (`sslip.io` + Caddy);
   для терминала можно указать свой адрес или оставить SSH-туннель.

Mini App, терминал, root-сессия и 2FA ставятся этой же командой.

## Неинтерактивная установка

`--yes` не задаёт вопросов и берёт значения из окружения или готового `.env`.
Если `.env` полный, он сохраняется как есть.

```bash
sudo env \
  TELEGRAM_BOT_TOKEN='123456789:AA...' \
  TELEGRAM_ADMIN_IDS='11111111' \
  PANEL_TYPE='3x-ui' \
  PANEL_URL='https://panel.example.com:2053' \
  PANEL_API_TOKEN='...' \
  bash install.sh --yes
```

Для Marzban/Marzneshin/PasarGuard вместо токена передайте `PANEL_USERNAME`
и `PANEL_PASSWORD`; для Outline — только `PANEL_URL` с секретным путём.
Полный набор в unattended-режиме включается явно:
`--webapp --webapp-origin https://... --terminal --root-terminal --terminal-origin https://...`.

## Полезные флаги install.sh

| Флаг | Что делает |
|---|---|
| `--ref BRANCH` | Ветка или тег репозитория (по умолчанию `release`) |
| `--repo owner/name` | Свой или корпоративный репозиторий |
| `--prefix DIR` | Каталог установки (по умолчанию `/opt/stacksentry`) |
| `--user NAME` | Системный пользователь службы |
| `--init TYPE` | Менеджер служб: `systemd`, `openrc`, `sysv` (по умолчанию авто) |
| `--sha256 HASH` | Проверить архив исходников по контрольной сумме |
| `--no-start` | Установить, но не запускать службу |
| `--force-config` | Перезаписать существующий `.env` |
| `--no-webapp`, `--no-terminal`, `--no-root-terminal`, `--no-2fa` | Отключить дополнительные сервисы |
| `--uninstall` | Удалить бота, службу, код и пользователя |
| `--menu` | Открыть меню установщика |
| `--help` | Полная справка |

Повторный запуск установщика обновляет код и сохраняет `.env` и состояние.

## После установки

```bash
sudo stacksentry-menu          # меню: состояние, настройки, рестарт, журнал, обновление
systemctl status stacksentry-bot
sudo stacksentry-menu doctor   # самодиагностика
```

Откройте бота в Telegram: `/start` → `/status`. `/version` покажет версию,
ОС, пакетный менеджер и панель, `/stack` — что найдено на сервере.
Mini App и терминал уже установлены: если при установке указаны публичные
HTTPS-адреса, в меню появятся «📱 Открыть Mini App» и вкладка «Терминал».
Останется привязать домен: `@BotFather` → `/setdomain` (без `https://`).

## Агент на удалённом сервере

Для мультисерверности на каждом дополнительном сервере ставится лёгкий агент:

```bash
# на центральном сервере: включить приём и выдать токен узлу
#   AGENT_API_ENABLED=1
#   AGENT_TOKENS=vps2=длинный-случайный-токен
# на удалённом сервере:
curl -fsSLo /tmp/install-agent.sh \
  https://raw.githubusercontent.com/Hijackery/stacksentry/release/install-agent.sh
sudo bash /tmp/install-agent.sh --ref release
```

Агент ставит службу `stacksentry-agent.service` (или печатает строку для cron)
и отправляет снимки на центральный StackSentry. Подробнее — в
[README](../README.md#мультисерверность-и-агенты).

## Обновление и удаление

```bash
sudo stacksentry-menu update-check   # проверить обновления в ветке release
sudo stacksentry-menu update         # обновить вручную
sudo bash /opt/stacksentry/install.sh --yes --update --ref release
sudo bash /opt/stacksentry/install.sh --uninstall              # удалить всё
sudo bash /opt/stacksentry/install.sh --uninstall --keep-state # сохранить базу
```

В боте: «❓ Помощь» → «🔄 Проверить обновления», `/updatecheck` или кнопка
«⬆️ Обновить StackSentry». Подробности и откат — в [RELEASING.md](RELEASING.md).

## Если что-то не работает

- `sudo stacksentry-menu doctor` — самодиагностика.
- `journalctl -u stacksentry-bot -n 100` — журнал службы.
- `sudo stacksentry-menu logs 100` — журнал через меню.
- Проверьте, что сервер видит `api.github.com` и `codeload.github.com`.
- Для закрытых сетей используйте `--repo owner/name` и `GH_TOKEN`.

Частые ошибки и решения — в разделе
[«Если что-то не работает»](../README.md#если-что-то-не-работает) README.
