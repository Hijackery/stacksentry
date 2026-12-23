"""Мультисерверность: узлы кластера, токены агентов и приём снимков.

Имя узла и токен агента жёстко связаны: агент с токеном узла ``vps2``
не может записать снимок под другим именем. Данные снимка очищаются от
лишних полей, секретов и персональных данных до сохранения.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import time
from collections.abc import Mapping
from typing import Any

from .masking import safe_value, scrub_text

NODE_NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}"
NODE_NAME_RE = re.compile(rf"^{NODE_NAME_PATTERN}$")
AGENT_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
AGENT_TOKEN_MIN = 16
AGENT_MAX_SKEW_SECONDS = 300
AGENT_REPLAY_TTL = AGENT_MAX_SKEW_SECONDS * 2 + 60
AGENT_MAX_BODY = 256 * 1024
AGENT_MAX_SERVICES = 32
#: Сколько секунд без снимка узел считается офлайн в сводке.
NODE_OFFLINE_SECONDS = 900


def valid_node_name(name: str) -> bool:
    """Имя узла: буквы, цифры, точка, дефис, подчёркивание; до 32 символов."""
    return bool(NODE_NAME_RE.fullmatch((name or "").strip()))


def parse_agent_tokens(raw: str) -> dict[str, str]:
    """Разбирает ``AGENT_TOKENS``: ``узел=токен,узел2=токен2``.

    Бросает ValueError на кривую пару, короткий токен или повтор узла:
    молча пропускать токен нельзя, иначе агент получит неожиданный отказ.
    """
    tokens: dict[str, str] = {}
    for item in (raw or "").replace(";", ",").split(","):
        entry = item.strip()
        if not entry:
            continue
        node, sep, token = entry.partition("=")
        node = node.strip()
        token = token.strip()
        if not sep or not valid_node_name(node):
            raise ValueError(f"AGENT_TOKENS: нужна пара узел=токен, получено {node!r}")
        if len(token) < AGENT_TOKEN_MIN:
            raise ValueError(
                f"AGENT_TOKENS: токен узла {node!r} короче {AGENT_TOKEN_MIN} символов"
            )
        if node in tokens:
            raise ValueError(f"AGENT_TOKENS: узел {node!r} указан дважды")
        tokens[node] = token
    return tokens


def agent_signature(token: str, timestamp: str, nonce: str, body: bytes) -> str:
    """HMAC-SHA256 подписи запроса агента: метка, nonce и тело."""
    message = f"{timestamp}\n{nonce}\n".encode() + body
    return hmac.new(token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def sign_agent_request(
    token: str,
    body: bytes,
    *,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Заголовки запроса агента: токен, метка времени, nonce и подпись."""
    moment = int(time.time() if timestamp is None else timestamp)
    stamp = str(moment)
    value = nonce or secrets.token_hex(16)
    return {
        "Authorization": f"Bearer {token}",
        "X-Stacksentry-Timestamp": stamp,
        "X-Stacksentry-Nonce": value,
        "X-Stacksentry-Signature": agent_signature(token, stamp, value, body),
    }


def _header(headers: Mapping[str, str], name: str) -> str:
    """Значение заголовка без учёта регистра; обычный dict тоже подходит."""
    value = headers.get(name)
    if value is None:
        lowered = name.lower()
        for key, item in headers.items():
            if str(key).lower() == lowered:
                value = item
                break
    return str(value or "").strip()


def verify_agent_request(
    token: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: float | None = None,
) -> str | None:
    """Проверяет метку времени, nonce и подпись. None — запрос верный."""
    stamp = _header(headers, "x-stacksentry-timestamp")
    nonce = _header(headers, "x-stacksentry-nonce")
    signature = _header(headers, "x-stacksentry-signature")
    if not stamp.isdigit() or len(stamp) > 12:
        return "нет или неверная метка времени"
    moment = time.time() if now is None else now
    if abs(moment - int(stamp)) > AGENT_MAX_SKEW_SECONDS:
        return "метка времени устарела"
    if not AGENT_NONCE_RE.fullmatch(nonce):
        return "неверный nonce"
    expected = agent_signature(token, stamp, nonce, body)
    try:
        matched = hmac.compare_digest(
            expected.encode("utf-8"), signature.encode("utf-8")
        )
    except (TypeError, UnicodeError):
        return "неверная подпись"
    return None if matched else "неверная подпись"


