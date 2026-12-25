"""Обзор узлов: строки, алерты, текст для бота и API Mini App."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from telegram import Chat, Message, Update, User
from telegram.constants import ChatType

from vpsentra.alerts import Rule
from vpsentra.app import MonitorBot
from vpsentra.masking import mask_telegram_id
from vpsentra.models import (
    MonitorSnapshot,
    PanelHealth,
    ServiceStatus,
    SystemMetrics,
)
from vpsentra.nodes import (
    collect_node_rows,
    local_node_row,
    node_findings,
    node_row_from_snapshot,
    render_nodes_text,
)
from vpsentra.settings import Settings
from vpsentra.storage import Storage
from vpsentra.webapp import WebAppConfig, create_app

ADMIN_ID = 42
SECRET = "n" * 40


def _snapshot() -> MonitorSnapshot:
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
            ServiceStatus(
                name="x-ui",
                active=True,
                sub_state="running",
                active_state="active",
                main_pid=1,
                since="",
                restarts=0,
                memory_bytes=1,
                cpu_percent=0.1,
            )
        ],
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


def _remote(node: str, received_at: float, *, active: bool = True) -> dict[str, object]:
    return {
        "node": node,
        "received_at": received_at,
        "system": {"cpu_percent": 55.0, "mem_percent": 60.0, "disk_percent": 70.0},
        "services": [
            {"name": "x-ui", "active": active},
            {"name": "fail2ban", "active": True},
        ],
    }


def test_collect_nodes_local_first_and_sorted(
    make_settings: Callable[..., Settings],
) -> None:
    settings = make_settings(node_name="central")
    now = time.time()
    local = local_node_row(settings, _snapshot(), now=now)
    raw: list[Any] = [
        _remote("vps9", now - 10),
        _remote("vps2", now - 5000, active=False),
        {"node": ""},
        "not-a-dict",
    ]
    rows = collect_node_rows(local, raw, now=now)
    assert [row["node"] for row in rows] == ["central", "vps2", "vps9"]
    assert rows[0]["source"] == "local" and rows[0]["online"] is True
    assert rows[0]["system"]["cpu_percent"] == 12.0
    assert rows[1]["online"] is False
    assert rows[1]["services"]["down"] == ["x-ui"]
    assert rows[2]["online"] is True
    assert rows[2]["age_seconds"] == 10.0
    assert node_row_from_snapshot({"node": "x"})["online"] is False


def test_node_findings_offline_and_down_service(
    make_settings: Callable[..., Settings],
) -> None:
    settings = make_settings(node_name="central")
    now = time.time()
    local = local_node_row(settings, _snapshot(), now=now)
    rows = collect_node_rows(
        local,
        [
            _remote("vps2", now - 10, active=False),
            _remote("vps3", now - 5000),
            _remote("vps4", now - 10),
        ],
        now=now,
    )
    findings = node_findings(rows)
    by_key = {item.state_key: item for item in findings}
    assert set(by_key) == {
        "node:vps2:service:x-ui",
        "node:vps3",
    }
    assert all(item.rule is Rule.node for item in findings)
    assert "не на связи" in by_key["node:vps3"].title
    assert "vps2" in by_key["node:vps2:service:x-ui"].title


def test_render_nodes_text_escapes_and_shows_metrics(
    make_settings: Callable[..., Settings],
) -> None:
    settings = make_settings(node_name="central")
    now = time.time()
    local = local_node_row(settings, _snapshot(), now=now)
    rows = collect_node_rows(local, [_remote("vps<script>", now - 30)], now=now)
    text = render_nodes_text(rows)
    assert "central" in text
    assert "vps&lt;script&gt;" in text
    assert "<script>" not in text
    assert "CPU 55%" in text
    assert "службы 2/2" in text
    empty = render_nodes_text([local])
    assert "Удалённых узлов пока нет" in empty


def _init_data(token: str) -> str:
    data = {
        "auth_date": str(int(time.time())),
        "query_id": "nodes-test",
        "user": json.dumps(
            {"id": ADMIN_ID, "first_name": "Admin"}, separators=(",", ":")
        ),
    }
    check = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**data, "hash": digest})


class FakeMonitor:
    async def snapshot(self) -> MonitorSnapshot:
        return _snapshot()


def test_nodes_api_requires_login_and_lists_rows(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    settings = make_settings(
        node_name="central",
        webapp_enabled=True,
        webapp_secret=SECRET,
    )
    config = WebAppConfig(
        settings=settings,
        secret=SECRET,
        host="127.0.0.1",
        port=8787,
        public_origin="",
        session_ttl=3600,
    )
    app = create_app(
        config,
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    assert TestClient(app).get("/api/nodes").status_code == 401

    now = time.time()
    storage.set_node_snapshot("vps9", _remote("vps9", now), received_at=now)
    storage.set_node_snapshot("vps2", _remote("vps2", now), received_at=now - 5000)
    storage.set_node_snapshot(
        "vps2",
        {
            "node": "vps2",
            "services": [{"name": "bad", "active": False, "error": "token=abc"}],
            "password": "hunter2",
        },
        received_at=now - 5000,
    )
    client = TestClient(app)
    login = client.post(
        "/api/session", json={"initData": _init_data(settings.telegram_token)}
    )
    assert login.status_code == 200, login.text
    response = client.get("/api/nodes")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["local"]["node"] == "central"
    assert body["local"]["source"] == "local"
    assert body["user"] == mask_telegram_id(ADMIN_ID)
    assert [row["node"] for row in body["nodes"]] == ["vps2", "vps9"]
    assert body["nodes"][0]["online"] is False
    assert body["nodes"][1]["online"] is True
    assert "hunter2" not in response.text
    assert "token=abc" not in response.text


@pytest.fixture
async def bot_app(
    make_settings: Callable[..., Settings],
) -> AsyncIterator[MonitorBot]:
    instance = MonitorBot(
        make_settings(
            admin_ids=(ADMIN_ID,),
            panel_url="http://127.0.0.1:1",
            panel_timeout=0.5,
            node_name="central",
        )
    )
    try:
        yield instance
    finally:
        await instance.monitor.close()
        instance.storage.close()


async def test_bot_cmd_nodes_renders_local_and_remote(
    bot_app: MonitorBot,
) -> None:
    bot_app.storage.set_node_snapshot("vps2", _remote("vps2", time.time()))
    telegram_bot = AsyncMock()
    message = Message(
        message_id=1,
        date=datetime.now(tz=timezone.utc),
        chat=Chat(id=1, type=ChatType.PRIVATE),
        from_user=User(id=ADMIN_ID, first_name="a", is_bot=False),
        text="/nodes",
    )
    message.set_bot(telegram_bot)
    update = Update(update_id=1, message=message)

    class _Context:
        args: list[str] = []

    await bot_app.cmd_nodes(update, _Context())  # type: ignore[arg-type]
    text = telegram_bot.send_message.await_args.kwargs["text"]
    assert "central" in text
    assert "vps2" in text
    assert "на связи" in text
    assert telegram_bot.send_message.await_args.kwargs.get("reply_markup") is not None
