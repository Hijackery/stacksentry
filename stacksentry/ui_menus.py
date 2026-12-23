"""Клавиатуры и меню StackSentry."""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from .i18n import localize, tr
from .settings import Settings
from .ui_common import (
    LOG_WITH_ERRORS,
    LOG_WITH_MORE,
    PANEL_RESTART,
    PKG_UPDATE_LABELS,
    PKG_UPGRADE_LABELS,
    SUBSCRIPTIONS_PAGE,
)
from .updates import UpdateInfo


def subscriptions_menu(
    offset: int,
    *,
    has_more: bool,
) -> InlineKeyboardMarkup:
    """Постраничная навигация по подпискам плюс выход в главное меню."""
    rows: list[list[InlineKeyboardButton]] = []
    pager: list[InlineKeyboardButton] = []
    if offset > 0:
        pager.append(
            InlineKeyboardButton(
                tr("⬅️ Назад", "⬅️ Back"),
                callback_data=f"subs:{max(0, offset - SUBSCRIPTIONS_PAGE)}",
            )
        )
    if has_more:
        pager.append(
            InlineKeyboardButton(
                tr("📄 Ещё", "📄 More"),
                callback_data=f"subs:{offset + SUBSCRIPTIONS_PAGE}",
            )
        )
    if pager:
        rows.append(pager)
    rows.append([home_button()])
    return InlineKeyboardMarkup(rows)


def update_menu(info: UpdateInfo | None = None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if info is not None and info.update_available is True:
        rows.append(
            [
                InlineKeyboardButton(
                    tr("⬆️ Обновить StackSentry", "⬆️ Update StackSentry"),
                    callback_data="ask:update_bot:",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                tr("🔄 Проверить снова", "🔄 Check again"), callback_data="update_check"
            )
        ]
    )
    rows.append([home_button()])
    return InlineKeyboardMarkup(rows)


def web_update_menu(request_id: str) -> InlineKeyboardMarkup:
    """Подтверждение обновления, запрошенного из Mini App."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    tr("✅ Подтвердить", "✅ Confirm"),
                    callback_data=f"ask:update_bot:{request_id}",
                ),
                InlineKeyboardButton(
                    tr("❌ Отмена", "❌ Cancel"),
                    callback_data=f"webupdate_cancel:{request_id}",
                ),
            ]
        ]
    )


def language_menu(current: str = "ru") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    buttons = []
    for value, label in (("ru", "🇷🇺 Русский"), ("en", "🇬🇧 English")):
        prefix = "• " if value == current else ""
        buttons.append(
            InlineKeyboardButton(f"{prefix}{label}", callback_data=f"lang:{value}")
        )
    rows.append(buttons)
    rows.append([home_button()])
    return InlineKeyboardMarkup(rows)


def version_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    tr("🔄 Проверить обновления", "🔄 Check updates"),
                    callback_data="update_check",
                )
            ],
            [home_button()],
        ]
    )


def help_menu(*, webapp_url: str = "") -> InlineKeyboardMarkup:
    """Помощь как хаб: версия, обновления и Mini App в одном месте."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                tr("🔄 Проверить обновления", "🔄 Check updates"),
                callback_data="update_check",
            ),
            InlineKeyboardButton(tr("🛰 Версия", "🛰 Version"), callback_data="version"),
        ]
    ]
    if webapp_url:
        rows.append(
            [
                InlineKeyboardButton(
                    tr("📱 Открыть Mini App", "📱 Open Mini App"),
                    web_app=WebAppInfo(url=webapp_url),
                )
            ]
        )
    rows.append([home_button()])
    return InlineKeyboardMarkup(rows)


def home_button() -> InlineKeyboardButton:
    """Кнопка выхода в главное меню — есть на каждом экране, где её легко потерять."""
    return InlineKeyboardButton(tr("🏠 В меню", "🏠 Main menu"), callback_data="home")


