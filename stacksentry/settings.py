"""Конфигурация бота из переменных окружения и файла .env."""

from __future__ import annotations

import ipaddress
import math
import os
import re
import socket
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from . import __version__

BASE_DIR = Path(__file__).resolve().parent.parent

#: Значение-заглушка из .env.example: с ним бот стартует, но Telegram
#: отвечает 401, поэтому ловим его на этапе конфигурации.
PLACEHOLDER_TOKEN = "ExampleTokenReplaceMe"

_TRUE = frozenset({"1", "true", "yes", "on", "да", "y"})
_FALSE = frozenset({"0", "false", "no", "off", "нет", "n"})


class ConfigError(RuntimeError):
    """Некорректная конфигурация: бот не должен стартовать вслепую."""


#: Значения последнего прочитанного .env. Хранятся отдельно от os.environ,
#: иначе load_dotenv() навсегда залипает в процессе: первая же загруженная
#: конфигурация начинает перебивать все последующие вызовы load_settings().
_NO_FILE_VALUES: Mapping[str, str | None] = MappingProxyType({})
_FILE_VALUES: ContextVar[Mapping[str, str | None]] = ContextVar(
    "env_file_values", default=_NO_FILE_VALUES
)


def _raw(name: str) -> str:
    """Значение из окружения процесса, иначе из .env.

    Окружение приоритетнее файла: systemd отдаёт `.env` через EnvironmentFile
    именно как окружение, а разработчик может переопределить одно значение,
    не правя весь файл.
    """
    from_env = os.getenv(name)
    if from_env is not None and from_env.strip():
        return from_env.strip()
    from_file = _FILE_VALUES.get().get(name)
    if from_file is not None:
        return from_file.strip()
    return ""


def env_str(name: str, default: str = "") -> str:
    return _raw(name) or default


def env_bool(name: str, default: bool) -> bool:
    raw = _raw(name).lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{name}={raw!r}: ожидается true/false")


def env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = _raw(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}={raw!r}: ожидается целое число") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name}={value}: должно быть не меньше {minimum}")
    return value


def env_float(name: str, default: float) -> float:
    raw = _raw(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}={raw!r}: ожидается число") from exc
    if not 0.0 < value <= 100.0:
        raise ConfigError(f"{name}={value}: ожидается процент в диапазоне (0, 100]")
    return value


def env_positive_float(name: str, default: float) -> float:
    """Число больше нуля без верхней границы (таймауты, интервалы)."""
    raw = _raw(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}={raw!r}: ожидается число") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name}={value}: ожидается конечное число больше нуля")
    return value


def env_int_list(name: str, default: list[int] | None = None) -> list[int]:
    raw = _raw(name).replace(";", ",")
    if not raw:
        return list(default or [])
    try:
        return [int(item.strip()) for item in raw.split(",") if item.strip()]
    except ValueError as exc:
        raise ConfigError(
            f"{name}={raw!r}: ожидается список чисел через запятую"
        ) from exc


def env_str_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = _raw(name).replace(";", ",")
    if not raw:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True, slots=True)
