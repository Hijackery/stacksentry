"""Отчёт по расписанию: расписание, маскирование, доставка и отсутствие дублей."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from stacksentry.app import MonitorBot
from stacksentry.app_jobs import (
    REPORT_LAST_ATTEMPT_KEY,
    REPORT_LAST_SLOT_KEY,
    REPORT_RETRY_SECONDS,
)
from stacksentry.models import (
    InboundSummary,
    MonitorSnapshot,
    PanelHealth,
    ServiceStatus,
    Subscription,
    SystemMetrics,
)
from stacksentry.report import (
    render_report_text,
    report_document,
    report_payload,
    report_slot,
)
from stacksentry.settings import ConfigError, Settings, load_settings


def _ts(year: int, month: int, day: int, hour: int, minute: int) -> float:
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


def _metrics() -> SystemMetrics:
    return SystemMetrics(
        cpu_percent=42.0,
        mem_percent=55.0,
        mem_total_bytes=1024**3,
        swap_percent=1.0,
        disk_percent=63.0,
        disk_free_bytes=10**9,
        load1=0.5,
        uptime_seconds=1000.0,
        tcp_connections=10,
        net_sent_bytes=1000,
        net_recv_bytes=2000,
    )


def _snapshot() -> MonitorSnapshot:
    return MonitorSnapshot(
        system=_metrics(),
        services=[
            ServiceStatus(
                name="x-ui",
                active=True,
                sub_state="running",
                active_state="active",
                main_pid=123,
                since="",
                restarts=0,
                memory_bytes=1,
                cpu_percent=0.1,
            )
        ],
        panel=PanelHealth(
            reachable=True,
            status_code=200,
            latency_ms=10.0,
            error=None,
        ),
        inbounds=[
            InboundSummary(
                remark="VLESS",
                port=443,
                protocol="vless",
                enabled=True,
                clients=3,
                up_bytes=100,
                down_bytes=200,
                total_bytes=300,
            )
        ],
        subscriptions=[
            Subscription(
                email="user@example.com",
                inbound_remark="VLESS",
                enabled=True,
                expiry_time_ms=int(time.time() * 1000) + 86400_000,
                total_bytes=1000,
                used_bytes=500,
            )
        ],
        warnings=["token=supersecret123"],
    )


@pytest.fixture
async def report_bot(
    make_settings: Callable[..., Settings],
) -> AsyncIterator[MonitorBot]:
    settings = make_settings(
        report_enabled=True,
        report_interval_hours=1,
        report_chat_id=777,
        language="ru",
    )
    instance = MonitorBot(settings)
    try:
        yield instance
    finally:
        await instance.monitor.close()
        instance.storage.close()


def test_report_slot_daily_changes_at_time() -> None:
    before = report_slot(_ts(2026, 5, 10, 8, 59), daily_time="09:00")
    at = report_slot(_ts(2026, 5, 10, 9, 0), daily_time="09:00")
    after = report_slot(_ts(2026, 5, 10, 23, 0), daily_time="09:00")
    next_day = report_slot(_ts(2026, 5, 11, 9, 1), daily_time="09:00")
    assert before != at
    assert at == after
    assert next_day != at
    # Утро до времени отчёта относится к периоду вчерашнего дня.
    assert before == report_slot(_ts(2026, 5, 9, 9, 0), daily_time="09:00")


def test_report_slot_interval_changes_every_n_hours() -> None:
    first = report_slot(0.0, interval_hours=2)
    same = report_slot(7199.0, interval_hours=2)
    next_period = report_slot(7200.0, interval_hours=2)
    assert first == same
    assert next_period != first


async def test_scheduled_report_sends_once_and_sets_status(
    report_bot: MonitorBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = _snapshot()
    sent: list[tuple[int, str]] = []

    async def fake_snapshot() -> MonitorSnapshot:
        return snapshot

    async def fake_notify(chat_id: int, text: str, **kwargs: object) -> bool:
        sent.append((chat_id, text))
        assert kwargs.get("force_new") is True
        return True

    monkeypatch.setattr(report_bot, "snapshot", fake_snapshot)
    monkeypatch.setattr(report_bot, "_notify", fake_notify)
    report_bot.storage.set_meta(REPORT_LAST_SLOT_KEY, "i:0")

    await report_bot.job_scheduled_report(None)  # type: ignore[arg-type]

    assert len(sent) == 1
    assert sent[0][0] == 777
    assert "CPU 42%" in sent[0][1]
    assert "x-ui 🟢" in sent[0][1]
    assert "supersecret123" not in sent[0][1]
    slot = report_slot(time.time(), interval_hours=1)
    assert report_bot.storage.get_meta(REPORT_LAST_SLOT_KEY) == slot
    status = report_bot.storage.get_job_status("scheduled-report")
    assert status is not None
    assert status["last_error"] == ""
    assert status["last_run"] > 0

    # Тот же период: повторный запуск молчит.
    await report_bot.job_scheduled_report(None)  # type: ignore[arg-type]
    assert len(sent) == 1


async def test_scheduled_report_retries_after_failure_without_spam(
    report_bot: MonitorBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = _snapshot()
    attempts: list[int] = []
    ok = False

    async def fake_snapshot() -> MonitorSnapshot:
        return snapshot

    async def fake_notify(chat_id: int, text: str, **kwargs: object) -> bool:
        attempts.append(chat_id)
        return ok

    monkeypatch.setattr(report_bot, "snapshot", fake_snapshot)
    monkeypatch.setattr(report_bot, "_notify", fake_notify)
    report_bot.storage.set_meta(REPORT_LAST_SLOT_KEY, "i:0")

    await report_bot.job_scheduled_report(None)  # type: ignore[arg-type]
    assert len(attempts) == 1
    assert report_bot.storage.get_meta(REPORT_LAST_SLOT_KEY) == "i:0"
    status = report_bot.storage.get_job_status("scheduled-report")
    assert status is not None
    assert status["last_error"]

    # Повтор в пределах паузы не долбит Telegram.
    await report_bot.job_scheduled_report(None)  # type: ignore[arg-type]
    assert len(attempts) == 1

    # Пауза прошла и Telegram принимает: отчёт уходит, период закрывается.
    slot = report_slot(time.time(), interval_hours=1)
    report_bot.storage.set_meta(
        REPORT_LAST_ATTEMPT_KEY,
        f"{slot}@{int(time.time()) - REPORT_RETRY_SECONDS - 1}",
    )
    ok = True
    await report_bot.job_scheduled_report(None)  # type: ignore[arg-type]
    assert len(attempts) == 2
    assert report_bot.storage.get_meta(REPORT_LAST_SLOT_KEY) == slot
    status = report_bot.storage.get_job_status("scheduled-report")
    assert status is not None
    assert status["last_error"] == ""


async def test_scheduled_report_sends_json_document(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(
        report_enabled=True,
        report_interval_hours=1,
        report_chat_id=777,
        report_format="json",
    )
    bot = MonitorBot(settings)
    snapshot = _snapshot()
    docs: list[tuple[int, dict[str, object]]] = []

    async def fake_snapshot() -> MonitorSnapshot:
        return snapshot

    async def fake_notify(chat_id: int, text: str, **kwargs: object) -> bool:
        return True

    async def fake_document(
        chat_id: int, payload: dict[str, object], text: str, **kwargs: object
    ) -> bool:
        docs.append((chat_id, payload))
        return True

    try:
        monkeypatch.setattr(bot, "snapshot", fake_snapshot)
        monkeypatch.setattr(bot, "_notify", fake_notify)
        monkeypatch.setattr(bot, "_send_report_document", fake_document)
        bot.storage.set_meta(REPORT_LAST_SLOT_KEY, "i:0")
        await bot.job_scheduled_report(None)  # type: ignore[arg-type]
    finally:
        await bot.monitor.close()
        bot.storage.close()
    assert len(docs) == 1
    assert docs[0][0] == 777
    assert "supersecret123" not in json.dumps(docs[0][1], ensure_ascii=False)


def test_report_payload_and_files_mask_ids_and_secrets(settings: Settings) -> None:
    snapshot = _snapshot()
    snapshot = MonitorSnapshot(
        system=snapshot.system,
        services=snapshot.services,
        panel=snapshot.panel,
        inbounds=snapshot.inbounds,
        subscriptions=snapshot.subscriptions,
        warnings=["token=supersecret123", "=cmd|' /C calc'!A0"],
    )
    audit_rows = [
        {
            "id": 1,
            "ts": 123.0,
            "telegram_id": 123456789,
            "action": "restart_service",
            "ok": True,
            "params": {"telegram_id": 987654321, "password": "hunter2"},
            "result": "token=abcdef123456",
        }
    ]
    alert_rows = [
        {"key": "cpu", "state": "warning", "changed_at": 1.0, "telegram_id": 555666777}
    ]
    payload = report_payload(
        snapshot,
        settings,
        alert_rows=alert_rows,
        audit_rows=audit_rows,
        now=1_764_000_000.0,
    )
    dumped = json.dumps(payload, ensure_ascii=False)
    for secret in (
        "supersecret123",
        "hunter2",
        "abcdef123456",
        "123456789",
        "987654321",
        "555666777",
    ):
        assert secret not in dumped, secret
    assert payload["audit"][0]["telegram_id"] == "…6789"
    assert payload["audit"][0]["params"]["telegram_id"] == "…4321"
    assert payload["audit"][0]["params"]["password"] == "***"
    assert payload["audit"][0]["result"] == "token=***"

    text = render_report_text(payload, language="ru")
    assert "Отчёт StackSentry" in text
    assert "supersecret123" not in text
    assert "Замечания: 2" in text
    english = render_report_text(payload, language="en")
    assert "StackSentry report" in english
    assert "Warnings: 2" in english

    csv_text = report_document(payload, "csv")
    assert "supersecret123" not in csv_text
    assert "'=cmd" in csv_text
    assert "…6789" in csv_text
    json_text = report_document(payload, "json")
    assert "supersecret123" not in json_text
    assert "…6789" in json_text


def test_report_settings_validation(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "TELEGRAM_BOT_TOKEN=123456789:AArealish\n"
        "TELEGRAM_ADMIN_IDS=42\n"
        "PANEL_URL=https://panel.example.com\n"
        "PANEL_API_TOKEN=token\n"
        "REPORT_TIME=25:00\n"
        "REPORT_FORMAT=xml\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as error:
        load_settings(path)
    assert "REPORT_TIME" in str(error.value)
    assert "REPORT_FORMAT" in str(error.value)
