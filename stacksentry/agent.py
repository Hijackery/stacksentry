"""Лёгкий агент StackSentry для удалённого сервера.

Собирает метрики и статус служб через psutil и systemctl и отправляет
подписанный POST на центральный сервер. Запуск::

    python -m stacksentry.agent --env-file /etc/stacksentry-agent.env

Свой токен, HTTPS с проверкой TLS, подпись тела и защита от повторов —
на стороне центрального сервера (`/api/agent/snapshot`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .cluster import (
    AGENT_TOKEN_MIN,
    sign_agent_request,
    valid_node_name,
)
from .collectors.services import ServiceCollector
from .collectors.system import SystemCollector

logger = logging.getLogger("stacksentry.agent")

DEFAULT_ENV_FILE = Path("/etc/stacksentry-agent.env")
DEFAULT_INTERVAL = 60
MIN_INTERVAL = 15
DEFAULT_SERVICES = "x-ui,fail2ban"
_TLS_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


class AgentConfigError(RuntimeError):
    """Некорректная настройка агента."""


@dataclass(frozen=True, slots=True)
class AgentConfig:
    central_url: str
    token: str
    node: str
    interval: int = DEFAULT_INTERVAL
    verify_tls: bool = True
    ca_bundle: str = ""
    services: tuple[str, ...] = ()
    disk_path: str = "/"


def _raw(values: dict[str, str | None], name: str, default: str = "") -> str:
    from_env = os.getenv(name)
    if from_env is not None and from_env.strip():
        return from_env.strip()
    from_file = values.get(name)
    if from_file is not None and str(from_file).strip():
        return str(from_file).strip()
    return default


def _bool(values: dict[str, str | None], name: str, default: bool) -> bool:
    raw = _raw(values, name, "").lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on", "да"}:
        return True
    if raw in {"0", "false", "no", "off", "нет"}:
        return False
    raise AgentConfigError(f"{name}={raw!r}: ожидается true/false")


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback(url: str) -> bool:
    return _host(url) in _TLS_LOOPBACK_HOSTS


def default_node_name() -> str:
    """Имя узла по умолчанию: hostname, очищенный до допустимых символов."""
    raw = socket.gethostname().strip().lower()
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in raw)
    cleaned = cleaned.strip(".-_")[:32]
    return cleaned if valid_node_name(cleaned) else "agent"


def load_agent_config(env_file: Path | None = None) -> AgentConfig:
    """Читает настройки агента из окружения и (если есть) env-файла."""
    path = env_file or DEFAULT_ENV_FILE
    values: dict[str, str | None] = {}
    if path.is_file():
        from dotenv import dotenv_values

        values = dict(dotenv_values(path))
    central_url = _raw(values, "AGENT_CENTRAL_URL").rstrip("/")
    services_raw = _raw(values, "AGENT_SERVICES", DEFAULT_SERVICES)
    services = tuple(item.strip() for item in services_raw.split(",") if item.strip())
    interval_raw = _raw(values, "AGENT_INTERVAL", str(DEFAULT_INTERVAL))
    try:
        interval = int(interval_raw)
    except ValueError as exc:
        raise AgentConfigError("AGENT_INTERVAL: ожидается целое число секунд") from exc
    config = AgentConfig(
        central_url=central_url,
        token=_raw(values, "AGENT_TOKEN"),
        node=_raw(values, "AGENT_NODE_NAME") or default_node_name(),
        interval=interval,
        verify_tls=_bool(values, "AGENT_VERIFY_TLS", True),
        ca_bundle=_raw(values, "AGENT_CA_BUNDLE"),
        services=services,
        disk_path=_raw(values, "AGENT_DISK_PATH", "/") or "/",
    )
    validate_agent_config(config)
    return config


def validate_agent_config(config: AgentConfig) -> None:
    """Проверяет настройки до отправки: ошибка должна быть видна сразу."""
    if not config.central_url:
        raise AgentConfigError("AGENT_CENTRAL_URL не задан")
    if not config.central_url.startswith(("https://", "http://")):
        raise AgentConfigError("AGENT_CENTRAL_URL должен начинаться с https://")
    if config.central_url.startswith("http://") and not _is_loopback(
        config.central_url
    ):
        raise AgentConfigError(
            "AGENT_CENTRAL_URL использует http:// — токен агента уйдёт открытым "
            "текстом. Нужен https:// (http допустим только для localhost)"
        )
    if not config.token:
        raise AgentConfigError("AGENT_TOKEN не задан")
    if len(config.token) < AGENT_TOKEN_MIN:
        raise AgentConfigError(
            f"AGENT_TOKEN короче {AGENT_TOKEN_MIN} символов — "
            "нужен длинный случайный токен"
        )
    if not valid_node_name(config.node):
        raise AgentConfigError(
            "AGENT_NODE_NAME: буквы, цифры, точка, дефис или подчёркивание, "
            "до 32 символов"
        )
    if config.interval < MIN_INTERVAL:
        raise AgentConfigError(f"AGENT_INTERVAL: минимум {MIN_INTERVAL} секунд")
    if not config.verify_tls and not _is_loopback(config.central_url):
        raise AgentConfigError("AGENT_VERIFY_TLS=0 допустим только для localhost")
    if config.ca_bundle:
        bundle = Path(config.ca_bundle)
        if not bundle.is_file():
            raise AgentConfigError(
                f"AGENT_CA_BUNDLE={config.ca_bundle}: файл не найден"
            )
    for unit in config.services:
        if not unit or len(unit) > 64:
            raise AgentConfigError("AGENT_SERVICES: имя службы до 64 символов")


async def collect_snapshot(services: tuple[str, ...], disk_path: str) -> dict[str, Any]:
    """Собирает метрики и статус служб для отправки на центральный сервер."""
    system = await asyncio.to_thread(SystemCollector(disk_path).collect)
    statuses: list[dict[str, Any]] = []
    if services:
        try:
            collected = await ServiceCollector(services).collect()
        except Exception as exc:  # noqa: BLE001 — службы могут быть недоступны
            logger.warning("Статус служб недоступен: %s", exc)
        else:
            statuses = [
                {
                    "name": item.name,
                    "active": item.active,
                    "sub_state": item.sub_state,
                    "active_state": item.active_state,
                    "main_pid": item.main_pid,
                    "restarts": item.restarts,
                    "memory_bytes": item.memory_bytes,
                    "cpu_percent": item.cpu_percent,
                    "since": item.since,
                    "error": item.error,
                }
                for item in collected
            ]
    return {
        "collected_at": system.collected_at,
        "system": asdict(system),
        "services": statuses,
    }


async def send_snapshot(
    config: AgentConfig,
    payload: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Отправляет подписанный снимок. Возвращает (успех, текст ошибки)."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    headers = sign_agent_request(config.token, body)
    headers["Content-Type"] = "application/json"
    url = f"{config.central_url}/api/agent/snapshot"

    async def post(active: httpx.AsyncClient) -> tuple[bool, str]:
        try:
            response = await active.post(
                url,
                content=body,
                headers=headers,
                timeout=httpx.Timeout(15.0, connect=5.0),
            )
        except (httpx.HTTPError, OSError) as exc:
            return False, f"{type(exc).__name__}: {exc}"[:200]
        if response.status_code != 200:
            return False, f"HTTP {response.status_code}"
        return True, ""

    if client is not None:
        return await post(client)
    verify: bool | str = config.ca_bundle or config.verify_tls
    async with httpx.AsyncClient(verify=verify) as own:
        return await post(own)


async def run_agent(config: AgentConfig, *, once: bool = False) -> int:
    """Цикл агента: собрать, отправить, поспать. ``once`` — один запуск."""
    while True:
        payload = await collect_snapshot(config.services, config.disk_path)
        payload["node"] = config.node
        ok, error = await send_snapshot(config, payload)
        if ok:
            logger.info("Снимок отправлен: узел %s", config.node)
        else:
            logger.warning("Не удалось отправить снимок: %s", error)
        if once:
            return 0 if ok else 1
        await asyncio.sleep(config.interval)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stacksentry-agent",
        description=(
            "Агент StackSentry: метрики и статус служб для центрального сервера."
        ),
    )
    parser.add_argument(
        "--env-file",
        default=str(DEFAULT_ENV_FILE),
        help="файл настроек агента (по умолчанию /etc/stacksentry-agent.env)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="отправить один снимок и выйти (для cron)",
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="показать настройки без токена и выйти",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    args = _build_parser().parse_args(argv)
    path = Path(args.env_file) if args.env_file else None
    try:
        config = load_agent_config(path if path and path.is_file() else None)
    except AgentConfigError as exc:
        print(f"Ошибка настройки агента: {exc}")
        return 2
    if args.print_config:
        print(
            json.dumps(
                {
                    "central_url": config.central_url,
                    "node": config.node,
                    "interval": config.interval,
                    "verify_tls": config.verify_tls,
                    "ca_bundle": config.ca_bundle,
                    "services": list(config.services),
                    "disk_path": config.disk_path,
                    "token": "***",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    return asyncio.run(run_agent(config, once=args.once))


if __name__ == "__main__":
    raise SystemExit(main())