class Settings:
    telegram_token: str
    telegram_api_url: str
    admin_ids: tuple[int, ...]
    alert_chat_id: int | None
    state_path: Path
    update_spool_dir: Path
    log_path: Path
    log_level: str

    panel_url: str
    panel_api_token: str
    panel_verify_tls: bool
    panel_ca_bundle: str
    panel_timeout: float
    panel_base_path: str

    services: tuple[str, ...]
    sudo_wrapper: str
    command_allowlist: tuple[str, ...]

    check_interval: int
    action_cooldown: int
    confirm_ttl: int
    command_timeout: int

    cpu_warn: float
    cpu_crit: float
    mem_warn: float
    mem_crit: float
    disk_warn: float
    disk_crit: float
    alert_cooldown: int
    alert_hysteresis: float
    expiring_soon_days: int
    disk_path: str
    alert_confirm_checks: int = 2
    alert_recovery_checks: int = 2
    log_json: bool = False
    language: str = "ru"

    panel_type: str = "3x-ui"
    panel_username: str = ""
    panel_password: str = ""
    #: Осознанное разрешение http:// и PANEL_VERIFY_TLS=0 для не-loopback.
    panel_allow_insecure: bool = False

    #: 2FA для опасных действий (step-up). Пустой секрет = 2FA выключена.
    totp_secret: str = ""
    require_2fa: bool = False
    elevation_ttl: int = 900
    totp_max_attempts: int = 3
    totp_lockout: int = 300
    webapp_enabled: bool = False
    webapp_host: str = "127.0.0.1"
    webapp_port: int = 8787
    webapp_public_origin: str = ""
    webapp_secret: str = ""
    webapp_session_ttl: int = 3600
    #: Публичный адрес терминала для вкладки внутри Mini App.
    webapp_terminal_origin: str = ""
    webapp_metrics_token: str = ""

    #: S3-совместимое хранилище для зашифрованных бэкапов (опционально).
    backup_s3_endpoint: str = ""
    backup_s3_bucket: str = ""
    backup_s3_region: str = "us-east-1"
    backup_s3_prefix: str = "stacksentry/"
    backup_s3_access_key: str = ""
    backup_s3_secret_key: str = ""

    #: Фоновая проверка новых версий StackSentry и уведомление админов.
    update_notify: bool = True
    update_check_interval: int = 21600

    #: Dead-man's switch: GET-пинг внешнего сервиса, пока бот жив.
    heartbeat_url: str = ""
    heartbeat_interval: int = 300

    #: Маршрутизация по severity. Пусто: ALERT_CHAT_ID или все админы.
    alert_critical_chat_id: int | None = None
    alert_critical_topic_id: int | None = None
    alert_warning_chat_id: int | None = None
    alert_warning_topic_id: int | None = None
    #: Тихие часы HH:MM, например 23:00 и 08:00. Критические алерты идут всегда.
    alert_quiet_start: str = ""
    alert_quiet_end: str = ""
    #: Слать ли уведомление «восстановлено» при возврате в норму.
    alert_notify_recovery: bool = True
    #: Через сколько минут держащееся warning эскалировать до critical (0 = выкл).
    alert_escalate_minutes: int = 0
    #: Отдельные маршруты для инцидентов и дайджестов (пусто = обычные).
    alert_incident_chat_id: int | None = None
    alert_incident_topic_id: int | None = None
    alert_digest_chat_id: int | None = None
    alert_digest_topic_id: int | None = None
    #: Через сколько минут повторять напоминание о нерешённом алерте (0 = выкл).
    alert_repeat_minutes: int = 0

    #: Периодический отчёт о сервере в Telegram по расписанию.
    report_enabled: bool = False
    report_time: str = "09:00"
    report_interval_hours: int = 0
    report_chat_id: int | None = None
    report_format: str = "text"

    #: Мультисерверность: имя узла и приём снимков от агентов.
    node_name: str = "local"
    agent_api_enabled: bool = False
    agent_tokens: str = ""
    #: Настройки лёгкого агента (читает stacksentry.agent).
    agent_central_url: str = ""
    agent_token: str = ""
    agent_node_name: str = ""
    agent_interval: int = 60
    agent_verify_tls: bool = True
    agent_ca_bundle: str = ""
    agent_services: tuple[str, ...] = ("x-ui", "fail2ban")
    agent_disk_path: str = "/"

    #: Дополнительные проверки инфраструктуры.
    inode_warn: float = 85.0
    inode_crit: float = 95.0
    check_failed_units: bool = True
    check_failed_units_ignore: tuple[str, ...] = ("motd-news.service",)
    check_tls: bool = True
    check_tls_hosts: tuple[str, ...] = ()
    check_backup_path: str = ""
    check_backup_max_age_h: int = 36
    check_http_urls: tuple[str, ...] = ()
    check_dns_hosts: tuple[str, ...] = ()
    check_smart: bool = False
    #: Абсолютный израсходованный трафик inbound'а, ГБ. 0 = выключено.
    inbound_traffic_warn_gb: int = 0
    inbound_traffic_crit_gb: int = 0

    extra: dict[str, str] = field(default_factory=dict, repr=False)

    def is_admin(self, telegram_id: int | None) -> bool:
        return telegram_id is not None and telegram_id in self.admin_ids

    @property
    def webapp_url(self) -> str:
        """URL Mini App с версией: Telegram не отдаст старый закэшированный UI."""
        origin = self.webapp_public_origin
        if not origin:
            return ""
        sep = "&" if "?" in origin else "?"
        return f"{origin}{sep}v={__version__}"

    @property
    def panel_enabled(self) -> bool:
        """API панели настроен. Пусто — режим «только мониторинг служб»."""
        if self.panel_type in {"marzban", "marzneshin", "pasarguard"}:
            return bool(self.panel_url and self.panel_username and self.panel_password)
        if self.panel_type == "outline":
            return bool(self.panel_url)
        return bool(self.panel_url and self.panel_api_token)

    @property
    def panel_web_base(self) -> str:
        """Корень веб-панели: ``PANEL_URL`` + ``PANEL_BASE_PATH`` (webBasePath)."""
        if not self.panel_url:
            return ""
        base = self.panel_url.rstrip("/")
        prefix = self.panel_base_path.strip("/")
        return f"{base}/{prefix}" if prefix else base

    @property
    def api_base(self) -> str:
        """Корень API панели с учётом webBasePath: .../panel/api."""
        if not self.panel_url:
            return ""
        if self.panel_type != "3x-ui":
            return self.panel_url.rstrip("/")
        return f"{self.panel_web_base}/panel/api"