def main_menu(
    is_admin: bool, *, settings: Settings | None = None
) -> InlineKeyboardMarkup:
    """Главное меню подстраивается под настроенную панель.

    Без API панели нет смысла показывать «Трафик» и «Подписки»: они всё равно
    пустые. Кнопка «Панель» остаётся, чтобы объяснить, как включить API.
    """
    panel_enabled = True if settings is None else settings.panel_enabled
    buttons = [
        [
            InlineKeyboardButton(
                tr(tr("🔄 Обновить", "🔄 Refresh"), "🔄 Refresh"),
                callback_data="refresh",
            )
        ],
    ]
    if (
        is_admin
        and settings is not None
        and settings.webapp_enabled
        and settings.webapp_public_origin
    ):
        buttons.append(
            [
                InlineKeyboardButton(
                    tr("📱 Открыть Mini App", "📱 Open Mini App"),
                    web_app=WebAppInfo(url=settings.webapp_url),
                )
            ]
        )
    buttons.append(
        [
            InlineKeyboardButton(tr("🖥 Сервер", "🖥 Server"), callback_data="server"),
            InlineKeyboardButton(
                tr("⚙️ Сервисы", "⚙️ Services"), callback_data="services"
            ),
        ]
    )
    if panel_enabled:
        buttons.append(
            [
                InlineKeyboardButton(
                    tr("🌐 Панель", "🌐 Panel"), callback_data="panel"
                ),
                InlineKeyboardButton(
                    tr("📊 Трафик", "📊 Traffic"), callback_data="traffic"
                ),
            ]
        )
        buttons.append(
            [
                InlineKeyboardButton(
                    tr("🪪 Подписки", "🪪 Subscriptions"), callback_data="subs"
                ),
                InlineKeyboardButton(
                    tr("📈 История", "📈 History"), callback_data="history"
                ),
            ]
        )
    else:
        buttons.append(
            [
                InlineKeyboardButton(
                    tr("🌐 Панель (не настроена)", "🌐 Panel (not configured)"),
                    callback_data="panel",
                ),
                InlineKeyboardButton(
                    tr("📈 История", "📈 History"), callback_data="history"
                ),
            ]
        )
    if is_admin:
        buttons.append(
            [
                InlineKeyboardButton(
                    tr("📜 Журналы", "📜 Logs"), callback_data="logs_menu"
                ),
                InlineKeyboardButton(
                    tr("🧾 Аудит", "🧾 Audit"), callback_data="audit:all"
                ),
            ]
        )
        buttons.append(
            [
                InlineKeyboardButton(
                    tr("🛠 Обслуживание", "🛠 Maintenance"), callback_data="maintenance"
                ),
                InlineKeyboardButton(
                    tr("🔐 Безопасность", "🔐 Security"), callback_data="security"
                ),
            ]
        )
        buttons.append(
            [
                InlineKeyboardButton(tr("❓ Помощь", "❓ Help"), callback_data="help"),
                InlineKeyboardButton(
                    tr("🌐 Язык", "🌐 Language"), callback_data="lang_menu"
                ),
            ]
        )
    else:
        buttons.append(
            [InlineKeyboardButton(tr("❓ Помощь", "❓ Help"), callback_data="help")]
        )
    return InlineKeyboardMarkup(buttons)


def security_menu(elevated: bool) -> InlineKeyboardMarkup:
    if elevated:
        action = InlineKeyboardButton(
            tr("🔒 Заблокировать сейчас", "🔒 Lock now"), callback_data="security:lock"
        )
    else:
        action = InlineKeyboardButton(
            tr("🔓 Разблокировать действия", "🔓 Unlock actions"),
            callback_data="security:unlock",
        )
    return InlineKeyboardMarkup(
        [
            [action],
            [
                InlineKeyboardButton(
                    tr(tr("🔄 Обновить", "🔄 Refresh"), "🔄 Refresh"),
                    callback_data="security",
                )
            ],
            [home_button()],
        ]
    )


def twofa_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    tr(tr("❌ Отмена", "❌ Cancel"), "❌ Cancel"),
                    callback_data="security:cancel",
                ),
                InlineKeyboardButton(
                    tr("❓ Где взять код", "❓ Where to get the code"),
                    callback_data="security:help",
                ),
            ],
            [home_button()],
        ]
    )


def services_menu(
    units: tuple[str, ...],
    is_admin: bool,
    *,
    settings: Settings | None = None,
) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    if is_admin:
        for unit in units:
            # Рестарт и журнал одного юнита — в одной строке: в 3 часа ночи
            # незачем ходить за журналом в отдельное меню.
            buttons.append(
                [
                    InlineKeyboardButton(
                        f"♻️ {unit}", callback_data=f"ask:restart_service:{unit}"
                    ),
                    InlineKeyboardButton(
                        tr(f"📜 Журнал {unit}", f"📜 Journal {unit}"),
                        callback_data=f"logs:{unit}",
                    ),
                ]
            )
        # Кнопка рестарта ядра — только если панель это умеет.
        if settings is None or (
            settings.panel_enabled and settings.panel_type in PANEL_RESTART
        ):
            label = tr("♻️ Рестарт xray", "♻️ Restart xray")
            if settings is not None and settings.panel_type == "s-ui":
                label = tr("♻️ Рестарт sing-box", "♻️ Restart sing-box")
            elif settings is not None and settings.panel_type in {
                "marzban",
                "pasarguard",
            }:
                label = tr("♻️ Рестарт ядра", "♻️ Restart core")
            buttons.append(
                [InlineKeyboardButton(label, callback_data="ask:restart_xray:")]
            )
    buttons.append(
        [
            InlineKeyboardButton(
                tr("🧩 Стек сервера", "🧩 Server stack"), callback_data="stack"
            )
        ]
    )
    buttons.append(
        [
            InlineKeyboardButton(
                tr("🔄 Обновить", "🔄 Refresh"), callback_data="services"
            ),
            home_button(),
        ]
    )
    return InlineKeyboardMarkup(buttons)


