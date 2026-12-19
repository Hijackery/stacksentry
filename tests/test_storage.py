"""Проверки хранилища: метрики, состояния алертов, аудит."""

from __future__ import annotations

import time

from stacksentry.models import InboundSummary, Subscription, SystemMetrics
from stacksentry.storage import Storage
from stacksentry.traffic import build_traffic_report


def make_metrics(cpu: float, mem: float, *, ts: float) -> SystemMetrics:
    return SystemMetrics(
        cpu_percent=cpu,
        mem_percent=mem,
        mem_total_bytes=1024**3,
        swap_percent=0.0,
        disk_percent=10.0,
        disk_free_bytes=10**9,
        load1=0.5,
        uptime_seconds=3600.0,
        tcp_connections=5,
        net_sent_bytes=1,
        net_recv_bytes=2,
        collected_at=ts,
    )


def test_sample_is_stored_and_pruned(storage: Storage) -> None:
    now = time.time()
    storage.record_sample(make_metrics(10.0, 20.0, ts=now - 7200))
    storage.record_sample(make_metrics(30.0, 40.0, ts=now))

    latest = storage.get_latest_sample()
    assert latest is not None
    assert latest["cpu"] == 30.0

    storage.prune_samples(now - 3600)
    rows = storage.get_series(0, limit=100)
    assert len(rows) == 1


def test_series_groups_by_hour(storage: Storage) -> None:
    base = 1_700_000_000
    hour = 3600
    for offset in range(3):
        storage.record_sample(make_metrics(20.0 + offset, 30.0, ts=base + offset * 60))
    storage.record_sample(make_metrics(90.0, 50.0, ts=base + hour))

    rows = storage.get_series(0, limit=10)
    assert len(rows) == 2
    assert rows[-1]["cpu"] == 90.0
    assert {"swap", "inode", "tcp"} <= set(rows[-1].keys())


def test_alert_state_is_created_and_updated(storage: Storage) -> None:
    assert storage.get_alert_state("cpu") is None
    storage.set_alert_state("cpu", "warning", changed_at=100.0)
    row = storage.get_alert_state("cpu")
    assert row is not None
    assert row["state"] == "warning"
    assert row["notified_at"] is None

    # Отметка «отправлено» ставится отдельно и не трогает состояние.
    storage.mark_alert_sent("cpu", notified_at=150.0)
    sent = storage.get_alert_state("cpu")
    assert sent is not None
    assert sent["state"] == "warning"
    assert sent["notified_at"] == 150.0

    # Новое состояние обязано сбросить отметку, иначе новое оповещение
    # подавится cooldown'ом от предыдущего.
    storage.set_alert_state("cpu", "critical", changed_at=200.0)
    changed = storage.get_alert_state("cpu")
    assert changed is not None
    assert changed["state"] == "critical"
    assert changed["notified_at"] is None
    assert "cpu" in storage.all_alert_keys()


def test_storage_is_thread_safe(storage: Storage) -> None:
    """Один sqlite3.Connection должен выдерживать параллельные записи."""
    import threading

    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            for step in range(25):
                storage.record_sample(
                    make_metrics(index, float(step), ts=time.time() + step)
                )
                storage.set_alert_state(f"thread:{index}", "ok")
                storage.mark_alert_sent(f"thread:{index}")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    assert storage.count_samples() == 4 * 25


def test_audit_records_every_action(storage: Storage) -> None:
    storage.audit("restart_service", telegram_id=42, params={"args": ["x-ui"]}, ok=True)
    storage.audit("reboot", telegram_id=42, ok=False, result="timeout")

    rows = storage.recent_audit(10)
    assert len(rows) == 2
    assert rows[0]["action"] == "reboot"
    assert rows[0]["ok"] == 0
    assert rows[1]["params"] == '{"args": ["x-ui"]}'