def load_settings(env_file: Path | None = None) -> Settings:
    """Читает .env и валидирует конфиг.

    Приоритет: переменные окружения процесса, для отсутствующих ключей —
    значения из .env. Окружение процесса не изменяется, поэтому повторный
    вызов с другим файлом даёт другой, а не «смешанный» результат.
    """
    from dotenv import dotenv_values

    path = env_file or (BASE_DIR / ".env")
    values = dict(dotenv_values(path)) if path.exists() else {}
    token = _FILE_VALUES.set(values)
    try:
        return _build_settings()
    finally:
        _FILE_VALUES.reset(token)


def _failed_units_ignore() -> tuple[str, ...]:
    raw = env_str("CHECK_FAILED_UNITS_IGNORE", "motd-news.service").strip()
    if raw.lower() in {"none", "-", "off"}:
        return ()
    return tuple(
        item.strip() for item in raw.replace(";", ",").split(",") if item.strip()
    )


def _build_settings() -> Settings:
    state_path = Path(env_str("STATE_PATH", str(BASE_DIR / "state.db")))
    settings = Settings(
        telegram_token=env_str("TELEGRAM_BOT_TOKEN"),
        telegram_api_url=env_str("TELEGRAM_API_URL", "https://api.telegram.org"),
        admin_ids=tuple(env_int_list("TELEGRAM_ADMIN_IDS")),
        alert_chat_id=env_int("ALERT_CHAT_ID", 0) or None,
        state_path=state_path,
        update_spool_dir=state_path.parent / "update",
        log_path=Path(env_str("LOG_PATH", str(BASE_DIR / "logs" / "bot.log"))),
        log_level=env_str("LOG_LEVEL", "INFO").upper(),
        log_json=env_bool("LOG_JSON", False),
        language=env_str("LANGUAGE", "ru").strip().lower() or "ru",
        # Нормализуем сразу при чтении: даже если в .env вручную вписали
        # «https://host:5580/» или «/panel/», адрес API склеится без «//».
        panel_url=env_str("PANEL_URL").rstrip("/"),
        panel_api_token=env_str("PANEL_API_TOKEN"),
        panel_type=env_str("PANEL_TYPE", "3x-ui").strip().lower() or "3x-ui",
        panel_username=env_str("PANEL_USERNAME").strip(),
        panel_password=env_str("PANEL_PASSWORD"),
        panel_verify_tls=env_bool("PANEL_VERIFY_TLS", True),
        panel_ca_bundle=env_str("PANEL_CA_BUNDLE", ""),
        panel_allow_insecure=env_bool("PANEL_ALLOW_INSECURE", False),
        panel_timeout=env_positive_float("PANEL_TIMEOUT", 15.0),
        panel_base_path=env_str("PANEL_BASE_PATH", "").strip("/"),
        services=tuple(env_str_list("SERVICES", [])),
        sudo_wrapper=env_str("SUDO_WRAPPER", "/usr/local/bin/stacksentry-ctl"),
        command_allowlist=tuple(env_str_list("COMMAND_ALLOWLIST")),
        check_interval=env_int("CHECK_INTERVAL", 60, minimum=15),
        action_cooldown=env_int("ACTION_COOLDOWN", 30, minimum=0),
        confirm_ttl=env_int("CONFIRM_TTL", 120, minimum=10),
        command_timeout=env_int("COMMAND_TIMEOUT", 600, minimum=30),
        cpu_warn=env_float("CPU_WARN", 80.0),
        cpu_crit=env_float("CPU_CRIT", 95.0),
        mem_warn=env_float("MEM_WARN", 85.0),
        mem_crit=env_float("MEM_CRIT", 95.0),
        disk_warn=env_float("DISK_WARN", 85.0),
        disk_crit=env_float("DISK_CRIT", 93.0),
        alert_cooldown=env_int("ALERT_COOLDOWN", 1800, minimum=60),
        alert_hysteresis=env_float("ALERT_HYSTERESIS", 5.0),
        alert_confirm_checks=env_int("ALERT_CONFIRM_CHECKS", 2, minimum=1),
        alert_recovery_checks=env_int("ALERT_RECOVERY_CHECKS", 2, minimum=1),
        expiring_soon_days=env_int("EXPIRING_SOON_DAYS", 3, minimum=0),
        disk_path=env_str("DISK_PATH", "/"),
        totp_secret=env_str("TOTP_SECRET").strip().upper().replace(" ", ""),
        require_2fa=env_bool("TOTP_REQUIRED", False),
        elevation_ttl=env_int("ELEVATION_TTL", 900, minimum=60),
        totp_max_attempts=env_int("TOTP_MAX_ATTEMPTS", 3, minimum=1),
        totp_lockout=env_int("TOTP_LOCKOUT", 300, minimum=30),
        webapp_enabled=env_bool("WEBAPP_ENABLED", False),
        webapp_host=env_str("WEBAPP_HOST", "127.0.0.1").strip() or "127.0.0.1",
        webapp_port=env_int("WEBAPP_PORT", 8787, minimum=1),
        webapp_public_origin=env_str("WEBAPP_PUBLIC_ORIGIN").strip().rstrip("/"),
        webapp_secret=env_str("WEBAPP_SECRET").strip(),
        webapp_session_ttl=env_int("WEBAPP_SESSION_TTL", 3600, minimum=300),
        webapp_terminal_origin=env_str("WEBAPP_TERMINAL_ORIGIN").strip().rstrip("/"),
        webapp_metrics_token=env_str("WEBAPP_METRICS_TOKEN").strip(),
        backup_s3_endpoint=env_str("BACKUP_S3_ENDPOINT").strip().rstrip("/"),
        backup_s3_bucket=env_str("BACKUP_S3_BUCKET").strip(),
        backup_s3_region=env_str("BACKUP_S3_REGION", "us-east-1").strip(),
        backup_s3_prefix=env_str("BACKUP_S3_PREFIX", "stacksentry/").strip(),
        backup_s3_access_key=env_str("BACKUP_S3_ACCESS_KEY").strip(),
        backup_s3_secret_key=env_str("BACKUP_S3_SECRET_KEY").strip(),
        update_notify=env_bool("UPDATE_NOTIFY", True),
        update_check_interval=env_int("UPDATE_CHECK_INTERVAL", 21600, minimum=3600),
        heartbeat_url=env_str("HEARTBEAT_URL").strip(),
        heartbeat_interval=env_int("HEARTBEAT_INTERVAL", 300, minimum=30),
        alert_critical_chat_id=env_int("ALERT_CRITICAL_CHAT_ID", 0) or None,
        alert_critical_topic_id=env_int("ALERT_CRITICAL_TOPIC_ID", 0) or None,
        alert_warning_chat_id=env_int("ALERT_WARNING_CHAT_ID", 0) or None,
        alert_warning_topic_id=env_int("ALERT_WARNING_TOPIC_ID", 0) or None,
        alert_quiet_start=env_str("ALERT_QUIET_START").strip(),
        alert_quiet_end=env_str("ALERT_QUIET_END").strip(),
        alert_notify_recovery=env_bool("ALERT_NOTIFY_RECOVERY", True),
        alert_escalate_minutes=env_int("ALERT_ESCALATE_MINUTES", 0, minimum=0),
        alert_incident_chat_id=env_int("ALERT_INCIDENT_CHAT_ID", 0) or None,
        alert_incident_topic_id=env_int("ALERT_INCIDENT_TOPIC_ID", 0) or None,
        alert_digest_chat_id=env_int("ALERT_DIGEST_CHAT_ID", 0) or None,
        alert_digest_topic_id=env_int("ALERT_DIGEST_TOPIC_ID", 0) or None,
        alert_repeat_minutes=env_int("ALERT_REPEAT_MINUTES", 0, minimum=0),
        report_enabled=env_bool("REPORT_ENABLED", False),
        report_time=env_str("REPORT_TIME", "09:00").strip() or "09:00",
        report_interval_hours=env_int("REPORT_INTERVAL_HOURS", 0, minimum=0),
        report_chat_id=env_int("REPORT_CHAT_ID", 0) or None,
        report_format=env_str("REPORT_FORMAT", "text").strip().lower() or "text",
        node_name=env_str("NODE_NAME", "local").strip() or "local",
        agent_api_enabled=env_bool("AGENT_API_ENABLED", False),
        agent_tokens=env_str("AGENT_TOKENS").strip(),
        agent_central_url=env_str("AGENT_CENTRAL_URL").strip().rstrip("/"),
        agent_token=env_str("AGENT_TOKEN").strip(),
        agent_node_name=env_str("AGENT_NODE_NAME").strip(),
        agent_interval=env_int("AGENT_INTERVAL", 60, minimum=15),
        agent_verify_tls=env_bool("AGENT_VERIFY_TLS", True),
        agent_ca_bundle=env_str("AGENT_CA_BUNDLE").strip(),
        agent_services=tuple(env_str_list("AGENT_SERVICES", ["x-ui", "fail2ban"])),
        agent_disk_path=env_str("AGENT_DISK_PATH", "/").strip() or "/",
        inode_warn=env_float("INODE_WARN", 85.0),
        inode_crit=env_float("INODE_CRIT", 95.0),
        check_failed_units=env_bool("CHECK_FAILED_UNITS", True),
        check_failed_units_ignore=_failed_units_ignore(),
        check_tls=env_bool("CHECK_TLS", True),
        check_tls_hosts=tuple(env_str_list("CHECK_TLS_HOSTS")),
        check_backup_path=env_str("CHECK_BACKUP_PATH").strip(),
        check_backup_max_age_h=env_int("CHECK_BACKUP_MAX_AGE_H", 36, minimum=1),
        check_http_urls=tuple(env_str_list("CHECK_HTTP_URLS")),
        check_dns_hosts=tuple(env_str_list("CHECK_DNS_HOSTS")),
        check_smart=env_bool("CHECK_SMART", False),
        inbound_traffic_warn_gb=env_int("INBOUND_TRAFFIC_WARN_GB", 0, minimum=0),
        inbound_traffic_crit_gb=env_int("INBOUND_TRAFFIC_CRIT_GB", 0, minimum=0),
    )

    problems = _validate(settings)
    if problems:
        raise ConfigError("Ошибки конфигурации:\n- " + "\n- ".join(problems))
    return settings


