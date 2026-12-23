"""Маскирование персональных данных и секретов в отчётах и API.

Один набор правил для Mini App и отчётов по расписанию: Telegram ID
показываем только хвостом, значения секретных ключей и строки вида
``token=...`` заменяем на ``***``.
"""

from __future__ import annotations

import json
import re
from typing import Any

_SECRET_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "api_token",
    "bot_token",
    "webapp_secret",
    "secret",
    "password",
    "passwd",
    "pass",
    "api_key",
    "access_key",
    "auth",
    "authorization",
    "ticket",
    "hash",
    "code",
    "initdata",
    "init_data",
    "signature",
    "sig",
    "cookie",
    "session",
    "tgwebappdata",
}

_SECRET_TEXT_RE = re.compile(
    r"(?i)\b(token|secret|password|passwd|pass|api[_-]?key|access[_-]?key|"
    r"auth|authorization|ticket|hash|code|initdata|init_data|signature|sig|"
    r"cookie|session)\b\s*[=:]\s*(['\"]?)([^\s'\"&,;]+)\2"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}")

_ID_PARAM_KEYS = {"user_id", "target_user_id", "actor_id", "telegram_id"}


def mask_telegram_id(value: object, *, keep: int = 4) -> str:
    """Telegram ID — персональные данные: в API оставляем только хвост."""
    if value is None or value == "":
        return "—"
    text = str(value)
    return f"…{text[-keep:]}" if len(text) > keep else "…"


def scrub_text(value: str) -> str:
    text = _BEARER_RE.sub("Bearer ***", value)
    return _SECRET_TEXT_RE.sub(lambda match: f"{match.group(1)}=***", text)


def scrub_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): ("***" if str(key).lower() in _SECRET_KEYS else scrub_value(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub_value(item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def scrub_params(raw: object) -> Any:
    if not raw:
        return None
    if isinstance(raw, (dict, list)):
        return scrub_value(raw)
    text = str(raw)
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return scrub_text(text)
    return scrub_value(parsed)


def _mask_id_params(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): (
                mask_telegram_id(item)
                if str(key).lower() in _ID_PARAM_KEYS and item not in (None, "")
                else _mask_id_params(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_mask_id_params(item) for item in value]
    return value


def safe_value(value: Any) -> Any:
    return _mask_id_params(scrub_value(value))
