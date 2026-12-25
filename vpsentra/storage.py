"""Хранилище состояния: метрики, состояния алертов, журнал действий."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from .models import InboundSummary, Subscription, SystemMetrics

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts REAL PRIMARY KEY,
    cpu REAL NOT NULL,
    mem REAL NOT NULL,
    swap REAL NOT NULL,
    disk REAL NOT NULL,
    load1 REAL NOT NULL,
    tcp INTEGER NOT NULL,
    inode REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);

CREATE TABLE IF NOT EXISTS traffic_samples (
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    parent TEXT NOT NULL DEFAULT '',
    up_bytes INTEGER NOT NULL,
    down_bytes INTEGER NOT NULL,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (ts, kind, name)
);

CREATE INDEX IF NOT EXISTS idx_traffic_ts ON traffic_samples(ts);

CREATE TABLE IF NOT EXISTS alert_state (
    key TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    changed_at REAL NOT NULL,
    notified_at REAL,
    escalated INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS alert_mutes (
    key TEXT PRIMARY KEY,
    until REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_feedback (
    key TEXT PRIMARY KEY,
    false_positive_count INTEGER NOT NULL DEFAULT 0,
    last_false_positive_at REAL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    telegram_id INTEGER,
    action TEXT NOT NULL,
    params TEXT,
    ok INTEGER NOT NULL,
    result TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

CREATE TABLE IF NOT EXISTS pending_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    kind TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    message_id INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_pending_created ON pending_jobs(created_at);

CREATE TABLE IF NOT EXISTS elevations (
    telegram_id INTEGER PRIMARY KEY,
    until REAL NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS replay_keys (
    key TEXT PRIMARY KEY,
    expires REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_replay_expires ON replay_keys(expires);

CREATE TABLE IF NOT EXISTS rate_limits (
    key TEXT NOT NULL,
    ts REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rate_limits_key_ts
    ON rate_limits(key, ts);

CREATE INDEX IF NOT EXISTS idx_rate_limits_ts ON rate_limits(ts);

CREATE TABLE IF NOT EXISTS revoked_sessions (
    jti TEXT PRIMARY KEY,
    revoked_at REAL NOT NULL,
    user_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_revoked_sessions_at
    ON revoked_sessions(revoked_at);

CREATE TABLE IF NOT EXISTS webapp_sessions (
    jti TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    client_ip TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_webapp_sessions_user
    ON webapp_sessions(user_id, last_seen);

CREATE TABLE IF NOT EXISTS screen_state (
    chat_id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL UNIQUE,
    state_key TEXT NOT NULL,
    rule TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    resolve TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt REAL NOT NULL,
    sent_at REAL,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_alert_outbox_pending
    ON alert_outbox(sent_at, next_attempt);

CREATE TABLE IF NOT EXISTS alert_candidates (
    key TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    seen INTEGER NOT NULL,
    first_seen REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS user_language (
    user_id INTEGER PRIMARY KEY,
    language TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


class StorageError(RuntimeError):
    """База повреждена или недоступна: бот не должен стартовать вслепую."""


class LazyReadOnlyStorage:
    """Read-only база, которая открывается при первом обращении.

    Mini App должна запускаться, даже если бот ещё не создал state.db:
    иначе uvicorn падает, а Caddy отдаёт 502. Если базы нет или она
    недоступна, методы получают sqlite3.OperationalError, и штатные
    обработчики API возвращают 503 или пустые данные.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._store: Storage | None = None

    def _open(self) -> Storage:
        with self._lock:
            if self._store is None:
                try:
                    self._store = Storage(self.path, read_only=True)
                except StorageError as exc:
                    raise sqlite3.OperationalError(str(exc)) from exc
            return self._store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._open(), name)


