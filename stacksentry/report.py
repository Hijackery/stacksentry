"""Периодический отчёт StackSentry в Telegram.

Расписание и формат задаются в ``.env``: ежедневно в ``HH:MM`` или каждые
N часов. Короткий текст уходит сообщением, JSON или CSV — ещё и файлом.
Данные проходят те же правила маскирования, что и в Mini App.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
from dataclasses import asdict
from typing import Any

from .masking import (
    _mask_id_params,
    mask_telegram_id,
    safe_value,
    scrub_params,
    scrub_text,
)
from .models import MonitorSnapshot
from .settings import Settings
from .ui_common import esc, fmt_bytes

_DAILY_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def _t(language: str, ru: str, en: str) -> str:
    return en if language == "en" else ru


def parse_daily_time(value: str) -> tuple[int, int]:
    """Время ежедневного отчёта: ``HH:MM``. Некорректное значение — 09:00."""
    match = _DAILY_RE.fullmatch((value or "").strip())
    if not match:
        return 9, 0
    return int(match.group(1)), int(match.group(2))


def report_slot(
    now: float, *, daily_time: str = "09:00", interval_hours: int = 0
) -> str:
    """Номер периода отчёта: одинаковый внутри периода, разный на границе.

    По этому ключу бот понимает, что отчёт за этот период уже отправлен или
    ещё не наступил: рестарт и повторные запуски не дают дублей.
    """
    if interval_hours > 0:
        return f"i:{int(now // (interval_hours * 3600))}"
    hour, minute = parse_daily_time(daily_time)
    local = time.localtime(now)
    today = time.mktime(
        (local.tm_year, local.tm_mon, local.tm_mday, hour, minute, 0, 0, 0, -1)
    )
    if now >= today:
        moment = today
    else:
        moment = time.mktime(
            (
                local.tm_year,
                local.tm_mon,
                local.tm_mday - 1,
                hour,
                minute,
                0,
                0,
                0,
                -1,
            )
        )
    return f"d:{int(moment)}"


def _row_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    keys = getattr(row, "keys", None)
    if keys is None:
        return {}
    return {str(key): row[key] for key in keys()}


def _audit_entry(row: Any) -> dict[str, Any]:
    data = _row_dict(row)
    result = data.get("result")
    return {
        "id": data.get("id"),
        "ts": data.get("ts"),
        "telegram_id": mask_telegram_id(data.get("telegram_id")),
        "action": scrub_text(str(data.get("action", ""))),
        "ok": bool(data.get("ok")),
        "params": _mask_id_params(scrub_params(data.get("params"))),
        "result": scrub_text(str(result)) if result else None,
    }


def report_payload(
    snapshot: MonitorSnapshot,
    settings: Settings,
    *,
    alert_rows: list[Any] | tuple[Any, ...] = (),
    audit_rows: list[Any] | tuple[Any, ...] = (),
    now: float | None = None,
) -> dict[str, Any]:
    """Собирает данные отчёта с маскированием, как в Mini App."""
    language = settings.language if settings.language in {"ru", "en"} else "ru"
    moment = time.time() if now is None else now
    counts = {"critical": 0, "warning": 0, "unknown": 0, "ok": 0}
    alerts: list[dict[str, Any]] = []
    for row in alert_rows:
        item = safe_value(_row_dict(row))
        state = str(item.get("state", "")).lower()
        if state in counts:
            counts[state] += 1
        alerts.append(item)
    warnings = [scrub_text(str(item)) for item in dict.fromkeys(snapshot.warnings)]
    if snapshot.panel.reachable is False and not snapshot.panel.disabled:
        warnings.append(_t(language, "панель недоступна", "panel is unreachable"))
    subscriptions = [safe_value(asdict(item)) for item in snapshot.subscriptions]
    return {
        "generated_at": moment,
        "language": language,
        "system": safe_value(asdict(snapshot.system)) if snapshot.system else None,
        "services": [safe_value(asdict(item)) for item in snapshot.services],
        "panel": safe_value(asdict(snapshot.panel)),
        "inbounds": [safe_value(asdict(item)) for item in snapshot.inbounds],
        "subscriptions": subscriptions,
        "subscriptions_summary": {
            "total": len(snapshot.subscriptions),
            "expired": sum(1 for item in snapshot.subscriptions if item.is_expired),
            "depleted": sum(1 for item in snapshot.subscriptions if item.is_depleted),
        },
        "alerts": {"counts": counts, "states": alerts},
        "audit": [_audit_entry(row) for row in audit_rows],
        "warnings": warnings,
        "unavailable": sorted(str(item) for item in snapshot.unavailable),
        "total_used_bytes": int(snapshot.total_used_bytes),
        "active_clients": int(snapshot.active_clients),
    }


def render_report_text(payload: dict[str, Any], *, language: str = "ru") -> str:
    """Короткое сообщение для Telegram (HTML, без секретов)."""
    lang = language if language in {"ru", "en"} else "ru"
    stamp = time.strftime(
        "%d.%m.%Y %H:%M",
        time.localtime(float(payload.get("generated_at") or time.time())),
    )
    lines = [
        f"📊 <b>{esc(_t(lang, 'Отчёт StackSentry', 'StackSentry report'))}</b> · "
        f"{stamp}"
    ]
    system = payload.get("system")
    if isinstance(system, dict):
        lines.append(
            f"🖥 CPU {float(system.get('cpu_percent') or 0):.0f}% · "
            f"RAM {float(system.get('mem_percent') or 0):.0f}% · "
            f"{esc(_t(lang, 'Диск', 'Disk'))} "
            f"{float(system.get('disk_percent') or 0):.0f}%"
        )
    else:
        lines.append(
            esc(
                _t(
                    lang,
                    "🖥 Метрики системы недоступны",
                    "🖥 System metrics unavailable",
                )
            )
        )
    services = [
        item for item in payload.get("services") or [] if isinstance(item, dict)
    ]
    if services:
        bits = [
            f"{esc(str(item.get('name', '?')))} {'🟢' if item.get('active') else '🔴'}"
            for item in services
        ]
        lines.append(f"{esc(_t(lang, 'Сервисы', 'Services'))}: " + ", ".join(bits))
    panel = payload.get("panel")
    if isinstance(panel, dict):
        if panel.get("disabled"):
            panel_text = _t(lang, "не настроена", "not configured")
        elif panel.get("reachable"):
            panel_text = _t(lang, "доступна", "reachable")
        else:
            panel_text = _t(lang, "недоступна", "unreachable")
        lines.append(f"{esc(_t(lang, 'Панель', 'Panel'))}: {panel_text}")
    counts = (payload.get("alerts") or {}).get("counts") or {}
    lines.append(
        f"🔔 {esc(_t(lang, 'Алерты', 'Alerts'))}: "
        f"critical {int(counts.get('critical') or 0)} · "
        f"warning {int(counts.get('warning') or 0)}"
    )
    summary = payload.get("subscriptions_summary") or {}
    if payload.get("inbounds") or payload.get("subscriptions"):
        lines.append(
            f"👥 {esc(_t(lang, 'Клиенты', 'Clients'))}: "
            f"{int(payload.get('active_clients') or 0)} · "
            f"{esc(_t(lang, 'Трафик', 'Traffic'))}: "
            f"{esc(fmt_bytes(int(payload.get('total_used_bytes') or 0)))}"
        )
    if summary:
        lines.append(
            f"📦 {esc(_t(lang, 'Подписки', 'Subscriptions'))}: "
            f"{int(summary.get('total') or 0)} · "
            f"{esc(_t(lang, 'истекли', 'expired'))} "
            f"{int(summary.get('expired') or 0)} · "
            f"{esc(_t(lang, 'закончились', 'depleted'))} "
            f"{int(summary.get('depleted') or 0)}"
        )
    warnings = [str(item) for item in payload.get("warnings") or []]
    if warnings:
        lines.append(f"⚠️ {esc(_t(lang, 'Замечания', 'Warnings'))}: {len(warnings)}")
        for item in warnings[:3]:
            lines.append(f"• {esc(scrub_text(item))}")
    return scrub_text("\n".join(lines))


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)
    if text.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


def report_csv(payload: dict[str, Any]) -> str:
    rows: list[list[str]] = [["section", "name", "field", "value"]]

    def add(section: str, name: object, field: str, value: Any) -> None:
        rows.append([section, _csv_cell(name), field, _csv_cell(value)])

    system = payload.get("system")
    if isinstance(system, dict):
        for field, value in system.items():
            add("system", "", str(field), value)
    for item in payload.get("services") or []:
        if isinstance(item, dict):
            for field, value in item.items():
                add("services", item.get("name", ""), str(field), value)
    panel = payload.get("panel")
    if isinstance(panel, dict):
        for field, value in panel.items():
            add("panel", "", str(field), value)
    for item in payload.get("inbounds") or []:
        if isinstance(item, dict):
            for field, value in item.items():
                add("inbounds", item.get("remark", ""), str(field), value)
    for item in payload.get("subscriptions") or []:
        if isinstance(item, dict):
            for field, value in item.items():
                add("subscriptions", item.get("email", ""), str(field), value)
    alerts = payload.get("alerts")
    if isinstance(alerts, dict):
        counts = alerts.get("counts")
        if isinstance(counts, dict):
            for field, value in counts.items():
                add("alerts", "counts", str(field), value)
        for item in alerts.get("states") or []:
            if isinstance(item, dict):
                for field, value in item.items():
                    add("alerts", item.get("key", ""), str(field), value)
    for item in payload.get("audit") or []:
        if isinstance(item, dict):
            for field, value in item.items():
                add("audit", item.get("action", ""), str(field), value)
    for index, item in enumerate(payload.get("warnings") or []):
        add("warnings", index, "message", item)
    output = io.StringIO(newline="")
    csv.writer(output).writerows(rows)
    return output.getvalue()


def report_document(payload: dict[str, Any], fmt: str) -> str:
    """Содержимое файла отчёта: JSON или CSV."""
    if fmt == "csv":
        return report_csv(payload)
    return json.dumps(payload, ensure_ascii=False, indent=2)


__all__ = [
    "parse_daily_time",
    "report_csv",
    "report_document",
    "report_payload",
    "report_slot",
    "render_report_text",
]
