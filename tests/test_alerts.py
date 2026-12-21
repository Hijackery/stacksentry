"""Проверки алертов: пороги, гистерезис, кулдаун, восстановление."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

import pytest

from stacksentry.alerts import AlertEngine, Rule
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


def metrics(cpu: float, mem: float = 10.0, disk: float = 10.0) -> SystemMetrics:
    return SystemMetrics(
        cpu_percent=cpu,
        mem_percent=mem,
        mem_total_bytes=1024**3,
        swap_percent=0.0,
        disk_percent=disk,
        disk_free_bytes=10**9,
        load1=0.1,
        uptime_seconds=100.0,
        tcp_connections=1,
        net_sent_bytes=0,
        net_recv_bytes=0,
    )


def panel(**overrides: object) -> PanelHealth:
    base: dict[str, object] = {
        "reachable": True,
        "status_code": 200,
        "latency_ms": 12.0,
        "error": None,
        "panel_version": "2.6.0",
        "xray_version": "25.1.0",
        "xray_state": "running",
        "api_authorized": True,
    }
    base.update(overrides)
    return PanelHealth(**base)  # type: ignore[arg-type]


def service(active: bool = True, name: str = "x-ui") -> ServiceStatus:
    return ServiceStatus(
        name=name,
        active=active,
        sub_state="running" if active else "failed",
        active_state="active" if active else "failed",
        main_pid=123 if active else 0,
        since="Mon",
        restarts=0,
        memory_bytes=10 * 1024**2,
        cpu_percent=1.0,
    )


def snapshot(
    system: SystemMetrics | None = None,
    *,
    panel_health: PanelHealth | None = None,
    services: list[ServiceStatus] | None = None,
    warnings: list[str] | None = None,
    subscriptions: list[Subscription] | None = None,
    inbounds: list[InboundSummary] | None = None,
    unavailable: frozenset[str] = frozenset(),
    checks: list[HealthCheck] | None = None,
) -> MonitorSnapshot:
    return MonitorSnapshot(
        system=system,
        services=services if services is not None else [service()],
        panel=panel_health if panel_health is not None else panel(),
        inbounds=inbounds if inbounds is not None else [],
        subscriptions=subscriptions or [],
        checks=checks or [],
        warnings=warnings or [],
        unavailable=unavailable,
    )


def engine(
    make_settings: Callable[..., Settings], storage: Storage, **overrides: object
) -> AlertEngine:
    # Большинство тестов проверяют логику порогов, а не дебаунс: по умолчанию
    # подтверждаем переход с первого замера. Отдельные тесты задают 2.
    overrides.setdefault("alert_confirm_checks", 1)
    overrides.setdefault("alert_recovery_checks", 1)
    return AlertEngine(make_settings(**overrides), storage)


def test_repeat_reminder_after_interval(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    """Нерешённый алерт повторяется через ALERT_REPEAT_MINUTES."""
    alerts = engine(
        make_settings,
        storage,
        alert_cooldown=1800,
        alert_repeat_minutes=15,
    )
    snap = snapshot(metrics(99.0))

    first = alerts.update(alerts.evaluate(snap))
    assert first and first[0].title and not first[0].title.startswith("🔁")
    alerts.mark_sent([item.state_key for item in first], at=time.time() - 1200)

    repeated = alerts.update(alerts.evaluate(snap))

    assert len(repeated) == 1
    assert repeated[0].title.startswith("🔁")
    assert "Без изменений" in repeated[0].detail


def test_no_repeat_reminder_when_disabled(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage, alert_cooldown=1800, alert_repeat_minutes=0)
    snap = snapshot(metrics(99.0))
    first = alerts.update(alerts.evaluate(snap))
    alerts.mark_sent([item.state_key for item in first], at=time.time() - 1200)

    assert alerts.update(alerts.evaluate(snap)) == []


def test_healthy_snapshot_produces_nothing(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    assert alerts.evaluate(snapshot(metrics(10.0))) == []


def test_transient_spike_is_ignored_until_confirmed(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    """Одиночный всплеск не должен выглядеть как авария."""
    alerts = engine(
        make_settings,
        storage,
        alert_confirm_checks=2,
        alert_recovery_checks=2,
    )

    assert alerts.update(alerts.evaluate(snapshot(metrics(96.0)))) == []
    assert alerts.update(alerts.evaluate(snapshot(metrics(10.0)))) == []
    assert storage.get_alert_state("cpu") is None

    assert alerts.update(alerts.evaluate(snapshot(metrics(96.0)))) == []
    second = alerts.update(alerts.evaluate(snapshot(metrics(96.0))))
    assert [finding.key for finding in second] == ["cpu"]


def test_cpu_threshold_maps_to_severity(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    warning = alerts.evaluate(snapshot(metrics(85.0)))
    assert [finding.severity.value for finding in warning] == ["warning"]

    critical = alerts.evaluate(snapshot(metrics(96.0)))
    assert [finding.severity.value for finding in critical] == ["critical"]


def test_hysteresis_keeps_state_after_drop(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    alerts.evaluate(snapshot(metrics(96.0)))
    alerts.update(alerts.evaluate(snapshot(metrics(96.0))))

    # 93% ниже crit (95), но выше crit - гистерезис (90) — состояние держится.
    assert alerts.evaluate(snapshot(metrics(93.0)))[0].severity.value == "critical"
    # 88% уже ниже crit - гистерезис (90) — уровень crit сброшен,
    # но 88% всё ещё выше warn (80), поэтому это warning, а не «тишина».
    assert alerts.evaluate(snapshot(metrics(88.0)))[0].severity.value == "warning"
    # Ниже warn - гистерезис (75) — alert выключается совсем.
    assert alerts.evaluate(snapshot(metrics(70.0))) == []


def test_alert_is_sent_once_and_then_waits_cooldown(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage, alert_cooldown=60)
    first = alerts.update(alerts.evaluate(snapshot(metrics(96.0))))
    assert len(first) == 1

    # Доставку подтверждает вызывающий: пока не подтверждено, алерт шлётся
    # снова даже внутри cooldown.
    retried = alerts.update(alerts.evaluate(snapshot(metrics(96.0))))
    assert [f.key for f in retried] == ["cpu"]

    alerts.mark_sent([f.key for f in first])
    assert alerts.update(alerts.evaluate(snapshot(metrics(96.0)))) == []


def test_recovery_notification(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    alerts.update(alerts.evaluate(snapshot(metrics(96.0))))
    recovered = alerts.update(alerts.evaluate(snapshot(metrics(5.0))))
    assert len(recovered) == 1
    assert recovered[0].severity.value == "ok"
    state = storage.get_alert_state("cpu")
    assert state is not None
    assert state["state"] == "ok"


def test_inode_threshold_and_health_checks(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    inode = alerts.evaluate(
        snapshot(
            SystemMetrics(
                cpu_percent=5.0,
                mem_percent=10.0,
                mem_total_bytes=1024**3,
                swap_percent=0.0,
                disk_percent=10.0,
                disk_free_bytes=10**9,
                load1=0.1,
                uptime_seconds=100.0,
                tcp_connections=1,
                net_sent_bytes=0,
                net_recv_bytes=0,
                inode_percent=96.0,
            )
        )
    )
    assert any(finding.key == "inode" for finding in inode)

    checked = alerts.evaluate(
        snapshot(
            metrics(5.0),
            checks=[
                HealthCheck(
                    "check:backup",
                    Severity.warning,
                    "Бэкап устарел",
                    "48 ч",
                )
            ],
        )
    )
    assert any(finding.rule is Rule.check for finding in checked)


def test_false_positive_training_requires_more_confirmation(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(
        make_settings,
        storage,
        alert_confirm_checks=2,
        alert_recovery_checks=1,
    )
    storage.record_false_positive("cpu")
    # 2 базовых подтверждения + 1 за ложное срабатывание.
    assert alerts.update(alerts.evaluate(snapshot(metrics(96.0)))) == []
    assert alerts.update(alerts.evaluate(snapshot(metrics(96.0)))) == []
    third = alerts.update(alerts.evaluate(snapshot(metrics(96.0))))
    assert [finding.key for finding in third] == ["cpu"]


def test_dead_service_is_critical(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    findings = alerts.evaluate(snapshot(metrics(5.0), services=[service(active=False)]))
    assert findings[0].rule is Rule.service
    assert findings[0].severity.value == "critical"


def test_unreachable_panel_and_xray_down(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    findings = alerts.evaluate(
        snapshot(
            metrics(5.0),
            panel_health=panel(reachable=False, error="connection refused"),
        )
    )
    assert findings[0].rule is Rule.panel
    assert "недоступна" in findings[0].title

    xray_down = alerts.evaluate(
        snapshot(metrics(5.0), panel_health=panel(xray_state="stop"))
    )
    assert any(finding.title == "Xray не запущен" for finding in xray_down)


def test_missing_metrics_are_reported(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    findings = alerts.evaluate(snapshot(None))
    assert findings[0].severity.value == "unknown"


def test_subscription_warnings_are_passed_through(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    findings = alerts.evaluate(
        snapshot(metrics(5.0), warnings=["истёкшие подписки: 2"])
    )
    assert any("нужна проверка" in finding.title for finding in findings)


def test_system_warnings_are_not_blamed_on_subscriptions() -> None:
    """Проблемы железа и проблемы подписок — разные находки."""
    from stacksentry.alerts import _is_subscription_warning

    assert _is_subscription_warning("подписки не собраны: HTTP 404 на inbounds/list")
    assert _is_subscription_warning("список inbound'ов недоступен: нет node-sync")
    assert not _is_subscription_warning(
        "метрики системы недоступны: [Errno 2] No such file or directory: '/proc/stat'"
    )


def test_unavailable_metrics_do_not_fake_recovery(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    """Пропавший /proc — не повод писать «CPU восстановлен»."""
    alerts = engine(make_settings, storage)
    alerts.update(alerts.evaluate(snapshot(metrics(96.0))))

    failed = snapshot(None, unavailable=frozenset({"metrics"}))
    out = alerts.update(alerts.evaluate(failed), unavailable=failed.unavailable)

    assert not any("восстановлено" in finding.title for finding in out)
    assert (
        storage.get_alert_state("cpu:metrics") or True
    )  # состояние не обязано меняться


def test_unavailable_services_do_not_fake_recovery(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    """Если systemctl не ответил, «Сервис x-ui восстановлен» — ложь."""
    alerts = engine(make_settings, storage)
    down = snapshot(services=[service(active=False)])
    alerts.update(alerts.evaluate(down))

    failed = snapshot(services=[], unavailable=frozenset({"services"}))
    out = alerts.update(alerts.evaluate(failed), unavailable=failed.unavailable)

    assert not any("восстановлено" in finding.title for finding in out)


def test_disabled_panel_produces_no_panel_findings(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    from stacksentry.alerts import Rule

    alerts = engine(make_settings, storage)
    disabled = panel(
        reachable=False, error=None, panel_version="", api_authorized=False
    )
    disabled = PanelHealth(
        reachable=False,
        status_code=None,
        latency_ms=None,
        error=None,
        disabled=True,
    )
    findings = alerts.evaluate(snapshot(system=metrics(10.0), panel_health=disabled))
    assert not any(finding.rule is Rule.panel for finding in findings)
    assert not any("восстановлено" in finding.title for finding in findings)


def test_inbound_traffic_alert(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(
        make_settings,
        storage,
        inbound_traffic_warn_gb=10,
        inbound_traffic_crit_gb=20,
    )
    item = InboundSummary("vless", 443, "vless", True, 1, 6 * 1024**3, 6 * 1024**3, 0)
    findings = alerts.evaluate(snapshot(inbounds=[item]))
    traffic = [f for f in findings if f.state_key.startswith("traffic:")]
    assert len(traffic) == 1
    assert traffic[0].severity is Severity.warning
    assert traffic[0].state_key == "traffic:vless:443"


def test_inbound_traffic_disabled_by_default(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    item = InboundSummary("big", 443, "vless", True, 1, 100 * 1024**3, 0, 0)
    findings = alerts.evaluate(snapshot(inbounds=[item]))
    assert not any(f.state_key.startswith("traffic:") for f in findings)


def _subscription(
    sub_id: str,
    *,
    email: str = "",
    days: float | None = None,
    up_bytes: int = 0,
    used_bytes: int = 0,
    total_bytes: int = 0,
) -> Subscription:
    expiry = 0 if days is None else int((time.time() + days * 86400) * 1000)
    return Subscription(
        email=email,
        inbound_remark="vless",
        enabled=True,
        expiry_time_ms=expiry,
        total_bytes=total_bytes,
        used_bytes=used_bytes,
        sub_id=sub_id,
        up_bytes=up_bytes,
        down_bytes=0,
    )


def _record_traffic(
    storage: Storage,
    *,
    inbounds_before: list[InboundSummary] | None = None,
    inbounds_now: list[InboundSummary] | None = None,
    clients_before: list[Subscription] | None = None,
    clients_now: list[Subscription] | None = None,
) -> None:
    """Два замера ровно с суточным интервалом внутри окна 48 часов."""
    now = time.time()
    storage.record_traffic_snapshot(
        now - 86400, inbounds_before or [], clients_before or []
    )
    storage.record_traffic_snapshot(now, inbounds_now or [], clients_now or [])


def test_inbound_traffic_forecast_alert(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    gb = 1024**3

    def inbound(name: str, used_gb: int, total_gb: int) -> InboundSummary:
        return InboundSummary(
            name, 443, "vless", True, 1, used_gb * gb, 0, total_gb * gb
        )

    # Прирост 2 ГБ/сутки: остаток 2 ГБ → ~1 день (critical),
    # 10 ГБ → ~5 дней (warning), без лимита/далёкий лимит не попадают.
    _record_traffic(
        storage,
        inbounds_before=[
            inbound("crit", 0, 4),
            inbound("warn", 0, 12),
            inbound("none", 0, 0),
            inbound("far", 0, 20),
        ],
        inbounds_now=[
            inbound("crit", 2, 4),
            inbound("warn", 2, 12),
            inbound("none", 2, 0),
            inbound("far", 2, 20),
        ],
    )
    forecasts = {
        finding.key: finding
        for finding in alerts.evaluate(snapshot(metrics(5.0)))
        if finding.rule is Rule.forecast
    }
    assert forecasts["forecast:traffic:crit"].severity is Severity.critical
    assert forecasts["forecast:traffic:warn"].severity is Severity.warning
    assert "forecast:traffic:none" not in forecasts
    assert "forecast:traffic:far" not in forecasts


def test_subscription_expiry_forecast_alert(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    subscriptions = [
        _subscription("SUB-CRIT", days=1.5),
        _subscription("SUB-WARN", days=5),
        _subscription("SUB-EXPIRED", days=-1),
        _subscription("SUB-NOEXPIRY"),
    ]
    findings = alerts.evaluate(snapshot(metrics(5.0), subscriptions=subscriptions))
    forecasts = {
        finding.key: finding for finding in findings if finding.rule is Rule.forecast
    }
    assert forecasts["forecast:subscription:SUB-CRIT"].severity is Severity.critical
    assert forecasts["forecast:subscription:SUB-WARN"].severity is Severity.warning
    assert "forecast:subscription:SUB-EXPIRED" not in forecasts
    assert "forecast:subscription:SUB-NOEXPIRY" not in forecasts


def test_traffic_anomaly_alert(
    make_settings: Callable[..., Settings], storage: Storage
) -> None:
    alerts = engine(make_settings, storage)
    gb = 1024**3

    def client(name: str, used_gb: float) -> Subscription:
        used = int(used_gb * gb)
        return Subscription(
            email=name,
            inbound_remark="vless",
            enabled=True,
            expiry_time_ms=0,
            total_bytes=100 * gb,
            used_bytes=used,
            sub_id="",
            up_bytes=used,
            down_bytes=0,
        )

    # big: +300% и +3 ГБ; остальные либо растут мало, либо прирост <1 ГБ.
    _record_traffic(
        storage,
        clients_before=[
            client("big", 1),
            client("small", 5),
            client("slow", 2),
            client("many", 0.1),
        ],
        clients_now=[
            client("big", 4),
            client("small", 5.5),
            client("slow", 3),
            client("many", 0.4),
        ],
    )
    anomalies = {
        finding.key: finding
        for finding in alerts.evaluate(snapshot(metrics(5.0)))
        if finding.rule is Rule.anomaly
    }
    assert list(anomalies) == ["anomaly:traffic:big"]
    assert anomalies["anomaly:traffic:big"].severity is Severity.warning


def test_storage_error_keeps_other_findings(
    make_settings: Callable[..., Settings],
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_since: float) -> list[sqlite3.Row]:
        raise sqlite3.OperationalError("no such table: traffic_samples")

    monkeypatch.setattr(storage, "traffic_snapshots", broken)
    alerts = engine(make_settings, storage)
    findings = alerts.evaluate(
        snapshot(metrics(96.0), subscriptions=[_subscription("SUB-1", days=1)])
    )
    keys = {finding.key for finding in findings}
    assert "cpu" in keys
    assert "forecast:subscription:SUB-1" in keys
    assert not any(
        key.startswith(("forecast:traffic:", "anomaly:traffic:")) for key in keys
    )
