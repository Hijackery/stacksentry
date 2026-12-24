"""Мультисерверность: приём снимков агентов, защита, изоляция и агент."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from vpsentra.agent import (
    AgentConfig,
    AgentConfigError,
    collect_snapshot,
    load_agent_config,
    send_snapshot,
)
from vpsentra.cluster import (
    AGENT_MAX_SERVICES,
    parse_agent_tokens,
    sanitize_agent_snapshot,
    sign_agent_request,
    valid_node_name,
    verify_agent_request,
)
from vpsentra.models import (
    MonitorSnapshot,
    PanelHealth,
    ServiceStatus,
    SystemMetrics,
)
from vpsentra.settings import BASE_DIR, ConfigError, Settings, load_settings
from vpsentra.storage import Storage
from vpsentra.webapp import WebAppConfig, create_app

TOKEN_A = "agent-token-aaaaaaaaaaaaaaaa"
TOKEN_B = "agent-token-bbbbbbbbbbbbbbbb"
SECRET = "m" * 40


class FakeMonitor:
    async def snapshot(self) -> MonitorSnapshot:
        return MonitorSnapshot(
            system=None,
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


def _config(settings: Settings) -> WebAppConfig:
    return WebAppConfig(
        settings=settings,
        secret=SECRET,
        host="127.0.0.1",
        port=8787,
        public_origin="",
        session_ttl=3600,
    )


def _client(
    make_settings: Callable[..., Settings],
    storage: Storage,
    *,
    enabled: bool = True,
    tokens: str = f"vps2={TOKEN_A},vps3={TOKEN_B}",
) -> TestClient:
    settings = make_settings(
        webapp_enabled=True,
        webapp_secret=SECRET,
        agent_api_enabled=enabled,
        agent_tokens=tokens,
    )
    app = create_app(
        _config(settings),
        monitor=FakeMonitor(),  # type: ignore[arg-type]
        storage=storage,
    )
    return TestClient(app)


def _payload(node: str = "vps2") -> dict[str, object]:
    return {
        "node": node,
        "collected_at": time.time(),
        "system": {
            "cpu_percent": 12.5,
            "mem_percent": 40.0,
            "disk_percent": 55.0,
            "mem_total_bytes": 1024,
            "load1": 0.4,
            "extra": "лишнее поле",
        },
        "services": [
            {
                "name": "x-ui",
                "active": True,
                "sub_state": "running",
                "active_state": "active",
                "main_pid": 10,
            },
            {"name": "bad", "active": False, "error": "token=supersecret123"},
        ],
        "secrets": "password=hunter2",
    }


def _signed(
    body: dict[str, object],
    token: str,
    *,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = sign_agent_request(token, raw, timestamp=timestamp, nonce=nonce)
    headers["Content-Type"] = "application/json"
    return raw, headers


def test_agent_tokens_parser_validates_pairs() -> None:
    parsed = parse_agent_tokens(f"vps2={TOKEN_A}, vps3={TOKEN_B}")
    assert parsed == {"vps2": TOKEN_A, "vps3": TOKEN_B}
    assert valid_node_name("vps2")
    assert not valid_node_name("-bad")
    assert not valid_node_name("bad name")
    for raw in (
        "vps2",
        f"= {TOKEN_A}",
        "vps2=short",
        f"vps2={TOKEN_A},vps2={TOKEN_B}",
        f"bad node={TOKEN_A}",
    ):
        with pytest.raises(ValueError):
            parse_agent_tokens(raw)


def test_agent_signature_and_timestamp_checks() -> None:
    body = b'{"node":"vps2"}'
    stamp = int(time.time())
    headers = sign_agent_request(TOKEN_A, body, timestamp=stamp, nonce="a" * 32)
    assert verify_agent_request(TOKEN_A, headers, body, now=stamp + 1) is None
    assert "устарела" in str(
        verify_agent_request(TOKEN_A, headers, body, now=stamp + 1000)
    )
    assert (
        verify_agent_request(TOKEN_A, headers, body + b"x", now=stamp + 1)
        == "неверная подпись"
    )
    assert (
        verify_agent_request(
            TOKEN_B,
            headers,
            body,
            now=stamp + 1,
        )
        == "неверная подпись"
    )
    no_nonce = dict(headers)
    no_nonce["X-Vpsentra-Nonce"] = "short"
    assert "nonce" in str(verify_agent_request(TOKEN_A, no_nonce, body, now=stamp + 1))


def test_agent_snapshot_sanitizer_limits_fields() -> None:
    raw = {
        "node": "ignored",
        "system": {"cpu_percent": 999, "mem_percent": "x", "password": "hunter2"},
        "services": [
            {"name": f"svc{i}", "active": i % 2 == 0, "memory_bytes": -5}
            for i in range(AGENT_MAX_SERVICES + 5)
        ],
    }
    snapshot = sanitize_agent_snapshot(raw, "vps2", received_at=100.0)
    assert snapshot["node"] == "vps2"
    assert snapshot["received_at"] == 100.0
    system = snapshot["system"]
    assert isinstance(system, dict)
    assert system["cpu_percent"] == 100.0
    assert system["mem_percent"] == 0.0
    assert "password" not in system
    services = snapshot["services"]
    assert isinstance(services, list)
    assert len(services) == AGENT_MAX_SERVICES
    assert services[0]["memory_bytes"] == 0
    with pytest.raises(ValueError):
        sanitize_agent_snapshot(["not", "dict"], "vps2")


def test_agent_endpoint_disabled_without_token_and_with_wrong_token(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    disabled = _client(make_settings, storage, enabled=False)
    raw, headers = _signed(_payload(), TOKEN_A)
    assert (
        disabled.post("/api/agent/snapshot", content=raw, headers=headers).status_code
        == 404
    )

    client = _client(make_settings, storage)
    unsigned = client.post("/api/agent/snapshot", content=raw)
    assert unsigned.status_code == 401
    wrong_raw, wrong_headers = _signed(_payload(), "wrong-token-cccccccccccccccc")
    wrong = client.post("/api/agent/snapshot", content=wrong_raw, headers=wrong_headers)
    assert wrong.status_code == 401
    assert TOKEN_A not in wrong.text
    assert TOKEN_B not in wrong.text
    rows = storage.recent_audit(20)
    failures = [
        row for row in rows if row["action"] == "agent_snapshot" and not row["ok"]
    ]
    assert len(failures) >= 2
    for row in failures:
        assert TOKEN_A not in str(row["result"])
        assert TOKEN_A not in str(row["params"])


def test_agent_endpoint_rejects_chunked_oversized_body_without_content_length(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _client(make_settings, storage)
    chunks = (b"x" * 65536 for _ in range(6))
    response = client.post("/api/agent/snapshot", content=chunks)
    assert response.status_code == 413


def test_agent_endpoint_accepts_and_cleans_snapshot(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _client(make_settings, storage)
    raw, headers = _signed(_payload(), TOKEN_A)
    response = client.post("/api/agent/snapshot", content=raw, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["node"] == "vps2"

    snapshot = storage.get_node_snapshot("vps2")
    assert snapshot is not None
    system = snapshot["system"]
    assert isinstance(system, dict)
    assert system["cpu_percent"] == 12.5
    assert "extra" not in system
    assert "secrets" not in snapshot
    services = snapshot["services"]
    assert isinstance(services, list)
    assert services[1]["error"] == "token=***"
    audit = [
        row for row in storage.recent_audit(10) if row["action"] == "agent_snapshot"
    ]
    assert audit and audit[0]["ok"]
    assert "vps2" in str(audit[0]["params"])
    assert TOKEN_A not in str(audit[0]["result"])


def test_agent_endpoint_rejects_replay_stale_and_forged_requests(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _client(make_settings, storage)
    raw, headers = _signed(_payload(), TOKEN_A, nonce="b" * 32)
    assert (
        client.post("/api/agent/snapshot", content=raw, headers=headers).status_code
        == 200
    )
    replay = client.post("/api/agent/snapshot", content=raw, headers=headers)
    assert replay.status_code == 409

    stale_raw, stale_headers = _signed(
        _payload(), TOKEN_A, timestamp=int(time.time()) - 1000
    )
    stale = client.post("/api/agent/snapshot", content=stale_raw, headers=stale_headers)
    assert stale.status_code == 401
    assert "устарела" in stale.text

    forged_headers = dict(headers)
    forged_headers["X-Vpsentra-Signature"] = "0" * 64
    forged_headers["X-Vpsentra-Nonce"] = "c" * 32
    forged = client.post("/api/agent/snapshot", content=raw, headers=forged_headers)
    assert forged.status_code == 401

    mismatch_raw, mismatch_headers = _signed(_payload(node="vps3"), TOKEN_A)
    mismatch = client.post(
        "/api/agent/snapshot", content=mismatch_raw, headers=mismatch_headers
    )
    assert mismatch.status_code == 403
    assert storage.get_node_snapshot("vps3") is None


def test_agent_endpoint_isolates_nodes(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _client(make_settings, storage)
    raw_a, headers_a = _signed(_payload("vps2"), TOKEN_A)
    raw_b, headers_b = _signed(_payload("vps3"), TOKEN_B)
    assert (
        client.post("/api/agent/snapshot", content=raw_a, headers=headers_a).status_code
        == 200
    )
    assert (
        client.post("/api/agent/snapshot", content=raw_b, headers=headers_b).status_code
        == 200
    )

    # Токен второго узла не может перезаписать первый.
    forged_a, forged_headers_a = _signed(_payload("vps2"), TOKEN_B)
    denied = client.post(
        "/api/agent/snapshot", content=forged_a, headers=forged_headers_a
    )
    assert denied.status_code == 403

    snapshot_a = storage.get_node_snapshot("vps2")
    snapshot_b = storage.get_node_snapshot("vps3")
    assert snapshot_a is not None and snapshot_b is not None
    assert snapshot_a["node"] == "vps2"
    assert snapshot_b["node"] == "vps3"
    listed = storage.list_node_snapshots()
    assert [item["node"] for item in listed] == ["vps2", "vps3"]
    storage.delete_node_snapshot("vps3")
    assert storage.get_node_snapshot("vps3") is None
    assert [item["node"] for item in storage.list_node_snapshots()] == ["vps2"]


def test_agent_endpoint_rate_limits_per_node(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    client = _client(make_settings, storage, tokens=f"vps2={TOKEN_A}")
    for index in range(60):
        raw, headers = _signed(_payload(), TOKEN_A, nonce=f"{index:032d}")
        response = client.post("/api/agent/snapshot", content=raw, headers=headers)
        assert response.status_code == 200, (index, response.text)
    raw, headers = _signed(_payload(), TOKEN_A, nonce=f"{60:032d}")
    limited = client.post("/api/agent/snapshot", content=raw, headers=headers)
    assert limited.status_code == 429


def test_agent_config_validation(tmp_path: Path) -> None:
    good = AgentConfig(
        central_url="https://panel.example.com",
        token=TOKEN_A,
        node="vps2",
        services=("x-ui",),
    )
    assert good.node == "vps2"

    with pytest.raises(AgentConfigError):
        load_agent_config(tmp_path / "missing.env")

    def check(line: str) -> None:
        env_file = tmp_path / "agent.env"
        env_file.write_text(line, encoding="utf-8")
        with pytest.raises(AgentConfigError):
            load_agent_config(env_file)

    check(
        f"AGENT_CENTRAL_URL=http://example.com\nAGENT_TOKEN={TOKEN_A}\nAGENT_NODE_NAME=vps2\n"
    )
    check(
        "AGENT_CENTRAL_URL=https://example.com\nAGENT_TOKEN=short\nAGENT_NODE_NAME=vps2\n"
    )
    check(
        f"AGENT_CENTRAL_URL=https://example.com\nAGENT_TOKEN={TOKEN_A}\n"
        "AGENT_NODE_NAME=bad name\n"
    )
    check(
        f"AGENT_CENTRAL_URL=https://example.com\nAGENT_TOKEN={TOKEN_A}\n"
        "AGENT_NODE_NAME=vps2\nAGENT_VERIFY_TLS=false\n"
    )
    check(
        f"AGENT_CENTRAL_URL=https://example.com\nAGENT_TOKEN={TOKEN_A}\n"
        "AGENT_NODE_NAME=vps2\nAGENT_INTERVAL=5\n"
    )

    env_file = tmp_path / "agent.env"
    env_file.write_text(
        "AGENT_CENTRAL_URL=http://127.0.0.1:8787\n"
        f"AGENT_TOKEN={TOKEN_A}\n"
        "AGENT_NODE_NAME=vps2\n"
        "AGENT_INTERVAL=30\n"
        "AGENT_VERIFY_TLS=false\n"
        "AGENT_SERVICES=x-ui,fail2ban\n",
        encoding="utf-8",
    )
    loaded = load_agent_config(env_file)
    assert loaded.central_url == "http://127.0.0.1:8787"
    assert loaded.interval == 30
    assert loaded.verify_tls is False
    assert loaded.services == ("x-ui", "fail2ban")


async def test_agent_collect_snapshot_reads_metrics_and_services(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSystem:
        def __init__(self, disk_path: str) -> None:
            self.disk_path = disk_path

        def collect(self) -> SystemMetrics:
            return SystemMetrics(
                cpu_percent=7.0,
                mem_percent=20.0,
                mem_total_bytes=1024,
                swap_percent=0.0,
                disk_percent=30.0,
                disk_free_bytes=100,
                load1=0.1,
                uptime_seconds=10.0,
                tcp_connections=2,
                net_sent_bytes=3,
                net_recv_bytes=4,
            )

    class FakeServices:
        def __init__(self, units: tuple[str, ...]) -> None:
            self.units = units

        async def collect(self) -> list[ServiceStatus]:
            return [
                ServiceStatus(
                    name=self.units[0],
                    active=True,
                    sub_state="running",
                    active_state="active",
                    main_pid=5,
                    since="",
                    restarts=0,
                    memory_bytes=10,
                    cpu_percent=0.5,
                )
            ]

    monkeypatch.setattr("vpsentra.agent.SystemCollector", FakeSystem)
    monkeypatch.setattr("vpsentra.agent.ServiceCollector", FakeServices)
    payload = await collect_snapshot(("x-ui",), "/")
    system = payload["system"]
    assert isinstance(system, dict)
    assert system["cpu_percent"] == 7.0
    services = payload["services"]
    assert isinstance(services, list)
    assert services[0]["name"] == "x-ui"
    assert services[0]["active"] is True


async def test_agent_send_snapshot_signs_request() -> None:
    config = AgentConfig(
        central_url="https://panel.example.com",
        token=TOKEN_A,
        node="vps2",
    )
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["error"] = verify_agent_request(TOKEN_A, request.headers, request.content)
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        ok, error = await send_snapshot(config, {"node": "vps2"}, client=client)
    assert ok and error == ""
    assert seen["url"] == "https://panel.example.com/api/agent/snapshot"
    assert seen["auth"] == f"Bearer {TOKEN_A}"
    assert seen["error"] is None

    def fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "неверный токен"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        ok, error = await send_snapshot(config, {"node": "vps2"}, client=client)
    assert not ok
    assert error == "HTTP 401"


def test_agent_settings_validation(tmp_path: Path) -> None:
    base = (
        "TELEGRAM_BOT_TOKEN=123456789:AArealish\n"
        "TELEGRAM_ADMIN_IDS=42\n"
        "PANEL_URL=https://panel.example.com\n"
        "PANEL_API_TOKEN=token\n"
    )
    path = tmp_path / ".env"
    path.write_text(base + "AGENT_API_ENABLED=1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="AGENT_TOKENS"):
        load_settings(path)

    path.write_text(base + "AGENT_TOKENS=vps2=short\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="AGENT_TOKENS"):
        load_settings(path)

    path.write_text(
        base
        + "AGENT_TOKENS=vps2=agent-token-aaaaaaaaaaaaaaaa\n"
        + "AGENT_CENTRAL_URL=http://example.com\n"
        + "AGENT_TOKEN=agent-token-aaaaaaaaaaaaaaaa\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="AGENT_CENTRAL_URL"):
        load_settings(path)


def test_install_agent_script_help() -> None:
    script = BASE_DIR / "vpsentra-agent.sh"
    result = subprocess.run(
        ["bash", str(script), "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--central" in result.stdout
    assert "--token" in result.stdout