def log_variants_menu(base: str) -> InlineKeyboardMarkup:
    """Кнопки для лога, запущенного через /run."""
    row: list[InlineKeyboardButton] = []
    if base in LOG_WITH_ERRORS:
        row.append(
            InlineKeyboardButton(
                tr("🔎 Только ошибки", "🔎 Errors only"), callback_data=f"logerr:{base}"
            )
        )
    if base in LOG_WITH_MORE:
        row.append(
            InlineKeyboardButton(
                tr("📜 Ещё 200 строк", "📜 200 more lines"),
                callback_data=f"logmore:{base}",
            )
        )
    rows = [row] if row else []
    rows.append([home_button()])
    return InlineKeyboardMarkup(rows)


def history_menu(hours: int = 24) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    buttons = []
    for value, label in (
        (24, tr("24 часа", "24 hours")),
        (168, tr("7 дней", "7 days")),
        (720, tr("30 дней", "30 days")),
    ):
        prefix = "• " if value == hours else ""
        buttons.append(
            InlineKeyboardButton(f"{prefix}{label}", callback_data=f"history:{value}")
        )
    rows.append(buttons)
    rows.append(
        [
            InlineKeyboardButton(
                tr("🔄 Обновить", "🔄 Refresh"), callback_data=f"history:{hours}"
            ),
            home_button(),
        ]
    )
    return InlineKeyboardMarkup(rows)


def logs_menu(units: tuple[str, ...]) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(f"📜 {unit}", callback_data=f"logs:{unit}")]
        for unit in units
    ]
    buttons.append(
        [
            InlineKeyboardButton(
                tr("🔙 Сервисы", "🔙 Services"), callback_data="services"
            )
        ]
    )
    buttons.append([home_button()])
    return InlineKeyboardMarkup(buttons)


def maintenance_menu(*, package_manager: str | None = None) -> InlineKeyboardMarkup:
    """Пункты обслуживания под пакетный менеджер сервера.

    Обновление индексов и системы работает для всех поддерживаемых PM;
    phased- и релиз-обновления остаются только у APT.
    """
    pm = package_manager or ""
    # Без явного аргумента сохраняем прежнее поведение (APT-набор) для тестов
    # и старых вызовов; реальный неизвестный PM не получает apt-кнопки.
    apt = package_manager is None or package_manager == "apt"
    update_label = localize(
        PKG_UPDATE_LABELS.get(
            pm, tr("🔄 Обновить список пакетов", "🔄 Update package list")
        )
    )
    upgrade_label = localize(
        PKG_UPGRADE_LABELS.get(pm, tr("📦 Обновить систему", "📦 Upgrade system"))
    )
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(update_label, callback_data="ask:apt_update:")],
        [InlineKeyboardButton(upgrade_label, callback_data="ask:apt_upgrade:")],
    ]
    if apt:
        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        tr(
                            "⬆️ Обновить с phased (обычный upgrade)",
                            "⬆️ Phased upgrade (normal upgrade)",
                        ),
                        callback_data="ask:apt_upgrade_phased:",
                    )
                ],
                [
                    InlineKeyboardButton(
                        tr(
                            "🚀 Запустить релиз-обновление ОС",
                            "🚀 Start OS release upgrade",
                        ),
                        callback_data="ask:release_upgrade:",
                    )
                ],
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    tr("💻 Выполнить команду", "💻 Run command"),
                    callback_data="command_prompt",
                ),
                InlineKeyboardButton(
                    tr("📜 Журнал", "📜 Journal"), callback_data="logs_menu"
                ),
            ],
            [
                InlineKeyboardButton(
                    tr("🔻 Перезагрузить сервер", "🔻 Reboot server"),
                    callback_data="ask:reboot:",
                )
            ],
            [home_button()],
        ]
    )
    return InlineKeyboardMarkup(rows)


