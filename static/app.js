(() => {
  "use strict";

  const TOKEN_STORAGE_KEY = "agent_session_token";
  const SCHEME_STORAGE_KEY = "agent-ui-color-scheme";
  const THEME_STORAGE_KEY = "agent-ui-theme";
  const VALID_THEMES = new Set([
    "default",
    "tokyo-night",
    "catppuccin",
    "nord",
    "rose-pine",
    "solarized",
    "coffee",
    "matcha",
    "gruvbox",
    "terracotta",
  ]);
  const THEME_LABELS = {
    default: "Default Slate",
    "tokyo-night": "Tokyo Night",
    catppuccin: "Catppuccin",
    nord: "Nord",
    "rose-pine": "Rosé Pine",
    solarized: "Solarized",
    coffee: "Coffee",
    matcha: "Matcha",
    gruvbox: "Gruvbox",
    terracotta: "Terracotta",
  };
  const LEFT_WIDTH_STORAGE_KEY = "agent-ui-left-panel-width";
  const RIGHT_WIDTH_STORAGE_KEY = "agent-ui-right-panel-width";
  const DEFAULT_LEFT_WIDTH = 304;
  const DEFAULT_RIGHT_WIDTH = 336;
  const MIN_LEFT_WIDTH = 272;
  const MIN_RIGHT_WIDTH = 280;
  const MAX_PANEL_WIDTH = 400;
  const MIN_CHAT_WIDTH_PX = 260;

  const PROVIDER_PRESETS = {
    gemini: {
      name: "gemini-1",
      baseUrl: "",
      model: "gemini-3.5-flash-lite",
      needsBaseUrl: false,
      needsKey: true,
    },
    groq: {
      name: "groq-llama",
      baseUrl: "https://api.groq.com/openai/v1",
      model: "llama-3.3-70b-versatile",
      needsBaseUrl: false,
      needsKey: true,
    },
    openrouter: {
      name: "openrouter-flash",
      baseUrl: "https://openrouter.ai/api/v1",
      model: "google/gemini-2.5-flash",
      needsBaseUrl: false,
      needsKey: true,
    },
    ollama: {
      name: "ollama-local",
      baseUrl: "http://localhost:11434/v1",
      model: "qwen2.5:14b",
      needsBaseUrl: true,
      needsKey: false,
    },
    custom: {
      name: "custom-llm",
      baseUrl: "",
      model: "gpt-4o-mini",
      needsBaseUrl: true,
      needsKey: true,
    },
  };

  const TRUST_MODE_HINTS = {
    strict: "Strict: confirms submits, new tabs, external navigation, JS, and sensitive actions.",
    balanced: "Balanced: confirms sensitive actions (Send, Pay, Delete); routine clicks proceed.",
    readonly: "Read-Only: allows reading & link clicks; blocks typing, submits, and mutations.",
    turbo: "Turbo: auto-proceeds without confirmations (CAPTCHAs & security walls still pause).",
  };

  const state = {
    token: "",
    ws: null,
    wsConnected: false,
    wsReconnectAttempt: 0,
    wsPingTimer: null,
    wsReconnectTimer: null,
    settings: {
      default_browser: "edge",
      trust_mode: "balanced",
      speed_profile: "fast",
      reasoning_mode: true,
      enable_alternative_strategies: true,
    },
    browser: {
      connected: false,
      mode: null,
      browser_type: "edge",
      cdp_endpoint: "",
      error: "",
    },
    tabs: [],
    activeTabIndex: null,
    llms: {
      active_profile: "",
      active_provider_label: "",
      profiles: [],
      stats: [],
    },
    workflows: [],
    google: {
      connected: false,
      has_credentials_file: false,
      email: "",
      active_account: "",
      accounts: [],
    },
    conversations: [],
    conversationId: "",
    recentTasks: [],
    activeTask: {
      running: false,
      task_id: null,
      goal: "",
      status: "idle",
      step_count: 0,
      understood_goal: "",
      checklist: [],
      pending_prompt: null,
    },
    lastUserGoal: "",
    leftOpenDesktop: true,
    rightOpenDesktop: true,
    leftPanelWidth: DEFAULT_LEFT_WIDTH,
    rightPanelWidth: DEFAULT_RIGHT_WIDTH,
    activeDrawer: null, // "left" | "right" | null
    drawerTriggerEl: null,
    lastActiveSelectSig: "",
    lastListRunningState: null,
    lastConfirmAction: null,
    pendingConfirmAction: null,
  };

  // DOM References
  const el = {
    appHeader: document.querySelector(".app-header"),
    workspaceShell: document.getElementById("workspace-shell"),
    controlsPanel: document.getElementById("controls-panel"),
    modelsPanel: document.getElementById("models-panel"),
    resizerLeft: document.getElementById("resizer-left"),
    resizerRight: document.getElementById("resizer-right"),
    mainChat: document.getElementById("main-chat"),
    drawerBackdrop: document.getElementById("drawer-backdrop"),
    btnToggleLeft: document.getElementById("btn-toggle-left"),
    btnToggleRight: document.getElementById("btn-toggle-right"),
    btnNewChat: document.getElementById("btn-new-chat"),
    btnCloseLeft: document.getElementById("btn-close-left"),
    btnCloseRight: document.getElementById("btn-close-right"),

    wsStatusPill: document.getElementById("ws-status-pill"),
    wsStatusText: document.getElementById("ws-status-text"),
    taskStatusPill: document.getElementById("task-status-pill"),
    taskStatusText: document.getElementById("task-status-text"),
    themeSystemLabel: document.getElementById("theme-system-label"),
    themeRadios: document.querySelectorAll('input[name="color_scheme"]'),
    paletteRadios: document.querySelectorAll('input[name="ui_theme"]'),

    browserBadge: document.getElementById("browser-badge"),
    browserTypeSelect: document.getElementById("browser-type-select"),
    btnBrowserConnect: document.getElementById("btn-browser-connect"),
    tabSelect: document.getElementById("tab-select"),
    btnRefreshTabs: document.getElementById("btn-refresh-tabs"),
    btnNewTab: document.getElementById("btn-new-tab"),
    activeTabUrl: document.getElementById("active-tab-url"),

    trustRadios: document.querySelectorAll('input[name="trust_mode"]'),
    trustHint: document.getElementById("trust-mode-hint"),
    speedRadios: document.querySelectorAll('input[name="speed_profile"]'),
    toggleReasoning: document.getElementById("toggle-reasoning"),
    toggleAlternatives: document.getElementById("toggle-alternatives"),
    btnReloadEnv: document.getElementById("btn-reload-env"),

    workflowsSummary: document.getElementById("workflows-summary"),
    workflowsContainer: document.getElementById("workflows-container"),
    btnSaveWorkflow: document.getElementById("btn-save-workflow"),
    chatHistorySummary: document.getElementById("chat-history-summary"),
    chatHistoryContainer: document.getElementById("chat-history-container"),
    googleWsBadge: document.getElementById("google-ws-badge"),
    googleWsDesc: document.getElementById("google-ws-desc"),
    googleAccountField: document.getElementById("google-account-field"),
    googleAccountSelect: document.getElementById("google-account-select"),
    btnGoogleConnect: document.getElementById("btn-google-connect"),
    btnGoogleDisconnect: document.getElementById("btn-google-disconnect"),
    recentTasksSummary: document.getElementById("recent-tasks-summary"),
    recentTasksContainer: document.getElementById("recent-tasks-container"),

    activeTaskBar: document.getElementById("active-task-bar"),
    bannerTaskBadge: document.getElementById("banner-task-badge"),
    bannerTaskGoal: document.getElementById("banner-task-goal"),
    bannerStepCount: document.getElementById("banner-step-count"),
    checklistDisclosure: document.getElementById("checklist-disclosure"),
    checklistSummary: document.getElementById("checklist-summary"),
    checklistItems: document.getElementById("checklist-items"),

    chatFeed: document.getElementById("chat-feed"),
    chatEmptyState: document.getElementById("chat-empty-state"),
    liveStatusBar: document.getElementById("live-status-bar"),
    liveStatusText: document.getElementById("live-status-text"),

    composerForm: document.getElementById("composer-form"),
    taskInput: document.getElementById("task-input"),
    btnContinueResume: document.getElementById("btn-continue-resume"),
    btnStopTask: document.getElementById("btn-stop-task"),
    btnSendTask: document.getElementById("btn-send-task"),

    activeLlmSelect: document.getElementById("active-llm-select"),
    activeProviderNote: document.getElementById("active-provider-note"),
    btnOpenAddLlm: document.getElementById("btn-open-add-llm"),
    statsTotalCalls: document.getElementById("stats-total-calls"),
    kpiTokensIn: document.getElementById("kpi-tokens-in"),
    kpiTokensOut: document.getElementById("kpi-tokens-out"),
    kpiErrors: document.getElementById("kpi-errors"),
    llmProfilesContainer: document.getElementById("llm-profiles-container"),
    llmStatsTbody: document.getElementById("llm-stats-tbody"),

    srPolite: document.getElementById("sr-polite"),
    srAlert: document.getElementById("sr-alert"),
    toastRegion: document.getElementById("toast-region"),

    // Dialogs
    addLlmDialog: document.getElementById("add-llm-dialog"),
    addLlmForm: document.getElementById("add-llm-form"),
    btnCloseAddLlm: document.getElementById("btn-close-add-llm"),
    btnCancelAddLlm: document.getElementById("btn-cancel-add-llm"),
    llmPresetRadios: document.querySelectorAll('input[name="llm_provider"]'),
    llmName: document.getElementById("llm-name"),
    llmNameErr: document.getElementById("llm-name-err"),
    llmBaseUrlField: document.getElementById("llm-base-url-field"),
    llmBaseUrl: document.getElementById("llm-base-url"),
    llmBaseUrlErr: document.getElementById("llm-base-url-err"),
    llmModel: document.getElementById("llm-model"),
    llmModelErr: document.getElementById("llm-model-err"),
    llmApiKeyField: document.getElementById("llm-api-key-field"),
    llmApiKey: document.getElementById("llm-api-key"),
    llmKeyErr: document.getElementById("llm-key-err"),
    btnToggleKeyVisibility: document.getElementById("btn-toggle-key-visibility"),
    llmSetActive: document.getElementById("llm-set-active"),
    smokeTestPanel: document.getElementById("smoke-test-panel"),
    smokeStep1: document.getElementById("smoke-step-1"),
    smokeStep2: document.getElementById("smoke-step-2"),
    smokeTestMessage: document.getElementById("smoke-test-message"),
    smokeSuggestionsWrap: document.getElementById("smoke-suggestions-wrap"),
    smokeSuggestionsChips: document.getElementById("smoke-suggestions-chips"),
    btnSaveUnverifiedLlm: document.getElementById("btn-save-unverified-llm"),
    btnTestSaveLlm: document.getElementById("btn-test-save-llm"),

    saveWorkflowDialog: document.getElementById("save-workflow-dialog"),
    saveWorkflowForm: document.getElementById("save-workflow-form"),
    btnCloseSaveWf: document.getElementById("btn-close-save-wf"),
    btnCancelSaveWf: document.getElementById("btn-cancel-save-wf"),
    wfName: document.getElementById("wf-name"),
    wfNameErr: document.getElementById("wf-name-err"),
    wfGoal: document.getElementById("wf-goal"),
    wfGoalErr: document.getElementById("wf-goal-err"),
    wfStartUrl: document.getElementById("wf-start-url"),
    wfUrlErr: document.getElementById("wf-url-err"),
    wfTrustMode: document.getElementById("wf-trust-mode"),
    btnUseActiveUrl: document.getElementById("btn-use-active-url"),

    newTabDialog: document.getElementById("new-tab-dialog"),
    newTabForm: document.getElementById("new-tab-form"),
    btnCloseNewTab: document.getElementById("btn-close-new-tab"),
    btnCancelNewTab: document.getElementById("btn-cancel-new-tab"),
    newTabUrl: document.getElementById("new-tab-url"),
    newTabErr: document.getElementById("new-tab-err"),

    confirmActionDialog: document.getElementById("confirm-action-dialog"),
    confirmActionTitle: document.getElementById("confirm-action-title"),
    confirmActionBody: document.getElementById("confirm-action-body"),
    btnConfirmKeep: document.getElementById("btn-confirm-keep"),
    btnConfirmDanger: document.getElementById("btn-confirm-danger"),

    tokenDialog: document.getElementById("token-dialog"),
    tokenForm: document.getElementById("token-form"),
    sessionTokenInput: document.getElementById("session-token-input"),
    sessionTokenErr: document.getElementById("session-token-err"),
  };

  /* ------------------------------------------------------------------ */
  /* Utilities: Announcements, Toasts, Safe DOM Helpers, Dialog Fallbacks */
  /* ------------------------------------------------------------------ */

  function announcePolite(text) {
    if (!text) return;
    el.srPolite.textContent = "";
    requestAnimationFrame(() => {
      el.srPolite.textContent = String(text);
    });
  }

  function announceAlert(text) {
    if (!text) return;
    el.srAlert.textContent = "";
    requestAnimationFrame(() => {
      el.srAlert.textContent = String(text);
    });
  }

  function showToast(message, variant = "info", durationMs = 3500) {
    const toast = document.createElement("div");
    toast.className = "toast" + (variant === "error" ? " toast--error" : variant === "ok" ? " toast--ok" : "");
    toast.setAttribute("role", variant === "error" ? "alert" : "status");

    const textEl = document.createElement("span");
    textEl.className = "toast-text";
    textEl.textContent = String(message || "");

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "toast-dismiss";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.textContent = "×";

    const timer = window.setTimeout(() => {
      toast.remove();
    }, durationMs);
    closeBtn.addEventListener("click", () => {
      window.clearTimeout(timer);
      toast.remove();
    });

    toast.append(textEl, closeBtn);
    el.toastRegion.appendChild(toast);
    if (variant === "error") {
      announceAlert(message);
    } else {
      announcePolite(message);
    }
  }

  function formatNumber(val) {
    const n = Number(val || 0);
    return Number.isFinite(n) ? n.toLocaleString() : "0";
  }

  function createEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearFieldError(inputEl, errEl) {
    if (inputEl) {
      inputEl.setCustomValidity("");
      inputEl.removeAttribute("aria-invalid");
    }
    if (errEl) {
      errEl.textContent = "";
      errEl.hidden = true;
    }
  }

  function setFieldError(inputEl, errEl, message) {
    if (inputEl) {
      inputEl.setCustomValidity(message);
      inputEl.setAttribute("aria-invalid", "true");
    }
    if (errEl) {
      errEl.textContent = message;
      errEl.hidden = false;
    }
  }

  function isValidHttpUrl(raw) {
    try {
      const parsed = new URL(raw);
      return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch (_) {
      return false;
    }
  }

  function installDialogPolyfills() {
    // Fallback for browsers lacking HTMLDialogElement closedby="any"
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (event, dialog) => {
        const r = dialog.getBoundingClientRect();
        return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
      };
      for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
        let pressedOutside = false;
        dialog.addEventListener("pointerdown", (e) => {
          pressedOutside = outside(e, dialog);
        });
        dialog.addEventListener("pointerup", (e) => {
          if (pressedOutside && outside(e, dialog)) {
            dialog.close();
          }
          pressedOutside = false;
        });
      }
    }

    for (const dialog of document.querySelectorAll("dialog")) {
      if (dialog.id === "confirm-action-dialog") continue;
      dialog.addEventListener("close", () => {
        queueMicrotask(() => {
          dialog.returnValue = "";
        });
      });
    }
  }

  function attachBlurValidation(inputEl, validateFn) {
    if (!inputEl) return;
    let dirty = false;
    inputEl.addEventListener("input", () => {
      dirty = true;
    });
    inputEl.addEventListener("blur", () => {
      if (dirty || inputEl.value.trim() !== "") {
        validateFn();
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Theme Switcher (Color Mode + Palette Presets)                      */
  /* ------------------------------------------------------------------ */

  function initThemeControls() {
    const mediaDark = window.matchMedia("(prefers-color-scheme: dark)");
    const meta = document.querySelector('meta[name="color-scheme"]');

    const updateSystemLabel = () => {
      el.themeSystemLabel.textContent = `System currently uses ${mediaDark.matches ? "Dark" : "Light"} mode`;
    };
    updateSystemLabel();
    mediaDark.addEventListener("change", updateSystemLabel);

    const applySchemeChoice = (choice, persist) => {
      const content = choice === "light" || choice === "dark" ? choice : "light dark";
      if (meta) meta.content = content;
      for (const radio of el.themeRadios) {
        radio.checked = radio.value === choice;
      }
      if (persist) {
        try {
          if (choice === "system") {
            localStorage.removeItem(SCHEME_STORAGE_KEY);
          } else {
            localStorage.setItem(SCHEME_STORAGE_KEY, choice);
          }
        } catch (_) {
          /* Ignore storage errors */
        }
      }
    };

    const applyPaletteChoice = (themeId, persist) => {
      const safeTheme = VALID_THEMES.has(themeId) ? themeId : "default";
      if (safeTheme === "default") {
        delete document.documentElement.dataset.theme;
      } else {
        document.documentElement.dataset.theme = safeTheme;
      }
      for (const radio of el.paletteRadios) {
        radio.checked = radio.value === safeTheme;
      }
      if (persist) {
        try {
          if (safeTheme === "default") {
            localStorage.removeItem(THEME_STORAGE_KEY);
          } else {
            localStorage.setItem(THEME_STORAGE_KEY, safeTheme);
          }
        } catch (_) {
          /* Ignore storage errors */
        }
        announcePolite(`Theme changed to ${THEME_LABELS[safeTheme] || safeTheme}`);
      }
    };

    let initialChoice = "system";
    let initialPalette = "default";
    try {
      const saved = localStorage.getItem(SCHEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") {
        initialChoice = saved;
      }
      const savedPalette = localStorage.getItem(THEME_STORAGE_KEY);
      if (savedPalette && VALID_THEMES.has(savedPalette)) {
        initialPalette = savedPalette;
      }
    } catch (_) {
      initialChoice = "system";
      initialPalette = "default";
    }
    applySchemeChoice(initialChoice, false);
    applyPaletteChoice(initialPalette, false);

    for (const radio of el.themeRadios) {
      radio.addEventListener("change", () => {
        if (radio.checked) {
          applySchemeChoice(radio.value, true);
        }
      });
    }

    for (const radio of el.paletteRadios) {
      radio.addEventListener("change", () => {
        if (radio.checked) {
          applyPaletteChoice(radio.value, true);
        }
      });
    }

    window.addEventListener("storage", (e) => {
      if (e.key === SCHEME_STORAGE_KEY) {
        const next = e.newValue === "light" || e.newValue === "dark" ? e.newValue : "system";
        applySchemeChoice(next, false);
      } else if (e.key === THEME_STORAGE_KEY) {
        const nextPalette = e.newValue && VALID_THEMES.has(e.newValue) ? e.newValue : "default";
        applyPaletteChoice(nextPalette, false);
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Responsive 3-Panel & Off-Canvas Drawer Management                  */
  /* ------------------------------------------------------------------ */

  function isNarrowViewport() {
    return window.matchMedia("(max-width: 1199px)").matches;
  }

  function closeMobileDrawers() {
    if (!state.activeDrawer) return;
    state.activeDrawer = null;
    el.controlsPanel.removeAttribute("data-drawer-open");
    el.modelsPanel.removeAttribute("data-drawer-open");
    el.controlsPanel.removeAttribute("role");
    el.controlsPanel.removeAttribute("aria-modal");
    el.modelsPanel.removeAttribute("role");
    el.modelsPanel.removeAttribute("aria-modal");
    el.drawerBackdrop.hidden = true;
    el.mainChat.inert = false;
    el.appHeader.inert = false;
    el.btnToggleLeft.setAttribute("aria-expanded", isNarrowViewport() ? "false" : String(state.leftOpenDesktop));
    el.btnToggleRight.setAttribute("aria-expanded", isNarrowViewport() ? "false" : String(state.rightOpenDesktop));
    if (state.drawerTriggerEl && typeof state.drawerTriggerEl.focus === "function") {
      state.drawerTriggerEl.focus();
      state.drawerTriggerEl = null;
    }
  }

  function openMobileDrawer(side, triggerEl) {
    closeMobileDrawers();
    state.activeDrawer = side;
    state.drawerTriggerEl = triggerEl || null;
    const panel = side === "left" ? el.controlsPanel : el.modelsPanel;
    const closeBtn = side === "left" ? el.btnCloseLeft : el.btnCloseRight;
    panel.setAttribute("data-drawer-open", "true");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    el.drawerBackdrop.hidden = false;
    el.mainChat.inert = true;
    el.appHeader.inert = true;
    if (side === "left") {
      el.btnToggleLeft.setAttribute("aria-expanded", "true");
    } else {
      el.btnToggleRight.setAttribute("aria-expanded", "true");
    }
    closeBtn.focus();
  }

  function getPanelMinWidth(side) {
    return side === "left" ? MIN_LEFT_WIDTH : MIN_RIGHT_WIDTH;
  }

  function getEffectiveMaxWidth(side) {
    const minWidth = getPanelMinWidth(side);
    const shellRect = el.workspaceShell.getBoundingClientRect();
    const shellWidth = shellRect.width || window.innerWidth;
    const otherOpen = side === "left" ? state.rightOpenDesktop : state.leftOpenDesktop;
    const otherWidth = otherOpen ? (side === "left" ? state.rightPanelWidth : state.leftPanelWidth) : 0;
    const resizersWidth = (state.leftOpenDesktop ? 6 : 0) + (state.rightOpenDesktop ? 6 : 0);
    const available = Math.max(minWidth, Math.floor(shellWidth - otherWidth - resizersWidth - MIN_CHAT_WIDTH_PX));
    return Math.max(minWidth, Math.min(MAX_PANEL_WIDTH, available));
  }

  function applyPanelWidth(side, rawWidth, { persist = false } = {}) {
    const numeric = Number(rawWidth);
    const fallback = side === "left" ? DEFAULT_LEFT_WIDTH : DEFAULT_RIGHT_WIDTH;
    const target = Number.isFinite(numeric) ? Math.round(numeric) : fallback;
    const minAllowed = getPanelMinWidth(side);
    const maxAllowed = getEffectiveMaxWidth(side);
    const clamped = Math.max(minAllowed, Math.min(maxAllowed, target));

    if (side === "left") {
      state.leftPanelWidth = clamped;
      el.workspaceShell.style.setProperty("--left-panel-width", `${clamped}px`);
      if (el.resizerLeft) {
        el.resizerLeft.setAttribute("aria-valuemin", String(minAllowed));
        el.resizerLeft.setAttribute("aria-valuenow", String(clamped));
        el.resizerLeft.setAttribute("aria-valuemax", String(maxAllowed));
      }
      if (persist) {
        try {
          localStorage.setItem(LEFT_WIDTH_STORAGE_KEY, String(clamped));
        } catch (_) {
          /* Ignore storage restrictions */
        }
      }
    } else {
      state.rightPanelWidth = clamped;
      el.workspaceShell.style.setProperty("--right-panel-width", `${clamped}px`);
      if (el.resizerRight) {
        el.resizerRight.setAttribute("aria-valuemin", String(minAllowed));
        el.resizerRight.setAttribute("aria-valuenow", String(clamped));
        el.resizerRight.setAttribute("aria-valuemax", String(maxAllowed));
      }
      if (persist) {
        try {
          localStorage.setItem(RIGHT_WIDTH_STORAGE_KEY, String(clamped));
        } catch (_) {
          /* Ignore storage restrictions */
        }
      }
    }
    return clamped;
  }

  function restoreSavedPanelWidths() {
    let leftRaw = DEFAULT_LEFT_WIDTH;
    let rightRaw = DEFAULT_RIGHT_WIDTH;
    try {
      const savedLeft = localStorage.getItem(LEFT_WIDTH_STORAGE_KEY);
      const savedRight = localStorage.getItem(RIGHT_WIDTH_STORAGE_KEY);
      if (savedLeft !== null && /^\d+$/.test(savedLeft)) leftRaw = Number(savedLeft);
      if (savedRight !== null && /^\d+$/.test(savedRight)) rightRaw = Number(savedRight);
    } catch (_) {
      /* Ignore storage restrictions */
    }
    applyPanelWidth("left", leftRaw, { persist: false });
    applyPanelWidth("right", rightRaw, { persist: false });
  }

  function initPanelResizers() {
    const setupResizer = (handle, side, defaultWidth) => {
      if (!handle) return;
      let activePointerId = null;
      let startX = 0;
      let startWidth = defaultWidth;

      const finishDrag = (event) => {
        if (activePointerId === null || (event && event.pointerId !== activePointerId)) return;
        activePointerId = null;
        handle.removeAttribute("data-dragging");
        delete document.body.dataset.resizing;
        if (event && typeof handle.hasPointerCapture === "function" && handle.hasPointerCapture(event.pointerId)) {
          handle.releasePointerCapture(event.pointerId);
        }
        const current = side === "left" ? state.leftPanelWidth : state.rightPanelWidth;
        applyPanelWidth(side, current, { persist: true });
      };

      handle.addEventListener("pointerdown", (event) => {
        if (event.button !== 0 || isNarrowViewport()) return;
        event.preventDefault();
        activePointerId = event.pointerId;
        startX = event.clientX;
        startWidth = side === "left" ? state.leftPanelWidth : state.rightPanelWidth;
        handle.dataset.dragging = "true";
        document.body.dataset.resizing = "true";
        if (typeof handle.setPointerCapture === "function") {
          handle.setPointerCapture(event.pointerId);
        }
      });

      handle.addEventListener("pointermove", (event) => {
        if (activePointerId === null || event.pointerId !== activePointerId) return;
        const delta = event.clientX - startX;
        const nextWidth = side === "left" ? startWidth + delta : startWidth - delta;
        applyPanelWidth(side, nextWidth, { persist: false });
      });

      handle.addEventListener("pointerup", finishDrag);
      handle.addEventListener("pointercancel", finishDrag);

      handle.addEventListener("dblclick", () => {
        if (isNarrowViewport()) return;
        applyPanelWidth(side, defaultWidth, { persist: true });
      });

      handle.addEventListener("keydown", (event) => {
        if (isNarrowViewport()) return;
        const step = event.shiftKey ? 48 : 16;
        const current = side === "left" ? state.leftPanelWidth : state.rightPanelWidth;
        if (event.key === "ArrowLeft") {
          event.preventDefault();
          const next = side === "left" ? current - step : current + step;
          applyPanelWidth(side, next, { persist: true });
        } else if (event.key === "ArrowRight") {
          event.preventDefault();
          const next = side === "left" ? current + step : current - step;
          applyPanelWidth(side, next, { persist: true });
        } else if (event.key === "Home") {
          event.preventDefault();
          applyPanelWidth(side, getPanelMinWidth(side), { persist: true });
        } else if (event.key === "End") {
          event.preventDefault();
          applyPanelWidth(side, getEffectiveMaxWidth(side), { persist: true });
        } else if (event.key === "Enter") {
          event.preventDefault();
          applyPanelWidth(side, defaultWidth, { persist: true });
        }
      });
    };

    setupResizer(el.resizerLeft, "left", DEFAULT_LEFT_WIDTH);
    setupResizer(el.resizerRight, "right", DEFAULT_RIGHT_WIDTH);
  }

  function syncPanelLayoutMode() {
    if (!isNarrowViewport()) {
      closeMobileDrawers();
      el.workspaceShell.dataset.leftOpen = String(state.leftOpenDesktop);
      el.workspaceShell.dataset.rightOpen = String(state.rightOpenDesktop);
      el.controlsPanel.inert = !state.leftOpenDesktop;
      el.modelsPanel.inert = !state.rightOpenDesktop;
      if (el.resizerLeft) el.resizerLeft.inert = !state.leftOpenDesktop;
      if (el.resizerRight) el.resizerRight.inert = !state.rightOpenDesktop;
      applyPanelWidth("left", state.leftPanelWidth, { persist: false });
      applyPanelWidth("right", state.rightPanelWidth, { persist: false });
      el.btnToggleLeft.setAttribute("aria-expanded", String(state.leftOpenDesktop));
      el.btnToggleRight.setAttribute("aria-expanded", String(state.rightOpenDesktop));
    } else {
      el.controlsPanel.inert = false;
      el.modelsPanel.inert = false;
      if (el.resizerLeft) el.resizerLeft.inert = true;
      if (el.resizerRight) el.resizerRight.inert = true;
      el.btnToggleLeft.setAttribute("aria-expanded", String(state.activeDrawer === "left"));
      el.btnToggleRight.setAttribute("aria-expanded", String(state.activeDrawer === "right"));
    }
  }

  function togglePanel(side, triggerEl) {
    if (isNarrowViewport()) {
      if (state.activeDrawer === side) {
        closeMobileDrawers();
      } else {
        openMobileDrawer(side, triggerEl);
      }
      return;
    }
    if (side === "left") {
      state.leftOpenDesktop = !state.leftOpenDesktop;
    } else {
      state.rightOpenDesktop = !state.rightOpenDesktop;
    }
    syncPanelLayoutMode();
  }

  /* ------------------------------------------------------------------ */
  /* Session Token Bootstrap & Authenticated Fetch                      */
  /* ------------------------------------------------------------------ */

  function bootstrapSessionToken() {
    let found = "";
    const url = new URL(window.location.href);

    if (url.searchParams.has("token")) {
      found = (url.searchParams.get("token") || "").trim();
      url.searchParams.delete("token");
    }

    if (!found && url.hash) {
      const rawHash = url.hash.startsWith("#") ? url.hash.slice(1) : url.hash;
      const hashParams = new URLSearchParams(rawHash);
      if (hashParams.has("token")) {
        found = (hashParams.get("token") || "").trim();
        hashParams.delete("token");
        const remaining = hashParams.toString();
        url.hash = remaining ? `#${remaining}` : "";
      }
    }

    if (!found) {
      const metaToken = document.querySelector('meta[name="agent-session-token"]')?.getAttribute("content");
      if (metaToken && metaToken.trim()) {
        found = metaToken.trim();
      } else if (window.__AGENT_BOOTSTRAP__ && typeof window.__AGENT_BOOTSTRAP__.token === "string") {
        found = window.__AGENT_BOOTSTRAP__.token.trim();
      }
    }

    if (found) {
      try {
        sessionStorage.setItem(TOKEN_STORAGE_KEY, found);
      } catch (_) {
        /* Ignore storage restrictions */
      }
      const cleanPath = `${url.pathname}${url.search}${url.hash}`;
      window.history.replaceState(null, "", cleanPath);
      return found;
    }

    try {
      return (sessionStorage.getItem(TOKEN_STORAGE_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function storeToken(token) {
    state.token = (token || "").trim();
    try {
      if (state.token) {
        sessionStorage.setItem(TOKEN_STORAGE_KEY, state.token);
      } else {
        sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    } catch (_) {
      /* Ignore storage restrictions */
    }
  }

  function openTokenModal(reason = "") {
    if (reason) {
      setFieldError(el.sessionTokenInput, el.sessionTokenErr, reason);
    } else {
      clearFieldError(el.sessionTokenInput, el.sessionTokenErr);
    }
    if (!el.tokenDialog.open) {
      el.tokenDialog.showModal();
    }
    el.sessionTokenInput.focus();
  }

  async function apiFetch(path, options = {}) {
    const { timeoutMs = 15000, headers: extraHeaders = {}, body, method = "GET" } = options;
    if (!state.token) {
      openTokenModal("Session token is required.");
      throw new Error("Missing session token.");
    }

    const headers = {
      Authorization: `Bearer ${state.token}`,
      "X-Session-Token": state.token,
      ...extraHeaders,
    };
    const fetchOpts = {
      method,
      headers,
      signal: AbortSignal.timeout(timeoutMs),
    };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      fetchOpts.body = JSON.stringify(body);
    }

    const response = await fetch(path, fetchOpts);
    let payload = null;
    try {
      payload = await response.json();
    } catch (_) {
      payload = null;
    }

    if (response.status === 401) {
      storeToken("");
      setWsStatus("danger", "Session Locked");
      openTokenModal("Session token was rejected or expired. Paste the current terminal token.");
      throw new Error(payload?.detail || "Unauthorized session token.");
    }

    if (!response.ok) {
      throw new Error(payload?.detail || `Request failed (${response.status})`);
    }
    return payload;
  }

  /* ------------------------------------------------------------------ */
  /* Markdown Pipe-Table Parser & Safe DOM Table Builder (Zero innerHTML) */
  /* ------------------------------------------------------------------ */

  function parseMarkdownTableRow(line) {
    let s = line.trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
    const placeholder = "\u0000PIPE\u0000";
    return s
      .replaceAll("\\|", placeholder)
      .split("|")
      .map((cell) => cell.replaceAll(placeholder, "|").trim());
  }

  function isMdSeparatorRow(line) {
    if (!line.includes("|")) return false;
    const cells = parseMarkdownTableRow(line).filter(Boolean);
    return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
  }

  function splitTextAndTables(text) {
    const rawLines = String(text || "").split(/\r?\n/);
    const blocks = [];
    const textBuf = [];
    let i = 0;

    const flushText = () => {
      if (textBuf.length) {
        const joined = textBuf.join("\n").trim();
        if (joined) blocks.push({ type: "text", value: joined });
        textBuf.length = 0;
      }
    };

    while (i < rawLines.length) {
      const line = rawLines[i];
      if (line.includes("|") && i + 1 < rawLines.length && isMdSeparatorRow(rawLines[i + 1])) {
        const headers = parseMarkdownTableRow(line);
        if (headers.length >= 2 || (headers.length === 1 && headers[0])) {
          flushText();
          i += 2;
          const rows = [];
          while (i < rawLines.length && rawLines[i].includes("|") && rawLines[i].trim()) {
            if (isMdSeparatorRow(rawLines[i])) {
              i += 1;
              continue;
            }
            rows.push(parseMarkdownTableRow(rawLines[i]));
            i += 1;
          }
          blocks.push({ type: "table", headers, rows });
          continue;
        }
      }
      textBuf.push(line);
      i += 1;
    }
    flushText();
    return blocks;
  }

  function buildAccessibleTable(captionText, headers, rows) {
    const wrapper = createEl("div", "table-wrapper");
    wrapper.tabIndex = 0;
    wrapper.setAttribute("role", "region");
    wrapper.setAttribute("aria-label", captionText || "Data table");

    const table = createEl("table", "data-table");
    if (captionText) {
      const cap = createEl("caption", "visually-hidden", captionText);
      table.appendChild(cap);
    }

    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    for (const h of headers) {
      const th = document.createElement("th");
      th.scope = "col";
      th.textContent = String(h ?? "");
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const r of rows) {
      const tr = document.createElement("tr");
      for (let colIdx = 0; colIdx < headers.length; colIdx += 1) {
        const td = document.createElement("td");
        td.textContent = String(r[colIdx] ?? "");
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrapper.appendChild(table);
    return wrapper;
  }

  /* ------------------------------------------------------------------ */
  /* State Rendering: Header, Left Panel, Right Panel, Task Banner      */
  /* ------------------------------------------------------------------ */

  function setWsStatus(tone, label) {
    el.wsStatusPill.className = `status-pill status-pill--${tone}`;
    el.wsStatusText.textContent = label;
  }

  function renderSettings() {
    const s = state.settings;
    if (s.default_browser && el.browserTypeSelect.querySelector(`option[value="${CSS.escape(s.default_browser)}"]`)) {
      el.browserTypeSelect.value = s.default_browser;
    }

    for (const radio of el.trustRadios) {
      radio.checked = radio.value === s.trust_mode;
    }
    el.trustHint.textContent = TRUST_MODE_HINTS[s.trust_mode] || "";

    for (const radio of el.speedRadios) {
      radio.checked = radio.value === s.speed_profile;
    }

    el.toggleReasoning.checked = Boolean(s.reasoning_mode);
    el.toggleAlternatives.checked = Boolean(s.enable_alternative_strategies);
    document.body.dataset.reasoning = s.reasoning_mode ? "true" : "false";
  }

  function renderBrowserAndTabs() {
    const b = state.browser || {};
    const tabs = Array.isArray(state.tabs) ? state.tabs : [];

    if (b.connected) {
      const modeText = b.mode === "attach" ? "Attached" : "Launched";
      el.browserBadge.className = "badge badge--ok";
      el.browserBadge.textContent = `${modeText} · ${b.browser_type || state.settings.default_browser}`;
    } else {
      el.browserBadge.className = "badge badge--warn";
      el.browserBadge.textContent = "Disconnected";
    }

    if (b.browser_type && el.browserTypeSelect.querySelector(`option[value="${CSS.escape(b.browser_type)}"]`)) {
      el.browserTypeSelect.value = b.browser_type;
    }

    const options = [];
    if (tabs.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = b.connected ? "No open tabs" : "Connect browser to view tabs";
      options.push(opt);
      el.activeTabUrl.textContent = b.error || "No active tab selected.";
    } else {
      let activeTab = null;
      for (const tab of tabs) {
        const opt = document.createElement("option");
        opt.value = String(tab.index);
        const title = String(tab.title || "(untitled)").slice(0, 48);
        opt.textContent = `[${tab.index}] ${title}`;
        if (tab.active || tab.index === state.activeTabIndex) {
          opt.selected = true;
          activeTab = tab;
        }
        options.push(opt);
      }
      if (!activeTab) activeTab = tabs[0];
      el.activeTabUrl.textContent = activeTab?.url ? String(activeTab.url) : "about:blank";
    }
    el.tabSelect.replaceChildren(...options);
  }

  function renderWorkflows() {
    const wfs = Array.isArray(state.workflows) ? state.workflows : [];
    if (el.workflowsSummary) {
      el.workflowsSummary.textContent = `Workflows (${wfs.length})`;
    }
    if (wfs.length === 0) {
      const empty = createEl(
        "p",
        "empty-state-text",
        "No saved workflows yet. Click + Save Current to store a 1-click task shortcut."
      );
      el.workflowsContainer.replaceChildren(empty);
      return;
    }

    const list = createEl("ul", "entity-list");
    for (const wf of wfs) {
      const li = createEl("li", "entity-card");

      const head = createEl("div", "entity-head");
      head.appendChild(createEl("span", "entity-title", wf.name));
      if (wf.trust_mode) {
        head.appendChild(createEl("span", "badge badge--info", wf.trust_mode));
      }
      li.appendChild(head);

      li.appendChild(createEl("p", "entity-sub", wf.goal));
      if (wf.start_url) {
        li.appendChild(createEl("p", "helper-text truncate-line mono", wf.start_url));
      }

      const actions = createEl("div", "entity-actions");
      const runBtn = createEl("button", "btn btn--primary btn--xs", "Run");
      runBtn.type = "button";
      runBtn.setAttribute("aria-label", `Run workflow ${wf.name}`);
      runBtn.disabled = Boolean(state.activeTask.running);
      runBtn.addEventListener("click", () => runWorkflow(wf.name));

      const delBtn = createEl("button", "btn btn--ghost btn--xs", "Delete");
      delBtn.type = "button";
      delBtn.setAttribute("aria-label", `Delete workflow ${wf.name}`);
      delBtn.addEventListener("click", () => confirmDeleteWorkflow(wf.name));

      actions.append(runBtn, delBtn);
      li.appendChild(actions);
      list.appendChild(li);
    }
    el.workflowsContainer.replaceChildren(list);
  }

  function renderConversations() {
    if (!el.chatHistoryContainer) return;
    const convs = Array.isArray(state.conversations) ? state.conversations : [];
    if (el.chatHistorySummary) {
      el.chatHistorySummary.textContent = `Chats (${convs.length})`;
    }
    if (convs.length === 0) {
      el.chatHistoryContainer.replaceChildren(
        createEl("p", "empty-state-text", "No saved conversations yet.")
      );
      return;
    }

    const list = createEl("ul", "entity-list");
    for (const c of convs) {
      const isActive = Boolean(state.conversationId && c.id === state.conversationId);
      const li = createEl("li", isActive ? "entity-card entity-card--active" : "entity-card");

      const head = createEl("div", "entity-head");
      head.appendChild(createEl("span", "entity-title", c.title || "New Conversation"));
      if (isActive) {
        head.appendChild(createEl("span", "badge badge--info", "Active"));
      } else {
        head.appendChild(createEl("span", "badge badge--neutral", `${c.message_count || 0} msgs`));
      }
      li.appendChild(head);

      if (c.preview) {
        li.appendChild(createEl("p", "entity-sub truncate-line", c.preview));
      }

      const actions = createEl("div", "entity-actions");
      if (!isActive) {
        const openBtn = createEl("button", "btn btn--secondary btn--xs", "Open");
        openBtn.type = "button";
        openBtn.disabled = Boolean(state.activeTask.running);
        openBtn.addEventListener("click", () => selectConversation(c.id));
        actions.appendChild(openBtn);
      }

      const delBtn = createEl("button", "btn btn--ghost btn--xs", "Delete");
      delBtn.type = "button";
      delBtn.disabled = Boolean(state.activeTask.running && isActive);
      delBtn.addEventListener("click", () => confirmDeleteConversation(c.id, c.title || "New Conversation"));
      actions.appendChild(delBtn);

      li.appendChild(actions);
      list.appendChild(li);
    }
    el.chatHistoryContainer.replaceChildren(list);
  }

  function renderGoogleWorkspace() {
    if (!el.googleWsBadge || !el.googleWsDesc) return;
    const g = state.google || {};
    const accounts = Array.isArray(g.accounts) ? g.accounts : [];
    const activeAcct = g.active_account || "";

    if (el.googleAccountField && el.googleAccountSelect) {
      if (accounts.length > 0) {
        el.googleAccountField.hidden = false;
        const frag = document.createDocumentFragment();
        for (const acct of accounts) {
          const opt = document.createElement("option");
          opt.value = acct.name;
          opt.textContent = acct.email ? `${acct.name} (${acct.email})` : acct.name;
          opt.selected = acct.name === activeAcct || Boolean(acct.active);
          frag.appendChild(opt);
        }
        el.googleAccountSelect.replaceChildren(frag);
      } else {
        el.googleAccountField.hidden = true;
        el.googleAccountSelect.replaceChildren();
      }
    }

    if (g.connected) {
      el.googleWsBadge.className = "badge badge--ok";
      el.googleWsBadge.textContent = "Connected";
      el.googleWsDesc.textContent = g.email
        ? `${g.email} · Gmail, Docs & Drive active.`
        : "Gmail, Docs & Drive active (auto-opens new Docs).";
      if (el.btnGoogleConnect) {
        el.btnGoogleConnect.hidden = false;
        el.btnGoogleConnect.textContent = "+ Add Account";
      }
      if (el.btnGoogleDisconnect) {
        el.btnGoogleDisconnect.hidden = false;
        el.btnGoogleDisconnect.textContent = accounts.length > 1 ? "Remove Active" : "Disconnect";
      }
    } else if (g.has_credentials_file) {
      el.googleWsBadge.className = "badge badge--warn";
      el.googleWsBadge.textContent = "Not Signed In";
      el.googleWsDesc.textContent = "Credentials found. Click Connect Google to authorize.";
      if (el.btnGoogleConnect) {
        el.btnGoogleConnect.hidden = false;
        el.btnGoogleConnect.textContent = "Connect Google";
      }
      if (el.btnGoogleDisconnect) el.btnGoogleDisconnect.hidden = true;
    } else {
      el.googleWsBadge.className = "badge badge--neutral";
      el.googleWsBadge.textContent = "Setup Needed";
      el.googleWsDesc.textContent = "Save google_credentials.json (see docs/google-workspace-setup.md).";
      if (el.btnGoogleConnect) {
        el.btnGoogleConnect.hidden = false;
        el.btnGoogleConnect.textContent = "Connect Google";
      }
      if (el.btnGoogleDisconnect) el.btnGoogleDisconnect.hidden = true;
    }
  }

  function restoreConversationMessages(messages) {
    for (const child of Array.from(el.chatFeed.children)) {
      if (child !== el.chatEmptyState) {
        child.remove();
      }
    }
    const list = Array.isArray(messages) ? messages : [];
    if (list.length === 0) {
      if (el.chatEmptyState) el.chatEmptyState.hidden = false;
      return;
    }
    if (el.chatEmptyState) el.chatEmptyState.hidden = true;
    for (const m of list) {
      const role = m.role || "assistant";
      const content = String(m.content || "");
      if (!content) continue;
      if (role === "user") {
        appendUserMessage(content);
      } else if (role === "assistant") {
        appendSummaryCard({
          task_id: m.task_id ?? "",
          status: "done",
          elapsed_sec: 0,
          stats: { total: 0, ok: 0, error: 0, rejected: 0, skipped: 0, issues: [] },
          summary_text: content,
        });
      } else {
        appendStepNotice("info", content);
      }
    }
  }

  function renderRecentTasks() {
    const tasks = Array.isArray(state.recentTasks) ? state.recentTasks : [];
    if (el.recentTasksSummary) {
      el.recentTasksSummary.textContent = `Tasks (${tasks.length})`;
    }
    if (tasks.length === 0) {
      el.recentTasksContainer.replaceChildren(
        createEl("p", "empty-state-text", "No tasks recorded yet. Send a task in the chat box to begin.")
      );
      return;
    }

    const list = createEl("ul", "entity-list");
    for (const t of tasks.slice(0, 8)) {
      const li = createEl("li", "entity-card");
      const head = createEl("div", "entity-head");
      head.appendChild(createEl("span", "entity-title", `#${t.id} · ${t.step_count} steps`));

      const badgeClass =
        t.status === "done"
          ? "badge badge--ok"
          : t.status === "running"
            ? "badge badge--info"
            : t.status === "failed"
              ? "badge badge--danger"
              : "badge badge--warn";
      head.appendChild(createEl("span", badgeClass, t.status));
      li.appendChild(head);

      li.appendChild(createEl("p", "entity-sub", t.goal));
      if (t.progress_summary) {
        li.appendChild(createEl("p", "helper-text truncate-line", t.progress_summary));
      }

      if (t.resumable) {
        const actions = createEl("div", "entity-actions");
        const resumeBtn = createEl("button", "btn btn--secondary btn--xs", "Resume");
        resumeBtn.type = "button";
        resumeBtn.setAttribute("aria-label", `Resume task #${t.id}`);
        resumeBtn.disabled = Boolean(state.activeTask.running);
        resumeBtn.addEventListener("click", () => resumeTask(t.id));
        actions.appendChild(resumeBtn);
        li.appendChild(actions);
      }

      list.appendChild(li);
    }
    el.recentTasksContainer.replaceChildren(list);
  }

  function renderLlmsAndStats() {
    const profiles = Array.isArray(state.llms.profiles) ? state.llms.profiles : [];
    const statsList = Array.isArray(state.llms.stats) ? state.llms.stats : [];
    const statsByName = new Map();
    for (const s of statsList) {
      statsByName.set(s.profile_name, s);
    }

    // Active LLM dropdown (avoid rebuilding options if signature unchanged)
    const selectSig =
      `${state.llms.active_profile}|` +
      profiles.map((p) => `${p.name}:${p.model}:${p.verified}:${p.is_active}`).join(",");
    if (selectSig !== state.lastActiveSelectSig) {
      state.lastActiveSelectSig = selectSig;
      const options = [];
      if (profiles.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No LLM profiles configured";
        options.push(opt);
      } else {
        for (const p of profiles) {
          const opt = document.createElement("option");
          opt.value = p.name;
          const verifiedTag = p.verified ? "Verified" : "Unverified";
          opt.textContent = `${p.name} (${p.model} · ${verifiedTag})`;
          if (p.is_active || p.name === state.llms.active_profile) {
            opt.selected = true;
          }
          options.push(opt);
        }
      }
      el.activeLlmSelect.replaceChildren(...options);
    }
    if (profiles.length === 0) {
      el.activeProviderNote.textContent = "Click + Add LLM API to add Gemini, Groq, OpenRouter, or Ollama.";
    } else {
      el.activeProviderNote.textContent = state.llms.active_provider_label
        ? `Routing primary calls to ${state.llms.active_provider_label}`
        : "Automatic failover active across verified profiles.";
    }

    // Aggregate KPI Totals
    let totalCalls = 0;
    let totalIn = 0;
    let totalOut = 0;
    let totalErr = 0;
    for (const s of statsList) {
      totalCalls += Number(s.calls || 0);
      totalIn += Number(s.total_prompt_tokens || 0);
      totalOut += Number(s.total_output_tokens || 0);
      totalErr += Number(s.rate_limited_calls || 0) + Number(s.error_calls || 0);
    }
    el.statsTotalCalls.textContent = `${formatNumber(totalCalls)} calls`;
    el.kpiTokensIn.textContent = formatNumber(totalIn);
    el.kpiTokensOut.textContent = formatNumber(totalOut);
    el.kpiErrors.textContent = formatNumber(totalErr);

    // Profile Cards
    if (profiles.length === 0) {
      el.llmProfilesContainer.replaceChildren(
        createEl("p", "empty-state-text", "No LLM API keys added yet. Click + Add LLM API to verify your first model.")
      );
    } else {
      const list = createEl("ul", "entity-list");
      for (const p of profiles) {
        const st = statsByName.get(p.name) || {};
        const li = createEl("li", "entity-card" + (p.is_active ? " entity-card--active" : ""));

        const head = createEl("div", "entity-head");
        head.appendChild(createEl("span", "entity-title", p.name));

        const badges = createEl("div", "entity-meta");
        if (p.is_active) badges.appendChild(createEl("span", "badge badge--info", "Active"));
        badges.appendChild(
          createEl("span", p.verified ? "badge badge--ok" : "badge badge--warn", p.verified ? "Verified" : "Unverified")
        );
        head.appendChild(badges);
        li.appendChild(head);

        li.appendChild(createEl("p", "entity-sub mono", `${p.provider} · ${p.model}`));
        li.appendChild(
          createEl(
            "p",
            "helper-text mono",
            `Key: ${p.masked_key || "(not set)"} · JSON: ${p.supports_json_mode ? "on" : "fallback"}`
          )
        );

        const statGrid = createEl("div", "stat-grid");
        const cells = [
          ["Calls", `${formatNumber(st.calls || 0)} (${formatNumber(st.ok_calls || 0)} ok)`],
          ["Tokens In", formatNumber(st.total_prompt_tokens || 0)],
          ["Tokens Out", formatNumber(st.total_output_tokens || 0)],
          ["429 Limits", formatNumber(st.rate_limited_calls || 0)],
          ["Errors", formatNumber(st.error_calls || 0)],
          ["Avg Lat", `${formatNumber(st.avg_latency_ms || 0)}ms`],
        ];
        for (const [label, val] of cells) {
          const cell = createEl("div", "stat-cell");
          cell.append(createEl("span", "stat-cell-label", label), createEl("span", "stat-cell-val", val));
          statGrid.appendChild(cell);
        }
        li.appendChild(statGrid);

        const actions = createEl("div", "entity-actions");
        if (!p.is_active) {
          const useBtn = createEl("button", "btn btn--secondary btn--xs", "Set Active");
          useBtn.type = "button";
          useBtn.setAttribute("aria-label", `Set active LLM to ${p.name}`);
          useBtn.addEventListener("click", () => switchActiveLlm(p.name));
          actions.appendChild(useBtn);
        }
        const removeBtn = createEl("button", "btn btn--ghost btn--xs", "Remove");
        removeBtn.type = "button";
        removeBtn.setAttribute("aria-label", `Remove LLM profile ${p.name}`);
        removeBtn.addEventListener("click", () => confirmRemoveLlm(p.name));
        actions.appendChild(removeBtn);

        li.appendChild(actions);
        list.appendChild(li);
      }
      el.llmProfilesContainer.replaceChildren(list);
    }

    // Full Stats Table Rows
    const tableRows = [];
    const seen = new Set();
    const allStatNames = [
      ...profiles.map((p) => p.name),
      ...statsList.map((s) => s.profile_name),
    ];
    for (const name of allStatNames) {
      if (!name || seen.has(name)) continue;
      seen.add(name);
      const st = statsByName.get(name) || {};
      const tr = document.createElement("tr");
      const values = [
        name,
        formatNumber(st.calls || 0),
        formatNumber(st.total_prompt_tokens || 0),
        formatNumber(st.total_output_tokens || 0),
        `${formatNumber(st.rate_limited_calls || 0)} / ${formatNumber(st.error_calls || 0)}`,
        `${formatNumber(st.avg_latency_ms || 0)}ms`,
      ];
      for (const v of values) {
        const td = document.createElement("td");
        td.textContent = v;
        tr.appendChild(td);
      }
      tableRows.push(tr);
    }
    el.llmStatsTbody.replaceChildren(...tableRows);
  }

  function renderActiveTaskState() {
    const t = state.activeTask;
    const isRunning = Boolean(t.running);

    el.btnStopTask.disabled = !isRunning;
    el.btnSendTask.disabled = isRunning;
    el.btnContinueResume.disabled = isRunning;

    if (isRunning) {
      if (t.pending_prompt) {
        el.taskStatusPill.className = "status-pill status-pill--warn";
        el.taskStatusText.textContent = `Task #${t.task_id || "?"} · Awaiting Input`;
      } else {
        el.taskStatusPill.className = "status-pill status-pill--info";
        el.taskStatusText.textContent = `Task #${t.task_id || "?"} · Step ${t.step_count || 0}`;
      }
    } else {
      el.taskStatusPill.className = "status-pill status-pill--neutral";
      el.taskStatusText.textContent = "Idle";
    }

    if (t.task_id || t.goal || (t.checklist && t.checklist.length)) {
      el.activeTaskBar.hidden = false;
      el.bannerTaskBadge.textContent = t.status || (isRunning ? "running" : "idle");
      el.bannerTaskBadge.className =
        t.status === "done"
          ? "badge badge--ok"
          : t.status === "failed"
            ? "badge badge--danger"
            : t.pending_prompt
              ? "badge badge--warn"
              : "badge badge--info";
      el.bannerTaskGoal.textContent = t.understood_goal || t.goal || "";
      el.bannerStepCount.textContent = `Step ${t.step_count || 0}`;

      if (Array.isArray(t.checklist) && t.checklist.length > 0) {
        el.checklistDisclosure.hidden = false;
        const doneCount = t.checklist.filter((c) => c.done).length;
        el.checklistSummary.textContent = `Execution Checklist (${doneCount}/${t.checklist.length})`;
        const nodes = t.checklist.map((item) => {
          const li = createEl("li", "checklist-item");
          li.dataset.done = item.done ? "true" : "false";
          li.textContent = `${item.done ? "☑" : "☐"} ${item.index}. ${item.text}`;
          return li;
        });
        el.checklistItems.replaceChildren(...nodes);
      } else {
        el.checklistDisclosure.hidden = true;
      }
    } else {
      el.activeTaskBar.hidden = true;
    }

    if (state.lastListRunningState !== isRunning) {
      state.lastListRunningState = isRunning;
      renderWorkflows();
      renderRecentTasks();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Chat Feed Rendering & Interactive Prompt Cards                     */
  /* ------------------------------------------------------------------ */

  function hideEmptyWelcome() {
    if (el.chatEmptyState && !el.chatEmptyState.hidden) {
      el.chatEmptyState.hidden = true;
    }
  }

  function scrollChatToBottom() {
    requestAnimationFrame(() => {
      el.chatFeed.scrollTop = el.chatFeed.scrollHeight;
    });
  }

  function resetChatFeedUI() {
    for (const child of Array.from(el.chatFeed.children)) {
      if (child !== el.chatEmptyState) {
        child.remove();
      }
    }
    if (el.chatEmptyState) {
      el.chatEmptyState.hidden = false;
    }
    if (el.liveStatusBar) {
      el.liveStatusBar.hidden = true;
    }
    state.activeTask = {
      running: false,
      task_id: null,
      goal: "",
      status: "idle",
      step_count: 0,
      understood_goal: "",
      checklist: [],
      pending_prompt: null,
    };
    renderChecklistBar();
    renderTaskControls();
  }

  async function requestNewChat(cancelRunning = false) {
    if (state.activeTask.running && !cancelRunning) {
      openDestructiveConfirm({
        title: "Stop current task and start a new chat?",
        body: "An agent task is currently running. Starting a new chat will cancel the active task and clear the conversation feed. Saved workflows and LLM stats are preserved.",
        confirmLabel: "Stop & New Chat",
        onConfirm: async () => {
          await requestNewChat(true);
        },
      });
      return;
    }
    try {
      const res = await apiFetch("/api/chat/reset", {
        method: "POST",
        body: { cancel_running: Boolean(cancelRunning) },
      });
      if (typeof res?.conversation_id === "string") state.conversationId = res.conversation_id;
      if (Array.isArray(res?.conversations)) state.conversations = res.conversations;
      resetChatFeedUI();
      renderConversations();
      showToast("Started a new conversation.", "ok");
    } catch (err) {
      showToast(err.message || "Failed to reset chat.", "error");
    }
  }

  function appendUserMessage(text) {
    hideEmptyWelcome();
    const row = createEl("div", "msg-row msg-row--user");
    row.appendChild(createEl("div", "user-bubble", text));
    row.appendChild(createEl("span", "msg-meta", "You"));
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
  }

  function appendTaskDivider(data) {
    hideEmptyWelcome();
    const label = data.resumed
      ? `Resumed Task #${data.task_id} (from step ${data.step_count || 0}) · ${data.goal}`
      : `Started Task #${data.task_id} · ${data.trust_mode} · ${data.speed_profile}`;
    const pill = createEl("div", "task-divider", label);
    el.chatFeed.appendChild(pill);
    scrollChatToBottom();
  }

  function appendStepNotice(level, message, stepNum = null) {
    hideEmptyWelcome();
    const row = createEl("div", "msg-row msg-row--agent");
    const box = createEl(
      "div",
      "step-notice" +
        (level === "warn"
          ? " step-notice--warn"
          : level === "error"
            ? " step-notice--error"
            : level === "connection"
              ? " step-notice--connection"
              : "")
    );
    const iconText = level === "warn" ? "⚠" : level === "error" ? "✗" : level === "connection" ? "✓" : "•";
    box.appendChild(createEl("span", "step-icon", iconText));
    const prefix = stepNum ? `[Step ${stepNum}] ` : "";
    box.appendChild(createEl("span", "", `${prefix}${message}`));
    row.appendChild(box);
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
  }

  function appendReasoningBubble(reason, stepNum = null) {
    hideEmptyWelcome();
    const row = createEl("div", "msg-row msg-row--agent");
    const details = createEl("details", "reasoning-card");
    details.open = true;
    const summaryLabel = stepNum ? `[AI] Reasoning · Step ${stepNum}` : "[AI] Reasoning";
    details.appendChild(createEl("summary", "", summaryLabel));
    details.appendChild(createEl("div", "reasoning-body", reason));
    row.appendChild(details);
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
  }

  function appendRecordsCard(title, items) {
    hideEmptyWelcome();
    const row = createEl("div", "msg-row msg-row--agent");
    const card = createEl("article", "summary-card");
    card.appendChild(createEl("h2", "interactive-title", title || "Scraped Records"));

    if (!Array.isArray(items) || items.length === 0) {
      card.appendChild(createEl("p", "empty-state-text", "No records returned."));
    } else {
      const cols = [];
      const seen = new Set();
      for (const item of items.slice(0, 50)) {
        if (item && typeof item === "object") {
          for (const k of Object.keys(item)) {
            if (!seen.has(k)) {
              seen.add(k);
              cols.push(k);
            }
          }
        }
      }
      const rows = items.slice(0, 50).map((item) => cols.map((c) => item?.[c] ?? ""));
      card.appendChild(buildAccessibleTable(title || "Scraped records", cols, rows));
    }

    row.appendChild(card);
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
  }

  function appendMemoryRecallCard(data) {
    hideEmptyWelcome();
    const row = createEl("div", "msg-row msg-row--agent");
    const card = createEl("article", "summary-card");
    const title = data?.query ? `Memory Recall (${data.query})` : "Memory Recall (Latest)";
    card.appendChild(createEl("h2", "interactive-title", title));

    const prefs = data?.preferences || {};
    const prefEntries = Object.entries(prefs);
    if (prefEntries.length > 0) {
      card.appendChild(createEl("p", "field-label", "Preferences"));
      const ul = createEl("ul", "checklist-items");
      for (const [k, v] of prefEntries) {
        ul.appendChild(createEl("li", "checklist-item", `${k} = ${v}`));
      }
      card.appendChild(ul);
    }

    const notes = data?.notes || [];
    if (notes.length > 0) {
      card.appendChild(createEl("p", "field-label", `Saved Notes (${notes.length})`));
      const ul = createEl("ul", "checklist-items");
      for (const n of notes.slice(0, 10)) {
        ul.appendChild(createEl("li", "checklist-item", `[Task #${n.task_id} ${n.category}] ${n.content}`));
      }
      card.appendChild(ul);
    }

    const tasks = data?.tasks || [];
    if (tasks.length > 0) {
      card.appendChild(createEl("p", "field-label", `Recent Tasks (${tasks.length})`));
      const ul = createEl("ul", "checklist-items");
      for (const t of tasks.slice(0, 6)) {
        ul.appendChild(createEl("li", "checklist-item", `#${t.id} [${t.status}] ${t.goal}`));
      }
      card.appendChild(ul);
    }

    const scraped = data?.scraped_items || [];
    if (scraped.length > 0) {
      appendRecordsCard(`Stored Scraped Items (Task #${data.scraped_task_id || "?"})`, scraped);
    }

    if (prefEntries.length === 0 && notes.length === 0 && tasks.length === 0 && scraped.length === 0) {
      card.appendChild(createEl("p", "empty-state-text", "No matching memory records found."));
    }

    row.appendChild(card);
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
  }

  function appendSummaryCard(data) {
    hideEmptyWelcome();
    const row = createEl("div", "msg-row msg-row--agent");
    const card = createEl("article", "summary-card");

    const head = createEl("div", "interactive-head");
    head.appendChild(createEl("h2", "interactive-title", `Task #${data.task_id} Summary`));
    const statusBadgeClass =
      data.status === "done"
        ? "badge badge--ok"
        : data.status === "failed"
          ? "badge badge--danger"
          : "badge badge--warn";
    head.appendChild(createEl("span", statusBadgeClass, data.status));
    card.appendChild(head);

    const stats = data.stats || {};
    const metrics = createEl("div", "summary-metrics");
    metrics.append(
      createEl("span", "badge", `Duration: ${Number(data.elapsed_sec || 0).toFixed(1)}s`),
      createEl("span", "badge", `Actions: ${stats.total ?? 0}`),
      createEl("span", "badge badge--ok", `OK: ${stats.ok ?? 0}`),
      createEl("span", "badge badge--danger", `Err: ${stats.error ?? 0}`),
      createEl("span", "badge badge--warn", `Rej: ${stats.rejected ?? 0}`)
    );
    card.appendChild(metrics);

    const blocks = splitTextAndTables(data.summary_text || "(none)");
    for (const blk of blocks) {
      if (blk.type === "table") {
        card.appendChild(buildAccessibleTable(`Task #${data.task_id} summary table`, blk.headers, blk.rows));
      } else {
        card.appendChild(createEl("p", "summary-text", blk.value));
      }
    }

    if (Array.isArray(stats.issues) && stats.issues.length > 0) {
      const det = createEl("details", "compact-disclosure");
      det.appendChild(createEl("summary", "", `Review items / retries (${stats.issues.length})`));
      const ul = createEl("ul", "checklist-items");
      for (const issue of stats.issues.slice(0, 6)) {
        ul.appendChild(
          createEl(
            "li",
            "checklist-item",
            `Step ${issue.step_num} (${issue.result}): ${issue.error_msg || issue.action_json}`
          )
        );
      }
      det.appendChild(ul);
      card.appendChild(det);
    }

    row.appendChild(card);
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
  }

  async function submitPromptResponse(promptId, action, text = "", cardEl = null) {
    if (!promptId) return;
    const buttons = cardEl ? Array.from(cardEl.querySelectorAll("button, input")) : [];
    for (const ctrl of buttons) ctrl.disabled = true;

    try {
      await apiFetch("/api/tasks/respond", {
        method: "POST",
        body: { prompt_id: promptId, action, text },
      });
      markPromptCardResolved(promptId, `${action}${text ? `: ${text}` : ""}`);
    } catch (err) {
      for (const ctrl of buttons) ctrl.disabled = false;
      showToast(err.message || "Failed to send response.", "error");
    }
  }

  function markPromptCardResolved(promptId, resolutionText) {
    const card = el.chatFeed.querySelector(`[data-prompt-id="${CSS.escape(promptId)}"]`);
    if (!card) return;
    card.dataset.resolved = "true";
    for (const ctrl of card.querySelectorAll("button, input")) {
      ctrl.disabled = true;
    }
    const badge = card.querySelector("[data-prompt-badge]");
    if (badge) {
      badge.className = "badge badge--ok";
      badge.textContent = `Resolved · ${resolutionText}`;
    }
    if (state.activeTask.pending_prompt?.prompt_id === promptId) {
      state.activeTask.pending_prompt = null;
      renderActiveTaskState();
    }
  }

  function renderInteractivePromptCard(kind, payload) {
    hideEmptyWelcome();
    const promptId = String(payload.prompt_id || "");
    if (!promptId) return;

    // Avoid duplicating an already-rendered pending prompt on reconnect
    if (el.chatFeed.querySelector(`[data-prompt-id="${CSS.escape(promptId)}"]`)) {
      return;
    }

    const row = createEl("div", "msg-row msg-row--agent");
    const card = createEl(
      "section",
      "interactive-card" + (kind !== "ask_user" ? ` interactive-card--${kind === "manual_pause" ? "manual" : "confirm"}` : "")
    );
    card.dataset.promptId = promptId;
    card.setAttribute("aria-label", "Interactive agent prompt");

    const head = createEl("div", "interactive-head");
    const title =
      kind === "confirm"
        ? "Confirmation Required"
        : kind === "manual_pause"
          ? "Manual Action Required"
          : "Agent Question";
    head.appendChild(createEl("h2", "interactive-title", title));
    const badge = createEl("span", "badge badge--warn", "Waiting for you");
    badge.dataset.promptBadge = "true";
    head.appendChild(badge);
    card.appendChild(head);

    const bodyText = payload.prompt || payload.question || payload.message || "";
    card.appendChild(createEl("p", "interactive-prompt", bodyText));

    if (kind === "ask_user" && Array.isArray(payload.options) && payload.options.length > 0) {
      const optsWrap = createEl("div", "interactive-options");
      payload.options.forEach((optText, idx) => {
        const chip = createEl("button", "chip-btn", `${idx + 1}. ${optText}`);
        chip.type = "button";
        chip.addEventListener("click", () => submitPromptResponse(promptId, "answer", optText, card));
        optsWrap.appendChild(chip);
      });
      card.appendChild(optsWrap);
    }

    if (kind === "confirm" || kind === "ask_user") {
      const replyForm = createEl("form", "interactive-reply-row");
      const inputId = `reply-${promptId}`;
      const lbl = createEl(
        "label",
        "visually-hidden",
        kind === "confirm" ? "Custom override instruction" : "Custom reply"
      );
      lbl.setAttribute("for", inputId);

      const input = createEl("input", "control-input");
      input.id = inputId;
      input.type = "text";
      input.placeholder =
        kind === "confirm" ? "Or type custom override instructions..." : "Or type your own answer...";
      input.enterKeyhint = "send";

      const sendBtn = createEl(
        "button",
        "btn btn--secondary btn--sm",
        kind === "confirm" ? "Send Override" : "Send Reply"
      );
      sendBtn.type = "submit";

      replyForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const val = input.value.trim();
        if (!val) {
          input.focus();
          return;
        }
        submitPromptResponse(promptId, kind === "confirm" ? "override" : "answer", val, card);
      });

      replyForm.append(lbl, input, sendBtn);
      card.appendChild(replyForm);
    }

    const actions = createEl("div", "interactive-actions");
    const mainActions = createEl("div", "interactive-actions-main");

    if (kind === "confirm") {
      const approveBtn = createEl("button", "btn btn--ok btn--sm", "Approve");
      approveBtn.type = "button";
      approveBtn.addEventListener("click", () => submitPromptResponse(promptId, "approve", "", card));

      const rejectBtn = createEl("button", "btn btn--secondary btn--sm", "Reject");
      rejectBtn.type = "button";
      rejectBtn.addEventListener("click", () => submitPromptResponse(promptId, "reject", "", card));

      mainActions.append(approveBtn, rejectBtn);
    } else if (kind === "manual_pause") {
      const contBtn = createEl("button", "btn btn--primary btn--sm", "Handle Manually & Resume");
      contBtn.type = "button";
      contBtn.addEventListener("click", () => submitPromptResponse(promptId, "continue", "", card));
      mainActions.appendChild(contBtn);
    }

    const cancelBtn = createEl("button", "btn btn--danger btn--sm", "Cancel Task");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", () => submitPromptResponse(promptId, "cancel", "", card));

    actions.append(mainActions, cancelBtn);
    card.appendChild(actions);

    row.appendChild(card);
    el.chatFeed.appendChild(row);
    scrollChatToBottom();
    announceAlert(`${title}: ${bodyText}`);
  }

  /* ------------------------------------------------------------------ */
  /* State Snapshot Hydration & WebSocket Event Handling                */
  /* ------------------------------------------------------------------ */

  function applyStateSnapshot(snap) {
    if (!snap || typeof snap !== "object") return;
    if (typeof snap.conversation_id === "string") state.conversationId = snap.conversation_id;
    if (Array.isArray(snap.conversations)) state.conversations = snap.conversations;
    if (snap.settings) state.settings = { ...state.settings, ...snap.settings };
    if (snap.browser) state.browser = { ...state.browser, ...snap.browser };
    if (Array.isArray(snap.tabs)) state.tabs = snap.tabs;
    if (snap.active_tab_index !== undefined) state.activeTabIndex = snap.active_tab_index;
    if (snap.llms) state.llms = snap.llms;
    if (Array.isArray(snap.workflows)) state.workflows = snap.workflows;
    if (snap.google) state.google = snap.google;
    if (Array.isArray(snap.recent_tasks)) state.recentTasks = snap.recent_tasks;
    if (snap.active_task) state.activeTask = { ...state.activeTask, ...snap.active_task };

    renderSettings();
    renderBrowserAndTabs();
    renderLlmsAndStats();
    renderGoogleWorkspace();
    renderConversations();
    renderWorkflows();
    renderRecentTasks();
    renderActiveTaskState();

    if (Array.isArray(snap.messages)) {
      restoreConversationMessages(snap.messages);
    }

    if (state.activeTask.pending_prompt) {
      const pp = state.activeTask.pending_prompt;
      renderInteractivePromptCard(pp.kind, pp);
    }
  }

  function handleWsEvent(msg) {
    if (!msg || typeof msg !== "object") return;
    const type = msg.type;
    const data = msg.data || {};

    switch (type) {
      case "auth_ok":
        state.wsConnected = true;
        state.wsReconnectAttempt = 0;
        setWsStatus("ok", "Live Connected");
        break;
      case "pong":
        break;
      case "state_snapshot":
        applyStateSnapshot(data);
        break;
      case "settings_updated":
        if (data.settings) state.settings = { ...state.settings, ...data.settings };
        renderSettings();
        break;
      case "browser_updated":
        if (data.browser) state.browser = { ...state.browser, ...data.browser };
        if (Array.isArray(data.tabs)) state.tabs = data.tabs;
        if (data.active_tab_index !== undefined) state.activeTabIndex = data.active_tab_index;
        renderBrowserAndTabs();
        break;
      case "llms_updated":
        state.llms = data;
        renderLlmsAndStats();
        break;
      case "workflows_updated":
        if (Array.isArray(data.workflows)) state.workflows = data.workflows;
        renderWorkflows();
        break;
      case "google_updated":
        state.google = data;
        renderGoogleWorkspace();
        break;
      case "conversations_updated":
        if (typeof data.conversation_id === "string") state.conversationId = data.conversation_id;
        if (Array.isArray(data.conversations)) state.conversations = data.conversations;
        renderConversations();
        break;
      case "conversation_loaded":
        if (typeof data.conversation_id === "string") state.conversationId = data.conversation_id;
        if (Array.isArray(data.conversations)) state.conversations = data.conversations;
        if (data.active_task) state.activeTask = { ...state.activeTask, ...data.active_task };
        renderConversations();
        renderActiveTaskState();
        restoreConversationMessages(data.messages || []);
        break;
      case "tasks_updated":
        if (Array.isArray(data.recent_tasks)) state.recentTasks = data.recent_tasks;
        renderRecentTasks();
        break;
      case "task_started":
        state.activeTask = {
          running: true,
          task_id: data.task_id ?? null,
          goal: data.goal || "",
          status: "running",
          step_count: data.step_count || 0,
          understood_goal: data.goal || "",
          checklist: [],
          pending_prompt: null,
        };
        el.liveStatusBar.hidden = true;
        appendTaskDivider(data);
        renderActiveTaskState();
        break;
      case "task_status":
        if (data.message) {
          el.liveStatusText.textContent = data.message;
          el.liveStatusBar.hidden = false;
        } else {
          el.liveStatusBar.hidden = true;
        }
        break;
      case "task_checklist":
        state.activeTask.understood_goal = data.understood_goal || state.activeTask.goal;
        state.activeTask.checklist = Array.isArray(data.checklist) ? data.checklist : [];
        el.liveStatusBar.hidden = true;
        renderActiveTaskState();
        break;
      case "checklist_progress":
        if (Array.isArray(data.checklist)) {
          state.activeTask.checklist = data.checklist;
        }
        renderActiveTaskState();
        if (data.text) {
          appendStepNotice("connection", `Checklist #${data.completed_index} complete: ${data.text}`);
        }
        break;
      case "agent_reasoning":
        if (data.step_num != null) {
          state.activeTask.step_count = Math.max(state.activeTask.step_count || 0, Number(data.step_num));
          renderActiveTaskState();
        }
        if (data.reason) {
          appendReasoningBubble(data.reason, data.step_num);
        }
        break;
      case "agent_step":
        el.liveStatusBar.hidden = true;
        if (data.step_num != null) {
          state.activeTask.step_count = Math.max(state.activeTask.step_count || 0, Number(data.step_num));
          renderActiveTaskState();
        }
        if (data.message) {
          appendStepNotice(data.level || "info", data.message, data.step_num);
        }
        break;
      case "scraped_records":
        appendRecordsCard(data.title || "Scraped Records", data.items || []);
        break;
      case "memory_recall":
        appendMemoryRecallCard(data);
        break;
      case "prompt_confirm":
        el.liveStatusBar.hidden = true;
        state.activeTask.pending_prompt = { kind: "confirm", ...data };
        renderActiveTaskState();
        renderInteractivePromptCard("confirm", data);
        break;
      case "prompt_ask_user":
        el.liveStatusBar.hidden = true;
        state.activeTask.pending_prompt = { kind: "ask_user", ...data };
        renderActiveTaskState();
        renderInteractivePromptCard("ask_user", data);
        break;
      case "prompt_manual_pause":
        el.liveStatusBar.hidden = true;
        state.activeTask.pending_prompt = { kind: "manual_pause", ...data };
        renderActiveTaskState();
        renderInteractivePromptCard("manual_pause", data);
        break;
      case "prompt_resolved":
        markPromptCardResolved(String(data.prompt_id || ""), data.resolution || "Done");
        break;
      case "chat_reset":
        if (typeof data.conversation_id === "string") state.conversationId = data.conversation_id;
        if (Array.isArray(data.conversations)) state.conversations = data.conversations;
        resetChatFeedUI();
        renderConversations();
        break;
      case "task_finished":
        el.liveStatusBar.hidden = true;
        state.activeTask.running = false;
        state.activeTask.status = data.status || "done";
        state.activeTask.pending_prompt = null;
        if (data.status === "done" && Array.isArray(state.activeTask.checklist)) {
          state.activeTask.checklist = state.activeTask.checklist.map((item) => ({
            ...item,
            done: true,
          }));
        }
        renderActiveTaskState();
        appendSummaryCard(data);
        refreshTasksAndStats();
        break;
      case "error":
        el.liveStatusBar.hidden = true;
        appendStepNotice("error", data.message || "Unexpected backend error.");
        break;
      default:
        break;
    }
  }

  function connectWebSocket() {
    if (!state.token) {
      setWsStatus("danger", "Session Locked");
      openTokenModal();
      return;
    }

    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    window.clearTimeout(state.wsReconnectTimer);
    window.clearInterval(state.wsPingTimer);

    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${wsProto}//${window.location.host}/ws`;
    setWsStatus("neutral", "Connecting...");

    const socket = new WebSocket(wsUrl);
    state.ws = socket;

    socket.addEventListener("open", () => {
      socket.send(JSON.stringify({ type: "auth", token: state.token }));
      state.wsPingTimer = window.setInterval(() => {
        if (socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: "ping" }));
        }
      }, 25000);
    });

    socket.addEventListener("message", (event) => {
      try {
        const parsed = JSON.parse(event.data);
        handleWsEvent(parsed);
      } catch (_) {
        /* Ignore malformed frames */
      }
    });

    socket.addEventListener("close", (event) => {
      window.clearInterval(state.wsPingTimer);
      state.wsConnected = false;
      state.ws = null;

      if (event.code === 4401 || event.code === 1008) {
        storeToken("");
        setWsStatus("danger", "Session Locked");
        openTokenModal("Session token was rejected. Please enter the current launch token.");
        return;
      }

      setWsStatus("warn", "Reconnecting...");
      const delayMs = Math.min(10000, 1000 * 2 ** Math.min(state.wsReconnectAttempt, 4));
      state.wsReconnectAttempt += 1;
      state.wsReconnectTimer = window.setTimeout(connectWebSocket, delayMs);
    });

    socket.addEventListener("error", () => {
      setWsStatus("warn", "Connection Issue");
    });
  }

  /* ------------------------------------------------------------------ */
  /* Action Handlers (REST Calls + Modals)                              */
  /* ------------------------------------------------------------------ */

  async function refreshInitialState() {
    const snap = await apiFetch("/api/state");
    applyStateSnapshot(snap);
  }

  async function refreshTasksAndStats() {
    try {
      const [tasksRes, llmsRes] = await Promise.all([
        apiFetch("/api/tasks?limit=15"),
        apiFetch("/api/llms"),
      ]);
      if (Array.isArray(tasksRes?.tasks)) state.recentTasks = tasksRes.tasks;
      if (llmsRes) state.llms = llmsRes;
      renderLlmsAndStats();
      renderRecentTasks();
    } catch (_) {
      /* Handled by apiFetch */
    }
  }

  async function updateSettings(patch, toastLabel) {
    try {
      const res = await apiFetch("/api/settings", { method: "PATCH", body: patch });
      if (res?.settings) state.settings = { ...state.settings, ...res.settings };
      renderSettings();
      if (toastLabel) showToast(toastLabel, "ok", 2200);
    } catch (err) {
      renderSettings();
      showToast(err.message || "Could not update setting.", "error");
    }
  }

  async function connectBrowser() {
    const browserType = el.browserTypeSelect.value;
    el.btnBrowserConnect.disabled = true;
    try {
      const res = await apiFetch("/api/browser/connect", {
        method: "POST",
        timeoutMs: 25000,
        body: { browser_type: browserType, mode: "auto" },
      });
      if (res?.browser) state.browser = res.browser;
      if (Array.isArray(res?.tabs)) state.tabs = res.tabs;
      state.activeTabIndex = res?.active_tab_index ?? null;
      renderBrowserAndTabs();
      showToast(`Connected to ${browserType}.`, "ok");
    } catch (err) {
      showToast(err.message || "Failed to connect browser.", "error");
    } finally {
      el.btnBrowserConnect.disabled = false;
    }
  }

  async function refreshTabs() {
    el.btnRefreshTabs.disabled = true;
    try {
      const res = await apiFetch("/api/tabs");
      if (res?.browser) state.browser = res.browser;
      if (Array.isArray(res?.tabs)) state.tabs = res.tabs;
      state.activeTabIndex = res?.active_tab_index ?? null;
      renderBrowserAndTabs();
      showToast("Tabs refreshed.", "info", 1800);
    } catch (err) {
      showToast(err.message || "Could not refresh tabs.", "error");
    } finally {
      el.btnRefreshTabs.disabled = false;
    }
  }

  async function selectTab(index) {
    if (!index) return;
    try {
      const res = await apiFetch("/api/tabs/select", {
        method: "POST",
        body: { index: Number(index) },
      });
      if (res?.browser) state.browser = res.browser;
      if (Array.isArray(res?.tabs)) state.tabs = res.tabs;
      state.activeTabIndex = res?.active_tab_index ?? Number(index);
      renderBrowserAndTabs();
    } catch (err) {
      showToast(err.message || "Failed to switch tab.", "error");
      renderBrowserAndTabs();
    }
  }

  async function startTask(rawInput) {
    const goal = rawInput.trim();
    if (!goal || state.activeTask.running) return;

    const lowered = goal.toLowerCase();
    if (lowered === "continue" || lowered === "/resume") {
      await resumeTask(null);
      return;
    }
    if (lowered.startsWith("/resume ")) {
      const maybeId = goal.split(/\s+/, 2)[1]?.trim();
      if (/^\d+$/.test(maybeId || "")) {
        await resumeTask(Number(maybeId));
        return;
      }
    }

    state.lastUserGoal = goal;
    appendUserMessage(goal);
    el.taskInput.value = "";
    autoSizeTextarea();

    try {
      const res = await apiFetch("/api/tasks/start", {
        method: "POST",
        body: { goal },
      });
      if (res?.command_handled && res?.message) {
        appendStepNotice("connection", res.message);
      }
    } catch (err) {
      el.taskInput.value = goal;
      autoSizeTextarea();
      appendStepNotice("error", err.message || "Could not start task.");
      showToast(err.message || "Could not start task.", "error");
    }
  }

  async function resumeTask(taskId = null) {
    if (state.activeTask.running) return;
    try {
      await apiFetch("/api/tasks/resume", {
        method: "POST",
        body: { task_id: taskId },
      });
    } catch (err) {
      showToast(err.message || "No unfinished task available to resume.", "error");
    }
  }

  async function cancelActiveTask() {
    el.btnStopTask.disabled = true;
    try {
      if (state.ws && state.ws.readyState === WebSocket.OPEN) {
        state.ws.send(JSON.stringify({ type: "cancel_task" }));
      }
      await apiFetch("/api/tasks/cancel", { method: "POST" });
      showToast("Cancellation requested...", "info", 2200);
    } catch (err) {
      showToast(err.message || "Cancel request failed.", "error");
      renderActiveTaskState();
    }
  }

  async function runWorkflow(name) {
    if (state.activeTask.running) return;
    try {
      await apiFetch(`/api/workflows/${encodeURIComponent(name)}/run`, { method: "POST" });
      if (isNarrowViewport()) closeMobileDrawers();
    } catch (err) {
      showToast(err.message || `Could not run workflow '${name}'.`, "error");
    }
  }

  function openDestructiveConfirm({ title, body, confirmLabel, onConfirm }) {
    el.confirmActionTitle.textContent = title;
    el.confirmActionBody.textContent = body;
    el.btnConfirmDanger.textContent = confirmLabel;
    state.pendingConfirmAction = onConfirm;
    el.confirmActionDialog.showModal();
  }

  async function selectConversation(conversationId) {
    try {
      const res = await apiFetch(`/api/conversations/${encodeURIComponent(conversationId)}/select`, {
        method: "POST",
      });
      if (typeof res?.conversation_id === "string") state.conversationId = res.conversation_id;
      if (Array.isArray(res?.conversations)) state.conversations = res.conversations;
      if (res?.active_task) state.activeTask = { ...state.activeTask, ...res.active_task };
      renderConversations();
      renderActiveTaskState();
      restoreConversationMessages(res?.messages || []);
      if (isNarrowViewport()) closeMobileDrawers();
    } catch (err) {
      showToast(err.message || "Could not switch conversation.", "error");
    }
  }

  function confirmDeleteConversation(conversationId, title) {
    openDestructiveConfirm({
      title: `Delete chat "${title}"?`,
      body: `This permanently deletes "${title}" and its messages from SQLite chat history.`,
      confirmLabel: "Delete Chat",
      onConfirm: async () => {
        try {
          const res = await apiFetch(`/api/conversations/${encodeURIComponent(conversationId)}`, {
            method: "DELETE",
          });
          if (typeof res?.conversation_id === "string") state.conversationId = res.conversation_id;
          if (Array.isArray(res?.conversations)) state.conversations = res.conversations;
          renderConversations();
          if (Array.isArray(res?.messages)) {
            restoreConversationMessages(res.messages);
          }
          showToast(`Deleted chat '${title}'.`, "ok");
        } catch (err) {
          showToast(err.message || "Failed to delete chat.", "error");
        }
      },
    });
  }

  function confirmDeleteWorkflow(name) {
    openDestructiveConfirm({
      title: `Delete workflow "${name}"?`,
      body: `This will permanently remove the saved workflow shortcut "${name}" from SQLite.`,
      confirmLabel: "Delete Workflow",
      onConfirm: async () => {
        try {
          const res = await apiFetch(`/api/workflows/${encodeURIComponent(name)}`, { method: "DELETE" });
          if (Array.isArray(res?.workflows)) state.workflows = res.workflows;
          renderWorkflows();
          showToast(`Deleted workflow '${name}'.`, "ok");
        } catch (err) {
          showToast(err.message || "Failed to delete workflow.", "error");
        }
      },
    });
  }

  function confirmRemoveLlm(name) {
    openDestructiveConfirm({
      title: `Remove LLM profile "${name}"?`,
      body: `This removes "${name}" from SQLite and failover routing. Your .env file stays safe until edited.`,
      confirmLabel: "Remove Profile",
      onConfirm: async () => {
        try {
          const res = await apiFetch(`/api/llms/${encodeURIComponent(name)}`, { method: "DELETE" });
          if (res?.llms) state.llms = res.llms;
          renderLlmsAndStats();
          showToast(`Removed LLM profile '${name}'.`, "ok");
        } catch (err) {
          showToast(err.message || "Failed to remove LLM profile.", "error");
        }
      },
    });
  }

  async function switchActiveLlm(name) {
    if (!name) return;
    try {
      const res = await apiFetch("/api/llms/use", {
        method: "POST",
        body: { name },
      });
      if (res?.llms) state.llms = res.llms;
      renderLlmsAndStats();
      showToast(`Active LLM set to '${name}'.`, "ok");
    } catch (err) {
      showToast(err.message || "Could not switch active LLM.", "error");
      renderLlmsAndStats();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Add LLM Modal Wizard (Presets + 2-Step Smoke Test + Recovery)      */
  /* ------------------------------------------------------------------ */

  function getSelectedPresetKey() {
    for (const r of el.llmPresetRadios) {
      if (r.checked) return r.value;
    }
    return "gemini";
  }

  function applyLlmPreset(presetKey) {
    const preset = PROVIDER_PRESETS[presetKey] || PROVIDER_PRESETS.gemini;
    el.llmName.value = preset.name;
    el.llmModel.value = preset.model;
    el.llmBaseUrl.value = preset.baseUrl;
    el.llmBaseUrlField.hidden = !preset.needsBaseUrl;
    el.llmBaseUrl.required = preset.needsBaseUrl;
    el.llmApiKeyField.hidden = !preset.needsKey;
    el.llmApiKey.required = preset.needsKey;
    if (!preset.needsKey) el.llmApiKey.value = "";
    resetSmokeTestUi();
    clearFieldError(el.llmName, el.llmNameErr);
    clearFieldError(el.llmBaseUrl, el.llmBaseUrlErr);
    clearFieldError(el.llmModel, el.llmModelErr);
    clearFieldError(el.llmApiKey, el.llmKeyErr);
  }

  function resetSmokeTestUi() {
    el.smokeTestPanel.hidden = true;
    delete el.smokeTestPanel.dataset.state;
    el.smokeStep1.dataset.status = "";
    el.smokeStep2.dataset.status = "";
    el.smokeTestMessage.textContent = "";
    el.smokeSuggestionsWrap.hidden = true;
    el.smokeSuggestionsChips.replaceChildren();
    el.btnSaveUnverifiedLlm.hidden = true;
  }

  function openAddLlmModal() {
    for (const r of el.llmPresetRadios) {
      r.checked = r.value === "gemini";
    }
    applyLlmPreset("gemini");
    el.llmApiKey.value = "";
    el.llmApiKey.type = "password";
    el.btnToggleKeyVisibility.setAttribute("aria-pressed", "false");
    el.btnToggleKeyVisibility.setAttribute("aria-label", "Show API key");
    el.btnToggleKeyVisibility.textContent = "Show";
    el.llmSetActive.checked = true;
    el.addLlmDialog.showModal();
    el.llmName.focus();
  }

  function validateLlmForm(skipKeyCheck = false) {
    let firstInvalid = null;
    const presetKey = getSelectedPresetKey();
    const preset = PROVIDER_PRESETS[presetKey] || PROVIDER_PRESETS.gemini;

    const nameVal = el.llmName.value.trim();
    if (!nameVal) {
      setFieldError(el.llmName, el.llmNameErr, "Profile name is required.");
      firstInvalid ||= el.llmName;
    } else {
      clearFieldError(el.llmName, el.llmNameErr);
    }

    if (preset.needsBaseUrl) {
      const urlVal = el.llmBaseUrl.value.trim();
      if (!urlVal || !isValidHttpUrl(urlVal)) {
        setFieldError(el.llmBaseUrl, el.llmBaseUrlErr, "Enter a valid http:// or https:// base URL.");
        firstInvalid ||= el.llmBaseUrl;
      } else {
        clearFieldError(el.llmBaseUrl, el.llmBaseUrlErr);
      }
    } else {
      clearFieldError(el.llmBaseUrl, el.llmBaseUrlErr);
    }

    const modelVal = el.llmModel.value.trim();
    if (!modelVal) {
      setFieldError(el.llmModel, el.llmModelErr, "Model name is required.");
      firstInvalid ||= el.llmModel;
    } else {
      clearFieldError(el.llmModel, el.llmModelErr);
    }

    if (preset.needsKey && !skipKeyCheck) {
      const keyVal = el.llmApiKey.value.trim();
      if (!keyVal) {
        setFieldError(el.llmApiKey, el.llmKeyErr, "API key is required for this provider.");
        firstInvalid ||= el.llmApiKey;
      } else {
        clearFieldError(el.llmApiKey, el.llmKeyErr);
      }
    } else {
      clearFieldError(el.llmApiKey, el.llmKeyErr);
    }

    if (firstInvalid) {
      firstInvalid.focus();
      return null;
    }

    return {
      name: nameVal,
      provider: presetKey,
      model: modelVal,
      base_url: preset.needsBaseUrl ? el.llmBaseUrl.value.trim() : preset.baseUrl,
      api_key: preset.needsKey ? el.llmApiKey.value.trim() : "ollama",
      set_active: Boolean(el.llmSetActive.checked),
    };
  }

  async function submitAddLlm(forceUnverified = false) {
    const payload = validateLlmForm(false);
    if (!payload) return;

    el.btnTestSaveLlm.disabled = true;
    el.btnSaveUnverifiedLlm.disabled = true;
    el.btnTestSaveLlm.textContent = forceUnverified ? "Saving..." : "Testing...";
    el.btnTestSaveLlm.setAttribute("aria-busy", "true");

    if (!forceUnverified) {
      el.smokeTestPanel.hidden = false;
      delete el.smokeTestPanel.dataset.state;
      el.smokeStep1.dataset.status = "";
      el.smokeStep2.dataset.status = "";
      el.smokeTestMessage.textContent = "Running 2-step smoke test (connection + JSON schema)...";
      el.smokeSuggestionsWrap.hidden = true;
      el.btnSaveUnverifiedLlm.hidden = true;
    }

    try {
      const res = await apiFetch("/api/llms/add", {
        method: "POST",
        timeoutMs: 45000,
        body: { ...payload, force_save_unverified: forceUnverified },
      });

      if (res?.ok && res?.saved) {
        if (res.llms) state.llms = res.llms;
        renderLlmsAndStats();
        el.smokeTestPanel.dataset.state = "ok";
        el.smokeStep1.dataset.status = "pass";
        el.smokeStep2.dataset.status = "pass";
        el.smokeTestMessage.textContent = res.smoke_test?.message || `Saved '${payload.name}'.`;
        showToast(
          forceUnverified
            ? `Saved '${payload.name}' as unverified.`
            : `Verified and activated '${payload.name}'.`,
          "ok"
        );
        el.addLlmDialog.close();
        return;
      }

      const smoke = res?.smoke_test || {};
      const errKind = smoke.error_kind || "network";
      el.smokeTestPanel.hidden = false;
      el.smokeTestPanel.dataset.state = "error";
      el.smokeStep1.dataset.status = errKind === "schema" ? "pass" : "fail";
      el.smokeStep2.dataset.status = "fail";
      el.smokeTestMessage.textContent = smoke.message || "Smoke test failed. Review settings below.";

      if (errKind === "auth" && payload.provider !== "ollama") {
        setFieldError(el.llmApiKey, el.llmKeyErr, "Authentication failed — check or re-enter your API key.");
        el.llmApiKey.focus();
      }

      if (Array.isArray(smoke.suggested_models) && smoke.suggested_models.length > 0) {
        const chips = smoke.suggested_models.map((mdl) => {
          const btn = createEl("button", "chip-btn mono", mdl);
          btn.type = "button";
          btn.addEventListener("click", () => {
            el.llmModel.value = mdl;
            clearFieldError(el.llmModel, el.llmModelErr);
            el.llmModel.focus();
          });
          return btn;
        });
        el.smokeSuggestionsChips.replaceChildren(...chips);
        el.smokeSuggestionsWrap.hidden = false;
      }

      el.btnSaveUnverifiedLlm.hidden = false;
    } catch (err) {
      el.smokeTestPanel.hidden = false;
      el.smokeTestPanel.dataset.state = "error";
      el.smokeTestMessage.textContent = err.message || "Failed to reach backend smoke test.";
      el.btnSaveUnverifiedLlm.hidden = false;
    } finally {
      el.btnTestSaveLlm.disabled = false;
      el.btnSaveUnverifiedLlm.disabled = false;
      el.btnTestSaveLlm.textContent = "Test & Save";
      el.btnTestSaveLlm.removeAttribute("aria-busy");
    }
  }

  /* ------------------------------------------------------------------ */
  /* Save Workflow Modal & New Tab Modal                                */
  /* ------------------------------------------------------------------ */

  function openSaveWorkflowModal() {
    clearFieldError(el.wfName, el.wfNameErr);
    clearFieldError(el.wfGoal, el.wfGoalErr);
    clearFieldError(el.wfStartUrl, el.wfUrlErr);
    el.wfName.value = "";
    el.wfGoal.value = el.taskInput.value.trim() || state.activeTask.goal || state.lastUserGoal || "";
    el.wfStartUrl.value = "";
    el.wfTrustMode.value = "";
    el.saveWorkflowDialog.showModal();
    el.wfName.focus();
  }

  async function submitSaveWorkflow(e) {
    e.preventDefault();
    let firstInvalid = null;

    const name = el.wfName.value.trim().toLowerCase();
    if (!name) {
      setFieldError(el.wfName, el.wfNameErr, "Shortcut name is required.");
      firstInvalid ||= el.wfName;
    } else {
      clearFieldError(el.wfName, el.wfNameErr);
    }

    const goal = el.wfGoal.value.trim();
    if (!goal) {
      setFieldError(el.wfGoal, el.wfGoalErr, "Task goal cannot be empty.");
      firstInvalid ||= el.wfGoal;
    } else {
      clearFieldError(el.wfGoal, el.wfGoalErr);
    }

    const startUrl = el.wfStartUrl.value.trim();
    if (startUrl && !isValidHttpUrl(startUrl)) {
      setFieldError(el.wfStartUrl, el.wfUrlErr, "Start URL must begin with http:// or https://.");
      firstInvalid ||= el.wfStartUrl;
    } else {
      clearFieldError(el.wfStartUrl, el.wfUrlErr);
    }

    if (firstInvalid) {
      firstInvalid.focus();
      return;
    }

    const submitBtn = document.getElementById("btn-submit-save-wf");
    submitBtn.disabled = true;
    try {
      const res = await apiFetch("/api/workflows", {
        method: "POST",
        body: {
          name,
          goal,
          start_url: startUrl,
          trust_mode: el.wfTrustMode.value,
        },
      });
      if (Array.isArray(res?.workflows)) state.workflows = res.workflows;
      renderWorkflows();
      el.saveWorkflowDialog.close();
      showToast(`Saved workflow '${name}'.`, "ok");
    } catch (err) {
      showToast(err.message || "Failed to save workflow.", "error");
    } finally {
      submitBtn.disabled = false;
    }
  }

  async function submitNewTab(e) {
    e.preventDefault();
    const rawUrl = el.newTabUrl.value.trim();
    if (rawUrl && !isValidHttpUrl(rawUrl)) {
      setFieldError(el.newTabUrl, el.newTabErr, "URL must start with http:// or https://.");
      el.newTabUrl.focus();
      return;
    }
    clearFieldError(el.newTabUrl, el.newTabErr);

    const submitBtn = document.getElementById("btn-submit-new-tab");
    submitBtn.disabled = true;
    try {
      const res = await apiFetch("/api/tabs/new", {
        method: "POST",
        body: { url: rawUrl },
      });
      if (res?.browser) state.browser = res.browser;
      if (Array.isArray(res?.tabs)) state.tabs = res.tabs;
      state.activeTabIndex = res?.active_tab_index ?? null;
      renderBrowserAndTabs();
      el.newTabDialog.close();
      showToast("Opened new browser tab.", "ok");
    } catch (err) {
      showToast(err.message || "Could not open new tab.", "error");
    } finally {
      submitBtn.disabled = false;
    }
  }

  /* ------------------------------------------------------------------ */
  /* Composer Auto-Size & IME-Safe Keyboard Handling                    */
  /* ------------------------------------------------------------------ */

  function autoSizeTextarea() {
    el.taskInput.style.height = "auto";
    el.taskInput.style.height = `${Math.min(160, Math.max(52, el.taskInput.scrollHeight))}px`;
  }

  function bindEventListeners() {
    // Responsive panels
    el.btnToggleLeft.addEventListener("click", () => togglePanel("left", el.btnToggleLeft));
    el.btnToggleRight.addEventListener("click", () => togglePanel("right", el.btnToggleRight));
    el.btnCloseLeft.addEventListener("click", closeMobileDrawers);
    el.btnCloseRight.addEventListener("click", closeMobileDrawers);
    el.drawerBackdrop.addEventListener("click", closeMobileDrawers);

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && state.activeDrawer) {
        closeMobileDrawers();
      }
    });
    window.addEventListener("resize", syncPanelLayoutMode);

    // Browser & Tabs
    el.btnBrowserConnect.addEventListener("click", connectBrowser);
    el.btnRefreshTabs.addEventListener("click", refreshTabs);
    el.tabSelect.addEventListener("change", () => selectTab(el.tabSelect.value));
    el.btnNewTab.addEventListener("click", () => {
      clearFieldError(el.newTabUrl, el.newTabErr);
      el.newTabUrl.value = "";
      el.newTabDialog.showModal();
      el.newTabUrl.focus();
    });
    el.btnCloseNewTab.addEventListener("click", () => el.newTabDialog.close());
    el.btnCancelNewTab.addEventListener("click", () => el.newTabDialog.close());
    el.newTabUrl.addEventListener("input", () => clearFieldError(el.newTabUrl, el.newTabErr));
    el.newTabForm.addEventListener("submit", submitNewTab);

    // Trust Mode, Feature Toggles, Speed, Reload
    for (const radio of el.trustRadios) {
      radio.addEventListener("change", () => {
        if (radio.checked) {
          updateSettings({ trust_mode: radio.value }, `Trust mode: ${radio.value}`);
        }
      });
    }
    for (const radio of el.speedRadios) {
      radio.addEventListener("change", () => {
        if (radio.checked) {
          updateSettings({ speed_profile: radio.value }, `Speed profile: ${radio.value}`);
        }
      });
    }
    el.toggleReasoning.addEventListener("change", () => {
      const enabled = el.toggleReasoning.checked;
      document.body.dataset.reasoning = enabled ? "true" : "false";
      updateSettings(
        { reasoning_mode: enabled },
        `Memory reasoning ${enabled ? "enabled" : "disabled"}`
      );
    });
    el.toggleAlternatives.addEventListener("change", () => {
      const enabled = el.toggleAlternatives.checked;
      updateSettings(
        { enable_alternative_strategies: enabled },
        `Blocker alternatives ${enabled ? "enabled" : "disabled"}`
      );
    });
    el.btnReloadEnv.addEventListener("click", async () => {
      el.btnReloadEnv.disabled = true;
      try {
        const res = await apiFetch("/api/settings/reload", { method: "POST" });
        if (res?.settings) state.settings = { ...state.settings, ...res.settings };
        if (res?.llms) state.llms = res.llms;
        renderSettings();
        renderLlmsAndStats();
        showToast("Reloaded .env settings & providers.", "ok");
      } catch (err) {
        showToast(err.message || "Reload failed.", "error");
      } finally {
        el.btnReloadEnv.disabled = false;
      }
    });

    // Workflows
    el.btnSaveWorkflow.addEventListener("click", openSaveWorkflowModal);
    el.btnCloseSaveWf.addEventListener("click", () => el.saveWorkflowDialog.close());
    el.btnCancelSaveWf.addEventListener("click", () => el.saveWorkflowDialog.close());
    el.btnUseActiveUrl.addEventListener("click", () => {
      const urlText = el.activeTabUrl.textContent?.trim() || "";
      if (isValidHttpUrl(urlText)) {
        el.wfStartUrl.value = urlText;
        clearFieldError(el.wfStartUrl, el.wfUrlErr);
      } else {
        showToast("Active tab does not have an http(s) URL.", "error");
      }
    });
    el.wfName.addEventListener("input", () => clearFieldError(el.wfName, el.wfNameErr));
    el.wfGoal.addEventListener("input", () => clearFieldError(el.wfGoal, el.wfGoalErr));
    el.wfStartUrl.addEventListener("input", () => clearFieldError(el.wfStartUrl, el.wfUrlErr));
    el.saveWorkflowForm.addEventListener("submit", submitSaveWorkflow);

    // Destructive confirmation dialog (explicit button handlers — never relies on form method="dialog" returnValue)
    el.btnConfirmKeep.addEventListener("click", () => {
      state.pendingConfirmAction = null;
      if (el.confirmActionDialog.open) {
        el.confirmActionDialog.close("keep");
      }
    });
    el.btnConfirmDanger.addEventListener("click", async () => {
      const fn = state.pendingConfirmAction;
      state.pendingConfirmAction = null;
      if (el.confirmActionDialog.open) {
        el.confirmActionDialog.close("delete");
      }
      if (typeof fn === "function") {
        await fn();
      }
    });
    el.confirmActionDialog.addEventListener("cancel", () => {
      state.pendingConfirmAction = null;
    });

    // New Chat button
    if (el.btnNewChat) {
      el.btnNewChat.addEventListener("click", () => requestNewChat(false));
    }

    // Chat Composer (IME-safe Enter submit)
    el.taskInput.addEventListener("input", autoSizeTextarea);
    el.taskInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        if (event.isComposing || event.keyCode === 229) {
          return;
        }
        event.preventDefault();
        el.composerForm.requestSubmit();
      }
    });
    el.composerForm.addEventListener("submit", (event) => {
      event.preventDefault();
      startTask(el.taskInput.value);
    });
    el.btnContinueResume.addEventListener("click", () => resumeTask(null));
    el.btnStopTask.addEventListener("click", cancelActiveTask);

    for (const starterBtn of document.querySelectorAll(".starter-prompt")) {
      starterBtn.addEventListener("click", () => {
        const prompt = starterBtn.getAttribute("data-prompt") || "";
        if (prompt) startTask(prompt);
      });
    }

    // Active LLM switcher & Add LLM Modal
    el.activeLlmSelect.addEventListener("change", () => switchActiveLlm(el.activeLlmSelect.value));
    el.btnOpenAddLlm.addEventListener("click", openAddLlmModal);
    el.btnCloseAddLlm.addEventListener("click", () => el.addLlmDialog.close());
    el.btnCancelAddLlm.addEventListener("click", () => el.addLlmDialog.close());

    for (const radio of el.llmPresetRadios) {
      radio.addEventListener("change", () => {
        if (radio.checked) applyLlmPreset(radio.value);
      });
    }

    el.llmName.addEventListener("input", () => clearFieldError(el.llmName, el.llmNameErr));
    el.llmBaseUrl.addEventListener("input", () => clearFieldError(el.llmBaseUrl, el.llmBaseUrlErr));
    el.llmModel.addEventListener("input", () => clearFieldError(el.llmModel, el.llmModelErr));
    el.llmApiKey.addEventListener("input", () => clearFieldError(el.llmApiKey, el.llmKeyErr));

    attachBlurValidation(el.llmName, () => {
      if (!el.llmName.value.trim()) setFieldError(el.llmName, el.llmNameErr, "Profile name is required.");
    });
    attachBlurValidation(el.llmBaseUrl, () => {
      const preset = PROVIDER_PRESETS[getSelectedPresetKey()];
      if (preset?.needsBaseUrl && !isValidHttpUrl(el.llmBaseUrl.value.trim())) {
        setFieldError(el.llmBaseUrl, el.llmBaseUrlErr, "Enter a valid http:// or https:// base URL.");
      }
    });
    attachBlurValidation(el.llmModel, () => {
      if (!el.llmModel.value.trim()) setFieldError(el.llmModel, el.llmModelErr, "Model name is required.");
    });
    attachBlurValidation(el.wfName, () => {
      if (!el.wfName.value.trim()) setFieldError(el.wfName, el.wfNameErr, "Shortcut name is required.");
    });
    attachBlurValidation(el.wfGoal, () => {
      if (!el.wfGoal.value.trim()) setFieldError(el.wfGoal, el.wfGoalErr, "Task goal cannot be empty.");
    });
    attachBlurValidation(el.wfStartUrl, () => {
      const v = el.wfStartUrl.value.trim();
      if (v && !isValidHttpUrl(v)) {
        setFieldError(el.wfStartUrl, el.wfUrlErr, "Start URL must begin with http:// or https://.");
      }
    });
    attachBlurValidation(el.newTabUrl, () => {
      const v = el.newTabUrl.value.trim();
      if (v && !isValidHttpUrl(v)) {
        setFieldError(el.newTabUrl, el.newTabErr, "URL must start with http:// or https://.");
      }
    });

    el.tokenDialog.addEventListener("cancel", (e) => {
      if (!state.token) {
        e.preventDefault();
      }
    });

    el.btnToggleKeyVisibility.addEventListener("click", () => {
      const showing = el.llmApiKey.type === "text";
      el.llmApiKey.type = showing ? "password" : "text";
      el.btnToggleKeyVisibility.setAttribute("aria-pressed", String(!showing));
      el.btnToggleKeyVisibility.setAttribute("aria-label", showing ? "Show API key" : "Hide API key");
      el.btnToggleKeyVisibility.textContent = showing ? "Show" : "Hide";
    });

    el.addLlmForm.addEventListener("submit", (e) => {
      e.preventDefault();
      submitAddLlm(false);
    });
    el.btnSaveUnverifiedLlm.addEventListener("click", () => submitAddLlm(true));

    // Google Workspace Connect / Switch / Disconnect
    if (el.googleAccountSelect) {
      el.googleAccountSelect.addEventListener("change", async () => {
        const chosen = el.googleAccountSelect.value;
        if (!chosen) return;
        try {
          const st = await apiFetch("/api/google/use", {
            method: "POST",
            body: { name: chosen },
          });
          state.google = st;
          renderGoogleWorkspace();
          showToast(`Switched Google account to '${chosen}'.`, "ok");
        } catch (err) {
          renderGoogleWorkspace();
          showToast(err.message || "Could not switch Google account.", "error");
        }
      });
    }
    if (el.btnGoogleConnect) {
      el.btnGoogleConnect.addEventListener("click", async () => {
        el.btnGoogleConnect.disabled = true;
        try {
          const st = await apiFetch("/api/google/connect", {
            method: "POST",
            body: { name: "" },
            timeoutMs: 120000,
          });
          state.google = st;
          renderGoogleWorkspace();
          showToast(
            st?.email ? `Connected Google account: ${st.email}` : "Google Workspace connected!",
            "ok"
          );
        } catch (err) {
          showToast(err.message || "Could not connect Google Workspace.", "error", 5000);
        } finally {
          el.btnGoogleConnect.disabled = false;
        }
      });
    }
    if (el.btnGoogleDisconnect) {
      el.btnGoogleDisconnect.addEventListener("click", async () => {
        const activeName = state.google?.active_account || "";
        try {
          const st = await apiFetch("/api/google/disconnect", {
            method: "POST",
            body: { name: activeName },
          });
          state.google = st;
          renderGoogleWorkspace();
          showToast(
            activeName ? `Removed Google account '${activeName}'.` : "Google Workspace disconnected.",
            "ok"
          );
        } catch (err) {
          showToast(err.message || "Could not disconnect Google Workspace.", "error");
        }
      });
    }

    // Session Token Unlock Form
    el.sessionTokenInput.addEventListener("input", () =>
      clearFieldError(el.sessionTokenInput, el.sessionTokenErr)
    );
    el.tokenForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const candidate = el.sessionTokenInput.value.trim();
      if (!candidate) {
        setFieldError(el.sessionTokenInput, el.sessionTokenErr, "Please enter the session token.");
        el.sessionTokenInput.focus();
        return;
      }
      const btn = document.getElementById("btn-unlock-session");
      btn.disabled = true;
      storeToken(candidate);
      try {
        await refreshInitialState();
        el.sessionTokenInput.value = "";
        el.tokenDialog.close();
        connectWebSocket();
        showToast("Session authenticated.", "ok");
      } catch (err) {
        setFieldError(
          el.sessionTokenInput,
          el.sessionTokenErr,
          err.message || "Invalid session token."
        );
        el.sessionTokenInput.focus();
      } finally {
        btn.disabled = false;
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* App Initialization                                                 */
  /* ------------------------------------------------------------------ */

  async function init() {
    installDialogPolyfills();
    initThemeControls();
    restoreSavedPanelWidths();
    initPanelResizers();
    syncPanelLayoutMode();
    bindEventListeners();

    state.token = bootstrapSessionToken();
    if (!state.token) {
      setWsStatus("danger", "Session Locked");
      openTokenModal();
      return;
    }

    try {
      await refreshInitialState();
      connectWebSocket();
    } catch (_) {
      /* If 401, openTokenModal was triggered; otherwise attempt WS connect */
      if (state.token) {
        connectWebSocket();
      }
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
