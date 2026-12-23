"""Подписанный IPC между webapp и сервисом терминала.

Оба процесса знают общий TELEGRAM_BOT_TOKEN; новых переменных окружения не
нужно. Подписываются метод, путь с query, timestamp, nonce и SHA-256 тела.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time

ADMIN_TS_HEADER = "X-Terminal-Timestamp"
ADMIN_NONCE_HEADER = "X-Terminal-Nonce"
ADMIN_SIG_HEADER = "X-Terminal-Signature"
ADMIN_CLOCK_SKEW = 120.0
ADMIN_MAX_BODY = 64 * 1024

__all__ = [
    "ADMIN_CLOCK_SKEW",
    "ADMIN_MAX_BODY",
    "ADMIN_NONCE_HEADER",
    "ADMIN_SIG_HEADER",
    "ADMIN_TS_HEADER",
    "admin_signing_string",
    "sign_admin_request",
]


def admin_signing_string(
    method: str,
    path_query: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    body_hash = hashlib.sha256(body).hexdigest()
    return "\n".join(
        (
            method.upper(),
            path_query,
            str(timestamp),
            nonce,
            body_hash,
        )
    )


def sign_admin_request(
    secret: str,
    method: str,
    path_query: str,
    *,
    body: bytes = b"",
    timestamp: float | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    moment = time.time() if timestamp is None else timestamp
    stamp = f"{moment:.3f}"
    token = secrets.token_urlsafe(18) if nonce is None else nonce
    message = admin_signing_string(method, path_query, stamp, token, body)
    signature = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return {
        ADMIN_TS_HEADER: stamp,
        ADMIN_NONCE_HEADER: token,
        ADMIN_SIG_HEADER: signature,
    }
