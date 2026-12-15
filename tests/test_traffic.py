"""Аналитика трафика: суточные дельты, рост и прогноз исчерпания."""

from __future__ import annotations

from typing import Any

from stacksentry.traffic import build_traffic_report


def _row(
    ts: float,
    kind: str,
    name: str,
    up: int,
    down: int,
    *,
    total: int = 0,
    parent: str = "",
) -> dict[str, Any]:
    return {
        "ts": ts,
        "kind": kind,
        "name": name,
        "parent": parent,
        "up_bytes": up,
        "down_bytes": down,
        "total_bytes": total,
        "enabled": 1,
    }


def test_traffic_report_deltas_growth_and_forecast() -> None:
    now = 1_700_000_000.0
    day_ago = now - 86400
    rows = [
        _row(day_ago, "inbound", "main", 100, 200, total=1000),
        _row(now, "inbound", "main", 150, 350, total=1000),
        _row(day_ago, "client", "alice", 10, 20, total=630, parent="main"),
        _row(now, "client", "alice", 110, 220, total=630, parent="main"),
        _row(day_ago, "client", "bob", 0, 0, parent="main"),
        _row(now, "client", "bob", 50, 50, parent="main"),
        _row(now, "client", "carol", 10, 10, parent="main"),
    ]
    report = build_traffic_report(rows, now=now)
    assert report["span_hours"] == 24.0
    summary = report["summary"]
    assert summary["up_bytes"] == 150
    assert summary["down_bytes"] == 350
    assert summary["delta_up_bytes"] == 50
    assert summary["delta_down_bytes"] == 150
    assert summary["delta_bytes"] == 200
    assert summary["daily_bytes"] == 200

    inbound = report["inbounds"][0]
    assert inbound["name"] == "main"
    assert inbound["used_bytes"] == 500
    assert inbound["delta_bytes"] == 200
    assert inbound["forecast_days"] == 2.5

    alice = next(item for item in report["clients"] if item["name"] == "alice")
    assert alice["parent"] == "main"
    assert alice["delta_up_bytes"] == 100
    assert alice["delta_down_bytes"] == 200
    assert alice["delta_bytes"] == 300
    assert alice["growth_percent"] == 1000.0
    assert alice["forecast_days"] == 1.0

    bob = next(item for item in report["clients"] if item["name"] == "bob")
    assert bob["delta_bytes"] == 100
    assert bob["daily_bytes"] == 100
    assert bob["forecast_days"] is None

    carol = next(item for item in report["clients"] if item["name"] == "carol")
    assert carol["delta_bytes"] == 0
    assert carol["forecast_days"] is None

    assert [item["name"] for item in report["grew"]] == ["alice", "bob"]


def test_traffic_report_clamps_counter_reset_and_handles_empty() -> None:
    now = 1_700_000_000.0
    reset = build_traffic_report(
        [
            _row(now - 86400, "client", "dave", 100, 100),
            _row(now, "client", "dave", 10, 20),
        ],
        now=now,
    )
    dave = reset["clients"][0]
    assert dave["delta_bytes"] == 0
    assert dave["forecast_days"] is None
    assert dave["growth_percent"] == 0.0

    empty = build_traffic_report([], now=now)
    assert empty["sampled_at"] is None
    assert empty["inbounds"] == []
    assert empty["clients"] == []
    assert empty["summary"]["delta_bytes"] == 0
    assert empty["span_hours"] == 0.0
