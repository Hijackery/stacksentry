"""Совместимый фасад для экранов и клавиатур StackSentry."""

from __future__ import annotations

from .i18n import localize as localize
from .ui_common import (
    BAR_WIDTH as BAR_WIDTH,
)
from .ui_common import (
    COMMAND_HELP as COMMAND_HELP,
)
from .ui_common import (
    LOG_WITH_ERRORS as LOG_WITH_ERRORS,
)
from .ui_common import (
    LOG_WITH_MORE as LOG_WITH_MORE,
)
from .ui_common import (
    MAX_INLINE_ROWS as MAX_INLINE_ROWS,
)
from .ui_common import (
    PACKAGE_MANAGER_TITLES as PACKAGE_MANAGER_TITLES,
)
from .ui_common import (
    PANEL_INBOUNDS as PANEL_INBOUNDS,
)
from .ui_common import (
    PANEL_RESTART as PANEL_RESTART,
)
from .ui_common import (
    PANEL_TITLES as PANEL_TITLES,
)
from .ui_common import (
    PKG_UPDATE_LABELS as PKG_UPDATE_LABELS,
)
from .ui_common import (
    PKG_UPGRADE_LABELS as PKG_UPGRADE_LABELS,
)
from .ui_common import (
    SUBSCRIPTIONS_PAGE as SUBSCRIPTIONS_PAGE,
)
from .ui_common import (
    esc as esc,
)
from .ui_common import (
    fmt_bytes as fmt_bytes,
)
from .ui_common import (
    fmt_duration as fmt_duration,
)
from .ui_common import (
    fmt_uptime as fmt_uptime,
)
from .ui_common import (
    level as level,
)
from .ui_common import (
    panel_title as panel_title,
)
from .ui_common import (
    progress_bar as progress_bar,
)
from .ui_common import (
    severity_icon as severity_icon,
)
from .ui_menus import (
    alert_menu as alert_menu,
)
from .ui_menus import (
    audit_menu as audit_menu,
)
from .ui_menus import (
    confirm_menu as confirm_menu,
)
from .ui_menus import (
    help_menu as help_menu,
)
from .ui_menus import (
    history_menu as history_menu,
)
from .ui_menus import (
    home_button as home_button,
)
from .ui_menus import (
    language_menu as language_menu,
)
from .ui_menus import (
    log_variants_menu as log_variants_menu,
)
from .ui_menus import (
    log_view_menu as log_view_menu,
)
from .ui_menus import (
    logs_menu as logs_menu,
)
from .ui_menus import (
    main_menu as main_menu,
)
from .ui_menus import (
    maintenance_menu as maintenance_menu,
)
from .ui_menus import (
    overview_menu as overview_menu,
)
from .ui_menus import (
    result_menu as result_menu,
)
from .ui_menus import (
    security_menu as security_menu,
)
from .ui_menus import (
    services_menu as services_menu,
)
from .ui_menus import (
    subscriptions_menu as subscriptions_menu,
)
from .ui_menus import (
    twofa_menu as twofa_menu,
)
from .ui_menus import (
    update_menu as update_menu,
)
from .ui_menus import (
    version_menu as version_menu,
)
from .ui_menus import (
    web_update_menu as web_update_menu,
)
from .ui_render import (
    ordered_subscriptions as ordered_subscriptions,
)
from .ui_render import (
    render_2fa_prompt as render_2fa_prompt,
)
from .ui_render import (
    render_audit as render_audit,
)
from .ui_render import (
    render_command_help as render_command_help,
)
from .ui_render import (
    render_finding as render_finding,
)
from .ui_render import (
    render_help as render_help,
)
from .ui_render import (
    render_history as render_history,
)
from .ui_render import (
    render_inbound_detail as render_inbound_detail,
)
from .ui_render import (
    render_overview as render_overview,
)
from .ui_render import (
    render_panel as render_panel,
)
from .ui_render import (
    render_security as render_security,
)
from .ui_render import (
    render_services as render_services,
)
from .ui_render import (
    render_stack as render_stack,
)
from .ui_render import (
    render_subscriptions as render_subscriptions,
)
from .ui_render import (
    render_system as render_system,
)
from .ui_render import (
    render_traffic as render_traffic,
)
from .ui_render import (
    render_update as render_update,
)
