"""Мини-локализация: язык текущего апдейта через ContextVar."""

from __future__ import annotations

from contextvars import ContextVar

SUPPORTED = ("ru", "en")

_current: ContextVar[str] = ContextVar("stacksentry_language", default="ru")


def normalize(language: str) -> str:
    value = (language or "").strip().lower()
    return value if value in SUPPORTED else "ru"


def set_language(language: str) -> str:
    value = normalize(language)
    _current.set(value)
    return value


def get_language() -> str:
    return _current.get()


def tr(ru: str, en: str) -> str:
    return en if get_language() == "en" else ru


#: Переводы строк из общих таблиц и справочников, которые задаются
#: константами на уровне модуля (язык меняется на каждый апдейт).
RU_EN: dict[str, str] = {
    "Панели": "Panels",
    "Прокси и ядра": "Proxies and cores",
    "Логи": "Logs",
    "Сеть": "Network",
    "Службы": "Services",
    "Система": "System",
    "Обновления": "Updates",
    "Ресурсы": "Resources",
    "Прочее": "Other",
    "без описания": "no description",
    "пакетный менеджер": "package manager",
    "журнал ОС: предупреждения (100 строк)": "OS journal: warnings (100 lines)",
    "только ошибки ОС": "OS errors only",
    "сообщения ядра": "kernel messages",
    "журнал службы x-ui": "x-ui service journal",
    "кольцевой буфер ядра с временем": "kernel ring buffer with timestamps",
    "сколько места занимает журнал": "disk space used by journal",
    "слушающие TCP/UDP-порты": "listening TCP/UDP ports",
    "сводка сокетов": "socket summary",
    "IP-адреса интерфейсов": "interface IP addresses",
    "таблица маршрутов": "routing table",
    "упавшие systemd-юниты": "failed systemd units",
    "статус службы x-ui": "x-ui service status",
    "статус панели через x-ui": "panel status via x-ui",
    "таймеры systemd": "systemd timers",
    "версия ядра и ОС": "kernel and OS version",
    "информация о процессоре": "CPU information",
    "диски и разделы": "disks and partitions",
    "время и часовой пояс": "time and timezone",
    "кто сейчас вошёл": "logged-in users",
    "время последней загрузки": "last boot time",
    "пакеты, доступные к обновлению": "packages available for upgrade",
    "симуляция apt upgrade": "apt upgrade simulation",
    "процессы по CPU и памяти": "processes by CPU and memory",
    "нагрузка, память, swap": "load, memory, swap",
    "размер /var/log": "size of /var/log",
    "использование inode": "inode usage",
    "место на дисках": "disk space",
    "память и swap": "memory and swap",
    "аптайм и load average": "uptime and load average",
    "🔄 Обновить список пакетов": "🔄 Update package list",
    "📦 Обновить систему": "📦 Upgrade system",
    "🔄 Обновить список пакетов (apt update)": "🔄 Update package list (apt update)",
    "🔄 Обновить индексы (dnf makecache)": "🔄 Update indexes (dnf makecache)",
    "🔄 Обновить индексы (yum makecache)": "🔄 Update indexes (yum makecache)",
    "🔄 Обновить индексы (zypper refresh)": "🔄 Update indexes (zypper refresh)",
    "🔄 Обновить индексы (pacman -Sy)": "🔄 Update indexes (pacman -Sy)",
    "🔄 Обновить индексы (apk update)": "🔄 Update indexes (apk update)",
    "🔄 Обновить индексы (xbps-install -S)": "🔄 Update indexes (xbps-install -S)",
    "🔄 Обновить индексы (emerge --sync)": "🔄 Update indexes (emerge --sync)",
    "🔄 Обновить индексы (eopkg update-repo)": "🔄 Update indexes (eopkg update-repo)",
    "🔄 Обновить индексы (pkg update)": "🔄 Update indexes (pkg update)",
    "📦 Обновить систему (full-upgrade)": "📦 Upgrade system (full-upgrade)",
    "📦 Обновить систему (dnf upgrade)": "📦 Upgrade system (dnf upgrade)",
    "📦 Обновить систему (yum update)": "📦 Upgrade system (yum update)",
    "📦 Обновить систему (zypper update)": "📦 Upgrade system (zypper update)",
    "📦 Обновить систему (pacman -Syu)": "📦 Upgrade system (pacman -Syu)",
    "📦 Обновить систему (apk upgrade)": "📦 Upgrade system (apk upgrade)",
    "📦 Обновить систему (xbps-install -Su)": "📦 Upgrade system (xbps-install -Su)",
    "📦 Обновить систему (emerge -uDN @world)": (
        "📦 Upgrade system (emerge -uDN @world)"
    ),
    "📦 Обновить систему (eopkg upgrade)": "📦 Upgrade system (eopkg upgrade)",
    "📦 Обновить систему (pkg upgrade)": "📦 Upgrade system (pkg upgrade)",
}


def localize(text: str) -> str:
    """Переводит строку из таблицы констант на текущий язык."""
    return RU_EN.get(text, text) if get_language() == "en" else text
