from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from stacksentry.terminal.admin import sign_admin_request
from stacksentry.terminal.config import TerminalSettings
from stacksentry.terminal.server import create_app
from stacksentry.totp import totp_code

TOKEN = "123456789:AAterminal-test"


def _init_data(user_id: int = 42, token: str = TOKEN, nonce: str = "AAH-admin") -> str:
    data = {
        "auth_date": str(int(time.time())),
        "query_id": nonce,
        "user": json.dumps(
            {"id": user_id, "first_name": "Admin"}, separators=(",", ":")
        ),
    }
    check = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**data, "hash": digest})


def _settings(tmp_path: Path) -> TerminalSettings:
    env = tmp_path / "terminal.env"
    env.write_text(
        "\n".join(
            [
                f"TELEGRAM_BOT_TOKEN={TOKEN}",
                "TELEGRAM_ADMIN_IDS=42",
                "TERMINAL_SECRET=" + "s" * 40,
                "TERMINAL_TOTP_SECRET=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
                "TERMINAL_PUBLIC_ORIGIN=https://term.example.com",
                f"TERMINAL_REPLAY_DB={tmp_path / 'replay.db'}",
            ]
        ),
        encoding="utf-8",
    )
    return TerminalSettings.load(env)


def test_admin_hmac_validation_and_replay(tmp_path) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(create_app(_settings(tmp_path)))
    path = "/api/admin/sessions"
    headers = sign_admin_request(TOKEN, "GET", path)
    ok = client.get(path, headers=headers)
    assert ok.status_code == 200
    replay = client.get(path, headers=headers)
    assert replay.status_code == 401
    bad = sign_admin_request(TOKEN + "x", "GET", path)
    assert client.get(path, headers=bad).status_code == 401
    stale = sign_admin_request(TOKEN, "GET", path, timestamp=time.time() - 3600)
    assert client.get(path, headers=stale).status_code == 401
    fresh = sign_admin_request(TOKEN, "GET", path)
    fresh["X-Terminal-Nonce"] = "abc\ndef"
    assert client.get(path, headers=fresh).status_code == 401


def test_admin_audit_empty_without_replay_db(tmp_path) -> None:  # type: ignore[no-untyped-def]
    env = tmp_path / "terminal.env"
    env.write_text(
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ADMIN_IDS=42\n"
        f"TERMINAL_SECRET={'s' * 40}\n"
        "TERMINAL_TOTP_SECRET=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ\n",
        encoding="utf-8",
    )
    client = TestClient(create_app(TerminalSettings.load(env)))
    path = "/api/admin/audit"
    resp = client.get(path, headers=sign_admin_request(TOKEN, "GET", path))
    assert resp.status_code == 200
    assert resp.json() == {"entries": []}


def test_admin_list_terminate_and_audit(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)

    async def fake_bridge(ws, _settings, *, root):  # type: ignore[no-untyped-def]
        await ws.send_text("ready")
        try:
            while True:
                await ws.receive_text()
        except Exception:
            return

    sent: list[str] = []

    async def fake_send(_settings, _user_id, code):  # type: ignore[no-untyped-def]
        sent.append(str(code))

    monkeypatch.setattr("stacksentry.terminal.server.send_login_code", fake_send)
    monkeypatch.setattr("stacksentry.terminal.server._bridge", fake_bridge)
    app = create_app(settings)
    client = TestClient(app)
    init_data = _init_data()
    assert client.post("/api/code", json={"initData": init_data}).status_code == 200
    login = client.post(
        "/api/session",
        json={
            "initData": init_data,
            "code": sent[-1],
            "totp": totp_code(settings.totp_secret),
        },
    )
    assert login.status_code == 200
    ticket = login.json()["ticket"]
    with client.websocket_connect(
        "/ws",
        headers={
            "origin": settings.public_origin,
            "cookie": f"stacksentry_terminal={ticket}",
        },
    ) as ws:
        assert ws.receive_text() == "ready"
        path = "/api/admin/sessions"
        listed = client.get(path, headers=sign_admin_request(TOKEN, "GET", path))
        assert listed.status_code == 200, listed.text
        assert listed.json()["sessions"][0]["user_id"] == 42
        body = json.dumps({"user_id": 42, "actor_id": 42}).encode()
        term = client.post(
            "/api/admin/sessions/terminate",
            content=body,
            headers={
                **sign_admin_request(
                    TOKEN, "POST", "/api/admin/sessions/terminate", body=body
                ),
                "Content-Type": "application/json",
            },
        )
        assert term.status_code == 200, term.text
    audit_path = "/api/admin/audit?limit=20"
    audit = client.get(audit_path, headers=sign_admin_request(TOKEN, "GET", audit_path))
    assert audit.status_code == 200
    actions = {row["action"] for row in audit.json()["entries"]}
    assert "terminal_terminate" in actions


