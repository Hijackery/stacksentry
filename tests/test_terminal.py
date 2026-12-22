"""Безопасность терминала: initData, TOTP, тикеты, конфиг."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from stacksentry.storage import Storage
from stacksentry.terminal import config
from stacksentry.terminal.auth import (
    AuthError,
    TicketStore,
    totp_code,
    validate_init_data,
    verify_totp,
)
from stacksentry.terminal.config import TerminalConfigError, TerminalSettings
from stacksentry.terminal.server import create_app, terminal_command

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


def test_unreadable_env_path_does_not_crash_startup(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def deny(_path: Path) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_file", deny)
    assert isinstance(config._read_env(Path("/etc/stacksentry/terminal.env")), dict)


def _settings(tmp_path) -> TerminalSettings:  # type: ignore[no-untyped-def]
    env = tmp_path / "terminal.env"
    env.write_text(
        "\n".join(
            [
                f"TELEGRAM_BOT_TOKEN={TOKEN}",
                "TELEGRAM_ADMIN_IDS=42",
                "TERMINAL_SECRET=" + "s" * 40,
                f"TERMINAL_TOTP_SECRET={TOTP_SECRET}",
                "TERMINAL_ALLOW_ROOT=1",
                "TERMINAL_PORT=8788",
                "TERMINAL_PUBLIC_ORIGIN=https://term.example.com",
                f"TERMINAL_REPLAY_DB={tmp_path / 'replay.db'}",
                f"TERMINAL_TOTP_ENROLLED={tmp_path / 'totp-enrolled'}",
            ]
        ),
        encoding="utf-8",
    )
    return TerminalSettings.load(env)


def test_init_data_valid_and_tampered() -> None:
    assert validate_init_data(_init_data(), TOKEN)["id"] == 42
    raw = _init_data().replace("Admin", "Hacker")
    with pytest.raises(AuthError):
        validate_init_data(raw, TOKEN)


def test_init_data_expired() -> None:
    with pytest.raises(AuthError, match="устарел"):
        validate_init_data(_init_data(auth_date=int(time.time()) - 3600), TOKEN)


def test_totp_rfc_vector() -> None:
    # RFC 6238, SHA-1, 6 цифр, T=59.
    assert totp_code(TOTP_SECRET, at=59) == "287082"
    assert verify_totp(TOTP_SECRET, "287082", at=59)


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
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ADMIN_IDS=42\n"
        f"TERMINAL_SECRET=short\nTERMINAL_TOTP_SECRET={TOTP_SECRET}\n",
        encoding="utf-8",
    )
    with pytest.raises(TerminalConfigError, match="TERMINAL_SECRET"):
        TerminalSettings.load(env)


def test_http_session_requires_valid_auth(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(_settings(tmp_path))
    client = TestClient(app)
    assert client.get("/api/health").status_code == 200
    response = client.post("/api/session", json={"totp": "000000"})
    assert response.status_code == 401
    assert "X-Content-Type-Options" in response.headers


def test_session_accepts_valid_totp(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)
    response = client.post(
        "/api/session",
        json={
            "initData": _init_data(),
            "totp": totp_code(settings.totp_secret),
            "root": False,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ticket"]
    assert body["user"]["id"] == 42


def test_terminal_ws_uses_http_only_ticket_cookie(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)

    async def fake_bridge(ws, _settings, *, root):  # type: ignore[no-untyped-def]
        await ws.send_text("ready")

    monkeypatch.setattr("stacksentry.terminal.server._bridge", fake_bridge)
    client = TestClient(create_app(settings))
    response = client.post(
        "/api/session",
        json={
            "initData": _init_data(),
            "totp": totp_code(settings.totp_secret),
            "root": False,
        },
    )
    assert response.status_code == 200, response.text
    cookie = response.headers.get("set-cookie", "").lower()
    assert "stacksentry_terminal=" in cookie
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=none" in cookie
    ticket = client.cookies.get("stacksentry_terminal")
    assert ticket
    with client.websocket_connect(
        "/ws",
        headers={
            "origin": settings.public_origin,
            "cookie": f"stacksentry_terminal={ticket}",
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


def test_root_requires_flag(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)
    response = client.post(
        "/api/session",
        json={
            "initData": _init_data(),
            "totp": totp_code(settings.totp_secret),
            "root": True,
        },
    )
    assert response.status_code == 200
    assert response.json()["root"] is True


def test_totp_replay_normalizes_separators(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from stacksentry.totp import normalize_totp

    settings = _settings(tmp_path)
    code = totp_code(settings.totp_secret)
    assert normalize_totp(f"{code[:3]} {code[3:]}") == code
    client = TestClient(create_app(settings))
    first = client.post(
        "/api/session",
        json={"initData": _init_data(), "totp": f"{code[:3]} {code[3:]}"},
    )
    assert first.status_code == 200, first.text
    # Тот же код без пробела — это повтор, а не новый вход.
    replay = client.post("/api/session", json={"initData": _init_data(), "totp": code})
    assert replay.status_code == 401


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
        ssh_user="stacksentry-term",
        ssh_host="127.0.0.1",
        ssh_port=22,
        ssh_known_hosts=str(known),
    )
    command = terminal_command(settings, root=True)
    assert command[:6] == ["ssh", "-tt", "-i", str(key), "-o", "IdentitiesOnly=yes"]
    assert "BatchMode=yes" in command
    assert f"UserKnownHostsFile={known}" in command
    assert command[-5] == "stacksentry-term@127.0.0.1"
    assert command[-4:] == ["sudo", "-n", "/bin/bash", "-l"]
    assert "StrictHostKeyChecking=yes" in command


def test_telegram_challenge_replaces_env_token(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    codes: list[str] = []

    async def fake_send(_settings: TerminalSettings, code: str) -> None:
        codes.append(code)

    monkeypatch.setattr("stacksentry.terminal.server.send_challenge_code", fake_send)
    client = TestClient(create_app(settings))
    response = client.post("/api/challenge")
    assert response.status_code == 200, response.text
    assert response.json()["sent"] is True
    assert len(codes) == 1
    session = client.post(
        "/api/session",
        json={
            "challenge": codes[0],
            "totp": totp_code(settings.totp_secret),
            "root": True,
        },
    )
    assert session.status_code == 200, session.text
    assert session.json()["root"] is True
    replay = client.post(
        "/api/session",
        json={
            "challenge": codes[0],
            "totp": totp_code(settings.totp_secret),
        },
    )
    assert replay.status_code == 401


def test_challenge_still_requires_totp(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    codes: list[str] = []

    async def fake_send(_settings: TerminalSettings, code: str) -> None:
        codes.append(code)

    monkeypatch.setattr("stacksentry.terminal.server.send_challenge_code", fake_send)
    client = TestClient(create_app(settings))
    client.post("/api/challenge")
    missing_totp = client.post("/api/session", json={"challenge": codes[0]})
    assert missing_totp.status_code == 401
    with_totp = client.post(
        "/api/session",
        json={"challenge": codes[0], "totp": totp_code(settings.totp_secret)},
    )
    assert with_totp.status_code == 200, with_totp.text


def test_mini_app_can_reconnect_with_same_init_data(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        "stacksentry.terminal.server.verify_totp",
        lambda _secret, code: code in {"111111", "222222"},
    )
    client = TestClient(create_app(settings))
    first = client.post(
        "/api/session",
        json={"initData": _init_data(), "totp": "111111"},
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/session",
        json={"initData": _init_data(), "totp": "222222"},
    )
    assert second.status_code == 200, second.text


def test_wrong_challenge_code_can_be_retried(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    codes: list[str] = []

    async def fake_send(_settings: TerminalSettings, code: str) -> None:
        codes.append(code)

    monkeypatch.setattr("stacksentry.terminal.server.send_challenge_code", fake_send)
    monkeypatch.setattr(
        "stacksentry.terminal.server.verify_totp",
        lambda _secret, code: code in {"111111", "222222"},
    )
    client = TestClient(create_app(settings))
    client.post("/api/challenge")
    wrong = "000000" if codes[0] != "000000" else "111111"
    first = client.post(
        "/api/session",
        json={"challenge": wrong, "totp": "111111"},
    )
    assert first.status_code == 401
    second = client.post(
        "/api/session",
        json={
            "challenge": codes[0],
            "totp": "222222",
        },
    )
    assert second.status_code == 200, second.text


def test_failed_challenge_delivery_can_be_retried(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import httpx

    settings = _settings(tmp_path)

    async def broken_send(_settings: TerminalSettings, _code: str) -> None:
        raise httpx.ConnectError("no network")

    monkeypatch.setattr("stacksentry.terminal.server.send_challenge_code", broken_send)
    client = TestClient(create_app(settings))
    first = client.post("/api/challenge")
    assert first.status_code == 502

    async def working_send(_settings: TerminalSettings, _code: str) -> None:
        return None

    monkeypatch.setattr("stacksentry.terminal.server.send_challenge_code", working_send)
    assert client.post("/api/challenge").status_code == 200


def test_direct_login_needs_only_totp(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    response = client.post(
        "/api/session",
        json={"totp": totp_code(settings.totp_secret)},
    )
    assert response.status_code == 200, response.text
    assert response.json()["user"]["id"] == settings.access_user


def test_terminal_static_has_virtual_keyboard_and_root_default() -> None:
    from stacksentry.settings import BASE_DIR

    static = BASE_DIR / "stacksentry" / "terminal" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")
    assert 'id="keyboard-toggle"' in html
    assert 'id="virtual-keys"' in html
    for needle in (
        'data-mod="ctrl"',
        'data-mod="alt"',
        'data-seq="&#x1b;[A"',
        'data-char="|"',
    ):
        assert needle in html
    assert "function pressKey(" in js
    assert "function keyPayload(" in js
    assert "function applyRootDefault()" in js
    assert "applyRootDefault();" in js
    assert ".virtual-keys" in css
    assert 'data-mod="ctrl"' in js or "dataset.mod" in js


def test_csp_allows_miniapp_frame(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    headers = client.get("/api/health").headers
    policy = headers["Content-Security-Policy"]
    assert "frame-ancestors" in policy
    assert "https://web.telegram.org" in policy
    assert client.get("/api/health").json()["totp"] is True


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


def test_replay_is_durable_across_app_restarts(tmp_path) -> None:  # type: ignore[no-untyped-def]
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
    code = totp_code(settings.totp_secret)
    init_data = _init_data()
    first = TestClient(create_app(settings)).post(
        "/api/session", json={"initData": init_data, "totp": code}
    )
    assert first.status_code == 200, first.text
    second = TestClient(create_app(settings)).post(
        "/api/session", json={"initData": init_data, "totp": code}
    )
    assert second.status_code == 401
    assert "уже использован" in second.text


def test_setup_shows_qr_until_first_successful_login(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    health = client.get("/api/health").json()
    assert health["setup"] is True

    no_auth = client.post("/api/setup", json={"initData": ""})
    assert no_auth.status_code == 401

    setup = client.post("/api/setup", json={"initData": _init_data()})
    assert setup.status_code == 200, setup.text
    body = setup.json()
    assert body["secret"] == settings.totp_secret
    assert body["otpauth"].startswith("otpauth://totp/")
    assert "<svg" in body["qr_svg"]
    assert "viewBox=" in body["qr_svg"]
    assert 'width="' not in body["qr_svg"]

    accepted = client.post(
        "/api/session",
        json={"initData": _init_data(), "totp": totp_code(settings.totp_secret)},
    )
    assert accepted.status_code == 200, accepted.text
    assert (tmp_path / "totp-enrolled").exists()

    assert client.get("/api/health").json()["setup"] is False
    again = TestClient(create_app(settings)).post(
        "/api/setup", json={"initData": _init_data()}
    )
    assert again.status_code == 403


def test_setup_rejects_non_admin(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(_settings(tmp_path))
    response = TestClient(app).post(
        "/api/setup", json={"initData": _init_data(user_id=99)}
    )
    assert response.status_code == 403
