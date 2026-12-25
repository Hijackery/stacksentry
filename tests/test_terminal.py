"""Безопасность терминала: initData, код из Telegram, тикеты, конфиг."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from vpsentra.storage import Storage
from vpsentra.terminal import config
from vpsentra.terminal.auth import (
    AuthError,
    LoginCodeStore,
    TicketStore,
    normalize_code,
    validate_init_data,
)
from vpsentra.terminal.config import TerminalConfigError, TerminalSettings
from vpsentra.terminal.server import create_app, terminal_command
from vpsentra.totp import totp_code

TOKEN = "123456789:AAterminal-test"
TOTP_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def _init_data(user_id: int = 42, *, auth_date: int | None = None) -> str:
    data = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAH-test",
        "user": json.dumps(
            {"id": user_id, "first_name": "Admin"}, separators=(",", ":")
        ),
    }
    check = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**data, "hash": digest})


def test_rate_limiter_persists_and_shared_in_sqlite(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from vpsentra.terminal.auth import RateLimiter

    path = tmp_path / "limits.db"
    first = Storage(path)
    second = Storage(path)
    try:
        one = RateLimiter(limit=2, window=60.0, store=first, namespace="login")
        two = RateLimiter(limit=2, window=60.0, store=second, namespace="login")
        other = RateLimiter(limit=2, window=60.0, store=first, namespace="code")
        assert one.allow("ip", now=1000.0)
        assert two.allow("ip", now=1000.0)
        assert not one.allow("ip", now=1000.0)
        assert not two.allow("ip", now=1001.0)
        assert other.allow("ip", now=1000.0)
    finally:
        first.close()
        second.close()
    third = Storage(path)
    try:
        restarted = RateLimiter(limit=2, window=60.0, store=third, namespace="login")
        assert not restarted.allow("ip", now=1005.0)
        assert restarted.allow("ip", now=1061.0)
    finally:
        third.close()


def test_terminal_rate_limit_survives_restart(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    _capture_codes(monkeypatch)
    client = TestClient(create_app(settings))
    for _ in range(20):
        client.post("/api/code", json={})
    assert client.post("/api/code", json={}).status_code == 429
    restarted = TestClient(create_app(settings))
    assert restarted.post("/api/code", json={}).status_code == 429


def test_unreadable_env_path_does_not_crash_startup(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def deny(_path: Path) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_file", deny)
    assert isinstance(config._read_env(Path("/etc/vpsentra/terminal.env")), dict)


def _settings(tmp_path, *, access_token: str = "") -> TerminalSettings:  # type: ignore[no-untyped-def]
    env = tmp_path / "terminal.env"
    lines = [
        f"TELEGRAM_BOT_TOKEN={TOKEN}",
        "TELEGRAM_ADMIN_IDS=42",
        "TERMINAL_SECRET=" + "s" * 40,
        f"TERMINAL_TOTP_SECRET={TOTP_SECRET}",
        "TERMINAL_ALLOW_ROOT=1",
        "TERMINAL_PORT=8788",
        "TERMINAL_PUBLIC_ORIGIN=https://term.example.com",
        f"TERMINAL_REPLAY_DB={tmp_path / 'replay.db'}",
    ]
    if access_token:
        lines.append(f"TERMINAL_ACCESS_TOKEN={access_token}")
        lines.append("TERMINAL_ACCESS_USER=42")
    env.write_text("\n".join(lines), encoding="utf-8")
    return TerminalSettings.load(env)


def _capture_codes(monkeypatch) -> list[tuple[int, str]]:  # type: ignore[no-untyped-def]
    sent: list[tuple[int, str]] = []

    async def fake_send(_settings, user_id, code):  # type: ignore[no-untyped-def]
        sent.append((int(user_id), str(code)))

    monkeypatch.setattr("vpsentra.terminal.server.send_login_code", fake_send)
    return sent


def _fake_totp(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "vpsentra.terminal.server.verify_totp",
        lambda _secret, code: len(code) == 6,
    )


def _login(
    client: TestClient,
    monkeypatch: Any,
    *,
    init_data: str | None = None,
    root: bool = False,
    token: str = "",
    totp: str | None = None,
) -> Any:
    sent = _capture_codes(monkeypatch)
    payload = {"initData": _init_data() if init_data is None else init_data}
    if token:
        payload["token"] = token
    requested = client.post("/api/code", json=payload)
    if requested.status_code != 200:
        return requested
    code = sent[-1][1]
    return client.post(
        "/api/session",
        json={
            **payload,
            "code": code,
            "totp": totp or totp_code(TOTP_SECRET),
            "root": root,
        },
    )


def test_init_data_valid_and_tampered() -> None:
    assert validate_init_data(_init_data(), TOKEN)["id"] == 42
    raw = _init_data().replace("Admin", "Hacker")
    with pytest.raises(AuthError):
        validate_init_data(raw, TOKEN)


def test_init_data_expired() -> None:
    with pytest.raises(AuthError, match="устарел"):
        validate_init_data(_init_data(auth_date=int(time.time()) - 3600), TOKEN)


def test_login_code_store_one_time_and_attempts() -> None:
    store = LoginCodeStore("x" * 40, ttl=300, max_attempts=3)
    code = store.issue(42)
    assert len(code) == 6 and code.isdigit()
    assert not store.verify(42, "000000" if code != "000000" else "111111")
    assert store.verify(42, f"{code[:3]} {code[3:]}")
    assert not store.verify(42, code)
    assert normalize_code(f" {code[:3]}-{code[3:]} ") == code


def test_login_code_store_expires_and_replaces() -> None:
    store = LoginCodeStore("x" * 40, ttl=10, max_attempts=5)
    first = store.issue(42, now=100.0)
    second = store.issue(42, now=101.0)
    assert not store.verify(42, first, now=102.0)
    assert store.verify(42, second, now=102.0)
    third = store.issue(42, now=103.0)
    assert not store.verify(42, third, now=120.0)


def test_ticket_is_one_time() -> None:
    store = TicketStore("x" * 40, ttl=30)
    ticket = store.issue(42, root=False)
    assert store.consume(ticket).user_id == 42
    with pytest.raises(AuthError, match="использован"):
        store.consume(ticket)
    with pytest.raises(AuthError):
        store.consume(ticket + "0")


def test_ticket_expires() -> None:
    store = TicketStore("x" * 40, ttl=5)
    ticket = store.issue(42, root=True)
    with pytest.raises(AuthError, match="истёк"):
        store.consume(ticket, now=time.time() + 10)


def test_config_rejects_weak_secret(tmp_path) -> None:  # type: ignore[no-untyped-def]
    env = tmp_path / "terminal.env"
    env.write_text(
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ADMIN_IDS=42\nTERMINAL_SECRET=short\n",
        encoding="utf-8",
    )
    with pytest.raises(TerminalConfigError, match="TERMINAL_SECRET"):
        TerminalSettings.load(env)


def test_config_loads_totp_secret_and_custom_api(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    assert settings.totp_secret == TOTP_SECRET
    assert settings.telegram_api_url == "https://api.telegram.org"


def test_config_accepts_bot_totp_secret_name(tmp_path) -> None:  # type: ignore[no-untyped-def]
    env = tmp_path / "custom.env"
    env.write_text(
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ADMIN_IDS=42\n"
        "TERMINAL_SECRET=" + "s" * 40 + "\n"
        f"TOTP_SECRET={TOTP_SECRET}\n",
        encoding="utf-8",
    )
    assert TerminalSettings.load(env).totp_secret == TOTP_SECRET

    env = tmp_path / "custom.env"
    env.write_text(
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ADMIN_IDS=42\n"
        "TERMINAL_SECRET=" + "s" * 40 + "\n"
        f"TERMINAL_TOTP_SECRET={TOTP_SECRET}\n"
        "TELEGRAM_API_URL=https://tg.example.org/\n",
        encoding="utf-8",
    )
    assert TerminalSettings.load(env).telegram_api_url == "https://tg.example.org"


def test_http_session_requires_valid_auth(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(_settings(tmp_path))
    client = TestClient(app)
    assert client.get("/api/health").status_code == 200
    response = client.post(
        "/api/session",
        json={"code": "000000", "totp": totp_code(TOTP_SECRET)},
    )
    assert response.status_code == 401
    assert "X-Content-Type-Options" in response.headers
    no_code = client.post(
        "/api/session", json={"initData": _init_data(), "totp": totp_code(TOTP_SECRET)}
    )
    assert no_code.status_code == 401


def test_code_request_requires_admin(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    sent = _capture_codes(monkeypatch)
    client = TestClient(create_app(_settings(tmp_path)))
    # Без подписи Telegram код уходит первому администратору.
    assert client.post("/api/code", json={}).status_code == 200
    assert sent[-1][0] == 42
    assert (
        client.post("/api/code", json={"initData": _init_data(user_id=99)}).status_code
        == 401
    )


def test_session_accepts_code_from_telegram_and_code_is_one_time(  # type: ignore[no-untyped-def]
    tmp_path, monkeypatch
) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)
    sent = _capture_codes(monkeypatch)
    requested = client.post("/api/code", json={"initData": _init_data()})
    assert requested.status_code == 200, requested.text
    body = requested.json()
    assert body["expires_in"] == 300
    assert sent[0][0] == 42
    code = sent[0][1]
    assert code not in requested.text

    _fake_totp(monkeypatch)
    response = client.post(
        "/api/session",
        json={
            "initData": _init_data(),
            "code": f"{code[:3]} {code[3:]}",
            "totp": "111111",
            "root": False,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ticket"]
    assert body["user"]["id"] == 42

    replay = client.post(
        "/api/session",
        json={
            "initData": _init_data(),
            "code": code,
            "totp": "222222",
            "root": False,
        },
    )
    assert replay.status_code == 401


def test_code_send_failure_is_safe(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    async def broken(_settings, _user_id, _code):  # type: ignore[no-untyped-def]
        raise RuntimeError("network down")

    monkeypatch.setattr("vpsentra.terminal.server.send_login_code", broken)
    client = TestClient(create_app(_settings(tmp_path)))
    response = client.post("/api/code", json={"initData": _init_data()})
    assert response.status_code == 502
    assert "network down" not in response.text
    assert TOKEN not in response.text


def test_non_ascii_access_token_returns_401(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path, access_token="a" * 40)
    client = TestClient(create_app(settings))
    response = client.post("/api/session", json={"token": "токен" * 5})
    assert response.status_code == 401


def test_health_hides_config_when_proxied(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    proxied = client.get("/api/health", headers={"X-Forwarded-For": "203.0.113.9"})
    assert proxied.status_code == 200
    body = proxied.json()
    assert body == {"ok": True}
    assert "root" not in body
    assert "ssh" not in body
    assert "code" not in body
    assert "parent_origins" not in body
    allowed = client.get(
        "/api/health",
        headers={
            "X-Forwarded-For": "203.0.113.9",
            "Origin": settings.public_origin,
        },
    )
    assert allowed.json()["code"] is True
    assert set(allowed.json()["parent_origins"]) == {
        "https://web.telegram.org",
        "https://*.telegram.org",
    }
    same_origin = client.get(
        "/api/health",
        headers={"X-Forwarded-For": "203.0.113.9", "Sec-Fetch-Site": "same-origin"},
    )
    assert same_origin.json()["root"] is True
    cross = client.get(
        "/api/health",
        headers={"X-Forwarded-For": "203.0.113.9", "Sec-Fetch-Site": "cross-site"},
    )
    assert "root" not in cross.json()
    assert "parent_origins" not in cross.json()


@pytest.mark.asyncio
async def test_bridge_ignores_bad_resize_frames(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from vpsentra.terminal.server import _bridge

    settings = _settings(tmp_path)
    monkeypatch.setattr(
        "vpsentra.terminal.server.terminal_command",
        lambda _settings, *, root: ["/bin/cat"],
    )

    class FakeWS:
        def __init__(self) -> None:
            self.messages = iter(
                [
                    '{"type":"resize","cols":"abc","rows":null}',
                    '{"type":"resize","cols":80,"rows":24}',
                    "hello\n",
                ]
            )

        async def iter_text(self):  # type: ignore[no-untyped-def]
            for item in self.messages:
                yield item

        async def send_bytes(self, _data: bytes) -> None:
            return None

    await _bridge(FakeWS(), settings, root=False)  # type: ignore[arg-type]


def test_standalone_window_logs_in_with_code_without_token(  # type: ignore[no-untyped-def]
    tmp_path, monkeypatch
) -> None:
    settings = _settings(tmp_path)
    sent = _capture_codes(monkeypatch)
    client = TestClient(create_app(settings))
    requested = client.post("/api/code", json={})
    assert requested.status_code == 200, requested.text
    assert sent[-1][0] == 42
    response = client.post(
        "/api/session",
        json={
            "code": sent[-1][1],
            "totp": totp_code(TOTP_SECRET),
            "root": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["root"] is True
    assert response.json()["user"] == {"id": 42, "name": "code"}
    assert client.post("/api/code", json={"token": "wrong"}).status_code == 401


def test_terminal_ws_uses_http_only_ticket_cookie(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)

    async def fake_bridge(ws, _settings, *, root):  # type: ignore[no-untyped-def]
        await ws.send_text("ready")

    monkeypatch.setattr("vpsentra.terminal.server._bridge", fake_bridge)
    client = TestClient(create_app(settings))
    response = _login(client, monkeypatch)
    assert response.status_code == 200, response.text
    cookie = response.headers.get("set-cookie", "").lower()
    assert "vpsentra_terminal=" in cookie
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=none" in cookie
    ticket = client.cookies.get("vpsentra_terminal")
    assert ticket
    with client.websocket_connect(
        "/ws",
        headers={
            "origin": settings.public_origin,
            "cookie": f"vpsentra_terminal={ticket}",
        },
    ) as ws:
        assert ws.receive_text() == "ready"
    store = Storage(settings.replay_db)
    try:
        actions = {row["action"] for row in store.recent_audit(50)}
    finally:
        store.close()
    assert "terminal_open" in actions
    assert "terminal_close" in actions


def test_root_requires_flag(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    response = _login(client, monkeypatch, root=True)
    assert response.status_code == 200
    assert response.json()["root"] is True


def test_non_root_uses_isolated_shell_user(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    command = terminal_command(settings, root=False)
    assert command == [
        "sudo",
        "-n",
        "-u",
        settings.shell_user,
        "-H",
        "/bin/bash",
        "-l",
    ]
    assert terminal_command(settings, root=True) == [
        "sudo",
        "-n",
        "/bin/bash",
        "-l",
    ]


def test_ssh_key_transport_command(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    settings = _settings(tmp_path)
    key = tmp_path / "id_ed25519"
    known = tmp_path / "known_hosts"
    key.write_text("key", encoding="utf-8")
    known.write_text("host", encoding="utf-8")
    settings = replace(
        settings,
        ssh_key=str(key),
        ssh_user="vpsentra-term",
        ssh_host="127.0.0.1",
        ssh_port=22,
        ssh_known_hosts=str(known),
    )
    command = terminal_command(settings, root=True)
    assert command[:6] == ["ssh", "-tt", "-i", str(key), "-o", "IdentitiesOnly=yes"]
    assert "BatchMode=yes" in command
    assert f"UserKnownHostsFile={known}" in command
    assert command[-5] == "vpsentra-term@127.0.0.1"
    assert command[-4:] == ["sudo", "-n", "/bin/bash", "-l"]
    assert "StrictHostKeyChecking=yes" in command


def test_csp_allows_miniapp_frame(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    headers = client.get("/api/health").headers
    policy = headers["Content-Security-Policy"]
    assert "frame-ancestors" in policy
    assert "https://web.telegram.org" in policy
    health = client.get("/api/health").json()
    assert health["code"] is True
    assert "totp" not in health
    assert "setup" not in health


def test_config_loads_ssh_and_frame_settings(tmp_path) -> None:  # type: ignore[no-untyped-def]
    key = tmp_path / "id_ed25519"
    known = tmp_path / "known_hosts"
    key.write_text("key", encoding="utf-8")
    known.write_text("host", encoding="utf-8")
    env = tmp_path / "terminal.env"
    env.write_text(
        "\n".join(
            [
                f"TELEGRAM_BOT_TOKEN={TOKEN}",
                "TELEGRAM_ADMIN_IDS=42",
                "TERMINAL_SECRET=" + "s" * 40,
                f"TERMINAL_TOTP_SECRET={TOTP_SECRET}",
                "TERMINAL_FRAME_ANCESTORS=\"'self' https://app.example.com\"",
                f"TERMINAL_SSH_KEY={key}",
                f"TERMINAL_SSH_KNOWN_HOSTS={known}",
            ]
        ),
        encoding="utf-8",
    )
    settings = TerminalSettings.load(env)
    assert settings.ssh_key == str(key)
    assert settings.ssh_known_hosts == str(known)
    assert settings.frame_ancestors == "'self' https://app.example.com"
    assert settings.ssh_port == 22


def test_config_rejects_missing_ssh_key(tmp_path) -> None:  # type: ignore[no-untyped-def]
    env = tmp_path / "terminal.env"
    env.write_text(
        "\n".join(
            [
                f"TELEGRAM_BOT_TOKEN={TOKEN}",
                "TELEGRAM_ADMIN_IDS=42",
                "TERMINAL_SECRET=" + "s" * 40,
                f"TERMINAL_TOTP_SECRET={TOTP_SECRET}",
                f"TERMINAL_SSH_KEY={tmp_path / 'missing'}",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(TerminalConfigError, match="TERMINAL_SSH_KEY"):
        TerminalSettings.load(env)


def test_config_falls_back_to_pty_when_ssh_key_unreadable(  # type: ignore[no-untyped-def]
    tmp_path, monkeypatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("key", encoding="utf-8")
    env = tmp_path / "terminal.env"
    env.write_text(
        "\n".join(
            [
                f"TELEGRAM_BOT_TOKEN={TOKEN}",
                "TELEGRAM_ADMIN_IDS=42",
                "TERMINAL_SECRET=" + "s" * 40,
                f"TERMINAL_TOTP_SECRET={TOTP_SECRET}",
                f"TERMINAL_SSH_KEY={key}",
            ]
        ),
        encoding="utf-8",
    )
    original = Path.is_file

    def deny(path: Path) -> bool:
        if path == key:
            raise PermissionError(13, "Permission denied")
        return original(path)

    monkeypatch.setattr(Path, "is_file", deny)
    settings = TerminalSettings.load(env)
    assert settings.ssh_key == ""


def test_replay_is_durable_across_app_restarts(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    env = tmp_path / "terminal.env"
    env.write_text(
        "\n".join(
            [
                f"TELEGRAM_BOT_TOKEN={TOKEN}",
                "TELEGRAM_ADMIN_IDS=42",
                "TERMINAL_SECRET=" + "s" * 40,
                f"TERMINAL_TOTP_SECRET={TOTP_SECRET}",
                f"TERMINAL_REPLAY_DB={tmp_path / 'replay.db'}",
            ]
        ),
        encoding="utf-8",
    )
    settings = TerminalSettings.load(env)
    _fake_totp(monkeypatch)
    init_data = _init_data()
    first_client = TestClient(create_app(settings))
    first = _login(first_client, monkeypatch, init_data=init_data, totp="111111")
    assert first.status_code == 200, first.text
    second_client = TestClient(create_app(settings))
    second = _login(second_client, monkeypatch, init_data=init_data, totp="222222")
    assert second.status_code == 401
    assert "уже использован" in second.text


def test_terminal_root_session_enabled_by_default() -> None:
    """Полный root-доступ в Mini App: галочка root отмечена заранее."""
    static = Path(__file__).resolve().parent.parent / "vpsentra" / "terminal" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    assert 'id="root" type="checkbox" checked' in html
    assert "root-off" not in html
    assert "rootOffEl" not in js
    assert "Обычный shell без root" not in html
    assert "sudo bash install.sh" not in html


def test_terminal_login_requires_totp_and_telegram_code() -> None:
    """Терминал требует 2FA (TOTP) и код из Telegram."""
    static = Path(__file__).resolve().parent.parent / "vpsentra" / "terminal" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    assert 'id="totp"' in html
    assert "Код TOTP (2FA)" in html
    assert 'id="send-code"' in html
    assert 'id="code"' in html
    assert "Получить код в Telegram" in html
    # Кнопка относится к коду из Telegram: она стоит после его поля, а не
    # между полем TOTP и его подписью.
    assert html.index('id="code"') < html.index('id="send-code"')
    assert html.index('id="totp"') < html.index('for="code"')
    assert "/api/code" in js
    assert "totp:" in js
    assert "requestCode" in js


def test_terminal_has_virtual_keyboard() -> None:
    """На телефоне нужны экранные стрелки, модификаторы и спецсимволы."""
    static = Path(__file__).resolve().parent.parent / "vpsentra" / "terminal" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")
    assert 'id="keyboard-toggle"' in html
    assert 'id="virtual-keys"' in html
    assert 'aria-controls="virtual-keys"' in html
    assert 'data-key="up"' in html
    assert 'data-key="left"' in html
    assert 'data-mod="ctrl"' in html
    assert 'data-mod="alt"' in html
    assert 'data-key="&amp;"' in html
    assert "KEY_SEQUENCES" in js
    assert '"\\u001b[A"' in js
    assert "function withMods(" in js
    assert "const ctrl = keyMods.ctrl;" in js
    assert "const alt = keyMods.alt;" in js
    assert "function sendTerminal(" in js
    assert ".keys {" in css
    assert ".key-mod.active" in css
    # Кнопка подписана, а не только значок; на сенсорных панель открыта сразу.
    assert "Клавиши</button>" in html
    assert 'keysMore.addEventListener("click"' in js
    assert 'keysToggle.addEventListener("pointerdown"' in js
    assert 'matchMedia("(pointer: coarse)")' in js
    assert "setKeysOpen(true)" in js


def test_terminal_mobile_layout_and_stability() -> None:
    """Терминал удобен на телефоне: компактная шапка, клавиатура, клавиатура ОС."""
    static = Path(__file__).resolve().parent.parent / "vpsentra" / "terminal" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")
    # Шапка: иконки действий и статус с точкой, а не текстовые кнопки.
    assert 'class="bar-actions"' in html
    assert 'class="icon-btn"' in html
    assert 'id="disconnect"' in html
    # Экранная клавиатура: частые клавиши отдельно, редкие — под «Ещё».
    assert 'class="keys-primary"' in html
    assert 'id="keys-extra"' in html
    assert 'id="keys-more"' in html
    assert "Ещё" in html
    assert ".keys-primary" in css
    assert ".keys-extra" in css
    # Экранная клавиатура ОС не прячет строку ввода.
    assert "visualViewport" in js
    assert "--app-height" in js
    assert "var(--app-height" in css
    assert "function scheduleFit(" in js
    assert "requestAnimationFrame" in js
    # Производительность: меньше scrollback, пакетная запись, курсор гаснет.
    assert "scrollback: 2000" in js
    assert "function flushTerminalWrites(" in js
    assert "queueTerminalWrite" in js
    assert "function wakeCursor(" in js
    assert "cursorBlink" in js
    # Обрыв связи и выход: без мгновенного сброса на форму входа.
    assert 'id="lost"' in html
    assert 'id="lost-login"' in html
    assert 'id="leave-confirm"' in html
    assert 'id="leave-ok"' in html
    assert "соединение потеряно" in js
    assert "Выйти из терминала?" in html
    # Два шага входа пронумерованы.
    assert 'class="step-num"' in html
    assert ".step-num {" in css


def test_terminal_has_clipboard_controls() -> None:
    """В терминале можно копировать и вставлять текст без системного буфера."""
    static = Path(__file__).resolve().parent.parent / "vpsentra" / "terminal" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")
    assert 'id="copy-btn"' in html
    assert 'id="paste-btn"' in html
    assert 'id="clip"' in html
    assert 'id="clip-text"' in html
    assert 'id="clip-copy"' in html
    assert 'id="clip-send"' in html
    assert "navigator.clipboard.writeText" in js
    assert "navigator.clipboard.readText" in js
    assert 'document.execCommand("copy")' in js
    assert "term.getSelection()" in js
    assert "terminalScreenText" in js
    assert "term.paste(text)" in js
    assert "function legacyCopy(" in js
    assert "function pasteIntoTerminal(" in js
    assert "function openClip(" in js
    assert ".clip {" in css
    assert ".toast {" in css
    # Резервный буфер не вставляет HTML: только textContent и value.
    assert "clipText.innerHTML" not in js


def test_terminal_pty_has_job_control() -> None:
    """PTY должен стать управляющим терминалом, иначе bash теряет job control."""
    import asyncio
    import os
    import pty
    import sys

    from vpsentra.terminal.server import LAUNCHER_SCRIPT

    async def run() -> str:
        master, slave = pty.openpty()
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(LAUNCHER_SCRIPT),
            "/bin/bash",
            "--norc",
            "-i",
            "-c",
            "echo flags=$-",
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        data = b""
        try:
            while b"flags=" not in data:
                data += await asyncio.wait_for(
                    asyncio.to_thread(os.read, master, 4096), 5
                )
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.wait()
            os.close(master)
        return data.decode(errors="replace")

    output = asyncio.run(run())
    assert "flags=" in output
    assert "m" in output.split("flags=", 1)[1].split()[0]
    assert "no job control" not in output


def test_terminal_pty_has_job_control_under_uvloop() -> None:
    """Регрессия: под uvloop preexec_fn падал с OSError 25, сессия не открывалась."""
    import asyncio
    import os
    import pty
    import sys

    from vpsentra.terminal.server import LAUNCHER_SCRIPT

    try:
        import uvloop
    except ImportError:  # pragma: no cover — на Alpine uvloop нет
        return

    async def run() -> str:
        master, slave = pty.openpty()
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(LAUNCHER_SCRIPT),
            "/bin/bash",
            "--norc",
            "-i",
            "-c",
            "echo flags=$-",
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        data = b""
        try:
            while b"flags=" not in data:
                data += await asyncio.wait_for(
                    asyncio.to_thread(os.read, master, 4096), 5
                )
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.wait()
            os.close(master)
        return data.decode(errors="replace")

    loop = uvloop.new_event_loop()
    try:
        output = loop.run_until_complete(run())
    finally:
        loop.close()
    assert "flags=" in output
    assert "m" in output.split("flags=", 1)[1].split()[0]
    assert "no job control" not in output


def test_session_requires_totp_and_keeps_telegram_code(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    sent = _capture_codes(monkeypatch)
    client = TestClient(create_app(settings))
    assert client.post("/api/code", json={}).status_code == 200
    code = sent[-1][1]
    no_totp = client.post("/api/session", json={"code": code})
    assert no_totp.status_code == 401
    assert "TOTP" in no_totp.text
    wrong_totp = client.post("/api/session", json={"code": code, "totp": "000000"})
    assert wrong_totp.status_code == 401
    good = client.post(
        "/api/session",
        json={"code": code, "totp": totp_code(settings.totp_secret)},
    )
    assert good.status_code == 200, good.text
