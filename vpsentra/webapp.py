"""Read-only Telegram Mini App: auth initData + JSON API + статический дашборд.

Сервис работает от отдельного непривилегированного пользователя и только
читает состояние. Действий здесь нет — они остаются в боте/терминале.
"""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, cast

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import __version__
from .backup import (
    RESTORE_TABLES,
    BackupError,
    collect_restore_rows,
    config_diff,
    decrypt_payload,
    encrypt_payload,
    load_dump,
    make_payload,
    s3_configured,
    s3_object_key,
    s3_put,
    table_counts,
    telegram_send,
)
from .cluster import (
    AGENT_MAX_BODY,
    AGENT_REPLAY_TTL,
    NODE_OFFLINE_SECONDS,
    parse_agent_tokens,
    sanitize_agent_snapshot,
    verify_agent_request,
)
from .masking import (
    _mask_id_params,
    mask_telegram_id,
    safe_value,
    scrub_params,
    scrub_text,
    scrub_value,
)
from .monitor import Monitor
from .nodes import collect_node_rows, local_node_row
from .restore_spool import (
    read_restore_request,
    read_restore_status,
    write_restore_request,
    write_restore_status,
)
from .settings import ConfigError, Settings, load_settings
from .storage import LazyReadOnlyStorage, Storage
from .terminal.admin import sign_admin_request
from .terminal.auth import RateLimiter, validate_init_data
from .totp import ReplayGuard, normalize_totp, verify_totp
from .traffic import build_traffic_report
from .update_spool import (
    cancel_request,
    list_requests,
    list_statuses,
    read_json,
    read_status,
    request_path,
    valid_id,
    write_json,
    write_status,
)
from .updates import check_for_update

COOKIE_NAME = "vpsentra_session"
STATIC_DIR = Path(__file__).resolve().parent / "webapp_static"
SESSION_TTLS = (900, 3600, 28800, 86400)
TERMINAL_ADMIN_BASE = "http://127.0.0.1:8788"
TERMINAL_HTTP_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
SEARCH_MIN_QUERY = 2
SEARCH_MAX_QUERY = 128
SEARCH_DEFAULT_LIMIT = 20
SEARCH_MAX_LIMIT = 50
REPORT_ITEM_LIMIT = 200
INCIDENT_KEY_MAX = 200
INCIDENT_HOURS_MAX = 168
INCIDENT_METRICS_LIMIT = 200
INCIDENT_AUDIT_LIMIT = 100
INCIDENT_TIMELINE_LIMIT = 300
SESSION_LIST_LIMIT = 50
SESSION_OPAQUE_LENGTH = 24
BACKUP_MAX_FILE = 8 * 1024 * 1024
BACKUP_PASSPHRASE_MIN = 8
BACKUP_DELIVERY = ("download", "clipboard", "screen", "telegram", "s3")
INCIDENT_ACTION_HINTS = (
    "alert",
    "mute",
    "escalat",
    "notify",
    "reboot",
    "restart",
    "service",
    "panel",
    "terminal",
    "update",
)

logger = logging.getLogger(__name__)


def audit_json(row: sqlite3.Row) -> dict[str, Any]:
    result = row["result"]
    return {
        "id": int(row["id"]),
        "ts": float(row["ts"]),
        "telegram_id": mask_telegram_id(row["telegram_id"]),
        "action": scrub_text(str(row["action"])),
        "ok": bool(row["ok"]),
        "params": scrub_params(row["params"]),
        "result": scrub_text(str(result)) if result else None,
    }


def terminal_session_id(secret: str, user_id: int) -> str:
    return hmac.new(
        secret.encode(), f"terminal:{user_id}".encode(), hashlib.sha256
    ).hexdigest()[:24]


async def terminal_admin_call(
    method: str,
    path_query: str,
    *,
    secret: str,
    body: bytes = b"",
    base_url: str = TERMINAL_ADMIN_BASE,
) -> Any:
    headers = sign_admin_request(secret, method, path_query, body=body)
    headers["Accept"] = "application/json"
    if body:
        headers["Content-Type"] = "application/json"
    try:
        async with httpx.AsyncClient(
            base_url=base_url, timeout=TERMINAL_HTTP_TIMEOUT
        ) as client:
            response = await client.request(
                method, path_query, headers=headers, content=body
            )
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("terminal admin request failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="терминал недоступен") from exc
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="не найдено")
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail="терминал отклонил запрос")
    try:
        payload: Any = response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=502, detail="некорректный ответ терминала"
        ) from exc
    return payload


def row_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        key: scrub_value(row[key])
        for key in row.keys()  # noqa: SIM118 — sqlite3.Row итерируется значениями
    }


def safe_row_json(row: sqlite3.Row) -> dict[str, Any]:
    return cast(dict[str, Any], _mask_id_params(row_json(row)))


def _searchable(*values: object) -> str:
    return " ".join(str(value or "") for value in values).lower()


def _matches_query(query: str, *values: object) -> bool:
    haystack = _searchable(*values)
    return all(token in haystack for token in query.lower().split())


def _normalize_search_query(raw: str) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", (raw or "").strip())
    return re.sub(r"\s+", " ", text)[:SEARCH_MAX_QUERY]


def _safe_snapshot_item(item: Any) -> dict[str, Any]:
    return cast(dict[str, Any], safe_value(asdict(item)))


def _safe_snapshot_summary(snapshot: Any, age: float) -> dict[str, Any]:
    return {
        "services": [_safe_snapshot_item(item) for item in snapshot.services],
        "panel": safe_value(asdict(snapshot.panel)),
        "checks": [_safe_snapshot_item(item) for item in snapshot.checks],
        "warnings": safe_value(list(snapshot.warnings)),
        "unavailable": sorted(str(item) for item in snapshot.unavailable),
        "total_used_bytes": int(snapshot.total_used_bytes),
        "active_clients": int(snapshot.active_clients),
        "age": round(time.monotonic() - age, 1),
    }


def _audit_entry(row: sqlite3.Row) -> dict[str, Any]:
    entry = audit_json(row)
    entry["params"] = _mask_id_params(entry["params"])
    return entry


def _incident_audit_entry(row: sqlite3.Row, source: str) -> dict[str, Any]:
    entry = _audit_entry(row)
    entry["source"] = source
    return entry


def _incident_matches(key: str, action: str, params: object, result: object) -> bool:
    haystack = " ".join(str(value or "") for value in (action, params, result)).lower()
    if key.lower() in haystack:
        return True
    lowered = action.lower()
    return any(hint in lowered for hint in INCIDENT_ACTION_HINTS)


def _numeric_fields(row: sqlite3.Row) -> dict[str, Any]:
    return {
        str(name): row[name]
        for name in row.keys()  # noqa: SIM118 — sqlite3.Row итерируется значениями
        if isinstance(row[name], (int, float)) and not isinstance(row[name], bool)
    }


def _incident_ts(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _incident_event(
    ts: float, kind: str, title: str, details: dict[str, Any]
) -> dict[str, Any]:
    moment = float(ts)
    return {
        "ts": round(moment, 3),
        "type": kind,
        "title": scrub_text(str(title))[:200],
        "details": safe_value(details),
    }


def _safe_terminal_sessions(payload: Any, secret: str) -> list[dict[str, Any]]:
    raw = payload.get("sessions", []) if isinstance(payload, dict) else []
    sessions: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            target_id = int(item.get("user_id", 0))
        except (TypeError, ValueError):
            continue
        if target_id <= 0:
            continue
        sessions.append(
            {
                "id": terminal_session_id(secret, target_id),
                "telegram_id": mask_telegram_id(target_id),
                "root": bool(item.get("root")),
                "opened_at": float(item.get("opened_at") or 0.0),
                "age": float(item.get("age") or 0.0),
                "client": scrub_text(str(item.get("client") or "")),
            }
        )
    return sessions


def _safe_webapp_sessions(
    rows: list[sqlite3.Row], secret: str, current_jti: str
) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    for row in rows:
        jti = str(row["jti"])
        sessions.append(
            {
                "id": session_opaque_id(secret, jti),
                "telegram_id": mask_telegram_id(row["user_id"]),
                "created_at": float(row["created_at"]),
                "last_seen": float(row["last_seen"]),
                "user_agent": scrub_text(str(row["user_agent"]))[:256],
                "client_ip": (
                    mask_telegram_id(row["client_ip"]) if row["client_ip"] else "—"
                ),
                "current": bool(
                    current_jti
                    and hmac.compare_digest(
                        current_jti.encode("utf-8"), jti.encode("utf-8")
                    )
                ),
            }
        )
    return sessions


def _safe_terminal_audit(payload: Any) -> list[dict[str, Any]]:
    raw = payload.get("entries", []) if isinstance(payload, dict) else []
    entries: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            entry_id = int(item.get("id", 0))
            ts = float(item.get("ts") or 0.0)
        except (TypeError, ValueError):
            continue
        params = scrub_params(item.get("params"))
        entries.append(
            {
                "id": entry_id,
                "ts": ts,
                "telegram_id": mask_telegram_id(item.get("telegram_id")),
                "action": scrub_text(str(item.get("action") or "")),
                "ok": bool(item.get("ok")),
                "params": _mask_id_params(params),
                "result": scrub_text(str(item["result"]))
                if item.get("result")
                else None,
            }
        )
    return entries


def _matches_row(query: str, row: sqlite3.Row) -> bool:
    return _matches_query(
        query,
        *(row[key] for key in row.keys()),  # noqa: SIM118
    )


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)
    # CSV-инъекция: Excel/Sheets исполняют ячейки с «=», «+», «-», «@».
    if text.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