def test_webapp_terminal_proxy(tmp_path, make_settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from stacksentry.webapp import WebAppConfig
    from stacksentry.webapp import create_app as create_webapp

    secret = "w" * 40
    settings = make_settings(webapp_enabled=True, webapp_secret=secret)

    def config(*, terminal_origin: str = "") -> WebAppConfig:
        return WebAppConfig(
            settings=settings,
            secret=secret,
            host="127.0.0.1",
            port=8787,
            public_origin="",
            session_ttl=3600,
            terminal_origin=terminal_origin,
        )

    calls = []

    async def fake_call(method, path_query, *, secret, body=b"", base_url=""):  # type: ignore[no-untyped-def]
        calls.append((method, path_query, secret, body, base_url))
        if path_query.startswith("/api/admin/sessions") and method == "GET":
            return {
                "sessions": [
                    {
                        "user_id": 123456789,
                        "root": False,
                        "opened_at": 100.0,
                        "age": 2.0,
                        "client": "127.0.0.1",
                    }
                ]
            }
        if path_query.startswith("/api/admin/audit"):
            return {
                "entries": [
                    {
                        "id": 1,
                        "ts": 100.0,
                        "telegram_id": 123456789,
                        "action": "terminal_terminate",
                        "ok": True,
                        "params": {
                            "target_user_id": 123456789,
                            "token": "secret",
                            "actor_id": 987654321,
                        },
                        "result": "Bearer secret123",
                    }
                ]
            }
        if method == "POST":
            assert json.loads(body)["user_id"] == 123456789
            return {"ok": True}
        return {}

    monkeypatch.setattr("stacksentry.webapp.terminal_admin_call", fake_call)
    app = create_webapp(config(terminal_origin="https://term.example.com"))
    assert TestClient(app).get("/api/terminal/sessions").status_code == 401
    client = TestClient(app)
    assert (
        client.post(
            "/api/session", json={"initData": _init_data(token=settings.telegram_token)}
        ).status_code
        == 200
    )
    sessions = client.get("/api/terminal/sessions")
    assert sessions.status_code == 200
    row = sessions.json()["sessions"][0]
    assert row["telegram_id"] == "\u20266789"
    assert "123456789" not in sessions.text
    opaque = row["id"]
    assert len(opaque) >= 16
    assert (
        client.post("/api/terminal/sessions/terminate", json={"id": opaque}).status_code
        == 200
    )
    audit = client.get("/api/terminal/audit")
    assert audit.status_code == 200
    entry = audit.json()["entries"][0]
    assert entry["telegram_id"] == "\u20266789"
    assert entry["params"]["target_user_id"] == "\u20266789"
    assert entry["params"]["actor_id"] == "\u20264321"
    assert entry["params"]["token"] == "***"
    assert "secret" not in audit.text
    assert (
        client.post(
            "/api/terminal/sessions/terminate", json={"id": "x" * 32}
        ).status_code
        == 404
    )
    c2 = TestClient(create_webapp(config()))
    c2.post(
        "/api/session",
        json={"initData": _init_data(token=settings.telegram_token, nonce="AAH-2")},
    )
    assert c2.get("/api/terminal/sessions").status_code == 404
    statuses = [client.get("/api/terminal/sessions").status_code for _ in range(31)]
    assert statuses[-1] == 429


def test_webapp_js_terminal_admin_assertions() -> None:
    from stacksentry.settings import BASE_DIR

    js = (BASE_DIR / "stacksentry" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    for needle in (
        "loadTerminalAdmin",
        "terminateTerminalSession",
        "data-terminate-session",
        "/api/terminal/sessions/terminate",
        "/api/terminal/audit",
        "tg.showConfirm",
        "window.confirm",
        "X-CSRF-Token",
    ):
        assert needle in js
