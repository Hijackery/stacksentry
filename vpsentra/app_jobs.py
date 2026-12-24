"""Фоновые задачи Telegram-бота VPSentra."""

from __future__ import annotations

import asyncio
import io
import logging
import sqlite3
import time
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any, cast

from telegram import InputFile, Message
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from . import ui
from .actions import ACTION_RELEASE_UPGRADE, APT_KINDS, ActionError
from .alerts import Finding, Rule
from .app_base import BotBase
from .app_constants import (
    ACTION_APT_UPDATE,
    ACTION_REBOOT,
    ACTION_RUNNING,
    ACTION_TITLES,
    ACTION_UPGRADE,
    ACTION_UPGRADE_PHASED,
    APT_WATCH_ERROR_LIMIT,
    APT_WATCH_MAX,
    APT_WATCH_STEP,
    QUEUED_ACTIONS,
    REBOOT_WATCH_ATTEMPTS,
    REBOOT_WATCH_GRACE,
    REBOOT_WATCH_STEP,
    SAMPLE_RETENTION_DAYS,
    UPDATE_NOTIFIED_KEY,
)
from .app_utils import (
    _alert_actions,
    _needs_reboot,
    _parse_apt_status,
    _safe_edit,
    _send_with_retry,
    _split_alerts,
)
from .backup import RESTORE_TABLES
from .masking import mask_telegram_id
from .models import MonitorSnapshot, Severity
from .nodes import (
    collect_node_rows,
    local_node_row,
    node_findings,
)
from .report import render_report_text, report_document, report_payload, report_slot
from .restore_spool import (
    list_restore_requests,
    prune_restore_statuses,
    write_restore_status,
)
from .update_spool import (
    list_requests,
    prune_statuses,
    read_json,
    read_status,
    remove,
    valid_id,
    write_status,
)
from .updates import check_for_update, read_install_info

logger = logging.getLogger(__name__)


def restore_rows_from_payload(
    payload: dict[str, Any],
) -> dict[str, list[tuple[Any, ...]]]:
    """Проверяет строки восстановления перед записью в базу бота."""
    raw = payload.get("rows")
    if not isinstance(raw, dict):
        raise ValueError("нет строк восстановления")
    if set(raw) - set(RESTORE_TABLES):
        raise ValueError("неизвестная таблица восстановления")
    rows: dict[str, list[tuple[Any, ...]]] = {}
    for table, columns in RESTORE_TABLES.items():
        items = raw.get(table, [])
        if not isinstance(items, list):
            raise ValueError("некорректные строки таблицы")
        parsed: list[tuple[Any, ...]] = []
        for item in items:
            if not isinstance(item, list) or len(item) != len(columns):
                raise ValueError("некорректная строка таблицы")
            if any(isinstance(value, (dict, list)) for value in item):
                raise ValueError("некорректное значение в строке")
            parsed.append(tuple(item))
        rows[table] = parsed
    return rows


#: Повтор недоставленных алертов: 30 с, 60, 120… но не реже раза в час.
ALERT_RETRY_BASE = 30
ALERT_RETRY_MAX = 3600

#: Ключи bot_meta для расписания отчёта: период и последняя неудачная попытка.
REPORT_LAST_SLOT_KEY = "report:last_slot"
REPORT_LAST_ATTEMPT_KEY = "report:last_attempt"
#: Пауза перед повтором отчёта, который не принял Telegram.
REPORT_RETRY_SECONDS = 300
#: Сколько последних записей аудита попадает в файл отчёта.
REPORT_AUDIT_LIMIT = 20


def _ping_heartbeat(url: str) -> None:
    """Dead-man's switch: пока бот жив, он дёргает внешний URL."""
    from urllib.request import Request, urlopen

    request = Request(url, headers={"User-Agent": "VPSentra-heartbeat"})
    with urlopen(request, timeout=10) as response:  # noqa: S310 — админ задаёт URL
        response.read(256)