def _report_csv(sections: dict[str, Any]) -> str:
    rows: list[list[str]] = [["section", "type", "id", "name", "field", "value"]]

    def add(
        section: str,
        kind: str,
        ident: object,
        name: object,
        field: str,
        value: Any,
    ) -> None:
        rows.append(
            [
                section,
                kind,
                _csv_cell(ident),
                _csv_cell(name),
                field,
                _csv_cell(value),
            ]
        )

    def add_fields(
        section: str,
        kind: str,
        item: dict[str, Any],
        *,
        ident_keys: tuple[str, ...] = (),
        name_keys: tuple[str, ...] = (),
    ) -> None:
        ident: object = ""
        for key in ident_keys:
            if item.get(key) not in (None, ""):
                ident = item[key]
                break
        name: object = ""
        for key in name_keys:
            if item.get(key) not in (None, ""):
                name = item[key]
                break
        for field, value in item.items():
            add(section, kind, ident, name, str(field), value)

    system = sections.get("system")
    if isinstance(system, dict):
        add_fields("system", "system", system)
    snapshot = sections.get("snapshot")
    if isinstance(snapshot, dict):
        for key in ("age", "total_used_bytes", "active_clients"):
            if key in snapshot:
                add("snapshot", "summary", "", "snapshot", key, snapshot[key])
        for service in snapshot.get("services", []):
            if isinstance(service, dict):
                add_fields(
                    "snapshot",
                    "service",
                    service,
                    ident_keys=("name",),
                    name_keys=("name",),
                )
        panel = snapshot.get("panel")
        if isinstance(panel, dict):
            add_fields("snapshot", "panel", panel)
        for check in snapshot.get("checks", []):
            if isinstance(check, dict):
                add_fields(
                    "snapshot",
                    "check",
                    check,
                    ident_keys=("key",),
                    name_keys=("title",),
                )
        for index, warning in enumerate(snapshot.get("warnings", [])):
            add("snapshot", "warning", index, "warning", "message", warning)
        for item in snapshot.get("unavailable", []):
            add("snapshot", "unavailable", "", item, "source", item)
    for entry in sections.get("audit", []):
        if isinstance(entry, dict):
            add_fields(
                "audit", "audit", entry, ident_keys=("id",), name_keys=("action",)
            )
    alerts = sections.get("alerts")
    if isinstance(alerts, dict):
        for kind, key in (
            ("state", "states"),
            ("outbox", "outbox"),
            ("mute", "mutes"),
            ("candidate", "candidates"),
            ("feedback", "feedback"),
        ):
            for item in alerts.get(key, []):
                if isinstance(item, dict):
                    add_fields(
                        "alerts",
                        kind,
                        item,
                        ident_keys=("id", "key"),
                        name_keys=("title", "key", "rule"),
                    )
    for item in sections.get("inbounds", []):
        if isinstance(item, dict):
            add_fields(
                "inbounds",
                "inbound",
                item,
                ident_keys=("remark",),
                name_keys=("remark",),
            )
    for item in sections.get("subscriptions", []):
        if isinstance(item, dict):
            add_fields(
                "subscriptions",
                "subscription",
                item,
                ident_keys=("sub_id", "email"),
                name_keys=("email", "inbound_remark"),
            )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerows(rows)
    return output.getvalue()


@dataclass(frozen=True, slots=True)
class WebAppConfig:
    settings: Settings
    secret: str
    host: str
    port: int
    public_origin: str
    session_ttl: int
    terminal_origin: str = ""
    bot_state_path: Path | None = None
    terminal_admin_base: str = TERMINAL_ADMIN_BASE

    @classmethod
    def load(cls, env_file: Path | None = None) -> WebAppConfig:
        settings = load_settings(env_file)
        bot_state_path = settings.state_path
        # Отдельная база Mini App. Не используем STATE_PATH: он уже задан в
        # .env для бота, а systemd EnvironmentFile перебивает Environment=.
        webapp_state = os.getenv("WEBAPP_STATE_PATH", "").strip()
        if webapp_state:
            settings = replace(settings, state_path=Path(webapp_state))
        if len(settings.webapp_secret) < 32:
            raise ConfigError("WEBAPP_SECRET: нужен случайный секрет ≥ 32 символов")
        if (
            settings.webapp_public_origin
            and not settings.webapp_public_origin.startswith("https://")
        ):
            raise ConfigError("WEBAPP_PUBLIC_ORIGIN должен начинаться с https://")
        return cls(
            settings=settings,
            secret=settings.webapp_secret,
            host=settings.webapp_host,
            port=settings.webapp_port,
            public_origin=settings.webapp_public_origin,
            session_ttl=max(300, settings.webapp_session_ttl),
            terminal_origin=settings.webapp_terminal_origin,
            bot_state_path=bot_state_path,
        )


def _sign(secret: str, body: str) -> str:
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def issue_cookie(secret: str, user_id: int, ttl: int) -> str:
    now = time.time()
    ttl = min(ttl, 86400)
    body = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "uid": user_id,
                    "iat": now,
                    "exp": now + ttl,
                    "jti": secrets.token_urlsafe(12),
                },
                separators=(",", ":"),
            ).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    return f"{body}.{_sign(secret, body)}"


def _cookie_payload(
    secret: str, cookie: str, *, now: float | None = None
) -> dict[str, Any] | None:
    body, sep, signature = cookie.partition(".")
    if not sep:
        return None
    try:
        matched = hmac.compare_digest(_sign(secret, body).encode(), signature.encode())
    except (TypeError, UnicodeError):
        matched = False
    if not matched:
        return None
    try:
        payload = json.loads(
            base64.urlsafe_b64decode(body + "=" * ((4 - len(body) % 4) % 4))
        )
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    uid = payload.get("uid")
    issued = payload.get("iat")
    expires = payload.get("exp")
    if (
        not isinstance(uid, int)
        or isinstance(uid, bool)
        or not isinstance(issued, (int, float))
        or isinstance(issued, bool)
    ):
        return None
    if not isinstance(expires, (int, float)) or isinstance(expires, bool):
        return None
    moment = time.time() if now is None else now
    # Ограничиваем срок жизни на сервере, даже если cookie подписали иначе.
    if issued > moment + 60 or expires <= moment or expires - issued > 86400:
        return None
    return payload


def cookie_jti(secret: str, cookie: str, *, now: float | None = None) -> str | None:
    payload = _cookie_payload(secret, cookie, now=now)
    if payload is None:
        return None
    jti = payload.get("jti")
    return str(jti) if isinstance(jti, str) and jti else None


def csrf_token(secret: str, jti: str) -> str:
    return _sign(secret, f"csrf:{jti}")


def session_opaque_id(secret: str, jti: str) -> str:
    """В API светим только HMAC-хвост jti, а не сам идентификатор сессии."""
    return _sign(secret, f"webapp-session:{jti}")[:SESSION_OPAQUE_LENGTH]


def verify_cookie(secret: str, cookie: str, *, now: float | None = None) -> int | None:
    payload = _cookie_payload(secret, cookie, now=now)
    return int(payload["uid"]) if payload is not None else None


def cookie_expiry(
    secret: str, cookie: str, *, now: float | None = None
) -> float | None:
    payload = _cookie_payload(secret, cookie, now=now)
    return float(payload["exp"]) if payload is not None else None


def _snapshot_json(snapshot: Any, age: float) -> dict[str, Any]:
    return {
        "system": asdict(snapshot.system) if snapshot.system else None,
        "services": [asdict(item) for item in snapshot.services],
        "panel": asdict(snapshot.panel),
        "inbounds": [asdict(item) for item in snapshot.inbounds],
        "subscriptions": [asdict(item) for item in snapshot.subscriptions],
        "checks": [asdict(item) for item in snapshot.checks],
        "warnings": list(snapshot.warnings),
        "unavailable": sorted(snapshot.unavailable),
        "total_used_bytes": snapshot.total_used_bytes,
        "active_clients": snapshot.active_clients,
        "age": round(time.monotonic() - age, 1),
    }


FRESHNESS_KEYS = (
    "system",
    "services",
    "panel",
    "inbounds",
    "subscriptions",
    "checks",
    "warnings",
    "unavailable",
    "total_used_bytes",
    "active_clients",
)


def _freshness_payload(
    source: str,
    recorded_at: float | None,
    jobs: list[dict[str, Any]],
    check_interval: int,
    error: str = "",
    bot_error: bool = False,
) -> dict[str, Any]:
    """Свежесть данных, статус фоновых задач и причина устаревания."""
    now = time.time()
    age = round(max(0.0, now - recorded_at), 1) if recorded_at else None
    periodic = next(
        (job for job in jobs if str(job.get("name")) == "periodic-check"), None
    )
    bot_last = float(periodic.get("last_run") or 0.0) if periodic else 0.0
    stale_after = max(60.0, float(check_interval) * 2)
    # None означает «нет данных»: база бота недоступна или бот ещё не запускал
    # проверку. Нельзя показывать «бот не отвечает» без достоверного факта.
    bot_online: bool | None = None
    if periodic is not None:
        bot_online = bool(bot_last) and now - bot_last <= stale_after
    reasons: list[str] = []
    if source != "live":
        reasons.append(error or "живой снимок недоступен")
    if age is not None and age > stale_after:
        reasons.append(f"снимку {int(age)} с, порог {int(stale_after)} с")
    safe_jobs: list[dict[str, Any]] = []
    for job in jobs:
        safe_jobs.append(
            {
                "name": scrub_text(str(job.get("name") or ""))[:64],
                "last_run": float(job.get("last_run") or 0.0) or None,
                "last_ok": float(job.get("last_ok") or 0.0) or None,
                "last_error": scrub_text(str(job.get("last_error") or ""))[:200],
                "duration_ms": max(0, int(job.get("duration_ms") or 0)),
            }
        )
    return {
        "source": source,
        "recorded_at": recorded_at,
        "age": age,
        "stale": bool(reasons),
        "reasons": reasons,
        "stale_after": stale_after,
        "bot_online": bot_online,
        "bot_state_error": bool(bot_error),
        "bot_last_run": bot_last or None,
        "jobs": safe_jobs,
    }


MAX_AUTH_BODY = 64 * 1024


class SessionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    init_data: str = Field(default="", alias="initData", max_length=8192)
    totp: str = Field(default="", max_length=32)
    session_ttl: int = Field(default=0, alias="sessionTtl")


class SessionTtl(BaseModel):
    ttl: int


class SessionRevokeRequest(BaseModel):
    id: str = Field(default="", max_length=128)


class BackupExportRequest(BaseModel):
    passphrase: str = Field(default="", max_length=256)
    delivery: str = Field(default="download", max_length=16)


class BackupImportRequest(BaseModel):
    data: str = Field(default="", max_length=BACKUP_MAX_FILE)
    passphrase: str = Field(default="", max_length=256)
    dry_run: bool = True
    confirm: bool = False


class TerminalTerminateRequest(BaseModel):
    id: str = Field(default="", max_length=128)