def test_audit_filters_and_offset(storage: Storage) -> None:
    storage.audit("reboot", telegram_id=42, ok=True)
    storage.audit("denied", telegram_id=7, ok=False, result="not admin")
    storage.audit("restart_service", telegram_id=42, ok=True)
    storage.audit("reboot", telegram_id=7, ok=True)

    assert [row["action"] for row in storage.recent_audit(10, only="denied")] == [
        "denied"
    ]
    assert "denied" not in [
        row["action"] for row in storage.recent_audit(10, only="actions")
    ]
    assert [row["telegram_id"] for row in storage.recent_audit(10, actor=7)] == [7, 7]
    assert [row["action"] for row in storage.recent_audit(10, action="reboot")] == [
        "reboot",
        "reboot",
    ]
    page = storage.recent_audit(1, offset=1)
    assert len(page) == 1
    assert page[0]["id"] != storage.recent_audit(1)[0]["id"]


def test_traffic_snapshot_is_stored_and_pruned(storage: Storage) -> None:
    now = time.time()
    storage.record_traffic_snapshot(
        now,
        [InboundSummary("main", 443, "vless", True, 1, 10, 20, 100)],
        [
            Subscription("a@example.com", "main", True, 0, 100, 30, "s", 10, 20),
            Subscription("b@example.com", "main", True, 0, 0, 50),
        ],
    )
    rows = storage.traffic_snapshots(0)
    by_name = {(row["kind"], row["name"]): row for row in rows}
    assert by_name[("inbound", "main")]["up_bytes"] == 10
    assert by_name[("inbound", "main")]["down_bytes"] == 20
    assert by_name[("client", "a@example.com")]["up_bytes"] == 10
    assert by_name[("client", "a@example.com")]["down_bytes"] == 20
    assert by_name[("client", "b@example.com")]["down_bytes"] == 50

    storage.record_traffic_snapshot(
        now - 10 * 86400,
        [],
        [Subscription("old@example.com", "main", True, 0, 0, 1)],
    )
    storage.prune_traffic(now - 86400)
    names = {row["name"] for row in storage.traffic_snapshots(0)}
    assert names == {"main", "a@example.com", "b@example.com"}


def test_traffic_snapshot_used_bytes_fallback_feeds_report(storage: Storage) -> None:
    start = 1_700_000_000.0
    storage.record_traffic_snapshot(
        start,
        [],
        [Subscription("legacy@example.com", "main", True, 0, 1000, 100)],
    )
    storage.record_traffic_snapshot(
        start + 86400,
        [],
        [Subscription("legacy@example.com", "main", True, 0, 1000, 300)],
    )
    report = build_traffic_report(
        storage.traffic_snapshots(0), now=start + 86400, window_seconds=86400
    )
    legacy = report["clients"][0]
    assert legacy["up_bytes"] == 0
    assert legacy["down_bytes"] == 300
    assert legacy["delta_bytes"] == 200
    assert legacy["daily_bytes"] == 200
    assert legacy["forecast_days"] == 3.5
    assert legacy["growth_percent"] == 200.0


def test_alert_read_lists(storage: Storage) -> None:
    storage.set_alert_state("cpu", "warning", changed_at=100.0)
    storage.set_alert_state("disk", "critical", changed_at=200.0)
    storage.set_alert_state("net", "ok")
    assert [row["key"] for row in storage.list_alert_states(10)][:2] == [
        "disk",
        "cpu",
    ]

    storage.mute("cpu", 60)
    storage.mute("expired", -1)
    assert [row["key"] for row in storage.list_mutes()] == ["cpu"]
    assert len(storage.list_mutes(active_only=False)) == 2

    storage.set_alert_candidate("disk", "critical", seen=3, first_seen=10.0)
    assert storage.list_candidates()[0]["key"] == "disk"

    storage.record_false_positive("cpu")
    storage.record_false_positive("cpu")
    assert storage.list_feedback()[0]["false_positive_count"] == 2

    storage.enqueue_alert(
        state_key="disk",
        rule="disk",
        severity="critical",
        title="Disk full",
        detail="https://panel/sub?token=abc",
    )
    row_id = storage.list_outbox()[0]["id"]
    storage.retry_alert(row_id, "token=abc", 0.0)
    failed = storage.list_outbox(only_errors=True)
    assert failed[0]["last_error"] == "token=abc"