def _service_problems(services: tuple[str, ...]) -> list[str]:
    """Имена юнитов попадают в callback_data кнопок Telegram (лимит 64 байта).

    Слишком длинное или «мусорное» имя сломало бы клавиатуру целиком, поэтому
    такие значения отсекаем ещё на этапе конфигурации.
    """
    problems: list[str] = []
    for unit in services:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@\-]*", unit):
            problems.append(f"SERVICES: недопустимое имя юнита {unit!r}")
        elif len(f"ask:restart_service:{unit}".encode()) > 64:
            problems.append(
                f"SERVICES: имя юнита {unit!r} слишком длинное для кнопки Telegram"
            )
    return problems


_METADATA_HOSTS = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
    }
)


def _url_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _url_is_loopback(url: str) -> bool:
    host = _url_host(url)
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url_host_is_forbidden(url: str) -> bool:
    """Cloud metadata и link-local — даже для «внутренней» панели."""
    host = _url_host(url)
    if not host or host in _METADATA_HOSTS:
        return not host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Имя резолвим только для проверки: DNS-rebinding всё равно требует
        # сетевого периметра, но очевидные metadata-имена закрываем.
        try:
            resolved = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        except OSError:
            return False
        return any(
            _address_is_forbidden(ipaddress.ip_address(item[4][0])) for item in resolved
        )
    return _address_is_forbidden(address)


