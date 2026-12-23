"""Обзор узлов: локальный сервер и снимки удалённых агентов.

Модуль общий для бота, Mini App и фоновых алертов: превращает снимки
агентов в строки узлов, проверяет, на связи ли узел, и готовит находки
для алертов с ключом узла.
"""

from __future__ import annotations

import html
import time
from typing import Any

from .alerts import Finding, Rule
from .cluster import NODE_OFFLINE_SECONDS
from .i18n import tr
from .models import MonitorSnapshot, Severity
from .settings import Settings

MAX_NODES = 64


def _esc(value: object) -> str:
    return html.escape(str(value))


def _ago(seconds: float) -> str:
    value = max(0.0, float(seconds))
    if value < 60:
        return f"{int(value)} " + tr("с", "s")
    if value < 3600:
        return f"{int(value // 60)} " + tr("мин", "min")
    if value < 86400:
        return f"{int(value // 3600)} " + tr("ч", "h")
    return f"{int(value // 86400)} " + tr("дн.", "d")


def _system_part(system: Any) -> dict[str, float] | None:
    if not isinstance(system, dict):
        return None
    part: dict[str, float] = {}
    for key in (
        "cpu_percent",
        "mem_percent",
        "disk_percent",
        "load1",
        "mem_total_bytes",
    ):
        value = system.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            part[key] = float(value)
    return part or None


def local_node_row(
    settings: Settings, snapshot: MonitorSnapshot, now: float | None = None
) -> dict[str, Any]:
    """Строка узла для этого сервера: всегда на связи."""
    moment = time.time() if now is None else float(now)
    total = len(snapshot.services)
    active = sum(1 for item in snapshot.services if item.active)
    down = [item.name for item in snapshot.services if not item.active]
    return {
        "node": settings.node_name,
        "source": "local",
        "online": True,
        "received_at": moment,
        "age_seconds": 0.0,
        "system": _system_part(
            {
                "cpu_percent": snapshot.system.cpu_percent,
                "mem_percent": snapshot.system.mem_percent,
                "disk_percent": snapshot.system.disk_percent,
                "load1": snapshot.system.load1,
                "mem_total_bytes": snapshot.system.mem_total_bytes,
            }
            if snapshot.system is not None
            else None
        ),
        "services": {"total": total, "active": active, "down": down[:16]},
    }


def node_row_from_snapshot(
    snapshot: dict[str, Any], now: float | None = None
) -> dict[str, Any]:
    """Строка удалённого узла из сохранённого снимка агента."""
    moment = time.time() if now is None else float(now)
    raw_received = snapshot.get("received_at")
    received = float(raw_received) if isinstance(raw_received, (int, float)) else 0.0
    age = max(0.0, moment - received) if received > 0 else None
    online = age is not None and age <= NODE_OFFLINE_SECONDS
    raw_services = snapshot.get("services")
    services: list[Any] = raw_services if isinstance(raw_services, list) else []
    down: list[str] = []
    for item in services:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name and not bool(item.get("active")):
            down.append(name)
    return {
        "node": str(snapshot.get("node") or ""),
        "source": "agent",
        "online": online,
        "received_at": received or None,
        "age_seconds": round(age, 1) if age is not None else None,
        "system": _system_part(snapshot.get("system")),
        "services": {
            "total": len(services),
            "active": len(services) - len(down),
            "down": down[:16],
        },
    }


def collect_node_rows(
    local_row: dict[str, Any],
    remote_snapshots: list[dict[str, Any]],
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Строки узлов: сначала этот сервер, потом агенты по алфавиту."""
    moment = time.time() if now is None else float(now)
    remote: list[dict[str, Any]] = []
    for snapshot in remote_snapshots:
        if not isinstance(snapshot, dict) or not snapshot.get("node"):
            continue
        remote.append(node_row_from_snapshot(snapshot, moment))
    remote.sort(key=lambda item: str(item.get("node") or ""))
    return [local_row] + remote[:MAX_NODES]


def node_findings(rows: list[dict[str, Any]]) -> list[Finding]:
    """Алерты по удалённым узлам: нет связи или служба не работает."""
    findings: list[Finding] = []
    for row in rows:
        if row.get("source") == "local":
            continue
        node = str(row.get("node") or "")
        if not node:
            continue
        if not row.get("online"):
            age = row.get("age_seconds")
            detail = (
                f"последний снимок {_ago(float(age))} назад"
                if isinstance(age, (int, float))
                else "снимков ещё не было"
            )
            findings.append(
                Finding(
                    Rule.node,
                    Severity.warning,
                    f"Узел {node} не на связи",
                    detail,
                    key=f"node:{node}",
                    resolve="Агент снова присылает снимки",
                )
            )
        services = row.get("services")
        down = services.get("down") if isinstance(services, dict) else None
        if isinstance(down, list):
            for name in down:
                service = str(name or "").strip()
                if not service:
                    continue
                findings.append(
                    Finding(
                        Rule.node,
                        Severity.warning,
                        f"Узел {node}: служба {service} не работает",
                        "агент сообщил, что служба не активна",
                        key=f"node:{node}:service:{service}",
                        resolve=f"Служба {service} снова активна",
                    )
                )
    return findings


def render_nodes_text(rows: list[dict[str, Any]]) -> str:
    """Текст обзора узлов для Telegram (HTML, имена экранированы)."""
    lines = [
        "🖥 <b>" + _esc(tr("Узлы", "Nodes")) + "</b>",
        "",
    ]
    for row in rows:
        node = _esc(row.get("node") or "?")
        online = bool(row.get("online"))
        status = tr("на связи", "online") if online else tr("нет связи", "offline")
        parts = [status]
        age = row.get("age_seconds")
        if isinstance(age, (int, float)) and row.get("source") != "local":
            parts.append(_esc(_ago(float(age))))
        system = row.get("system")
        if isinstance(system, dict):
            if "cpu_percent" in system:
                parts.append(f"CPU {system['cpu_percent']:.0f}%")
            if "mem_percent" in system:
                parts.append(f"RAM {system['mem_percent']:.0f}%")
            if "disk_percent" in system:
                parts.append(
                    f"{_esc(tr('Диск', 'Disk'))} {system['disk_percent']:.0f}%"
                )
        services = row.get("services")
        if isinstance(services, dict) and services.get("total"):
            parts.append(
                f"{_esc(tr('службы', 'services'))} "
                f"{int(services.get('active') or 0)}/{int(services.get('total') or 0)}"
            )
        lines.append(f"• <b>{node}</b> — " + " · ".join(parts))
    if len(rows) <= 1:
        lines.extend(
            [
                "",
                _esc(
                    tr(
                        "Удалённых узлов пока нет. "
                        "Подключите агента на другом сервере.",
                        "No remote nodes yet. Connect an agent on another server.",
                    )
                ),
            ]
        )
    return "\n".join(lines)