class JobsMixin(BotBase):
    """Плановый сбор, apt-вотчер и отчёты о перезагрузке."""

    async def _verify_after_reboot(self) -> None:
        """Если перед ребутом нажали «Перезагрузить», подтверждаем возврат.

        Сама перезагрузка убивает процесс бота, поэтому проверять сервер
        приходится уже после старта: так сообщение о возврате точно дойдёт.
        """
        job_queue = self.app.job_queue
        if job_queue is None:  # pragma: no cover - JobQueue проверяется при сборке
            return
        rows = await asyncio.to_thread(self.storage.recent_audit, 5)
        reboot = next(
            (row for row in rows if row["action"] == ACTION_REBOOT and row["ok"]),
            None,
        )
        if reboot is None or time.time() - reboot["ts"] > REBOOT_WATCH_GRACE:
            return
        job_queue.run_once(
            self._job_reboot_watch,
            timedelta(seconds=REBOOT_WATCH_STEP),
            name="reboot-watch-after-start",
            data={
                "chat_id": int(reboot["telegram_id"] or 0),
                "attempt": 0,
                "verify": True,
            },
        )

    def _schedule_long_action(
        self,
        action: str,
        chat_id: int,
        user_id: int,
        *,
        message_id: int = 0,
    ) -> None:
        job_queue = self.app.job_queue
        if job_queue is None:  # pragma: no cover - JobQueue проверяется при сборке
            return
        job_queue.run_once(
            self._job_long_action,
            timedelta(seconds=1),
            name=f"long-{action}",
            data={
                "action": action,
                "chat_id": chat_id,
                "user_id": user_id,
                "message_id": message_id,
            },
        )

    async def _job_long_action(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        data = dict(getattr(context.job, "data", None) or {})
        action = str(data.get("action", ""))
        chat_id = int(data.get("chat_id", 0) or 0)
        user_id = int(data.get("user_id", 0) or 0)
        message_id = int(data.get("message_id", 0) or 0)

        try:
            if action == ACTION_APT_UPDATE:
                result = await self.actions.apt_update()
            elif action == ACTION_UPGRADE:
                result = await self.actions.apt_upgrade()
            elif action == ACTION_UPGRADE_PHASED:
                result = await self.actions.apt_upgrade_phased()
            elif action == ACTION_RELEASE_UPGRADE:
                result = await self.actions.release_upgrade()
            else:
                result = await self.actions.dist_upgrade()
        except Exception as exc:  # noqa: BLE001 — фон не должен молча «зависать»
            logger.error("Фоновая задача %s упала: %s", action, exc, exc_info=True)
            await self._replace_or_notify(
                chat_id,
                message_id,
                f"❌ {ui.esc(str(exc) or exc.__class__.__name__)}",
                markup=ui.result_menu(),
            )
            await asyncio.to_thread(
                self.storage.audit,
                action,
                telegram_id=user_id,
                ok=False,
                result=str(exc) or exc.__class__.__name__,
            )
            return

        # Задача в systemd поставлена. Дальше следим за юнитом сами и пришлём
        # отчёт в чат — пользователю не нужно ничего вводить.
        if action in QUEUED_ACTIONS and result.ok:
            kind = APT_KINDS[action]
            job_id = await asyncio.to_thread(
                self.storage.add_pending_job,
                action,
                kind,
                chat_id,
                user_id,
                message_id,
            )
            self._schedule_apt_watch(
                job_id,
                action,
                chat_id,
                user_id,
                created_at=time.time(),
                message_id=message_id,
            )
            title = ACTION_RUNNING.get(action, action)
            await self._replace_or_notify(
                chat_id,
                message_id,
                f"⏳ <b>{ui.esc(title)} запущено</b>\n"
                "Задача выполняется в фоне. Пришлю отчёт сюда, когда закончится — "
                "ничего вводить не нужно.",
                markup=ui.result_menu(),
            )
            return

        icon = "✅" if result.ok else "⚠️"
        text = (
            f"{icon} <b>{ui.esc(ACTION_TITLES.get(action, result.command))}</b>\n"
            f"код возврата {result.returncode},"
            f" длительность {result.duration:.0f} с\n\n"
            f"<pre>{ui.esc(result.summary(2500))}</pre>"
        )
        if _needs_reboot():
            text += (
                "\n\n🔁 <b>Требуется перезагрузка</b> для применения ядра/пакетов. "
                "Кнопка «Перезагрузить» в разделе Обслуживание."
            )
        delivered = await self._notify(chat_id, text, markup=ui.result_menu())
        await asyncio.to_thread(
            self.storage.audit,
            action,
            telegram_id=user_id,
            params={"background": True},
            ok=result.ok,
            result=result.summary(500),
        )
        self.invalidate()
        if not delivered:
            logger.warning("Отчёт по %s не доставлен", action)

    def _schedule_apt_watch(
        self,
        job_id: int,
        action: str,
        chat_id: int,
        user_id: int,
        *,
        created_at: float,
        message_id: int = 0,
        attempts: int = 0,
        errors: int = 0,
    ) -> None:
        job_queue = self.app.job_queue
        if job_queue is None:  # pragma: no cover
            return
        job_queue.run_once(
            self._job_watch_apt,
            timedelta(seconds=APT_WATCH_STEP),
            name=f"apt-watch-{job_id}",
            data={
                "job_id": job_id,
                "action": action,
                "chat_id": chat_id,
                "user_id": user_id,
                "created_at": created_at,
                "message_id": message_id,
                "attempts": attempts,
                "errors": errors,
            },
        )

    async def _resume_apt_watches(self) -> None:
        rows = await asyncio.to_thread(self.storage.list_pending_jobs)
        for row in rows:
            created_at = float(row["created_at"])
            if time.time() - created_at > APT_WATCH_MAX:
                await asyncio.to_thread(self.storage.remove_pending_job, int(row["id"]))
                continue
            self._schedule_apt_watch(
                int(row["id"]),
                str(row["action"]),
                int(row["chat_id"]),
                int(row["user_id"]),
                created_at=created_at,
                message_id=int(dict(row).get("message_id") or 0),
            )

    async def _job_watch_apt(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        data = dict(getattr(context.job, "data", None) or {})
        job_id = int(data.get("job_id", 0) or 0)
        action = str(data.get("action", ""))
        chat_id = int(data.get("chat_id", 0) or 0)
        user_id = int(data.get("user_id", 0) or 0)
        created_at = float(data.get("created_at", time.time()))
        message_id = int(data.get("message_id", 0) or 0)
        attempts = int(data.get("attempts", 0) or 0)
        errors = int(data.get("errors", 0) or 0)

        def reschedule(*, attempts: int, errors: int) -> None:
            self._schedule_apt_watch(
                job_id,
                action,
                chat_id,
                user_id,
                created_at=created_at,
                message_id=message_id,
                attempts=attempts,
                errors=errors,
            )

        try:
            status = await self.actions.apt_status(action)
            if status.returncode != 0:
                raise RuntimeError(status.stderr.strip() or "apt_status: ошибка")
            fields, tail = _parse_apt_status(status.stdout)
        except Exception as exc:  # noqa: BLE001 — сеть/права/юнит
            errors += 1
            logger.warning("Не удалось узнать статус %s: %s", action, exc)
            if (
                errors < APT_WATCH_ERROR_LIMIT
                and time.time() - created_at < APT_WATCH_MAX
            ):
                reschedule(attempts=attempts, errors=errors)
            else:
                await self._finish_apt_watch(
                    job_id,
                    action,
                    chat_id,
                    user_id,
                    message_id,
                    ok=False,
                    text="⚠️ Не удалось получить отчёт об обновлении. "
                    "Проверьте: <code>sudo vpsentra-menu apt-logs</code>\n"
                    f"<pre>{ui.esc(str(exc))}</pre>",
                )
            return

        state = fields.get("STATE", "unknown")
        if state in {"active", "activating", "reloading", "deactivating"}:
            if time.time() - created_at > APT_WATCH_MAX:
                await self._finish_apt_watch(
                    job_id,
                    action,
                    chat_id,
                    user_id,
                    message_id,
                    ok=False,
                    text="⚠️ Обновление идёт слишком долго (больше 2 часов). "
                    "Проверьте: <code>sudo vpsentra-menu apt-logs</code>",
                )
            else:
                reschedule(attempts=attempts + 1, errors=errors)
            return

        # Юнит ещё не успел появиться (например, только что скомандовали start).
        if (
            state in {"unknown", ""}
            and fields.get("LOAD") == "not-found"
            and attempts < 3
        ):
            reschedule(attempts=attempts + 1, errors=errors)
            return

        ok = fields.get("RESULT") == "success" and fields.get("EXIT") == "0"
        icon = "✅" if ok else "⚠️"
        packages_block = ""
        if action == ACTION_APT_UPDATE:
            count = fields.get("PACKAGES", "").strip()
            package_list = fields.get("PACKAGE_LIST", "").strip()
            if count == "0":
                packages_block = "📦 <b>Обновлений нет.</b>\n\n"
            elif count:
                shown = ui.esc(package_list[:1500])
                suffix = "…" if len(package_list) > 1500 else ""
                packages_block = (
                    f"📦 <b>К обновлению ({ui.esc(count)}):</b>\n"
                    f"<pre>{shown}{suffix}</pre>\n\n"
                )
        # Список пакетов важнее «шума» systemd: при его наличии оставляем
        # меньше журнала, чтобы сообщение целиком влезло в Telegram.
        body = tail[-(1200 if packages_block else 2500) :] if tail else "(вывод пуст)"
        text = (
            f"{icon} <b>{ui.esc(ACTION_TITLES.get(action, action))}</b>\n"
            f"код возврата {ui.esc(fields.get('EXIT', 'unknown'))}\n\n"
            f"{packages_block}<pre>{ui.esc(body)}</pre>"
        )
        if ok and _needs_reboot():
            text += (
                "\n\n🔁 <b>Требуется перезагрузка</b> для применения ядра/пакетов. "
                "Кнопка «Перезагрузить» в разделе Обслуживание."
            )
        await self._finish_apt_watch(
            job_id, action, chat_id, user_id, message_id, ok=ok, text=text
        )

    async def _finish_apt_watch(
        self,
        job_id: int,
        action: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        *,
        ok: bool,
        text: str,
    ) -> None:
        await asyncio.to_thread(self.storage.remove_pending_job, job_id)
        delivered = await self._replace_or_notify(
            chat_id, message_id, text, markup=ui.result_menu()
        )
        await asyncio.to_thread(
            self.storage.audit,
            action,
            telegram_id=user_id,
            params={"background": True},
            ok=ok,
            result="watcher",
        )
        self.invalidate()
        if not delivered:
            logger.warning("Отчёт по %s не доставлен", action)

    async def _do_reboot(self, status: Message, user_id: int) -> None:
        chat_id = status.chat_id
        await _safe_edit(status, "🔁 Перезагружаю сервер…")
        try:
            result = await self.actions.reboot()
        except ActionError as exc:
            await asyncio.to_thread(
                self.storage.audit,
                ACTION_REBOOT,
                telegram_id=user_id,
                ok=False,
                result=str(exc),
            )
            await _safe_edit(status, f"❌ {ui.esc(str(exc))}", markup=ui.result_menu())
            return

        await asyncio.to_thread(
            self.storage.audit,
            ACTION_REBOOT,
            telegram_id=user_id,
            ok=result.ok,
            result=result.summary(300),
        )
        if not result.ok:
            await _safe_edit(
                status,
                f"⚠️ Reboot не выполнен: {ui.esc(result.summary(300))}",
                markup=ui.result_menu(),
            )
            return

        await _safe_edit(
            status,
            "🔁 Сервер перезагружается. После старта я проверю, что всё поднялось.",
        )
        self._schedule_reboot_watch(chat_id, verify=True)

    def _schedule_reboot_watch(self, chat_id: int, *, verify: bool) -> None:
        job_queue = self.app.job_queue
        if job_queue is None:  # pragma: no cover
            return
        job_queue.run_once(
            self._job_reboot_watch,
            timedelta(seconds=REBOOT_WATCH_STEP),
            name="reboot-watch",
            data={"chat_id": chat_id, "attempt": 0, "verify": verify},
        )

    async def _job_reboot_watch(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Проверяет возврат сервера, не блокируя очередь задач.

        Пока сервер не поднялся, задача перепланирует сама себя: sleep внутри
        JobQueue остановил бы плановые проверки и алерты.
        """
        job_queue = context.job_queue
        if job_queue is None:  # pragma: no cover - очередь есть при run_polling
            return
        data = dict(getattr(context.job, "data", None) or {})
        chat_id = int(data.get("chat_id", 0) or 0)
        attempt = int(data.get("attempt", 0)) + 1
        verify = bool(data.get("verify", False))

        service_down = bool(
            self.settings.services
        ) and not await self.monitor.services.is_active(self.settings.services[0])
        if service_down:
            if attempt < REBOOT_WATCH_ATTEMPTS:
                job_queue.run_once(
                    self._job_reboot_watch,
                    timedelta(seconds=REBOOT_WATCH_STEP),
                    name="reboot-watch",
                    data={"chat_id": chat_id, "attempt": attempt, "verify": verify},
                )
                return
            await self._notify(
                chat_id,
                "⚠️ Сервер не поднялся дольше 10 минут. Проверьте консоль VDS.",
            )
            return

        if not verify:
            return

        snapshot = await self.snapshot(force=True)
        services_ok = "services" not in snapshot.unavailable and all(
            service.active for service in snapshot.services
        )
        panel_ok = snapshot.panel.reachable or snapshot.panel.disabled
        panel_text = (
            "не настроена"
            if snapshot.panel.disabled
            else ("отвечает" if snapshot.panel.reachable else "не отвечает")
        )
        verdict = (
            "✅ Сервер вернулся" if services_ok and panel_ok else "⚠️ Вернулся частично"
        )
        await self._notify(
            chat_id,
            f"{verdict}\n"
            f"Сервисы: {'ок' if services_ok else 'есть проблемы'} · "
            f"панель: {panel_text}",
        )

    async def _set_web_update_status(
        self,
        request_id: str,
        *,
        state: str,
        progress: int,
        stage: str,
        detail: str = "",
    ) -> None:
        if not valid_id(request_id):
            return
        spool = self.settings.update_spool_dir
        current = await asyncio.to_thread(read_status, spool, request_id) or {}
        await asyncio.to_thread(
            write_status,
            spool,
            request_id,
            state=state,
            progress=progress,
            stage=stage,
            detail=detail,
            target_sha=str(current.get("target_sha", "")),
            target_version=str(current.get("target_version", "")),
        )

    async def job_update_requests(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        """Превращает запрос из Mini App в подтверждение в Telegram."""
        spool = self.settings.update_spool_dir
        requests = await asyncio.to_thread(list_requests, spool, max_age=600.0)
        for path, payload in requests:
            request_id = str(payload.get("id", ""))
            user_id = int(payload.get("user_id", 0) or 0)
            if not valid_id(request_id) or user_id not in self.settings.admin_ids:
                await asyncio.to_thread(remove, path)
                continue
            meta_key = f"webupdate:{request_id}"
            sent = await asyncio.to_thread(self.storage.get_meta, meta_key)
            if sent == "sent":
                await asyncio.to_thread(remove, path)
                continue
            target_version = str(payload.get("target_version", "") or "новая версия")
            current_version = str(payload.get("current_version", "?"))
            delivered = await self._notify(
                user_id,
                "🔄 <b>Обновление VPSentra из Mini App</b>\n\n"
                f"Текущая версия: <code>{ui.esc(current_version)}</code>\n"
                f"Доступна: <code>{ui.esc(target_version)}</code>\n\n"
                "Подтвердите обновление кнопкой ниже. Бот перезапустится.",
                markup=ui.web_update_menu(request_id),
                force_new=True,
            )
            if not delivered:
                logger.warning("Не удалось отправить запрос обновления %s", request_id)
                continue
            await asyncio.to_thread(self.storage.set_meta, meta_key, "sent")
            await self._set_web_update_status(
                request_id,
                state="awaiting_confirmation",
                progress=20,
                stage="Ожидает подтверждения",
                detail="Нажмите «Подтвердить» в Telegram.",
            )
            await asyncio.to_thread(remove, path)

    async def job_restore_requests(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        """Применяет к базе бота восстановление, поставленное из Mini App."""
        spool = self.settings.update_spool_dir
        requests = await asyncio.to_thread(list_restore_requests, spool, max_age=600.0)
        for path, payload in requests:
            request_id = str(payload.get("id", ""))
            raw_user = payload.get("user_id", 0)
            user_id = (
                raw_user
                if isinstance(raw_user, int) and not isinstance(raw_user, bool)
                else 0
            )
            if not valid_id(request_id) or user_id not in self.settings.admin_ids:
                await asyncio.to_thread(remove, path)
                continue
            try:
                rows = restore_rows_from_payload(payload)
                applied = await asyncio.to_thread(
                    self.storage.apply_backup_rows, rows, RESTORE_TABLES
                )
            except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as exc:
                logger.warning("Не удалось применить бэкап %s: %s", request_id, exc)
                await asyncio.to_thread(
                    write_restore_status,
                    spool,
                    request_id,
                    state="failed",
                    progress=0,
                    stage="Не удалось восстановить",
                    detail="Проверьте журнал бота и повторите импорт.",
                    applied={},
                    user_id=user_id,
                )
                await asyncio.to_thread(remove, path)
                continue
            await asyncio.to_thread(
                write_restore_status,
                spool,
                request_id,
                state="done",
                progress=100,
                stage="Состояние восстановлено",
                detail="Таблицы применены ботом.",
                applied=applied,
                user_id=user_id,
            )
            with suppress(sqlite3.Error, OSError):
                await asyncio.to_thread(
                    self.storage.audit,
                    "backup_restore",
                    telegram_id=user_id,
                    params={"app": "bot", "tables": len(applied)},
                    ok=True,
                    result="mini-app",
                )
            await asyncio.to_thread(remove, path)

    async def job_finish_web_updates(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._finish_web_updates()

    async def _finish_web_updates(self) -> None:
        """После рестарта подтверждает, что обновление из Mini App доехало."""
        spool = self.settings.update_spool_dir
        try:
            paths = list(spool.glob("status-*.json"))
        except OSError:
            return
        info = await asyncio.to_thread(read_install_info)
        now = time.time()
        for path in paths:
            payload = await asyncio.to_thread(read_json, path)
            if payload is None:
                continue
            request_id = str(payload.get("id", ""))
            state = str(payload.get("state", ""))
            if not valid_id(request_id):
                continue
            target = str(payload.get("target_sha", ""))
            current = info.sha
            if state in {"running", "installing"}:
                # Без известного commit нельзя считать обновление успешным:
                # пустая строка — префикс любого target, и статус стал бы «done».
                done = bool(target and current) and (
                    current.startswith(target) or target.startswith(current)
                )
                if done:
                    await self._set_web_update_status(
                        request_id,
                        state="done",
                        progress=100,
                        stage="Обновление установлено",
                        detail="Бот перезапущен, версия совпадает.",
                    )
                elif now - float(payload.get("updated_at", 0) or 0) > 900:
                    await self._set_web_update_status(
                        request_id,
                        state="failed",
                        progress=0,
                        stage="Не удалось подтвердить обновление",
                        detail="Проверьте журнал vpsentra-self-update.",
                    )
            elif state in {"queued", "awaiting_confirmation"}:
                if now - float(payload.get("updated_at", 0) or 0) > 900:
                    await self._set_web_update_status(
                        request_id,
                        state="expired",
                        progress=0,
                        stage="Запрос устарел",
                        detail="Создайте новый запрос из Mini App.",
                    )

    async def _cancel_web_update(self, request_id: str) -> bool:
        if not valid_id(request_id):
            return False
        await self._set_web_update_status(
            request_id,
            state="cancelled",
            progress=0,
            stage="Отменено",
            detail="Обновление не запускалось.",
        )
        spool = self.settings.update_spool_dir
        await asyncio.to_thread(remove, spool / f"request-{request_id}.json")
        return True

    async def job_update_check(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        """Один раз уведомляет админов о новом commit в main."""
        try:
            info = await asyncio.to_thread(check_for_update)
        except Exception:  # noqa: BLE001 — фоновая проверка не должна падать
            logger.debug("Проверка обновлений не удалась", exc_info=True)
            return
        if info.error or info.update_available is not True or not info.remote_sha:
            return
        last = await asyncio.to_thread(self.storage.get_meta, UPDATE_NOTIFIED_KEY)
        if last == info.remote_sha:
            return
        delivered = True
        for chat_id in self.settings.admin_ids:
            delivered = (
                await self._notify(
                    chat_id,
                    ui.render_update(info),
                    markup=ui.update_menu(info),
                    force_new=True,
                )
                and delivered
            )
        if delivered:
            await asyncio.to_thread(
                self.storage.set_meta, UPDATE_NOTIFIED_KEY, info.remote_sha
            )

    def _quiet_hours(self) -> bool:
        start_text = self.settings.alert_quiet_start
        end_text = self.settings.alert_quiet_end
        if not start_text or not end_text:
            return False
        try:
            start_h, start_m = (int(part) for part in start_text.split(":"))
            end_h, end_m = (int(part) for part in end_text.split(":"))
        except ValueError:
            return False
        now = time.localtime()
        moment = now.tm_hour * 60 + now.tm_min
        start = start_h * 60 + start_m
        end = end_h * 60 + end_m
        if start == end:
            return False
        if start < end:
            return start <= moment < end
        return moment >= start or moment < end

    async def _flush_alert_outbox(self) -> None:
        """Отправляет накопленные алерты и подтверждает их только после успеха."""
        rows = await asyncio.to_thread(self.storage.pending_alerts)
        if not rows:
            return
        quiet = self._quiet_hours()
        routes: dict[tuple[str, str], tuple[tuple[int, int | None], ...]] = {}
        groups: dict[tuple[tuple[int, int | None], ...], list[sqlite3.Row]] = {}
        seen: set[tuple[str, str, str, str]] = set()
        for row in rows:
            severity = str(row["severity"])
            # Ночью копим предупреждения и отправляем дайджестом утром.
            if quiet and severity != "critical":
                continue
            # Одинаковые по смыслу находки в одном batch не дублируем.
            signature = (
                str(row["rule"]),
                severity,
                str(row["title"]),
                str(row["detail"]),
            )
            if signature in seen:
                continue
            seen.add(signature)
            key = (severity, "incident")
            if key not in routes:
                routes[key] = tuple(
                    await self._alert_targets(severity, kind="incident")
                )
            route = routes[key]
            if not route:
                continue
            groups.setdefault(route, []).append(row)
        if not groups:
            return
        for route, group_rows in groups.items():
            findings: list[Finding] = []
            for row in group_rows:
                try:
                    rule = Rule(str(row["rule"]))
                except ValueError:
                    rule = Rule.panel
                findings.append(
                    Finding(
                        rule,
                        Severity(str(row["severity"])),
                        str(row["title"]),
                        str(row["detail"]),
                        key=str(row["state_key"]),
                        resolve=str(row["resolve"]),
                    )
                )
            chunks = _split_alerts(findings)
            markup = ui.alert_menu(
                _alert_actions(findings, self.settings),
                alert_key=findings[0].state_key,
            )
            delivered = True
            for chat_id, thread_id in route:
                for index, chunk in enumerate(chunks):
                    delivered = (
                        await self._notify(
                            chat_id,
                            chunk,
                            markup=markup if index == 0 else None,
                            thread_id=thread_id,
                        )
                        and delivered
                    )
            if delivered:
                now = time.time()
                keys = {str(row["state_key"]) for row in group_rows}
                for row in group_rows:
                    await asyncio.to_thread(
                        self.storage.mark_alert_sent_row, int(row["id"]), now
                    )
                await asyncio.to_thread(self.engine.mark_sent, list(keys), at=now)
                continue
            # Экспоненциальный backoff: заблокировавший бота чат или неверный
            # topic не должен долбить Telegram и журнал каждую минуту.
            attempts = max(int(row["attempts"] or 0) for row in group_rows) + 1
            delay = min(ALERT_RETRY_BASE * (2 ** (attempts - 1)), ALERT_RETRY_MAX)
            retry_at = time.time() + delay
            for row in group_rows:
                await asyncio.to_thread(
                    self.storage.retry_alert,
                    int(row["id"]),
                    f"Telegram не принял сообщение (попытка {attempts})",
                    retry_at,
                )
            if attempts <= 5 or attempts % 10 == 0:
                logger.warning(
                    "Алерты не доставлены (попытка %d), следующий через %.0f с",
                    attempts,
                    delay,
                )
            else:
                logger.debug(
                    "Алерты не доставлены (попытка %d), повтор через %.0f с",
                    attempts,
                    delay,
                )

    async def _report_targets(self) -> list[tuple[int, int | None]]:
        """Куда слать отчёт: REPORT_CHAT_ID или маршрут дайджестов."""
        if self.settings.report_chat_id:
            return [(self.settings.report_chat_id, None)]
        targets = await self._alert_targets("warning", kind="digest")
        return cast(list[tuple[int, int | None]], targets)

    async def _send_report_document(
        self,
        chat_id: int,
        payload: dict[str, Any],
        text: str,
        *,
        thread_id: int | None = None,
    ) -> bool:
        """Отправляет полный отчёт файлом JSON или CSV."""
        fmt = self.settings.report_format
        filename = f"vpsentra-report-{time.strftime('%Y%m%d-%H%M%S')}.{fmt}"
        data = report_document(payload, fmt).encode("utf-8")
        try:
            await asyncio.wait_for(
                _send_with_retry(
                    self.app.bot.send_document,
                    chat_id=chat_id,
                    document=InputFile(io.BytesIO(data), filename=filename),
                    caption=text[:1000],
                    parse_mode=ParseMode.HTML,
                    **({"message_thread_id": thread_id} if thread_id else {}),
                ),
                timeout=30,
            )
        except (TelegramError, asyncio.TimeoutError, OSError) as exc:
            logger.error(
                "Не удалось отправить файл отчёта в чат %s: %s",
                mask_telegram_id(chat_id),
                exc,
            )
            return False
        return True

    async def job_scheduled_report(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        """Периодический отчёт по расписанию: без дублей и с повтором при сбое."""
        if not self.settings.report_enabled:
            return
        started = time.monotonic()
        now = time.time()
        slot = report_slot(
            now,
            daily_time=self.settings.report_time,
            interval_hours=self.settings.report_interval_hours,
        )
        last_slot = await asyncio.to_thread(self.storage.get_meta, REPORT_LAST_SLOT_KEY)
        if not last_slot:
            # Первый запуск: запоминаем текущий период и ждём следующий.
            await asyncio.to_thread(self.storage.set_meta, REPORT_LAST_SLOT_KEY, slot)
            return
        if slot == last_slot:
            return
        attempt = await asyncio.to_thread(
            self.storage.get_meta, REPORT_LAST_ATTEMPT_KEY
        )
        if attempt:
            saved_slot, _, saved_at = attempt.partition("@")
            try:
                attempt_at = float(saved_at)
            except ValueError:
                attempt_at = 0.0
            if saved_slot == slot and now - attempt_at < REPORT_RETRY_SECONDS:
                return
        delivered = False
        error = ""
        try:
            snapshot = await self.snapshot()
            alert_rows = await asyncio.to_thread(self.storage.list_alert_states, 200)
            audit_rows = await asyncio.to_thread(
                self.storage.recent_audit, REPORT_AUDIT_LIMIT
            )
            payload = report_payload(
                snapshot,
                self.settings,
                alert_rows=alert_rows,
                audit_rows=audit_rows,
                now=now,
            )
            text = render_report_text(payload, language=self.settings.language)
            targets = await self._report_targets()
            delivered = bool(targets)
            for chat_id, thread_id in targets:
                ok = await self._notify(
                    chat_id, text, thread_id=thread_id, force_new=True
                )
                if ok and self.settings.report_format in {"json", "csv"}:
                    ok = await self._send_report_document(
                        chat_id, payload, text, thread_id=thread_id
                    )
                delivered = delivered and ok
        except Exception as exc:  # noqa: BLE001 — фоновая задача не должна падать
            logger.exception("Отчёт по расписанию не собран")
            error = str(exc) or exc.__class__.__name__
            delivered = False
        if delivered:
            await asyncio.to_thread(self.storage.set_meta, REPORT_LAST_SLOT_KEY, slot)
        else:
            error = error or "Telegram не принял отчёт"
            await asyncio.to_thread(
                self.storage.set_meta, REPORT_LAST_ATTEMPT_KEY, f"{slot}@{int(now)}"
            )
            logger.warning("Отчёт по расписанию не доставлен: %s", error)
        await asyncio.to_thread(
            self.storage.set_job_status,
            "scheduled-report",
            ok=delivered,
            error=error,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def _maybe_morning_digest(self, snapshot: MonitorSnapshot) -> None:
        """После тихих часов шлём короткую сводку о состоянии сервера."""
        quiet = self._quiet_hours()
        was_quiet = self._quiet_active
        self._quiet_active = quiet
        if not (was_quiet and not quiet):
            return
        lines = ["🌅 <b>Утренняя сводка</b>"]
        metrics = snapshot.system
        if metrics is not None:
            lines.append(
                f"CPU {metrics.cpu_percent:.0f}% · RAM {metrics.mem_percent:.0f}% · "
                f"диск {metrics.disk_percent:.0f}%"
            )
        down = [service.name for service in snapshot.services if not service.active]
        lines.append(
            "Сервисы: все работают"
            if not down
            else "Не работают: " + ", ".join(down[:5])
        )
        if not snapshot.panel.disabled:
            lines.append(
                "Панель: " + ("доступна" if snapshot.panel.reachable else "недоступна")
            )
        if snapshot.warnings:
            lines.append(f"Предупреждений: {len(snapshot.warnings)}")
        text = "\n".join(lines)
        for chat_id, thread_id in await self._alert_targets("warning", kind="digest"):
            await self._notify(chat_id, text, thread_id=thread_id)

    async def _heartbeat(self) -> None:
        """Пингует внешний сервис, если бот жив и срез собрался."""
        url = self.settings.heartbeat_url
        if not url:
            return
        now = time.monotonic()
        if now - self._last_heartbeat < self.settings.heartbeat_interval:
            return
        self._last_heartbeat = now
        try:
            await asyncio.to_thread(_ping_heartbeat, url)
        except Exception as exc:  # noqa: BLE001 — пинг не должен ронять проверку
            logger.warning("Heartbeat не отправлен: %s", exc)

    def _snapshot_checkpoint(self, snapshot: MonitorSnapshot) -> dict[str, Any]:
        """Сериализует снимок для деградации Mini App без бота."""
        return {
            "recorded_at": time.time(),
            "system": asdict(snapshot.system) if snapshot.system else None,
            "services": [asdict(item) for item in snapshot.services],
            "panel": asdict(snapshot.panel),
            "inbounds": [asdict(item) for item in snapshot.inbounds],
            "subscriptions": [asdict(item) for item in snapshot.subscriptions],
            "checks": [asdict(item) for item in snapshot.checks],
            "warnings": list(snapshot.warnings),
            "unavailable": sorted(snapshot.unavailable),
            "total_used_bytes": snapshot.total_used_bytes,
            "active_clients": snapshot.active_clients,
        }

    async def job_check(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        started = time.monotonic()
        try:
            snapshot = await self.monitor.snapshot()
        except Exception as exc:  # фоновая задача не должна падать
            logger.exception("Плановый сбор не удался")
            with suppress(sqlite3.Error):
                await asyncio.to_thread(
                    self.storage.set_job_status,
                    "periodic-check",
                    ok=False,
                    error=str(exc),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            return

        forecast = await asyncio.to_thread(self.storage.disk_forecast_days)
        if snapshot.system is not None and forecast is not None:
            snapshot = replace(
                snapshot,
                system=replace(snapshot.system, disk_forecast_days=forecast),
            )
        self._snapshot = snapshot
        self._snapshot_at = time.monotonic()

        if snapshot.system is not None:
            try:
                await asyncio.to_thread(self.storage.record_sample, snapshot.system)
                await asyncio.to_thread(
                    self.storage.prune_samples,
                    time.time() - SAMPLE_RETENTION_DAYS * 86400,
                )
            except sqlite3.Error as exc:
                logger.warning("Не удалось записать метрики в базу: %s", exc)

        if snapshot.inbounds or snapshot.subscriptions:
            try:
                await asyncio.to_thread(
                    self.storage.record_traffic_snapshot,
                    time.time(),
                    snapshot.inbounds,
                    snapshot.subscriptions,
                )
                await asyncio.to_thread(
                    self.storage.prune_traffic,
                    time.time() - SAMPLE_RETENTION_DAYS * 86400,
                )
            except sqlite3.Error as exc:
                logger.warning("Не удалось записать трафик в базу: %s", exc)

        try:
            checkpoint = self._snapshot_checkpoint(snapshot)
            await asyncio.to_thread(self.storage.set_snapshot_checkpoint, checkpoint)
            await asyncio.to_thread(
                self.storage.set_job_status,
                "periodic-check",
                ok=True,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            logger.warning("Не удалось сохранить снимок для Mini App: %s", exc)

        findings = self.engine.evaluate(snapshot)
        try:
            remote_nodes = await asyncio.to_thread(self.storage.list_node_snapshots)
        except sqlite3.Error as exc:
            logger.warning("Не удалось прочитать узлы для алертов: %s", exc)
            remote_nodes = []
        if remote_nodes:
            rows = collect_node_rows(
                local_node_row(self.settings, snapshot), remote_nodes, time.time()
            )
            findings.extend(node_findings(rows))
        await self._maybe_morning_digest(snapshot)
        await self._heartbeat()
        try:
            outbox = await asyncio.to_thread(
                self.engine.update, findings, unavailable=snapshot.unavailable
            )
        except sqlite3.Error as exc:
            logger.warning("Не удалось обновить состояние алертов: %s", exc)
            return
        for finding in outbox:
            await asyncio.to_thread(
                self.storage.enqueue_alert,
                state_key=finding.state_key,
                rule=finding.rule.value,
                severity=finding.severity.value,
                title=finding.title,
                detail=finding.detail,
                resolve=finding.resolve,
            )
        await self._flush_alert_outbox()

    async def job_prune(self, _context: ContextTypes.DEFAULT_TYPE) -> None:
        await asyncio.to_thread(
            self.storage.prune_samples, time.time() - SAMPLE_RETENTION_DAYS * 86400
        )
        await asyncio.to_thread(
            self.storage.prune_traffic, time.time() - SAMPLE_RETENTION_DAYS * 86400
        )
        await asyncio.to_thread(self.storage.prune_audit, time.time() - 90 * 86400)
        await asyncio.to_thread(
            self.storage.prune_alert_outbox, time.time() - 30 * 86400
        )
        await asyncio.to_thread(
            self.storage.prune_webapp_sessions, time.time() - 7 * 86400
        )
        await asyncio.to_thread(prune_statuses, self.settings.update_spool_dir)
        await asyncio.to_thread(prune_restore_statuses, self.settings.update_spool_dir)
