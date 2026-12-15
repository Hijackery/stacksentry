"""Аналитика трафика по inbound'ам и клиентам."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterable
from typing import Any


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _item(series: list[Any], *, window_seconds: float) -> dict[str, Any]:
    first = series[0]
    latest = series[-1]
    latest_ts = float(latest["ts"])
    target = latest_ts - window_seconds
    baseline = first
    for row in series:
        if float(row["ts"]) <= target:
            baseline = row
        else:
            break
    span = max(0.0, latest_ts - float(baseline["ts"]))
    base_up = _as_int(baseline["up_bytes"])
    base_down = _as_int(baseline["down_bytes"])
    up_bytes = _as_int(latest["up_bytes"])
    down_bytes = _as_int(latest["down_bytes"])
    delta_up = max(0, up_bytes - base_up)
    delta_down = max(0, down_bytes - base_down)
    delta_bytes = delta_up + delta_down
    if span > 0:
        daily_up = int(round(delta_up * 86400 / span))
        daily_down = int(round(delta_down * 86400 / span))
    else:
        daily_up = 0
        daily_down = 0
    daily_bytes = daily_up + daily_down
    used_bytes = up_bytes + down_bytes
    total_bytes = _as_int(latest["total_bytes"])
    base_used = base_up + base_down
    growth_percent = round(delta_bytes / base_used * 100, 2) if base_used > 0 else None
    forecast_days: float | None = None
    if total_bytes > 0:
        remaining = total_bytes - used_bytes
        if remaining <= 0:
            forecast_days = 0.0
        elif daily_bytes > 0:
            forecast_days = round(remaining / daily_bytes, 1)
    return {
        "kind": str(latest["kind"]),
        "name": str(latest["name"]),
        "parent": str(latest["parent"] or ""),
        "enabled": bool(latest["enabled"]),
        "up_bytes": up_bytes,
        "down_bytes": down_bytes,
        "used_bytes": used_bytes,
        "total_bytes": total_bytes,
        "delta_up_bytes": delta_up,
        "delta_down_bytes": delta_down,
        "delta_bytes": delta_bytes,
        "daily_up_bytes": daily_up,
        "daily_down_bytes": daily_down,
        "daily_bytes": daily_bytes,
        "growth_percent": growth_percent,
        "forecast_days": forecast_days,
        "span_hours": round(span / 3600, 2),
    }


def build_traffic_report(
    rows: Iterable[Any],
    *,
    now: float | None = None,
    window_seconds: float = 86400,
) -> dict[str, Any]:
    grouped: dict[tuple[str, str], list[Any]] = defaultdict(list)
    all_rows: list[Any] = []
    for row in rows:
        all_rows.append(row)
        grouped[(str(row["kind"]), str(row["name"]))].append(row)
    moment = time.time() if now is None else now
    if not all_rows:
        return {
            "generated_at": moment,
            "sampled_at": None,
            "window_hours": round(window_seconds / 3600, 1),
            "span_hours": 0.0,
            "summary": {
                "up_bytes": 0,
                "down_bytes": 0,
                "used_bytes": 0,
                "delta_up_bytes": 0,
                "delta_down_bytes": 0,
                "delta_bytes": 0,
                "daily_up_bytes": 0,
                "daily_down_bytes": 0,
                "daily_bytes": 0,
            },
            "inbounds": [],
            "clients": [],
            "grew": [],
        }

    for series in grouped.values():
        series.sort(key=lambda row: float(row["ts"]))
    items = [
        _item(series, window_seconds=window_seconds) for series in grouped.values()
    ]
    inbounds = sorted(
        (item for item in items if item["kind"] == "inbound"),
        key=lambda item: (-item["delta_bytes"], -item["used_bytes"], item["name"]),
    )
    clients = sorted(
        (item for item in items if item["kind"] == "client"),
        key=lambda item: (-item["delta_bytes"], -item["used_bytes"], item["name"]),
    )
    grew = [dict(item) for item in clients if item["delta_bytes"] > 0][:5]
    source = inbounds if inbounds else clients
    summary = {
        "up_bytes": sum(item["up_bytes"] for item in source),
        "down_bytes": sum(item["down_bytes"] for item in source),
        "used_bytes": sum(item["used_bytes"] for item in source),
        "delta_up_bytes": sum(item["delta_up_bytes"] for item in source),
        "delta_down_bytes": sum(item["delta_down_bytes"] for item in source),
        "delta_bytes": sum(item["delta_bytes"] for item in source),
        "daily_up_bytes": sum(item["daily_up_bytes"] for item in source),
        "daily_down_bytes": sum(item["daily_down_bytes"] for item in source),
        "daily_bytes": sum(item["daily_bytes"] for item in source),
    }
    latest_ts = max(float(row["ts"]) for row in all_rows)
    target = latest_ts - window_seconds
    baseline_ts = min(float(row["ts"]) for row in all_rows)
    for row in all_rows:
        ts = float(row["ts"])
        if ts <= target:
            baseline_ts = max(baseline_ts, ts)
    return {
        "generated_at": moment,
        "sampled_at": latest_ts,
        "window_hours": round(window_seconds / 3600, 1),
        "span_hours": round(max(0.0, latest_ts - baseline_ts) / 3600, 2),
        "summary": summary,
        "inbounds": inbounds,
        "clients": clients,
        "grew": grew,
    }