class UpdateCancelRequest(BaseModel):
    id: str = Field(default="", max_length=64)


def _audit_agent(storage: Storage, node: str, *, ok: bool, result: str) -> None:
    """Пишет в аудит приём снимка агента; токен в запись не попадает."""
    try:
        storage.audit(
            "agent_snapshot",
            telegram_id=None,
            params={"node": node or "—"},
            ok=ok,
            result=result[:300],
        )
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Не удалось записать аудит агента: %s", exc)


def create_app(
    config: WebAppConfig,
    *,
    monitor: Monitor | None = None,
    storage: Storage | None = None,
    analytics: Storage | LazyReadOnlyStorage | None = None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    monitor = monitor or Monitor(config.settings)
    storage = storage or Storage(config.settings.state_path)
    if analytics is None:
        if (
            config.bot_state_path
            and config.bot_state_path != config.settings.state_path
        ):
            analytics = LazyReadOnlyStorage(config.bot_state_path)
        else:
            analytics = storage
    snapshot_cache: dict[str, Any] = {"value": None, "at": 0.0}
    snapshot_lock = asyncio.Lock()
    update_cache: dict[str, Any] = {"value": None, "at": 0.0}
    update_lock = asyncio.Lock()
    totp_replay = ReplayGuard(ttl=120.0, claim=storage.claim_replay)
    init_replay = ReplayGuard(ttl=360.0, claim=storage.claim_replay)
    totp_limiter = RateLimiter(limit=5, window=60.0)
    preauth_limiter = RateLimiter(limit=20, window=60.0)
    audit_limiter = RateLimiter(limit=30, window=60.0)
    alerts_limiter = RateLimiter(limit=30, window=60.0)
    update_limiter = RateLimiter(limit=30, window=60.0)
    logs_limiter = RateLimiter(limit=30, window=60.0)
    history_limiter = RateLimiter(limit=30, window=60.0)
    traffic_limiter = RateLimiter(limit=30, window=60.0)
    terminal_limiter = RateLimiter(limit=30, window=60.0)
    search_limiter = RateLimiter(limit=30, window=60.0)
    report_limiter = RateLimiter(limit=30, window=60.0)
    incident_limiter = RateLimiter(limit=30, window=60.0)
    session_limiter = RateLimiter(limit=30, window=60.0)
    backup_limiter = RateLimiter(limit=10, window=60.0)
    agent_limiter = RateLimiter(limit=60, window=60.0)
    agent_ip_limiter = RateLimiter(limit=120, window=60.0)

    @app.middleware("http")
    async def headers(request: Request, call_next: Any) -> Any:
        # Тело читается до проверки cookie, поэтому лимит нужен всем POST,
        # а не только входу: иначе один запрос займёт память процесса.
        if (
            request.method in {"POST", "PUT", "PATCH"}
            and request.url.path.startswith("/api/")
            and request.url.path != "/api/agent/snapshot"
        ):
            limit = (
                BACKUP_MAX_FILE * 2
                if request.url.path == "/api/backup/import"
                else MAX_AUTH_BODY
            )
            length = request.headers.get("content-length", "")
            too_big = length and (not length.isdigit() or int(length) > limit)
            if too_big or (request.url.path == "/api/session" and not length.isdigit()):
                return JSONResponse(
                    {"detail": "слишком большой запрос"}, status_code=413
                )
        # Read-only API не должен принимать cross-site запросы даже без CORS.
        if (
            config.public_origin
            and request.url.path.startswith("/api/")
            and request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return JSONResponse(
                {"detail": "cross-site запрос запрещён"}, status_code=403
            )
        if (
            config.public_origin
            and request.method == "POST"
            and request.url.path.startswith("/api/")
            and request.url.path not in {"/api/session", "/api/agent/snapshot"}
        ):
            cookie = request.cookies.get(COOKIE_NAME, "")
            jti = cookie_jti(config.secret, cookie) if cookie else None
            expected = csrf_token(config.secret, jti) if jti else ""
            supplied = request.headers.get("x-csrf-token", "")
            try:
                matched = bool(expected) and hmac.compare_digest(expected, supplied)
            except (TypeError, UnicodeError):
                matched = False
            if not matched:
                return JSONResponse({"detail": "неверный CSRF-токен"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=()"
        )
        frame_src = "'self'"
        if config.terminal_origin:
            frame_src = f"{frame_src} {config.terminal_origin}"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' "
            "'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
            f"frame-src {frame_src}; base-uri 'none'; frame-ancestors "
            "https://web.telegram.org https://*.telegram.org"
        )
        if config.public_origin:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path in {"/", "/index.html"}:
            # HTML не кэшируем совсем: он ссылается на версионированные assets.
            response.headers["Cache-Control"] = "no-store, max-age=0"
        elif request.url.path in {"/app.js", "/style.css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response

    def current_user(request: Request) -> int:
        cookie = request.cookies.get(COOKIE_NAME, "")
        payload = _cookie_payload(config.secret, cookie) if cookie else None
        if payload is None:
            raise HTTPException(status_code=401, detail="нужен вход через Telegram")
        uid = int(payload["uid"])
        if uid not in config.settings.admin_ids:
            raise HTTPException(status_code=401, detail="нужен вход через Telegram")
        jti = payload.get("jti")
        if isinstance(jti, str) and jti:
            try:
                revoked = storage.is_session_revoked(jti)
            except (sqlite3.Error, OSError) as exc:
                logger.warning("Не удалось проверить отзыв сессии: %s", exc)
                raise HTTPException(
                    status_code=401, detail="сессия недоступна"
                ) from exc
            if revoked:
                raise HTTPException(status_code=401, detail="сессия завершена")
            try:
                # Legacy-cookie без записи в таблице остаётся рабочим.
                storage.touch_webapp_session(jti)
            except (sqlite3.Error, OSError) as exc:
                logger.warning("Не удалось обновить время сессии: %s", exc)
        return uid

    def set_session_cookie(
        response: Response,
        user_id: int,
        ttl: int,
        *,
        request: Request | None = None,
    ) -> str:
        previous = ""
        if request is not None:
            old_cookie = request.cookies.get(COOKIE_NAME, "")
            previous = cookie_jti(config.secret, old_cookie) or "" if old_cookie else ""
        cookie = issue_cookie(config.secret, user_id, ttl)
        response.set_cookie(
            COOKIE_NAME,
            cookie,
            max_age=ttl,
            httponly=True,
            # Telegram Web — iframe: строгий SameSite не отправит cookie.
            secure=bool(config.public_origin),
            samesite="none" if config.public_origin else "lax",
            path="/",
        )
        jti = cookie_jti(config.secret, cookie) or ""
        try:
            storage.register_webapp_session(
                jti,
                user_id,
                user_agent=request.headers.get("user-agent", "") if request else "",
                client_ip=(
                    request.client.host
                    if request is not None and request.client is not None
                    else ""
                ),
            )
            if previous and previous != jti:
                # Старая cookie должна перестать работать сразу — не только
                # после истечения срока.
                storage.revoke_session(previous, user_id=user_id)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Не удалось зарегистрировать сессию: %s", exc)
        return jti

    def delete_session_cookie(response: Response) -> None:
        response.delete_cookie(
            COOKIE_NAME,
            path="/",
            secure=bool(config.public_origin),
            samesite="none" if config.public_origin else "lax",
        )

    def revoke_current_session(request: Request, user_id: int) -> None:
        cookie = request.cookies.get(COOKIE_NAME, "")
        jti = cookie_jti(config.secret, cookie) if cookie else None
        if not jti:
            return
        try:
            storage.revoke_session(jti, user_id=user_id)
            storage.prune_revoked_sessions(time.time() - 7 * 86400)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Не удалось отозвать сессию: %s", exc)

    def record_audit(
        action: str,
        *,
        telegram_id: int | None,
        ok: bool,
        result: str,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Пишем действие в журнал, но сбой журнала не ломает ответ."""
        try:
            storage.audit(
                action,
                telegram_id=telegram_id,
                params=params,
                ok=ok,
                result=result,
            )
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Не удалось записать вход в журнал: %s", exc)

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True}

    @app.post("/api/session")
    async def session(
        request: Request, body: SessionRequest, response: Response
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not preauth_limiter.allow(client):
            record_audit(
                "denied",
                telegram_id=None,
                ok=False,
                result="вход: слишком много попыток",
            )
            raise HTTPException(status_code=429, detail="слишком много попыток")
        origin = request.headers.get("origin", "")
        if config.public_origin and origin and origin != config.public_origin:
            record_audit(
                "denied", telegram_id=None, ok=False, result="вход: чужой Origin"
            )
            raise HTTPException(status_code=403, detail="чужой Origin")
        try:
            user = validate_init_data(body.init_data, config.settings.telegram_token)
        except Exception as exc:  # noqa: BLE001 — безопасный текст
            record_audit(
                "denied",
                telegram_id=None,
                ok=False,
                result=f"вход: {exc}",
            )
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        user_id = int(user["id"])
        if user_id not in config.settings.admin_ids:
            record_audit(
                "denied",
                telegram_id=user_id,
                ok=False,
                result="вход: не администратор",
            )
            raise HTTPException(status_code=403, detail="не администратор")
        if config.settings.require_2fa:
            code = normalize_totp(body.totp)
            if not code:
                raise HTTPException(
                    status_code=401,
                    detail={
                        "code": "totp_required",
                        "message": "Введите код 2FA из приложения-аутентификатора",
                    },
                )
            client = request.client.host if request.client else "unknown"
            if not totp_limiter.allow(f"{client}:{user_id}"):
                record_audit(
                    "denied",
                    telegram_id=user_id,
                    ok=False,
                    result="вход: 2FA заблокирована лимитом",
                )
                raise HTTPException(
                    status_code=429,
                    detail={
                        "code": "totp_locked",
                        "message": "Слишком много попыток. Подождите минуту.",
                    },
                )
            if len(code) != 6 or not verify_totp(config.settings.totp_secret, code):
                record_audit(
                    "denied",
                    telegram_id=user_id,
                    ok=False,
                    result="вход: неверный код 2FA",
                )
                raise HTTPException(
                    status_code=401,
                    detail={
                        "code": "totp_invalid",
                        "message": "Неверный код 2FA",
                    },
                )
            if not totp_replay.allow(f"{user_id}:{code}"):
                record_audit(
                    "denied",
                    telegram_id=user_id,
                    ok=False,
                    result="вход: код 2FA уже использован",
                )
                raise HTTPException(
                    status_code=401,
                    detail={
                        "code": "totp_replay",
                        "message": "Этот код уже использован. Дождитесь следующего.",
                    },
                )
        init_key = "init:" + hashlib.sha256(body.init_data.encode()).hexdigest()
        if not init_replay.allow(init_key):
            record_audit(
                "denied",
                telegram_id=user_id,
                ok=False,
                result="вход: initData уже использован",
            )
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "init_replay",
                    "message": "Mini App уже авторизован — откройте его заново.",
                },
            )
        ttl = body.session_ttl or config.session_ttl
        if body.session_ttl and body.session_ttl not in SESSION_TTLS:
            raise HTTPException(status_code=400, detail="недопустимый срок сессии")
        jti = set_session_cookie(response, user_id, ttl, request=request)
        record_audit(
            "login",
            telegram_id=user_id,
            ok=True,
            result="mini-app",
            params={"app": "mini-app", "ttl": ttl},
        )
        return {
            "user": {
                "id": user_id,
                "name": str(user.get("first_name") or user.get("username") or ""),
            },
            "panel_enabled": config.settings.panel_enabled,
            "services": list(config.settings.services),
            "session_ttl": ttl,
            "csrf": csrf_token(config.secret, jti) if jti else "",
        }

    @app.get("/api/session/info")
    async def session_info(
        request: Request, user_id: int = Depends(current_user)
    ) -> dict[str, Any]:
        cookie = request.cookies.get(COOKIE_NAME, "")
        expires = cookie_expiry(config.secret, cookie) if cookie else None
        now = time.time()
        return {
            "expires_at": expires,
            "seconds_left": max(0, int((expires or now) - now)),
            "ttl_choices": list(SESSION_TTLS),
            "default_ttl": config.session_ttl,
        }

    @app.post("/api/session/ttl")
    async def session_ttl(
        request: Request,
        body: SessionTtl,
        response: Response,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        if body.ttl not in SESSION_TTLS:
            raise HTTPException(status_code=400, detail="недопустимый срок сессии")
        jti = set_session_cookie(response, user_id, body.ttl, request=request)
        return {
            "session_ttl": body.ttl,
            "csrf": csrf_token(config.secret, jti) if jti else "",
        }

    @app.get("/api/sessions")
    async def sessions(
        request: Request, user_id: int = Depends(current_user)
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not session_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        cookie = request.cookies.get(COOKIE_NAME, "")
        current_jti = cookie_jti(config.secret, cookie) if cookie else ""
        try:
            rows = await asyncio.to_thread(
                storage.list_webapp_sessions, user_id, SESSION_LIST_LIMIT
            )
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="сессии недоступны") from exc
        items = _safe_webapp_sessions(rows, config.secret, current_jti or "")
        return {"sessions": items, "count": len(items)}

    @app.post("/api/sessions/revoke")
    async def session_revoke(
        request: Request,
        body: SessionRevokeRequest,
        user_id: int = Depends(current_user),
    ) -> dict[str, bool]:
        client = request.client.host if request.client else "unknown"
        if not session_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        origin = request.headers.get("origin", "")
        if config.public_origin and origin and origin != config.public_origin:
            raise HTTPException(status_code=403, detail="чужой Origin")
        opaque = body.id.strip()
        if (
            len(opaque) < 16
            or len(opaque) > 64
            or any(char not in "0123456789abcdef" for char in opaque)
        ):
            raise HTTPException(status_code=400, detail="некорректный идентификатор")
        try:
            rows = await asyncio.to_thread(
                storage.list_webapp_sessions, user_id, SESSION_LIST_LIMIT * 2
            )
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="сессии недоступны") from exc
        target = ""
        for row in rows:
            jti = str(row["jti"])
            if hmac.compare_digest(
                session_opaque_id(config.secret, jti).encode("utf-8"),
                opaque.encode("utf-8"),
            ):
                target = jti
                break
        if not target:
            raise HTTPException(status_code=404, detail="сессия не найдена")
        try:
            storage.revoke_session(target, user_id=user_id)
            storage.prune_revoked_sessions(time.time() - 7 * 86400)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail="не удалось завершить сессию"
            ) from exc
        record_audit(
            "session_revoke",
            telegram_id=user_id,
            ok=True,
            result="mini-app",
            params={"app": "mini-app", "id": opaque},
        )
        return {"ok": True}

    def backup_guard(request: Request, user_id: int) -> None:
        client = request.client.host if request.client else "unknown"
        if not backup_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        origin = request.headers.get("origin", "")
        if config.public_origin and origin and origin != config.public_origin:
            raise HTTPException(status_code=403, detail="чужой Origin")

    @app.post("/api/backup/export")
    async def backup_export(
        request: Request,
        body: BackupExportRequest,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        backup_guard(request, user_id)
        if len(body.passphrase) < BACKUP_PASSPHRASE_MIN:
            raise HTTPException(status_code=400, detail="слишком короткий пароль")
        delivery = body.delivery.strip().lower()
        if delivery not in BACKUP_DELIVERY:
            raise HTTPException(status_code=400, detail="неизвестный способ сохранения")
        if delivery == "s3" and not s3_configured(config.settings):
            raise HTTPException(status_code=400, detail="S3-хранилище не настроено")
        try:
            dump = await asyncio.to_thread(analytics.snapshot_sql)
            payload = make_payload(dump, config.settings)
            content = await asyncio.to_thread(encrypt_payload, payload, body.passphrase)
        except BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="бэкап недоступен") from exc
        filename = "vpsentra-backup-" + time.strftime("%Y%m%d-%H%M%S") + ".json"
        destination = ""
        if delivery == "s3":
            key = s3_object_key(config.settings, filename)
            try:
                destination = await s3_put(
                    config.settings, key, content.encode("utf-8")
                )
            except BackupError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        elif delivery == "telegram":
            try:
                await telegram_send(config.settings, filename, content.encode("utf-8"))
            except BackupError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            destination = "telegram"
        record_audit(
            "backup_export",
            telegram_id=user_id,
            ok=True,
            result="mini-app",
            params={"app": "mini-app", "delivery": delivery},
        )
        result: dict[str, Any] = {
            "delivery": delivery,
            "filename": filename,
            "size": len(content),
        }
        if delivery in {"download", "clipboard", "screen"}:
            result["content"] = content
        if destination:
            result["destination"] = destination
        return result

    @app.post("/api/backup/import")
    async def backup_import(
        request: Request,
        body: BackupImportRequest,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        backup_guard(request, user_id)
        if body.dry_run and body.confirm:
            raise HTTPException(status_code=400, detail="несовместимые параметры")
        if not body.dry_run and not body.confirm:
            raise HTTPException(status_code=400, detail="нужно подтверждение")
        if len(body.passphrase) < BACKUP_PASSPHRASE_MIN or not body.data.strip():
            raise HTTPException(status_code=400, detail="некорректный запрос")
        try:
            payload = await asyncio.to_thread(
                decrypt_payload, body.data, body.passphrase
            )
            source = await asyncio.to_thread(load_dump, payload)
        except BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            counts = await asyncio.to_thread(table_counts, source)
            differences = config_diff(payload, config.settings)
            raw_created = payload.get("created_at", 0.0)
            created_at = (
                float(raw_created) if isinstance(raw_created, (int, float)) else 0.0
            )
            app_version = str(payload.get("app", ""))[:32]
            if body.dry_run:
                result: dict[str, Any] = {
                    "dry_run": True,
                    "counts": counts,
                    "config_diff": differences,
                    "created_at": created_at,
                    "app": app_version,
                }
            else:
                rows = await asyncio.to_thread(collect_restore_rows, source)
                if analytics is storage:
                    applied = await asyncio.to_thread(
                        storage.apply_backup_rows, rows, RESTORE_TABLES
                    )
                    result = {
                        "dry_run": False,
                        "applied": applied,
                        "config_diff": differences,
                        "created_at": created_at,
                        "app": app_version,
                    }
                else:
                    # База бота отдельная: Mini App только читает её, поэтому
                    # восстановление применяет бот через очередь в spool.
                    request_id = secrets.token_urlsafe(12)
                    spool = config.settings.update_spool_dir
                    queued_payload = {
                        "id": request_id,
                        "user_id": user_id,
                        "created_at": time.time(),
                        "app": app_version,
                        "rows": rows,
                    }
                    try:
                        await asyncio.to_thread(
                            write_restore_request, spool, request_id, queued_payload
                        )
                        await asyncio.to_thread(
                            write_restore_status,
                            spool,
                            request_id,
                            state="queued",
                            progress=5,
                            stage="Запрос создан",
                            detail="Бот применит состояние к своей базе.",
                            user_id=user_id,
                        )
                    except (OSError, ValueError) as exc:
                        raise HTTPException(
                            status_code=503,
                            detail="не удалось поставить восстановление в очередь",
                        ) from exc
                    result = {
                        "dry_run": False,
                        "queued": True,
                        "id": request_id,
                        "state": "queued",
                        "counts": counts,
                        "config_diff": differences,
                        "created_at": created_at,
                        "app": app_version,
                    }
        except HTTPException:
            raise
        except (BackupError, sqlite3.Error, KeyError) as exc:
            raise HTTPException(status_code=400, detail="бэкап неприменим") from exc
        finally:
            await asyncio.to_thread(source.close)
        counted = result.get("applied")
        if not isinstance(counted, dict):
            counted = result.get("counts")
        table_count = len(counted) if isinstance(counted, dict) else 0
        record_audit(
            "backup_import",
            telegram_id=user_id,
            ok=True,
            result="mini-app",
            params={
                "app": "mini-app",
                "dry_run": body.dry_run,
                "queued": bool(result.get("queued")),
                "tables": table_count,
            },
        )
        return result

    @app.get("/api/backup/import/status")
    async def backup_import_status(
        request: Request,
        request_id: str = Query(default="", alias="id"),
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        """Статус восстановления, которое применяет бот."""
        backup_guard(request, user_id)
        request_id = request_id.strip()
        if not valid_id(request_id):
            raise HTTPException(status_code=400, detail="некорректный запрос")
        spool = config.settings.update_spool_dir

        def gather() -> dict[str, Any] | None:
            status = read_restore_status(spool, request_id)
            if status is not None:
                owner = status.get("user_id")
                if owner is not None and owner != user_id and owner != 0:
                    return None
                return status
            pending = read_restore_request(spool, request_id)
            if pending is not None:
                if pending.get("user_id") != user_id:
                    return None
                return {
                    "id": request_id,
                    "state": "queued",
                    "progress": 5,
                    "stage": "Ожидает бота",
                    "detail": "Бот применит состояние к своей базе.",
                }
            return None

        status = await asyncio.to_thread(gather)
        if status is None:
            return {
                "id": request_id,
                "state": "unknown",
                "progress": 0,
                "stage": "Статус не найден",
                "detail": "Запрос устарел или уже завершён.",
            }
        payload = dict(status)
        payload["id"] = request_id
        if not isinstance(payload.get("applied"), dict):
            payload["applied"] = {}
        return payload

    def logout_current(request: Request, response: Response, user_id: int) -> None:
        revoke_current_session(request, user_id)
        delete_session_cookie(response)
        record_audit(
            "logout",
            telegram_id=user_id,
            ok=True,
            result="mini-app",
            params={"app": "mini-app"},
        )

    @app.post("/api/session/logout")
    async def session_logout(
        request: Request, response: Response, user_id: int = Depends(current_user)
    ) -> dict[str, bool]:
        logout_current(request, response, user_id)
        return {"ok": True}

    @app.post("/api/logout")
    async def logout(
        request: Request, response: Response, user_id: int = Depends(current_user)
    ) -> dict[str, bool]:
        logout_current(request, response, user_id)
        return {"ok": True}

    @app.get("/api/meta")
    async def meta(
        request: Request, user_id: int = Depends(current_user)
    ) -> dict[str, Any]:
        cookie = request.cookies.get(COOKIE_NAME, "")
        jti = cookie_jti(config.secret, cookie) if cookie else None
        return {
            "version": __version__,
            "language": config.settings.language,
            "panel_enabled": config.settings.panel_enabled,
            "services": list(config.settings.services),
            "require_2fa": config.settings.require_2fa,
            "terminal_origin": config.terminal_origin,
            "csrf": csrf_token(config.secret, jti) if jti else "",
            "diagnostics": {
                "panel_type": config.settings.panel_type,
                "panel_enabled": config.settings.panel_enabled,
                "panel_verify_tls": config.settings.panel_verify_tls,
                "expiring_soon_days": config.settings.expiring_soon_days,
                "thresholds": {
                    "cpu_warn": config.settings.cpu_warn,
                    "cpu_crit": config.settings.cpu_crit,
                    "mem_warn": config.settings.mem_warn,
                    "mem_crit": config.settings.mem_crit,
                    "disk_warn": config.settings.disk_warn,
                    "disk_crit": config.settings.disk_crit,
                },
                "checks": {
                    "tls": config.settings.check_tls,
                    "tls_hosts": list(config.settings.check_tls_hosts),
                    "http_urls": len(config.settings.check_http_urls),
                    "dns_hosts": list(config.settings.check_dns_hosts),
                    "backup_max_age_h": config.settings.check_backup_max_age_h,
                    "smart": config.settings.check_smart,
                },
                "alerts": {
                    "quiet_start": config.settings.alert_quiet_start,
                    "quiet_end": config.settings.alert_quiet_end,
                    "escalate_minutes": config.settings.alert_escalate_minutes,
                    "notify_recovery": config.settings.alert_notify_recovery,
                    "inbound_traffic_warn_gb": config.settings.inbound_traffic_warn_gb,
                    "inbound_traffic_crit_gb": config.settings.inbound_traffic_crit_gb,
                },
                "heartbeat": bool(config.settings.heartbeat_url),
                "update_check_interval": config.settings.update_check_interval,
            },
        }

    async def update_payload(*, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        cached = update_cache["value"]
        if not force and cached is not None and now - update_cache["at"] <= 900:
            return cast(dict[str, Any], cached)
        async with update_lock:
            now = time.monotonic()
            cached = update_cache["value"]
            if not force and cached is not None and now - update_cache["at"] <= 900:
                return cast(dict[str, Any], cached)
            info = await asyncio.to_thread(check_for_update)
            payload = {
                "current_version": info.current_version,
                "current_sha": info.current_short,
                "remote_sha": info.remote_short,
                "remote_version": info.remote_version,
                "remote_date": info.remote_date,
                "remote_message": info.remote_message,
                "update_available": info.update_available,
                "repo": info.repo,
                "error": info.error,
                "checked_at": time.time(),
            }
            update_cache["value"] = payload
            update_cache["at"] = time.monotonic()
            return payload

    @app.get("/api/update")
    async def update(
        request: Request,
        force: bool = False,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        """Проверка обновлений VPSentra без права что-либо устанавливать."""
        client = request.client.host if request.client else "unknown"
        if not update_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        return await update_payload(force=force)

    @app.post("/api/update/request")
    async def update_request(user_id: int = Depends(current_user)) -> dict[str, Any]:
        """Создаёт запрос: бот попросит админа подтвердить обновление."""
        info = await update_payload(force=True)
        if info.get("update_available") is not True:
            raise HTTPException(status_code=409, detail="обновление не найдено")
        request_id = secrets.token_urlsafe(12)
        payload = {
            "id": request_id,
            "user_id": user_id,
            "created_at": time.time(),
            "current_version": info.get("current_version", ""),
            "target_version": info.get("remote_version", ""),
            "target_sha": info.get("remote_sha", ""),
        }
        spool = config.settings.update_spool_dir
        await asyncio.to_thread(write_json, request_path(spool, request_id), payload)
        await asyncio.to_thread(
            write_status,
            spool,
            request_id,
            state="queued",
            progress=5,
            stage="Запрос создан",
            detail="Ожидаю подтверждения в Telegram.",
            target_sha=str(payload["target_sha"]),
            target_version=str(payload["target_version"]),
        )
        return {"id": request_id, "state": "queued", "progress": 5}

    @app.get("/api/update/status")
    async def update_status(
        request: str, user_id: int = Depends(current_user)
    ) -> dict[str, Any]:
        if not valid_id(request):
            raise HTTPException(status_code=400, detail="некорректный запрос")
        spool = config.settings.update_spool_dir
        status = await asyncio.to_thread(read_status, spool, request)
        if status is not None:
            return status
        pending = await asyncio.to_thread(read_json, request_path(spool, request))
        if pending is not None:
            return {
                "id": request,
                "state": "queued",
                "progress": 5,
                "stage": "Запрос создан",
                "detail": "Ожидаю подтверждения в Telegram.",
            }
        return {
            "id": request,
            "state": "unknown",
            "progress": 0,
            "stage": "Статус не найден",
            "detail": "Запрос устарел или уже завершён.",
        }

    @app.get("/api/update/requests")
    async def update_requests(
        request: Request,
        limit: int = 20,
        user_id: int = Depends(current_user),
    ) -> list[dict[str, Any]]:
        """Последние запросы обновления; только чтение и без секретов."""
        client = request.client.host if request.client else "unknown"
        if not update_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        limit = max(1, min(limit, 100))
        spool = config.settings.update_spool_dir

        def gather() -> list[dict[str, Any]]:
            def as_float(value: Any) -> float:
                try:
                    return float(value or 0.0)
                except (TypeError, ValueError):
                    return 0.0

            requests = {
                str(payload.get("id", "")): (path, payload)
                for path, payload in list_requests(spool, max_age=7 * 86400)
                if valid_id(str(payload.get("id", "")))
            }
            statuses = {
                str(payload.get("id", "")): payload
                for _path, payload in list_statuses(spool, max_age=7 * 86400)
                if valid_id(str(payload.get("id", "")))
            }
            entries: list[dict[str, Any]] = []
            for request_id in set(requests) | set(statuses):
                req_path, req = requests.get(request_id, (None, {}))
                status = statuses.get(request_id, {})
                state = str(status.get("state") or "queued")
                try:
                    progress = int(status.get("progress") or 5)
                except (TypeError, ValueError):
                    progress = 5
                created = as_float(req.get("created_at"))
                updated = as_float(status.get("updated_at"))
                if not created and req_path is not None:
                    try:
                        created = req_path.stat().st_mtime
                    except OSError:
                        created = 0.0
                if not updated:
                    updated = created
                entries.append(
                    cast(
                        dict[str, Any],
                        scrub_value(
                            {
                                "id": request_id,
                                "state": state,
                                "stage": str(status.get("stage") or "Запрос создан"),
                                "progress": max(0, min(100, progress)),
                                "detail": str(status.get("detail") or ""),
                                "current_version": str(
                                    req.get("current_version") or ""
                                ),
                                "target_version": str(
                                    status.get("target_version")
                                    or req.get("target_version")
                                    or ""
                                ),
                                "created_at": created,
                                "updated_at": updated,
                                "telegram_id": mask_telegram_id(req.get("user_id")),
                                "cancellable": state
                                in {"queued", "awaiting_confirmation"},
                            }
                        ),
                    )
                )
            entries.sort(
                key=lambda item: (
                    float(item["updated_at"]),
                    float(item["created_at"]),
                ),
                reverse=True,
            )
            return entries[:limit]

        return await asyncio.to_thread(gather)

    @app.post("/api/update/cancel")
    async def update_cancel(
        request: Request,
        body: UpdateCancelRequest,
        user_id: int = Depends(current_user),
    ) -> Any:
        """Отменяет запрос до подтверждения/старта; работает только со spool."""
        client = request.client.host if request.client else "unknown"
        if not update_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        origin = request.headers.get("origin", "")
        if config.public_origin and origin and origin != config.public_origin:
            raise HTTPException(status_code=403, detail="чужой Origin")
        request_id = body.id.strip()
        if not valid_id(request_id):
            raise HTTPException(status_code=400, detail="некорректный запрос")
        result = await asyncio.to_thread(
            cancel_request, config.settings.update_spool_dir, request_id
        )
        state = scrub_text(result.state)[:80]
        if not result.found:
            record_audit(
                "update_cancel",
                telegram_id=user_id,
                ok=False,
                result="запрос не найден",
            )
            return JSONResponse(
                status_code=404,
                content={"ok": False, "state": "unknown", "detail": "запрос не найден"},
            )
        if not result.cancelled:
            record_audit(
                "update_cancel",
                telegram_id=user_id,
                ok=False,
                result=f"нельзя отменить: {state}",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "state": state,
                    "detail": "обновление уже запущено или завершено",
                },
            )
        record_audit(
            "update_cancel",
            telegram_id=user_id,
            ok=True,
            result="отменено до запуска",
        )
        return {"ok": True, "state": state}

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metrics(request: Request) -> PlainTextResponse:
        token = config.settings.webapp_metrics_token
        if token:
            auth = request.headers.get("authorization", "")
            try:
                matched = hmac.compare_digest(
                    auth.encode("utf-8"), f"Bearer {token}".encode()
                )
            except (TypeError, UnicodeError):
                matched = False
            if not matched:
                raise HTTPException(status_code=401, detail="нужен токен метрик")
        else:
            # Без токена /metrics открыт только локальному Prometheus.
            # За обратным прокси loopback — это прокси, а не локальный клиент:
            # X-Forwarded-For/Forwarded приходит снаружи, и без токена нельзя.
            client = request.client.host if request.client else ""
            proxied = bool(
                request.headers.get("x-forwarded-for")
                or request.headers.get("forwarded")
            )
            if proxied or client not in {"127.0.0.1", "::1", "testclient", ""}:
                raise HTTPException(status_code=401, detail="нужен токен метрик")
        samples = await asyncio.to_thread(analytics.count_samples)
        pending = await asyncio.to_thread(analytics.count_pending_alerts)
        body = (
            "\n".join(
                (
                    "# HELP vpsentra_up VPSentra web process is alive",
                    "# TYPE vpsentra_up gauge",
                    "vpsentra_up 1",
                    "# HELP vpsentra_build_info Build information",
                    "# TYPE vpsentra_build_info gauge",
                    f'vpsentra_build_info{{version="{__version__}"}} 1',
                    "# HELP vpsentra_samples_total Stored metric samples",
                    "# TYPE vpsentra_samples_total gauge",
                    f"vpsentra_samples_total {samples}",
                    "# HELP vpsentra_alert_outbox_pending Pending alerts",
                    "# TYPE vpsentra_alert_outbox_pending gauge",
                    f"vpsentra_alert_outbox_pending {pending}",
                )
            )
            + "\n"
        )
        return PlainTextResponse(
            body, media_type="text/plain; version=0.0.4; charset=utf-8"
        )

    async def get_snapshot() -> tuple[Any, float]:
        now = time.monotonic()
        if snapshot_cache["value"] is not None and now - snapshot_cache["at"] <= 15:
            return snapshot_cache["value"], snapshot_cache["at"]
        # Single-flight: первый запрос собирает снимок, остальные ждут его,
        # а не запускают параллельно ещё несколько опросов панели/systemctl.
        async with snapshot_lock:
            now = time.monotonic()
            if snapshot_cache["value"] is None or now - snapshot_cache["at"] > 15:
                snapshot_cache["value"] = await monitor.snapshot()
                snapshot_cache["at"] = time.monotonic()
        return snapshot_cache["value"], snapshot_cache["at"]

    def read_bot_state() -> tuple[list[dict[str, Any]], dict[str, Any] | None, bool]:
        try:
            jobs = analytics.job_statuses()
            checkpoint = analytics.load_snapshot_checkpoint()
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            logger.warning("Не удалось прочитать базу бота для Mini App: %s", exc)
            return [], None, True
        return jobs, checkpoint, False

    @app.get("/api/status")
    async def status(user_id: int = Depends(current_user)) -> dict[str, Any]:
        jobs, checkpoint, bot_error = await asyncio.to_thread(read_bot_state)
        try:
            snapshot, at = await get_snapshot()
        except Exception as exc:  # noqa: BLE001 — переходим на снимок бота
            if checkpoint is None:
                raise HTTPException(
                    status_code=503, detail="снимок недоступен"
                ) from exc
            payload: dict[str, Any] = {
                key: checkpoint.get(key) for key in FRESHNESS_KEYS
            }
            raw_time = float(checkpoint.get("recorded_at") or 0.0)
            recorded = raw_time or None
            payload["age"] = (
                round(max(0.0, time.time() - recorded), 1) if recorded else None
            )
            reason = "живой снимок недоступен: монитор не ответил"
            payload["freshness"] = _freshness_payload(
                "bot_snapshot",
                recorded,
                jobs,
                config.settings.check_interval,
                error=reason,
                bot_error=bot_error,
            )
            return payload
        payload = _snapshot_json(snapshot, at)
        recorded = time.time() - (time.monotonic() - at)
        payload["freshness"] = _freshness_payload(
            "live",
            recorded,
            jobs,
            config.settings.check_interval,
            bot_error=bot_error,
        )
        return payload

    @app.get("/api/nodes")
    async def nodes(
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        """Обзор узлов: этот сервер и снимки удалённых агентов."""
        local: dict[str, Any] = {
            "node": config.settings.node_name,
            "source": "local",
            "online": True,
            "received_at": time.time(),
            "age_seconds": 0.0,
            "system": None,
            "services": {"total": 0, "active": 0, "down": []},
        }
        try:
            snapshot, _at = await get_snapshot()
            local = await asyncio.to_thread(local_node_row, config.settings, snapshot)
        except Exception as exc:  # noqa: BLE001 — без локального снимка узлы всё равно покажем
            logger.info("Узлы: живой снимок недоступен: %s", exc)
        try:
            remote = await asyncio.to_thread(storage.list_node_snapshots)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="узлы недоступны") from exc
        rows = await asyncio.to_thread(collect_node_rows, local, remote, time.time())
        return {
            "local": rows[0],
            "nodes": rows[1:],
            "offline_after": NODE_OFFLINE_SECONDS,
            "user": mask_telegram_id(user_id),
        }

    @app.get("/api/search")
    async def search(
        request: Request,
        q: str = "",
        limit: int = SEARCH_DEFAULT_LIMIT,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not search_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        query = _normalize_search_query(q)
        limit = max(1, min(limit, SEARCH_MAX_LIMIT))
        alerts_empty: dict[str, list[dict[str, Any]]] = {
            "states": [],
            "outbox": [],
            "mutes": [],
            "candidates": [],
            "feedback": [],
        }
        groups: dict[str, Any] = {
            "audit": [],
            "alerts": alerts_empty,
            "inbounds": [],
            "subscriptions": [],
        }
        if len(query) < SEARCH_MIN_QUERY:
            return {"query": query, "groups": groups, "total": 0, "limit": limit}

        def gather() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
            sources = [analytics] if analytics is storage else [analytics, storage]
            audit_rows: list[sqlite3.Row] = []
            for store in sources:
                audit_rows.extend(store.recent_audit(500))
            audit_rows.sort(
                key=lambda row: (float(row["ts"]), int(row["id"])), reverse=True
            )
            audit_hits: list[dict[str, Any]] = []
            for row in audit_rows:
                if _matches_query(query, row["action"], row["result"], row["params"]):
                    audit_hits.append(_audit_entry(row))
                    if len(audit_hits) >= limit:
                        break

            def select(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
                selected: list[dict[str, Any]] = []
                for row in rows:
                    if _matches_row(query, row):
                        selected.append(safe_row_json(row))
                        if len(selected) >= limit:
                            break
                return selected

            alerts_hits = {
                "states": select(analytics.list_alert_states(500)),
                "outbox": select(analytics.list_outbox(500)),
                "mutes": select(analytics.list_mutes(500)),
                "candidates": select(analytics.list_candidates(500)),
                "feedback": select(analytics.list_feedback(500)),
            }
            return audit_hits, alerts_hits

        try:
            snapshot, _ = await get_snapshot()
            audit_hits, alerts_hits = await asyncio.to_thread(gather)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="поиск недоступен") from exc
        inbounds: list[dict[str, Any]] = []
        for item in snapshot.inbounds:
            if _matches_query(query, item.remark, item.port, item.protocol):
                inbounds.append(_safe_snapshot_item(item))
                if len(inbounds) >= limit:
                    break
        subscriptions: list[dict[str, Any]] = []
        for item in snapshot.subscriptions:
            if _matches_query(query, item.email, item.inbound_remark, item.sub_id):
                subscriptions.append(_safe_snapshot_item(item))
                if len(subscriptions) >= limit:
                    break
        groups = {
            "audit": audit_hits,
            "alerts": alerts_hits,
            "inbounds": inbounds,
            "subscriptions": subscriptions,
        }
        total = (
            len(audit_hits)
            + sum(len(items) for items in alerts_hits.values())
            + len(inbounds)
            + len(subscriptions)
        )
        return {"query": query, "groups": groups, "total": total, "limit": limit}

    @app.post("/api/agent/snapshot")
    async def agent_snapshot(request: Request) -> dict[str, Any]:
        """Приём снимка от агента: свой токен, подпись, анти-повтор, лимит."""
        if not config.settings.agent_api_enabled:
            raise HTTPException(status_code=404, detail="приём агентов выключен")
        client = request.client.host if request.client else "unknown"
        moment = time.time()
        if not agent_ip_limiter.allow(client, now=moment):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        length = request.headers.get("content-length", "")
        if length and (not length.isdigit() or int(length) > AGENT_MAX_BODY):
            raise HTTPException(status_code=413, detail="слишком большой запрос")
        # Читаем потоково: запрос без Content-Length (chunked) не должен
        # сначала занять всю память, а только потом проверяться по лимиту.
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > AGENT_MAX_BODY:
                raise HTTPException(status_code=413, detail="слишком большой запрос")
            chunks.append(chunk)
        body = b"".join(chunks)
        header = request.headers.get("authorization", "")
        supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
        try:
            tokens = parse_agent_tokens(config.settings.agent_tokens)
        except ValueError:
            tokens = {}
        matched_node = ""
        matched_token = ""
        for node, token in tokens.items():
            try:
                same = bool(supplied) and hmac.compare_digest(
                    supplied.encode("utf-8"), token.encode("utf-8")
                )
            except (TypeError, UnicodeError):
                same = False
            if same:
                matched_node, matched_token = node, token
                break
        if not matched_node:
            _audit_agent(
                storage, "", ok=False, result="неверный или отсутствующий токен"
            )
            raise HTTPException(status_code=401, detail="неверный токен агента")
        if not agent_limiter.allow(f"node:{matched_node}", now=moment):
            _audit_agent(storage, matched_node, ok=False, result="лимит запросов")
            raise HTTPException(status_code=429, detail="слишком много запросов")
        error = verify_agent_request(matched_token, request.headers, body, now=moment)
        if error:
            _audit_agent(storage, matched_node, ok=False, result=error)
            raise HTTPException(status_code=401, detail=error)
        try:
            payload: Any = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            _audit_agent(storage, matched_node, ok=False, result="некорректный JSON")
            raise HTTPException(status_code=400, detail="некорректный JSON") from exc
        claimed = payload.get("node") if isinstance(payload, dict) else None
        if claimed and claimed != matched_node:
            _audit_agent(
                storage, matched_node, ok=False, result="узел не совпадает с токеном"
            )
            raise HTTPException(status_code=403, detail="узел не совпадает с токеном")
        try:
            snapshot = sanitize_agent_snapshot(
                payload, matched_node, received_at=moment
            )
        except ValueError as exc:
            _audit_agent(storage, matched_node, ok=False, result="некорректный снимок")
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        nonce = str(request.headers.get("x-vpsentra-nonce", "")).strip()
        try:
            fresh = await asyncio.to_thread(
                storage.claim_replay,
                f"agent:{matched_node}:{nonce}",
                AGENT_REPLAY_TTL,
            )
        except sqlite3.Error as exc:
            raise HTTPException(status_code=503, detail="состояние недоступно") from exc
        if not fresh:
            _audit_agent(storage, matched_node, ok=False, result="повтор запроса")
            raise HTTPException(status_code=409, detail="повтор запроса")
        try:
            await asyncio.to_thread(
                storage.set_node_snapshot, matched_node, snapshot, received_at=moment
            )
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail="не удалось сохранить снимок"
            ) from exc
        _audit_agent(
            storage, matched_node, ok=True, result=f"снимок принят: {len(body)} байт"
        )
        return {"ok": True, "node": matched_node, "received_at": moment}

    @app.get("/api/report")
    async def report(
        request: Request,
        format: str = "json",
        user_id: int = Depends(current_user),
    ) -> Any:
        client = request.client.host if request.client else "unknown"
        if not report_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        fmt = (format or "json").strip().lower()
        if fmt not in {"json", "csv"}:
            raise HTTPException(status_code=400, detail="недопустимый формат")

        def gather() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
            sources = [analytics] if analytics is storage else [analytics, storage]
            audit_rows: list[sqlite3.Row] = []
            for store in sources:
                audit_rows.extend(store.recent_audit(REPORT_ITEM_LIMIT))
            audit_rows.sort(
                key=lambda row: (float(row["ts"]), int(row["id"])), reverse=True
            )
            alerts_data = {
                "states": [
                    safe_row_json(row)
                    for row in analytics.list_alert_states(REPORT_ITEM_LIMIT)
                ],
                "outbox": [
                    safe_row_json(row)
                    for row in analytics.list_outbox(REPORT_ITEM_LIMIT)
                ],
                "mutes": [
                    safe_row_json(row)
                    for row in analytics.list_mutes(REPORT_ITEM_LIMIT)
                ],
                "candidates": [
                    safe_row_json(row)
                    for row in analytics.list_candidates(REPORT_ITEM_LIMIT)
                ],
                "feedback": [
                    safe_row_json(row)
                    for row in analytics.list_feedback(REPORT_ITEM_LIMIT)
                ],
            }
            return (
                [_audit_entry(row) for row in audit_rows[:REPORT_ITEM_LIMIT]],
                alerts_data,
            )

        try:
            snapshot, age = await get_snapshot()
            audit_rows, alerts_data = await asyncio.to_thread(gather)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="отчёт недоступен") from exc
        sections: dict[str, Any] = {
            "system": safe_value(asdict(snapshot.system)) if snapshot.system else None,
            "snapshot": _safe_snapshot_summary(snapshot, age),
            "audit": audit_rows,
            "alerts": alerts_data,
            "inbounds": [
                _safe_snapshot_item(item)
                for item in snapshot.inbounds[:REPORT_ITEM_LIMIT]
            ],
            "subscriptions": [
                _safe_snapshot_item(item)
                for item in snapshot.subscriptions[:REPORT_ITEM_LIMIT]
            ],
        }
        if fmt == "csv":
            return Response(
                content=_report_csv(sections).encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": (
                        'attachment; filename="vpsentra-report.csv"'
                    )
                },
            )
        return {
            "generated_at": time.time(),
            "version": __version__,
            "format": "json",
            "sections": sections,
            **sections,
        }

    @app.get("/api/logs")
    async def logs(
        request: Request,
        service: str,
        lines: int = 80,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not logs_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        if service not in config.settings.services:
            raise HTTPException(status_code=404, detail="служба не наблюдается")
        limit = max(10, min(lines, 200))

        def read() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [
                    "journalctl",
                    "-u",
                    service,
                    "-n",
                    str(limit),
                    "--no-pager",
                    "--output=short-iso",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

        try:
            proc = await asyncio.to_thread(read)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if proc.returncode != 0:
            raise HTTPException(
                status_code=502,
                detail=(proc.stderr or "journalctl недоступен").strip()[:300],
            )
        text = scrub_text(proc.stdout[-12000:])
        return {"service": service, "text": text, "lines": limit}

    @app.get("/api/history")
    async def history(
        request: Request,
        hours: int = 24,
        user_id: int = Depends(current_user),
    ) -> Any:
        client = request.client.host if request.client else "unknown"
        if not history_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        hours = max(1, min(hours, 720))
        try:
            rows = await asyncio.to_thread(
                analytics.get_series, time.time() - hours * 3600, hours
            )
        except (sqlite3.Error, OSError) as exc:
            logger.warning("История Mini App недоступна: %s", exc)
            raise HTTPException(status_code=503, detail="история недоступна") from exc
        return [dict(row) for row in rows]

    @app.get("/api/traffic")
    async def traffic_report(
        request: Request,
        hours: int = 48,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not traffic_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        hours = max(24, min(hours, 720))
        try:
            rows = await asyncio.to_thread(
                analytics.traffic_snapshots, time.time() - hours * 3600
            )
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail="аналитика трафика недоступна"
            ) from exc
        return build_traffic_report(rows, window_seconds=86400)

    @app.get("/api/alerts")
    async def alerts(
        request: Request,
        limit: int = 50,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not alerts_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        limit = max(1, min(limit, 100))

        def gather() -> dict[str, Any]:
            states = analytics.list_alert_states(500)
            outbox = analytics.list_outbox(500)
            mutes = analytics.list_mutes(500)
            candidates = analytics.list_candidates(limit)
            feedback = analytics.list_feedback(limit)
            pending = analytics.count_pending_alerts()
            counts = {"critical": 0, "warning": 0, "unknown": 0, "ok": 0}
            for row in states:
                key = str(row["state"])
                counts[key] = counts.get(key, 0) + 1
            return {
                "summary": {
                    **counts,
                    "muted": len(mutes),
                    "pending": pending,
                    "outbox_errors": sum(1 for row in outbox if row["last_error"]),
                    "candidates": len(candidates),
                },
                "states": [row_json(row) for row in states[:limit]],
                "outbox": [row_json(row) for row in outbox[:limit]],
                "mutes": [row_json(row) for row in mutes[:limit]],
                "candidates": [row_json(row) for row in candidates],
                "feedback": [row_json(row) for row in feedback],
            }

        try:
            return await asyncio.to_thread(gather)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="алерты недоступны") from exc

    @app.get("/api/incident")
    async def incident(
        request: Request,
        key: str = "",
        hours: int = 24,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        """Единая лента инцидента: всё, что относится к ключу правила.

        События отсортированы по убыванию ``ts`` (сначала свежие), чтобы
        первопричину было видно сразу под заголовком.
        """
        client = request.client.host if request.client else "unknown"
        if not incident_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        raw_key = key
        key = key.strip()
        if (
            not key
            or len(key) > INCIDENT_KEY_MAX
            or any(ord(char) < 32 for char in raw_key)
        ):
            raise HTTPException(status_code=400, detail="некорректный ключ алерта")
        hours = max(1, min(hours, INCIDENT_HOURS_MAX))
        now = time.time()
        since = now - hours * 3600

        def gather() -> dict[str, Any]:
            stores: list[tuple[Storage | LazyReadOnlyStorage, str]] = (
                [(analytics, "bot")]
                if analytics is storage
                else [(analytics, "bot"), (storage, "webapp")]
            )
            sections: dict[str, list[dict[str, Any]]] = {
                "states": [],
                "outbox": [],
                "mutes": [],
                "candidates": [],
                "feedback": [],
            }
            seen: dict[str, set[str]] = {name: set() for name in sections}

            def append(section: str, row: sqlite3.Row, ident: str) -> None:
                item = row_json(row)
                marker = str(item.get(ident) or "")
                if marker and marker in seen[section]:
                    return
                if marker:
                    seen[section].add(marker)
                sections[section].append(item)

            for store, _source in stores:
                for row in store.list_alert_states(500):
                    if str(row["key"]) == key:
                        append("states", row, "key")
                for row in store.list_outbox(500):
                    if str(row["state_key"]) == key:
                        append("outbox", row, "id")
                for row in store.list_mutes(500, active_only=False):
                    if str(row["key"]) == key:
                        append("mutes", row, "key")
                for row in store.list_candidates(500):
                    if str(row["key"]) == key:
                        append("candidates", row, "key")
                for row in store.list_feedback(500):
                    if str(row["key"]) == key:
                        append("feedback", row, "key")

            audit: list[dict[str, Any]] = []
            for store, source in stores:
                for row in store.recent_audit(INCIDENT_AUDIT_LIMIT):
                    ts = float(row["ts"])
                    if ts < since or ts > now:
                        continue
                    if not _incident_matches(
                        key,
                        str(row["action"] or ""),
                        row["params"],
                        row["result"],
                    ):
                        continue
                    audit.append(_incident_audit_entry(row, source))
            audit.sort(key=lambda item: (-float(item["ts"]), int(item["id"])))

            series = analytics.get_series(since, min(hours, INCIDENT_METRICS_LIMIT))
            if len(series) > INCIDENT_METRICS_LIMIT:
                step = (
                    len(series) + INCIDENT_METRICS_LIMIT - 1
                ) // INCIDENT_METRICS_LIMIT
                series = series[::step][:INCIDENT_METRICS_LIMIT]
            metrics: list[dict[str, Any]] = []
            for row in series:
                values = _numeric_fields(row)
                values.pop("bucket", None)
                bucket = min(now, max(since, float(row["bucket"])))
                metrics.append({"ts": round(bucket, 1), "values": values})

            return {
                "alert": {"key": key, **sections},
                "metrics": metrics,
                "audit": audit[:INCIDENT_AUDIT_LIMIT],
            }

        try:
            data = await asyncio.to_thread(gather)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail="лента инцидента недоступна"
            ) from exc

        terminal: dict[str, Any] = {
            "available": False,
            "error": "",
            "sessions": [],
            "audit": [],
        }
        if config.terminal_origin:
            try:
                payload = await terminal_admin_call(
                    "GET",
                    "/api/admin/sessions",
                    secret=config.settings.telegram_token,
                    base_url=config.terminal_admin_base,
                )
                terminal["sessions"] = _safe_terminal_sessions(payload, config.secret)
            except Exception as exc:
                logger.warning(
                    "Не удалось прочитать сессии терминала: %s", type(exc).__name__
                )
                terminal["error"] = "сессии терминала недоступны"
            try:
                payload = await terminal_admin_call(
                    "GET",
                    f"/api/admin/audit?limit={INCIDENT_AUDIT_LIMIT}",
                    secret=config.settings.telegram_token,
                    base_url=config.terminal_admin_base,
                )
                terminal["audit"] = [
                    {**entry, "source": "terminal"}
                    for entry in _safe_terminal_audit(payload)
                    if since <= entry["ts"] <= now
                    and _incident_matches(
                        key, entry["action"], entry["params"], entry["result"]
                    )
                ][:INCIDENT_AUDIT_LIMIT]
            except Exception as exc:
                logger.warning(
                    "Не удалось прочитать журнал терминала: %s", type(exc).__name__
                )
                terminal["error"] = terminal["error"] or "журнал терминала недоступен"
            terminal["available"] = bool(terminal["error"] == "")

        events: list[dict[str, Any]] = []
        for item in data["alert"]["states"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("changed_at")),
                    "alert",
                    str(item.get("key") or key),
                    {
                        "state": item.get("state"),
                        "changed_at": item.get("changed_at"),
                        "notified_at": item.get("notified_at"),
                        "escalated": item.get("escalated"),
                    },
                )
            )
        for item in data["alert"]["outbox"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("created_at")),
                    "outbox",
                    str(item.get("title") or key),
                    {
                        "state_key": item.get("state_key"),
                        "severity": item.get("severity"),
                        "detail": item.get("detail"),
                        "resolve": item.get("resolve"),
                        "attempts": item.get("attempts"),
                        "sent_at": item.get("sent_at"),
                        "last_error": item.get("last_error"),
                    },
                )
            )
        for item in data["alert"]["mutes"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("until")),
                    "mute",
                    str(item.get("key") or key),
                    {"state": item.get("state"), "until": item.get("until")},
                )
            )
        for item in data["alert"]["candidates"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("updated_at")),
                    "candidate",
                    str(item.get("key") or key),
                    {
                        "state": item.get("state"),
                        "seen": item.get("seen"),
                        "first_seen": item.get("first_seen"),
                    },
                )
            )
        for item in data["alert"]["feedback"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("last_false_positive_at")),
                    "feedback",
                    str(item.get("key") or key),
                    {"false_positive_count": item.get("false_positive_count")},
                )
            )
        for item in data["metrics"]:
            values = item["values"]
            lead = ", ".join(
                f"{name}={value}" for name, value in list(values.items())[:3]
            )
            events.append(
                _incident_event(
                    item["ts"],
                    "metric",
                    lead or "metrics",
                    values,
                )
            )
        for item in data["audit"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("ts")),
                    "audit",
                    str(item.get("action") or "audit"),
                    {
                        "source": item.get("source"),
                        "telegram_id": item.get("telegram_id"),
                        "ok": item.get("ok"),
                        "params": item.get("params"),
                        "result": item.get("result"),
                    },
                )
            )
        for item in terminal["sessions"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("opened_at")),
                    "terminal",
                    f"terminal · {item.get('telegram_id')}",
                    {
                        "id": item.get("id"),
                        "root": item.get("root"),
                        "client": item.get("client"),
                        "opened_at": item.get("opened_at"),
                        "age": item.get("age"),
                    },
                )
            )
        for item in terminal["audit"]:
            events.append(
                _incident_event(
                    _incident_ts(item.get("ts")),
                    "audit",
                    str(item.get("action") or "audit"),
                    {
                        "source": item.get("source"),
                        "telegram_id": item.get("telegram_id"),
                        "ok": item.get("ok"),
                        "params": item.get("params"),
                        "result": item.get("result"),
                    },
                )
            )
        events.sort(key=lambda item: (-item["ts"], item["type"], item["title"]))
        events = events[:INCIDENT_TIMELINE_LIMIT]

        summary = {
            "key": key,
            "hours": hours,
            "since": since,
            "until": now,
            "order": "desc",
            "events": len(events),
            "alerts": sum(
                len(data["alert"][name])
                for name in ("states", "outbox", "mutes", "candidates", "feedback")
            ),
            "metrics": len(data["metrics"]),
            "audit": len(data["audit"]) + len(terminal["audit"]),
            "terminal_sessions": len(terminal["sessions"]),
            "terminal_available": terminal["available"],
        }
        return {
            **data,
            "terminal": terminal,
            "timeline": events,
            "summary": summary,
        }

    @app.get("/api/audit")
    async def audit(
        request: Request,
        only: str = "all",
        action: str = "",
        actor: int | None = None,
        limit: int = 50,
        offset: int = 0,
        user_id: int = Depends(current_user),
    ) -> list[dict[str, Any]]:
        client = request.client.host if request.client else "unknown"
        if not audit_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        if only not in {"all", "denied", "actions"}:
            raise HTTPException(status_code=400, detail="недопустимый фильтр")
        limit = max(1, min(limit, 200))
        offset = max(0, min(offset, 100_000))
        action = (action or "").strip()[:80]
        mode = "" if only == "all" else only

        def fetch(store: Storage | LazyReadOnlyStorage) -> list[sqlite3.Row]:
            return store.recent_audit(
                limit + offset,
                only=mode,
                action=action,
                actor=actor,
                offset=0,
            )

        sources = [analytics] if analytics is storage else [analytics, storage]
        rows: list[sqlite3.Row] = []
        for store in sources:
            try:
                rows.extend(await asyncio.to_thread(fetch, store))
            except (sqlite3.Error, OSError) as exc:
                raise HTTPException(
                    status_code=503, detail="журнал аудита недоступен"
                ) from exc
        rows.sort(key=lambda row: (float(row["ts"]), int(row["id"])), reverse=True)
        return [audit_json(row) for row in rows[offset : offset + limit]]

    @app.get("/api/terminal/sessions")
    async def terminal_sessions(
        request: Request, user_id: int = Depends(current_user)
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not terminal_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        if not config.terminal_origin:
            raise HTTPException(status_code=404, detail="терминал не настроен")
        payload = await terminal_admin_call(
            "GET",
            "/api/admin/sessions",
            secret=config.settings.telegram_token,
            base_url=config.terminal_admin_base,
        )
        sessions_out = _safe_terminal_sessions(payload, config.secret)
        return {"sessions": sessions_out, "count": len(sessions_out)}

    @app.post("/api/terminal/sessions/terminate")
    async def terminal_terminate(
        request: Request,
        body: TerminalTerminateRequest,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not terminal_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        if not config.terminal_origin:
            raise HTTPException(status_code=404, detail="терминал не настроен")
        origin = request.headers.get("origin", "")
        if config.public_origin and origin and origin != config.public_origin:
            raise HTTPException(status_code=403, detail="чужой Origin")
        opaque = body.id.strip()
        if not opaque or len(opaque) < 16 or len(opaque) > 64:
            raise HTTPException(status_code=400, detail="некорректный идентификатор")
        payload = await terminal_admin_call(
            "GET",
            "/api/admin/sessions",
            secret=config.settings.telegram_token,
            base_url=config.terminal_admin_base,
        )
        raw = payload.get("sessions", []) if isinstance(payload, dict) else []
        target_id: int | None = None
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                candidate = int(item.get("user_id", 0))
            except (TypeError, ValueError):
                continue
            if candidate > 0 and hmac.compare_digest(
                terminal_session_id(config.secret, candidate).encode("utf-8"),
                opaque.encode("utf-8"),
            ):
                target_id = candidate
                break
        if target_id is None:
            raise HTTPException(status_code=404, detail="сессия не найдена")
        terminate_body = json.dumps(
            {"user_id": target_id, "actor_id": user_id},
            separators=(",", ":"),
        ).encode()
        result = await terminal_admin_call(
            "POST",
            "/api/admin/sessions/terminate",
            secret=config.settings.telegram_token,
            body=terminate_body,
            base_url=config.terminal_admin_base,
        )
        return {"ok": bool(result.get("ok")) if isinstance(result, dict) else True}

    @app.get("/api/terminal/audit")
    async def terminal_audit(
        request: Request,
        limit: int = 50,
        user_id: int = Depends(current_user),
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        if not terminal_limiter.allow(f"{client}:{user_id}"):
            raise HTTPException(status_code=429, detail="слишком много запросов")
        if not config.terminal_origin:
            raise HTTPException(status_code=404, detail="терминал не настроен")
        limit = max(1, min(limit, 100))
        payload = await terminal_admin_call(
            "GET",
            f"/api/admin/audit?limit={limit}",
            secret=config.settings.telegram_token,
            base_url=config.terminal_admin_base,
        )
        entries = _safe_terminal_audit(payload)
        return {"entries": entries, "count": len(entries)}

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index() -> HTMLResponse:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        html = html.replace("__VERSION__", __version__)
        return HTMLResponse(
            html,
            headers={
                "Cache-Control": "no-store, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
                "X-VPSentra-Version": __version__,
            },
        )

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


def create_app_from_env() -> FastAPI:
    return create_app(WebAppConfig.load())
