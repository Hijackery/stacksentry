"""Mini App: cookie, initData, read-only API, CSP, конфиг."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest
import respx
from fastapi import HTTPException
from fastapi.testclient import TestClient
from httpx import Response

from vpsentra import __version__
from vpsentra.backup import RESTORE_TABLES, decrypt_payload, load_dump
from vpsentra.models import (
    InboundSummary,
    MonitorSnapshot,
    PanelHealth,
    Subscription,
    SystemMetrics,
)
from vpsentra.restore_spool import (
    read_restore_request,
    restore_request_path,
    write_restore_status,
)
from vpsentra.settings import ConfigError, Settings, load_settings
from vpsentra.storage import LazyReadOnlyStorage, Storage
from vpsentra.totp import totp_code
from vpsentra.update_spool import (
    read_json,
    request_path,
    status_path,
    write_json,
    write_status,
)
from vpsentra.updates import UpdateInfo
from vpsentra.webapp import (
    WebAppConfig,
    create_app,
    issue_cookie,
    session_opaque_id,
    verify_cookie,
)

ADMIN_ID = 42
SECRET = "w" * 40
TOTP_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def _config(
    settings: Settings, *, origin: str = "", terminal_origin: str = ""
) -> WebAppConfig:
    return WebAppConfig(
        settings=settings,
        secret=SECRET,
        host="127.0.0.1",
        port=8787,
        public_origin=origin,
        session_ttl=3600,
        terminal_origin=terminal_origin,
    )


def _init_data(
    token: str, user_id: int = ADMIN_ID, *, nonce: str = "webapp-test"
) -> str:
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


class FakeMonitor:
    async def snapshot(self) -> MonitorSnapshot:
        return MonitorSnapshot(
            system=SystemMetrics(
                cpu_percent=12.0,
                mem_percent=40.0,
                mem_total_bytes=1024**3,
                swap_percent=0.0,
                disk_percent=30.0,
                disk_free_bytes=10**9,
                load1=0.1,
                uptime_seconds=100.0,
                tcp_connections=1,
                net_sent_bytes=0,
                net_recv_bytes=0,
            ),
            services=[],
            panel=PanelHealth(
                reachable=False,
                status_code=None,
                latency_ms=None,
                error=None,
                disabled=True,
            ),
            inbounds=[],
            subscriptions=[],
        )


def _mini_app(
    make_settings: Callable[..., Settings],
    storage: Storage,
    *,
    origin: str = "",
    terminal_origin: str = "",
) -> tuple[TestClient, Settings]:
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=origin
    )
    app = create_app(
        _config(settings, origin=origin, terminal_origin=terminal_origin),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    response = client.post(
        "/api/session", json={"initData": _init_data(settings.telegram_token)}
    )
    assert response.status_code == 200, response.text
    return client, settings


def test_audit_api_masks_ids_and_scrubs_secrets(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    storage.audit(
        "reboot",
        telegram_id=123456789,
        params={
            "args": ["x-ui"],
            "token": "supersecret",
            "url": "https://panel.example/sub?token=abc",
        },
        ok=False,
        result="failed token=abc Bearer abcdef123456",
    )
    storage.audit("denied", telegram_id=7, ok=False, result="not admin")

    response = client.get("/api/audit")
    assert response.status_code == 200
    body = response.json()
    row = next(item for item in body if item["action"] == "reboot")
    assert row["telegram_id"] == "…6789"
    assert row["ok"] is False
    assert row["params"]["token"] == "***"
    assert "supersecret" not in response.text
    assert "abc" not in row["params"]["url"]
    assert "Bearer ***" in row["result"]
    assert "token=***" in row["result"]


def test_audit_api_filters_limits_and_errors(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    storage.audit("reboot", telegram_id=42, ok=True)
    storage.audit("denied", telegram_id=7, ok=False, result="not admin")
    storage.audit("restart_service", telegram_id=42, ok=True)

    denied = client.get("/api/audit?only=denied").json()
    assert [row["action"] for row in denied] == ["denied"]
    actions = client.get("/api/audit?only=actions").json()
    assert "denied" not in [row["action"] for row in actions]
    only_reboot = client.get("/api/audit?action=reboot").json()
    assert [row["action"] for row in only_reboot] == ["reboot"]
    assert len(client.get("/api/audit?limit=1").json()) == 1
    assert client.get("/api/audit?only=bad").status_code == 400
    assert client.get("/api/audit?offset=-5").status_code == 200


def test_audit_api_requires_admin_and_rate_limits(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    assert TestClient(client.app).get("/api/audit").status_code == 401

    forged = TestClient(client.app)
    forged.cookies.set("vpsentra_session", issue_cookie(SECRET, 7, 3600))
    assert forged.get("/api/audit").status_code == 401
    assert forged.get("/api/alerts").status_code == 401

    statuses = [client.get("/api/audit").status_code for _ in range(31)]
    assert statuses[-1] == 429


def test_alerts_api_summary_and_scrubbing(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    empty = client.get("/api/alerts").json()
    assert empty["summary"]["critical"] == 0
    assert empty["states"] == []

    storage.set_alert_state("disk", "critical", changed_at=200.0)
    storage.set_alert_state("cpu", "warning", changed_at=100.0)
    storage.mute("cpu", 60)
    storage.enqueue_alert(
        state_key="disk",
        rule="disk",
        severity="critical",
        title="Disk full",
        detail="https://panel/sub?token=abc",
        resolve="clean up",
    )
    row_id = storage.list_outbox()[0]["id"]
    storage.retry_alert(row_id, "token=abc", 0.0)

    response = client.get("/api/alerts?limit=1")
    assert response.status_code == 200
    data = response.json()
    assert data["summary"]["critical"] == 1
    assert data["summary"]["warning"] == 1
    assert data["summary"]["muted"] == 1
    assert data["summary"]["outbox_errors"] == 1
    assert data["states"][0]["key"] == "disk"
    assert len(data["states"]) == 1
    assert "abc" not in str(data["outbox"])
    assert "token=***" in str(data["outbox"])
    assert client.get("/api/alerts?limit=999").status_code == 200


def test_incident_api_requires_admin_and_rate_limits(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    assert TestClient(client.app).get("/api/incident?key=disk").status_code == 401

    forged = TestClient(client.app)
    forged.cookies.set("vpsentra_session", issue_cookie(SECRET, 7, 3600))
    assert forged.get("/api/incident?key=disk").status_code == 401

    statuses = [client.get("/api/incident?key=disk").status_code for _ in range(31)]
    assert statuses[-1] == 429


def test_incident_api_validates_key_and_clamps_hours(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    assert client.get("/api/incident").status_code == 400
    assert client.get("/api/incident?key=").status_code == 400
    assert client.get(f"/api/incident?key={'k' * 201}").status_code == 400
    assert client.get("/api/incident?key=%0Adisk").status_code == 400

    short = client.get("/api/incident?key=disk&hours=0")
    assert short.status_code == 200
    assert short.json()["summary"]["hours"] == 1
    long = client.get("/api/incident?key=disk&hours=999")
    assert long.status_code == 200
    assert long.json()["summary"]["hours"] == 168


def test_incident_api_combines_sections_scrubs_and_sorts(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    now = time.time()
    key = "traffic:main:443"
    storage.set_alert_state(key, "critical", changed_at=now - 60, escalated=True)
    storage.mute(key, 600)
    storage.set_alert_candidate(key, "warning", seen=3, first_seen=now - 120)
    storage.record_false_positive(key)
    storage.enqueue_alert(
        state_key=key,
        rule="traffic",
        severity="critical",
        title="Traffic spike token=abc",
        detail="https://panel/sub?token=abc",
        resolve="limit the client",
    )
    outbox_id = storage.list_outbox()[0]["id"]
    storage.retry_alert(outbox_id, "token=abc Bearer abcdef123456", 0.0)

    storage.audit(
        "reboot",
        telegram_id=123456789,
        params={"args": ["x-ui"], "token": "supersecret", "key": key},
        ok=False,
        result="failed token=abc Bearer abcdef123456",
    )
    storage.audit("login", telegram_id=999, params={"note": "unrelated"}, result="ok")
    storage.conn.execute(
        "UPDATE audit_log SET ts = ? WHERE action = 'login'", (now - 400 * 3600,)
    )

    for ts in (now - 7200, now - 60):
        storage.record_sample(
            SystemMetrics(
                cpu_percent=91.5,
                mem_percent=70.0,
                mem_total_bytes=1024**3,
                swap_percent=1.0,
                disk_percent=88.0,
                disk_free_bytes=10**9,
                load1=4.2,
                uptime_seconds=1000.0,
                tcp_connections=12,
                net_sent_bytes=0,
                net_recv_bytes=0,
                inode_percent=5.0,
                collected_at=ts,
            )
        )

    response = client.get(f"/api/incident?key={key}&hours=24")
    assert response.status_code == 200
    data = response.json()
    assert data["alert"]["key"] == key
    assert data["alert"]["states"][0]["key"] == key
    assert data["alert"]["outbox"][0]["state_key"] == key
    assert data["alert"]["mutes"][0]["key"] == key
    assert data["alert"]["candidates"][0]["key"] == key
    assert data["alert"]["feedback"][0]["key"] == key
    assert len(data["metrics"]) == 2
    assert all(
        isinstance(value, (int, float))
        for sample in data["metrics"]
        for value in sample["values"].values()
    )
    assert [entry["action"] for entry in data["audit"]] == ["reboot"]
    assert data["audit"][0]["source"] == "bot"
    assert data["summary"]["alerts"] == 5
    assert data["summary"]["audit"] == 1
    assert data["summary"]["order"] == "desc"
    assert data["terminal"] == {
        "available": False,
        "error": "",
        "sessions": [],
        "audit": [],
    }
    assert "supersecret" not in response.text
    assert "token=abc" not in response.text
    assert "Bearer abcdef123456" not in response.text
    assert data["audit"][0]["telegram_id"] == "…6789"
    assert data["audit"][0]["params"]["token"] == "***"

    stamps = [event["ts"] for event in data["timeline"]]
    assert stamps == sorted(stamps, reverse=True)
    assert {
        "alert",
        "outbox",
        "mute",
        "candidate",
        "feedback",
        "metric",
        "audit",
    } <= {event["type"] for event in data["timeline"]}
    assert "token=***" in str(data["timeline"])


def test_incident_api_terminal_is_sanitized_and_optional(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _mini_app(
        make_settings, storage, terminal_origin="https://term.example.com"
    )
    now = time.time()

    async def fake_call(
        method: str,
        path_query: str,
        *,
        secret: str,
        body: bytes = b"",
        base_url: str = "",
    ) -> dict[str, object]:
        if "sessions" in path_query:
            return {
                "sessions": [
                    {
                        "user_id": 123456789,
                        "root": True,
                        "opened_at": now - 60,
                        "age": 60,
                        "client": "web token=abc",
                    }
                ]
            }
        return {
            "entries": [
                {
                    "id": 1,
                    "ts": now - 30,
                    "telegram_id": 123456789,
                    "action": "terminal_open",
                    "ok": True,
                    "params": {"token": "supersecret", "user_id": 123456789},
                    "result": "token=abc",
                }
            ]
        }

    monkeypatch.setattr("vpsentra.webapp.terminal_admin_call", fake_call)
    response = client.get("/api/incident?key=disk")
    assert response.status_code == 200
    data = response.json()
    session = data["terminal"]["sessions"][0]
    assert session["telegram_id"] == "…6789"
    assert session["id"] != "123456789"
    assert "abc" not in session["client"]
    assert data["terminal"]["audit"][0]["params"]["token"] == "***"
    assert data["terminal"]["audit"][0]["telegram_id"] == "…6789"
    assert data["terminal"]["available"] is True
    assert data["summary"]["terminal_available"] is True
    assert "terminal" in {event["type"] for event in data["timeline"]}
    assert "supersecret" not in response.text
    assert "token=abc" not in response.text

    async def broken_call(
        method: str,
        path_query: str,
        *,
        secret: str,
        body: bytes = b"",
        base_url: str = "",
    ) -> dict[str, object]:
        raise HTTPException(status_code=503, detail="терминал недоступен")

    monkeypatch.setattr("vpsentra.webapp.terminal_admin_call", broken_call)
    fallback = client.get("/api/incident?key=disk")
    assert fallback.status_code == 200
    body = fallback.json()
    assert body["terminal"]["sessions"] == []
    assert body["terminal"]["audit"] == []
    assert body["terminal"]["available"] is False
    assert body["terminal"]["error"]
    assert body["summary"]["terminal_available"] is False


def test_incident_api_reports_storage_errors_as_503(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _mini_app(make_settings, storage)

    def broken(*_args: object, **_kwargs: object) -> object:
        raise sqlite3.OperationalError("state.db is gone")

    monkeypatch.setattr(storage, "list_alert_states", broken)
    assert client.get("/api/incident?key=disk").status_code == 503


def test_traffic_api_reports_deltas_growth_and_forecast(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    now = time.time()
    storage.record_traffic_snapshot(
        now - 86400,
        [InboundSummary("main", 443, "vless", True, 2, 100, 200, 1000)],
        [Subscription("alice@example.com", "main", True, 0, 630, 30, "s", 10, 20)],
    )
    storage.record_traffic_snapshot(
        now,
        [InboundSummary("main", 443, "vless", True, 2, 150, 350, 1000)],
        [Subscription("alice@example.com", "main", True, 0, 630, 330, "s", 110, 220)],
    )

    response = client.get("/api/traffic?hours=48")
    assert response.status_code == 200
    data = response.json()
    assert data["summary"]["delta_up_bytes"] == 50
    assert data["summary"]["delta_down_bytes"] == 150
    assert data["summary"]["delta_bytes"] == 200
    assert data["inbounds"][0]["name"] == "main"
    assert data["inbounds"][0]["delta_bytes"] == 200
    alice = data["clients"][0]
    assert alice["name"] == "alice@example.com"
    assert alice["parent"] == "main"
    assert alice["delta_up_bytes"] == 100
    assert alice["delta_down_bytes"] == 200
    assert alice["forecast_days"] == 1.0
    assert alice["growth_percent"] == 1000.0
    assert data["grew"][0]["name"] == "alice@example.com"
    assert TestClient(client.app).get("/api/traffic").status_code == 401


def test_tabs_scroll_on_desktop() -> None:
    static = Path(__file__).resolve().parents[1] / "vpsentra" / "webapp_static"
    css = (static / "style.css").read_text(encoding="utf-8")
    script = (static / "app.js").read_text(encoding="utf-8")
    assert ".tabs.is-dragging" in css
    assert "scrollbar-width: thin" in css
    assert 'tabsBar.addEventListener("wheel"' in script
    assert 'tabsBar.addEventListener("pointerdown"' in script


class FailingMonitor:
    async def snapshot(self) -> MonitorSnapshot:
        raise RuntimeError("panel down token=supersecret")


def test_status_falls_back_to_bot_snapshot_with_freshness(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=""
    )
    storage.set_job_status("periodic-check", ok=True, duration_ms=12)
    storage.set_job_status("prune", ok=False, error="disk token=supersecret")
    storage.set_snapshot_checkpoint(
        {
            "recorded_at": time.time() - 600,
            "system": None,
            "services": [],
            "panel": {
                "reachable": False,
                "status_code": None,
                "latency_ms": None,
                "error": None,
                "disabled": True,
            },
            "inbounds": [],
            "subscriptions": [],
            "checks": [],
            "warnings": ["бот не отвечает"],
            "unavailable": [],
            "total_used_bytes": 0,
            "active_clients": 0,
        }
    )
    app = create_app(
        _config(settings),
        monitor=FailingMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert (
        client.post(
            "/api/session", json={"initData": _init_data(settings.telegram_token)}
        ).status_code
        == 200
    )

    response = client.get("/api/status")

    assert response.status_code == 200, response.text
    body = response.json()
    freshness = body["freshness"]
    assert freshness["source"] == "bot_snapshot"
    assert freshness["stale"] is True
    assert freshness["age"] >= 600
    assert any("монитор не ответил" in reason for reason in freshness["reasons"])
    assert any("снимку" in reason for reason in freshness["reasons"])
    assert body["warnings"] == ["бот не отвечает"]
    jobs = {job["name"]: job for job in freshness["jobs"]}
    assert jobs["periodic-check"]["last_error"] == ""
    assert jobs["periodic-check"]["duration_ms"] == 12
    assert jobs["prune"]["last_error"] == "disk token=***"
    assert "supersecret" not in response.text


def test_status_includes_live_freshness_and_job_status(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, _ = _mini_app(make_settings, storage)
    storage.set_job_status("periodic-check", ok=True)

    body = client.get("/api/status").json()

    freshness = body["freshness"]
    assert freshness["source"] == "live"
    assert freshness["stale"] is False
    assert freshness["bot_online"] is True
    assert freshness["jobs"][0]["name"] == "periodic-check"
    script = (
        Path(__file__).resolve().parents[1] / "vpsentra" / "webapp_static" / "app.js"
    ).read_text(encoding="utf-8")
    assert "function renderFreshness" in script


def test_status_without_snapshot_or_checkpoint_is_503(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=""
    )
    app = create_app(
        _config(settings),
        monitor=FailingMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert (
        client.post(
            "/api/session", json={"initData": _init_data(settings.telegram_token)}
        ).status_code
        == 200
    )

    response = client.get("/api/status")

    assert response.status_code == 503
    assert "supersecret" not in response.text


def test_cookie_roundtrip_and_tamper() -> None:
    cookie = issue_cookie(SECRET, ADMIN_ID, 3600)
    assert verify_cookie(SECRET, cookie) == ADMIN_ID
    assert verify_cookie(SECRET, cookie + "0") is None
    assert verify_cookie(SECRET, issue_cookie(SECRET, ADMIN_ID, -1)) is None
    assert verify_cookie("x" * 40, cookie) is None


def test_session_and_read_only_api(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=""
    )
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)

    assert client.get("/api/status").status_code == 401
    assert client.post("/api/session", json={"initData": "bad"}).status_code == 401

    response = client.post(
        "/api/session", json={"initData": _init_data(settings.telegram_token)}
    )
    assert response.status_code == 200, response.text
    assert response.json()["user"]["id"] == ADMIN_ID

    status = client.get("/api/status")
    assert status.status_code == 200
    assert status.json()["panel"]["disabled"] is True
    assert "Content-Security-Policy" in status.headers
    assert client.get("/api/history").status_code == 200
    assert client.get("/api/audit").status_code == 200


def test_terminal_tab_origin_and_csp(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings, terminal_origin="https://term.example.com"),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    client.post("/api/session", json={"initData": _init_data(settings.telegram_token)})
    meta = client.get("/api/meta")
    assert meta.status_code == 200
    assert meta.json()["terminal_origin"] == "https://term.example.com"
    assert meta.json()["version"]
    assert meta.json()["language"] in {"ru", "en"}
    diagnostics = meta.json()["diagnostics"]
    assert diagnostics["thresholds"]["cpu_warn"] > 0
    assert diagnostics["panel_type"]
    assert "webapp_secret" not in diagnostics
    assert "telegram_token" not in str(diagnostics)
    policy = meta.headers["Content-Security-Policy"]
    assert "frame-src 'self' https://term.example.com" in policy


def test_logs_endpoint_only_for_watched_services(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    client.post("/api/session", json={"initData": _init_data(settings.telegram_token)})

    def fake_run(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        assert argv[0] == "journalctl"
        return subprocess.CompletedProcess(
            argv, 0, "line one\ntoken=supersecret\nline two\n", ""
        )

    monkeypatch.setattr("vpsentra.webapp.subprocess.run", fake_run)
    response = client.get("/api/logs?service=x-ui&lines=20")
    assert response.status_code == 200
    assert "line two" in response.json()["text"]
    assert "token=***" in response.json()["text"]
    assert "supersecret" not in response.json()["text"]
    assert client.get("/api/logs?service=ssh").status_code == 404


def test_session_ttl_can_be_selected_and_logout_works(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="ttl")},
    )

    info = client.get("/api/session/info")
    assert info.status_code == 200
    assert 900 in info.json()["ttl_choices"]

    changed = client.post("/api/session/ttl", json={"ttl": 900})
    assert changed.status_code == 200
    assert changed.json()["session_ttl"] == 900
    assert client.get("/api/session/info").json()["seconds_left"] <= 900

    assert client.post("/api/session/ttl", json={"ttl": 1}).status_code == 400
    assert client.post("/api/session/logout").status_code == 200
    assert client.get("/api/status").status_code == 401


def test_logout_revokes_only_current_cookie(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    login = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="revoke")},
    )
    assert login.status_code == 200, login.text
    current = client.cookies.get("vpsentra_session")
    other = issue_cookie(SECRET, ADMIN_ID, 3600)
    assert current

    assert client.post("/api/logout").status_code == 200
    client.cookies.set("vpsentra_session", current)
    assert client.get("/api/status").status_code == 401
    client.cookies.set("vpsentra_session", other)
    assert client.get("/api/status").status_code == 200


def test_csrf_required_for_public_origin(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    origin = "https://app.example.com"
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=origin
    )
    app = create_app(
        _config(settings, origin=origin),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app, base_url="https://testserver")
    login = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="csrf")},
    )
    assert login.status_code == 200, login.text
    token = login.json()["csrf"]
    assert token
    assert client.get("/api/meta").json()["csrf"] == token

    assert client.post("/api/session/ttl", json={"ttl": 900}).status_code == 403
    wrong = client.post(
        "/api/session/ttl",
        json={"ttl": 900},
        headers={"X-CSRF-Token": "wrong"},
    )
    assert wrong.status_code == 403
    changed = client.post(
        "/api/session/ttl",
        json={"ttl": 900},
        headers={"X-CSRF-Token": token},
    )
    assert changed.status_code == 200, changed.text
    rotated = changed.json()["csrf"]
    assert rotated and rotated != token
    assert client.get("/api/meta").json()["csrf"] == rotated


def test_webapp_sessions_list_and_revoke(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    login = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="web-sessions")},
        headers={"User-Agent": "TelegramBot/1 token=abc"},
    )
    assert login.status_code == 200, login.text
    current = client.cookies.get("vpsentra_session")
    assert current

    sessions = client.get("/api/sessions")
    assert sessions.status_code == 200, sessions.text
    data = sessions.json()
    assert data["count"] == 1
    row = data["sessions"][0]
    assert row["current"] is True
    assert row["telegram_id"] == "…"
    assert len(row["id"]) >= 16
    assert "token=abc" not in row["user_agent"]
    assert row["user_agent"].endswith("***")
    assert row["client_ip"]
    assert "testclient" not in row["client_ip"]

    legacy = issue_cookie(SECRET, ADMIN_ID, 3600)
    client.cookies.clear()
    client.cookies.set("vpsentra_session", legacy)
    assert client.get("/api/status").status_code == 200
    legacy_list = client.get("/api/sessions")
    assert legacy_list.status_code == 200
    assert legacy_list.json()["sessions"][0]["current"] is False

    client.cookies.clear()
    client.cookies.set("vpsentra_session", current)
    assert client.get("/api/sessions").json()["sessions"][0]["current"] is True
    revoked = client.post("/api/sessions/revoke", json={"id": row["id"]})
    assert revoked.status_code == 200, revoked.text
    assert client.get("/api/status").status_code == 401
    client.cookies.clear()
    client.cookies.set("vpsentra_session", legacy)
    assert client.get("/api/sessions").json()["count"] == 0
    assert client.post("/api/sessions/revoke", json={"id": "z" * 24}).status_code == 400

    actions = [
        str(item["action"])
        for item in storage.recent_audit(limit=10, action="session_revoke")
    ]
    assert actions == ["session_revoke"]


def test_webapp_sessions_revoke_cannot_touch_foreign_session(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert (
        client.post(
            "/api/session",
            json={"initData": _init_data(settings.telegram_token, nonce="foreign")},
        ).status_code
        == 200
    )
    storage.register_webapp_session("foreign-jti", 7, client_ip="10.0.0.7")
    foreign_id = session_opaque_id(SECRET, "foreign-jti")

    assert (
        client.post("/api/sessions/revoke", json={"id": foreign_id}).status_code == 404
    )
    assert len(storage.list_webapp_sessions(7)) == 1
    assert client.get("/api/sessions").json()["count"] == 1


def test_webapp_sessions_are_rate_limited(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert (
        client.post(
            "/api/session",
            json={
                "initData": _init_data(settings.telegram_token, nonce="session-limit")
            },
        ).status_code
        == 200
    )
    statuses = [client.get("/api/sessions").status_code for _ in range(31)]
    assert statuses[:-1] == [200] * 30
    assert statuses[-1] == 429
    assert client.post("/api/sessions/revoke", json={"id": "a" * 24}).status_code == 429


def test_webapp_sessions_revoke_requires_csrf(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    origin = "https://app.example.com"
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=origin
    )
    app = create_app(
        _config(settings, origin=origin),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app, base_url="https://testserver")
    login = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="session-csrf")},
    )
    assert login.status_code == 200, login.text
    token = login.json()["csrf"]
    body = {"id": "a" * 24}
    assert client.post("/api/sessions/revoke", json=body).status_code == 403
    assert (
        client.post(
            "/api/sessions/revoke",
            json=body,
            headers={"X-CSRF-Token": token, "Origin": "https://evil.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/sessions/revoke",
            json=body,
            headers={"X-CSRF-Token": token},
        ).status_code
        == 404
    )


def _backup_client(
    make_settings: Callable[..., Settings], storage: Storage, **overrides: object
) -> TestClient:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET, **overrides)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert (
        client.post(
            "/api/session",
            json={"initData": _init_data(settings.telegram_token, nonce="backup")},
        ).status_code
        == 200
    )
    return client


def test_backup_export_and_restore_dry_run(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _backup_client(make_settings, storage)
    storage.set_alert_state("rule:cpu", "critical", changed_at=100.0)

    response = client.post(
        "/api/backup/export",
        json={"passphrase": "passphrase-123", "delivery": "download"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["delivery"] == "download"
    assert data["size"] > 100
    assert "secret-token" not in data["content"]
    payload = decrypt_payload(data["content"], "passphrase-123")
    assert payload["config"]["language"] == "ru"

    storage.set_alert_state("rule:cpu", "warning", changed_at=200.0)
    dry = client.post(
        "/api/backup/import",
        json={"passphrase": "passphrase-123", "data": data["content"]},
    )
    assert dry.status_code == 200, dry.text
    assert dry.json()["dry_run"] is True
    assert dry.json()["counts"]["alert_state"] == 1
    assert storage.list_alert_states()[0]["state"] == "warning"

    restored = client.post(
        "/api/backup/import",
        json={
            "passphrase": "passphrase-123",
            "data": data["content"],
            "dry_run": False,
            "confirm": True,
        },
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["applied"]["alert_state"] == 1
    assert storage.list_alert_states()[0]["state"] == "critical"

    assert len(storage.recent_audit(limit=10, action="backup_export")) == 1
    assert len(storage.recent_audit(limit=10, action="backup_import")) == 2
    params = [
        str(item["params"])
        for item in storage.recent_audit(limit=10)
        if str(item["action"]) in {"backup_export", "backup_import"}
    ]
    assert all("passphrase-123" not in item for item in params)


def test_backup_export_reads_bot_db_and_queues_restore(
    make_settings: Callable[..., Settings], storage: Storage, tmp_path: Path
) -> None:
    """При раздельных базах экспорт читает базу бота, а импорт идёт через очередь."""
    bot_path = tmp_path / "bot-state.db"
    bot_storage = Storage(bot_path)
    try:
        bot_storage.set_alert_state("rule:bot", "critical", changed_at=111.0)
        storage.set_alert_state("rule:web", "warning", changed_at=222.0)
        settings = make_settings(
            webapp_enabled=True,
            webapp_secret=SECRET,
            update_spool_dir=tmp_path / "update",
        )
        app = create_app(
            _config(settings),
            monitor=FakeMonitor(),  # type: ignore[arg-type]
            storage=storage,
            analytics=LazyReadOnlyStorage(bot_path),
        )
        client = TestClient(app)
        assert (
            client.post(
                "/api/session",
                json={"initData": _init_data(settings.telegram_token, nonce="bot-db")},
            ).status_code
            == 200
        )

        exported = client.post(
            "/api/backup/export",
            json={"passphrase": "passphrase-123", "delivery": "download"},
        )
        assert exported.status_code == 200, exported.text
        content = exported.json()["content"]
        payload = decrypt_payload(content, "passphrase-123")
        conn = load_dump(payload)
        try:
            keys = [row[0] for row in conn.execute("SELECT key FROM alert_state")]
        finally:
            conn.close()
        assert keys == ["rule:bot"]

        bot_storage.set_alert_state("rule:bot", "warning", changed_at=333.0)
        dry = client.post(
            "/api/backup/import",
            json={"passphrase": "passphrase-123", "data": content},
        )
        assert dry.status_code == 200, dry.text
        assert dry.json()["counts"]["alert_state"] == 1

        restored = client.post(
            "/api/backup/import",
            json={
                "passphrase": "passphrase-123",
                "data": content,
                "dry_run": False,
                "confirm": True,
            },
        )
        assert restored.status_code == 200, restored.text
        body = restored.json()
        assert body["queued"] is True
        request_id = body["id"]
        assert request_id
        # Mini App не пишет в базу бота: состояние меняет только бот.
        assert bot_storage.list_alert_states()[0]["state"] == "warning"
        assert storage.list_alert_states()[0]["key"] == "rule:web"

        pending = client.get(f"/api/backup/import/status?id={request_id}")
        assert pending.status_code == 200, pending.text
        assert pending.json()["state"] == "queued"
        request = read_restore_request(settings.update_spool_dir, request_id)
        assert request is not None
        assert request["user_id"] == ADMIN_ID
        assert restore_request_path(settings.update_spool_dir, request_id).exists()
        rows = {
            table: [tuple(row) for row in values]
            for table, values in request["rows"].items()
        }
        applied = bot_storage.apply_backup_rows(rows, RESTORE_TABLES)
        assert applied["alert_state"] == 1
        write_restore_status(
            settings.update_spool_dir,
            request_id,
            state="done",
            progress=100,
            stage="Состояние восстановлено",
            applied=applied,
            user_id=ADMIN_ID,
        )
        restore_request_path(settings.update_spool_dir, request_id).unlink()
        done = client.get(f"/api/backup/import/status?id={request_id}")
        assert done.status_code == 200, done.text
        assert done.json()["state"] == "done"
        assert done.json()["applied"]["alert_state"] == 1
        assert bot_storage.list_alert_states()[0]["state"] == "critical"
        assert storage.list_alert_states()[0]["key"] == "rule:web"
        assert client.get("/api/backup/import/status?id=bad").status_code == 400
        unknown = client.get("/api/backup/import/status?id=unknownREQUEST1")
        assert unknown.status_code == 200
        assert unknown.json()["state"] == "unknown"
    finally:
        bot_storage.close()


def test_backup_api_rejects_bad_input_and_unauthenticated(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    anonymous = TestClient(app)
    assert (
        anonymous.post(
            "/api/backup/export", json={"passphrase": "passphrase-123"}
        ).status_code
        == 401
    )

    client = _backup_client(make_settings, storage)
    assert (
        client.post("/api/backup/export", json={"passphrase": "short"}).status_code
        == 400
    )
    assert (
        client.post(
            "/api/backup/export",
            json={"passphrase": "passphrase-123", "delivery": "unknown"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/backup/export",
            json={"passphrase": "passphrase-123", "delivery": "s3"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/backup/import",
            json={"passphrase": "passphrase-123", "data": "{}"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/backup/import",
            json={
                "passphrase": "passphrase-123",
                "data": "{}",
                "dry_run": False,
                "confirm": True,
            },
        ).status_code
        == 400
    )


def test_backup_delivery_to_telegram_and_s3(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        webapp_enabled=True,
        webapp_secret=SECRET,
        backup_s3_endpoint="https://s3.example.com",
        backup_s3_bucket="backups",
        backup_s3_access_key="access",
        backup_s3_secret_key="secret",
    )
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert (
        client.post(
            "/api/session",
            json={"initData": _init_data(settings.telegram_token, nonce="delivery")},
        ).status_code
        == 200
    )

    with respx.mock:
        route = respx.post(
            "https://api.telegram.org/bot123456789:AAconftest/sendDocument"
        ).mock(return_value=Response(200, json={"ok": True}))
        response = client.post(
            "/api/backup/export",
            json={"passphrase": "passphrase-123", "delivery": "telegram"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["destination"] == "telegram"
        assert "content" not in response.json()
        assert route.called

    with respx.mock:
        route = respx.put(
            url__regex=r"https://s3\.example\.com/backups/vpsentra/.*"
        ).mock(return_value=Response(200))
        response = client.post(
            "/api/backup/export",
            json={"passphrase": "passphrase-123", "delivery": "s3"},
        )
        assert response.status_code == 200, response.text
        assert urlsplit(response.json()["destination"]).hostname == "s3.example.com"
        assert "content" not in response.json()
        assert route.called


def test_backup_api_rate_limited_and_csrf(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _backup_client(make_settings, storage)
    statuses = [
        client.post(
            "/api/backup/export", json={"passphrase": "passphrase-123"}
        ).status_code
        for _ in range(11)
    ]
    assert statuses[:-1] == [200] * 10
    assert statuses[-1] == 429

    origin = "https://app.example.com"
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=origin
    )
    app = create_app(
        _config(settings, origin=origin),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    public = TestClient(app, base_url="https://testserver")
    assert (
        public.post(
            "/api/session",
            json={"initData": _init_data(settings.telegram_token, nonce="backup-csrf")},
        ).status_code
        == 200
    )
    body = {"passphrase": "passphrase-123"}
    assert public.post("/api/backup/export", json=body).status_code == 403
    token = public.get("/api/meta").json()["csrf"]
    assert (
        public.post(
            "/api/backup/export",
            json=body,
            headers={"X-CSRF-Token": token, "Origin": "https://evil.example"},
        ).status_code
        == 403
    )


def test_logs_history_and_update_are_rate_limited(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _mini_app(make_settings, storage)

    def fake_run(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "line\n", "")

    monkeypatch.setattr("vpsentra.webapp.subprocess.run", fake_run)
    monkeypatch.setattr(
        "vpsentra.webapp.check_for_update",
        lambda **_kw: UpdateInfo(
            current_version="1.0.0",
            current_sha="a" * 40,
            remote_sha="b" * 40,
            remote_version="1.1.0",
            remote_date="",
            remote_message="",
            update_available=False,
            repo="Hijackery/vpsentra",
        ),
    )
    logs = [client.get("/api/logs?service=x-ui").status_code for _ in range(31)]
    assert logs[-1] == 429
    history = [client.get("/api/history").status_code for _ in range(31)]
    assert history[-1] == 429
    update = [client.get("/api/update").status_code for _ in range(31)]
    assert update[-1] == 429


def test_history_reads_bot_analytics_storage(
    tmp_path: Path,
    make_settings: Callable[..., Settings],
) -> None:
    bot_db = tmp_path / "bot.db"
    web_db = tmp_path / "web.db"
    analytics = Storage(bot_db)
    analytics.record_sample(
        SystemMetrics(
            cpu_percent=12.0,
            mem_percent=40.0,
            mem_total_bytes=1024**3,
            swap_percent=0.0,
            disk_percent=30.0,
            disk_free_bytes=10**9,
            load1=0.1,
            uptime_seconds=100.0,
            tcp_connections=1,
            net_sent_bytes=0,
            net_recv_bytes=0,
        )
    )
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=Storage(web_db),
        analytics=analytics,
    )
    client = TestClient(app)
    client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="hist")},
    )

    response = client.get("/api/history?hours=24")
    assert response.status_code == 200
    assert response.json()
    assert "inode" in response.json()[0]
    assert "tcp" in response.json()[0]


def test_update_request_creates_spool_and_status(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = Path("/tmp") / "vpsentra-webapp-update-test"
    settings = make_settings(
        webapp_enabled=True,
        webapp_secret=SECRET,
        update_spool_dir=spool,
    )
    info = UpdateInfo(
        current_version="1.0.0",
        current_sha="a" * 40,
        remote_sha="b" * 40,
        remote_version="1.1.0",
        remote_date="29.10.2026 10:00 UTC",
        remote_message="Обновление",
        update_available=True,
        repo="Hijackery/vpsentra",
    )
    monkeypatch.setattr("vpsentra.webapp.check_for_update", lambda **_kw: info)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    client.post("/api/session", json={"initData": _init_data(settings.telegram_token)})

    created = client.post("/api/update/request")
    assert created.status_code == 200, created.text
    request_id = created.json()["id"]
    assert request_path(spool, request_id).is_file()
    assert read_json(request_path(spool, request_id))["user_id"] == ADMIN_ID  # type: ignore[index]

    queued = client.get(f"/api/update/status?request={request_id}")
    assert queued.status_code == 200
    assert queued.json()["state"] == "queued"

    write_status(
        spool,
        request_id,
        state="awaiting_confirmation",
        progress=20,
        stage="Ожидает подтверждения",
    )
    confirmed = client.get(f"/api/update/status?request={request_id}")
    assert confirmed.json()["state"] == "awaiting_confirmation"
    assert confirmed.json()["progress"] == 20
    assert status_path(spool, request_id).is_file()


def _seed_update_request(
    spool: Path,
    request_id: str,
    *,
    state: str = "awaiting_confirmation",
    user_id: int = 123456789,
    stage: str = "Ожидает подтверждения",
    detail: str = "",
    target_version: str = "1.7.0",
) -> None:
    write_json(
        request_path(spool, request_id),
        {
            "id": request_id,
            "user_id": user_id,
            "created_at": time.time(),
            "current_version": "1.6.0",
            "target_version": target_version,
            "target_sha": "b" * 40,
        },
    )
    write_status(
        spool,
        request_id,
        state=state,
        progress=20,
        stage=stage,
        detail=detail,
        target_version=target_version,
    )


def test_update_requests_api_auth_empty_and_scrubbing(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, settings = _mini_app(make_settings, storage)
    assert TestClient(client.app).get("/api/update/requests").status_code == 401
    assert client.get("/api/update/requests").json() == []

    spool = settings.update_spool_dir
    request_id = "update-req-0001"
    _seed_update_request(
        spool,
        request_id,
        stage="Ожидает token=supersecret",
        detail="Bearer abcdef123456",
        target_version="1.7.0 token=supersecret",
    )
    rows = client.get("/api/update/requests").json()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == request_id
    assert row["state"] == "awaiting_confirmation"
    assert row["progress"] == 20
    assert row["current_version"] == "1.6.0"
    assert row["target_version"].startswith("1.7.0")
    assert row["telegram_id"] == "…6789"
    assert row["cancellable"] is True
    assert row["stage"] == "Ожидает token=***"
    assert row["detail"] == "Bearer ***"
    text = json.dumps(rows)
    assert "supersecret" not in text
    assert "abcdef" not in text
    assert "123456789" not in text

    _seed_update_request(spool, "update-req-0002", state="running")
    _seed_update_request(spool, "update-req-0003", state="done")
    assert len(client.get("/api/update/requests?limit=1").json()) == 1
    assert len(client.get("/api/update/requests?limit=2").json()) == 2
    assert len(client.get("/api/update/requests?limit=999").json()) == 3


def test_update_cancel_api_auth_unknown_and_running(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, settings = _mini_app(make_settings, storage)
    assert (
        TestClient(client.app)
        .post("/api/update/cancel", json={"id": "unknown-0001"})
        .status_code
        == 401
    )

    unknown = client.post("/api/update/cancel", json={"id": "unknown-0001"})
    assert unknown.status_code == 404
    assert unknown.json()["state"] == "unknown"
    assert client.post("/api/update/cancel", json={"id": "bad id"}).status_code == 400

    spool = settings.update_spool_dir
    request_id = "cancel-req-0001"
    _seed_update_request(spool, request_id, state="running")
    conflict = client.post("/api/update/cancel", json={"id": request_id})
    assert conflict.status_code == 409
    assert conflict.json()["state"] == "running"
    assert status_path(spool, request_id).is_file()
    assert request_path(spool, request_id).is_file()

    rows = storage.recent_audit(action="update_cancel")
    assert len(rows) == 2
    assert all(row["ok"] == 0 for row in rows)
    assert "supersecret" not in json.dumps([row["result"] for row in rows])


def test_update_cancel_api_cancels_queued_and_audits(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, settings = _mini_app(make_settings, storage)
    spool = settings.update_spool_dir
    request_id = "cancel-req-0002"
    _seed_update_request(spool, request_id, state="queued")

    response = client.post("/api/update/cancel", json={"id": request_id})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "state": "cancelled"}
    status = read_json(status_path(spool, request_id))
    assert status is not None
    assert status["state"] == "cancelled"
    assert not request_path(spool, request_id).exists()

    rows = storage.recent_audit(action="update_cancel")
    assert len(rows) == 1
    assert rows[0]["ok"] == 1
    assert rows[0]["telegram_id"] == ADMIN_ID
    assert rows[0]["result"] == "отменено до запуска"
    api_rows = client.get("/api/audit?action=update_cancel").json()
    assert api_rows[0]["telegram_id"] == "…"
    assert "supersecret" not in json.dumps(api_rows)


def test_update_cancel_api_rejects_cross_origin(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client, settings = _mini_app(make_settings, storage, origin="https://app.example")
    client.cookies.set("vpsentra_session", issue_cookie(SECRET, ADMIN_ID, 3600))
    spool = settings.update_spool_dir
    _seed_update_request(spool, "cancel-req-0003", state="queued")
    response = client.post(
        "/api/update/cancel",
        json={"id": "cancel-req-0003"},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert read_json(status_path(spool, "cancel-req-0003"))["state"] == "queued"  # type: ignore[index]


def test_metrics_and_health_endpoints(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    index = client.get("/")
    assert index.status_code == 200
    assert "no-store" in index.headers["Cache-Control"]
    assert f"/app.js?v={__version__}" in index.text
    assert f"v{__version__}" in index.text or "__VERSION__" not in index.text
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "vpsentra_up 1" in metrics.text
    assert "vpsentra_build_info" in metrics.text

    guarded = make_settings(
        webapp_enabled=True,
        webapp_secret=SECRET,
        webapp_metrics_token="m" * 20,
    )
    guarded_app = create_app(
        _config(guarded),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    guarded_client = TestClient(guarded_app)
    assert guarded_client.get("/metrics").status_code == 401
    assert (
        guarded_client.get(
            "/metrics", headers={"Authorization": "Bearer " + "m" * 20}
        ).status_code
        == 200
    )


def test_update_endpoint_is_cached_and_health_is_public(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    calls: list[int] = []

    def fake_update(**_kwargs: object) -> UpdateInfo:
        calls.append(1)
        return UpdateInfo(
            current_version="1.0.0",
            current_sha="a" * 40,
            remote_sha="b" * 40,
            remote_version="1.1.0",
            remote_date="29.10.2026 10:00 UTC",
            remote_message="Обновление",
            update_available=True,
            repo="Hijackery/vpsentra",
        )

    monkeypatch.setattr("vpsentra.webapp.check_for_update", fake_update)
    client = TestClient(app)

    assert client.get("/healthz").status_code == 200
    assert client.get("/api/update").status_code == 401
    client.post("/api/session", json={"initData": _init_data(settings.telegram_token)})

    first = client.get("/api/update")
    second = client.get("/api/update")

    assert first.status_code == 200
    assert first.json()["update_available"] is True
    assert first.json()["current_sha"] == "aaaaaaa"
    assert second.json() == first.json()
    assert calls == [1]


def test_2fa_gate_for_webapp(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        webapp_enabled=True,
        webapp_secret=SECRET,
        require_2fa=True,
        totp_secret=TOTP_SECRET,
    )
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    init_data = _init_data(settings.telegram_token)

    no_code = client.post("/api/session", json={"initData": init_data})
    assert no_code.status_code == 401
    assert no_code.json()["detail"]["code"] == "totp_required"

    wrong = client.post("/api/session", json={"initData": init_data, "totp": "000000"})
    assert wrong.status_code == 401
    assert wrong.json()["detail"]["code"] == "totp_invalid"

    code = totp_code(TOTP_SECRET)
    accepted = client.post("/api/session", json={"initData": init_data, "totp": code})
    assert accepted.status_code == 200, accepted.text
    assert client.get("/api/status").status_code == 200

    replay = TestClient(app).post(
        "/api/session", json={"initData": init_data, "totp": code}
    )
    assert replay.status_code == 401
    assert replay.json()["detail"]["code"] == "totp_replay"


def test_non_admin_is_rejected(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    response = client.post(
        "/api/session", json={"initData": _init_data(settings.telegram_token, 999)}
    )
    assert response.status_code == 403


def test_config_requires_secret(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    base = (
        "TELEGRAM_BOT_TOKEN=123456:ABC\n"
        "TELEGRAM_ADMIN_IDS=42\n"
        "PANEL_URL=https://panel.example.com\n"
        "PANEL_API_TOKEN=t\n"
        "SERVICES=x-ui\n"
        "WEBAPP_ENABLED=1\n"
    )
    env.write_text(base + "WEBAPP_SECRET=short\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="WEBAPP_SECRET"):
        load_settings(env)
    env.write_text(base + f"WEBAPP_SECRET={SECRET}\n", encoding="utf-8")
    config = WebAppConfig.load(env)
    assert config.secret == SECRET


def test_installer_webapp_flag() -> None:
    from vpsentra.settings import BASE_DIR

    text = (BASE_DIR / "install.sh").read_text(encoding="utf-8")
    assert "--webapp" in text
    assert "vpsentra-webapp.service" in text
    assert "create_app_from_env" in text
    assert "WEBAPP_TERMINAL_ORIGIN" in text
    assert "terminal-ssh" in text
    assert 'TERM_SSH_DIR="$TERM_HOME/terminal-ssh"' in text
    assert 'chmod 600 "$TERM_SSH_KEY"' in text


def test_mini_app_has_help_tab() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert '["help", "Помощь"]' in js
    assert "function renderHelp()" in js
    assert 'state.active === "help"' in js
    assert "Если 2FA выключена, TOTP не запрашивается нигде" in js
    assert "loadUpdate" in js
    assert 'input.value = ""' in js
    assert "vpsentra.pins" in js
    assert "Настроить дашборд" in js
    assert "renderServiceDetail" in js
    # Вкладка «Помощь» объясняет, где менять настройки и как узнать значение ключа.
    assert '["Настройки", "Все настройки хранятся в <code>.env</code>' in js
    assert '["Settings", "All settings are in <code>.env</code>' in js
    assert "vpsentra-menu explain KEY" in js
    assert "Пороги и алерты" in js


def test_mini_app_has_audit_tab() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert '["audit", "Аудит"]' in js
    assert "function renderAuditShell()" in js
    assert "function loadAudit(" in js
    assert 'state.active === "audit"' in js
    assert "data-audit-filter" in js
    assert "data-audit-more" in js
    assert "data-audit-row" in js
    assert "auditRows" in js
    assert "/api/audit?" in js
    assert "audit-day-label" in js
    assert "audit-row" in js
    assert "data-audit-refresh" in js
    assert "audit-summary" in js
    assert "auditClock" in js
    assert "auditDayLabel" in js
    assert "auditActionLabel" in js


def test_mini_app_has_theme_switcher() -> None:
    from vpsentra.settings import BASE_DIR

    static = BASE_DIR / "vpsentra" / "webapp_static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")
    assert 'id="theme"' in html
    assert "vpsentra.theme" in js
    assert "THEME_VALUES" in js
    assert "cycleTheme" in js
    assert "data-theme" in js
    assert '[data-theme="black"]' in css
    assert ".theme-icon" in css


def test_mini_app_has_alerts_tab() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert '["alerts", "Алерты"]' in js
    assert "function renderAlertsShell()" in js
    assert "function loadAlerts(" in js
    assert 'state.active === "alerts"' in js
    assert "/api/alerts?limit=50" in js
    assert "renderAlertsBody" in js
    assert "renderServer" in js
    assert "health-ring" in js
    assert "renderTrafficDonut" in js
    assert "vpsentra.lang" in js
    assert "renderMetricDetail" in js
    assert "global-search" in js
    assert "data-request-update" in js
    assert "/api/update/status" in js
    assert "update-progress" in js
    assert "renderDiagnostics" in js
    assert '["diag", "Диагностика"]' in js
    assert "data-export-subs" in js
    assert "syncBackButton" in js
    assert "HapticFeedback" in js
    assert "subs-filter" in js


def test_mini_app_has_incident_timeline() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "data-incident-key" in js
    assert "function loadIncident(" in js
    assert "function renderIncidentDetail(" in js
    assert "function renderIncidentBody(" in js
    assert "/api/incident?" in js
    assert 'kind === "incident"' in js
    assert 'openDetail("incident"' in js
    assert "incidentToken" in js
    assert "timeline" in js
    assert "Единая лента инцидента" in js
    assert "Incident timeline" in js


def test_mini_app_has_traffic_analytics() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "/api/traffic?hours=48" in js
    assert "function trafficAnalyticsHtml()" in js
    assert "function loadTraffic(" in js
    assert "function formatForecast(" in js
    assert 'state.active === "traffic"' in js
    assert "traffic-analytics" in js
    assert "Кто вырос" in js


def test_mini_app_has_update_center() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "function renderUpdateCenter()" in js
    assert "function loadUpdateCenter(" in js
    assert "function cancelUpdateRequest(" in js
    assert "/api/update/requests?limit=10" in js
    assert "/api/update/cancel" in js
    assert "data-cancel-update" in js
    assert "data-refresh-update-center" in js
    assert "Центр обновлений" in js
    assert "tg.showConfirm" in js
    assert "UPDATE_STATE_LABELS" in js


def test_mini_app_has_session_management() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "function renderMaintenance()" in js
    assert "function webappSessionsBodyHtml()" in js
    assert "function renderWebappSessionsBody()" in js
    assert "function loadWebappSessions(" in js
    assert "function revokeWebappSession(" in js
    assert "function doRevokeWebappSession(" in js
    assert '"/api/sessions"' in js
    assert '"/api/sessions/revoke"' in js
    assert "data-refresh-webapp-sessions" in js
    assert "data-revoke-webapp-session" in js
    assert "Активные сессии" in js
    assert "Active sessions" in js


def test_mini_app_has_backup_ui() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert '"/api/backup/export"' in js
    assert '"/api/backup/import"' in js
    assert "/api/backup/import/status?id=" in js
    assert "function pollBackupRestore(" in js
    assert "payload.queued" in js
    assert "function backupResultHtml()" in js
    assert "async function exportBackup()" in js
    assert "async function doImportBackup(" in js
    assert "function importBackup(" in js
    assert 'id="backup-delivery"' in js
    assert 'value="download"' in js
    assert 'value="clipboard"' in js
    assert 'value="screen"' in js
    assert 'value="telegram"' in js
    assert 'value="s3"' in js
    assert "data-backup-export" in js
    assert "data-backup-dry-run" in js
    assert "data-backup-import" in js
    assert "backup-actions" in js
    assert 'download: t("Файл скачан", "File downloaded")' in js
    assert "Бэкап и восстановление" in js
    assert "Backup and restore" in js


def test_mini_app_maintenance_controls_wrap_on_mobile() -> None:
    """Кнопки «Обслуживания» не должны вылезать за экран телефона."""
    from vpsentra.settings import BASE_DIR

    css = (BASE_DIR / "vpsentra" / "webapp_static" / "style.css").read_text(
        encoding="utf-8"
    )
    assert ".toolbar { display: flex; flex-wrap: wrap;" in css
    assert ".toolbar > * { min-width: 0; max-width: 100%; }" in css
    assert ".backup-actions > .ghost, .backup-actions > .primary" in css
    assert "text-overflow: ellipsis" in css


def test_cookie_flags(make_settings: Callable[..., Settings], storage: Storage) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    response = client.post(
        "/api/session", json={"initData": _init_data(settings.telegram_token)}
    )
    cookie = response.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" not in cookie

    secure_app = create_app(
        _config(settings, origin="https://app.example.com"),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    secure_response = TestClient(secure_app).post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="secure")},
    )
    secure_cookie = secure_response.headers.get("set-cookie", "").lower()
    assert "secure" in secure_cookie
    assert "samesite=none" in secure_cookie


def test_webapp_uses_own_state_path_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "web.env"
    env_file.write_text(
        "\n".join(
            [
                "TELEGRAM_BOT_TOKEN=123456789:AAtest",
                "TELEGRAM_ADMIN_IDS=42",
                "WEBAPP_ENABLED=1",
                f"WEBAPP_SECRET={SECRET}",
                "STATE_PATH=/var/lib/vpsentra/state.db",
            ]
        ),
        encoding="utf-8",
    )
    own_state = tmp_path / "webapp" / "state.db"
    monkeypatch.setenv("WEBAPP_STATE_PATH", str(own_state))

    config = WebAppConfig.load(env_file)

    assert config.settings.state_path == own_state


def test_webapp_starts_without_bot_database(
    tmp_path: Path, make_settings: Callable[..., Settings], storage: Storage
) -> None:
    """Мини-App не должна падать с 502, пока базы бота ещё нет."""
    from dataclasses import replace

    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    config = replace(
        _config(settings), bot_state_path=tmp_path / "missing" / "state.db"
    )
    app = create_app(
        config,
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    login = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="no-bot-db")},
    )
    assert login.status_code == 200, login.text
    status = client.get("/api/status")
    assert status.status_code == 200, status.text
    freshness = status.json()["freshness"]
    assert freshness["bot_online"] is None
    assert freshness["bot_state_error"] is True
    assert client.get("/api/alerts").status_code == 503
    history = client.get("/api/history")
    assert history.status_code == 503
    assert history.json()["detail"] == "история недоступна"


def test_auth_screen_uses_brand_logo_not_legacy_initials() -> None:
    script = (
        Path(__file__).resolve().parents[1] / "vpsentra" / "webapp_static" / "app.js"
    ).read_text(encoding="utf-8")
    assert '<div class="auth-mark" aria-hidden="true">SS</div>' not in script
    assert (
        '<div class="auth-mark" aria-hidden="true"><img src="/logo.svg" alt=""></div>'
        in script
    )
    css = (
        Path(__file__).resolve().parents[1] / "vpsentra" / "webapp_static" / "style.css"
    ).read_text(encoding="utf-8")
    assert ".auth-mark img" in css
    assert 't("база бота недоступна", "bot database unavailable")' in script
    assert 't("нет данных", "no data")' in script


def test_metrics_requires_token_behind_reverse_proxy(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    assert client.get("/metrics").status_code == 200
    # Caddy ходит с loopback: без токена внешний запрос не должен видеть метрики.
    proxied = client.get("/metrics", headers={"X-Forwarded-For": "203.0.113.9"})
    assert proxied.status_code == 401
    forwarded = client.get("/metrics", headers={"Forwarded": "for=203.0.113.9"})
    assert forwarded.status_code == 401


def test_api_post_body_limit_returns_413_before_auth(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    too_big = client.post(
        "/api/backup/export",
        content=b"x" * (64 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )
    assert too_big.status_code == 413
    # Импорт бэкапа допускает файл до 8 МБ: тело 70 КБ не режется общим лимитом.
    import_body = json.dumps({"data": "x" * 70_000, "passphrase": "password1"})
    large_import = client.post(
        "/api/backup/import",
        content=import_body,
        headers={"Content-Type": "application/json"},
    )
    assert large_import.status_code == 401


def test_metrics_non_ascii_token_returns_401(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        webapp_enabled=True,
        webapp_secret=SECRET,
        webapp_metrics_token="m" * 20,
    )
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    response = client.get("/metrics", headers={b"authorization": b"Bearer \xc3\xa9"})
    assert response.status_code == 401


def test_session_ttl_rotation_revokes_previous_cookie(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(webapp_enabled=True, webapp_secret=SECRET)
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    login = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce="rotate")},
    )
    assert login.status_code == 200, login.text
    old_cookie = client.cookies.get("vpsentra_session")
    assert old_cookie
    changed = client.post("/api/session/ttl", json={"ttl": 900})
    assert changed.status_code == 200, changed.text
    new_cookie = client.cookies.get("vpsentra_session")
    assert new_cookie and new_cookie != old_cookie
    assert client.get("/api/status").status_code == 200
    client.cookies.clear()
    client.cookies.set("vpsentra_session", old_cookie)
    assert client.get("/api/status").status_code == 401


def test_export_subs_neutralizes_csv_formulas() -> None:
    from vpsentra.settings import BASE_DIR

    js = (BASE_DIR / "vpsentra" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "/^[=+\\-@\\t\\r\\n]/" in js
