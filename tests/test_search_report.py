"""Поиск по данным Mini App и экспорт отчёта для поддержки."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import sqlite3
import time
from collections.abc import Callable
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from stacksentry import __version__
from stacksentry.models import (
    HealthCheck,
    InboundSummary,
    MonitorSnapshot,
    PanelHealth,
    ServiceStatus,
    Severity,
    Subscription,
    SystemMetrics,
)
from stacksentry.settings import Settings
from stacksentry.storage import Storage
from stacksentry.webapp import WebAppConfig, _csv_cell, create_app, issue_cookie

ADMIN_ID = 42
SECRET = "r" * 40


def _config(settings: Settings) -> WebAppConfig:
    return WebAppConfig(
        settings=settings,
        secret=SECRET,
        host="127.0.0.1",
        port=8787,
        public_origin="",
        session_ttl=3600,
    )


def _init_data(token: str, user_id: int = ADMIN_ID, *, nonce: str = "search") -> str:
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
    def __init__(self) -> None:
        self.inbounds = [
            InboundSummary("Main, Inbound", 443, "vless", True, 2, 10, 20, 100),
            InboundSummary("Second", 8443, "trojan", False, 0, 0, 0, 0),
        ]
        self.subscriptions = [
            Subscription(
                "alice@example.com",
                "Main, Inbound token=subsecret",
                True,
                0,
                1000,
                120,
                "sub-xyz-123",
                40,
                80,
            )
        ]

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
            services=[
                ServiceStatus("x-ui", True, "running", "active", 10, "", 0, 0, 0.0)
            ],
            panel=PanelHealth(
                reachable=False,
                status_code=None,
                latency_ms=None,
                error="token=panelsecret",
                disabled=False,
            ),
            inbounds=self.inbounds,
            subscriptions=self.subscriptions,
            checks=[
                HealthCheck("tls", Severity.ok, "TLS", "token=checksecret"),
            ],
            warnings=["Bearer reportbearer123456", "token=warnsecret"],
            unavailable=frozenset({"panel"}),
        )


def _mini_app(
    make_settings: Callable[..., Settings],
    storage: Storage,
    *,
    nonce: str = "search",
) -> TestClient:
    settings = make_settings(
        webapp_enabled=True, webapp_secret=SECRET, webapp_public_origin=""
    )
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    client = TestClient(app)
    response = client.post(
        "/api/session",
        json={"initData": _init_data(settings.telegram_token, nonce=nonce)},
    )
    assert response.status_code == 200, response.text
    return client


def _seed(storage: Storage) -> None:
    storage.audit(
        "restart_service",
        telegram_id=123456789,
        params={
            "service": "x-ui",
            "token": "auditsecret",
            "user_id": 987654321,
        },
        ok=False,
        result="failed token=auditsecret Bearer abcdef123456",
    )
    storage.audit("login", telegram_id=42, ok=True, result="ok")
    storage.set_alert_state("disk-space", "critical", changed_at=200.0)
    storage.mute("disk-space", 60)
    storage.enqueue_alert(
        state_key="disk-space",
        rule="disk-space",
        severity="critical",
        title="Disk almost full",
        detail="check https://panel.example/?token=alertsecret",
        resolve="clean up",
    )
    row_id = storage.list_outbox()[0]["id"]
    storage.retry_alert(row_id, "Bearer alertsecret123456", 0.0)
    storage.set_alert_candidate("disk-space", "critical", seen=3, first_seen=1.0)
    storage.record_false_positive("disk-space")


def test_search_auth_validation_and_rate_limit(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _mini_app(make_settings, storage)
    assert TestClient(client.app).get("/api/search?q=reboot").status_code == 401
    forged = TestClient(client.app)
    forged.cookies.set("stacksentry_session", issue_cookie(SECRET, 7, 3600))
    assert forged.get("/api/search?q=reboot").status_code == 401

    empty = client.get("/api/search?q=")
    assert empty.status_code == 200
    data = empty.json()
    assert data["total"] == 0
    assert data["groups"] == {
        "audit": [],
        "alerts": {
            "states": [],
            "outbox": [],
            "mutes": [],
            "candidates": [],
            "feedback": [],
        },
        "inbounds": [],
        "subscriptions": [],
    }
    short = client.get("/api/search?q=a")
    assert short.status_code == 200
    assert short.json()["total"] == 0
    long_query = "x" * 300
    clamped = client.get("/api/search", params={"q": long_query, "limit": 999})
    assert clamped.status_code == 200
    assert len(clamped.json()["query"]) <= 128
    assert clamped.json()["limit"] == 50

    statuses = [client.get("/api/search?q=ab").status_code for _ in range(31)]
    assert statuses[-1] == 429


def test_search_groups_matching_masking_and_scrubbing(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _mini_app(make_settings, storage)
    _seed(storage)

    audit = client.get("/api/search", params={"q": "x-ui"})
    assert audit.status_code == 200
    body = audit.json()
    assert body["query"] == "x-ui"
    assert len(body["groups"]["audit"]) == 1
    row = body["groups"]["audit"][0]
    assert row["action"] == "restart_service"
    assert row["telegram_id"] == "…6789"
    assert row["params"]["token"] == "***"
    assert row["params"]["user_id"] == "…4321"
    assert "auditsecret" not in audit.text
    assert "123456789" not in audit.text
    assert "987654321" not in audit.text
    assert "Bearer ***" in audit.text

    alerts = client.get("/api/search", params={"q": "disk-space"}).json()
    groups = alerts["groups"]["alerts"]
    for key in ("states", "outbox", "mutes", "candidates", "feedback"):
        assert groups[key], key
    alert_text = json.dumps(alerts)
    assert "alertsecret" not in alert_text
    assert "token=***" in alert_text
    assert "Bearer ***" in alert_text

    inbound = client.get("/api/search", params={"q": "vless"}).json()
    assert [item["remark"] for item in inbound["groups"]["inbounds"]] == [
        "Main, Inbound"
    ]
    by_port = client.get("/api/search", params={"q": "8443"}).json()
    assert [item["protocol"] for item in by_port["groups"]["inbounds"]] == ["trojan"]
    by_protocol = client.get("/api/search", params={"q": "VLES"}).json()
    assert len(by_protocol["groups"]["inbounds"]) == 1

    subs = client.get("/api/search", params={"q": "alice@example.com"}).json()
    assert len(subs["groups"]["subscriptions"]) == 1
    assert subs["groups"]["subscriptions"][0]["sub_id"] == "sub-xyz-123"
    assert "subsecret" not in json.dumps(subs)
    assert "token=***" in json.dumps(subs)
    by_sub_id = client.get("/api/search", params={"q": "sub-xyz"}).json()
    assert len(by_sub_id["groups"]["subscriptions"]) == 1

    limited = client.get("/api/search", params={"q": "disk-space", "limit": 1}).json()
    assert all(len(items) <= 1 for items in limited["groups"]["alerts"].values())
    assert limited["total"] == sum(
        len(items) for items in limited["groups"]["alerts"].values()
    )


def test_search_handles_sqlite_errors(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _mini_app(make_settings, storage)
    _seed(storage)

    def boom(*_args: object, **_kwargs: object) -> list[sqlite3.Row]:
        raise sqlite3.OperationalError("db locked")

    monkeypatch.setattr(storage, "recent_audit", boom)
    assert client.get("/api/search?q=disk").status_code == 503


def test_report_json_csv_headers_and_scrubbing(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _mini_app(make_settings, storage)
    _seed(storage)
    assert TestClient(client.app).get("/api/report").status_code == 401
    assert client.get("/api/report?format=xml").status_code == 400

    response = client.get("/api/report")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    data = response.json()
    assert data["version"] == __version__
    sections = data["sections"]
    for key in (
        "system",
        "snapshot",
        "audit",
        "alerts",
        "inbounds",
        "subscriptions",
    ):
        assert key in sections
        assert key in data
    assert sections["system"]["cpu_percent"] == 12.0
    assert sections["snapshot"]["panel"]["error"] == "token=***"
    assert sections["snapshot"]["warnings"] == ["Bearer ***", "token=***"]
    restart = next(
        item for item in sections["audit"] if item["action"] == "restart_service"
    )
    assert restart["telegram_id"] == "…6789"
    assert restart["params"]["token"] == "***"
    for key in ("states", "outbox", "mutes", "candidates", "feedback"):
        assert sections["alerts"][key]
    assert sections["inbounds"][0]["remark"] == "Main, Inbound"
    assert "token=***" in sections["subscriptions"][0]["inbound_remark"]
    text = json.dumps(data)
    for secret in (
        "auditsecret",
        "alertsecret",
        "subsecret",
        "panelsecret",
        "checksecret",
        "warnsecret",
        "reportbearer123456",
        "abcdef123456",
        "123456789",
        "987654321",
    ):
        assert secret not in text

    csv_response = client.get("/api/report?format=csv")
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    disposition = csv_response.headers["content-disposition"]
    assert "attachment" in disposition
    assert "stacksentry-report.csv" in disposition
    parsed = list(csv.reader(io.StringIO(csv_response.text)))
    assert parsed[0] == ["section", "type", "id", "name", "field", "value"]
    assert all(len(row) == 6 for row in parsed)
    sections_seen = {row[0] for row in parsed[1:]}
    assert {
        "system",
        "snapshot",
        "audit",
        "alerts",
        "inbounds",
        "subscriptions",
    } <= sections_seen
    for secret in (
        "auditsecret",
        "alertsecret",
        "subsecret",
        "panelsecret",
        "checksecret",
        "warnsecret",
        "reportbearer123456",
        "abcdef123456",
        "123456789",
    ):
        assert secret not in csv_response.text
    assert "token=***" in csv_response.text


def test_report_rate_limit_and_sqlite_error(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _mini_app(make_settings, storage)
    statuses = [client.get("/api/report?format=json").status_code for _ in range(31)]
    assert statuses[-1] == 429

    other = _mini_app(make_settings, storage, nonce="report-error")

    def boom(*_args: object, **_kwargs: object) -> list[sqlite3.Row]:
        raise sqlite3.OperationalError("db locked")

    monkeypatch.setattr(storage, "list_alert_states", boom)
    assert other.get("/api/report").status_code == 503


def test_static_search_and_report_ui() -> None:
    from stacksentry.settings import BASE_DIR

    js = (BASE_DIR / "stacksentry" / "webapp_static" / "app.js").read_text(
        encoding="utf-8"
    )
    for token in (
        "/api/search?q=",
        "scheduleServerSearch",
        "loadServerSearch",
        "renderServerSearchResults",
        "data-search-audit",
        "data-search-alert",
        "data-search-inbound",
        "data-search-subscription",
        "data-retry-search",
        'data-report="json"',
        'data-report="csv"',
        "downloadReport",
        'credentials: "same-origin"',
        ".blob()",
        "Content-Disposition",
        "300",
        "renderReportCard",
    ):
        assert token in js, token
    assert "applySearchFilter" in js
    assert "global-search" in js
    assert "serverResultRow" in js
    assert "esc(" in js
    assert "t(" in js


def test_csv_cells_neutralize_formula_injection() -> None:
    assert _csv_cell("=1+1") == "'=1+1"
    assert _csv_cell("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert _csv_cell("-2+3") == "'-2+3"
    assert _csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert _csv_cell("\t=1") == "'\t=1"
    assert _csv_cell("\r=1") == "'\r=1"
    assert _csv_cell("\n=1") == "'\n=1"
    assert _csv_cell("обычный текст") == "обычный текст"
    assert _csv_cell(12) == "12"
    assert _csv_cell(True) == "true"
    assert _csv_cell(None) == ""
