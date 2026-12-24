(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const login = $("login");
  const wrap = $("terminal-wrap");
  const errorEl = $("error");
  const connectBtn = $("connect");
  const sendCodeBtn = $("send-code");
  const codeStatusEl = $("code-status");
  const codeEl = $("code");
  const totpEl = $("totp");
  const rootEl = $("root");
  const rootRow = $("root-row");
  const modeEl = $("mode");
  const connEl = $("conn");
  const keysToggle = $("keyboard-toggle");
  const keysEl = $("virtual-keys");
  const keysMore = $("keys-more");
  const keysExtra = $("keys-extra");
  const lostEl = $("lost");
  const lostLoginBtn = $("lost-login");
  const leaveEl = $("leave-confirm");
  const leaveCancelBtn = $("leave-cancel");
  const leaveOkBtn = $("leave-ok");
  const copyBtn = $("copy-btn");
  const pasteBtn = $("paste-btn");
  const toastEl = $("term-toast");
  const clipEl = $("clip");
  const clipTitle = $("clip-title");
  const clipText = $("clip-text");
  const clipHint = $("clip-hint");
  const clipCopyBtn = $("clip-copy");
  const clipSendBtn = $("clip-send");
  const clipCloseBtn = $("clip-close");
  let toastTimer = 0;
  let clipMode = "";

  // initData приходит из Telegram (hash) или от родительского Mini App через
  // postMessage. В URL его не оставляем — это одноразовый админ-креденшел.
  const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
  let initData = hash.get("tgWebAppData") || "";
  if (initData) {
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
    if (!event.data || event.data.type !== "vpsentra-init") return;
    if (!originAllowed(event.origin)) return;
    initData = String(event.data.initData || "").slice(0, 8192);
  }

  window.addEventListener("message", (event) => {
    if (!event.data || event.data.type !== "vpsentra-init") return;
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
  let fitFrame = 0;
  let writeFrame = 0;
  let writeQueue = [];
  let idleTimer = 0;
  let lastCols = 0;
  let lastRows = 0;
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
    wakeCursor();
    if (socket && socket.readyState === WebSocket.OPEN) socket.send(data);
  }

  // Экранная клавиатура и системная клавиатура меняют видимую высоту.
  // Терминал подстраивается под visualViewport, чтобы строка ввода не уезжала.
  function updateViewport() {
    const height = window.visualViewport
      ? window.visualViewport.height
      : window.innerHeight;
    if (height > 0) {
      document.documentElement.style.setProperty("--app-height", `${Math.round(height)}px`);
    }
    scheduleFit();
  }

  function scheduleFit() {
    if (fitFrame) return;
    fitFrame = requestAnimationFrame(() => {
      fitFrame = 0;
      if (fit && term && !wrap.hidden) {
        fit.fit();
        sendResize();
      }
    });
  }

  // Вывод сервера приходит пачками. Копим его до кадра и пишем одним куском,
  // чтобы на телефоне не было лишних перерисовок.
  function flushTerminalWrites() {
    writeFrame = 0;
    if (!term || !writeQueue.length) return;
    let size = 0;
    for (const chunk of writeQueue) size += chunk.length;
    const merged = new Uint8Array(size);
    let offset = 0;
    for (const chunk of writeQueue) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }
    writeQueue = [];
    term.write(merged);
  }

  function queueTerminalWrite(chunk) {
    writeQueue.push(chunk);
    if (writeFrame) return;
    if (document.hidden) {
      flushTerminalWrites();
      return;
    }
    writeFrame = requestAnimationFrame(flushTerminalWrites);
  }

  function setCursorBlink(on) {
    if (term && term.options && term.options.cursorBlink !== on) {
      term.options.cursorBlink = on;
    }
  }

  // Мигающий курсор — лишняя перерисовка. После 15 секунд без ввода выключаем
  // его, а на первом нажатии включаем снова.
  function wakeCursor() {
    setCursorBlink(true);
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      setCursorBlink(false);
      idleTimer = 0;
    }, 15000);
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
    if (term.cols === lastCols && term.rows === lastRows) return;
    lastCols = term.cols;
    lastRows = term.rows;
    socket.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
  }

  // Буфер обмена. В Telegram WebView и iframe системный clipboard API часто
  // закрыт, поэтому при отказе открываем своё поле: текст можно скопировать
  // долгим нажатием или вставить долгим нажатием в поле.
  function toast(text) {
    if (!toastEl) return;
    toastEl.textContent = text;
    toastEl.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, 1800);
  }

  function terminalScreenText() {
    if (!term || !term.buffer || !term.buffer.active) return "";
    const buffer = term.buffer.active;
    const rows = [];
    for (let row = buffer.baseY; row < buffer.baseY + term.rows; row += 1) {
      const line = buffer.getLine(row);
      if (line) rows.push(line.translateToString(true));
    }
    return rows.join("\n").replace(/\s+$/, "");
  }

  function terminalSelection() {
    if (!term) return "";
    try {
      if (term.hasSelection && term.hasSelection()) return term.getSelection();
    } catch (_) {
      /* нет доступа к выделению */
    }
    return "";
  }

  function legacyCopy(text) {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    area.setSelectionRange(0, area.value.length);
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_) {
      ok = false;
    }
    area.remove();
    return ok;
  }

  function openClip(mode, text, hint) {
    if (!clipEl) return;
    clipMode = mode;
    clipEl.hidden = false;
    clipText.value = text || "";
    clipText.readOnly = mode === "copy";
    clipTitle.textContent = mode === "copy" ? "Копирование текста" : "Вставка текста";
    clipHint.textContent = hint || "";
    clipCopyBtn.hidden = mode !== "copy";
    clipSendBtn.hidden = mode !== "paste";
    clipText.focus();
    if (mode === "copy") clipText.select();
  }

  function closeClip() {
    if (!clipEl) return;
    clipEl.hidden = true;
    clipText.value = "";
    clipHint.textContent = "";
    clipMode = "";
    if (term && !wrap.hidden) term.focus();
  }

  async function copyTerminal() {
    const selected = terminalSelection();
    const text = selected || terminalScreenText();
    if (!text) {
      toast("В терминале пока нет текста");
      return;
    }
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        toast(selected ? "Скопировано" : "Скопирован экран");
        return;
      } catch (_) {
        /* ниже резервный способ */
      }
    }
    if (legacyCopy(text)) {
      toast(selected ? "Скопировано" : "Скопирован экран");
      return;
    }
    openClip(
      "copy",
      text,
      "Браузер не дал доступ к буферу. Нажмите и удерживайте текст, выберите «Копировать».",
    );
  }

  function pasteIntoTerminal(text) {
    if (typeof text !== "string" || !text) return;
    if (clipMode === "paste") closeClip();
    if (term && typeof term.paste === "function") {
      term.paste(text);
    } else {
      sendTerminal(text);
    }
    if (term) term.focus();
    toast("Вставлено");
  }

  async function pasteTerminal() {
    if (
      navigator.clipboard &&
      typeof navigator.clipboard.readText === "function" &&
      window.isSecureContext
    ) {
      try {
        const text = await navigator.clipboard.readText();
        if (text) {
          pasteIntoTerminal(text);
          return;
        }
      } catch (_) {
        /* нет доступа — откроем поле вставки */
      }
    }
    openClip(
      "paste",
      "",
      "Нажмите и удерживайте поле, выберите «Вставить», затем «Вставить в терминал».",
    );
  }

  function startTerminal() {
    wrap.hidden = false;
    try {
      if (!window.Terminal || !window.FitAddon) {
        throw new Error("Не загрузился xterm.js. Обновите страницу.");
      }
      if (!term) {
        const mobile = Boolean(
          window.matchMedia && window.matchMedia("(pointer: coarse)").matches
        );
        term = new window.Terminal({
          cursorBlink: true,
          fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
          fontSize: mobile || window.innerWidth < 480 ? 13 : 14,
          theme: {
            background: "#0b0f14",
            foreground: "#e6edf3",
            cursor: "#4cc2ff",
            cursorAccent: "#04202d",
            selectionBackground: "rgba(76, 194, 255, .28)",
          },
          scrollback: 2000,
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
      if (lostEl) lostEl.hidden = true;
      if (leaveEl) leaveEl.hidden = true;
      updateViewport();
      fit.fit();
      lastCols = 0;
      lastRows = 0;
      sendResize();
      term.focus();
      wakeCursor();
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
    if (fitFrame) cancelAnimationFrame(fitFrame);
    if (writeFrame) cancelAnimationFrame(writeFrame);
    fitFrame = 0;
    writeFrame = 0;
    writeQueue = [];
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = 0;
    lastCols = 0;
    lastRows = 0;
    closeClip();
    if (lostEl) lostEl.hidden = true;
    if (leaveEl) leaveEl.hidden = true;
    wrap.hidden = true;
    login.hidden = false;
    setConnected(false, text || "отключено");
    connectBtn.disabled = false;
  }

  async function requestCode() {
    setError("");
    if (codeStatusEl) codeStatusEl.textContent = "";
    sendCodeBtn.disabled = true;
    try {
      const response = await fetch("/api/code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initData }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.detail || "Не удалось отправить код.");
      }
      if (codeStatusEl) codeStatusEl.textContent = "Код отправлен в Telegram. Он действует 5 минут.";
      codeEl.focus();
    } catch (error) {
      setError(error.message || "Не удалось отправить код.");
    } finally {
      sendCodeBtn.disabled = false;
    }
  }

  async function connect() {
    setError("");
    const code = (codeEl.value || "").replace(/\D/g, "");
    if (code.length !== 6) {
      setError("Введите 6-значный код из Telegram.");
      return;
    }
    const totp = (totpEl.value || "").replace(/\D/g, "");
    if (totp.length !== 6) {
      setError("Введите 6-значный код из приложения-аутентификатора.");
      totpEl.focus();
      return;
    }
    connectBtn.disabled = true;
    try {
      const response = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          initData,
          code,
          totp: totpEl.value.replace(/\D/g, ""),
          root: !rootRow.hidden && rootEl.checked,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.detail || "Не удалось войти.");
      }
      rootSession = Boolean(data.root);
      modeEl.textContent = rootSession ? "root" : "shell";
      modeEl.classList.toggle("root", rootSession);
      startTerminal();
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      socket = new WebSocket(
        `${scheme}://${location.host}/ws?ticket=${encodeURIComponent(data.ticket || "")}`
      );
      socket.binaryType = "arraybuffer";
      socket.onopen = () => {
        setConnected(true, "подключено");
        lastCols = 0;
        lastRows = 0;
        sendResize();
        term.focus();
        wakeCursor();
      };
      socket.onmessage = (event) => {
        queueTerminalWrite(new Uint8Array(event.data));
      };
      socket.onclose = (event) => {
        socket = null;
        if (event.code === 1000) {
          stopTerminal("сессия завершена");
          return;
        }
        // Тикет одноразовый: тихо переподключиться нельзя. Оставляем вывод
        // на экране, чтобы его можно было скопировать, и предлагаем войти снова.
        if (leaveEl) leaveEl.hidden = true;
        setConnected(false, "соединение потеряно");
        if (lostEl) lostEl.hidden = false;
      };
      socket.onerror = () => {
        setConnected(false, "ошибка связи");
      };
    } catch (error) {
      setError(error.message || "Ошибка входа.");
      connectBtn.disabled = false;
    }
  }

  connectBtn.addEventListener("click", connect);
  sendCodeBtn.addEventListener("click", requestCode);
  if (lostLoginBtn) {
    lostLoginBtn.addEventListener("click", () => stopTerminal("сессия завершена"));
  }
  if (leaveCancelBtn) {
    leaveCancelBtn.addEventListener("click", () => {
      if (leaveEl) leaveEl.hidden = true;
      if (term) term.focus();
    });
  }
  if (leaveOkBtn) {
    leaveOkBtn.addEventListener("click", () => {
      if (leaveEl) leaveEl.hidden = true;
      stopTerminal("вы вышли");
    });
  }
  codeEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter") connect();
  });
  totpEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter") connect();
  });
  $("disconnect").addEventListener("click", () => {
    if (leaveEl) {
      leaveEl.hidden = false;
    } else {
      stopTerminal("вы вышли");
    }
  });
  if (copyBtn) copyBtn.addEventListener("click", copyTerminal);
  if (pasteBtn) pasteBtn.addEventListener("click", pasteTerminal);
  if (clipEl) {
    clipCloseBtn.addEventListener("click", closeClip);
    clipCopyBtn.addEventListener("click", async () => {
      const text = clipText.value;
      if (!text) return;
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(text);
          toast("Скопировано");
          closeClip();
          return;
        } catch (_) {
          /* пробуем старый способ */
        }
      }
      if (legacyCopy(text)) {
        toast("Скопировано");
        closeClip();
      } else {
        clipHint.textContent =
          "Не удалось скопировать автоматически. Нажмите и удерживайте текст, выберите «Копировать».";
        clipText.focus();
        clipText.select();
      }
    });
    clipSendBtn.addEventListener("click", () => pasteIntoTerminal(clipText.value));
    clipText.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        pasteIntoTerminal(clipText.value);
      }
    });
  }
  document.addEventListener(
    "keydown",
    (event) => {
      if (wrap.hidden) return;
      if (event.key === "Escape" && leaveEl && !leaveEl.hidden) {
        leaveEl.hidden = true;
        if (term) term.focus();
        return;
      }
      const mod = event.ctrlKey || event.metaKey;
      if (!mod || !event.shiftKey) return;
      const key = String(event.key || "").toLowerCase();
      if (key === "c") {
        event.preventDefault();
        copyTerminal();
      } else if (key === "v") {
        event.preventDefault();
        pasteTerminal();
      }
    },
    true,
  );

  if (keysToggle && keysEl) {
    const setKeysOpen = (open) => {
      keysEl.hidden = !open;
      keysToggle.setAttribute("aria-expanded", open ? "true" : "false");
      keysToggle.classList.toggle("active", open);
      scheduleFit();
    };
    if (keysMore && keysExtra) {
      keysMore.addEventListener("click", () => {
        const open = keysExtra.hidden;
        keysExtra.hidden = !open;
        keysMore.setAttribute("aria-expanded", open ? "true" : "false");
        scheduleFit();
      });
    }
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
      if (!button || button === keysMore) return;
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
  window.addEventListener("resize", updateViewport);
  window.addEventListener("orientationchange", updateViewport);
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", updateViewport);
    window.visualViewport.addEventListener("scroll", updateViewport);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      flushTerminalWrites();
      updateViewport();
    }
  });
  updateViewport();

  loadHealth();
})();