def result_menu(
    extra: list[InlineKeyboardButton] | None = None,
) -> InlineKeyboardMarkup:
    """Клавиатура после действия: контекст + выход, а не только «домой»."""
    rows = [extra] if extra else []
    rows.append([home_button()])
    return InlineKeyboardMarkup(rows)


def alert_menu(
    actions: list[InlineKeyboardButton] | None = None,
    *,
    alert_key: str = "",
) -> InlineKeyboardMarkup:
    """Кнопки под алертом: действие, обучение и пауза до напоминания."""
    rows: list[list[InlineKeyboardButton]] = []
    if actions:
        rows.append(actions)
    if alert_key:
        rows.append(
            [
                InlineKeyboardButton(
                    tr("🚫 Ложное срабатывание", "🚫 False positive"),
                    callback_data=f"falsepos:{alert_key}",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    tr("⏱ 10 мин", "⏱ 10 min"),
                    callback_data=f"snooze:10:{alert_key}",
                ),
                InlineKeyboardButton(
                    tr("⏱ 30 мин", "⏱ 30 min"),
                    callback_data=f"snooze:30:{alert_key}",
                ),
                InlineKeyboardButton(
                    tr("⏱ 1 ч", "⏱ 1 h"),
                    callback_data=f"snooze:60:{alert_key}",
                ),
                InlineKeyboardButton(
                    tr("⏱ 3 ч", "⏱ 3 h"),
                    callback_data=f"snooze:180:{alert_key}",
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                tr("📊 Текущее состояние", "📊 Current state"),
                callback_data="refresh",
            ),
            InlineKeyboardButton(tr("🏠 В меню", "🏠 Main menu"), callback_data="home"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def overview_menu(
    is_admin: bool,
    *,
    compact: bool,
    settings: Settings | None = None,
) -> InlineKeyboardMarkup:
    """Главное меню плюс переключатель «подробнее/свернуть»."""
    toggle = InlineKeyboardButton(
        tr("📋 Подробнее", "📋 More") if compact else tr("🔼 Свернуть", "🔼 Collapse"),
        callback_data="details" if compact else "refresh",
    )
    return InlineKeyboardMarkup(
        [[toggle], *main_menu(is_admin, settings=settings).inline_keyboard]
    )


def log_view_menu(unit: str) -> InlineKeyboardMarkup:
    """Журнал: фильтр ошибок и добор строк, а не простыня текста."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    tr("🔎 Поиск", "🔎 Search"), callback_data=f"logsearch:{unit}"
                ),
                InlineKeyboardButton(
                    tr("❌ Только ошибки", "❌ Errors only"),
                    callback_data=f"logs_err:{unit}",
                ),
            ],
            [
                InlineKeyboardButton(
                    tr("📜 Ещё 200 строк", "📜 200 more lines"),
                    callback_data=f"logs200:{unit}",
                )
            ],
            [
                InlineKeyboardButton(
                    tr("🔙 Сервисы", "🔙 Services"), callback_data="services"
                ),
                home_button(),
            ],
        ]
    )


def audit_menu(mode: str = "all") -> InlineKeyboardMarkup:
    """Разбор инцидента: отказы отдельно от действий."""
    mode = mode if mode in {"all", "denied", "actions"} else "all"
    denied_prefix = "• " if mode == "denied" else ""
    actions_prefix = "• " if mode == "actions" else ""
    all_prefix = "• " if mode == "all" else ""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"{denied_prefix}{tr('🔎 Отказы', '🔎 Denials')}",
                    callback_data="audit:denied",
                ),
                InlineKeyboardButton(
                    f"{actions_prefix}{tr('🛠 Действия', '🛠 Actions')}",
                    callback_data="audit:actions",
                ),
            ],
            [
                InlineKeyboardButton(
                    f"{all_prefix}{tr('📜 Всё подряд', '📜 Everything')}",
                    callback_data="audit:all",
                ),
                InlineKeyboardButton(
                    tr("🔄 Обновить", "🔄 Refresh"), callback_data=f"audit:{mode}"
                ),
            ],
            [home_button()],
        ]
    )


def confirm_menu(action: str, token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                # Отмена слева: опасное действие не должно стоять первым там,
                # куда попадает палец при быстром нажатии.
                InlineKeyboardButton(
                    tr("❌ Отмена", "❌ Cancel"), callback_data=f"no:{token}"
                ),
                InlineKeyboardButton(
                    tr("✅ Подтвердить", "✅ Confirm"),
                    callback_data=f"do:{action}:{token}",
                ),
            ]
        ]
    )
