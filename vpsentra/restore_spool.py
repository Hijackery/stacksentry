"""Очередь восстановления базы бота, поставленная из Mini App.

Mini App не пишет в базу бота: при раздельных базах она кладёт запрос с
whitelisted строками в ``update_spool_dir``. Бот забирает запрос, применяет
его к своей базе и пишет статус для Mini App.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .update_spool import read_json, remove, valid_id, write_json

REQUEST_PREFIX = "restore-request-"
STATUS_PREFIX = "restore-status-"
MAX_REQUEST_BYTES = 8 * 1024 * 1024


def restore_request_path(spool: Path, request_id: str) -> Path:
    if not valid_id(request_id):
        raise ValueError("некорректный id запроса")
    return spool / f"{REQUEST_PREFIX}{request_id}.json"


def restore_status_path(spool: Path, request_id: str) -> Path:
    if not valid_id(request_id):
        raise ValueError("некорректный id запроса")
    return spool / f"{STATUS_PREFIX}{request_id}.json"


def _read_request_file(path: Path) -> dict[str, Any] | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        if path.stat().st_size > MAX_REQUEST_BYTES:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def write_restore_request(
    spool: Path, request_id: str, payload: dict[str, Any]
) -> None:
    write_json(restore_request_path(spool, request_id), payload)


def read_restore_request(spool: Path, request_id: str) -> dict[str, Any] | None:
    try:
        path = restore_request_path(spool, request_id)
    except ValueError:
        return None
    return _read_request_file(path)


def list_restore_requests(
    spool: Path, *, max_age: float = 600.0, now: float | None = None
) -> list[tuple[Path, dict[str, Any]]]:
    moment = time.time() if now is None else now
    try:
        paths = list(spool.glob(f"{REQUEST_PREFIX}*.json"))
    except OSError:
        return []
    result: list[tuple[Path, dict[str, Any]]] = []
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            if moment - path.stat().st_mtime > max_age:
                continue
        except OSError:
            continue
        payload = _read_request_file(path)
        if payload is not None:
            result.append((path, payload))
    result.sort(key=lambda item: item[0].name)
    return result


def write_restore_status(
    spool: Path,
    request_id: str,
    *,
    state: str,
    progress: int,
    stage: str,
    detail: str = "",
    applied: dict[str, Any] | None = None,
    user_id: int | None = None,
) -> None:
    counts: dict[str, int] = {}
    if isinstance(applied, dict):
        for key, value in applied.items():
            if isinstance(value, int) and not isinstance(value, bool):
                counts[str(key)[:64]] = max(0, min(value, 10**9))
    write_json(
        restore_status_path(spool, request_id),
        {
            "id": request_id,
            "state": state[:32],
            "progress": max(0, min(100, int(progress))),
            "stage": stage[:120],
            "detail": detail[:300],
            "applied": counts,
            "user_id": user_id,
            "updated_at": time.time(),
        },
    )


def read_restore_status(spool: Path, request_id: str) -> dict[str, Any] | None:
    try:
        path = restore_status_path(spool, request_id)
    except ValueError:
        return None
    return read_json(path)


def prune_restore_statuses(spool: Path, *, max_age: float = 7 * 86400) -> None:
    moment = time.time()
    try:
        paths = list(spool.glob(f"{STATUS_PREFIX}*.json"))
    except OSError:
        return
    for path in paths:
        try:
            if moment - path.stat().st_mtime > max_age:
                remove(path)
        except OSError:
            continue