def _number(value: Any, *, limit: float = 1e15) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return round(max(0.0, min(float(value), limit)), 2)


def _integer(value: Any, *, limit: int = 10**15) -> int:
    return int(_number(value, limit=float(limit)))


def _text(value: Any, *, limit: int = 200) -> str:
    return scrub_text(str(value or ""))[:limit]


def sanitize_agent_snapshot(
    raw: Any, node: str, *, received_at: float | None = None
) -> dict[str, Any]:
    """Оставляет только известные поля снимка и чистит секреты.

    Агент может прислать лишние поля или строки с токенами — в базу они
    не попадают. Списки и числа ограничены, чтобы запрос не раздул базу.
    """
    if not isinstance(raw, dict):
        raise ValueError("тело запроса должно быть объектом JSON")
    moment = time.time() if received_at is None else float(received_at)
    system_raw = raw.get("system")
    system: dict[str, Any] | None = None
    if isinstance(system_raw, dict):
        system = {
            "cpu_percent": _number(system_raw.get("cpu_percent"), limit=100.0),
            "mem_percent": _number(system_raw.get("mem_percent"), limit=100.0),
            "mem_total_bytes": _integer(system_raw.get("mem_total_bytes")),
            "swap_percent": _number(system_raw.get("swap_percent"), limit=100.0),
            "disk_percent": _number(system_raw.get("disk_percent"), limit=100.0),
            "disk_free_bytes": _integer(system_raw.get("disk_free_bytes")),
            "load1": _number(system_raw.get("load1"), limit=10000.0),
            "uptime_seconds": _number(system_raw.get("uptime_seconds"), limit=1e10),
            "tcp_connections": _integer(system_raw.get("tcp_connections"), limit=10**7),
            "net_up_bps": _number(system_raw.get("net_up_bps")),
            "net_down_bps": _number(system_raw.get("net_down_bps")),
            "inode_percent": _number(system_raw.get("inode_percent"), limit=100.0),
            "cpu_count": _integer(system_raw.get("cpu_count"), limit=1024),
            "collected_at": _number(system_raw.get("collected_at"), limit=4e9)
            or moment,
        }
    services: list[dict[str, Any]] = []
    raw_services = raw.get("services")
    if isinstance(raw_services, list):
        for item in raw_services:
            if not isinstance(item, dict) or len(services) >= AGENT_MAX_SERVICES:
                continue
            name = _text(item.get("name"), limit=64)
            if not name:
                continue
            error = item.get("error")
            services.append(
                {
                    "name": name,
                    "active": bool(item.get("active")),
                    "sub_state": _text(item.get("sub_state"), limit=32),
                    "active_state": _text(item.get("active_state"), limit=32),
                    "main_pid": _integer(item.get("main_pid")),
                    "restarts": _integer(item.get("restarts")),
                    "memory_bytes": _integer(item.get("memory_bytes")),
                    "cpu_percent": _number(item.get("cpu_percent"), limit=100.0),
                    "since": _text(item.get("since"), limit=64),
                    "error": _text(error, limit=200) if error else None,
                }
            )
    payload: dict[str, Any] = {
        "node": node,
        "received_at": moment,
        "collected_at": _number(raw.get("collected_at"), limit=4e9) or moment,
        "system": system,
        "services": services,
    }
    cleaned = safe_value(payload)
    if not isinstance(cleaned, dict):
        raise ValueError("не удалось очистить снимок")
    return cleaned
