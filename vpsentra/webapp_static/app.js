(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const main = $("main");
  const view = $("view");
  const terminalView = $("terminal-view");
  const sub = $("sub");
  const toast = $("toast");
  const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
  const tg = window.Telegram && window.Telegram.WebApp;
  const initData = hash.get("tgWebAppData") || (tg && tg.initData) || "";
  const BASE_TABS = [
    ["overview", "Обзор"], ["server", "Сервер"], ["services", "Службы"], ["panel", "Панель"],
    ["traffic", "Трафик"], ["subs", "Подписки"], ["nodes", "Узлы"], ["history", "История"],
    ["maintenance", "Обслуживание"], ["diag", "Диагностика"], ["audit", "Аудит"], ["alerts", "Алерты"], ["help", "Помощь"],
  ];
  function readPins() {
    try {
      const saved = JSON.parse(localStorage.getItem("vpsentra.pins") || "[]");
      return new Set(Array.isArray(saved) ? saved.filter((item) => typeof item === "string") : []);
    } catch (_) {
      return new Set();
    }
  }

  function savePins() {
    try {
      localStorage.setItem("vpsentra.pins", JSON.stringify([...state.pins]));
    } catch (_) { /* приватный режим: закладки живут до перезагрузки */ }
  }

  function readDashboard() {
    const defaults = { services: true, panel: true, checks: true };
    try {
      const saved = JSON.parse(localStorage.getItem("vpsentra.dashboard") || "{}");
      return { ...defaults, ...(saved && typeof saved === "object" ? saved : {}) };
    } catch (_) {
      return defaults;
    }
  }

  function saveDashboard() {
    try {
      localStorage.setItem("vpsentra.dashboard", JSON.stringify(state.dashboard));
    } catch (_) { /* не критично */ }
  }

  const THEME_VALUES = ["light", "dark", "black"];
  function readThemePreference() {
    try {
      const saved = localStorage.getItem("vpsentra.theme") || "";
      return THEME_VALUES.includes(saved) ? saved : "";
    } catch (_) {
      return "";
    }
  }

  const requestedTab = hash.get("tab") || "overview";
  const initialTab = BASE_TABS.some(([key]) => key === requestedTab)
    ? requestedTab
    : "overview";
  const state = {
    tabs: BASE_TABS.slice(),
    active: initialTab,
    snapshot: null,
    version: "",
    lang: (() => { try { return localStorage.getItem("vpsentra.lang") || ""; } catch (_) { return ""; } })(),
    theme: readThemePreference(),
    sessionInfo: null,
    sessionSaving: false,
    webappSessions: null,
    webappSessionsAt: 0,
    webappSessionsLoading: false,
    webappSessionsError: "",
    webappSessionsToken: 0,
    webappSessionRevoking: "",
    backupPassphrase: "",
    backupFile: null,
    backupBusy: "",
    backupResult: null,
    csrf: "",
    update: null,
    updateAt: 0,
    updateLoading: false,
    updateRequest: "",
    updateStatus: null,
    updateRequesting: false,
    updateTimer: null,
    updateCenter: null,
    updateCenterAt: 0,
    updateCenterLoading: false,
    updateCenterError: "",
    updateCancelling: "",
    detail: null,
    searchOpen: false,
    searchQuery: "",
    searchServer: null,
    searchLoading: false,
    searchError: "",
    searchToken: 0,
    searchTimer: null,
    reportLoading: "",
    serviceLogs: {},
    serviceLogsLoading: "",
    metricHours: 24,
    metricToken: 0,
    metaLoaded: false,
    terminalOrigin: "",
    authPending: false,
    authRetry: 0,
    loading: false,
    historyHours: 24,
    historyToken: 0,
    trafficData: null,
    trafficError: "",
    trafficToken: 0,
    auditFilter: "all",
    auditAction: "",
    auditOffset: 0,
    auditRows: [],
    auditDone: false,
    auditError: "",
    auditToken: 0,
    auditTimer: null,
    alertsData: null,
    alertsError: "",
    alertsToken: 0,
    nodesData: null,
    nodesError: "",
    nodesToken: 0,
    incidentData: null,
    incidentError: "",
    incidentToken: 0,
    incidentHours: 24,
    pins: readPins(),
    dashboard: readDashboard(),
    dashboardOpen: false,
    subsQuery: "",
    subsSort: "usage",
    subsFilter: "all",
    diagnostics: null,
    terminalAdmin: null,
    terminalAdminAt: 0,
    terminalAdminLoading: false,
    terminalAdminError: "",
    terminalAdminToken: 0,
    terminalTerminating: "",
    timer: null,
  };
  let backupPollTimer = 0;

  state.updateRequest = readUpdateRequest();

  function syncTabHash() {
    const suffix = state.active !== "overview"
      ? `#tab=${encodeURIComponent(state.active)}`
      : "";
    if (location.hash !== suffix) {
      history.replaceState(null, "", location.pathname + location.search + suffix);
    }
  }

  function readUpdateRequest() {
    try {
      return localStorage.getItem("vpsentra.updateRequest") || "";
    } catch (_) {
      return "";
    }
  }

  function saveUpdateRequest(id) {
    try {
      if (id) localStorage.setItem("vpsentra.updateRequest", id);
      else localStorage.removeItem("vpsentra.updateRequest");
    } catch (_) { /* не критично */ }
  }

  const ICONS = {
    ok: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="m9 12 2 2 4-4"></path></svg>',
    warn: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 2.5 20.5h19L12 3Z"></path><path d="M12 9v5"></path><path d="M12 17.5h.01"></path></svg>',
    bad: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="m9 9 6 6M15 9l-6 6"></path></svg>',
    inbox: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16v14H4z"></path><path d="M4 14h4l2 3h4l2-3h4"></path></svg>',
  };

  const EN_TABS = {
    overview: "Overview", server: "Server", services: "Services", panel: "Panel",
    traffic: "Traffic", subs: "Subscriptions", nodes: "Nodes", history: "History", maintenance: "Maintenance", help: "Help",
    terminal: "Terminal", diag: "Diagnostics", audit: "Audit", alerts: "Alerts",
  };

  const RU_EN = {
    "Обзор": "Overview", "Сервер": "Server", "Службы": "Services",
    "Панель": "Panel", "Трафик": "Traffic", "Подписки": "Subscriptions", "Узлы": "Nodes",
    "История": "History", "Помощь": "Help", "Терминал": "Terminal", "Диагностика": "Diagnostics",
    "Всё в норме": "All good", "Есть проблема": "Problem",
    "Требует внимания": "Needs attention", "Загрузка…": "Loading…",
    "Обновлено": "Updated", "служб": "services", "Нет данных": "No data",
    "Клиенты": "Clients", "Службы": "Services", "Все службы": "All services",
    "Панель не подключена": "Panel not connected", "Панель недоступна": "Panel unavailable",
    "Панель отвечает": "Panel responds", "Состояние API": "API state",
    "Версия": "Version", "Задержка": "Latency", "Версия панели": "Panel version",
    "API-токен": "API token", "Топ клиентов": "Top clients",
    "Распределение трафика": "Traffic distribution", "Поиск": "Search",
    "Настроить дашборд": "Customize dashboard", "Готово": "Done",
    "Проверить обновления": "Check for updates", "Проверяю…": "Checking…",
    "Обновить через бота": "Update via bot", "Запрашиваю…": "Requesting…",
    "Обновления VPSentra": "VPSentra updates", "есть обновление": "update available",
    "актуально": "up to date", "не проверено": "not checked", "ошибка": "error",
    "выполняется": "in progress", "готово": "done", "остановлено": "stopped",
    "Попробовать снова": "Try again", "Прогресс в Помощи": "Progress in Help",
    "Индекс здоровья": "Health score", "Ядра CPU": "CPU cores", "Система": "System",
    "Load average": "Load average", "Аптайм": "Uptime", "Прогноз диска": "Disk forecast",
    "Нет данных о сервере": "No server data", "Язык": "Language",
    "Обновить данные": "Refresh data", "Обновить": "Refresh",
    "Повторить": "Retry", "Открыть отдельно": "Open separately",
    "Терминал сервера": "Server terminal", "Нужен вход": "Sign in required",
    "Терминал не настроен": "Terminal is not configured",
    "Установите терминал отдельной командой и перезапустите Mini App.": "Install the terminal with the command below and restart the Mini App.",
    "Подтвердите вход": "Confirm sign in", "Войти": "Sign in",
    "Поиск по разделам, службам и подпискам": "Search sections, services and subscriptions",
    "Выберите сервис": "Choose a service", "Журнал": "Journal",
    "Состояние": "State", "С какого времени": "Since", "Рестартов": "Restarts",
    "Память": "Memory", "В закладки": "Bookmark", "Убрать закладку": "Remove bookmark",
    "Что делать": "What to do", "Идёт обновление": "Updating",
    "Новая версия VPSentra": "New VPSentra version",
    "Аудит": "Audit", "Аудит и безопасность": "Audit and security",
    "Все": "All", "Отказы": "Denials", "Действия": "Actions",
    "Параметры": "Parameters", "Результат": "Result", "Показать ещё": "Load more",
    "Записей нет": "No entries", "Не удалось загрузить аудит": "Could not load audit",
    "Действие": "Action", "Время": "Time", "Фильтр по действию": "Filter by action",
    "Запись аудита": "Audit entry", "Без подробностей": "No details",
    "Фильтр аудита": "Audit filter",
    "Журнал пуст или фильтр ничего не нашёл.": "The journal is empty or the filter matched nothing.",
    "Последние действия и отказы. ID скрыты, секреты вычищены.": "Recent actions and denials. IDs masked, secrets scrubbed.",
    "Сессия истекла. Обновите данные, чтобы войти снова.": "Session expired. Refresh to sign in again.",
    "Алерты": "Alerts", "Алерты и инциденты": "Alerts and incidents",
    "Состояния правил": "Rule states", "Очередь уведомлений": "Notification queue",
    "Заглушено": "Muted", "Ложные срабатывания": "False positives",
    "Кандидаты": "Candidates", "Ошибок доставки": "Delivery errors",
    "В очереди": "Pending", "Эскалация": "Escalated", "Попыток": "Attempts",
    "Ошибка": "Error", "Нет активных алертов": "No active alerts",
    "Алерты недоступны": "Alerts unavailable", "Активных": "Active",
    "Очередь пуста": "Queue is empty", "Нет заглушённых": "Nothing muted",
    "Кандидатов нет": "No candidates",
    "Состояния правил, очередь уведомлений и заглушённые сигналы. Только чтение.": "Rule states, notification queue and muted signals. Read-only.",
    "Центр обновлений": "Update center",
    "Последние запросы из Mini App. Отменить можно только до подтверждения в Telegram.": "Recent requests from the Mini App. Cancel is available only before confirmation in Telegram.",
    "Запросов обновления пока нет.": "No update requests yet.",
    "Не удалось загрузить центр обновлений": "Could not load the update center",
    "Обновляю…": "Refreshing…", "Отменить": "Cancel",
    "Создан": "Created", "Обновлён": "Updated",
    "Ждёт подтверждения": "Awaiting confirmation", "Установка": "Installing",
    "Отменено": "Cancelled", "Истекло": "Expired", "Неизвестно": "Unknown",
    "Отменить запрос на обновление?": "Cancel the update request?",
    "Запрос обновления отменён": "Update request cancelled",
    "Не удалось отменить запрос": "Could not cancel the request",
    "Динамика за 24 ч": "24h dynamics", "Кто вырос": "Who grew",
    "Inbound'ы за 24 ч": "Inbounds over 24h", "Клиенты за 24 ч": "Clients over 24h",
    "Прогноз": "Forecast", "Δ за 24 ч": "Δ over 24h", "Рост": "Growth",
    "исчерпан": "depleted", "дн.": "days",
    "Нет данных о трафике": "No traffic data",
    "Данные появятся после первого сбора с панели.": "Data appears after the first panel collection.",
    "Не удалось загрузить аналитику трафика": "Could not load traffic analytics",
    "Суточный темп": "Daily rate", "Аналитика недоступна": "Analytics unavailable",
    "Терминал сервера": "Server terminal", "Активные сессии": "Active sessions",
    "Журнал терминала": "Terminal audit", "Сессия терминала завершена": "Terminal session terminated",
    "Завершить": "Terminate", "Завершить терминальную сессию?": "Terminate terminal session?",
    "Единая лента инцидента": "Incident timeline", "Лента инцидента": "Incident timeline",
    "Лента пуста": "Timeline is empty", "Окно": "Window", "Событий": "Events",
    "Подробности": "Details", "Источник": "Source", "ч": "h",
    "Алерт": "Alert", "Метрика": "Metric", "Терминал": "Terminal",
    "Уведомление": "Notification", "Кандидат": "Candidate",
    "Не удалось загрузить ленту": "Could not load the timeline",
    "По этому ключу ничего не найдено в выбранном окне.": "Nothing found for this key in the selected window.",
    "Окно инцидента": "Incident window", "Метрик": "Metrics",
  };

  function t(ru, en) {
    return state.lang === "en" ? en : ru;
  }

  function translateDom(root) {
    if (state.lang !== "en" || !root) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      const raw = node.nodeValue || "";
      const trimmed = raw.trim();
      if (RU_EN[trimmed]) node.nodeValue = raw.replace(trimmed, RU_EN[trimmed]);
    }
    for (const element of root.querySelectorAll("[placeholder], [title], [aria-label]")) {
      for (const attr of ["placeholder", "title", "aria-label"]) {
        const value = element.getAttribute(attr);
        if (value && RU_EN[value]) element.setAttribute(attr, RU_EN[value]);
      }
    }
  }

  function updateLangButton() {
    const button = $("lang");
    if (button) button.textContent = state.lang === "en" ? "EN" : "RU";
  }

  const TG_THEME_VARS = {
    bg_color: "--tg-theme-bg-color",
    text_color: "--tg-theme-text-color",
    hint_color: "--tg-theme-hint-color",
    button_color: "--tg-theme-button-color",
    button_text_color: "--tg-theme-button-text-color",
    secondary_bg_color: "--tg-theme-secondary-bg-color",
    link_color: "--tg-theme-link-color",
  };

  function telegramScheme() {
    const scheme = hash.get("tgWebAppColorScheme") || (tg && tg.colorScheme);
    if (scheme === "light" || scheme === "dark") return scheme;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
      ? "light"
      : "dark";
  }

  function currentTheme() {
    if (THEME_VALUES.includes(state.theme)) return state.theme;
    return document.documentElement.dataset.theme === "light" ? "light" : "dark";
  }

  function themeLabel(theme) {
    if (theme === "light") return t("светлая", "light");
    if (theme === "black") return t("чёрная", "black");
    return t("тёмная", "dark");
  }

  function updateThemeButton() {
    const button = $("theme");
    if (!button) return;
    const theme = currentTheme();
    button.dataset.theme = theme;
    const label = `${t("Тема", "Theme")}: ${themeLabel(theme)}`;
    button.title = label;
    button.setAttribute("aria-label", label);
  }

  function applyTheme() {
    const root = document.documentElement;
    const explicit = THEME_VALUES.includes(state.theme) ? state.theme : "";
    const scheme = telegramScheme();
    const theme = explicit || scheme;
    root.setAttribute("data-theme", theme);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", theme === "light" ? "#f5f7fa" : theme === "black" ? "#000000" : "#0b1118");
    }
    if (explicit) {
      for (const variable of Object.values(TG_THEME_VARS)) root.style.removeProperty(variable);
      updateThemeButton();
      return;
    }
    let params = tg && tg.themeParams ? tg.themeParams : null;
    const raw = hash.get("tgWebAppThemeParams");
    if (raw) {
      try { params = JSON.parse(decodeURIComponent(raw)); } catch (_) { /* тема не критична */ }
    }
    if (params) {
      for (const [key, variable] of Object.entries(TG_THEME_VARS)) {
        if (params[key]) root.style.setProperty(variable, params[key]);
      }
    }
    updateThemeButton();
  }

  function cycleTheme() {
    const order = ["light", "dark", "black"];
    const next = order[(order.indexOf(currentTheme()) + 1) % order.length];
    state.theme = next;
    try { localStorage.setItem("vpsentra.theme", next); } catch (_) { /* ignore */ }
    applyTheme();
    showToast(`${t("Тема", "Theme")}: ${themeLabel(next)}`);
  }

  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
  ));
  const clamp = (value, low = 0, high = 100) => {
    const number = Number(value);
    return Number.isFinite(number) ? Math.min(high, Math.max(low, number)) : low;
  };
  const tone = (percent) => percent >= 90 ? "bad" : percent >= 75 ? "warn" : "ok";
  const fmtPercent = (value) => `${Math.round(clamp(value))}%`;
  const fmtNumber = (value) => {
    const number = Number(value || 0);
    return Number.isFinite(number) ? number.toLocaleString("ru-RU") : "0";
  };
  const fmtBytes = (value) => {
    let n = Number(value || 0);
    if (!Number.isFinite(n) || n < 0) n = 0;
    let unit = 0;
    const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
    while (n >= 1024 && unit < units.length - 1) { n /= 1024; unit += 1; }
    return `${n.toFixed(n >= 100 || unit === 0 ? 0 : 1)} ${units[unit]}`;
  };
  const ago = (seconds) => {
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    if (s < 5) return "только что";
    if (s < 60) return `${s} с назад`;
    const minutes = Math.round(s / 60);
    if (minutes < 60) return `${minutes} мин назад`;
    return `${Math.round(minutes / 60)} ч назад`;
  };
  const formatDate = (value) => {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "2-digit" });
  };
  const displayName = (item) => item.email || item.sub_id || "—";

  let toastTimer = null;
  function haptic(type = "light") {
    try {
      const feedback = tg && tg.HapticFeedback;
      if (!feedback) return;
      if (type === "success" || type === "error" || type === "warning") {
        feedback.notificationOccurred(type);
      } else {
        feedback.impactOccurred(type);
      }
    } catch (_) { /* Telegram API не критичен */ }
  }
  function showToast(text) {
    toast.textContent = text;
    toast.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("show"), 2200);
  }

  function setStatus(toneName, text, extra = "") {
    sub.innerHTML = `<span class="status-dot ${toneName}"></span><span>${esc(text)}</span>${
      extra ? `<span class="status-sep">·</span><span>${esc(extra)}</span>` : ""
    }`;
  }

  function health() {
    const s = state.snapshot;
    if (!s) {
      return { tone: "warn", title: "Нет данных", verdict: "нет данных", text: "Ожидание первого среза." };
    }
    const down = (s.services || []).filter((item) => !item.active);
    if (down.length) {
      const names = down.map((item) => item.name).join(", ");
      return { tone: "bad", title: "Есть проблема", verdict: `не работают: ${names}`, text: `Службы не работают: ${names}.` };
    }
    if (s.warnings && s.warnings.length) {
      return {
        tone: "warn", title: "Требует внимания", verdict: `замечаний: ${s.warnings.length}`,
        text: `Мониторинг нашёл замечаний: ${s.warnings.length}.`,
      };
    }
    if (s.unavailable && s.unavailable.length) {
      const names = s.unavailable.map((key) => UNAVAILABLE[key] || key).join(", ");
      return { tone: "warn", title: "Требует внимания", verdict: `нет данных: ${names}`, text: `Не удалось опросить: ${names}.` };
    }
    return { tone: "ok", title: "Всё в норме", verdict: "всё в норме", text: "Службы работают, метрики в пределах нормы." };
  }

  function updateHeader() {
    const verdict = health();
    const snapshot = state.snapshot;
    const stale = snapshot && snapshot.freshness && snapshot.freshness.stale;
    const extra = snapshot ? `${ago(snapshot.age)}${stale ? ` · ${t("устарело", "stale")}` : ""}` : "";
    setStatus(verdict.tone, verdict.verdict, extra);
  }

  function renderHero(toneName, title, text, compact = false) {
    return `<section class="hero ${toneName}${compact ? " compact" : ""}">
      <div class="hero-icon">${ICONS[toneName] || ICONS.warn}</div>
      <div><h1>${esc(title)}</h1><p>${esc(text)}</p></div>
    </section>`;
  }

  function emptyState(title, text, action = "") {
    return `<div class="empty-state">
      <div class="empty-icon">${ICONS.inbox}</div>
      <h2>${esc(title)}</h2>
      <p>${esc(text)}</p>${action}
    </div>`;
  }

  function renderError(message) {
    view.hidden = false;
    terminalView.hidden = true;
    view.removeAttribute("aria-labelledby");
    setStatus("bad", "ошибка связи");
    view.innerHTML = emptyState(
      "Не удалось загрузить данные",
      message || "Проверьте соединение и повторите.",
      '<button class="primary" type="button" data-retry>Повторить</button>',
    );
  }

  function renderMetric(label, value, percent, note, key = "") {
    const width = clamp(percent);
    const meta = key ? ` data-metric="${esc(key)}" tabindex="0" role="button"` : "";
    return `<div class="metric-card${key ? " clickable" : ""}"${meta}>
      <div class="metric-head"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>
      <div class="meter"><i class="${tone(width)}" style="width:${width}%"></i></div>
      <p>${esc(note)}</p>
      ${key ? '<span class="tap-hint">Подробнее →</span>' : ""}
    </div>`;
  }

  function renderQuick(label, value) {
    return `<div class="quick"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`;
  }

  function renderChecks(s) {
    const checks = s.checks || [];
    if (!checks.length) return "";
    const tone = checks.some((item) => item.severity === "critical") ? "bad" : "warn";
    return `<div class="notice ${tone}">
      <span class="notice-icon">${ICONS[tone]}</span>
      <div><strong>Дополнительные проверки</strong>
        <ul>${checks.slice(0, 8).map((item, index) => `<li data-check="${index}" class="clickable">${esc(item.title)}: ${esc(item.detail)}</li>`).join("")}</ul>
      </div>
    </div>`;
  }

  function renderNotices(s) {
    const warnings = (s.warnings || []).filter(Boolean);
    if (warnings.length) {
      const shown = warnings.slice(0, 6);
      const more = warnings.length - shown.length;
      return `<div class="notice warn">
        <span class="notice-icon">${ICONS.warn}</span>
        <div><strong>Требует внимания</strong>
          <ul>${shown.map((warning) => `<li>${esc(warning)}</li>`).join("")}</ul>
          ${more > 0 ? `<div class="hint">и ещё ${more}</div>` : ""}
        </div>
      </div>`;
    }
    if (s.unavailable && s.unavailable.length) {
      const names = s.unavailable.map((key) => UNAVAILABLE[key] || key).join(", ");
      return `<div class="notice bad">
        <span class="notice-icon">${ICONS.bad}</span>
        <div><strong>Нет данных</strong>Не удалось опросить: ${esc(names)}.</div>
      </div>`;
    }
    return "";
  }

  function serviceRow(item) {
    const pinned = state.pins.has(item.name);
    const pin = `<button class="pin-button${pinned ? " active" : ""}" type="button"
      data-pin="${esc(item.name)}" aria-label="${pinned ? "Убрать закладку" : "Закрепить службу"}"
      aria-pressed="${pinned}">★</button>`;
    const details = [];
    if (item.sub_state) details.push(item.sub_state);
    if (item.since) details.push(`с ${item.since}`);
    if (Number(item.restarts) > 0) details.push(`рестартов: ${item.restarts}`);
    if (Number(item.memory_bytes) > 0) details.push(fmtBytes(item.memory_bytes));
    return `<div class="list-row clickable" data-service="${esc(item.name)}">
      <span class="dot ${item.active ? "ok" : "bad"}"></span>
      <div class="row-main">
        <span class="row-title">${esc(item.name)}</span>
        <span class="row-sub">${esc(details.join(" · ") || "—")}</span>
      </div>
      ${pin}
      <span class="chip ${item.active ? "ok" : "bad"}">${esc(item.active_state || item.sub_state || "—")}</span>
      <span class="chevron" aria-hidden="true">›</span>
    </div>`;
  }

  function orderedServices() {
    return [...(state.snapshot.services || [])].sort((a, b) => {
      const pinned = Number(state.pins.has(b.name)) - Number(state.pins.has(a.name));
      if (pinned) return pinned;
      return Number(a.active) - Number(b.active);
    });
  }

  function serviceRows(limit) {
    return orderedServices().slice(0, limit).map(serviceRow).join("");
  }

  function panelPreview() {
    const panel = state.snapshot.panel;
    if (panel.disabled) {
      return `<section class="card">
        <div class="card-head"><h2>Панель</h2><span class="chip">monitor-only</span></div>
        <p class="hint">API панели не настроен — VPSentra наблюдает сервер и службы.</p>
      </section>`;
    }
    const panelTone = !panel.reachable ? "bad" : panel.api_authorized ? "ok" : "warn";
    const label = !panel.reachable ? "недоступна" : panel.api_authorized ? "отвечает" : "без API";
    return `<section class="card">
      <div class="card-head"><h2>Панель</h2><span class="chip ${panelTone}">${label}</span></div>
      <div class="kv">
        <div class="kv-row"><span>Версия</span><strong>${esc(panel.panel_version || "—")}</strong></div>
        <div class="kv-row"><span>Задержка</span><strong>${panel.latency_ms != null ? `${Math.round(panel.latency_ms)} мс` : "—"}</strong></div>
        <div class="kv-row"><span>xray</span><strong>${esc(panel.xray_version || "—")} · ${esc(panel.xray_state || "—")}</strong></div>
      </div>
    </section>`;
  }

  function healthScore() {
    const s = state.snapshot;
    if (!s) return 0;
    const system = s.system || {};
    let score = 100;
    score -= Math.max(0, Number(system.cpu_percent || 0) - 60) * 0.35;
    score -= Math.max(0, Number(system.mem_percent || 0) - 65) * 0.3;
    score -= Math.max(0, Number(system.disk_percent || 0) - 70) * 0.45;
    score -= (s.services || []).filter((item) => !item.active).length * 18;
    score -= (s.warnings || []).length * 4;
    score -= (s.checks || []).filter((item) => item.severity === "critical").length * 12;
    return Math.round(clamp(score));
  }

  function renderHealthRing() {
    const score = healthScore();
    const tone = score >= 80 ? "ok" : score >= 55 ? "warn" : "bad";
    const length = 2 * Math.PI * 42;
    const offset = length * (1 - score / 100);
    return `<section class="card health-card">
      <div class="health-ring ${tone}">
        <svg viewBox="0 0 100 100" role="img" aria-label="Health score ${score} из 100">
          <circle cx="50" cy="50" r="42" class="ring-track"></circle>
          <circle cx="50" cy="50" r="42" class="ring-value" stroke-dasharray="${length}" stroke-dashoffset="${offset}"></circle>
        </svg>
        <strong>${score}</strong><span>/100</span>
      </div>
      <div>
        <h2>${t("Индекс здоровья", "Health score")}</h2>
        <p class="hint">${t("Учитывает CPU, RAM, диск, службы, предупреждения и проверки.", "Considers CPU, RAM, disk, services, warnings and checks.")}</p>
      </div>
    </section>`;
  }

  function renderCoreBars(system) {
    const cores = system.cpu_cores || [];
    if (!cores.length) return `<div class="hint">${t("Нет данных по ядрам.", "No per-core data.")}</div>`;
    return `<div class="core-grid">${cores.map((value, index) => `<div class="core-row">
      <span>CPU ${index + 1}</span>
      <div class="meter"><i class="${tone(value)}" style="width:${clamp(value)}%"></i></div>
      <strong>${fmtPercent(value)}</strong>
    </div>`).join("")}</div>`;
  }

  function renderServer() {
    const s = state.snapshot;
    const system = s.system;
    if (!system) return renderHero("bad", t("Нет данных о сервере", "No server data"), t("Сборщик метрик не ответил.", "The metrics collector did not respond."), true);
    const cards = [
      renderMetric("CPU", fmtPercent(system.cpu_percent), system.cpu_percent, `${system.cpu_count || "?"} ядер · ${Math.round(system.cpu_freq_mhz || 0)} МГц`, "cpu"),
      renderMetric("RAM", fmtPercent(system.mem_percent), system.mem_percent, `${fmtBytes(system.mem_available_bytes)} доступно из ${fmtBytes(system.mem_total_bytes)}`, "mem"),
      renderMetric("Диск", fmtPercent(system.disk_percent), system.disk_percent, `${fmtBytes(system.disk_used_bytes)} из ${fmtBytes(system.disk_total_bytes)}`, "disk"),
      renderMetric("Inode", fmtPercent(system.inode_percent), system.inode_percent, "файлы и inode", "inode"),
    ].join("");
    return [
      renderHero(healthScore() >= 80 ? "ok" : healthScore() >= 55 ? "warn" : "bad", t("Сервер", "Server"), t("Подробные метрики и состояние железа.", "Detailed metrics and hardware state."), true),
      renderHealthRing(),
      `<div class="stat-grid">${cards}</div>`,
      `<section class="card"><div class="card-head"><h2>${t("Ядра CPU", "CPU cores")}</h2><span class="chip">${system.cpu_count || 0}</span></div>${renderCoreBars(system)}</section>`,
      `<section class="card"><div class="card-head"><h2>${t("Система", "System")}</h2></div><div class="kv">
        <div class="kv-row"><span>${t("Load average", "Load average")}</span><strong>${Number(system.load1 || 0).toFixed(2)} / ${Number(system.load5 || 0).toFixed(2)} / ${Number(system.load15 || 0).toFixed(2)}</strong></div>
        <div class="kv-row"><span>Swap</span><strong>${fmtPercent(system.swap_percent)} · ${fmtBytes(system.swap_used_bytes)} / ${fmtBytes(system.swap_total_bytes)}</strong></div>
        <div class="kv-row"><span>${t("TCP-соединения", "TCP connections")}</span><strong>${system.tcp_connections < 0 ? t("н/д", "n/a") : fmtNumber(system.tcp_connections)}</strong></div>
        <div class="kv-row"><span>${t("Сеть", "Network")}</span><strong>↑ ${fmtBytes(system.net_up_bps)}/s · ↓ ${fmtBytes(system.net_down_bps)}/s</strong></div>
        <div class="kv-row"><span>${t("Аптайм", "Uptime")}</span><strong>${fmtUptime(system.uptime_seconds)}</strong></div>
        <div class="kv-row"><span>${t("Прогноз диска", "Disk forecast")}</span><strong>${system.disk_forecast_days != null ? `~${Math.round(system.disk_forecast_days)} ${t("дн.", "days")}` : t("стабильно", "stable")}</strong></div>
      </div></section>`,
    ].join("");
  }

  function fmtUptime(seconds) {
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    const days = Math.floor(s / 86400);
    const hours = Math.floor((s % 86400) / 3600);
    const minutes = Math.floor((s % 3600) / 60);
    if (days) return `${days} д ${hours} ч`;
    if (hours) return `${hours} ч ${minutes} мин`;
    return `${minutes} мин`;
  }

  const JOB_LABELS = {
    "periodic-check": ["Сбор мониторинга", "Monitoring check"],
    "update-notify": ["Проверка обновлений", "Update check"],
    "web-update-requests": ["Запросы обновлений", "Update requests"],
    "web-update-status": ["Статус обновлений", "Update status"],
    "prune": ["Очистка базы", "Database cleanup"],
    "updater-watch": ["Сторож polling", "Polling watchdog"],
  };

  function freshnessAge(ts) {
    if (!ts) return "—";
    const seconds = Math.max(0, Math.round(Date.now() / 1000 - ts));
    return ago(seconds);
  }

  function renderFreshness(s) {
    const f = s && s.freshness;
    if (!f) return "";
    const stale = Boolean(f.stale);
    const source = f.source === "bot_snapshot"
      ? t("последний снимок бота", "last bot snapshot")
      : t("живой снимок", "live snapshot");
    const jobs = f.jobs || [];
    const rows = jobs.map((job) => {
      const pair = JOB_LABELS[job.name] || [job.name, job.name];
      const failed = Boolean(job.last_error);
      const chip = failed
        ? `<span class="chip bad">${t("ошибка", "error")}</span>`
        : `<span class="chip ok">${t("ок", "ok")}</span>`;
      const duration = job.duration_ms ? ` · ${Math.round(job.duration_ms)} ${t("мс", "ms")}` : "";
      const errorText = job.last_error ? ` · ${esc(job.last_error)}` : "";
      return `<div class="list-row">
        <span class="dot ${failed ? "bad" : "ok"}"></span>
        <div class="row-main">
          <span class="row-title">${esc(t(pair[0], pair[1]))}</span>
          <span class="row-sub">${t("запуск", "run")}: ${esc(freshnessAge(job.last_run))}${duration}${errorText}</span>
        </div>
        ${chip}
      </div>`;
    }).join("");
    const botChip = f.bot_online === true
      ? `<span class="chip ok">${t("бот онлайн", "bot online")}</span>`
      : f.bot_state_error
        ? `<span class="chip bad">${t("база бота недоступна", "bot database unavailable")}</span>`
        : f.bot_online === false
          ? `<span class="chip bad">${t("бот не отвечает", "bot offline")}</span>`
          : `<span class="chip">${t("нет данных", "no data")}</span>`;
    const reasons = (f.reasons || []).map((reason) => `<li>${esc(reason)}</li>`).join("");
    return `<section class="card" id="freshness-card">
      <div class="card-head"><h2>${t("Свежесть данных", "Data freshness")}</h2><span class="chip ${stale ? "warn" : "ok"}">${stale ? t("устарело", "stale") : t("актуально", "fresh")}</span></div>
      <div class="kv">
        <div class="kv-row"><span>${t("Источник", "Source")}</span><strong>${esc(source)}</strong></div>
        <div class="kv-row"><span>${t("Снимок", "Snapshot")}</span><strong>${esc(freshnessAge(f.recorded_at))}</strong></div>
        <div class="kv-row"><span>${t("Фоновые задачи", "Background jobs")}</span><strong>${botChip}</strong></div>
      </div>
      ${stale && reasons ? `<div class="notice warn"><span class="notice-icon">${ICONS.warn}</span><div><strong>${t("Почему данные устарели", "Why the data is stale")}</strong><ul>${reasons}</ul></div></div>` : ""}
      ${jobs.length ? `<div class="list">${rows}</div>` : `<p class="hint">${t("Статусов фоновых задач пока нет.", "No background job status yet.")}</p>`}
    </section>`;
  }

  function renderOverview() {
    const s = state.snapshot;
    const verdict = health();
    const system = s.system;
    const services = s.services || [];
    const activeServices = services.filter((item) => item.active).length;
    const updateLine = `Обновлено ${ago(s.age)} · ${activeServices}/${services.length} служб · ${(s.inbounds || []).length} inbound`;
    const heroText = verdict.tone === "ok" ? updateLine : `${verdict.text} ${updateLine}`;
    const metrics = system ? [
      renderMetric("CPU", fmtPercent(system.cpu_percent), system.cpu_percent, `load avg ${Number(system.load1 || 0).toFixed(2)}`, "cpu"),
      renderMetric("RAM", fmtPercent(system.mem_percent), system.mem_percent, `${fmtBytes(system.mem_total_bytes * system.mem_percent / 100)} из ${fmtBytes(system.mem_total_bytes)}`, "mem"),
      renderMetric("Диск", fmtPercent(system.disk_percent), system.disk_percent, `${fmtBytes(system.disk_free_bytes)} свободно`, "disk"),
      renderMetric("Inode", system.inode_percent > 0 ? fmtPercent(system.inode_percent) : "—", system.inode_percent, system.disk_forecast_days != null ? `диск ~${Math.round(system.disk_forecast_days)} дн.` : "файлы и inode", "inode"),
    ] : [
      renderMetric("CPU", "—", 0, "нет данных"),
      renderMetric("RAM", "—", 0, "нет данных"),
      renderMetric("Диск", "—", 0, "нет данных"),
    ];
    const settings = state.dashboard;
    const dashboardPanel = state.dashboardOpen
      ? `<section class="card dashboard-settings">
          <div class="card-head"><h2>Настроить дашборд</h2></div>
          ${[["services", "Службы"], ["checks", "Проверки"], ["panel", "Панель"]].map(([key, label]) => `<label class="check-row"><input type="checkbox" data-dash="${key}" ${settings[key] ? "checked" : ""}> ${label}</label>`).join("")}
        </section>`
      : "";
    const freshness = renderFreshness(s);
    const freshnessStale = Boolean(s.freshness && s.freshness.stale);
    return [
      renderHero(verdict.tone, verdict.title, heroText),
      freshnessStale ? freshness : "",
      `<div class="stat-grid">${metrics.join("")}</div>`,
      `<div class="quick-grid">
        ${renderQuick("Клиенты", fmtNumber(s.active_clients))}
        ${renderQuick("Трафик", fmtBytes(s.total_used_bytes))}
        ${renderQuick("Службы", `${activeServices}/${services.length}`)}
      </div>`,
      '<p class="hint tap-hint-line">Плитки, службы и проверки открываются нажатием.</p>',
      `<div class="dashboard-bar"><span class="hint">Дашборд</span><button class="link-button" type="button" data-dashboard-toggle>${state.dashboardOpen ? "Готово" : "⚙️ Настроить"}</button></div>`,
      dashboardPanel,
      settings.checks ? renderNotices(s) : "",
      settings.checks ? renderChecks(s) : "",
      settings.services ? `<section class="card">
        <div class="card-head"><h2>Службы</h2><span class="chip ${activeServices === services.length && services.length ? "ok" : "warn"}">${activeServices}/${services.length}</span></div>
        <div class="list">${services.length ? serviceRows(6) : '<div class="hint">Службы не настроены.</div>'}</div>
        ${services.length > 6 ? '<button class="link-button" type="button" data-nav="services">Все службы</button>' : ""}
      </section>` : "",
      settings.panel ? panelPreview() : "",
      freshnessStale ? "" : freshness,
    ].filter(Boolean).join("");
  }

  function renderUpdateProgress() {
    const status = state.updateStatus || {
      state: "queued", progress: 5, stage: "Запрос создан",
      detail: "Ожидаю подтверждения в Telegram.",
    };
    const progress = clamp(Number(status.progress) || 0);
    const terminal = ["done", "failed", "cancelled", "expired", "unknown"].includes(status.state);
    const tone = status.state === "done" ? "ok" : (terminal ? "bad" : "warn");
    const chip = status.state === "done" ? "готово" : (terminal ? "остановлено" : "выполняется");
    const retry = terminal && status.state !== "done"
      ? '<button class="ghost" type="button" data-request-update>Попробовать снова</button>'
      : "";
    return `<section class="card update-card" id="update-card">
      <div class="card-head"><h2>Обновление VPSentra</h2><span class="chip ${tone}">${esc(chip)}</span></div>
      <div class="update-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(progress)}" aria-label="Прогресс обновления">
        <i style="width:${progress}%"></i>
      </div>
      <div class="update-status"><strong>${esc(status.stage || "Подготовка")}</strong><span>${Math.round(progress)}%</span></div>
      ${status.detail ? `<p class="hint">${esc(status.detail)}</p>` : ""}
      ${status.state === "awaiting_confirmation" ? '<p class="hint">Откройте Telegram и нажмите «✅ Подтвердить». При включённой 2FA потребуется свежий код.</p>' : ""}
      ${status.state === "done" ? '<p class="hint">Обновление установлено. Обновите страницу, если версия ещё старая.</p>' : ""}
      ${retry}
    </section>`;
  }

  function renderUpdateCard() {
    if (state.updateRequest) return renderUpdateProgress();
    const info = state.update;
    let tone = "warn";
    let chip = "не проверено";
    let details = "";
    if (state.updateLoading) {
      chip = "проверяю";
      details = '<p class="hint">Сравниваю установленный commit с веткой main.</p>';
    } else if (info && info.error) {
      tone = "bad";
      chip = "ошибка";
      details = `<p class="hint">${esc(info.error)}</p>`;
    } else if (info) {
      if (info.update_available === true) {
        tone = "warn";
        chip = "есть обновление";
      } else if (info.update_available === false) {
        tone = "ok";
        chip = "актуально";
      } else {
        chip = "не сравнить";
      }
      details = `<div class="kv">
        <div class="kv-row"><span>${t("Установлено", "Installed")}</span><strong>${esc(info.current_version || "—")} · ${esc(info.current_sha || "—")}</strong></div>
        <div class="kv-row"><span>${t("В main", "In main")}</span><strong>${esc(info.remote_version || "—")} · ${esc(info.remote_sha || "—")}</strong></div>
        ${info.remote_date ? `<div class="kv-row"><span>${t("Последний commit", "Latest commit")}</span><strong>${esc(info.remote_date)}</strong></div>` : ""}
      </div>
      ${info.remote_message ? `<p class="hint">${esc(info.remote_message)}</p>` : ""}
      <p class="hint">${t("Обновление запускается из webapp, но подтверждается в Telegram. Так привилегированное действие не покидает бота.", "The update is requested in the webapp but confirmed in Telegram, so the privileged action stays in the bot.")}</p>`;
    } else {
      details = `<p class="hint">${t("Проверьте, есть ли новая версия VPSentra в main.", "Check whether a new VPSentra version is available in main.")}</p>`;
    }
    const install = info && info.update_available === true
      ? `<button class="primary" type="button" data-request-update ${state.updateRequesting ? "disabled" : ""}>${state.updateRequesting ? "Запрашиваю…" : "⬆️ Обновить через бота"}</button>`
      : "";
    return `<section class="card update-card" id="update-card">
      <div class="card-head"><h2>Обновления VPSentra</h2><span class="chip ${tone}">${esc(chip)}</span></div>
      ${details}
      ${install}
      <button class="ghost" type="button" data-check-update ${state.updateLoading ? "disabled" : ""}>${state.updateLoading ? "Проверяю…" : "Проверить обновления"}</button>
    </section>`;
  }

  function refreshUpdateCard() {
    const card = $("update-card");
    if (card) card.outerHTML = renderUpdateCard();
  }

  const UPDATE_STATE_LABELS = {
    queued: ["В очереди", "Queued"],
    awaiting_confirmation: ["Ждёт подтверждения", "Awaiting confirmation"],
    running: ["Выполняется", "Running"],
    installing: ["Установка", "Installing"],
    done: ["Готово", "Done"],
    failed: ["Ошибка", "Failed"],
    cancelled: ["Отменено", "Cancelled"],
    expired: ["Истекло", "Expired"],
    unknown: ["Неизвестно", "Unknown"],
  };

  function updateStateLabel(value) {
    const pair = UPDATE_STATE_LABELS[value];
    return pair ? t(pair[0], pair[1]) : String(value || "—");
  }

  function updateStateTone(value) {
    if (value === "done") return "ok";
    if (["failed", "cancelled", "expired", "unknown"].includes(value)) return "bad";
    return "warn";
  }

  function updateCenterRow(item) {
    const progress = Math.round(clamp(Number(item.progress) || 0));
    const current = item.current_version || "—";
    const target = item.target_version || "—";
    const stage = item.stage || updateStateLabel(item.state);
    const cancel = item.cancellable
      ? `<button class="link-button" type="button" data-cancel-update="${esc(item.id)}"${state.updateCancelling === item.id ? " disabled" : ""}>${t("Отменить", "Cancel")}</button>`
      : "";
    return `<div class="list-row">
      <div class="row-main">
        <span class="row-title">${esc(stage)} <span class="hint">${esc(item.id)}</span></span>
        <span class="row-sub">${esc(updateStateLabel(item.state))} · ${progress}% · ${esc(current)} → ${esc(target)}</span>
        <span class="row-sub">${esc(t("Создан", "Created"))} ${esc(auditTime(item.created_at))} · ${esc(t("Обновлён", "Updated"))} ${esc(auditTime(item.updated_at))}</span>
      </div>
      <span class="chip ${updateStateTone(item.state)}">${esc(updateStateLabel(item.state))}</span>
      ${cancel}
    </div>`;
  }

  function renderUpdateCenter() {
    const data = state.updateCenter;
    let body = "";
    if (state.updateCenterLoading && !data) {
      body = `<div class="hint">${t("Загрузка…", "Loading…")}</div>`;
    } else if (state.updateCenterError && !data) {
      body = `<p class="hint">${esc(state.updateCenterError)}</p><button class="link-button" type="button" data-refresh-update-center>${t("Повторить", "Retry")}</button>`;
    } else if (!data || !data.length) {
      body = `<div class="hint">${t("Запросов обновления пока нет.", "No update requests yet.")}</div>`;
    } else {
      body = `<div class="list">${data.map(updateCenterRow).join("")}</div>`;
    }
    const refresh = state.updateCenterLoading
      ? t("Обновляю…", "Refreshing…")
      : t("Обновить", "Refresh");
    return `<section class="card" id="update-center">
      <div class="card-head"><h2>${t("Центр обновлений", "Update center")}</h2><button class="link-button" type="button" data-refresh-update-center${state.updateCenterLoading ? " disabled" : ""}>${refresh}</button></div>
      <p class="hint">${t("Последние запросы из Mini App. Отменить можно только до подтверждения в Telegram.", "Recent requests from the Mini App. Cancel is available only before confirmation in Telegram.")}</p>
      ${state.updateCenterError && data ? `<p class="hint">${esc(state.updateCenterError)}</p>` : ""}
      ${body}
    </section>`;
  }

  function refreshUpdateCenter() {
    const card = $("update-center");
    if (card) card.outerHTML = renderUpdateCenter();
  }

  async function loadUpdateCenter(force = false) {
    if (state.updateCenterLoading) return;
    if (!force && state.updateCenter && Date.now() - state.updateCenterAt < 30000) return;
    state.updateCenterLoading = true;
    state.updateCenterError = "";
    refreshUpdateCenter();
    try {
      state.updateCenter = await api("/api/update/requests?limit=10");
      state.updateCenterAt = Date.now();
    } catch (error) {
      state.updateCenterError = error.message || t("Не удалось загрузить центр обновлений", "Could not load the update center");
    } finally {
      state.updateCenterLoading = false;
      refreshUpdateCenter();
    }
  }

  function cancelUpdateRequest(id) {
    const requestId = String(id || "");
    if (!requestId || state.updateCancelling) return;
    const proceed = () => { doCancelUpdateRequest(requestId); };
    const question = t("Отменить запрос на обновление?", "Cancel the update request?");
    if (tg && typeof tg.showConfirm === "function") {
      tg.showConfirm(question, (confirmed) => { if (confirmed) proceed(); });
      return;
    }
    if (window.confirm(question)) proceed();
  }

  async function doCancelUpdateRequest(requestId) {
    state.updateCancelling = requestId;
    refreshUpdateCenter();
    try {
      const result = await api("/api/update/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: requestId }),
      });
      if (state.updateRequest === requestId) {
        state.updateRequest = "";
        state.updateStatus = { state: result.state || "cancelled", progress: 0, stage: t("Отменено", "Cancelled") };
        saveUpdateRequest("");
      }
      showToast(t("Запрос обновления отменён", "Update request cancelled"));
      await loadUpdateCenter(true);
    } catch (error) {
      showToast(error.message || t("Не удалось отменить запрос", "Could not cancel the request"));
      await loadUpdateCenter(true);
    } finally {
      state.updateCancelling = "";
      if (state.active === "help") render(true);
      else refreshUpdateCenter();
    }
  }

  async function loadUpdate(force = false, refresh = false) {
    if (state.updateLoading) return;
    if (!force && state.update && Date.now() - state.updateAt < 60000) return;
    state.updateLoading = true;
    refreshUpdateCard();
    try {
      state.update = await api(refresh ? "/api/update?force=1" : "/api/update");
    } catch (error) {
      state.update = { error: error.message || "Не удалось проверить обновления." };
    } finally {
      state.updateAt = Date.now();
      state.updateLoading = false;
      refreshUpdateCard();
    }
  }

  async function requestUpdate() {
    const terminal = state.updateStatus && ["failed", "cancelled", "expired", "unknown"].includes(state.updateStatus.state);
    if (state.updateRequesting || (state.updateRequest && !terminal)) return;
    if (terminal) {
      state.updateRequest = "";
      state.updateStatus = null;
      saveUpdateRequest("");
    }
    state.updateRequesting = true;
    refreshUpdateCard();
    try {
      const response = await api("/api/update/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      state.updateRequest = response.id;
      state.updateStatus = response;
      saveUpdateRequest(response.id);
      startUpdatePolling();
      loadUpdateCenter(true);
    } catch (error) {
      showToast(error.message || "Не удалось запросить обновление");
    } finally {
      state.updateRequesting = false;
      refreshUpdateCard();
    }
  }

  function startUpdatePolling() {
    if (state.updateTimer) clearTimeout(state.updateTimer);
    const poll = async () => {
      if (!state.updateRequest) return;
      try {
        const status = await api(`/api/update/status?request=${encodeURIComponent(state.updateRequest)}`);
        state.updateStatus = status;
        refreshUpdateCard();
        if (status.state === "done") {
          saveUpdateRequest("");
          state.update = {
            ...(state.update || {}),
            update_available: false,
            current_version: status.target_version || (state.update || {}).remote_version || "новая",
          };
          state.updateRequest = "";
          refreshUpdateCard();
          setTimeout(() => loadUpdate(true, true), 1200);
          return;
        }
        if (["failed", "cancelled", "expired", "unknown"].includes(status.state)) {
          return;
        }
      } catch (_) { /* webapp мог перезапускаться, продолжаем опрос */ }
      state.updateTimer = setTimeout(poll, 2000);
    };
    poll();
  }

  function ttlLabel(seconds) {
    const value = Number(seconds) || 0;
    if (value >= 86400) return t("24 часа", "24 hours");
    if (value >= 28800) return t("8 часов", "8 hours");
    if (value >= 3600) return t("1 час", "1 hour");
    return t("15 минут", "15 minutes");
  }

  function diagBool(value) {
    return value ? t("включено", "on") : t("выключено", "off");
  }

  function renderReportCard() {
    return `<section class="card">
      <div class="card-head"><h2>${t("Отчёт для поддержки", "Support report")}</h2><span class="chip">JSON / CSV</span></div>
      <p class="hint">${t("Выгружает состояние системы, аудит, алерты, inbound'ы и подписки. Telegram ID маскируются, секреты вычищаются.", "Exports system state, audit, alerts, inbounds and subscriptions. Telegram IDs are masked, secrets are scrubbed.")}</p>
      <div class="toolbar export-row">
        <button class="ghost" type="button" data-report="json"${state.reportLoading ? " disabled" : ""}>${state.reportLoading === "json" ? t("Готовлю…", "Preparing…") : "⬇️ JSON"}</button>
        <button class="ghost" type="button" data-report="csv"${state.reportLoading ? " disabled" : ""}>${state.reportLoading === "csv" ? t("Готовлю…", "Preparing…") : "⬇️ CSV"}</button>
      </div>
    </section>`;
  }

  function renderDiagnostics() {
    const d = state.diagnostics;
    if (!d) {
      return emptyState(
        t("Диагностика недоступна", "Diagnostics unavailable"),
        t("Нет данных о настройках. Обновите приложение.", "No settings data. Refresh the app."),
      );
    }
    const th = d.thresholds || {};
    const checks = d.checks || {};
    const alerts = d.alerts || {};
    const row = (label, value) => `<div class="kv-row"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`;
    const trafficOn = Number(alerts.inbound_traffic_warn_gb) > 0;
    const quiet = alerts.quiet_start && alerts.quiet_end
      ? `${alerts.quiet_start}–${alerts.quiet_end}`
      : t("выключены", "off");
    return [
      renderHero(
        "ok",
        t("Диагностика", "Diagnostics"),
        t("Безопасное подмножество настроек, без токенов и секретов.", "A safe subset of settings, without tokens or secrets."),
        true,
      ),
      `<section class="card"><div class="card-head"><h2>${t("Пороги алертов", "Alert thresholds")}</h2></div><div class="kv">
        ${row("CPU", `${th.cpu_warn}% / ${th.cpu_crit}%`)}
        ${row("RAM", `${th.mem_warn}% / ${th.mem_crit}%`)}
        ${row(t("Диск", "Disk"), `${th.disk_warn}% / ${th.disk_crit}%`)}
        ${row(t("Подписки истекают, дн.", "Subscriptions expire, days"), d.expiring_soon_days)}
      </div></section>`,
      `<section class="card"><div class="card-head"><h2>${t("Проверки", "Checks")}</h2></div><div class="kv">
        ${row("TLS", diagBool(checks.tls))}
        ${row("TLS hosts", (checks.tls_hosts || []).join(", ") || "—")}
        ${row("HTTP", String(checks.http_urls || 0))}
        ${row("DNS", (checks.dns_hosts || []).join(", ") || "—")}
        ${row(t("Свежесть бэкапа", "Backup freshness"), `${checks.backup_max_age_h} ч`)}
        ${row("SMART", diagBool(checks.smart))}
      </div></section>`,
      `<section class="card"><div class="card-head"><h2>${t("Уведомления", "Notifications")}</h2></div><div class="kv">
        ${row(t("Тихие часы", "Quiet hours"), quiet)}
        ${row(t("Эскалация", "Escalation"), Number(alerts.escalate_minutes) > 0 ? `${alerts.escalate_minutes} ${t("мин", "min")}` : t("выключена", "off"))}
        ${row("Recovery", diagBool(alerts.notify_recovery))}
        ${row(t("Трафик inbound", "Inbound traffic"), trafficOn ? `${alerts.inbound_traffic_warn_gb} / ${alerts.inbound_traffic_crit_gb} ${t("ГБ", "GB")}` : t("выключен", "off"))}
        ${row("Heartbeat", diagBool(d.heartbeat))}
      </div></section>`,
      `<section class="card"><div class="card-head"><h2>${t("Панель и обновления", "Panel and updates")}</h2></div><div class="kv">
        ${row(t("Тип панели", "Panel type"), d.panel_type)}
        ${row("API", diagBool(d.panel_enabled))}
        ${row("TLS verify", diagBool(d.panel_verify_tls))}
        ${row(t("Проверка обновлений", "Update check"), `${Math.round(Number(d.update_check_interval || 0) / 3600)} ч`)}
      </div></section>`,
      renderReportCard(),
      state.terminalOrigin ? renderTerminalAdminCard() : "",
    ].join("");
  }

  function renderTerminalAdminCard() {
    return `<section class="card">
      <div class="card-head"><h2>${t("Терминал сервера", "Server terminal")}</h2><button class="link-button" type="button" data-refresh-terminal${state.terminalAdminLoading ? " disabled" : ""}>${state.terminalAdminLoading ? t("Обновляю…", "Refreshing…") : t("Обновить", "Refresh")}</button></div>
      <div id="terminal-admin-body">${terminalAdminBodyHtml()}</div>
    </section>`;
  }

  function terminalAdminBodyHtml() {
    const data = state.terminalAdmin;
    if (state.terminalAdminLoading && !data) {
      return `<div class="hint">${t("Загрузка…", "Loading…")}</div>`;
    }
    if (state.terminalAdminError && !data) {
      return emptyState(
        t("Терминал недоступен", "Terminal unavailable"),
        state.terminalAdminError,
        `<button class="primary" type="button" data-refresh-terminal>${t("Повторить", "Retry")}</button>`,
      );
    }
    const sessions = (data && Array.isArray(data.sessions)) ? data.sessions : [];
    const audit = (data && Array.isArray(data.audit)) ? data.audit : [];
    const sessionRows = sessions.length ? sessions.map((item) => {
      const id = String(item.id || "");
      const opened = auditTime(item.opened_at);
      const age = Number(item.age || 0);
      return `<div class="list-row">
        <span class="dot ${item.root ? "warn" : "ok"}"></span>
        <div class="row-main">
          <span class="row-title">${esc(item.telegram_id || "—")}${item.root ? ` · ${esc(t("root", "root"))}` : ""}</span>
          <span class="row-sub">${esc(t("Открыта", "Opened"))} ${esc(opened)} · ${esc(item.client || "—")}${age > 0 ? ` · ${Math.round(age)} ${esc(t("сек", "s"))}` : ""}</span>
        </div>
        <button class="ghost" type="button" data-terminate-session="${esc(id)}"${state.terminalTerminating === id ? " disabled" : ""}>${state.terminalTerminating === id ? t("Завершаю…", "Terminating…") : t("Завершить", "Terminate")}</button>
      </div>`;
    }).join("") : `<p class="hint">${t("Активных сессий нет.", "No active sessions.")}</p>`;
    const auditRowsHtml = audit.length ? audit.map((item) => {
      const subline = [item.telegram_id || "—", item.result ? auditPreview(item.result) : ""]
        .filter(Boolean)
        .join(" · ");
      return `<div class="list-row">
        <span class="dot ${item.ok ? "ok" : "bad"}"></span>
        <div class="row-main">
          <span class="row-title">${esc(auditActionLabel(item.action))}</span>
          <span class="row-sub">${esc(subline)}</span>
        </div>
        <span class="chip ${item.ok ? "ok" : "bad"}">${esc(auditTime(item.ts))}</span>
      </div>`;
    }).join("") : `<p class="hint">${t("Записей терминала нет.", "No terminal entries.")}</p>`;
    return `${state.terminalAdminError && data ? `<p class="hint">${esc(state.terminalAdminError)}</p>` : ""}
      <h3>${t("Активные сессии", "Active sessions")}</h3>
      <div class="list">${sessionRows}</div>
      <h3>${t("Журнал терминала", "Terminal audit")}</h3>
      <div class="list">${auditRowsHtml}</div>`;
  }

  function renderTerminalAdminBody() {
    const body = $("terminal-admin-body");
    if (!body) return;
    body.innerHTML = terminalAdminBodyHtml();
    const refresh = view.querySelector("[data-refresh-terminal]");
    if (refresh && state.terminalAdminLoading) refresh.disabled = true;
  }

  async function loadTerminalAdmin(force = false) {
    if (!state.terminalOrigin || state.terminalAdminLoading) return;
    if (!force && state.terminalAdmin && Date.now() - state.terminalAdminAt < 15000) return;
    state.terminalAdminLoading = true;
    const token = ++state.terminalAdminToken;
    renderTerminalAdminBody();
    try {
      const [sessionsPayload, auditPayload] = await Promise.all([
        api("/api/terminal/sessions"),
        api("/api/terminal/audit?limit=20"),
      ]);
      if (token !== state.terminalAdminToken || state.active !== "diag") return;
      state.terminalAdmin = {
        sessions: (sessionsPayload && sessionsPayload.sessions) || [],
        audit: (auditPayload && auditPayload.entries) || [],
      };
      state.terminalAdminError = "";
      state.terminalAdminAt = Date.now();
    } catch (error) {
      if (token !== state.terminalAdminToken || state.active !== "diag") return;
      state.terminalAdminError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Терминал недоступен", "Terminal unavailable"));
    } finally {
      if (token === state.terminalAdminToken) {
        state.terminalAdminLoading = false;
        renderTerminalAdminBody();
      }
    }
  }

  function terminateTerminalSession(id) {
    if (!id || state.terminalTerminating) return;
    const question = t("Завершить терминальную сессию?", "Terminate terminal session?");
    const proceed = () => { doTerminateTerminalSession(id); };
    if (tg && typeof tg.showConfirm === "function") {
      tg.showConfirm(question, (confirmed) => { if (confirmed) proceed(); });
    } else if (window.confirm(question)) {
      proceed();
    }
  }

  async function doTerminateTerminalSession(id) {
    if (!id || state.terminalTerminating) return;
    state.terminalTerminating = String(id);
    renderTerminalAdminBody();
    try {
      await api("/api/terminal/sessions/terminate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      showToast(t("Сессия терминала завершена", "Terminal session terminated"));
      state.terminalAdminAt = 0;
      await loadTerminalAdmin(true);
    } catch (error) {
      showToast(error.message || t("Не удалось завершить сессию", "Could not terminate session"));
    } finally {
      state.terminalTerminating = "";
      renderTerminalAdminBody();
    }
  }

  function renderMaintenance() {
    const info = state.sessionInfo;
    const left = info ? Math.max(0, Math.round(Number(info.seconds_left) || 0)) : 0;
    const choices = (info && info.ttl_choices ? info.ttl_choices : [900, 3600, 28800, 86400]);
    const options = choices.map((value) => `<option value="${value}"${left && value >= left ? " selected" : ""}>${ttlLabel(value)}</option>`).join("");
    return renderHero("ok", t("Обслуживание", "Maintenance"), t("Сессия Mini App и безопасность доступа.", "Mini App session and access security.")) +
      `<section class="card">
        <div class="card-head"><h2>${t("Сессия", "Session")}</h2><span class="chip ${left > 0 ? "ok" : "warn"}">${left > 0 ? `${left} ${t("сек", "s")}` : t("истекла", "expired")}</span></div>
        <p class="hint">${t("Ограниченная сессия: выберите, сколько она будет действовать после применения.", "Limited session: choose how long it should remain valid after applying.")}</p>
        <div class="toolbar"><div class="select"><label class="sr-only" for="session-ttl">${t("Срок сессии", "Session duration")}</label><select id="session-ttl">${options}</select></div>
        <button class="primary" type="button" data-session-save ${state.sessionSaving ? "disabled" : ""}>${state.sessionSaving ? t("Сохраняю…", "Saving…") : t("Применить", "Apply")}</button></div>
        <p class="hint">${t("После истечения cookie нужно снова открыть Mini App из Telegram.", "When the cookie expires, open the Mini App from Telegram again.")}</p>
      </section>` +
      `<section class="card">
        <div class="card-head"><h2>${t("Активные сессии", "Active sessions")}</h2><button class="link-button" type="button" data-refresh-webapp-sessions${state.webappSessionsLoading ? " disabled" : ""}>${state.webappSessionsLoading ? t("Обновляю…", "Refreshing…") : t("Обновить", "Refresh")}</button></div>
        <div id="webapp-sessions-body">${webappSessionsBodyHtml()}</div>
      </section>` +
      `<section class="card">
        <div class="card-head"><h2>${t("Бэкап и восстановление", "Backup and restore")}</h2></div>
        <p class="hint">${t("Экспорт state.db и настроек в зашифрованный файл. Конфигурацию после восстановления нужно сверить вручную.", "Export state.db and settings to an encrypted file. Review configuration manually after restore.")}</p>
        <div class="toolbar"><div class="search"><label class="sr-only" for="backup-passphrase">${t("Пароль бэкапа", "Backup passphrase")}</label><input id="backup-passphrase" type="password" autocomplete="new-password" placeholder="${t("Пароль бэкапа", "Backup passphrase")}" value="${esc(state.backupPassphrase)}"></div></div>
        <div class="toolbar"><div class="select"><label class="sr-only" for="backup-delivery">${t("Куда сохранить", "Save to")}</label><select id="backup-delivery">
          <option value="download">${t("Скачать файл", "Download file")}</option>
          <option value="clipboard">${t("В буфер обмена", "Copy to clipboard")}</option>
          <option value="screen">${t("Показать текст", "Show text")}</option>
          <option value="telegram">${t("Отправить в Telegram", "Send to Telegram")}</option>
          <option value="s3">${t("Загрузить в S3", "Upload to S3")}</option>
        </select></div></div>
        <div class="toolbar backup-actions">
          <button class="ghost" type="button" data-backup-export${state.backupBusy ? " disabled" : ""}>${state.backupBusy === "export" ? t("Готовлю…", "Preparing…") : t("Создать бэкап", "Create backup")}</button>
          <label class="ghost file-button"><span id="backup-file-name">${state.backupFile ? esc(state.backupFile.name) : t("Выбрать файл", "Choose file")}</span><input id="backup-file" type="file" accept=".json,application/json" hidden></label>
          <button class="ghost" type="button" data-backup-dry-run${state.backupBusy ? " disabled" : ""}>${state.backupBusy === "dry" ? t("Проверяю…", "Checking…") : t("Проверить", "Check")}</button>
          <button class="primary" type="button" data-backup-import${state.backupBusy ? " disabled" : ""}>${state.backupBusy === "import" ? t("Восстанавливаю…", "Restoring…") : t("Восстановить", "Restore")}</button>
        </div>
        <div id="backup-result">${backupResultHtml()}</div>
      </section>` +
      `<section class="card"><div class="card-head"><h2>${t("Выход", "Sign out")}</h2></div><p class="hint">${t("Завершает текущую сессию в этом браузере.", "Ends the current session in this browser.")}</p><button class="ghost" type="button" data-session-logout>${t("Выйти", "Sign out")}</button></section>`;
  }

  function webappSessionsBodyHtml() {
    const data = state.webappSessions;
    if (state.webappSessionsLoading && !data) {
      return `<div class="hint">${t("Загрузка…", "Loading…")}</div>`;
    }
    if (state.webappSessionsError && !data) {
      return emptyState(
        t("Не удалось загрузить сессии", "Could not load sessions"),
        state.webappSessionsError,
        `<button class="primary" type="button" data-refresh-webapp-sessions>${t("Повторить", "Retry")}</button>`,
      );
    }
    const sessions = (data && Array.isArray(data.sessions)) ? data.sessions : [];
    const rows = sessions.length ? sessions.map((item) => {
      const id = String(item.id || "");
      return `<div class="list-row">
        <span class="dot ${item.current ? "ok" : ""}"></span>
        <div class="row-main">
          <span class="row-title">${esc(item.user_agent || "—")}${item.current ? ` · ${esc(t("текущая", "current"))}` : ""}</span>
          <span class="row-sub">${esc(t("Открыта", "Opened"))} ${esc(auditTime(item.created_at))} · ${esc(t("Была", "Last seen"))} ${esc(auditTime(item.last_seen))}${item.client_ip ? ` · ${esc(item.client_ip)}` : ""}</span>
        </div>
        <button class="ghost" type="button" data-revoke-webapp-session="${esc(id)}"${state.webappSessionRevoking === id ? " disabled" : ""}>${state.webappSessionRevoking === id ? t("Завершаю…", "Terminating…") : t("Завершить", "Terminate")}</button>
      </div>`;
    }).join("") : `<p class="hint">${t("Активных сессий нет.", "No active sessions.")}</p>`;
    return `${state.webappSessionsError && data ? `<p class="hint">${esc(state.webappSessionsError)}</p>` : ""}
      <div class="list">${rows}</div>`;
  }

  function renderWebappSessionsBody() {
    const body = $("webapp-sessions-body");
    if (!body) return;
    body.innerHTML = webappSessionsBodyHtml();
    const refresh = view.querySelector("[data-refresh-webapp-sessions]");
    if (refresh && state.webappSessionsLoading) refresh.disabled = true;
  }

  async function loadWebappSessions(force = false) {
    if (state.webappSessionsLoading) return;
    if (!force && state.webappSessions && Date.now() - state.webappSessionsAt < 15000) return;
    state.webappSessionsLoading = true;
    const token = ++state.webappSessionsToken;
    renderWebappSessionsBody();
    try {
      const payload = await api("/api/sessions");
      if (token !== state.webappSessionsToken || state.active !== "maintenance") return;
      state.webappSessions = payload;
      state.webappSessionsError = "";
      state.webappSessionsAt = Date.now();
    } catch (error) {
      if (token !== state.webappSessionsToken || state.active !== "maintenance") return;
      state.webappSessionsError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Не удалось загрузить сессии", "Could not load sessions"));
    } finally {
      if (token === state.webappSessionsToken) {
        state.webappSessionsLoading = false;
        renderWebappSessionsBody();
      }
    }
  }

  function revokeWebappSession(id) {
    if (!id || state.webappSessionRevoking) return;
    const question = t("Завершить эту сессию Mini App?", "Terminate this Mini App session?");
    const proceed = () => { doRevokeWebappSession(id); };
    if (tg && typeof tg.showConfirm === "function") {
      tg.showConfirm(question, (confirmed) => { if (confirmed) proceed(); });
    } else if (window.confirm(question)) {
      proceed();
    }
  }

  async function doRevokeWebappSession(id) {
    if (!id || state.webappSessionRevoking) return;
    const sessions = (state.webappSessions && state.webappSessions.sessions) || [];
    const wasCurrent = sessions.some((item) => item.id === id && item.current);
    state.webappSessionRevoking = String(id);
    renderWebappSessionsBody();
    try {
      await api("/api/sessions/revoke", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      showToast(t("Сессия завершена", "Session terminated"));
      if (wasCurrent) {
        location.reload();
        return;
      }
      state.webappSessions = {
        ...state.webappSessions,
        sessions: sessions.filter((item) => item.id !== id),
      };
      state.webappSessions.count = state.webappSessions.sessions.length;
      state.webappSessionsAt = 0;
      await loadWebappSessions(true);
    } catch (error) {
      showToast(error.message || t("Не удалось завершить сессию", "Could not terminate session"));
    } finally {
      state.webappSessionRevoking = "";
      renderWebappSessionsBody();
    }
  }

  function backupResultHtml() {
    const result = state.backupResult;
    if (!result) {
      return `<p class="hint">${t("Бэкап шифруется паролем: без него восстановить данные нельзя.", "The backup is encrypted with a passphrase: without it the data cannot be restored.")}</p>`;
    }
    if (result.error) return `<p class="hint">${esc(result.error)}</p>`;
    if (result.kind === "export") {
      const labels = {
        download: t("Файл скачан", "File downloaded"),
        s3: t("Загружено в S3", "Uploaded to S3"),
        telegram: t("Отправлено в Telegram", "Sent to Telegram"),
      };
      const label = labels[result.delivery] || "";
      return `<p class="hint">${esc(label)}: ${esc(result.filename)} · ${esc(result.size)} ${esc(t("байт", "bytes"))}${result.destination ? ` · ${esc(result.destination)}` : ""}</p>`;
    }
    if (result.kind === "text") {
      return `<p class="hint">${esc(result.note || "")}</p><textarea class="backup-text" readonly rows="4">${esc(result.text)}</textarea>`;
    }
    const entries = result.entries || [];
    const rows = entries.length
      ? entries.map((item) => `<div class="list-row"><div class="row-main"><span class="row-title">${esc(item.key)}</span><span class="row-sub">${esc(item.was)} → ${esc(item.now)}</span></div></div>`).join("")
      : `<p class="hint">${t("Отличий в конфигурации нет.", "No configuration differences.")}</p>`;
    const counts = result.counts || {};
    const summary = Object.keys(counts).map((key) => `${esc(key)}: ${esc(String(counts[key]))}`).join(" · ");
    if (result.kind === "import" && result.queued) {
      const note = result.note || t("Восстановление передано боту. Он применит состояние к своей базе в течение нескольких секунд.", "Restore sent to the bot. It will apply the state to its database within a few seconds.");
      return `<p class="hint">${esc(note)}${summary ? ` · ${summary}` : ""}</p><div class="list">${rows}</div>`;
    }
    return `<p class="hint">${result.restored ? esc(t("Состояние восстановлено.", "State restored.")) : esc(t("Проверка прошла: изменения не применены.", "Check passed: no changes applied."))}${summary ? ` · ${summary}` : ""}</p><div class="list">${rows}</div>`;
  }

  function stopBackupPoll() {
    if (backupPollTimer) clearTimeout(backupPollTimer);
    backupPollTimer = 0;
  }

  async function pollBackupRestore(id, attempt = 0) {
    stopBackupPoll();
    if (!id) return;
    let status = null;
    try {
      status = await api(`/api/backup/import/status?id=${encodeURIComponent(id)}`);
    } catch (_) {
      status = null;
    }
    if (!state.backupResult || state.backupResult.id !== id) return;
    if (status && status.state === "done") {
      state.backupResult = {
        ...state.backupResult,
        queued: false,
        restored: true,
        state: "done",
        note: "",
        counts: status.applied || state.backupResult.counts,
      };
      renderBackupResult();
      showToast(t("Состояние восстановлено", "State restored"));
      await loadWebappSessions(true);
      return;
    }
    if (status && (status.state === "failed" || status.state === "unknown")) {
      state.backupResult = {
        ...state.backupResult,
        queued: false,
        restored: false,
        state: status.state,
        error: status.detail || t("Не удалось восстановить бэкап", "Could not restore backup"),
      };
      renderBackupResult();
      return;
    }
    if (status) {
      state.backupResult = {
        ...state.backupResult,
        state: status.state || "queued",
        note: status.detail || state.backupResult.note || "",
      };
      renderBackupResult();
    }
    if (attempt < 20) {
      backupPollTimer = setTimeout(() => { pollBackupRestore(id, attempt + 1); }, 1500);
    }
  }

  function renderBackupResult() {
    const box = $("backup-result");
    if (box) box.innerHTML = backupResultHtml();
    const buttons = view.querySelectorAll("[data-backup-export], [data-backup-dry-run], [data-backup-import]");
    buttons.forEach((button) => { button.disabled = Boolean(state.backupBusy); });
  }

  function backupRequest() {
    const passphrase = state.backupPassphrase;
    if (!passphrase || passphrase.length < 8) {
      showToast(t("Пароль бэкапа: минимум 8 символов.", "Backup passphrase: at least 8 characters."));
      return null;
    }
    return { passphrase };
  }

  async function exportBackup() {
    const request = backupRequest();
    if (!request || state.backupBusy) return;
    stopBackupPoll();
    const selector = $("backup-delivery");
    request.delivery = (selector && selector.value) || "download";
    state.backupBusy = "export";
    renderBackupResult();
    try {
      const payload = await api("/api/backup/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request),
      });
      if (request.delivery === "download") {
        downloadFile(payload.filename, payload.content, "application/json");
        state.backupResult = {
          kind: "export",
          delivery: request.delivery,
          filename: payload.filename,
          size: payload.size,
        };
      } else if (request.delivery === "clipboard") {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(payload.content);
          state.backupResult = {
            kind: "text",
            note: t("Зашифрованный бэкап скопирован в буфер обмена.", "Encrypted backup copied to clipboard."),
            text: payload.content.slice(0, 4000),
          };
        } else {
          state.backupResult = {
            kind: "text",
            note: t("Буфер недоступен — скопируйте текст вручную.", "Clipboard unavailable — copy the text manually."),
            text: payload.content,
          };
        }
      } else if (request.delivery === "screen") {
        state.backupResult = {
          kind: "text",
          note: t("Зашифрованный бэкап (первые 4000 символов).", "Encrypted backup (first 4000 characters)."),
          text: payload.content.slice(0, 4000),
        };
      } else {
        state.backupResult = {
          kind: "export",
          delivery: request.delivery,
          filename: payload.filename,
          size: payload.size,
          destination: payload.destination || "",
        };
      }
      showToast(t("Бэкап готов", "Backup ready"));
    } catch (error) {
      state.backupResult = { error: error.message || t("Не удалось создать бэкап", "Could not create backup") };
    } finally {
      state.backupBusy = "";
      renderBackupResult();
    }
  }

  async function doImportBackup(dryRun) {
    const request = backupRequest();
    if (!request || !state.backupFile || state.backupBusy) return;
    stopBackupPoll();
    state.backupBusy = dryRun ? "dry" : "import";
    renderBackupResult();
    try {
      const payload = await api("/api/backup/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          passphrase: request.passphrase,
          data: state.backupFile.content,
          dry_run: dryRun,
          confirm: !dryRun,
        }),
      });
      if (!dryRun && payload.queued) {
        state.backupResult = {
          kind: "import",
          restored: false,
          queued: true,
          id: payload.id || "",
          state: payload.state || "queued",
          counts: payload.counts || {},
          entries: payload.config_diff || [],
        };
        showToast(t("Восстановление передано боту", "Restore sent to the bot"));
        pollBackupRestore(payload.id || "");
      } else {
        state.backupResult = {
          kind: "import",
          restored: !dryRun,
          counts: dryRun ? payload.counts : payload.applied,
          entries: payload.config_diff || [],
        };
        showToast(dryRun
          ? t("Бэкап проверен", "Backup verified")
          : t("Состояние восстановлено", "State restored"));
        if (!dryRun) await loadWebappSessions(true);
      }
    } catch (error) {
      state.backupResult = { error: error.message || t("Не удалось восстановить бэкап", "Could not restore backup") };
    } finally {
      state.backupBusy = "";
      renderBackupResult();
    }
  }

  function importBackup(dryRun) {
    if (!state.backupFile) {
      showToast(t("Сначала выберите файл бэкапа.", "Choose a backup file first."));
      return;
    }
    if (!dryRun) {
      const question = t("Восстановить состояние? Текущие правила алертов будут заменены.", "Restore state? Current alert rules will be replaced.");
      const proceed = () => { doImportBackup(false); };
      if (tg && typeof tg.showConfirm === "function") {
        tg.showConfirm(question, (confirmed) => { if (confirmed) proceed(); });
      } else if (window.confirm(question)) {
        proceed();
      }
      return;
    }
    doImportBackup(true);
  }

  async function loadSessionInfo() {
    try {
      state.sessionInfo = await api("/api/session/info");
    } catch (_) {
      state.sessionInfo = null;
    }
  }

  async function saveSessionTtl() {
    const select = $("session-ttl");
    if (!select || state.sessionSaving) return;
    state.sessionSaving = true;
    render(true);
    try {
      const data = await api("/api/session/ttl", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ttl: Number(select.value) }),
      });
      state.csrf = (data && data.csrf) || state.csrf;
      await loadSessionInfo();
      showToast(t("Срок сессии обновлён", "Session duration updated"));
    } catch (error) {
      showToast(error.message || t("Не удалось изменить сессию", "Could not update the session"));
    } finally {
      state.sessionSaving = false;
      render(true);
    }
  }

  async function logoutSession() {
    try { await api("/api/session/logout", { method: "POST" }); } catch (_) { /* ignore */ }
    location.reload();
  }

  function renderHelp() {
    const cards = state.lang === "en" ? [
      ["Overview", "Server verdict, CPU/RAM/disk, clients and traffic. The star pins a service; Customize hides extra blocks. Refresh reloads the snapshot."],
      ["Services", "systemd and panel status. If a service is down, open it in the bot and check the journal."],
      ["Panel", "Panel API availability, version and xray state. If the API is not configured, the section says so."],
      ["Traffic and subscriptions", "Inbounds, clients, remaining traffic and expiry. Subscriptions have search and sorting."],
      ["History", "CPU/RAM/disk averages for 24 hours, 7 or 30 days, p95 and peaks."],
      ["Terminal", "Shown only when the web terminal is enabled. It is a separate session; each login asks for a one-time code sent by the bot in Telegram."],
      ["Settings", "All settings are in <code>.env</code>. Change them with <code>sudo vpsentra-menu</code>: sections “Telegram and notifications”, “Panel and access”, “Thresholds and alerts”, “Mini App and terminal”, “Maintenance”. Every prompt explains what the key means and shows an example. Explain a key: <code>vpsentra-menu explain KEY</code>; check without changes: <code>vpsentra-menu check KEY VALUE</code>; change in one command: <code>sudo vpsentra-menu set KEY VALUE</code>, then restart."],
      ["Thresholds and alerts", "CPU, memory, disk and inode have a warning and a critical threshold in percent. A warning is yellow, a critical alert is red. Hysteresis clears an alert only after the metric drops below the threshold; cooldown limits repeats; quiet hours collect warnings into a digest and send critical alerts immediately."],
      ["2FA", "When 2FA is enabled, Mini App login requires a 6-digit code and dangerous bot actions require confirmation. When disabled, TOTP is not requested. Secret and QR: <code>sudo vpsentra-menu totp</code>."],
      ["Bot", "Commands: <code>/status</code>, <code>/subs</code>, <code>/traffic</code>, <code>/history</code>, <code>/maint</code>, <code>/help</code>. Dangerous actions work only in the administrator private chat."],
      ["Updates", "Check for updates here, in the bot Help section, or with <code>sudo vpsentra-menu update-check</code>. Install from the bot or <code>sudo vpsentra-menu update</code>."],
    ] : [
      ["Обзор", "Вердикт по серверу, CPU/RAM/диск, клиенты и трафик. Звёздочка закрепляет службу, «⚙️ Настроить» скрывает лишние блоки. Кнопка «Обновить» перезапрашивает снимок."],
      ["Службы", "Статус systemd-служб и панели. Если служба не работает — откройте её в боте и посмотрите журнал."],
      ["Панель", "Доступность API панели, версия и состояние xray. Если API не настроен, раздел честно скажет об этом."],
      ["Трафик и подписки", "Inbound'ы, клиенты, остаток трафика и сроки подписок. В «Подписках» есть поиск и сортировка."],
      ["История", "Средние CPU/RAM/диска за 24 часа, 7 или 30 дней, p95 и пики."],
      ["Терминал", "Появляется, только если включён веб-терминал. Это отдельная сессия; для входа бот присылает одноразовый код в Telegram."],
      ["Настройки", "Все настройки хранятся в <code>.env</code>. Меняйте их через <code>sudo vpsentra-menu</code>: разделы «Telegram и уведомления», «Панель и доступы», «Пороги и алерты», «Mini App и терминал», «Обслуживание». В каждом пункте написано, что значит ключ, и дан пример. Описание ключа: <code>vpsentra-menu explain KEY</code>; проверка без изменений: <code>vpsentra-menu check KEY VALUE</code>; изменить одной командой: <code>sudo vpsentra-menu set KEY VALUE</code>, затем перезапуск."],
      ["Пороги и алерты", "У CPU, памяти, диска и inode есть порог предупреждения и критический порог в процентах. Предупреждение — жёлтое, критический алерт — красный. Гистерезис снимает алерт только после снижения метрики ниже порога; кулдаун ограничивает повторы; в тихие часы предупреждения копятся в дайджест, а критические алерты приходят сразу."],
      ["2FA", "Если 2FA включена при установке, вход в Mini App требует 6-значный код, а опасные действия в боте — подтверждение. Если 2FA выключена, TOTP не запрашивается нигде. Секрет и QR: <code>sudo vpsentra-menu totp</code>."],
      ["Бот", "Команды: <code>/status</code>, <code>/subs</code>, <code>/traffic</code>, <code>/history</code>, <code>/maint</code>, <code>/help</code>. Опасные действия — только в личке администратора."],
      ["Обновление", "Проверка обновлений доступна здесь, в боте «❓ Помощь» или командой <code>sudo vpsentra-menu update-check</code>; установка — из бота или <code>sudo vpsentra-menu update</code>."],
    ];
    const cardsHtml = cards.map(([title, text], index) => `<details class="card help-card"${index === 0 ? " open" : ""}>
      <summary><h2>${title}</h2><span class="help-chevron" aria-hidden="true">⌄</span></summary>
      <div class="help-body"><p class="hint">${text}</p></div>
    </details>`).join("");
    if (!state.update && !state.updateLoading) setTimeout(() => loadUpdate(false), 0);
    if (!state.updateCenter && !state.updateCenterLoading) setTimeout(() => loadUpdateCenter(false), 0);
    return renderHero("ok", t("Помощь", "Help"), t("Короткая инструкция по разделам Mini App и боту.", "A short guide to Mini App sections and the bot.")) +
      renderUpdateCard() + renderUpdateCenter() + renderReportCard() + cardsHtml;
  }

  function renderServices() {
    const s = state.snapshot;
    const services = orderedServices();
    const active = services.filter((item) => item.active).length;
    const unavailable = s.unavailable && s.unavailable.includes("services");
    let heroTone = "ok";
    let title = "Службы работают";
    let text = `${active} из ${services.length} активны.`;
    if (unavailable) {
      heroTone = "warn";
      title = "Состояние служб недоступно";
      text = "Не удалось прочитать systemd. Проверьте права и журнал VPSentra.";
    } else if (services.some((item) => !item.active)) {
      heroTone = "bad";
      title = "Есть неработающие службы";
      text = "Проверьте статус и журнал проблемных служб.";
    } else if (!services.length) {
      heroTone = "warn";
      title = "Службы не найдены";
      text = "Проверьте список SERVICES в конфигурации.";
    }
    return [
      renderHero(heroTone, title, text, true),
      `<section class="card">
        <div class="card-head"><h2>Все службы</h2><span class="chip ${active === services.length && services.length ? "ok" : "warn"}">${active}/${services.length}</span></div>
        <div class="list">${services.length ? services.map(serviceRow).join("") : '<div class="hint">Список служб пуст.</div>'}</div>
      </section>`,
      renderNotices(s),
    ].join("");
  }

  function renderPanel() {
    const s = state.snapshot;
    const panel = s.panel;
    if (panel.disabled) {
      return emptyState(
        "Панель не подключена",
        "API панели сознательно отключён. VPSentra продолжает наблюдать сервер и службы.",
      );
    }
    const panelTone = !panel.reachable ? "bad" : panel.api_authorized ? "ok" : "warn";
    const title = !panel.reachable ? "Панель недоступна" : panel.api_authorized ? "Панель отвечает" : "API-токен не принят";
    const text = panel.latency_ms != null
      ? `Ответ за ${Math.round(panel.latency_ms)} мс.`
      : "Проверка доступности панели.";
    const errorNotice = panel.error
      ? `<div class="notice bad"><span class="notice-icon">${ICONS.bad}</span><div><strong>Ошибка панели</strong>${esc(panel.error)}</div></div>`
      : "";
    return [
      renderHero(panelTone, title, text, true),
      `<section class="card">
        <div class="card-head"><h2>Состояние API</h2><span class="chip ${panelTone}">${panel.reachable ? "отвечает" : "недоступна"}</span></div>
        <div class="kv">
          <div class="kv-row"><span>HTTP</span><strong>${panel.status_code != null ? esc(panel.status_code) : "—"}</strong></div>
          <div class="kv-row"><span>Задержка</span><strong>${panel.latency_ms != null ? `${Math.round(panel.latency_ms)} мс` : "—"}</strong></div>
          <div class="kv-row"><span>Версия панели</span><strong>${esc(panel.panel_version || "—")}</strong></div>
          <div class="kv-row"><span>xray</span><strong>${esc(panel.xray_version || "—")} · ${esc(panel.xray_state || "—")}</strong></div>
          <div class="kv-row"><span>API-токен</span><strong class="chip ${panel.api_authorized ? "ok" : "warn"}">${panel.api_authorized ? "принят" : "не принят"}</strong></div>
        </div>
      </section>`,
      errorNotice,
    ].filter(Boolean).join("");
  }

  function inboundCard(item) {
    const used = Number(item.up_bytes || 0) + Number(item.down_bytes || 0);
    const total = Number(item.total_bytes || 0);
    const percent = total > 0 ? clamp(used / total * 100) : 0;
    const meter = total > 0
      ? `<div class="meter"><i class="${tone(percent)}" style="width:${percent}%"></i></div>`
      : "";
    return `<div class="usage-card">
      <div class="usage-head">
        <h3>${esc(item.remark || "Без названия")}</h3>
        <span class="chip ${item.enabled ? "" : "warn"}">${esc(`${item.protocol}:${item.port}`)}</span>
      </div>
      <div class="usage-value">${fmtBytes(used)}</div>
      ${meter}
      <div class="row-sub">${fmtNumber(item.clients)} кл.${total > 0 ? ` · лимит ${fmtBytes(total)}` : ""}${item.enabled ? "" : " · отключён"}</div>
    </div>`;
  }

  function renderTrafficDonut(inbounds) {
    const items = inbounds.filter((item) => Number(item.used_bytes) > 0).sort((a, b) => Number(b.used_bytes) - Number(a.used_bytes)).slice(0, 6);
    const total = items.reduce((sum, item) => sum + Number(item.used_bytes || 0), 0);
    if (!items.length || total <= 0) return "";
    const colors = ["#58c7ff", "#45d483", "#f6c453", "#c084fc", "#ff8a65", "#8dd6c5"];
    let offset = 0;
    const circles = items.map((item, index) => {
      const percent = Number(item.used_bytes) / total * 100;
      const length = 2 * Math.PI * 40;
      const segment = length * percent / 100;
      const circle = `<circle cx="50" cy="50" r="40" fill="none" stroke="${colors[index % colors.length]}" stroke-width="14" stroke-dasharray="${segment} ${length - segment}" stroke-dashoffset="${-offset}" transform="rotate(-90 50 50)"></circle>`;
      offset += segment;
      return circle;
    }).join("");
    const legend = items.map((item, index) => `<div class="legend-row"><span class="legend-dot" style="background:${colors[index % colors.length]}"></span><span>${esc(item.remark || "—")}</span><strong>${fmtBytes(item.used_bytes)}</strong></div>`).join("");
    return `<section class="card"><div class="card-head"><h2>${t("Распределение трафика", "Traffic distribution")}</h2><span class="chip">${items.length}</span></div>
      <div class="donut-wrap"><svg class="donut" viewBox="0 0 100 100" role="img" aria-label="Распределение трафика по inbound">${circles}</svg><div class="donut-legend">${legend}</div></div></section>`;
  }

  function formatForecast(days) {
    if (days == null) return "—";
    if (Number(days) <= 0) return t("исчерпан", "depleted");
    return `~${Math.ceil(Number(days))} ${t("дн.", "days")}`;
  }

  function trafficAnalyticsHtml() {
    if (state.trafficError) {
      return emptyState(
        t("Не удалось загрузить аналитику трафика", "Could not load traffic analytics"),
        state.trafficError,
        `<button class="primary" type="button" data-retry>${t("Повторить", "Retry")}</button>`,
      );
    }
    const data = state.trafficData;
    if (!data) {
      return '<div class="skeleton-stack"><div class="skeleton-card"></div><div class="skeleton-card"></div></div>';
    }
    if (!(data.inbounds || []).length && !(data.clients || []).length) {
      return emptyState(
        t("Нет данных о трафике", "No traffic data"),
        t("Данные появятся после первого сбора с панели.", "Data appears after the first panel collection."),
      );
    }
    const s = data.summary || {};
    const itemRow = (item, withParent) => `<div class="list-row">
      <span class="dot ${item.enabled ? "ok" : "warn"}"></span>
      <div class="row-main">
        <span class="row-title">${esc(withParent && item.parent ? `${item.name} · ${item.parent}` : item.name)}</span>
        <span class="row-sub">↑ ${fmtBytes(item.up_bytes)} · ↓ ${fmtBytes(item.down_bytes)} · ${t("Δ за 24 ч", "Δ over 24h")} ${fmtBytes(item.delta_bytes)}${item.growth_percent != null ? ` · ${t("Рост", "Growth")} ${Number(item.growth_percent).toFixed(1)}%` : ""}</span>
      </div>
      <span class="row-meta">${t("Прогноз", "Forecast")}: ${esc(formatForecast(item.forecast_days))}</span>
    </div>`;
    const inbounds = (data.inbounds || []).map((item) => itemRow(item, false)).join("");
    const clients = (data.clients || []).slice(0, 10).map((item) => itemRow(item, true)).join("");
    const grew = (data.grew || []).map((item) => itemRow(item, true)).join("");
    return `<section class="card">
        <div class="card-head"><h2>${t("Динамика за 24 ч", "24h dynamics")}</h2><span class="chip">${esc(`${data.span_hours || 0} ${t("ч", "h")}`)}</span></div>
        <div class="kv">
          <div class="kv-row"><span>↑ / ↓</span><strong>${fmtBytes(s.up_bytes)} / ${fmtBytes(s.down_bytes)}</strong></div>
          <div class="kv-row"><span>${t("Δ за 24 ч", "Δ over 24h")}</span><strong>+${fmtBytes(s.delta_bytes)} (↑ ${fmtBytes(s.delta_up_bytes)} · ↓ ${fmtBytes(s.delta_down_bytes)})</strong></div>
          <div class="kv-row"><span>${t("Суточный темп", "Daily rate")}</span><strong>${fmtBytes(s.daily_bytes)}</strong></div>
        </div>
      </section>
      <section class="card"><div class="card-head"><h2>${t("Inbound'ы за 24 ч", "Inbounds over 24h")}</h2><span class="chip">${(data.inbounds || []).length}</span></div><div class="list">${inbounds || `<div class="hint">${t("Нет данных", "No data")}</div>`}</div></section>
      <section class="card"><div class="card-head"><h2>${t("Кто вырос", "Who grew")}</h2><span class="chip">${(data.grew || []).length}</span></div><div class="list">${grew || `<div class="hint">${t("Нет данных", "No data")}</div>`}</div></section>
      <section class="card"><div class="card-head"><h2>${t("Клиенты за 24 ч", "Clients over 24h")}</h2><span class="chip">${(data.clients || []).length}</span></div><div class="list">${clients || `<div class="hint">${t("Нет данных", "No data")}</div>`}</div></section>`;
  }

  function renderTrafficAnalyticsBody() {
    const box = $("traffic-analytics");
    if (!box) return;
    box.innerHTML = trafficAnalyticsHtml();
  }

  async function loadTraffic() {
    const token = ++state.trafficToken;
    try {
      const data = await api("/api/traffic?hours=48");
      if (token !== state.trafficToken || state.active !== "traffic") return;
      state.trafficData = data;
      state.trafficError = "";
    } catch (error) {
      if (token !== state.trafficToken || state.active !== "traffic") return;
      state.trafficError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Аналитика недоступна", "Analytics unavailable"));
    }
    renderTrafficAnalyticsBody();
  }

  function renderTraffic() {
    const s = state.snapshot;
    const inbounds = s.inbounds || [];
    const subscriptions = s.subscriptions || [];
    const top = [...subscriptions].sort((a, b) => Number(b.used_bytes) - Number(a.used_bytes)).slice(0, 10);
    let inboundsBlock = "";
    if (inbounds.length) {
      inboundsBlock = `<div class="usage-grid">${inbounds.map(inboundCard).join("")}</div>`;
    } else if (s.panel.disabled) {
      inboundsBlock = emptyState("API панели не настроен", "Inbound'ы и подписки доступны после подключения API 3X-UI или Marzban.");
    } else {
      inboundsBlock = emptyState("Inbound'ы не найдены", "Проверьте, что токен панели имеет доступ к списку inbound'ов.");
    }
    const topRows = top.length
      ? top.map((item) => `<div class="list-row">
          <span class="dot ${item.enabled ? "ok" : "warn"}"></span>
          <div class="row-main">
            <span class="row-title">${esc(displayName(item))}</span>
            <span class="row-sub">${esc(item.inbound_remark || "—")}</span>
          </div>
          <span class="row-meta">${fmtBytes(item.used_bytes)}${Number(item.total_bytes) > 0 ? ` / ${fmtBytes(item.total_bytes)}` : ""}</span>
        </div>`).join("")
      : '<div class="hint">Нет данных по клиентам.</div>';
    return [
      `<div class="quick-grid">
        ${renderQuick("Inbound'ы", fmtNumber(inbounds.length))}
        ${renderQuick("Клиенты", fmtNumber(s.active_clients))}
        ${renderQuick("Трафик", fmtBytes(s.total_used_bytes))}
      </div>`,
      inboundsBlock,
      renderTrafficDonut(inbounds),
      `<div id="traffic-analytics">${trafficAnalyticsHtml()}</div>`,
      `<section class="card">
        <div class="card-head"><h2>Топ клиентов</h2><span class="chip">${top.length}</span></div>
        <div class="list">${topRows}</div>
      </section>`,
    ].join("");
  }

  function subscriptionStatus(item) {
    const expired = Number(item.expiry_time_ms) > 0 && Number(item.expiry_time_ms) <= Date.now();
    const depleted = Number(item.total_bytes) > 0 && Number(item.used_bytes) >= Number(item.total_bytes);
    if (expired) return { tone: "bad", label: "Истекла" };
    if (depleted) return { tone: "bad", label: "Лимит" };
    if (!item.enabled) return { tone: "warn", label: "Отключена" };
    return { tone: "ok", label: "Активна" };
  }

  function expiryLabel(item) {
    if (!Number(item.expiry_time_ms)) return "без срока";
    const days = Math.ceil((Number(item.expiry_time_ms) - Date.now()) / 86400000);
    if (days < 0) return `истекла ${formatDate(Number(item.expiry_time_ms))}`;
    if (days === 0) return "истекает сегодня";
    return `${days} дн. · до ${formatDate(Number(item.expiry_time_ms))}`;
  }

  function subRow(item, index) {
    const status = subscriptionStatus(item);
    const used = Number(item.used_bytes || 0);
    const total = Number(item.total_bytes || 0);
    const percent = total > 0 ? clamp(used / total * 100) : 0;
    const daysLeft = Number(item.expiry_time_ms) > 0
      ? Math.ceil((Number(item.expiry_time_ms) - Date.now()) / 86400000)
      : null;
    const expiring = daysLeft !== null && daysLeft >= 0 && daysLeft <= 7;
    const depleted = total > 0 && used >= total;
    const unlimited = total === 0;
    const search = [displayName(item), item.inbound_remark, item.sub_id].join(" ").toLowerCase();
    return `<div class="sub-row clickable" data-search="${esc(search)}" data-sub="${index}"
      data-expiring="${expiring ? 1 : 0}" data-depleted="${depleted ? 1 : 0}"
      data-disabled="${item.enabled ? 0 : 1}" data-unlimited="${unlimited ? 1 : 0}">
      <div class="sub-top">
        <div class="row-main">
          <span class="row-title">${esc(displayName(item))}</span>
          <span class="row-sub">${esc(item.inbound_remark || "—")}${item.sub_id ? ` · ${esc(item.sub_id)}` : ""}</span>
        </div>
        <span class="chip ${status.tone}">${status.label}</span>
      </div>
      ${total > 0 ? `<div class="meter"><i class="${tone(percent)}" style="width:${percent}%"></i></div>` : ""}
      <div class="sub-foot">
        <span>${fmtBytes(used)}${total > 0 ? ` / ${fmtBytes(total)}` : " · без лимита"}</span>
        <span>${esc(expiryLabel(item))} <span class="chevron" aria-hidden="true">›</span></span>
      </div>
    </div>`;
  }

  function sortedSubs(items) {
    const copy = [...items];
    if (state.subsSort === "name") {
      copy.sort((a, b) => displayName(a).localeCompare(displayName(b), "ru"));
    } else if (state.subsSort === "expiry") {
      const value = (item) => Number(item.expiry_time_ms) > 0 ? Number(item.expiry_time_ms) : Number.MAX_SAFE_INTEGER;
      copy.sort((a, b) => value(a) - value(b));
    } else {
      copy.sort((a, b) => Number(b.used_bytes) - Number(a.used_bytes));
    }
    return copy;
  }

  function applySubsFilter() {
    const query = state.subsQuery.trim().toLowerCase();
    const filter = state.subsFilter;
    const rows = [...view.querySelectorAll(".sub-row")];
    let visible = 0;
    for (const row of rows) {
      const data = row.dataset;
      const flagMatch =
        filter === "all" ||
        (filter === "expiring" && data.expiring === "1") ||
        (filter === "depleted" && data.depleted === "1") ||
        (filter === "disabled" && data.disabled === "1") ||
        (filter === "unlimited" && data.unlimited === "1");
      const match = flagMatch && (!query || (data.search || "").includes(query));
      row.hidden = !match;
      if (match) visible += 1;
    }
    const count = $("subs-count");
    if (count) count.textContent = `${visible} из ${rows.length}`;
    const empty = $("subs-empty");
    if (empty) empty.hidden = visible > 0;
  }

  function downloadFile(name, text, mime) {
    const blob = new Blob([text], { type: mime });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function exportSubs(format) {
    const items = state.snapshot ? (state.snapshot.subscriptions || []) : [];
    if (!items.length) {
      showToast("Нет подписок для экспорта");
      return;
    }
    if (format === "json") {
      downloadFile(
        "vpsentra-subs.json",
        JSON.stringify(items, null, 2),
        "application/json",
      );
    } else {
      const header = ["email", "sub_id", "inbound", "enabled", "expiry_time_ms", "used_bytes", "total_bytes", "status"];
      // CSV-инъекция: Excel и Sheets исполняют ячейки с «=», «+», «-», «@».
      const cell = (value) => {
        let text = String(value ?? "");
        if (/^[=+\-@\t\r\n]/.test(text)) text = `'${text}`;
        return `"${text.replace(/"/g, '""')}"`;
      };
      const lines = [header.join(",")].concat(items.map((item) => [
        displayName(item), item.sub_id, item.inbound_remark, item.enabled,
        item.expiry_time_ms, item.used_bytes, item.total_bytes, subscriptionStatus(item).label,
      ].map(cell).join(",")));
      downloadFile(
        "vpsentra-subs.csv",
        `\uFEFF${lines.join("\r\n")}`,
        "text/csv;charset=utf-8",
      );
    }
    haptic("success");
    showToast("Экспорт готов");
  }

  async function downloadReport(format) {
    const fmt = format === "csv" ? "csv" : "json";
    if (state.reportLoading) return;
    state.reportLoading = fmt;
    render(true);
    try {
      const response = await fetch(`/api/report?format=${fmt}`, {
        cache: "no-store",
        credentials: "same-origin",
      });
      if (!response.ok) {
        let message = `HTTP ${response.status}`;
        try {
          const payload = await response.json();
          if (payload && typeof payload.detail === "string") message = payload.detail;
        } catch (_) { /* ignore */ }
        throw new Error(message);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = /filename="?([^";]+)"?/i.exec(disposition);
      link.href = url;
      link.download = (match && match[1]) || `vpsentra-report.${fmt}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      haptic("success");
      showToast(t("Отчёт готов", "Report ready"));
    } catch (error) {
      showToast(error.message || t("Не удалось скачать отчёт", "Could not download report"));
    } finally {
      state.reportLoading = "";
      render(true);
    }
  }

  function renderSubs() {
    const s = state.snapshot;
    const subscriptions = s.subscriptions || [];
    if (!subscriptions.length) {
      view.innerHTML = s.panel.disabled
        ? emptyState("Подписки недоступны", "API панели не настроен. Подключите 3X-UI или Marzban.")
        : emptyState("Подписок нет", "В панели пока нет клиентов или токен не видит подписки.");
      return;
    }
    const focused = document.activeElement && document.activeElement.id === "subs-search";
    const options = [
      ["usage", "По расходу"], ["expiry", "По сроку"], ["name", "По имени"],
    ].map(([value, label]) => `<option value="${value}"${state.subsSort === value ? " selected" : ""}>${label}</option>`).join("");
    const filters = [
      ["all", "Все"], ["expiring", "Истекают ≤ 7 дн."], ["depleted", "Исчерпаны"],
      ["disabled", "Отключены"], ["unlimited", "Без лимита"],
    ].map(([value, label]) => `<option value="${value}"${state.subsFilter === value ? " selected" : ""}>${label}</option>`).join("");
    view.innerHTML = `<section class="card">
      <div class="card-head"><h2>Подписки</h2><span id="subs-count" class="chip">${subscriptions.length} из ${subscriptions.length}</span></div>
      <div class="toolbar">
        <div class="search">
          <label class="sr-only" for="subs-search">Поиск подписок</label>
          <input id="subs-search" type="search" placeholder="Email, inbound или ID" autocomplete="off" value="${esc(state.subsQuery)}">
        </div>
        <div class="select">
          <label class="sr-only" for="subs-sort">Сортировка</label>
          <select id="subs-sort">${options}</select>
        </div>
        <div class="select">
          <label class="sr-only" for="subs-filter">Фильтр</label>
          <select id="subs-filter">${filters}</select>
        </div>
      </div>
      <div class="toolbar export-row">
        <button class="ghost" type="button" data-export-subs="csv">⬇️ CSV</button>
        <button class="ghost" type="button" data-export-subs="json">⬇️ JSON</button>
      </div>
      <div class="list">${sortedSubs(subscriptions).map((item) => subRow(item, state.snapshot.subscriptions.indexOf(item))).join("")}</div>
      <p id="subs-empty" class="hint" hidden>Ничего не найдено. Измените фильтр или запрос.</p>
    </section>`;
    if (focused) {
      const input = $("subs-search");
      if (input) {
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
      }
    }
    applySubsFilter();
  }

  function bucketLabel(bucket, hours) {
    const date = new Date(Number(bucket) * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    if (hours >= 168) return date.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit" });
    return date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }

  function downsample(values, limit = 56) {
    if (values.length <= limit) return values;
    const size = Math.ceil(values.length / limit);
    const output = [];
    for (let index = 0; index < values.length; index += size) {
      const group = values.slice(index, index + size);
      output.push(group.reduce((sum, value) => sum + value, 0) / group.length);
    }
    return output;
  }

  function chartCard(rows, key, label, hours, format = fmtPercent, toneFn = tone) {
    const values = rows.map((row) => Number(row[key] || 0)).filter(Number.isFinite);
    if (!values.length) return "";
    const bars = downsample(values);
    const current = values[values.length - 1];
    const average = values.reduce((sum, value) => sum + value, 0) / values.length;
    const maximum = Math.max(...values);
    const sorted = [...values].sort((a, b) => a - b);
    const p95 = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))];
    const percentScale = ["cpu", "mem", "disk", "swap", "inode"].includes(key);
    const scaleMax = percentScale ? 100 : Math.max(1, ...bars);
    const description = `${label}: сейчас ${format(current)}, среднее ${format(average)}, p95 ${format(p95)}, максимум ${format(maximum)}`;
    return `<section class="card chart-card">
      <div class="card-head"><h2>${esc(label)}</h2><span class="chip ${toneFn(clamp(current))}">${format(current)}</span></div>
      <div class="chart" role="img" aria-label="${esc(description)}">${bars.map((value) => `<i style="height:${clamp(value / scaleMax * 100, 2, 100)}%"></i>`).join("")}</div>
      <div class="chart-axis"><span>${esc(bucketLabel(rows[0].bucket, hours))}</span><span>${esc(bucketLabel(rows[rows.length - 1].bucket, hours))}</span></div>
      <div class="chart-stats"><span>сейчас ${format(current)}</span><span>сред. ${format(average)}</span><span>p95 ${format(p95)}</span><span>макс. ${format(maximum)}</span></div>
    </section>`;
  }

  function renderHistoryBody(rows, hours) {
    const body = $("history-body");
    if (!body) return;
    body.className = "";
    body.removeAttribute("aria-busy");
    if (!rows.length) {
      body.innerHTML = emptyState("Истории пока нет", "Данные появятся после нескольких срезов монитора.");
      return;
    }
    body.innerHTML = [
      chartCard(rows, "cpu", "CPU", hours),
      chartCard(rows, "mem", "RAM", hours),
      chartCard(rows, "disk", "Диск", hours),
      chartCard(rows, "swap", "Swap", hours),
      chartCard(rows, "inode", "Inode", hours),
      chartCard(rows, "tcp", "TCP-соединения", hours, fmtNumber, () => "ok"),
    ].filter(Boolean).join("");
  }

  function alertTone(value) {
    if (value === "critical") return "bad";
    if (value === "ok") return "ok";
    return "warn";
  }

  function incidentAttrs(key) {
    return `data-incident-key="${esc(key)}" role="button" tabindex="0"`;
  }

  function alertStateRow(row) {
    const escalated = row.escalated ? ` · ${t("Эскалация", "Escalated")}` : "";
    return `<div class="list-row clickable" ${incidentAttrs(row.key)}>
      <span class="dot ${alertTone(row.state)}"></span>
      <div class="row-main">
        <span class="row-title">${esc(row.key)}</span>
        <span class="row-sub">${esc(auditTime(row.changed_at))}${esc(escalated)}</span>
      </div>
      <span class="chip ${alertTone(row.state)}">${esc(row.state)}</span>
    </div>`;
  }

  function alertOutboxEntry(row) {
    const meta = [
      row.severity,
      `${t("Попыток", "Attempts")} ${Number(row.attempts) || 0}`,
      row.last_error ? `${t("Ошибка", "Error")}: ${auditPreview(row.last_error, 80)}` : "",
    ].filter(Boolean).join(" · ");
    return `<details class="card">
      <summary><strong>${esc(row.title)}</strong> <span class="hint">${esc(meta)}</span></summary>
      <pre>${esc(row.detail || "—")}</pre>
      ${row.resolve ? `<p class="hint">${esc(row.resolve)}</p>` : ""}
      ${row.last_error ? `<p class="hint">${esc(row.last_error)}</p>` : ""}
    </details>`;
  }

  function renderNodesShell() {
    return `${renderHero(
      "ok",
      t("Узлы", "Nodes"),
      t("Этот сервер и удалённые узлы с агентом VPSentra.", "This server and remote VPSentra agent nodes."),
      true,
    )}
      <div id="nodes-body" class="skeleton-stack" aria-busy="true">
        <div class="skeleton-card"></div><div class="skeleton-card"></div>
      </div>`;
  }

  function nodeSub(row) {
    const system = row.system || {};
    const services = row.services || {};
    const parts = [];
    if (system.cpu_percent != null) parts.push(`CPU ${fmtPercent(system.cpu_percent)}`);
    if (system.mem_percent != null) parts.push(`RAM ${fmtPercent(system.mem_percent)}`);
    if (system.disk_percent != null) parts.push(`${t("Диск", "Disk")} ${fmtPercent(system.disk_percent)}`);
    if (services.total) parts.push(`${t("Службы", "Services")} ${Number(services.active || 0)}/${Number(services.total)}`);
    if (row.source !== "local" && row.age_seconds != null) parts.push(`${t("данные", "data")} ${ago(row.age_seconds)}`);
    return parts.join(" · ") || t("нет данных", "no data");
  }

  function renderNodesBody() {
    const body = $("nodes-body");
    if (!body) return;
    body.removeAttribute("aria-busy");
    if (state.nodesError) {
      body.className = "";
      body.innerHTML = emptyState(
        t("Узлы недоступны", "Nodes unavailable"),
        state.nodesError,
        `<button class="primary" type="button" data-retry>${t("Повторить", "Retry")}</button>`,
      );
      return;
    }
    const data = state.nodesData;
    if (!data) return;
    const rows = [data.local, ...(data.nodes || [])].filter(Boolean);
    const offline = rows.filter((row) => !row.online).length;
    body.className = "";
    body.innerHTML = `<section class="card">
      <div class="card-head"><h2>${t("Узлы", "Nodes")}</h2><span class="chip ${offline ? "warn" : "ok"}">${rows.length}</span></div>
      <div class="list">${rows.map((row) => `<div class="list-row">
        <span class="dot ${row.online ? "ok" : "bad"}"></span>
        <div class="row-main">
          <span class="row-title">${esc(row.node)}</span>
          <span class="row-sub">${esc(nodeSub(row))}</span>
        </div>
        <span class="chip ${row.online ? "ok" : "bad"}">${row.source === "local" ? t("этот сервер", "this server") : (row.online ? t("на связи", "online") : t("нет связи", "offline"))}</span>
      </div>`).join("")}</div>
      ${offline ? `<p class="hint">${t("Узел без снимков дольше 15 минут считается офлайн.", "A node with no snapshots for over 15 minutes is offline.")}</p>` : ""}
    </section>`;
  }

  async function loadNodes() {
    const token = ++state.nodesToken;
    state.nodesError = "";
    try {
      const data = await api("/api/nodes");
      if (token !== state.nodesToken || state.active !== "nodes") return;
      state.nodesData = data;
    } catch (error) {
      if (token !== state.nodesToken || state.active !== "nodes") return;
      state.nodesError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Узлы недоступны", "Nodes unavailable"));
    }
    renderNodesBody();
  }

  function renderAlertsShell() {
    return `${renderHero(
      "ok",
      t("Алерты и инциденты", "Alerts and incidents"),
      t("Состояния правил, очередь уведомлений и заглушённые сигналы. Только чтение.", "Rule states, notification queue and muted signals. Read-only."),
      true,
    )}
      <div id="alerts-body" class="skeleton-stack" aria-busy="true">
        <div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>
      </div>`;
  }

  function renderAlertsBody() {
    const body = $("alerts-body");
    if (!body) return;
    body.removeAttribute("aria-busy");
    if (state.alertsError) {
      body.className = "";
      body.innerHTML = emptyState(
        t("Алерты недоступны", "Alerts unavailable"),
        state.alertsError,
        `<button class="primary" type="button" data-retry>${t("Повторить", "Retry")}</button>`,
      );
      return;
    }
    const data = state.alertsData;
    if (!data) return;
    const s = data.summary || {};
    const tone = s.critical ? "bad" : s.warning ? "warn" : "ok";
    const states = data.states || [];
    const outbox = data.outbox || [];
    const mutes = data.mutes || [];
    const feedback = data.feedback || [];
    const candidates = data.candidates || [];
    const chips = `<section class="card">
      <div class="card-head"><h2>${t("Активных", "Active")}</h2><span class="chip ${tone}">${Number(s.critical || 0) + Number(s.warning || 0)}</span></div>
      <div class="kv">
        <div class="kv-row"><span>critical</span><strong>${Number(s.critical || 0)}</strong></div>
        <div class="kv-row"><span>warning</span><strong>${Number(s.warning || 0)}</strong></div>
        <div class="kv-row"><span>unknown</span><strong>${Number(s.unknown || 0)}</strong></div>
        <div class="kv-row"><span>${t("В очереди", "Pending")}</span><strong>${Number(s.pending || 0)}</strong></div>
        <div class="kv-row"><span>${t("Ошибок доставки", "Delivery errors")}</span><strong>${Number(s.outbox_errors || 0)}</strong></div>
        <div class="kv-row"><span>${t("Заглушено", "Muted")}</span><strong>${Number(s.muted || 0)}</strong></div>
      </div>
    </section>`;
    const stateList = states.length
      ? states.map(alertStateRow).join("")
      : `<div class="hint">${t("Нет активных алертов", "No active alerts")}</div>`;
    const outboxList = outbox.length
      ? outbox.map(alertOutboxEntry).join("")
      : `<div class="hint">${t("Очередь пуста", "Queue is empty")}</div>`;
    const muteList = mutes.length
      ? mutes.map((row) => `<div class="list-row clickable" ${incidentAttrs(row.key)}><div class="row-main"><span class="row-title">${esc(row.key)}</span><span class="row-sub">${esc(auditTime(row.until))}</span></div><span class="chip">${esc(row.state || "—")}</span></div>`).join("")
      : `<div class="hint">${t("Нет заглушённых", "Nothing muted")}</div>`;
    const feedbackList = feedback.length
      ? feedback.map((row) => `<div class="list-row clickable" ${incidentAttrs(row.key)}><div class="row-main"><span class="row-title">${esc(row.key)}</span><span class="row-sub">${esc(auditTime(row.last_false_positive_at))}</span></div><span class="chip warn">${Number(row.false_positive_count || 0)}</span></div>`).join("")
      : `<div class="hint">${t("Нет данных", "No data")}</div>`;
    const candidateList = candidates.length
      ? candidates.map((row) => `<div class="list-row clickable" ${incidentAttrs(row.key)}><div class="row-main"><span class="row-title">${esc(row.key)}</span><span class="row-sub">${esc(auditTime(row.updated_at))} · ${Number(row.seen) || 0}</span></div><span class="chip ${alertTone(row.state)}">${esc(row.state)}</span></div>`).join("")
      : `<div class="hint">${t("Кандидатов нет", "No candidates")}</div>`;
    body.className = "";
    body.innerHTML = `${chips}
      <section class="card"><div class="card-head"><h2>${t("Состояния правил", "Rule states")}</h2><span class="chip">${states.length}</span></div><div class="list">${stateList}</div></section>
      <section class="card"><div class="card-head"><h2>${t("Очередь уведомлений", "Notification queue")}</h2><span class="chip ${Number(s.outbox_errors || 0) ? "bad" : "ok"}">${outbox.length}</span></div><div class="list">${outboxList}</div></section>
      <section class="card"><div class="card-head"><h2>${t("Заглушено", "Muted")}</h2><span class="chip">${mutes.length}</span></div><div class="list">${muteList}</div></section>
      <section class="card"><div class="card-head"><h2>${t("Ложные срабатывания", "False positives")}</h2><span class="chip">${feedback.length}</span></div><div class="list">${feedbackList}</div></section>
      <section class="card"><div class="card-head"><h2>${t("Кандидаты", "Candidates")}</h2><span class="chip">${candidates.length}</span></div><div class="list">${candidateList}</div></section>`;
  }

  async function loadAlerts() {
    const token = ++state.alertsToken;
    state.alertsError = "";
    try {
      const data = await api("/api/alerts?limit=50");
      if (token !== state.alertsToken || state.active !== "alerts") return;
      state.alertsData = data;
    } catch (error) {
      if (token !== state.alertsToken || state.active !== "alerts") return;
      state.alertsError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Алерты недоступны", "Alerts unavailable"));
    }
    renderAlertsBody();
  }

  const INCIDENT_TYPE_LABELS = {
    alert: ["Алерт", "Alert"],
    outbox: ["Уведомление", "Notification"],
    mute: ["Заглушено", "Muted"],
    candidate: ["Кандидат", "Candidate"],
    feedback: ["Ложные срабатывания", "False positives"],
    metric: ["Метрика", "Metric"],
    audit: ["Аудит", "Audit"],
    terminal: ["Терминал", "Terminal"],
  };

  function incidentTypeLabel(type) {
    const pair = INCIDENT_TYPE_LABELS[type] || [String(type || "—"), String(type || "—")];
    return t(pair[0], pair[1]);
  }

  function incidentEventTone(event) {
    const details = event.details || {};
    if (details.state === "critical" || details.severity === "critical") return "bad";
    if (event.type === "alert" || event.type === "outbox" || event.type === "candidate") return "warn";
    if (event.type === "audit" && details.ok === false) return "bad";
    if (event.type === "terminal") return "warn";
    return "ok";
  }

  function incidentDetailsHtml(details) {
    if (!details || typeof details !== "object" || Array.isArray(details)) return "";
    const parts = Object.entries(details)
      .filter(([, value]) => value !== null && value !== undefined && value !== "")
      .map(([key, value]) => {
        const text = value && typeof value === "object"
          ? JSON.stringify(value)
          : String(value);
        return `<span class="timeline-detail"><span class="timeline-detail-key">${esc(key)}</span>${esc(text.slice(0, 180))}</span>`;
      });
    return parts.length ? `<div class="timeline-details">${parts.join("")}</div>` : "";
  }

  function incidentEventRow(event) {
    const tone = incidentEventTone(event);
    return `<div class="timeline-row">
      <span class="dot ${tone}"></span>
      <div class="row-main">
        <span class="row-title">${esc(event.title || "—")}</span>
        ${incidentDetailsHtml(event.details)}
      </div>
      <span class="timeline-side">
        <span class="chip ${tone}">${esc(incidentTypeLabel(event.type))}</span>
        <time>${esc(auditTime(event.ts))}</time>
      </span>
    </div>`;
  }

  function renderIncidentBody() {
    const body = $("incident-body");
    if (!body) return;
    body.className = "";
    body.removeAttribute("aria-busy");
    if (state.incidentError) {
      body.innerHTML = emptyState(
        t("Не удалось загрузить ленту", "Could not load the timeline"),
        state.incidentError,
        `<button class="primary" type="button" data-incident-retry>${t("Повторить", "Retry")}</button>`,
      );
      return;
    }
    const data = state.incidentData;
    if (!data) return;
    const summary = data.summary || {};
    const timeline = Array.isArray(data.timeline) ? data.timeline : [];
    const terminal = data.terminal || {};
    const head = `<section class="card">
      <div class="card-head"><h2>${t("Единая лента инцидента", "Incident timeline")}</h2><span class="chip">${Number(summary.events || timeline.length)}</span></div>
      <div class="kv">
        <div class="kv-row"><span>${t("Окно", "Window")}</span><strong>${Number(summary.hours || state.incidentHours)} ${t("ч", "h")}</strong></div>
        <div class="kv-row"><span>${t("Событий", "Events")}</span><strong>${Number(summary.events || 0)}</strong></div>
        <div class="kv-row"><span>${t("Метрик", "Metrics")}</span><strong>${Number(summary.metrics || 0)}</strong></div>
        <div class="kv-row"><span>${t("Аудит", "Audit")}</span><strong>${Number(summary.audit || 0)}</strong></div>
        <div class="kv-row"><span>${t("Терминал", "Terminal")}</span><strong>${Number(summary.terminal_sessions || 0)}${summary.terminal_available ? "" : ` · ${t("Недоступен", "Unavailable")}`}</strong></div>
      </div>
      <p class="hint">${t("События отсортированы от новых к старым. Telegram ID скрыты, секреты вычищены.", "Events are ordered newest first. Telegram IDs are masked, secrets are scrubbed.")}</p>
    </section>`;
    const list = timeline.length
      ? `<section class="card"><div class="list">${timeline.map(incidentEventRow).join("")}</div></section>`
      : emptyState(
        t("Лента пуста", "Timeline is empty"),
        t("По этому ключу ничего не найдено в выбранном окне.", "Nothing found for this key in the selected window."),
      );
    body.innerHTML = head + list;
    if (terminal.error) {
      body.innerHTML += `<p class="hint">${t("Терминал недоступен", "Terminal unavailable")}: ${esc(terminal.error)}</p>`;
    }
  }

  function renderIncidentDetail(key) {
    const cached = state.incidentData;
    const data = cached && cached.alert && cached.alert.key === key ? cached : null;
    const states = (data && data.alert && data.alert.states) || [];
    const severity = states.length ? String(states[0].state || "—") : "—";
    const hours = state.incidentHours;
    const segmented = [24, 168].map((value) => `<button type="button" data-incident-hours="${value}" class="${hours === value ? "active" : ""}">${value} ${t("ч", "h")}</button>`).join("");
    return `${detailBack()}
      ${renderHero(alertTone(severity), key, `${t("Состояние", "State")}: ${esc(severity)} · ${t("Окно", "Window")}: ${hours} ${t("ч", "h")}`, true)}
      <div class="segmented" role="group" aria-label="${t("Окно инцидента", "Incident window")}">${segmented}</div>
      <div id="incident-body" class="skeleton-stack" aria-busy="true">
        <div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>
      </div>`;
  }

  async function loadIncident(key) {
    const token = ++state.incidentToken;
    const body = $("incident-body");
    if (!body) return;
    body.className = "skeleton-stack";
    body.setAttribute("aria-busy", "true");
    try {
      const data = await api(`/api/incident?key=${encodeURIComponent(key)}&hours=${state.incidentHours}`);
      if (token !== state.incidentToken || !state.detail || state.detail.kind !== "incident" || state.detail.id !== key) return;
      state.incidentData = data;
      state.incidentError = "";
    } catch (error) {
      if (token !== state.incidentToken) return;
      state.incidentData = null;
      state.incidentError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Не удалось загрузить ленту", "Could not load the timeline"));
    }
    renderIncidentBody();
  }

  function auditTime(ts) {
    const date = new Date(Number(ts) * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("ru-RU", {
      day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }

  function auditPreview(value, limit = 90) {
    const text = String(value || "").replace(/\s+/g, " ").trim();
    return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
  }

  function auditClock(ts) {
    const date = new Date(Number(ts) * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleTimeString("ru-RU", {
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }

  function localDayKey(date) {
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    return `${date.getFullYear()}-${month}-${day}`;
  }

  function auditDayKey(ts) {
    const date = new Date(Number(ts) * 1000);
    return Number.isNaN(date.getTime()) ? "unknown" : localDayKey(date);
  }

  function auditDayLabel(key) {
    if (key === "unknown") return "—";
    const now = new Date();
    if (key === localDayKey(now)) return t("Сегодня", "Today");
    const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    if (key === localDayKey(yesterday)) return t("Вчера", "Yesterday");
    const [year, month, day] = String(key).split("-");
    return `${day}.${month}.${year}`;
  }

  function auditActionLabel(action) {
    const labels = {
      denied: t("Отказ", "Denied"),
      login: t("Вход", "Sign in"),
      logout: t("Выход", "Sign out"),
      restart_service: t("Перезапуск сервиса", "Service restart"),
      restart_xray: t("Перезапуск ядра", "Core restart"),
      apt_update: t("Обновление списков пакетов", "Package lists update"),
      apt_upgrade: t("Обновление системы", "System upgrade"),
      apt_upgrade_phased: t("Phased-обновление", "Phased upgrade"),
      dist_upgrade: t("Проверка релиз-обновления", "Release upgrade check"),
      release_upgrade: t("Релиз-обновление ОС", "OS release upgrade"),
      reboot: t("Перезагрузка сервера", "Server reboot"),
      run_command: t("Команда на сервере", "Server command"),
      journal: t("Чтение журнала", "Journal read"),
      update_bot: t("Обновление VPSentra", "VPSentra update"),
      update_cancel: t("Отмена обновления", "Update cancelled"),
      webupdate_cancel: t("Отмена веб-обновления", "Web update cancelled"),
      terminal_open: t("Терминал открыт", "Terminal opened"),
      terminal_close: t("Терминал закрыт", "Terminal closed"),
      terminal_terminate: t("Терминал завершён", "Terminal terminated"),
      installer_selfcheck: t("Самопроверка установки", "Install self-check"),
    };
    if (labels[action]) return labels[action];
    return String(action || "—").replace(/_/g, " ");
  }

  function auditRowSummary(row) {
    const actor = row.telegram_id && row.telegram_id !== "—"
      ? String(row.telegram_id)
      : t("система", "system");
    const result = String(row.result || "").trim();
    const detail = result && result.toLowerCase() !== "ok" ? auditPreview(result, 110) : "";
    return [actor, detail].filter(Boolean).join(" · ");
  }

  function renderAuditSummary() {
    const el = $("audit-summary");
    if (!el) return;
    const rows = state.auditRows || [];
    if (!rows.length) {
      el.textContent = state.auditError
        ? t("Журнал недоступен", "Journal unavailable")
        : t("Записей нет", "No entries");
      return;
    }
    const denied = rows.filter((row) => !row.ok).length;
    const stale = state.auditError ? ` · ${t("ошибка обновления", "refresh error")}` : "";
    el.textContent = `${t("Показано", "Showing")} ${rows.length} · ${t("отказов", "denials")} ${denied}${stale}`;
  }

  function renderAuditShell() {
    const filters = [["all", t("Все", "All")], ["denied", t("Отказы", "Denials")], ["actions", t("Действия", "Actions")]]
      .map(([key, label]) => `<button type="button" data-audit-filter="${key}" class="${state.auditFilter === key ? "active" : ""}" aria-pressed="${state.auditFilter === key}">${esc(label)}</button>`)
      .join("");
    return `<div class="page-head">
        <div>
          <h1>${t("Аудит и безопасность", "Audit and security")}</h1>
          <p>${t("Действия администраторов и отказы. Telegram ID скрыты, секреты вычищены.", "Administrator actions and denials. Telegram IDs masked, secrets scrubbed.")}</p>
        </div>
      </div>
      <section class="card audit-panel">
        <div class="audit-toolbar">
          <div class="search"><label class="sr-only" for="audit-action">${t("Фильтр по действию", "Filter by action")}</label><input id="audit-action" type="search" placeholder="${t("Фильтр по действию", "Filter by action")}" autocomplete="off" value="${esc(state.auditAction)}"></div>
          <div class="segmented" role="group" aria-label="${esc(t("Фильтр аудита", "Audit filter"))}">${filters}</div>
        </div>
        <div class="audit-meta-line">
          <span id="audit-summary" role="status" aria-live="polite">${t("Загрузка журнала…", "Loading journal…")}</span>
          <button class="link-button" type="button" data-audit-refresh>${t("Обновить", "Refresh")}</button>
        </div>
      </section>
      <div id="audit-body" class="skeleton-stack" aria-busy="true">
        <div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>
      </div>`;
  }

  function auditRow(row) {
    const ok = Boolean(row.ok);
    const label = auditActionLabel(row.action);
    const clock = auditClock(row.ts);
    return `<button class="audit-row" type="button" data-audit-row="${Number(row.id)}" aria-label="${esc(`${label}, ${clock}`)}">
      <span class="audit-status ${ok ? "ok" : "bad"}" aria-hidden="true"></span>
      <span class="audit-main">
        <span class="audit-title">${esc(label)}</span>
        <span class="audit-sub">${esc(auditRowSummary(row))}</span>
      </span>
      <span class="audit-side">
        <time class="audit-clock">${esc(clock)}</time>
        <span class="chevron" aria-hidden="true">›</span>
      </span>
    </button>`;
  }

  function renderAuditBody() {
    const body = $("audit-body");
    if (!body) return;
    body.removeAttribute("aria-busy");
    renderAuditSummary();
    if (state.auditError && !state.auditRows.length) {
      body.className = "";
      body.innerHTML = emptyState(
        t("Не удалось загрузить аудит", "Could not load audit"),
        state.auditError,
        `<button class="primary" type="button" data-retry>${t("Повторить", "Retry")}</button>`,
      );
      return;
    }
    if (!state.auditRows.length) {
      body.className = "";
      body.innerHTML = emptyState(
        t("Записей нет", "No entries"),
        t("Журнал пуст или фильтр ничего не нашёл.", "The journal is empty or the filter matched nothing."),
      );
      return;
    }
    const groups = [];
    for (const row of state.auditRows) {
      const key = auditDayKey(row.ts);
      let group = groups[groups.length - 1];
      if (!group || group.key !== key) {
        group = { key, label: auditDayLabel(key), rows: [] };
        groups.push(group);
      }
      group.rows.push(row);
    }
    const content = groups.map((group) => `<section class="audit-day">
      <div class="audit-day-label">${esc(group.label)}</div>
      ${group.rows.map(auditRow).join("")}
    </section>`).join("");
    const more = state.auditDone
      ? ""
      : `<div class="audit-loadmore"><button class="ghost" type="button" data-audit-more>${t("Показать ещё", "Load more")}</button></div>`;
    body.className = "audit-log";
    body.innerHTML = `${content}${more}`;
  }

  async function loadAudit(reset = false) {
    if (reset) {
      state.auditRows = [];
      state.auditOffset = 0;
      state.auditDone = false;
      state.auditError = "";
    }
    const token = ++state.auditToken;
    const body = $("audit-body");
    if (body && reset) {
      body.className = "skeleton-stack";
      body.setAttribute("aria-busy", "true");
      body.innerHTML = '<div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>';
      const summary = $("audit-summary");
      if (summary) summary.textContent = t("Загрузка журнала…", "Loading journal…");
    }
    const query = new URLSearchParams({
      only: state.auditFilter, limit: "50", offset: String(state.auditOffset),
    });
    if (state.auditAction) query.set("action", state.auditAction);
    try {
      const rows = await api(`/api/audit?${query.toString()}`);
      if (token !== state.auditToken || state.active !== "audit") return;
      state.auditRows = reset ? rows : state.auditRows.concat(rows);
      state.auditDone = rows.length < 50;
      state.auditError = "";
    } catch (error) {
      if (token !== state.auditToken || state.active !== "audit") return;
      state.auditError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Аудит недоступен.", "Audit unavailable."));
    }
    if (token === state.auditToken) renderAuditBody();
  }

  function renderAuditDetail(id) {
    const row = state.auditRows.find((item) => Number(item.id) === id);
    if (!row) {
      return emptyState(t("Запись не найдена", "Entry not found"), String(id), detailBack());
    }
    let params = "—";
    if (row.params != null) {
      try {
        params = JSON.stringify(row.params, null, 2);
      } catch (_) {
        params = String(row.params);
      }
    }
    return `${detailBack()}
      ${renderHero(
        row.ok ? "ok" : "bad",
        auditActionLabel(row.action),
        row.result ? auditPreview(row.result, 160) : t("Без подробностей", "No details"),
        true,
      )}
      <section class="card">
        <div class="card-head"><h2>${t("Запись аудита", "Audit entry")}</h2><span class="chip ${row.ok ? "ok" : "bad"}">${row.ok ? "OK" : t("Отказ", "Denied")}</span></div>
        <div class="kv">
          <div class="kv-row"><span>${t("Время", "Time")}</span><strong>${esc(auditTime(row.ts))}</strong></div>
          <div class="kv-row"><span>${t("Действие", "Action")}</span><strong>${esc(auditActionLabel(row.action))}</strong></div>
          <div class="kv-row"><span>Telegram ID</span><strong>${esc(row.telegram_id || "—")}</strong></div>
          <div class="kv-row"><span>${t("Результат", "Result")}</span><strong>${esc(row.result || "—")}</strong></div>
        </div>
      </section>
      <section class="card">
        <div class="card-head"><h2>${t("Параметры", "Parameters")}</h2></div>
        <pre>${esc(params)}</pre>
      </section>`;
  }

  function renderHistoryShell() {
    const hours = [24, 168, 720].includes(state.historyHours) ? state.historyHours : 24;
    return `<div class="segmented" role="group" aria-label="Период истории">
        <button type="button" data-hours="24" class="${hours === 24 ? "active" : ""}">24 часа</button>
        <button type="button" data-hours="168" class="${hours === 168 ? "active" : ""}">7 дней</button>
        <button type="button" data-hours="720" class="${hours === 720 ? "active" : ""}">30 дней</button>
      </div>
      <div id="history-body" class="skeleton-stack" aria-busy="true">
        <div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>
      </div>`;
  }

  async function loadHistory() {
    const token = ++state.historyToken;
    const hours = state.historyHours;
    const body = $("history-body");
    if (!body) return;
    body.className = "skeleton-stack";
    body.setAttribute("aria-busy", "true");
    body.innerHTML = '<div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>';
    try {
      const rows = await api(`/api/history?hours=${hours}`);
      if (token !== state.historyToken || state.active !== "history") return;
      renderHistoryBody(rows, hours);
    } catch (error) {
      if (token !== state.historyToken || state.active !== "history") return;
      const current = $("history-body");
      if (!current) return;
      current.className = "";
      current.removeAttribute("aria-busy");
      const message = error.status === 401
        ? "Сессия истекла. Обновите данные, чтобы войти снова."
        : (error.message || "История недоступна.");
      current.innerHTML = emptyState(
        "Не удалось загрузить историю",
        message,
        '<button class="primary" type="button" data-retry>Повторить</button>',
      );
    }
  }

  function clearTerminal() {
    terminalView.innerHTML = "";
    delete terminalView.dataset.mode;
  }

  function ensureTerminal() {
    if (!state.terminalOrigin) {
      if (terminalView.dataset.mode !== "empty") {
        terminalView.dataset.mode = "empty";
        terminalView.innerHTML = emptyState(
          t("Терминал не настроен", "Terminal is not configured"),
          t(
            "На сервере от root выполните команду ниже и перезапустите Mini App.",
            "On the server as root, run the command below and restart the Mini App.",
          ),
          '<p class="hint"><code>vpsentra-menu terminal</code></p>',
        );
      }
      return;
    }
    if (terminalView.querySelector("iframe.terminal-frame")) return;
    let href = state.terminalOrigin;
    try {
      href = new URL(state.terminalOrigin).href;
    } catch (_) { /* оставляем исходный адрес */ }
    terminalView.dataset.mode = "frame";
    terminalView.innerHTML = `<div class="terminal-shell">
      <div class="terminal-bar">
        <span>Терминал сервера</span>
        <a class="link-button" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Открыть отдельно</a>
      </div>
      <div class="terminal-stage">
        <div class="terminal-loader" id="terminal-loader">Подключаю терминал…</div>
        <iframe class="terminal-frame" src="${esc(href)}" title="Терминал сервера" allow="clipboard-read; clipboard-write"></iframe>
      </div>
    </div>`;
    const frame = terminalView.querySelector("iframe.terminal-frame");
    const loader = $("terminal-loader");
    // Передаём initData через postMessage, а не через URL: не попадает в
    // историю, referrer, логи прокси и не утекает при копировании ссылки.
    frame.addEventListener("load", () => {
      if (!initData) return;
      try {
        const origin = new URL(state.terminalOrigin).origin;
        frame.contentWindow.postMessage(
          { type: "vpsentra-init", initData },
          origin,
        );
      } catch (_) { /* iframe сам покажет форму входа */ }
    });
    if (frame && loader) {
      frame.addEventListener("load", () => loader.classList.add("hidden"), { once: true });
    }
    setTimeout(() => {
      if (loader && !loader.classList.contains("hidden")) {
        loader.textContent = "Терминал не ответил. Откройте его отдельно.";
      }
    }, 12000);
  }

  function openDetail(kind, id) {
    state.detail = { kind, id };
    state.searchOpen = false;
    haptic("light");
    render(true);
    scrollTopSmooth();
  }

  function closeDetail() {
    state.detail = null;
    haptic("light");
    render(true);
    scrollTopSmooth();
  }

  function syncBackButton() {
    if (!tg || !tg.BackButton) return;
    try {
      if (state.detail || state.searchOpen) tg.BackButton.show();
      else tg.BackButton.hide();
    } catch (_) { /* Telegram API не критичен */ }
  }

  function syncMainButton() {
    if (!tg || !tg.MainButton) return;
    const visible = Boolean(
      state.snapshot && !state.authPending && !state.detail &&
      !state.searchOpen && state.active === "maintenance",
    );
    try {
      if (visible) {
        tg.MainButton.setText(t("Применить срок сессии", "Apply session TTL"));
        tg.MainButton.show();
      } else {
        tg.MainButton.hide();
      }
    } catch (_) { /* Telegram API не критичен */ }
  }

  function detailBack() {
    return '<button class="link-button back-link" type="button" data-detail-back>← Назад</button>';
  }

  function findService(name) {
    return (state.snapshot.services || []).find((item) => item.name === name);
  }

  function renderServiceDetail(name) {
    const item = findService(name);
    if (!item) return emptyState("Служба не найдена", name, detailBack());
    const tone = item.active ? "ok" : "bad";
    const pinned = state.pins.has(item.name);
    const log = state.serviceLogs[item.name];
    const logText = log === undefined
      ? '<div class="hint">Загружаю журнал…</div>'
      : `<pre class="log-view">${esc(log)}</pre>`;
    return `${detailBack()}
      ${renderHero(tone, item.name, item.active ? "Служба работает" : "Служба не работает", true)}
      <section class="card">
        <div class="card-head"><h2>Состояние</h2><span class="chip ${tone}">${esc(item.active_state || item.sub_state || "—")}</span></div>
        <div class="kv">
          <div class="kv-row"><span>Sub state</span><strong>${esc(item.sub_state || "—")}</strong></div>
          <div class="kv-row"><span>С какого времени</span><strong>${esc(item.since || "—")}</strong></div>
          <div class="kv-row"><span>Рестартов</span><strong>${fmtNumber(item.restarts)}</strong></div>
          <div class="kv-row"><span>Память</span><strong>${fmtBytes(item.memory_bytes)}</strong></div>
          <div class="kv-row"><span>CPU</span><strong>${fmtPercent(item.cpu_percent)}</strong></div>
        </div>
        <button class="ghost" type="button" data-pin="${esc(item.name)}">${pinned ? "Убрать закладку" : "★ В закладки"}</button>
      </section>
      <section class="card">
        <div class="card-head"><h2>Журнал</h2><button class="link-button" type="button" data-service-logs="${esc(item.name)}">Обновить</button></div>
        <div id="service-log">${logText}</div>
      </section>`;
  }

  async function loadServiceLogs(name, force = false) {
    if (!force && state.serviceLogs[name] !== undefined) return;
    if (state.serviceLogsLoading === name) return;
    state.serviceLogsLoading = name;
    try {
      const data = await api(`/api/logs?service=${encodeURIComponent(name)}&lines=80`);
      state.serviceLogs[name] = data.text || "(пусто)";
    } catch (error) {
      state.serviceLogs[name] = `Не удалось прочитать журнал: ${error.message || "ошибка"}`;
    } finally {
      state.serviceLogsLoading = "";
      const box = $("service-log");
      if (box && state.detail && state.detail.kind === "service") {
        box.innerHTML = `<pre class="log-view">${esc(state.serviceLogs[name])}</pre>`;
      }
    }
  }

  function metricLabel(key) {
    return { cpu: "CPU", mem: "RAM", disk: "Диск", inode: "Inode" }[key] || key;
  }

  function renderMetricDetail(key) {
    const hours = state.metricHours;
    const segmented = [24, 168, 720].map((value) => `<button type="button" data-metric-hours="${value}" class="${hours === value ? "active" : ""}">${value === 24 ? "24 часа" : value === 168 ? "7 дней" : "30 дней"}</button>`).join("");
    return `${detailBack()}
      ${renderHero("ok", metricLabel(key), "История метрики и пики нагрузки", true)}
      <div class="segmented" role="group" aria-label="Период">${segmented}</div>
      <div id="metric-body" class="skeleton-stack" aria-busy="true">
        <div class="skeleton-card"></div><div class="skeleton-card"></div>
      </div>`;
  }

  async function loadMetricDetail(key) {
    const token = ++state.metricToken;
    const body = $("metric-body");
    if (!body) return;
    body.className = "skeleton-stack";
    body.setAttribute("aria-busy", "true");
    try {
      const rows = await api(`/api/history?hours=${state.metricHours}`);
      if (token !== state.metricToken || !state.detail || state.detail.kind !== "metric") return;
      body.className = "";
      body.removeAttribute("aria-busy");
      body.innerHTML = rows.length
        ? chartCard(rows, key, metricLabel(key), state.metricHours)
        : emptyState("Нет истории", "Данные появятся после нескольких срезов монитора.");
    } catch (error) {
      if (token !== state.metricToken) return;
      body.className = "";
      body.removeAttribute("aria-busy");
      body.innerHTML = emptyState("Не удалось загрузить историю", error.message || "Ошибка");
    }
  }

  function renderSubDetail(index) {
    const item = (state.snapshot.subscriptions || [])[index];
    if (!item) return emptyState("Подписка не найдена", String(index), detailBack());
    const status = subscriptionStatus(item);
    const percent = item.total_bytes > 0 ? clamp(Number(item.used_bytes) / Number(item.total_bytes) * 100) : 0;
    return `${detailBack()}
      ${renderHero(status.tone, displayName(item), `${item.inbound_remark || "без inbound"} · ${status.label}`, true)}
      <section class="card">
        <div class="card-head"><h2>Подписка</h2><span class="chip ${status.tone}">${esc(status.label)}</span></div>
        <div class="kv">
          <div class="kv-row"><span>ID</span><strong>${esc(item.sub_id || "—")}</strong></div>
          <div class="kv-row"><span>Inbound</span><strong>${esc(item.inbound_remark || "—")}</strong></div>
          <div class="kv-row"><span>Срок</span><strong>${esc(expiryLabel(item))}</strong></div>
          <div class="kv-row"><span>Трафик</span><strong>${fmtBytes(item.used_bytes)}${item.total_bytes > 0 ? ` / ${fmtBytes(item.total_bytes)}` : " · без лимита"}</strong></div>
        </div>
        ${item.total_bytes > 0 ? `<div class="meter"><i class="${tone(percent)}" style="width:${percent}%"></i></div>` : ""}
      </section>`;
  }

  function renderCheckDetail(index) {
    const item = (state.snapshot.checks || [])[index];
    if (!item) return emptyState("Проверка не найдена", String(index), detailBack());
    const tone = item.severity === "critical" ? "bad" : "warn";
    return `${detailBack()}
      ${renderHero(tone, item.title, item.detail, true)}
      <section class="card">
        <div class="card-head"><h2>Что делать</h2><span class="chip ${tone}">${esc(item.severity || "warning")}</span></div>
        <p class="hint">${esc(item.resolve || "Проверьте журнал и состояние сервиса.")}</p>
      </section>`;
  }

  async function renderDetail() {
    if (!state.detail) return;
    const { kind, id } = state.detail;
    if (kind === "service") {
      view.innerHTML = renderServiceDetail(String(id));
      await loadServiceLogs(String(id));
    } else if (kind === "metric") {
      view.innerHTML = renderMetricDetail(String(id));
      await loadMetricDetail(String(id));
    } else if (kind === "sub") {
      view.innerHTML = renderSubDetail(Number(id));
    } else if (kind === "check") {
      view.innerHTML = renderCheckDetail(Number(id));
    } else if (kind === "audit") {
      view.innerHTML = renderAuditDetail(Number(id));
    } else if (kind === "incident") {
      view.innerHTML = renderIncidentDetail(String(id));
      await loadIncident(String(id));
    }
  }

  function renderSearch() {
    const sections = state.tabs.map(([key, label]) => ({ key, label }));
    const services = state.snapshot.services || [];
    const subs = state.snapshot.subscriptions || [];
    const sectionRows = sections.map((item) => `<button class="search-hit" type="button" data-search-tab="${item.key}" data-search="${esc(item.label)}"><strong>${esc(item.label)}</strong><span>${t("Раздел", "Section")}</span></button>`).join("");
    const serviceRows = services.map((item) => `<button class="search-hit" type="button" data-search-service="${esc(item.name)}" data-search="${esc(item.name)}"><strong>${esc(item.name)}</strong><span>${item.active ? t("служба работает", "service is running") : t("служба не работает", "service is down")}</span></button>`).join("");
    const subRows = subs.map((item, index) => `<button class="search-hit" type="button" data-search-sub="${index}" data-search="${esc([displayName(item), item.inbound_remark, item.sub_id].join(" "))}"><strong>${esc(displayName(item))}</strong><span>${esc(item.inbound_remark || t("подписка", "subscription"))}</span></button>`).join("");
    return `<button class="link-button back-link" type="button" data-search-close>← ${t("Закрыть", "Close")}</button>
      <section class="card">
        <div class="card-head"><h2>${t("Поиск", "Search")}</h2><span class="chip">${services.length + subs.length + sections.length}</span></div>
        <div class="search"><label class="sr-only" for="global-search">${t("Поиск по разделам, службам, подпискам, аудиту и алертам", "Search sections, services, subscriptions, audit and alerts")}</label><input id="global-search" type="search" placeholder="${t("Служба, подписка, аудит или алерт", "Service, subscription, audit or alert")}" autocomplete="off" value="${esc(state.searchQuery)}"></div>
        <div id="search-results" class="list">${sectionRows}${serviceRows}${subRows}</div>
        <p id="search-empty" class="hint" hidden>${t("Ничего не найдено.", "Nothing found.")}</p>
        <div id="search-server" class="list"></div>
      </section>`;
  }

  function applySearchFilter() {
    const query = state.searchQuery.trim().toLowerCase();
    const hits = [...document.querySelectorAll("#search-results .search-hit")];
    let visible = 0;
    for (const hit of hits) {
      const match = !query || (hit.dataset.search || "").toLowerCase().includes(query);
      hit.hidden = !match;
      if (match) visible += 1;
    }
    const empty = $("search-empty");
    if (empty) empty.hidden = visible > 0 || query.length >= 2;
  }

  function serverResultRow(attr, title, subtitle) {
    return `<button class="search-hit" type="button" ${attr}><strong>${esc(title)}</strong><span>${esc(subtitle)}</span></button>`;
  }

  function renderServerSearchResults() {
    const container = $("search-server");
    if (!container) return;
    const query = state.searchQuery.trim();
    if (query.length < 2) {
      container.innerHTML = "";
      return;
    }
    if (state.searchLoading) {
      container.innerHTML = `<div class="hint">${t("Ищу по серверу…", "Searching server…")}</div>`;
      return;
    }
    if (state.searchError) {
      container.innerHTML = `<div class="hint">${esc(state.searchError)}</div><button class="ghost" type="button" data-retry-search>${t("Повторить", "Retry")}</button>`;
      return;
    }
    const data = state.searchServer;
    if (!data) {
      container.innerHTML = "";
      return;
    }
    const groups = data.groups || {};
    const audit = groups.audit || [];
    const alerts = groups.alerts || {};
    const inbounds = groups.inbounds || [];
    const subscriptions = groups.subscriptions || [];
    const alertItems = [
      ...(alerts.states || []).map((row) => ({ tag: t("Алерт", "Alert"), title: row.key || "—", sub: [row.state, auditTime(row.changed_at)].filter(Boolean).join(" · ") })),
      ...(alerts.outbox || []).map((row) => ({ tag: t("Уведомление", "Notification"), title: row.title || row.state_key || "—", sub: [row.severity, row.state_key].filter(Boolean).join(" · ") })),
      ...(alerts.mutes || []).map((row) => ({ tag: t("Заглушено", "Muted"), title: row.key || "—", sub: auditTime(row.until) })),
      ...(alerts.candidates || []).map((row) => ({ tag: t("Кандидат", "Candidate"), title: row.key || "—", sub: [row.state, row.seen].filter(Boolean).join(" · ") })),
      ...(alerts.feedback || []).map((row) => ({ tag: t("Ложные", "Feedback"), title: row.key || "—", sub: String(row.false_positive_count || 0) })),
    ];
    const auditRows = audit.map((row) => serverResultRow(`data-search-audit="${esc(row.id)}"`, auditActionLabel(row.action), [row.telegram_id || "—", row.result ? auditPreview(row.result, 70) : ""].filter(Boolean).join(" · "))).join("");
    const alertRows = alertItems.map((item) => serverResultRow('data-search-alert="1"', `${item.tag}: ${item.title}`, item.sub)).join("");
    const inboundRows = inbounds.map((row) => serverResultRow('data-search-inbound="1"', row.remark || "Inbound", [`${row.protocol || "—"}:${row.port ?? "—"}`, row.enabled ? t("включён", "enabled") : t("выключен", "disabled")].join(" · "))).join("");
    const subRowsServer = subscriptions.map((row) => serverResultRow('data-search-subscription="1"', row.email || row.sub_id || t("Подписка", "Subscription"), [row.inbound_remark || "—", row.sub_id || ""].filter(Boolean).join(" · "))).join("");
    const blocks = [
      auditRows ? `<h3>${t("Аудит", "Audit")}</h3>${auditRows}` : "",
      alertRows ? `<h3>${t("Алерты", "Alerts")}</h3>${alertRows}` : "",
      inboundRows ? `<h3>${t("Inbound'ы", "Inbounds")}</h3>${inboundRows}` : "",
      subRowsServer ? `<h3>${t("Подписки", "Subscriptions")}</h3>${subRowsServer}` : "",
    ].filter(Boolean);
    container.innerHTML = blocks.length ? blocks.join("") : `<p class="hint">${t("Ничего не найдено.", "Nothing found.")}</p>`;
  }

  function scheduleServerSearch(query) {
    clearTimeout(state.searchTimer);
    state.searchToken += 1;
    const token = state.searchToken;
    const trimmed = String(query || "").trim();
    state.searchServer = null;
    state.searchError = "";
    if (trimmed.length < 2) {
      state.searchLoading = false;
      renderServerSearchResults();
      return;
    }
    state.searchLoading = true;
    renderServerSearchResults();
    state.searchTimer = setTimeout(() => loadServerSearch(trimmed, token), 300);
  }

  async function loadServerSearch(query, token) {
    try {
      const data = await api(`/api/search?q=${encodeURIComponent(query)}&limit=20`);
      if (token !== state.searchToken || !state.searchOpen) return;
      state.searchServer = data;
      state.searchError = "";
    } catch (error) {
      if (token !== state.searchToken || !state.searchOpen) return;
      state.searchError = error.status === 401
        ? t("Сессия истекла. Обновите данные, чтобы войти снова.", "Session expired. Refresh to sign in again.")
        : (error.message || t("Поиск недоступен", "Search unavailable"));
    } finally {
      if (token === state.searchToken && state.searchOpen) {
        state.searchLoading = false;
        renderServerSearchResults();
      }
    }
  }

  function updateViews() {
    const overlay = Boolean(state.detail || state.searchOpen);
    const terminal = state.active === "terminal" && !overlay;
    view.hidden = terminal;
    terminalView.hidden = !terminal;
    const panel = terminal ? terminalView : view;
    panel.setAttribute("aria-labelledby", `tab-${state.active}`);
  }

  function reducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function animateView() {
    if (reducedMotion()) return;
    view.classList.remove("view-enter");
    void view.offsetWidth;
    view.classList.add("view-enter");
  }

  function scrollTopSmooth() {
    if (window.scrollY <= 0) return;
    window.scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" });
  }

  async function render(animate = false) {
    if (!state.snapshot) return;
    updateHeader();
    updateViews();
    syncBackButton();
    syncMainButton();
    if (state.searchOpen) {
      view.innerHTML = renderSearch();
      applySearchFilter();
      renderServerSearchResults();
      if (state.searchQuery.trim().length >= 2 && !state.searchServer && !state.searchLoading && !state.searchError) {
        scheduleServerSearch(state.searchQuery);
      }
      if (animate) animateView();
      return;
    }
    if (state.detail) {
      await renderDetail();
      if (animate) animateView();
      return;
    }
    if (state.active === "terminal") {
      ensureTerminal();
      return;
    }
    if (state.active === "overview") view.innerHTML = renderOverview();
    else if (state.active === "server") view.innerHTML = renderServer();
    else if (state.active === "services") view.innerHTML = renderServices();
    else if (state.active === "panel") view.innerHTML = renderPanel();
    else if (state.active === "traffic") {
      view.innerHTML = renderTraffic();
      await loadTraffic();
    }
    else if (state.active === "subs") renderSubs();
    else if (state.active === "maintenance") {
      view.innerHTML = renderMaintenance();
      setTimeout(() => loadWebappSessions(false), 0);
    }
    else if (state.active === "diag") { view.innerHTML = renderDiagnostics(); if (state.terminalOrigin) setTimeout(() => loadTerminalAdmin(false), 0); }
    else if (state.active === "audit") {
      view.innerHTML = renderAuditShell();
      await loadAudit(state.auditRows.length === 0);
    }
    else if (state.active === "alerts") {
      view.innerHTML = renderAlertsShell();
      await loadAlerts();
    }
    else if (state.active === "nodes") {
      view.innerHTML = renderNodesShell();
      await loadNodes();
    }
    else if (state.active === "help") view.innerHTML = renderHelp();
    else if (state.active === "history") {
      view.innerHTML = renderHistoryShell();
      await loadHistory();
    }
    if (animate) animateView();
  }

  function renderTabs() {
    $("tabs").innerHTML = state.tabs.map(([key, label]) => {
      const active = key === state.active;
      const text = state.lang === "en" ? (EN_TABS[key] || label) : label;
      return `<button id="tab-${key}" class="tab${active ? " active" : ""}" type="button"
        role="tab" aria-selected="${active}" aria-controls="${key === "terminal" ? "terminal-view" : "view"}"
        tabindex="${active ? 0 : -1}" data-tab="${key}">${esc(text)}</button>`;
    }).join("");
    const current = $(`tab-${state.active}`);
    if (current) current.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  function switchTab(key, focus = false) {
    if (!state.tabs.some(([name]) => name === key)) return;
    const wasOverlay = Boolean(state.detail || state.searchOpen);
    state.detail = null;
    state.searchOpen = false;
    state.searchToken += 1;
    state.searchLoading = false;
    clearTimeout(state.searchTimer);
    if (key === state.active) {
      if (wasOverlay) render();
      if (focus) {
        const current = $(`tab-${key}`);
        if (current) current.focus();
      }
      return;
    }
    state.active = key;
    state.historyToken += 1;
    haptic("light");
    syncTabHash();
    renderTabs();
    scrollTopSmooth();
    if (focus) {
      const current = $(`tab-${key}`);
      if (current) current.focus();
    }
    render(true);
  }

  class ApiError extends Error {
    constructor(message, status, code) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.code = code || "";
    }
  }

  async function api(path, options = {}) {
    const method = String(options.method || "GET").toUpperCase();
    const headers = { ...(options.headers || {}) };
    if (method !== "GET" && method !== "HEAD" && state.csrf) {
      headers["X-CSRF-Token"] = state.csrf;
    }
    const response = await fetch(path, {
      cache: "no-store",
      credentials: "same-origin",
      ...options,
      headers,
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = payload && payload.detail;
      const message = typeof detail === "string"
        ? detail
        : (detail && detail.message) || `HTTP ${response.status}`;
      const code = detail && typeof detail === "object" ? detail.code : "";
      throw new ApiError(message, response.status, code);
    }
    return payload;
  }

  function authErrorText(error) {
    if (error.code === "totp_replay") return "Этот код уже использован. Дождитесь следующего.";
    if (error.code === "totp_locked") return "Слишком много попыток. Подождите минуту.";
    if (error.code === "totp_invalid") return "Неверный код. Проверьте время на устройстве.";
    if (error.code === "totp_required") return "Введите код 2FA.";
    return error.message || "Не удалось войти.";
  }

  function renderAuth(message, showTotp) {
    state.authPending = true;
    clearTerminal();
    view.hidden = false;
    terminalView.hidden = true;
    view.removeAttribute("aria-labelledby");
    $("tabs").innerHTML = "";
    setStatus("warn", "нужен вход");
    const help = showTotp
      ? `<p class="hint">Код выдаёт приложение-аутентификатор. Секрет и QR можно посмотреть командой <code>sudo vpsentra-menu totp</code>. Если 2FA выключена, этот экран не появляется.</p>`
      : initData
        ? '<p class="hint">Не удалось подтвердить подпись Telegram. Откройте Mini App заново из бота.</p>'
        : '<p class="hint">Откройте это приложение кнопкой в Telegram — вход по подписи Telegram, без паролей.</p>';
    view.innerHTML = `<div class="card auth">
      <div class="auth-mark" aria-hidden="true"><img src="/logo.svg" alt=""></div>
      <h2>${showTotp ? "Подтвердите вход" : "Нужен вход"}</h2>
      <p class="hint">${esc(message || "Доступ только для администратора.")}</p>
      ${showTotp ? `<form id="totp-form" class="auth-form">
        <label for="totp-code">Код 2FA</label>
        <input id="totp-code" class="totp-input" inputmode="numeric" pattern="[0-9]*"
               autocomplete="one-time-code" maxlength="6" placeholder="000000"
               aria-describedby="totp-error" required>
        <p id="totp-error" class="error" role="alert"></p>
        <label for="auth-session-ttl">${t("Срок сессии", "Session duration")}</label>
        <select id="auth-session-ttl" class="auth-select">
          <option value="900">${t("15 минут", "15 minutes")}</option>
          <option value="3600" selected>${t("1 час", "1 hour")}</option>
          <option value="28800">${t("8 часов", "8 hours")}</option>
          <option value="86400">${t("24 часа", "24 hours")}</option>
        </select>
        <button class="primary" type="submit">${t("Войти", "Sign in")}</button>
      </form>` : ""}
      ${help}
      <button id="retry-auth" class="ghost" type="button">Повторить</button>
    </div>`;
    $("retry-auth").addEventListener("click", () => {
      state.authRetry = 0;
      state.authPending = false;
      load();
    });
    if (!showTotp) return;
    const form = $("totp-form");
    const input = $("totp-code");
    const error = $("totp-error");
    input.addEventListener("input", () => {
      const digits = input.value.replace(/\D/g, "").slice(0, 6);
      if (input.value !== digits) input.value = digits;
    });
    input.focus();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const code = (input.value || "").replace(/\D/g, "");
      if (code.length !== 6) {
        error.textContent = "Введите 6 цифр.";
        input.focus();
        return;
      }
      const button = form.querySelector("button");
      button.disabled = true;
      button.textContent = "Проверяю…";
      try {
        const data = await api("/api/session", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            initData,
            totp: code,
            sessionTtl: Number(($("auth-session-ttl") || {}).value || 3600),
          }),
        });
        state.csrf = (data && data.csrf) || "";
        state.authPending = false;
        state.authRetry = 0;
        await load();
      } catch (authError) {
        error.textContent = authErrorText(authError);
        button.disabled = false;
        button.textContent = "Войти";
        input.value = "";
        input.focus();
      }
    });
  }

  async function authenticate() {
    if (!initData) {
      renderAuth("Откройте это приложение кнопкой в Telegram.", false);
      return false;
    }
    try {
      const data = await api("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initData }),
      });
      state.csrf = (data && data.csrf) || "";
      return true;
    } catch (error) {
      if (error.code === "totp_required") {
        renderAuth("Введите код из приложения-аутентификатора.", true);
      } else {
        renderAuth(authErrorText(error), false);
      }
      return false;
    }
  }

  async function loadMeta() {
    if (state.metaLoaded) return;
    try {
      const meta = await api("/api/meta");
      state.metaLoaded = true;
      state.version = meta.version || "";
      state.csrf = meta.csrf || state.csrf;
      if (!state.lang) state.lang = meta.language || "ru";
      updateLangButton();
      updateThemeButton();
      const build = $("build");
      if (build) build.textContent = state.version ? `v${state.version}` : "";
      state.terminalOrigin = meta.terminal_origin || "";
      state.diagnostics = meta.diagnostics || null;
      state.tabs = [...BASE_TABS, ["terminal", "Терминал"]];
      syncTabHash();
      renderTabs();
    } catch (_) {
      renderTabs();
    }
  }

  function setBusy(value) {
    const button = $("refresh");
    button.classList.toggle("is-loading", value);
    button.disabled = value;
    main.setAttribute("aria-busy", value ? "true" : "false");
  }

  async function load() {
    if (state.authPending || state.loading) return;
    state.loading = true;
    setBusy(true);
    let retry = false;
    try {
      const snapshot = await api("/api/status");
      state.snapshot = snapshot;
      state.authRetry = 0;
      await loadMeta();
      await loadSessionInfo();
      await render();
      if (state.updateRequest && !state.updateTimer) startUpdatePolling();
    } catch (error) {
      if (error.status === 401) {
        if (state.authRetry > 0) {
          renderAuth("Сессия не сохраняется. Откройте Mini App заново из Telegram.", false);
        } else {
          state.authRetry += 1;
          retry = await authenticate();
        }
      } else if (state.snapshot) {
        showToast("Не удалось обновить данные");
        setStatus("bad", "ошибка обновления", ago(state.snapshot.age));
      } else {
        renderError(error.message);
      }
    } finally {
      state.loading = false;
      setBusy(false);
    }
    if (retry) {
      state.authPending = false;
      await load();
    }
  }

  applyTheme();
  try {
    if (tg) {
      if (tg.ready) tg.ready();
      if (tg.expand) tg.expand();
      if (tg.enableClosingConfirmation) tg.enableClosingConfirmation();
      if (tg.BackButton) {
        tg.BackButton.onClick(() => {
          if (state.detail) closeDetail();
          else if (state.searchOpen) {
            state.searchOpen = false;
            state.searchToken += 1;
            state.searchLoading = false;
            clearTimeout(state.searchTimer);
            render(true);
          }
        });
      }
      if (tg.MainButton) {
        tg.MainButton.onClick(() => {
          if (state.active === "maintenance") saveSessionTtl();
        });
      }
      if (tg.onEvent) tg.onEvent("themeChanged", applyTheme);
    }
  } catch (_) { /* Telegram API не критичен */ }

  view.setAttribute("role", "tabpanel");
  terminalView.setAttribute("role", "tabpanel");

  $("search").addEventListener("click", () => {
    state.searchOpen = !state.searchOpen;
    state.searchToken += 1;
    state.searchLoading = false;
    state.searchError = "";
    state.searchServer = null;
    clearTimeout(state.searchTimer);
    if (state.searchOpen) {
      state.detail = null;
      state.searchQuery = "";
    }
    render(true);
    if (state.searchOpen) {
      const input = $("global-search");
      if (input) input.focus();
    }
  });

  $("refresh").addEventListener("click", async () => {
    if (state.loading || state.authPending) return;
    await load();
    if (!state.authPending && state.snapshot) showToast("Обновлено");
  });

  const tabsBar = $("tabs");
  let tabsDrag = null;
  let tabsDragged = false;

  tabsBar.addEventListener("wheel", (event) => {
    if (event.ctrlKey) return;
    if (tabsBar.scrollWidth - tabsBar.clientWidth <= 0) return;
    const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
    if (!delta) return;
    const before = tabsBar.scrollLeft;
    tabsBar.scrollLeft += delta;
    if (tabsBar.scrollLeft !== before) event.preventDefault();
  }, { passive: false });

  tabsBar.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "mouse" || event.button !== 0) return;
    tabsDrag = { x: event.clientX, left: tabsBar.scrollLeft, moved: false };
    tabsDragged = false;
  });

  tabsBar.addEventListener("pointermove", (event) => {
    if (!tabsDrag || event.pointerType !== "mouse") return;
    const dx = event.clientX - tabsDrag.x;
    if (!tabsDrag.moved && Math.abs(dx) < 6) return;
    if (!tabsDrag.moved) {
      tabsDrag.moved = true;
      tabsBar.classList.add("is-dragging");
      try { tabsBar.setPointerCapture(event.pointerId); } catch (_) { /* не критично */ }
    }
    tabsBar.scrollLeft = tabsDrag.left - dx;
  });

  const endTabsDrag = (event) => {
    if (!tabsDrag) return;
    if (tabsDrag.moved) {
      tabsDragged = true;
      tabsBar.classList.remove("is-dragging");
    }
    if (tabsBar.hasPointerCapture && tabsBar.hasPointerCapture(event.pointerId)) {
      tabsBar.releasePointerCapture(event.pointerId);
    }
    tabsDrag = null;
  };
  tabsBar.addEventListener("pointerup", endTabsDrag);
  tabsBar.addEventListener("pointercancel", endTabsDrag);

  tabsBar.addEventListener("click", (event) => {
    if (tabsDragged) { tabsDragged = false; return; }
    const tab = event.target.closest(".tab");
    if (tab) switchTab(tab.dataset.tab);
  });

  $("tabs").addEventListener("keydown", (event) => {
    const tabs = [...$("tabs").querySelectorAll(".tab")];
    const index = tabs.indexOf(document.activeElement);
    if (index < 0) return;
    let next = null;
    if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = tabs.length - 1;
    if (next !== null) {
      event.preventDefault();
      switchTab(tabs[next].dataset.tab, true);
    }
  });

  view.addEventListener("click", (event) => {
    if (event.target.closest("[data-detail-back]")) {
      closeDetail();
      return;
    }
    if (event.target.closest("[data-search-close]")) {
      state.searchOpen = false;
      state.searchToken += 1;
      state.searchLoading = false;
      clearTimeout(state.searchTimer);
      render(true);
      return;
    }
    const searchAudit = event.target.closest("[data-search-audit]");
    if (searchAudit) { switchTab("audit"); return; }
    const searchAlert = event.target.closest("[data-search-alert]");
    if (searchAlert) { switchTab("alerts"); return; }
    const searchInbound = event.target.closest("[data-search-inbound]");
    if (searchInbound) { switchTab("traffic"); return; }
    const searchSubscription = event.target.closest("[data-search-subscription]");
    if (searchSubscription) { switchTab("subs"); return; }
    if (event.target.closest("[data-retry-search]")) {
      scheduleServerSearch(state.searchQuery);
      return;
    }
    const searchTab = event.target.closest("[data-search-tab]");
    if (searchTab) {
      switchTab(searchTab.dataset.searchTab || "overview");
      return;
    }
    const searchService = event.target.closest("[data-search-service]");
    if (searchService) {
      openDetail("service", searchService.dataset.searchService || "");
      return;
    }
    const searchSub = event.target.closest("[data-search-sub]");
    if (searchSub) {
      openDetail("sub", Number(searchSub.dataset.searchSub));
      return;
    }
    const metric = event.target.closest("[data-metric]");
    if (metric) {
      openDetail("metric", metric.dataset.metric || "cpu");
      return;
    }
    const check = event.target.closest("[data-check]");
    if (check) {
      openDetail("check", Number(check.dataset.check));
      return;
    }
    const incident = event.target.closest("[data-incident-key]");
    if (incident) {
      openDetail("incident", incident.dataset.incidentKey || "");
      return;
    }
    const incidentHours = event.target.closest("[data-incident-hours]");
    if (incidentHours) {
      const value = Number(incidentHours.dataset.incidentHours);
      state.incidentHours = [24, 168].includes(value) ? value : 24;
      state.incidentData = null;
      state.incidentError = "";
      render();
      return;
    }
    if (event.target.closest("[data-incident-retry]")) {
      if (state.detail) loadIncident(String(state.detail.id));
      return;
    }
    if (event.target.closest("[data-audit-refresh]")) {
      loadAudit(true);
      return;
    }
    const auditFilter = event.target.closest("[data-audit-filter]");
    if (auditFilter) {
      const value = auditFilter.dataset.auditFilter || "all";
      state.auditFilter = ["all", "denied", "actions"].includes(value) ? value : "all";
      state.auditRows = [];
      state.auditOffset = 0;
      render();
      return;
    }
    if (event.target.closest("[data-audit-more]")) {
      state.auditOffset = state.auditRows.length;
      loadAudit(false);
      return;
    }
    const auditRowButton = event.target.closest("[data-audit-row]");
    if (auditRowButton) {
      openDetail("audit", Number(auditRowButton.dataset.auditRow));
      return;
    }
    if (event.target.closest("[data-refresh-terminal]")) {
      loadTerminalAdmin(true);
      return;
    }
    const terminateSession = event.target.closest("[data-terminate-session]");
    if (terminateSession) {
      terminateTerminalSession(terminateSession.dataset.terminateSession || "");
      return;
    }
    if (event.target.closest("[data-refresh-webapp-sessions]")) {
      loadWebappSessions(true);
      return;
    }
    const revokeWebapp = event.target.closest("[data-revoke-webapp-session]");
    if (revokeWebapp) {
      revokeWebappSession(revokeWebapp.dataset.revokeWebappSession || "");
      return;
    }
    if (event.target.closest("[data-backup-export]")) {
      exportBackup();
      return;
    }
    if (event.target.closest("[data-backup-dry-run]")) {
      importBackup(true);
      return;
    }
    if (event.target.closest("[data-backup-import]")) {
      importBackup(false);
      return;
    }
    const logs = event.target.closest("[data-service-logs]");
    if (logs) {
      const name = logs.dataset.serviceLogs || "";
      state.serviceLogs[name] = undefined;
      loadServiceLogs(name, true);
      return;
    }
    const hoursButton = event.target.closest("[data-metric-hours]");
    if (hoursButton) {
      const value = Number(hoursButton.dataset.metricHours);
      state.metricHours = [24, 168, 720].includes(value) ? value : 24;
      render();
      return;
    }
    if (event.target.closest("[data-session-save]")) {
      saveSessionTtl();
      return;
    }
    if (event.target.closest("[data-session-logout]")) {
      logoutSession();
      return;
    }
    if (event.target.closest("[data-dashboard-toggle]")) {
      state.dashboardOpen = !state.dashboardOpen;
      render();
      return;
    }
    const pin = event.target.closest("[data-pin]");
    if (pin) {
      const name = pin.dataset.pin || "";
      if (!name) return;
      if (state.pins.has(name)) state.pins.delete(name);
      else state.pins.add(name);
      savePins();
      render();
      return;
    }
    const service = event.target.closest("[data-service]");
    if (service) {
      openDetail("service", service.dataset.service || "");
      return;
    }
    const sub = event.target.closest("[data-sub]");
    if (sub) {
      openDetail("sub", Number(sub.dataset.sub));
      return;
    }
    const reportButton = event.target.closest("[data-report]");
    if (reportButton) {
      downloadReport(reportButton.dataset.report || "json");
      return;
    }
    const exportButton = event.target.closest("[data-export-subs]");
    if (exportButton) {
      exportSubs(exportButton.dataset.exportSubs || "csv");
      return;
    }
    const nav = event.target.closest("[data-nav]");
    if (nav) {
      switchTab(nav.dataset.nav);
      return;
    }
    if (event.target.closest("[data-cancel-update]")) {
      const button = event.target.closest("[data-cancel-update]");
      cancelUpdateRequest(button.dataset.cancelUpdate || "");
      return;
    }
    if (event.target.closest("[data-refresh-update-center]")) {
      loadUpdateCenter(true);
      return;
    }
    if (event.target.closest("[data-request-update]")) {
      requestUpdate();
      return;
    }
    if (event.target.closest("[data-check-update]")) {
      loadUpdate(true);
      return;
    }
    if (event.target.closest("[data-retry]")) {
      load();
      return;
    }
    const hours = event.target.closest("[data-hours]");
    if (hours) {
      const requested = Number(hours.dataset.hours);
      state.historyHours = [24, 168, 720].includes(requested) ? requested : 24;
      render();
    }
  });

  view.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest("[data-incident-key]");
    if (!row) return;
    event.preventDefault();
    openDetail("incident", row.dataset.incidentKey || "");
  });

  view.addEventListener("input", (event) => {
    if (event.target.id === "subs-search") {
      state.subsQuery = event.target.value;
      applySubsFilter();
    }
    if (event.target.id === "global-search") {
      state.searchQuery = event.target.value;
      applySearchFilter();
      scheduleServerSearch(state.searchQuery);
    }
    if (event.target.id === "audit-action") {
      state.auditAction = event.target.value.trim();
      clearTimeout(state.auditTimer);
      state.auditTimer = setTimeout(() => {
        if (state.active === "audit" && !state.detail) loadAudit(true);
      }, 350);
    }
    if (event.target.id === "backup-passphrase") {
      state.backupPassphrase = event.target.value;
    }
  });

  view.addEventListener("change", (event) => {
    const dash = event.target.closest("[data-dash]");
    if (dash) {
      const key = dash.dataset.dash;
      if (key in state.dashboard) {
        state.dashboard[key] = Boolean(dash.checked);
        saveDashboard();
        render();
      }
      return;
    }
    if (event.target.id === "subs-sort") {
      state.subsSort = event.target.value;
      state.subsQuery = (($("subs-search") || {}).value || "");
      renderSubs();
    }
    if (event.target.id === "subs-filter") {
      state.subsFilter = event.target.value;
      applySubsFilter();
    }
    if (event.target.id === "backup-file") {
      const file = event.target.files && event.target.files[0];
      if (file) {
        file.text().then((text) => {
          state.backupFile = { name: String(file.name).slice(0, 120), content: text };
          const name = $("backup-file-name");
          if (name) name.textContent = state.backupFile.name;
        }).catch(() => showToast(t("Не удалось прочитать файл", "Could not read file")));
      }
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !state.authPending) load();
  });

  window.addEventListener("beforeunload", () => {
    if (state.timer) clearInterval(state.timer);
  });

  new MutationObserver(() => translateDom(view)).observe(view, {
    childList: true,
    subtree: true,
  });

  $("lang").addEventListener("click", () => {
    state.lang = state.lang === "en" ? "ru" : "en";
    try { localStorage.setItem("vpsentra.lang", state.lang); } catch (_) { /* ignore */ }
    updateLangButton();
    updateThemeButton();
    renderTabs();
    render(true);
  });

  $("theme").addEventListener("click", cycleTheme);

  updateLangButton();
  updateThemeButton();
  syncTabHash();
  renderTabs();
  load();
  state.timer = setInterval(() => {
    if (!document.hidden && !state.authPending) load();
  }, 20000);
})();
