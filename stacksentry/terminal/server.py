"""Веб-терминал: FastAPI + PTY + WebSocket.

Сервис запускается отдельным пользователем (stacksentry-term) и по умолчанию
слушает только 127.0.0.1. Root-режим (`sudo -n /bin/bash -l`) выключен, пока
явно не разрешён в terminal.env и sudoers.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import hmac
import json
import logging
import math
import os
import pty
import signal
import sqlite3
import struct
import termios
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import segno
from fastapi import (
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from ..storage import Storage
from ..totp import normalize_totp
from .admin import (
    ADMIN_CLOCK_SKEW,
    ADMIN_MAX_BODY,
    ADMIN_NONCE_HEADER,
    ADMIN_SIG_HEADER,
    ADMIN_TS_HEADER,
    admin_signing_string,
)
from .auth import (
    AuthError,
    CodeChallengeStore,
    RateLimiter,
    ReplayGuard,
    TicketStore,
    validate_init_data,
    verify_totp,
)
from .config import TerminalSettings

logger = logging.getLogger("stacksentry.terminal")
STATIC_DIR = Path(__file__).resolve().parent / "static"
TICKET_COOKIE = "stacksentry_terminal"


async def send_challenge_code(settings: TerminalSettings, code: str) -> None:
    """Доставляет одноразовый код в Telegram админам — бесплатно, без SMS-шлюза."""
    url = f"https://api.telegram.org/bot{settings.bot_token}/sendMessage"
    text = (
        f"StackSentry: код для входа в терминал — {code}. "
        "Никому не передавайте его; он одноразовый."
    )
    async with httpx.AsyncClient(timeout=5.0) as client:
        for admin_id in settings.admin_ids:
            response = await client.post(url, json={"chat_id": admin_id, "text": text})
            response.raise_for_status()


MAX_AUTH_BODY = 64 * 1024
#: Один кадр терминала — это нажатия/вставка, а не файл. Ограничиваем, чтобы
#: клиент не мог заставить сервер держать в памяти гигабайты.
MAX_FRAME = 64 * 1024


class SessionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    init_data: str = Field(default="", alias="initData", max_length=8192)
    token: str = Field(default="", max_length=512)
    challenge: str = Field(default="", max_length=16)
    totp: str = Field(default="", max_length=32)
    root: bool = False


class AdminTerminateRequest(BaseModel):
    user_id: int
    actor_id: int


class SetupRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    init_data: str = Field(default="", alias="initData", max_length=8192)


def _security_headers(
    response: JSONResponse | Any,
    *,
    frame_ancestors: str = "'self' https://web.telegram.org https://*.telegram.org",
) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
        f"form-action 'self'; frame-ancestors {frame_ancestors}"
    )


def _origin_allowed(origin: str, settings: TerminalSettings) -> bool:
    if settings.public_origin:
        return origin == settings.public_origin
    return origin in {
        f"http://127.0.0.1:{settings.port}",
        f"http://localhost:{settings.port}",
    }


def _allowed_parent_origins(settings: TerminalSettings) -> list[str]:
    origins: list[str] = []
    for raw in settings.frame_ancestors.replace(",", " ").split():
        token = raw.strip().strip("'\"")
        if not token or token in {"'self'", "self", "'none'", "none"}:
            continue
        if token.startswith(("http://", "https://")):
            origins.append(token)
    return sorted(set(origins))


def _resize(fd: int, cols: int, rows: int) -> None:
    cols = max(20, min(int(cols), 500))
    rows = max(5, min(int(rows), 300))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def terminal_command(settings: TerminalSettings, *, root: bool) -> list[str]:
    """Команда оболочки: локальный PTY или SSH с ключом терминала.

    Без SSH-ключа обычная сессия запускается в отдельном пользователе
    ``stacksentry-shell`` — у него нет sudo-правила на root. Root-сессия
    всегда требует явного разрешения и свежего TOTP.
    """
    if root:
        remote = ["sudo", "-n", "/bin/bash", "-l"]
    else:
        remote = [
            "sudo",
            "-n",
            "-u",
            settings.shell_user,
            "-H",
            "/bin/bash",
            "-l",
        ]
    if not settings.ssh_key:
        return remote
    return [
        "ssh",
        "-tt",
        "-i",
        settings.ssh_key,
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        f"UserKnownHostsFile={settings.ssh_known_hosts}",
        "-p",
        str(settings.ssh_port),
        f"{settings.ssh_user}@{settings.ssh_host}",
        *remote,
    ]


async def _bridge(ws: WebSocket, settings: TerminalSettings, *, root: bool) -> None:
    master, slave = pty.openpty()
    command = terminal_command(settings, root=root)
    # Не наследуем окружение сервиса: там TELEGRAM_BOT_TOKEN, TOTP и
    # TERMINAL_ACCESS_TOKEN. Ребёнку достаточно PATH/TERM/LANG/HOME/USER.
    env = {
        "PATH": os.environ.get(
            "PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        ),
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
        "HOME": os.environ.get("HOME", "/var/lib/stacksentry-term"),
    }
    for name in ("USER", "LOGNAME", "SHELL"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        start_new_session=True,
    )
    os.close(slave)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def on_readable() -> None:
        try:
            data = os.read(master, 65536)
        except OSError:
            data = b""
        queue.put_nowait(data or None)

    loop.add_reader(master, on_readable)

    async def pump() -> None:
        while True:
            data = await queue.get()
            if data is None:
                return
            await ws.send_bytes(data)

    async def receive() -> None:
        async for message in ws.iter_text():
            if len(message) > MAX_FRAME:
                logger.warning("terminal: кадр %d байт отклонён", len(message))
                return
            if message.startswith("{"):
                try:
                    payload = json.loads(message)
                except ValueError:
                    payload = {}
                if payload.get("type") == "resize":
                    _resize(
                        master,
                        int(payload.get("cols", 80)),
                        int(payload.get("rows", 24)),
                    )
                    continue
            os.write(master, message.encode())

    tasks = [asyncio.create_task(pump()), asyncio.create_task(receive())]
    try:
        done, pending = await asyncio.wait(
            tasks,
            timeout=settings.idle_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in done:
            with suppress(BaseException):
                task.result()
    finally:
        loop.remove_reader(master)
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        with suppress(BaseException):
            await asyncio.wait_for(process.wait(), timeout=3)
        with suppress(OSError):
            os.close(master)


def create_app(settings: TerminalSettings) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    tickets = TicketStore(settings.secret, ttl=settings.session_ttl)
    limiter = RateLimiter(limit=5, window=60.0)
    preauth_limiter = RateLimiter(limit=20, window=60.0)
    challenges = CodeChallengeStore()
    replay_store = Storage(Path(settings.replay_db)) if settings.replay_db else None
    claim = replay_store.claim_replay if replay_store is not None else None
    app.state.replay_store = replay_store
    replay = ReplayGuard(ttl=120.0, claim=claim)

    @dataclass(slots=True)
    class ActiveSession:
        ws: WebSocket
        user_id: int
        root: bool
        opened_at: float
        client: str

    sessions: dict[int, ActiveSession] = {}
    admin_replay = ReplayGuard(ttl=ADMIN_CLOCK_SKEW * 2, claim=claim)

    def record_audit(
        action: str,
        *,
        user_id: int | None,
        ok: bool,
        result: str,
        params: dict[str, Any] | None = None,
    ) -> None:
        if replay_store is None:
            return
        try:
            replay_store.audit(
                action,
                telegram_id=user_id,
                params=params,
                ok=ok,
                result=result,
            )
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Не удалось записать вход терминала в журнал: %s", exc)

    def enrolled_path() -> Path | None:
        if settings.totp_enrolled_file:
            return Path(settings.totp_enrolled_file)
        # Старые установки: отметка рядом с durable replay DB.
        if settings.replay_db:
            return Path(settings.replay_db).with_name("totp-enrolled")
        return None

    def totp_enrolled() -> bool:
        path = enrolled_path()
        return path is not None and path.exists()

    def mark_totp_enrolled() -> None:
        target = enrolled_path()
        if target is None:
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(int(time.time())), encoding="utf-8")
            target.chmod(0o600)
        except OSError as exc:
            logger.warning("не удалось сохранить отметку TOTP-настройки: %s", exc)

    async def verify_admin(request: Request) -> bytes:
        client = request.client.host if request.client else ""
        if client not in {"127.0.0.1", "::1", "testclient"}:
            raise HTTPException(status_code=403, detail="только loopback")
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > ADMIN_MAX_BODY:
            raise HTTPException(status_code=413, detail="слишком большой запрос")
        stamp = request.headers.get(ADMIN_TS_HEADER, "").strip()
        nonce = request.headers.get(ADMIN_NONCE_HEADER, "").strip()
        supplied = request.headers.get(ADMIN_SIG_HEADER, "").strip()
        try:
            moment = float(stamp)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail="неверное время") from exc
        if not math.isfinite(moment) or abs(time.time() - moment) > ADMIN_CLOCK_SKEW:
            raise HTTPException(status_code=401, detail="устаревшая подпись")
        if (
            not nonce
            or len(nonce) > 128
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in nonce)
        ):
            raise HTTPException(status_code=401, detail="неверный nonce")
        body = await request.body()
        if len(body) > ADMIN_MAX_BODY:
            raise HTTPException(status_code=413, detail="слишком большой запрос")
        query = request.url.query
        path_query = request.url.path + (f"?{query}" if query else "")
        message = admin_signing_string(request.method, path_query, stamp, nonce, body)
        expected = hmac.new(
            settings.bot_token.encode(), message.encode(), hashlib.sha256
        ).hexdigest()
        try:
            matched = hmac.compare_digest(expected.encode(), supplied.encode())
        except (TypeError, UnicodeError):
            matched = False
        if not matched:
            raise HTTPException(status_code=401, detail="подпись не совпала")
        if not admin_replay.allow(f"admin:{nonce}"):
            raise HTTPException(status_code=401, detail="повторный запрос")
        return body

    @app.get("/api/admin/sessions")
    async def admin_sessions(request: Request) -> dict[str, Any]:
        await verify_admin(request)
        now = time.time()
        return {
            "sessions": [
                {
                    "user_id": item.user_id,
                    "root": item.root,
                    "opened_at": item.opened_at,
                    "client": item.client,
                    "age": max(0.0, round(now - item.opened_at, 1)),
                }
                for item in sessions.values()
            ]
        }

    @app.post("/api/admin/sessions/terminate")
    async def admin_terminate(request: Request) -> dict[str, Any]:
        body = await verify_admin(request)
        try:
            payload = AdminTerminateRequest.model_validate_json(body or b"{}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="некорректный запрос") from exc
        actor_id = payload.actor_id
        target = payload.user_id
        if actor_id not in settings.admin_ids:
            raise HTTPException(status_code=403, detail="не администратор")
        active = sessions.get(target)
        if active is None:
            record_audit(
                "terminal_terminate",
                user_id=actor_id,
                ok=False,
                result="терминал: сессия не найдена",
                params={
                    "app": "terminal",
                    "actor_id": actor_id,
                    "target_user_id": target,
                },
            )
            raise HTTPException(status_code=404, detail="сессия не найдена")
        record_audit(
            "terminal_terminate",
            user_id=actor_id,
            ok=True,
            result="терминал: сессия завершена",
            params={
                "app": "terminal",
                "actor_id": actor_id,
                "target_user_id": target,
            },
        )
        with suppress(BaseException):
            await active.ws.close(code=1000)
        return {"ok": True, "terminated": True}

    @app.get("/api/admin/audit")
    async def admin_audit(request: Request, limit: int = 50) -> dict[str, Any]:
        await verify_admin(request)
        if replay_store is None:
            return {"entries": []}
        limit = max(1, min(limit, 200))
        try:
            rows = replay_store.recent_audit(limit)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail="аудит недоступен") from exc
        entries: list[dict[str, Any]] = []
        for row in rows:
            raw_params = row["params"]
            params: Any = raw_params
            if isinstance(raw_params, str) and raw_params:
                try:
                    params = json.loads(raw_params)
                except ValueError:
                    params = raw_params
            entries.append(
                {
                    "id": int(row["id"]),
                    "ts": float(row["ts"]),
                    "telegram_id": row["telegram_id"],
                    "action": str(row["action"]),
                    "ok": bool(row["ok"]),
                    "params": params,
                    "result": row["result"],
                }
            )
        return {"entries": entries}

    @app.middleware("http")
    async def headers(request: Request, call_next: Any) -> Any:
        if request.method == "POST" and request.url.path in {
            "/api/session",
            "/api/setup",
        }:
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > MAX_AUTH_BODY:
                return JSONResponse(
                    {"detail": "слишком большой запрос"}, status_code=413
                )
        response = await call_next(request)
        _security_headers(response, frame_ancestors=settings.frame_ancestors)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        # Фронтенду нужны root/setup, но посторонним эти данные не отдаём:
        # иначе сервис превращается в разведку конфигурации.
        client = request.client.host if request.client else ""
        origin = request.headers.get("origin", "")
        parent_origins = _allowed_parent_origins(settings)
        trusted = client in {"127.0.0.1", "::1", "testclient"} or bool(
            origin and _origin_allowed(origin, settings)
        )
        if not trusted:
            return {"ok": True, "parent_origins": parent_origins}
        return {
            "ok": True,
            "parent_origins": parent_origins,
            "root": settings.allow_root,
            "ssh": bool(settings.ssh_key),
            "totp": True,
            "setup": enrolled_path() is not None and not totp_enrolled(),
        }

    @app.post("/api/setup")
    async def setup(request: Request, body: SetupRequest) -> dict[str, Any]:
        """Одноразовая выдача QR для терминала после проверки Telegram initData."""
        client = request.client.host if request.client else "unknown"
        if not preauth_limiter.allow(client):
            raise HTTPException(status_code=429, detail="слишком много попыток")
        origin = request.headers.get("origin", "")
        if origin and not _origin_allowed(origin, settings):
            raise HTTPException(status_code=403, detail="чужой Origin")
        if enrolled_path() is None:
            raise HTTPException(status_code=404, detail="настройка недоступна")
        if totp_enrolled():
            raise HTTPException(status_code=403, detail="TOTP уже настроен")
        try:
            user = validate_init_data(body.init_data, settings.bot_token, max_age=120)
            user_id = int(user["id"])
        except (AuthError, KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        if user_id not in settings.admin_ids:
            raise HTTPException(status_code=403, detail="не администратор")
        label = quote("StackSentry:terminal", safe=":")
        uri = (
            f"otpauth://totp/{label}?secret={settings.totp_secret}"
            "&issuer=StackSentry&algorithm=SHA1&digits=6&period=30"
        )
        svg = segno.make(uri, error="m").svg_inline(scale=5, border=2, omitsize=True)
        return {"secret": settings.totp_secret, "otpauth": uri, "qr_svg": svg}

    @app.post("/api/challenge")
    async def challenge(request: Request) -> dict[str, Any]:
        """Бесплатная альтернатива токену из terminal.env: код в Telegram."""
        client = request.client.host if request.client else "unknown"
        origin = request.headers.get("origin", "")
        if origin and not _origin_allowed(origin, settings):
            raise HTTPException(status_code=403, detail="чужой Origin")
        if not preauth_limiter.allow(client) or not challenges.allow(client):
            raise HTTPException(status_code=429, detail="слишком много попыток")
        code = challenges.issue(client)
        try:
            await send_challenge_code(settings, code)
        except (httpx.HTTPError, OSError) as exc:
            challenges.cancel(client, code)
            logger.warning(
                "не удалось доставить код в Telegram: %s", type(exc).__name__
            )
            raise HTTPException(
                status_code=502, detail="не удалось отправить код"
            ) from exc
        record_audit("challenge", user_id=None, ok=True, result="код в Telegram")
        return {"sent": True, "expires_in": int(challenges.ttl)}

    @app.post("/api/session")
    async def session(
        request: Request, body: SessionRequest, response: Response
    ) -> dict[str, Any]:
        client = request.client.host if request.client else "unknown"
        # Лимит до проверки подписи/TOTP: не даём перебирать и жечь HMAC.
        if not preauth_limiter.allow(client):
            record_audit(
                "denied",
                user_id=None,
                ok=False,
                result="терминал: слишком много попыток",
            )
            raise HTTPException(status_code=429, detail="слишком много попыток")
        origin = request.headers.get("origin", "")
        if settings.public_origin and origin and origin != settings.public_origin:
            record_audit(
                "denied", user_id=None, ok=False, result="терминал: чужой Origin"
            )
            raise HTTPException(status_code=403, detail="чужой Origin")
        user_id: int | None = None
        name = ""
        try:
            if body.init_data:
                user = validate_init_data(body.init_data, settings.bot_token)
                user_id = int(user["id"])
                name = str(user.get("first_name") or user.get("username") or "")
            elif body.token:
                if not settings.access_token or not hmac.compare_digest(
                    body.token, settings.access_token
                ):
                    raise AuthError("access token неверен")
                user_id = settings.access_user
                name = "token"
            elif body.challenge:
                user_id = settings.access_user
                name = "challenge"
            else:
                # При прямом открытии (не из Telegram) токен не нужен: TOTP
                # уже подтверждает владельца, а access token остаётся
                # дополнительным фактором для тех, кто решил его использовать.
                user_id = settings.access_user
                name = "totp"
            if user_id not in settings.admin_ids:
                raise AuthError("пользователь не администратор")
            if not limiter.allow(f"{client}:{user_id}"):
                raise HTTPException(status_code=429, detail="слишком много попыток")
            code = normalize_totp(body.totp)
            if not verify_totp(settings.totp_secret, code):
                raise AuthError("неверный код TOTP")
            if body.root and not settings.allow_root:
                raise AuthError("root-терминал выключен")
            if not replay.allow(f"{user_id}:{code}"):
                raise AuthError("этот код TOTP уже использован")
            if body.challenge:
                challenges.verify(body.challenge)
            ticket = tickets.issue(user_id, root=body.root and settings.allow_root)
            mark_totp_enrolled()
        except AuthError as exc:
            record_audit(
                "denied",
                user_id=user_id,
                ok=False,
                result=f"терминал: {exc}",
            )
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        response.set_cookie(
            TICKET_COOKIE,
            ticket,
            max_age=settings.session_ttl,
            httponly=True,
            secure=bool(settings.public_origin),
            samesite="none" if settings.public_origin else "lax",
            path="/ws",
        )
        logger.info(
            "terminal session: user=%s root=%s ip=%s", user_id, body.root, client
        )
        record_audit(
            "login",
            user_id=user_id,
            ok=True,
            result="terminal",
            params={"app": "terminal", "root": bool(body.root and settings.allow_root)},
        )
        return {
            "ticket": ticket,
            "expires_in": settings.session_ttl,
            "root": body.root and settings.allow_root,
            "user": {"id": user_id, "name": name},
        }

    @app.websocket("/ws")
    async def terminal(ws: WebSocket) -> None:
        origin = ws.headers.get("origin", "")
        if not _origin_allowed(origin, settings):
            await ws.close(code=1008)
            return
        ticket = ws.cookies.get(TICKET_COOKIE, "") or ws.query_params.get("ticket", "")
        try:
            info = tickets.consume(ticket)
            if info.root and not settings.allow_root:
                raise AuthError("root-терминал выключен")
            if info.user_id not in settings.admin_ids:
                raise AuthError("не администратор")
        except AuthError as exc:
            logger.warning("terminal rejected: %s", exc)
            record_audit(
                "denied",
                user_id=None,
                ok=False,
                result=f"терминал: {exc}",
            )
            await ws.close(code=1008)
            return
        previous = sessions.get(info.user_id)
        if previous is not None:
            with suppress(BaseException):
                await previous.ws.close(code=1000)
        if len(sessions) >= settings.max_sessions and info.user_id not in sessions:
            record_audit(
                "denied",
                user_id=info.user_id,
                ok=False,
                result="терминал: лимит активных сессий",
            )
            await ws.close(code=1013)
            return
        await ws.accept()
        ws_client = ws.client.host if ws.client else "unknown"
        active = ActiveSession(
            ws=ws,
            user_id=info.user_id,
            root=info.root,
            opened_at=time.time(),
            client=ws_client,
        )
        sessions[info.user_id] = active
        record_audit(
            "terminal_open",
            user_id=info.user_id,
            ok=True,
            result="terminal",
            params={"app": "terminal", "root": info.root},
        )
        logger.info("terminal open: user=%s root=%s", info.user_id, info.root)
        try:
            await _bridge(ws, settings, root=info.root)
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001 — сессия не должна ронять сервис
            logger.exception("terminal crashed: %s", exc)
        finally:
            if sessions.get(info.user_id) is active:
                sessions.pop(info.user_id, None)
            record_audit(
                "terminal_close",
                user_id=info.user_id,
                ok=True,
                result="terminal",
            )
            logger.info("terminal closed: user=%s", info.user_id)
            with suppress(BaseException):
                await ws.close(code=1000)

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


def create_app_from_env() -> FastAPI:
    return create_app(TerminalSettings.load())
