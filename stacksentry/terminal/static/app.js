(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const login = $("login");
  const wrap = $("terminal-wrap");
  const errorEl = $("error");
  const connectBtn = $("connect");
  const totpEl = $("totp");
  const tokenEl = $("token");
  const rootEl = $("root");
  const rootRow = $("root-row");
  const rootOffEl = $("root-off");
  const tokenRow = $("token-row");
  const modeEl = $("mode");
  const connEl = $("conn");
  const setupEl = $("setup");
  const setupQr = $("setup-qr");
  const setupSecret = $("setup-secret");
  const keysToggle = $("keyboard-toggle");
  const keysEl = $("virtual-keys");

  // initData приходит из Telegram (hash) или от родительского Mini App через
  // postMessage. В URL его не оставляем — это одноразовый админ-креденшел.
  const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
  let initData = hash.get("tgWebAppData") || "";
  if (initData) {
    tokenRow.hidden = true;
    history.replaceState(null, "", location.pathname + location.search);
  }
  let parentOrigins = null;
  const pendingMessages = [];

  function originMatches(origin, pattern) {
    if (!pattern.includes("*")) return origin === pattern;
    const escaped = pattern
      .replace(/[.+?^${}()|[\]\\]/g, "\\$&")
      .replace(/\*/g, ".*");
    return new RegExp(`^${escaped}$`).test(origin);
  }

  function originAllowed(origin) {
    if (!Array.isArray(parentOrigins)) return false;
    return parentOrigins.some((pattern) => originMatches(origin, String(pattern)));
  }

  function acceptMessage(event) {
    if (!event.data || event.data.type !== "stacksentry-init") return;
    if (!originAllowed(event.origin)) return;
    initData = String(event.data.initData || "").slice(0, 8192);
    if (initData) {
      tokenRow.hidden = true;
      loadSetup();
    }
  }

  window.addEventListener("message", (event) => {
    if (!event.data || event.data.type !== "stacksentry-init") return;
    if (parentOrigins === null) {
      pendingMessages.push(event);
      return;
    }
    acceptMessage(event);
  });

  let socket = null;
  let term = null;
  let fit = null;
  let rootSession = false;
  const keyMods = { ctrl: false, alt: false };

  // Последовательности для экранных клавиш: однобуквенные символы берутся из
  // data-key как есть, именованные — из этой таблицы.
  const KEY_SEQUENCES = {
    esc: "\u001b",
    tab: "\t",
    enter: "\r",
    backspace: "\u007f",
    delete: "\u001b[3~",
    space: " ",
    up: "\u001b[A",
    down: "\u001b[B",
    right: "\u001b[C",
    left: "\u001b[D",
    home: "\u001b[H",
    end: "\u001b[F",
    pgup: "\u001b[5~",
    pgdn: "\u001b[6~",
  };

  function setError(text) {
    errorEl.textContent = text || "";
  }

  function setConnected(ok, text) {
    connEl.textContent = text;
    connEl.classList.toggle("down", !ok);
  }

  async function loadSetup() {
    if (!initData || !setupEl) return;
    try {
      const response = await fetch("/api/setup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initData }),
      });
      if (!response.ok) return;
      const data = await response.json();
      setupQr.innerHTML = String(data.qr_svg || "");
      setupSecret.textContent = String(data.secret || "");
      setupEl.hidden = !data.qr_svg;
    } catch (_) {
      /* Настройка не критична: обычный вход с уже добавленным кодом работает. */
    }
  }

  async function loadHealth() {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json();
      parentOrigins = Array.isArray(data.parent_origins)
        ? data.parent_origins.map((item) => String(item))
        : [];
      while (pendingMessages.length) acceptMessage(pendingMessages.shift());
      if (data.root) rootRow.hidden = false;
      else if (rootOffEl) rootOffEl.hidden = false;
      if (data.setup) await loadSetup();
    } catch (_) {
      /* health не критичен */
    } finally {
      if (parentOrigins === null) {
        parentOrigins = [];
        pendingMessages.length = 0;
      }
    }
  }

  function sendTerminal(data) {
    if (!data) return;
    if (socket && socket.readyState === WebSocket.OPEN) socket.send(data);
  }

  function updateModButtons() {
    if (!keysEl) return;
    for (const button of keysEl.querySelectorAll("[data-mod]")) {
      const active = Boolean(keyMods[button.dataset.mod]);
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function withMods(input) {
    const ctrl = keyMods.ctrl;
    const alt = keyMods.alt;
    if (!ctrl && !alt) return input;
    // Модификатор «липкий» ровно на одно нажатие: иначе после Ctrl и стрелки
    // он остаётся включённым, и следующие буквы превращаются в управляющие.
    keyMods.ctrl = false;
    keyMods.alt = false;
    updateModButtons();
    let out = input;
    if (out.length !== 1) return out;
    if (ctrl) {
      const code = out.toUpperCase().charCodeAt(0);
      if (code >= 64 && code <= 95) out = String.fromCharCode(code - 64);
    }
    if (alt) out = "\u001b" + out;
    return out;
  }

  function sendResize() {
    if (!socket || socket.readyState !== WebSocket.OPEN || !term) return;
    socket.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
  }

  function startTerminal() {
    wrap.hidden = false;
    try {
      if (!window.Terminal || !window.FitAddon) {
        throw new Error("Не загрузился xterm.js. Обновите страницу.");
      }
      if (!term) {
        term = new window.Terminal({
          cursorBlink: true,
          fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
          fontSize: 14,
          theme: {
            background: "#0b0f14",
            foreground: "#e6edf3",
            cursor: "#4cc2ff",
            selectionBackground: "#223041",
          },
          scrollback: 5000,
        });
        fit = new window.FitAddon.FitAddon();
        term.loadAddon(fit);
        term.open($("terminal"));
        term.onData((data) => {
          sendTerminal(withMods(data));
        });
        term.onResize(sendResize);
      }
      login.hidden = true;
      fit.fit();
      sendResize();
      term.focus();
    } catch (error) {
      wrap.hidden = true;
      login.hidden = false;
      setError(error.message || "Не удалось запустить терминал.");
      connectBtn.disabled = false;
    }
  }

  function stopTerminal(text) {
    if (socket) {
      socket.onclose = null;
      socket.close();
      socket = null;
    }
    wrap.hidden = true;
    login.hidden = false;
    setConnected(false, text || "отключено");
    connectBtn.disabled = false;
  }

  async function connect() {
    setError("");
    const totp = (totpEl.value || "").replace(/\D/g, "");
    if (totp.length !== 6) {
      setError("Введите 6-значный код.");
      return;
    }
    connectBtn.disabled = true;
    try {
      const response = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          initData,
          token: initData ? "" : tokenEl.value.trim(),
          totp,
          root: !rootRow.hidden && rootEl.checked,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.detail || "Не удалось войти.");
      }
      rootSession = Boolean(data.root);
      if (setupEl) setupEl.hidden = true;
      modeEl.textContent = rootSession ? "root" : "shell";
      modeEl.classList.toggle("root", rootSession);
      startTerminal();
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      socket = new WebSocket(`${scheme}://${location.host}/ws`);
      socket.binaryType = "arraybuffer";
      socket.onopen = () => {
        setConnected(true, "подключено");
        sendResize();
        term.focus();
      };
      socket.onmessage = (event) => {
        term.write(new Uint8Array(event.data));
      };
      socket.onclose = () => {
        setConnected(false, "сессия завершена");
        stopTerminal("сессия завершена");
      };
      socket.onerror = () => {
        setError("Ошибка соединения с терминалом.");
      };
    } catch (error) {
      setError(error.message || "Ошибка входа.");
      connectBtn.disabled = false;
    }
  }

  connectBtn.addEventListener("click", connect);
  totpEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter") connect();
  });
  $("disconnect").addEventListener("click", () => stopTerminal("вы вышли"));

  if (keysToggle && keysEl) {
    const setKeysOpen = (open) => {
      keysEl.hidden = !open;
      keysToggle.setAttribute("aria-expanded", open ? "true" : "false");
      keysToggle.classList.toggle("active", open);
      if (fit && term) {
        fit.fit();
        sendResize();
      }
    };
    keysToggle.addEventListener("click", () => {
      setKeysOpen(keysEl.hidden);
      // На телефоне после нажатия возвращаем фокус в терминал, чтобы не
      // закрывалась системная клавиатура для букв и цифр.
      if (term) term.focus();
    });
    // Кнопка клавиш не должна забирать фокус у xterm: иначе на телефоне
    // пропадает системная клавиатура и остаются только спецклавиши.
    keysToggle.addEventListener("pointerdown", (event) => {
      event.preventDefault();
    });
    // На телефоне нажатие на кнопку не должно уводить фокус из терминала,
    // иначе пропадает системная клавиатура и печать перестаёт работать.
    keysEl.addEventListener("pointerdown", (event) => {
      const target = event.target;
      if (target && target.closest && target.closest("button")) {
        event.preventDefault();
      }
    });
    keysEl.addEventListener("click", (event) => {
      const target = event.target;
      const button = target && target.closest ? target.closest("button") : null;
      if (!button) return;
      const mod = button.dataset.mod;
      if (mod && mod in keyMods) {
        keyMods[mod] = !keyMods[mod];
        updateModButtons();
        return;
      }
      const raw = button.dataset.key;
      if (!raw) return;
      const seq = Object.prototype.hasOwnProperty.call(KEY_SEQUENCES, raw)
        ? KEY_SEQUENCES[raw]
        : raw;
      sendTerminal(withMods(seq));
    });
    // На сенсорных устройствах панель со стрелками и спецсимволами открыта
    // сразу, чтобы не искать кнопку.
    if (window.matchMedia && window.matchMedia("(pointer: coarse)").matches) {
      setKeysOpen(true);
    }
  }
  window.addEventListener("resize", () => {
    if (fit && term) {
      fit.fit();
      sendResize();
    }
  });

  loadHealth();
})();