def _address_is_forbidden(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    return bool(
        address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    )


def _validate(settings: Settings) -> list[str]:
    problems: list[str] = []
    if not settings.telegram_token:
        problems.append("TELEGRAM_BOT_TOKEN не задан")
    elif PLACEHOLDER_TOKEN in settings.telegram_token:
        problems.append(
            "TELEGRAM_BOT_TOKEN остался значением-заглушкой из .env.example: "
            "возьмите настоящий токен у @BotFather"
        )
    elif ":" not in settings.telegram_token:
        problems.append(
            "TELEGRAM_BOT_TOKEN выглядит не как токен Telegram "
            "(ожидается <bot_id>:<секрет> от @BotFather)"
        )
    if not settings.telegram_api_url.startswith(("http://", "https://")):
        problems.append("TELEGRAM_API_URL должен начинаться с http:// или https://")
    elif settings.telegram_api_url.startswith("http://") and not _url_is_loopback(
        settings.telegram_api_url
    ):
        problems.append(
            "TELEGRAM_API_URL должен использовать https:// "
            "(http допустим только для localhost)"
        )
    if not settings.admin_ids:
        problems.append("TELEGRAM_ADMIN_IDS пуст: ботом никто не сможет управлять")
    if settings.panel_url and not settings.panel_url.startswith(
        ("http://", "https://")
    ):
        problems.append("PANEL_URL должен начинаться с http:// или https://")
    elif settings.panel_url:
        if _url_host_is_forbidden(settings.panel_url):
            problems.append(
                "PANEL_URL указывает на metadata/link-local адрес — "
                "запросы туда запрещены"
            )
        if (
            settings.panel_url.startswith("http://")
            and not _url_is_loopback(settings.panel_url)
            and not settings.panel_allow_insecure
        ):
            problems.append(
                "PANEL_URL использует http:// — токен панели уйдёт открытым текстом. "
                "Нужен https:// (или PANEL_ALLOW_INSECURE=1 для доверенной "
                "локальной сети)"
            )
        if (
            not settings.panel_verify_tls
            and not _url_is_loopback(settings.panel_url)
            and not settings.panel_allow_insecure
        ):
            problems.append(
                "PANEL_VERIFY_TLS=0 допустим только для localhost или вместе с "
                "PANEL_ALLOW_INSECURE=1"
            )
    login_panels = {"marzban", "marzneshin", "pasarguard"}
    token_panels = {"3x-ui", "remnawave", "s-ui", "hiddify"}
    if (
        bool(settings.panel_url) != bool(settings.panel_api_token)
        and settings.panel_type in token_panels
    ):
        problems.append(
            "PANEL_URL и PANEL_API_TOKEN задаются вместе: либо оба, либо ни одного "
            "(без них — режим «только мониторинг служб»)"
        )
    if settings.panel_type not in {
        "3x-ui",
        "marzban",
        "marzneshin",
        "pasarguard",
        "remnawave",
        "s-ui",
        "hiddify",
        "outline",
    }:
        problems.append(
            "PANEL_TYPE: поддерживаются 3x-ui, marzban, marzneshin, pasarguard, "
            "remnawave, s-ui, hiddify, outline"
        )
    if settings.panel_type in login_panels:
        has_login = bool(settings.panel_username and settings.panel_password)
        if settings.panel_url and not has_login:
            problems.append(
                f"PANEL_TYPE={settings.panel_type}: нужны PANEL_USERNAME и "
                "PANEL_PASSWORD (или очистите PANEL_URL для monitor-only)"
            )
        if not settings.panel_url and (
            settings.panel_username or settings.panel_password
        ):
            problems.append(
                f"PANEL_TYPE={settings.panel_type}: задан логин/пароль, "
                "но пуст PANEL_URL"
            )
    if "://" in settings.panel_base_path:
        problems.append(
            "PANEL_BASE_PATH выглядит как адрес — здесь нужен только путь панели "
            "(например /panel), а адрес указывается в PANEL_URL"
        )
    if settings.panel_ca_bundle:
        bundle = Path(settings.panel_ca_bundle)
        if not bundle.is_file():
            problems.append(
                f"PANEL_CA_BUNDLE={settings.panel_ca_bundle}: файл не найден "
                "(нужен PEM-файл с сертификатом панели или её CA)"
            )
        else:
            real = bundle.resolve()
            try:
                info = real.stat()
            except OSError:
                info = None
            if bundle.is_symlink() or info is None or not real.is_file():
                problems.append(
                    "PANEL_CA_BUNDLE должен быть обычным файлом без symlink"
                )
            elif info.st_mode & 0o022:
                problems.append(
                    "PANEL_CA_BUNDLE не должен быть доступен на запись группе/другим"
                )
            elif os.geteuid() == 0 and info.st_uid != 0:
                problems.append("PANEL_CA_BUNDLE должен принадлежать root")
    if settings.webapp_enabled and len(settings.webapp_secret) < 32:
        problems.append("WEBAPP_ENABLED=1, но WEBAPP_SECRET короче 32 символов")
    if settings.webapp_public_origin and not settings.webapp_enabled:
        problems.append(
            "WEBAPP_PUBLIC_ORIGIN задан, но WEBAPP_ENABLED=0 — "
            "Mini App не запущен, кнопка в Telegram работать не будет"
        )
    if settings.webapp_public_origin and not settings.webapp_public_origin.startswith(
        "https://"
    ):
        problems.append("WEBAPP_PUBLIC_ORIGIN должен начинаться с https://")
    if (
        settings.webapp_terminal_origin
        and not settings.webapp_terminal_origin.startswith("https://")
    ):
        problems.append("WEBAPP_TERMINAL_ORIGIN должен начинаться с https://")
    if settings.webapp_metrics_token and len(settings.webapp_metrics_token) < 16:
        problems.append("WEBAPP_METRICS_TOKEN должен быть не короче 16 символов")
    s3_keys = (
        settings.backup_s3_endpoint,
        settings.backup_s3_bucket,
        settings.backup_s3_access_key,
        settings.backup_s3_secret_key,
    )
    if any(s3_keys) and not all(s3_keys):
        problems.append("BACKUP_S3_*: для S3 нужны endpoint, bucket, access и secret")
    if settings.backup_s3_endpoint and not settings.backup_s3_endpoint.startswith(
        ("https://", "http://127.0.0.1", "http://localhost")
    ):
        problems.append("BACKUP_S3_ENDPOINT должен быть https:// (или loopback http)")
    if settings.require_2fa and not settings.totp_secret:
        problems.append(
            "TOTP_REQUIRED=1, но TOTP_SECRET пуст — некому подтверждать действия"
        )
    if settings.totp_secret:
        try:
            import base64

            base64.b32decode(
                settings.totp_secret + "=" * ((8 - len(settings.totp_secret) % 8) % 8)
            )
        except Exception:  # noqa: BLE001 — любая ошибка декодирования
            problems.append("TOTP_SECRET: неверный base32")
    problems.extend(_service_problems(settings.services))
    if settings.cpu_warn >= settings.cpu_crit:
        problems.append("CPU_WARN должен быть меньше CPU_CRIT")
    if settings.mem_warn >= settings.mem_crit:
        problems.append("MEM_WARN должен быть меньше MEM_CRIT")
    if settings.language not in {"ru", "en"}:
        problems.append("LANGUAGE: поддерживаются ru и en")
    if settings.disk_warn >= settings.disk_crit:
        problems.append("DISK_WARN должен быть меньше DISK_CRIT")
    if settings.inode_warn >= settings.inode_crit:
        problems.append("INODE_WARN должен быть меньше INODE_CRIT")
    for url in settings.check_http_urls:
        if not url.startswith(("http://", "https://")):
            problems.append(
                f"CHECK_HTTP_URLS: {url!r} должен начинаться с http:// или https://"
            )
    if settings.heartbeat_url and not settings.heartbeat_url.startswith(
        ("http://", "https://")
    ):
        problems.append("HEARTBEAT_URL: должен начинаться с http:// или https://")
    for name, value in (
        ("ALERT_QUIET_START", settings.alert_quiet_start),
        ("ALERT_QUIET_END", settings.alert_quiet_end),
    ):
        if value and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            problems.append(f"{name}={value!r}: ожидается время HH:MM")
    if bool(settings.alert_quiet_start) != bool(settings.alert_quiet_end):
        problems.append("ALERT_QUIET_START и ALERT_QUIET_END задаются вместе")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", settings.report_time):
        problems.append("REPORT_TIME: ожидается время HH:MM, например 09:00")
    if settings.report_format not in {"text", "json", "csv"}:
        problems.append("REPORT_FORMAT: поддерживаются text, json и csv")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", settings.node_name):
        problems.append(
            "NODE_NAME: буквы, цифры, точка, дефис или подчёркивание, до 32 символов"
        )
    agent_problems = _agent_problems(settings)
    problems.extend(agent_problems)
    return problems


def _agent_problems(settings: Settings) -> list[str]:
    """Проверка токенов и адреса агента, если они заданы."""
    problems: list[str] = []
    if settings.agent_tokens:
        seen: set[str] = set()
        for item in settings.agent_tokens.replace(";", ",").split(","):
            entry = item.strip()
            if not entry:
                continue
            node, sep, token = entry.partition("=")
            node = node.strip()
            if (
                not sep
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", node)
                or len(token.strip()) < 16
            ):
                problems.append(
                    "AGENT_TOKENS: нужны пары узел=токен, токен не короче 16 символов"
                )
                break
            if node in seen:
                problems.append(f"AGENT_TOKENS: узел {node!r} указан дважды")
                break
            seen.add(node)
    if settings.agent_api_enabled and not settings.agent_tokens:
        problems.append(
            "AGENT_API_ENABLED=1, но AGENT_TOKENS пуст — агенту не с чем войти"
        )
    if settings.agent_central_url:
        if not settings.agent_central_url.startswith(("https://", "http://")):
            problems.append("AGENT_CENTRAL_URL должен начинаться с https://")
        elif settings.agent_central_url.startswith("http://") and not _url_is_loopback(
            settings.agent_central_url
        ):
            problems.append(
                "AGENT_CENTRAL_URL должен использовать https:// "
                "(http допустим только для localhost)"
            )
        if len(settings.agent_token) < 16:
            problems.append(
                "AGENT_CENTRAL_URL задан, но AGENT_TOKEN пуст или короче 16 символов"
            )
    if (
        not settings.agent_verify_tls
        and settings.agent_central_url
        and not _url_is_loopback(settings.agent_central_url)
    ):
        problems.append("AGENT_VERIFY_TLS=0 допустим только для localhost")
    if settings.agent_ca_bundle and not Path(settings.agent_ca_bundle).is_file():
        problems.append(f"AGENT_CA_BUNDLE={settings.agent_ca_bundle}: файл не найден")
    return problems