def test_pending_jobs_survive_restart(storage: Storage) -> None:
    """Фоновое обновление должно дождаться отчёта даже после рестарта бота."""
    job_id = storage.add_pending_job("apt_upgrade", "upgrade", chat_id=1, user_id=42)
    rows = storage.list_pending_jobs()
    assert len(rows) == 1
    assert rows[0]["action"] == "apt_upgrade"
    assert rows[0]["kind"] == "upgrade"
    assert rows[0]["chat_id"] == 1

    storage.remove_pending_job(job_id)
    assert storage.list_pending_jobs() == []


def test_pending_jobs_migration_adds_message_id(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """База прошлой версии (без message_id) должна мигрировать, а не падать."""
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE pending_jobs ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, "
        "kind TEXT NOT NULL, chat_id INTEGER NOT NULL, "
        "user_id INTEGER NOT NULL, created_at REAL NOT NULL)"
    )
    conn.commit()
    conn.close()

    storage = Storage(path)
    try:
        storage.add_pending_job("apt_upgrade", "upgrade", 1, 2, message_id=777)
        rows = storage.list_pending_jobs()
        assert rows[0]["message_id"] == 777
    finally:
        storage.close()


def test_elevation_roundtrip_and_expiry(storage: Storage) -> None:
    now = time.time()
    until = storage.set_elevation(42, 900, now=now)
    assert until == now + 900
    assert storage.elevation_until(42, now=now + 10) == until
    assert storage.elevation_until(42, now=now + 901) == 0.0
    storage.set_elevation(42, 60, now=now + 1000)
    storage.clear_elevation(42)
    assert storage.elevation_until(42, now=now + 1001) == 0.0


def test_replay_claim_is_durable_across_connections(storage: Storage) -> None:
    from stacksentry.totp import ReplayGuard

    first = ReplayGuard(ttl=60, claim=storage.claim_replay)
    assert first.allow("42:123456") is True
    assert first.allow("42:123456") is False

    reopened = Storage(storage.path)
    try:
        second = ReplayGuard(ttl=60, claim=reopened.claim_replay)
        assert second.allow("42:123456") is False
        assert second.allow("42:654321") is True
    finally:
        reopened.close()


def test_webapp_sessions_roundtrip(storage: Storage) -> None:
    now = time.time()
    storage.register_webapp_session(
        "first",
        42,
        user_agent="Telegram/1",
        client_ip="10.0.0.7",
        created_at=now,
    )
    storage.register_webapp_session("other-user", 7, created_at=now + 1)

    rows = storage.list_webapp_sessions(42)
    assert [row["jti"] for row in rows] == ["first"]
    assert rows[0]["user_agent"] == "Telegram/1"
    assert rows[0]["client_ip"] == "10.0.0.7"
    assert rows[0]["last_seen"] == now

    assert storage.touch_webapp_session("first", at=now + 5) is True
    assert storage.touch_webapp_session("legacy-cookie") is False
    assert storage.list_webapp_sessions(42)[0]["last_seen"] == now + 5

    assert storage.revoke_webapp_session("first", 7) is False
    assert storage.revoke_webapp_session("first", 42) is True
    assert storage.list_webapp_sessions(42) == []

    storage.register_webapp_session("logout", 42, created_at=now)
    storage.revoke_session("logout", user_id=42)
    assert storage.is_session_revoked("logout")
    assert storage.list_webapp_sessions(42) == []

    storage.register_webapp_session("stale", 42, created_at=now - 100)
    storage.prune_webapp_sessions(now - 10)
    assert storage.list_webapp_sessions(42) == []
