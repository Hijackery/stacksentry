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
  const challengeDetails = $("challenge-details");
  const challengeEl = $("challenge");
  const sendChallengeBtn = $("send-challenge");
  const tokenDetails = $("token-details");
  const modeEl = $("mode");
  const connEl = $("conn");
  const setupEl = $("setup");
  const setupQr = $("setup-qr");
  const setupSecret = $("setup-secret");
  const keysEl = $("virtual-keys");
  const keyToggle = $("keyboard-toggle");

  // initData приходит из Telegram (hash) или от родительского Mini App через
  // postMessage. В URL его не оставляем — это одноразовый админ-креденшел.
  const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
  let initData = hash.get("tgWebAppData") || "";
  let fromMiniApp = Boolean(initData);
  if (initData) {
    tokenDetails.hidden = true;
    challengeDetails.hidden = true;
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
      fromMiniApp = true;
      tokenDetails.hidden = true;
      challengeDetails.hidden = true;
      applyRootDefault();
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
  let rootAllowed = false;
  const modifiers = { ctrl: false, alt: false };

  function applyRootDefault() {
    if (rootAllowed && fromMiniApp) rootEl.checked = true;
  }

  function sendData(data) {
    if (socket && socket.readyState === WebSocket.OPEN) socket.send(data);
  }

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
      if (data.root) {
        rootAllowed = true;
        rootRow.hidden = false;
        applyRootDefault();
      }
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
        term.onData(sendData);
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

  function resetModifiers() {
    modifiers.ctrl = false;
    modifiers.alt = false;
    keysEl.querySelectorAll("[data-mod]").forEach((button) => {
      button.classList.remove("active");
      button.setAttribute("aria-pressed", "false");
    });
  }

  function toggleKeyboard(show) {
    const visible = show === undefined ? keysEl.hidden : show;
    keysEl.hidden = !visible;
    keyToggle.setAttribute("aria-expanded", String(visible));
    keyToggle.classList.toggle("active", visible);
    if (!visible) resetModifiers();
    if (fit && term) {
      requestAnimationFrame(() => {
        fit.fit();
        sendResize();
      });
    }
  }

  function keyPayload(button) {
    const char = button.dataset.char;
    if (char === undefined) return button.dataset.seq || "";
    if (modifiers.ctrl) {
      const code = char.toUpperCase().charCodeAt(0);
      if (code >= 64 && code <= 95) return String.fromCharCode(code - 64);
    }
    if (modifiers.alt) return "\x1b" + char;
    return char;
  }

  function pressKey(button) {
    const mod = button.dataset.mod;
    if (mod) {
      modifiers[mod] = !modifiers[mod];
      button.classList.toggle("active", modifiers[mod]);
      button.setAttribute("aria-pressed", String(modifiers[mod]));
      return;
    }
    const payload = keyPayload(button);
    if (payload) sendData(payload);
    if (modifiers.ctrl || modifiers.alt) resetModifiers();
  }

  keysEl.addEventListener("pointerdown", (event) => {
    const button = event.target.closest("button");
    if (!button || !keysEl.contains(button)) return;
    event.preventDefault();
    pressKey(button);
  });
  keysEl.addEventListener("click", (event) => {
    if (event.detail !== 0) return;
    const button = event.target.closest("button");
    if (button) pressKey(button);
  });
  keyToggle.addEventListener("click", () => toggleKeyboard());

  function stopTerminal(text) {
    if (socket) {
      socket.onclose = null;
      socket.close();
      socket = null;
    }
    wrap.hidden = true;
    login.hidden = false;
    toggleKeyboard(false);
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
          challenge: initData ? "" : challengeEl.value.replace(/\D/g, ""),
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

  sendChallengeBtn.addEventListener("click", async () => {
    setError("");
    sendChallengeBtn.disabled = true;
    try {
      const response = await fetch("/api/challenge", { method: "POST" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Не удалось отправить код.");
      challengeEl.value = "";
      challengeEl.placeholder = `Код отправлен, живёт ${data.expires_in || 120} с`;
      challengeEl.focus();
    } catch (error) {
      setError(error.message || "Не удалось отправить код.");
    } finally {
      sendChallengeBtn.disabled = false;
    }
  });

  connectBtn.addEventListener("click", connect);
  totpEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter") connect();
  });
  $("disconnect").addEventListener("click", () => stopTerminal("вы вышли"));
  window.addEventListener("resize", () => {
    if (fit && term) {
      fit.fit();
      sendResize();
    }
  });

  loadHealth();
})();