class Storage:
    """Потокобезопасная обёртка над SQLite.

    Методы синхронные, но короткие; из async-кода вызываются через
    ``asyncio.to_thread``. Поэтому соединение создаётся с
    ``check_same_thread=False``, а обращения сериализуются блокировкой —
    это безопасно в пределах одного процесса.
    """

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        if read_only:
            if not self.path.is_file():
                raise StorageError(f"База {self.path} не найдена")
            self.conn = sqlite3.connect(
                f"file:{self.path}?mode=ro",
                uri=True,
                isolation_level=None,
                check_same_thread=False,
            )
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA query_only = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False
        )
        self.conn.row_factory = sqlite3.Row
        try:
            # DELETE, а не WAL: webapp читает эту базу как отдельный
            # пользователь с правами только на чтение. WAL-читателю нужен
            # записываемый -shm, а это лишние права и зависимость от systemd.
            self.conn.execute("PRAGMA journal_mode = DELETE")
            self.conn.execute("PRAGMA synchronous = NORMAL")
            # Даём другим читателям/писателям шанс освободить базу: без этого
            # параллельный доступ падал с «database is locked».
            self.conn.execute("PRAGMA busy_timeout = 5000")
            self.conn.executescript(SCHEMA)
            # Миграция баз, созданных до появления message_id.
            columns = {
                row["name"]
                for row in self.conn.execute("PRAGMA table_info(pending_jobs)")
            }
            if "message_id" not in columns:
                with suppress(sqlite3.OperationalError):
                    self.conn.execute(
                        "ALTER TABLE pending_jobs ADD COLUMN message_id "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
            alert_columns = {
                row["name"]
                for row in self.conn.execute("PRAGMA table_info(alert_state)")
            }
            if "escalated" not in alert_columns:
                with suppress(sqlite3.OperationalError):
                    self.conn.execute(
                        "ALTER TABLE alert_state ADD COLUMN escalated "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
            sample_columns = {
                row["name"] for row in self.conn.execute("PRAGMA table_info(samples)")
            }
            if "inode" not in sample_columns:
                with suppress(sqlite3.OperationalError):
                    self.conn.execute(
                        "ALTER TABLE samples ADD COLUMN inode REAL NOT NULL DEFAULT 0"
                    )
        except sqlite3.DatabaseError as exc:
            self.conn.close()
            raise StorageError(
                f"База {self.path} повреждена или недоступна: {exc}. "
                "Перенесите или удалите файл — бот создаст новую "
                "(история метрик и журнал действий будут потеряны)."
            ) from exc
        self._restrict_permissions()

    def _restrict_permissions(self) -> None:
        """База содержит журнал действий — закрываем её от других пользователей.

        umask процесса обычно уже 0077, но файл мог остаться от прежней
        установки с более широкими правами: приводим его к 0600 явно.
        """
        # webapp читает метрики и аудит из этой же базы как отдельный
        # непривилегированный пользователь из той же группы. Данные только
        # на чтение; -shm нужен SQLite для WAL-транзакций.
        modes = {"": 0o640, "-wal": 0o640, "-shm": 0o660}
        for suffix, mode in modes.items():
            candidate = Path(f"{self.path}{suffix}")
            with suppress(OSError):
                if candidate.exists():
                    candidate.chmod(mode)

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # --------------------------------------------------------------- samples

    def record_sample(self, metrics: SystemMetrics) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO samples "
                "(ts, cpu, mem, swap, disk, load1, tcp, inode) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    metrics.collected_at,
                    metrics.cpu_percent,
                    metrics.mem_percent,
                    metrics.swap_percent,
                    metrics.disk_percent,
                    metrics.load1,
                    metrics.tcp_connections,
                    metrics.inode_percent,
                ),
            )

    def prune_samples(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM samples WHERE ts < ?", (older_than,))

    def get_series(self, since: float, limit: int = 24) -> list[sqlite3.Row]:
        with self._lock:
            rows = self.conn.execute(
                """
                -- CAST обязателен: (ts / 3600) * 3600 на REAL даёт
                -- «почти одинаковые» границы часов из-за ошибок float,
                -- и группировка схлопывается в по одному ряду на сэмпл.
                SELECT CAST(ts AS INTEGER) / 3600 * 3600 AS bucket,
                       AVG(cpu) AS cpu, AVG(mem) AS mem, AVG(disk) AS disk,
                       AVG(swap) AS swap, AVG(inode) AS inode,
                       AVG(tcp) AS tcp, MAX(load1) AS load1, COUNT(*) AS samples
                FROM samples
                WHERE ts >= ?
                GROUP BY bucket
                ORDER BY bucket DESC
                LIMIT ?
                """,
                (since, limit),
            ).fetchall()
        return list(reversed(rows))

    def disk_forecast_days(self, *, window: float = 7 * 86400) -> float | None:
        """Грубый прогноз заполнения диска по линейному тренду.

        Осторожно возвращает None при коротком ряде или падении/плато:
        ложная тревога «диск заполнится» хуже, чем отсутствие прогноза.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, disk FROM samples WHERE ts >= ? ORDER BY ts",
                (time.time() - window,),
            ).fetchall()
        if len(rows) < 2:
            return None
        first = rows[0]
        last = rows[-1]
        span_days = (float(last["ts"]) - float(first["ts"])) / 86400
        if span_days < 0.25:
            return None
        slope = (float(last["disk"]) - float(first["disk"])) / span_days
        if slope <= 0.05:
            return None
        return max(0.0, (100.0 - float(last["disk"])) / slope)

    def count_samples(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM samples").fetchone()
            return int(row["n"]) if row else 0

    def get_latest_sample(self) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self.conn.execute(
                "SELECT * FROM samples ORDER BY ts DESC LIMIT 1"
            ).fetchone()
            return row

    # -------------------------------------------------------- traffic samples

    def record_traffic_snapshot(
        self,
        ts: float,
        inbounds: list[InboundSummary],
        subscriptions: list[Subscription],
    ) -> None:
        rows: list[tuple[object, ...]] = []
        for item in inbounds:
            rows.append(
                (
                    ts,
                    "inbound",
                    item.remark,
                    "",
                    int(item.up_bytes),
                    int(item.down_bytes),
                    int(item.total_bytes),
                    1 if item.enabled else 0,
                )
            )
        for sub in subscriptions:
            name = sub.email or sub.sub_id
            if not name:
                continue
            up_bytes = int(sub.up_bytes)
            down_bytes = int(sub.down_bytes)
            if up_bytes == 0 and down_bytes == 0 and sub.used_bytes > 0:
                down_bytes = int(sub.used_bytes)
            rows.append(
                (
                    ts,
                    "client",
                    name,
                    sub.inbound_remark,
                    up_bytes,
                    down_bytes,
                    int(sub.total_bytes),
                    1 if sub.enabled else 0,
                )
            )
        if not rows:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO traffic_samples "
                "(ts, kind, name, parent, up_bytes, down_bytes, "
                "total_bytes, enabled) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def prune_traffic(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM traffic_samples WHERE ts < ?", (older_than,))

    def traffic_snapshots(self, since: float) -> list[sqlite3.Row]:
        with self._lock:
            return list(
                self.conn.execute(
                    "SELECT * FROM traffic_samples WHERE ts >= ? ORDER BY ts",
                    (since,),
                ).fetchall()
            )

    # ----------------------------------------------------------- alert state

    def get_alert_state(self, key: str) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self.conn.execute(
                "SELECT * FROM alert_state WHERE key = ?", (key,)
            ).fetchone()
            return row

    def set_alert_state(
        self,
        key: str,
        state: str,
        *,
        changed_at: float | None = None,
        escalated: bool = False,
    ) -> None:
        """Записывает новое состояние правила и сбрасывает отметку «отправлено».

        Сброс обязателен: пока сообщение не доставлено, правило должно
        повторяться, а cooldown считаться от последней успешной отправки.
        """
        now = changed_at if changed_at is not None else time.time()
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO alert_state (key, state, changed_at, notified_at, escalated)
                VALUES (?, ?, ?, NULL, ?)
                ON CONFLICT(key) DO UPDATE SET
                    state = excluded.state,
                    changed_at = excluded.changed_at,
                    notified_at = NULL,
                    escalated = excluded.escalated
                """,
                (key, state, now, 1 if escalated else 0),
            )

    def mark_alert_sent(self, key: str, *, notified_at: float | None = None) -> None:
        """Отмечает, что сообщение по ключу доставлено."""
        now = notified_at if notified_at is not None else time.time()
        with self._lock:
            self.conn.execute(
                "UPDATE alert_state SET notified_at = ? WHERE key = ?",
                (now, key),
            )

    def all_alert_keys(self) -> list[str]:
        with self._lock:
            return [
                row["key"]
                for row in self.conn.execute("SELECT key FROM alert_state").fetchall()
            ]

    # ----------------------------------------------------------- 2FA elevation

    def set_elevation(
        self, telegram_id: int, ttl: int, *, now: float | None = None
    ) -> float:
        moment = time.time() if now is None else now
        until = moment + ttl
        with self._lock:
            self.conn.execute(
                "INSERT INTO elevations (telegram_id, until, created_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(telegram_id) DO UPDATE SET "
                "until = excluded.until, created_at = excluded.created_at",
                (telegram_id, until, moment),
            )
        return until

    def elevation_until(self, telegram_id: int, *, now: float | None = None) -> float:
        moment = time.time() if now is None else now
        with self._lock:
            row = self.conn.execute(
                "SELECT until FROM elevations WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
        if row is None:
            return 0.0
        until = float(row["until"])
        if until <= moment:
            self.clear_elevation(telegram_id)
            return 0.0
        return until

    def clear_elevation(self, telegram_id: int) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM elevations WHERE telegram_id = ?", (telegram_id,)
            )

    # --------------------------------------------------------- pending jobs

    def add_pending_job(
        self,
        action: str,
        kind: str,
        chat_id: int,
        user_id: int,
        message_id: int = 0,
    ) -> int:
        """Запоминает фоновое обновление: после рестарта бот допишет отчёт."""
        with self._lock:
            try:
                cur = self.conn.execute(
                    "INSERT INTO pending_jobs "
                    "(action, kind, chat_id, user_id, created_at, message_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (action, kind, chat_id, user_id, time.time(), message_id),
                )
            except sqlite3.OperationalError:
                # Старая база без миграции: задача важнее привязки к сообщению.
                cur = self.conn.execute(
                    "INSERT INTO pending_jobs "
                    "(action, kind, chat_id, user_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (action, kind, chat_id, user_id, time.time()),
                )
            return int(cur.lastrowid or 0)

    def list_pending_jobs(self) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM pending_jobs ORDER BY created_at"
            ).fetchall()

    def remove_pending_job(self, job_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM pending_jobs WHERE id = ?", (job_id,))

    def prune_pending_jobs(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM pending_jobs WHERE created_at < ?", (older_than,)
            )

    # ------------------------------------------------------ alert candidates

    def get_alert_candidate(self, key: str) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self.conn.execute(
                "SELECT * FROM alert_candidates WHERE key = ?", (key,)
            ).fetchone()
            return row

    def set_alert_candidate(
        self,
        key: str,
        state: str,
        *,
        seen: int,
        first_seen: float,
    ) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO alert_candidates "
                "(key, state, seen, first_seen, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "state = excluded.state, seen = excluded.seen, "
                "first_seen = excluded.first_seen, updated_at = excluded.updated_at",
                (key, state, seen, first_seen, time.time()),
            )

    def clear_alert_candidate(self, key: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM alert_candidates WHERE key = ?", (key,))

    def all_alert_candidate_keys(self) -> list[str]:
        with self._lock:
            return [
                row["key"]
                for row in self.conn.execute(
                    "SELECT key FROM alert_candidates"
                ).fetchall()
            ]

    # ----------------------------------------------------------- alert outbox

    def enqueue_alert(
        self,
        *,
        state_key: str,
        rule: str,
        severity: str,
        title: str,
        detail: str,
        resolve: str = "",
    ) -> int:
        """Кладёт алерт в outbox; повтор того же события не создаёт дубль."""
        with self._lock:
            row = self.conn.execute(
                "SELECT changed_at, notified_at FROM alert_state WHERE key = ?",
                (state_key,),
            ).fetchone()
            changed = float(row["changed_at"]) if row else 0.0
            notified = float(row["notified_at"] or 0) if row else 0.0
            dedupe = f"{state_key}:{severity}:{changed}:{notified}"
            now = time.time()
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO alert_outbox "
                "(dedupe_key, state_key, rule, severity, title, detail, resolve, "
                "created_at, next_attempt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dedupe,
                    state_key,
                    rule,
                    severity,
                    title,
                    detail,
                    resolve,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid or 0) if cur.rowcount else 0

    def pending_alerts(self, now: float | None = None) -> list[sqlite3.Row]:
        moment = time.time() if now is None else now
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM alert_outbox "
                "WHERE sent_at IS NULL AND next_attempt <= ? ORDER BY id",
                (moment,),
            ).fetchall()

    def count_pending_alerts(self) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM alert_outbox WHERE sent_at IS NULL"
            ).fetchone()
        return int(row["n"]) if row else 0

    def mark_alert_sent_row(self, row_id: int, at: float | None = None) -> None:
        moment = time.time() if at is None else at
        with self._lock:
            self.conn.execute(
                "UPDATE alert_outbox SET sent_at = ?, last_error = NULL WHERE id = ?",
                (moment, row_id),
            )

    def retry_alert(self, row_id: int, error: str, next_attempt: float) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE alert_outbox SET attempts = attempts + 1, "
                "next_attempt = ?, last_error = ? WHERE id = ?",
                (next_attempt, error[:500], row_id),
            )

    def prune_alert_outbox(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM alert_outbox WHERE sent_at IS NOT NULL AND sent_at < ?",
                (older_than,),
            )

    # --------------------------------------------------------------- bot meta

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM bot_meta WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO bot_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delete_meta(self, key: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM bot_meta WHERE key = ?", (key,))

    # ------------------------------------------------------- агенты (узлы)

    def set_node_snapshot(
        self,
        node: str,
        payload: dict[str, Any],
        *,
        received_at: float | None = None,
    ) -> None:
        """Снимок удалённого узла от агента: последний пришёл — старый заменил."""
        data = dict(payload)
        data["node"] = node
        data["received_at"] = time.time() if received_at is None else received_at
        self.set_meta(
            f"node:{node}",
            json.dumps(data, ensure_ascii=False, separators=(",", ":")),
        )

    def get_node_snapshot(self, node: str) -> dict[str, Any] | None:
        raw = self.get_meta(f"node:{node}")
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def list_node_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT key, value FROM bot_meta WHERE key LIKE 'node:%'"
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                value = json.loads(str(row["value"]))
            except ValueError:
                continue
            if isinstance(value, dict):
                value.setdefault("node", str(row["key"])[5:])
                result.append(value)
        result.sort(key=lambda item: str(item.get("node", "")))
        return result

    def delete_node_snapshot(self, node: str) -> None:
        self.delete_meta(f"node:{node}")

    def set_job_status(
        self,
        name: str,
        *,
        ok: bool,
        error: str = "",
        duration_ms: int = 0,
    ) -> None:
        """Запоминает последний запуск фоновой задачи для Mini App."""
        now = time.time()
        previous = self.get_job_status(name) or {}
        payload = {
            "name": name,
            "last_run": now,
            "last_ok": now if ok else float(previous.get("last_ok") or 0.0),
            "last_error": "" if ok else error[:300],
            "duration_ms": max(0, int(duration_ms)),
        }
        self.set_meta(f"job:{name}", json.dumps(payload, ensure_ascii=False))

    def get_job_status(self, name: str) -> dict[str, Any] | None:
        raw = self.get_meta(f"job:{name}")
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def job_statuses(self) -> list[dict[str, Any]]:
        """Статусы всех фоновых задач, отсортированные по имени."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT key, value FROM bot_meta WHERE key LIKE 'job:%'"
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                value = json.loads(str(row["value"]))
            except ValueError:
                continue
            if isinstance(value, dict):
                value.setdefault("name", str(row["key"])[4:])
                result.append(value)
        result.sort(key=lambda item: str(item.get("name", "")))
        return result

    def set_snapshot_checkpoint(self, payload: dict[str, Any]) -> None:
        """Сохраняет последний снимок монитора для работы Mini App без бота."""
        self.set_meta(
            "snapshot:last",
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )

    def load_snapshot_checkpoint(self) -> dict[str, Any] | None:
        raw = self.get_meta("snapshot:last")
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    # ---------------------------------------------------------- user language

    def get_user_language(self, user_id: int, default: str = "ru") -> str:
        with self._lock:
            row = self.conn.execute(
                "SELECT language FROM user_language WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return str(row["language"]) if row else default

    def set_user_language(self, user_id: int, language: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO user_language (user_id, language, updated_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "language = excluded.language, updated_at = excluded.updated_at",
                (user_id, language, time.time()),
            )

    # ---------------------------------------------------------- screen state

    def get_screen_message(self, chat_id: int) -> int:
        """Возвращает id сообщения-меню, чтобы не плодить его после рестарта."""
        with self._lock:
            row = self.conn.execute(
                "SELECT message_id FROM screen_state WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        return int(row["message_id"]) if row else 0

    def set_screen_message(self, chat_id: int, message_id: int) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO screen_state (chat_id, message_id, updated_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET "
                "message_id = excluded.message_id, "
                "updated_at = excluded.updated_at",
                (chat_id, message_id, time.time()),
            )

    # ----------------------------------------------------------------- audit

    def audit(
        self,
        action: str,
        *,
        telegram_id: int | None,
        params: dict[str, Any] | None = None,
        ok: bool = True,
        result: str | None = None,
    ) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO audit_log (ts, telegram_id, action, params, ok, result) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    time.time(),
                    telegram_id,
                    action,
                    json.dumps(params, ensure_ascii=False) if params else None,
                    int(ok),
                    result,
                ),
            )

    def prune_audit(self, older_than: float) -> None:
        """Удаляет старые записи журнала: ПДн не должны храниться вечно."""
        with self._lock:
            self.conn.execute("DELETE FROM audit_log WHERE ts < ?", (older_than,))

    # ------------------------------------------------------------ replay guard

    def claim_replay(self, key: str, ttl: float) -> bool:
        """Атомарно занимает одноразовый ключ (TOTP/initData).

        Хранится в SQLite, поэтому повторный код не пройдёт после перезапуска
        процесса и между ботом, Mini App и терминалом (если у них общая база).
        """
        now = time.time()
        expires = now + max(1.0, ttl)
        with self._lock:
            self.conn.execute("DELETE FROM replay_keys WHERE expires <= ?", (now,))
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO replay_keys (key, expires) VALUES (?, ?)",
                (key, expires),
            )
            return cur.rowcount == 1

    def allow_rate(
        self,
        key: str,
        limit: int,
        window: float,
        *,
        now: float | None = None,
    ) -> bool:
        """Атомарно проверяет лимит N событий за окно и записывает событие.

        Счётчики в SQLite: лимит сохраняется после перезапуска процесса и
        общий для нескольких процессов, которые пишут в одну базу.
        """
        moment = time.time() if now is None else now
        cutoff = moment - max(1.0, window)
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                self.conn.execute("DELETE FROM rate_limits WHERE ts <= ?", (cutoff,))
                row = self.conn.execute(
                    "SELECT COUNT(*) FROM rate_limits WHERE key = ?", (key,)
                ).fetchone()
                allowed = int(row[0]) < limit
                if allowed:
                    self.conn.execute(
                        "INSERT INTO rate_limits (key, ts) VALUES (?, ?)",
                        (key, moment),
                    )
                self.conn.execute("COMMIT")
            except BaseException:
                with suppress(sqlite3.Error):
                    self.conn.execute("ROLLBACK")
                raise
        return allowed

    # --------------------------------------------------- revoked sessions

    def revoke_session(
        self,
        jti: str,
        *,
        user_id: int | None = None,
        revoked_at: float | None = None,
    ) -> None:
        moment = time.time() if revoked_at is None else revoked_at
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO revoked_sessions "
                "(jti, revoked_at, user_id) VALUES (?, ?, ?)",
                (jti, moment, user_id),
            )
            self.conn.execute("DELETE FROM webapp_sessions WHERE jti = ?", (jti,))

    def is_session_revoked(self, jti: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM revoked_sessions WHERE jti = ?", (jti,)
            ).fetchone()
            return row is not None

    def prune_revoked_sessions(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM revoked_sessions WHERE revoked_at < ?", (older_than,)
            )

    # ----------------------------------------------------- webapp sessions

    def register_webapp_session(
        self,
        jti: str,
        user_id: int,
        *,
        user_agent: str = "",
        client_ip: str = "",
        created_at: float | None = None,
    ) -> None:
        moment = time.time() if created_at is None else created_at
        with self._lock:
            self.conn.execute(
                "INSERT INTO webapp_sessions "
                "(jti, user_id, created_at, last_seen, user_agent, client_ip) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(jti) DO UPDATE SET "
                "last_seen = excluded.last_seen, "
                "user_agent = excluded.user_agent, "
                "client_ip = excluded.client_ip",
                (
                    jti,
                    user_id,
                    moment,
                    moment,
                    user_agent[:256],
                    client_ip[:64],
                ),
            )

    def touch_webapp_session(self, jti: str, *, at: float | None = None) -> bool:
        moment = time.time() if at is None else at
        with self._lock:
            cur = self.conn.execute(
                "UPDATE webapp_sessions SET last_seen = ? WHERE jti = ?",
                (moment, jti),
            )
            return cur.rowcount == 1

    def list_webapp_sessions(self, user_id: int, limit: int = 50) -> list[sqlite3.Row]:
        with self._lock:
            return list(
                self.conn.execute(
                    "SELECT jti, user_id, created_at, last_seen, user_agent, client_ip "
                    "FROM webapp_sessions WHERE user_id = ? "
                    "ORDER BY last_seen DESC LIMIT ?",
                    (user_id, max(1, min(limit, 100))),
                ).fetchall()
            )

    def revoke_webapp_session(self, jti: str, user_id: int) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM webapp_sessions WHERE jti = ? AND user_id = ?",
                (jti, user_id),
            )
            return cur.rowcount == 1

    def prune_webapp_sessions(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM webapp_sessions WHERE last_seen < ?", (older_than,)
            )

    def recent_audit(
        self,
        limit: int = 15,
        *,
        only: str = "",
        action: str = "",
        actor: int | None = None,
        offset: int = 0,
    ) -> list[sqlite3.Row]:
        """Последние записи журнала.

        ``only``: пусто — все, ``denied`` — только отказы, ``actions`` — только
        действия. ``action``/``actor`` сужают выборку, ``offset`` листает её.
        Разбор инцидента ночью начинается с фильтра, а не с чтения всего.
        """
        where: list[str] = []
        args: list[object] = []
        if only == "denied":
            where.append("action = 'denied'")
        elif only == "actions":
            where.append("action != 'denied'")
        if action:
            where.append("action = ?")
            args.append(action)
        if actor is not None:
            where.append("telegram_id = ?")
            args.append(actor)
        query = "SELECT * FROM audit_log"
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?"
        args.extend([max(1, min(limit, 500)), max(0, offset)])
        with self._lock:
            return list(self.conn.execute(query, args).fetchall())

    def mute(self, key: str, seconds: float) -> float:
        """«Знаю, до утра»: заглушить алерт по ключу, вернуть время окончания."""
        until = time.time() + seconds
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO alert_mutes (key, until) VALUES (?, ?)",
                (key, until),
            )
        return until

    def is_muted(self, key: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT until FROM alert_mutes WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return False
            if float(row["until"]) <= time.time():
                self.conn.execute("DELETE FROM alert_mutes WHERE key = ?", (key,))
                return False
            return True

    def record_false_positive(self, key: str) -> int:
        """Учит правило осторожнее: считает подтверждённые ложные срабатывания."""
        now = time.time()
        with self._lock:
            self.conn.execute(
                "INSERT INTO alert_feedback "
                "(key, false_positive_count, last_false_positive_at) "
                "VALUES (?, 1, ?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "false_positive_count = false_positive_count + 1, "
                "last_false_positive_at = excluded.last_false_positive_at",
                (key, now),
            )
            row = self.conn.execute(
                "SELECT false_positive_count FROM alert_feedback WHERE key = ?",
                (key,),
            ).fetchone()
        return int(row["false_positive_count"]) if row else 1

    def false_positive_count(self, key: str) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT false_positive_count FROM alert_feedback WHERE key = ?",
                (key,),
            ).fetchone()
        return int(row["false_positive_count"]) if row else 0

    def make_alert_due(self, key: str) -> None:
        """После паузы разрешает напоминание сразу, не ожидая cooldown."""
        with self._lock:
            self.conn.execute(
                "UPDATE alert_state SET notified_at = NULL WHERE key = ?", (key,)
            )

    def dismiss_pending_alerts(self, key: str) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM alert_outbox WHERE state_key = ? AND sent_at IS NULL",
                (key,),
            )

    def prune_mutes(self) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM alert_mutes WHERE until <= ?", (time.time(),)
            )

    # --------------------------------------------------------- alert reads

    def list_alert_states(self, limit: int = 200) -> list[sqlite3.Row]:
        with self._lock:
            return list(
                self.conn.execute(
                    "SELECT * FROM alert_state ORDER BY "
                    "CASE state WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 "
                    "WHEN 'unknown' THEN 2 ELSE 3 END, changed_at DESC LIMIT ?",
                    (max(1, min(limit, 500)),),
                ).fetchall()
            )

    def list_mutes(
        self, limit: int = 100, *, active_only: bool = True
    ) -> list[sqlite3.Row]:
        query = (
            "SELECT m.key, m.until, s.state FROM alert_mutes AS m "
            "LEFT JOIN alert_state AS s ON s.key = m.key"
        )
        args: list[object] = []
        if active_only:
            query += " WHERE m.until > ?"
            args.append(time.time())
        query += " ORDER BY m.until DESC LIMIT ?"
        args.append(max(1, min(limit, 500)))
        with self._lock:
            return list(self.conn.execute(query, args).fetchall())

    def list_outbox(
        self, limit: int = 50, *, only_errors: bool = False
    ) -> list[sqlite3.Row]:
        query = "SELECT * FROM alert_outbox"
        if only_errors:
            query += " WHERE last_error IS NOT NULL"
        query += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            return list(self.conn.execute(query, (max(1, min(limit, 500)),)).fetchall())

    def list_candidates(self, limit: int = 100) -> list[sqlite3.Row]:
        with self._lock:
            return list(
                self.conn.execute(
                    "SELECT * FROM alert_candidates ORDER BY updated_at DESC LIMIT ?",
                    (max(1, min(limit, 500)),),
                ).fetchall()
            )

    def list_feedback(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._lock:
            return list(
                self.conn.execute(
                    "SELECT * FROM alert_feedback ORDER BY "
                    "false_positive_count DESC, last_false_positive_at DESC LIMIT ?",
                    (max(1, min(limit, 500)),),
                ).fetchall()
            )

    # ------------------------------------------------------------- backup

    def snapshot_sql(self) -> str:
        with self._lock:
            return "\n".join(self.conn.iterdump())

    def apply_backup_rows(
        self,
        tables: dict[str, list[tuple[Any, ...]]],
        columns: dict[str, tuple[str, ...]],
    ) -> dict[str, int]:
        """Атомарно заменить состояние whitelisted таблиц из бэкапа."""
        applied: dict[str, int] = {}
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for table, rows in tables.items():
                    names = columns[table]
                    placeholders = ", ".join("?" for _ in names)
                    self.conn.execute(f"DELETE FROM {table}")
                    self.conn.executemany(
                        f"INSERT INTO {table} ({', '.join(names)}) "
                        f"VALUES ({placeholders})",
                        rows,
                    )
                    applied[table] = len(rows)
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
        return applied
