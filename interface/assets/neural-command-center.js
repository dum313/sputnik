(() => {
  "use strict";

  const state = {
    context: localStorage.getItem("jarvis-active-context") || "personal",
    overview: null,
    analytics: null,
    knowledge: null,
    health: null,
    calendar: null,
    obsidian: null,
    objects: [],
    clients: [],
    docs: [],
    selectedCommand: 0,
    commandQuery: "",
  };
  let paletteReturnFocus = null;
  const paletteInertState = new Map();

  const byId = id => document.getElementById(id);
  const safeText = value => String(value ?? "");
  const clampText = (value, limit = 88) => {
    const text = safeText(value).trim();
    return text.length > limit ? `${text.slice(0, limit - 1).trim()}…` : text;
  };
  const apiCache = new Map();
  const requestJSON = async (url, options = {}) => {
    const {
      ttl = 0,
      force = false,
      timeoutMs = 12000,
      ...fetchOptions
    } = options;
    const method = String(fetchOptions.method || "GET").toUpperCase();
    const cacheable = method === "GET" && ttl > 0;
    const now = Date.now();
    const cached = apiCache.get(url);
    if (cacheable && !force && cached?.data !== undefined && cached.expiresAt > now) {
      return cached.data;
    }
    if (cacheable && !force && cached?.promise) return cached.promise;

    const headers = { ...(fetchOptions.headers || {}) };
    if (typeof fetchOptions.body === "string" && !Object.keys(headers).some(key => key.toLowerCase() === "content-type")) {
      headers["Content-Type"] = "application/json";
    }
    const controller = !fetchOptions.signal && typeof AbortController !== "undefined"
      ? new AbortController()
      : null;
    const timeout = controller && timeoutMs > 0
      ? window.setTimeout(() => controller.abort(), timeoutMs)
      : null;
    const promise = fetch(url, {
      cache: "no-store",
      ...fetchOptions,
      headers,
      ...(controller ? { signal: controller.signal } : {}),
    }).then(async response => {
      let data;
      try {
        data = await response.json();
      } catch (_error) {
        throw new Error(`${url}: сервер вернул не JSON (${response.status})`);
      }
      // /api/health intentionally returns a useful diagnostic payload with 503.
      if (!response.ok && !url.startsWith("/api/health")) {
        const error = new Error(data?.error || `${url}: ${response.status}`);
        error.status = response.status;
        error.data = data;
        throw error;
      }
      if (cacheable) apiCache.set(url, { data, expiresAt: Date.now() + ttl });
      return data;
    }).catch(error => {
      if (cacheable && apiCache.get(url)?.promise === promise) apiCache.delete(url);
      if (error?.name === "AbortError") throw new Error(`${url}: превышено время ожидания`);
      throw error;
    }).finally(() => {
      if (timeout) window.clearTimeout(timeout);
    });
    if (cacheable) apiCache.set(url, { promise, expiresAt: 0 });
    return promise;
  };
  const readJSON = url => requestJSON(url, { ttl: 12000 });

  window.JarvisAPI = {
    requestJSON,
    get(url, options = {}) {
      return requestJSON(url, { ttl: 15000, ...options, method: "GET" });
    },
    invalidate(prefix = "") {
      for (const key of apiCache.keys()) {
        if (!prefix || key.startsWith(prefix)) apiCache.delete(key);
      }
    },
  };
  const runPanel = (panel, options) => {
    if (typeof PANELS !== "undefined" && PANELS[panel]) {
      rememberCommand(commands.find(item => item.panel === panel)?.id || panel);
      if (!window.ProductivityShell?.openLegacy?.(panel, options)) PANELS[panel](options);
    }
  };

  const componentLabels = {
    ready: "ГОТОВ",
    installed: "УСТАНОВЛЕНА",
    starting: "ЗАПУСК",
    loading: "ЗАГРУЗКА",
    installing: "УСТАНОВКА",
    partial: "ЧАСТИЧНО",
    setup: "НАСТРОИТЬ",
    missing: "НЕ НАСТРОЕН",
    disabled: "ВЫКЛ",
    error: "ОШИБКА",
    unknown: "ПРОВЕРКА",
  };

  const contexts = {
    personal: {
      label: "Личный",
      title: "Твой день",
      subtitle: "Фокус, дела и личная память в одном месте.",
      quick: [
        ["today", "01", "Сегодня", "план и фокус"],
        ["calendar", "02", "Календарь", "встречи"],
        ["diary", "03", "Дневник", "голос и память"],
        ["fin", "04", "Бюджет", "деньги"],
      ],
    },
    work: {
      label: "Работа",
      title: "Рабочий ритм",
      subtitle: "Задачи, файлы и инструменты без лишних окон.",
      quick: [
        ["today", "01", "Фокус", "задачи дня"],
        ["files", "02", "Файлы", "документы"],
        ["skills", "03", "Навыки", "возможности"],
        ["mem", "04", "Память", "поиск знаний"],
      ],
    },
    estate: {
      label: "Недвижимость",
      title: "Работа с клиентами",
      subtitle: "CRM остаётся важным контекстом, но не захватывает весь Джарвис.",
      quick: [
        ["touch", "01", "Первое касание", "черновики и отправка"],
        ["cli", "02", "Клиенты", "CRM"],
        ["obj", "03", "Объекты", "база ЖК"],
        ["stats", "04", "Аналитика", "воронка"],
      ],
    },
  };

  const commands = [
    { id: "navigate-today", kind: "section", icon: "С", label: "Сегодня", note: "Следующее действие и план дня", tags: "главная today now" },
    { id: "navigate-inbox", kind: "section", icon: "В", label: "Входящие", note: "Общие записи телефона и Mac", tags: "входящие разобрать inbox" },
    { id: "navigate-decisions", kind: "section", icon: "Р", label: "Решения", note: "Подтверждения и заблокированные процессы", tags: "решения held подтверждения" },
    { id: "navigate-clients", kind: "section", icon: "К", label: "Клиенты", note: "Этапы и следующие шаги", tags: "crm клиенты лиды" },
    { id: "navigate-tasks", kind: "section", icon: "З", label: "Задачи", note: "Активные, срочные и выполненные сегодня", tags: "задачи сроки completed" },
    { id: "navigate-finance", kind: "section", icon: "Ф", label: "Финансы", note: "Доходы, расходы и цели", tags: "бюджет деньги" },
    { id: "navigate-memory", kind: "section", icon: "П", label: "Память", note: "Поиск, важное, решения и Knowledge Map", tags: "obsidian знания граф" },
    { id: "navigate-diary", kind: "section", icon: "Д", label: "Дневник", note: "Голосовые и текстовые записи", tags: "дневник голос заметки" },
    { id: "add-task", kind: "action", icon: "+", label: "Добавить задачу", note: "Быстрый ввод на экране «Сегодня»", tags: "создать новая задача" },
    { id: "add-finance", kind: "action", icon: "+", label: "Добавить операцию", note: "Открыть форму дохода или расхода", tags: "транзакция финансы расход доход" },
    { id: "create-goal", kind: "action", icon: "+", label: "Создать цель", note: "Открыть форму новой цели", tags: "цель прогресс" },
    { id: "open-decisions", kind: "action", icon: "Р", label: "Открыть очередь решений", note: "Только просмотр до явного подтверждения", tags: "решения действия" },
    { id: "search-clients", kind: "action", icon: "К", label: "Найти клиента", note: "Поиск по локальной CRM", tags: "поиск клиент" },
    { id: "search-tasks", kind: "action", icon: "З", label: "Найти задачу", note: "Поиск по плану", tags: "поиск задача" },
    { id: "ask-jarvis", kind: "action", icon: "AI", label: "Спросить Джарвиса", note: "Открыть рабочий диалог", tags: "чат вопрос агент" },
    { id: "open-settings", kind: "action", icon: "Н", label: "Открыть настройки", note: "Уведомления и безопасные границы", tags: "настройки" },
    { id: "navigate-health", kind: "section", icon: "Зд", label: "Здоровье", note: "Состояние локальных компонентов", tags: "система health" },
    { id: "navigate-personality", kind: "section", icon: "Х", label: "Характер", note: "Режим общения Джарвиса", tags: "personality тон" },
    { id: "navigate-skills", kind: "section", icon: "Н", label: "Навыки", note: "Подключённые возможности", tags: "skills инструменты" },
    { id: "navigate-settings", kind: "section", icon: "Нс", label: "Настройки", note: "Параметры рабочего пространства", tags: "settings" },
    { id: "next-meeting", panel: "meeting", kind: "action", icon: "В", label: "Подготовь меня к следующей встрече", note: "Договорённости и документы проекта", tags: "подготовка встреча созвон" },
    { id: "legacy-pledges", panel: "pledges", kind: "action", icon: "О", label: "Что я обещал", note: "Мои обещания и чего жду от других", tags: "обещания договорённости жду от других" },
    { id: "legacy-calendar", panel: "calendar", kind: "tool", icon: "Кл", label: "Google Calendar", note: "События и подключение", tags: "календарь встречи" },
    { id: "legacy-actions", panel: "actions", kind: "tool", icon: "П", label: "Центр подтверждений", note: "Безопасные действия, ожидающие решения", tags: "подтверждение" },
    { panel: "touch", icon: "ПК", label: "Первое касание", note: "Черновик, проверка и отправка", tags: "telegram whatsapp новостройки", id: "legacy-touch", kind: "tool" },
    { id: "legacy-objects", panel: "obj", kind: "tool", icon: "О", label: "Объекты", note: "База жилых комплексов", tags: "жк недвижимость" },
    { id: "legacy-calc", panel: "calc", kind: "tool", icon: "Рс", label: "Расчёты", note: "Ипотека и доходность", tags: "калькулятор" },
    { id: "legacy-stats", panel: "stats", kind: "tool", icon: "А", label: "Аналитика", note: "Воронка и качество данных", tags: "цифры crm" },
    { id: "legacy-deal", panel: "deal", kind: "tool", icon: "С", label: "Чек-лист сделки", note: "Этапы безопасной сделки", tags: "недвижимость" },
    { id: "legacy-conversations", panel: "conv", kind: "tool", icon: "Рз", label: "Разговоры", note: "Расшифровки и заметки", tags: "аудио транскрипт" },
    { id: "legacy-files", panel: "files", kind: "tool", icon: "Фл", label: "Файлы проекта", note: "Файлы приложения и настройки", tags: "документы" },
    { id: "legacy-log", panel: "log", kind: "tool", icon: "Ж", label: "Журнал ошибок", note: "Локальная диагностика", tags: "лог ошибки" },
    { id: "legacy-selfcode", panel: "selfcode", kind: "tool", icon: "Др", label: "Доработки", note: "Предложения изменений кода", tags: "код патч" },
    { id: "legacy-chat", panel: "chat", kind: "tool", icon: "AI", label: "Диалог", note: "Рабочая область чата", tags: "чат" },
  ];

  function commandById(id) {
    return commands.find(item => item.id === id);
  }

  function recentPanels() {
    try {
      const data = JSON.parse(localStorage.getItem("jarvis-command-recents") || "[]");
      return Array.isArray(data) ? data.filter(Boolean).slice(0, 5) : [];
    } catch (_error) {
      return [];
    }
  }

  function rememberCommand(id) {
    const next = [id, ...recentPanels().filter(value => value !== id)].slice(0, 5);
    localStorage.setItem("jarvis-command-recents", JSON.stringify(next));
  }

  function componentMap() {
    return new Map((state.health?.components || []).map(item => [item.id, item]));
  }

  function normalizeComponent(id) {
    const map = componentMap();
    if (id === "calendar") {
      if (!state.calendar) return map.get(id) || { id, state: "unknown", detail: "Проверяю Google Calendar" };
      if (state.calendar.error) return { id, state: "error", detail: state.calendar.detail || "Нет ответа Google Calendar" };
      return {
        id,
        state: state.calendar?.connected
          ? "ready"
          : state.calendar?.available === false
            ? "missing"
            : "setup",
        detail: state.calendar?.detail || map.get(id)?.detail || "Проверяю Google Calendar",
      };
    }
    if (id === "obsidian") {
      if (!state.obsidian) return map.get(id) || { id, state: "unknown", detail: "Проверяю Obsidian" };
      if (state.obsidian.error) return { id, state: "error", detail: state.obsidian.detail || "Нет ответа Obsidian" };
      return {
        id,
        state: state.obsidian.state || (state.obsidian.connected ? "ready" : "setup"),
        detail: state.obsidian?.detail || map.get(id)?.detail || "Проверяю Obsidian",
      };
    }
    return map.get(id) || { id, state: "unknown", detail: "Проверяю" };
  }

  function compactState(item) {
    if (!item) return componentLabels.unknown;
    if (item.id === "model" && item.state === "ready") {
      const raw = state.health?.model?.state;
      if (raw === "installed") return "ПО ЗАПРОСУ";
      if (raw === "ready") return "В ПАМЯТИ";
    }
    return componentLabels[item.state] || componentLabels.unknown;
  }

  function applyComponentState(id) {
    const item = normalizeComponent(id);
    document.querySelectorAll(`[data-system-id="${id}"]`).forEach(node => {
      node.dataset.state = item.state || "unknown";
      node.title = item.detail || "";
      const copy = node.querySelector("[data-state-copy]");
      if (copy) copy.textContent = compactState(item);
    });
  }

  function renderSystemTruth() {
    ["server", "model", "obsidian", "calendar", "whisper", "memory"].forEach(applyComponentState);
    const overall = state.health?.overall || "unknown";
    const word = byId("health-word");
    if (word) word.textContent = componentLabels[overall] || (overall === "degraded" ? "РАБОТАЕТ" : "ПРОВЕРКА");
    const live = document.querySelector(".toplabels .live-dot");
    if (live) live.dataset.state = overall;
    const coreState = byId("core-state");
    if (coreState) {
      coreState.textContent = overall === "error" ? "ЯДРО ТРЕБУЕТ ВНИМАНИЯ" : "НЕЙРОННАЯ КАРТА СИСТЕМЫ";
    }
    const rail = byId("rail-system-state");
    if (rail) {
      rail.textContent = state.health?.summary || "Проверяю компоненты";
    }
    const railCard = document.querySelector(".rail-system");
    if (railCard) railCard.dataset.state = overall;
  }

  function metric(label, value, alert = false) {
    return `<div class="metric-card${alert ? " is-alert" : ""}"><span>${safeText(label)}</span><b>${safeText(value)}</b></div>`;
  }

  function renderPersonalMetrics() {
    const summary = state.overview?.summary || {};
    return [
      metric("Активные задачи", summary.active ?? "—"),
      metric("Просрочено", summary.overdue ?? "—", Number(summary.overdue) > 0),
      metric("На сегодня", summary.today ?? "—"),
      metric("Выполнено сегодня", summary.completed_today ?? "—"),
    ].join("");
  }

  function renderWorkMetrics() {
    const stats = state.knowledge?.stats || {};
    return [
      metric("Открытые задачи", state.overview?.summary?.active ?? state.analytics?.tasks?.open ?? "—"),
      metric("Завершено сегодня", state.overview?.summary?.completed_today ?? "—"),
      metric("Фактов в памяти", stats.nodes ?? "—"),
      metric("Связей знаний", stats.edges ?? "—"),
    ].join("");
  }

  function renderEstateMetrics() {
    const data = state.analytics || {};
    return [
      metric("Клиенты в работе", data.active ?? "—"),
      metric("Успешно закрыто", data.closed_won ?? "—"),
      metric("Объекты", state.objects.length),
      metric("Открытые задачи", data.tasks?.open ?? "—"),
    ].join("");
  }

  function renderPriorities() {
    const target = byId("directives");
    if (!target) return;
    const timeline = state.overview?.timeline || [];
    const limit = window.innerHeight < 820 ? 2 : 4;
    const active = timeline.filter(item => !item.done).slice(0, limit);
    if (!active.length) {
      target.innerHTML = '<div class="hint">На сегодня активных задач нет.</div>';
      return;
    }
    target.innerHTML = active.map(item => {
      const overdue = item.bucket === "overdue";
      const due = item.due_label || item.due || (item.bucket === "undated" ? "без срока" : "");
      return `<div class="priority-item${overdue ? " is-overdue" : ""}"><i></i><div><b>${escapeMarkup(clampText(item.text || item.title || "Задача", 70))}</b><small>${escapeMarkup(due || (overdue ? "просрочено" : "сегодня"))}</small></div></div>`;
    }).join("");
  }

  function escapeMarkup(value) {
    return safeText(value).replace(/[&<>"']/g, char => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    })[char]);
  }

  function renderFocus() {
    const focus = state.overview?.focus;
    const title = byId("focus-title");
    const meta = byId("focus-meta");
    const badge = byId("focus-state");
    if (!title || !meta || !badge) return;

    if (state.context === "estate") {
      const quality = state.analytics?.data_quality || {};
      const missing = Number(quality.missing_nextcall || 0);
      badge.textContent = missing ? "Качество CRM" : "Контекст готов";
      title.textContent = missing
        ? `${missing} карточек без следующего контакта`
        : `${state.analytics?.active ?? "—"} клиентов сейчас в работе`;
      meta.textContent = missing
        ? "Открой аналитику и назначь следующий понятный шаг."
        : "Воронка собрана из локальных данных без выдумок.";
      return;
    }

    if (focus) {
      badge.textContent = focus.bucket === "overdue" ? "Просроченный фокус" : "Главный фокус";
      title.textContent = clampText(focus.text || focus.title || "Задача дня", 92);
      meta.textContent = focus.due_label || focus.due || "Открой план дня, чтобы завершить или перенести.";
    } else {
      badge.textContent = "Свободный фокус";
      title.textContent = "Главная задача ещё не назначена";
      meta.textContent = "Скажи Джарвису, чего хочешь добиться сегодня.";
    }
  }

  function renderContext() {
    const config = contexts[state.context] || contexts.personal;
    const title = byId("rail-title");
    const subtitle = byId("rail-subtitle");
    if (title) title.textContent = config.title;
    if (subtitle) subtitle.textContent = config.subtitle;
    document.querySelectorAll("[data-context]").forEach(button => {
      const selected = button.dataset.context === state.context;
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
    });

    const metrics = byId("vitals");
    if (metrics) {
      metrics.innerHTML = state.context === "estate"
        ? renderEstateMetrics()
        : state.context === "work"
          ? renderWorkMetrics()
          : renderPersonalMetrics();
    }

    const quick = byId("context-actions");
    if (quick) {
      quick.innerHTML = config.quick.map(([panel, icon, label, note]) =>
        `<button type="button" data-context-panel="${panel}"><b>${icon} ${label}</b><small>${note}</small></button>`
      ).join("");
      quick.querySelectorAll("[data-context-panel]").forEach(button => {
        button.addEventListener("click", () => runPanel(button.dataset.contextPanel));
      });
    }
    renderFocus();
  }

  function renderCoreStats() {
    const stats = state.knowledge?.stats || {};
    const number = byId("core-num");
    if (number) number.textContent = stats.nodes ?? "—";
    const copy = byId("core-stat-label");
    if (copy) copy.textContent = "ФАКТОВ В ПАМЯТИ";
    const memoryNode = document.querySelector('.orbit-node[data-system-id="memory"] [data-state-copy]');
    if (memoryNode) memoryNode.textContent = stats.edges != null ? `${stats.edges} СВЯЗЕЙ` : "ГОТОВА";
  }

  function renderDashboard() {
    const greeting = byId("rail-kicker");
    if (greeting) greeting.textContent = `${state.overview?.greeting || "ДЖАРВИС"} · ${contexts[state.context]?.label || ""}`.toUpperCase();
    renderContext();
    renderPriorities();
    renderCoreStats();
    renderSystemTruth();
  }

  async function refreshDashboard() {
    const requests = [
      ["overview", "/api/day/overview"],
      ["analytics", "/api/analytics"],
      ["health", "/api/health"],
    ];
    const results = await Promise.allSettled(requests.map(([, url]) => readJSON(url)));
    results.forEach((result, index) => {
      const key = requests[index][0];
      if (result.status === "fulfilled") {
        state[key] = result.value;
        if (key === "health") {
          state.obsidian = result.value.obsidian || null;
          state.calendar = null;
        }
      } else if (key === "health") {
        state.health = {
          overall: "error",
          summary: "Нет связи с локальным сервером.",
          components: [
            { id: "server", state: "error", detail: "127.0.0.1:5050 не отвечает" },
          ],
        };
        state.obsidian = { error: true, detail: "Статус недоступен" };
        state.calendar = { error: true, detail: "Статус недоступен" };
      } else {
        state[key] = null;
      }
    });
    renderDashboard();
  }

  function refreshFromLocal(payload = {}) {
    if (Array.isArray(payload.objects)) state.objects = payload.objects;
    if (Array.isArray(payload.clients)) state.clients = payload.clients;
    if (document.querySelector(".hud")) renderDashboard();
  }

  function setContext(next) {
    if (!contexts[next]) return;
    state.context = next;
    localStorage.setItem("jarvis-active-context", next);
    renderContext();
  }

  function bindContextSwitch() {
    const tabs = Array.from(document.querySelectorAll("[data-context]"));
    tabs.forEach((button, index) => {
      button.addEventListener("click", () => setContext(button.dataset.context));
      button.addEventListener("keydown", event => {
        let nextIndex = null;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") nextIndex = (index + 1) % tabs.length;
        if (event.key === "ArrowLeft" || event.key === "ArrowUp") nextIndex = (index - 1 + tabs.length) % tabs.length;
        if (event.key === "Home") nextIndex = 0;
        if (event.key === "End") nextIndex = tabs.length - 1;
        if (nextIndex === null) return;
        event.preventDefault();
        const next = tabs[nextIndex];
        setContext(next.dataset.context);
        next.focus();
      });
    });
  }

  function paletteItems(query) {
    const normalized = safeText(query).trim().toLocaleLowerCase("ru");
    if (!normalized) {
      const recent = recentPanels().map(commandById).filter(Boolean);
      const fallback = commands.filter(item => !recent.some(old => old.id === item.id));
      return [...recent, ...fallback].slice(0, 10);
    }
    const matchedCommands = commands.filter(item =>
      `${item.label} ${item.note} ${item.tags}`.toLocaleLowerCase("ru").includes(normalized)
    );
    const entities = window.ProductivityShell?.searchEntities?.(normalized) || [];
    return [...matchedCommands, ...entities].slice(0, 14);
  }

  function activatePaletteItem(item) {
    if (!item) return;
    const returnFocus = paletteReturnFocus;
    closePalette({ restoreFocus: false });
    if (returnFocus && document.contains(returnFocus) && !returnFocus.closest("[inert]")) {
      try { returnFocus.focus({ preventScroll: true }); } catch (_error) { returnFocus.focus(); }
    }
    if (item.kind === "memory-search") {
      openMemorySearch(item.query, returnFocus);
      return;
    }
    if (window.ProductivityShell?.runCommand?.(item.id, { entity: item.entity, returnFocus })) return;
    if (item.panel) runPanel(item.panel);
  }

  function renderPalette() {
    const list = byId("palette-list");
    if (!list) return;
    const items = paletteItems(state.commandQuery);
    const memorySearch = state.commandQuery.trim();
    const rawResults = memorySearch
      ? [...items, { id: "memory-search", kind: "memory-search", icon: "П", label: `Искать «${clampText(memorySearch, 40)}» в памяти`, note: "Записи памяти, граф знаний и документы выбранной папки", query: memorySearch }]
      : items;
    const kindOrder = { section: 0, action: 1, client: 2, task: 2, tool: 3, "memory-search": 4 };
    const normalized = memorySearch.toLocaleLowerCase("ru");
    const rank = item => normalized && item.label.toLocaleLowerCase("ru") === normalized ? -1 : kindOrder[item.kind] ?? 9;
    state.paletteResults = rawResults.sort((a, b) => rank(a) - rank(b));
    state.selectedCommand = Math.max(0, Math.min(state.selectedCommand, Math.max(0, state.paletteResults.length - 1)));
    const groupLabels = { section: "Разделы", action: "Действия", client: "Найдено", task: "Найдено", "memory-search": "Память", tool: "Дополнительные инструменты" };
    let previousGroup = "";
    const rows = state.paletteResults.map((item, index) => {
      const group = item.kind === "client" || item.kind === "task" ? "entity" : item.kind;
      const heading = group !== previousGroup ? `<div class="palette-group" role="presentation">${escapeMarkup(groupLabels[item.kind] || "Прочее")}</div>` : "";
      previousGroup = group;
      return `${heading}<button type="button" role="option" tabindex="-1" class="palette-item" id="palette-option-${index}" data-command-index="${index}" aria-selected="${index === state.selectedCommand}">
        <span class="palette-icon">${escapeMarkup(item.icon || (item.kind === "client" ? "К" : item.kind === "task" ? "З" : "·"))}</span>
        <span><b>${escapeMarkup(item.label)}</b><small>${escapeMarkup(item.note)}</small></span>
        <kbd>↵</kbd>
      </button>`;
    });
    list.innerHTML = rows.join("") || '<div class="palette-empty">Ничего не найдено. Попробуй другое слово.</div>';
    const status = document.querySelector("#command-palette .palette-label");
    if (status) {
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      status.textContent = `${state.paletteResults.length} результатов · Enter — открыть`;
    }
    list.querySelectorAll("[data-command-index]").forEach(button => {
      button.addEventListener("click", () => activatePaletteItem(state.paletteResults[Number(button.dataset.commandIndex)]));
    });
    syncPaletteSelection();
  }

  function setPaletteBackgroundInert(inert) {
    const targets = [
      document.querySelector(".hud"),
      byId("productivity-shell"),
      byId("overlay"),
      byId("chat-workspace"),
      document.querySelector(".mobile-dock"),
    ].filter(Boolean);
    targets.forEach(target => {
      if (inert) {
        if (!paletteInertState.has(target)) paletteInertState.set(target, target.inert);
        target.inert = true;
      } else if (paletteInertState.has(target)) {
        target.inert = paletteInertState.get(target);
      }
    });
    if (!inert) paletteInertState.clear();
  }

  function syncPaletteSelection() {
    const rows = [...document.querySelectorAll("#palette-list .palette-item")];
    rows.forEach((row, index) => row.setAttribute("aria-selected", String(index === state.selectedCommand)));
    const input = byId("palette-query");
    const active = rows[state.selectedCommand];
    if (input && active) input.setAttribute("aria-activedescendant", active.id);
    else if (input) input.removeAttribute("aria-activedescendant");
  }

  function openPalette() {
    const palette = byId("command-palette");
    if (!palette) return;
    paletteReturnFocus = document.activeElement;
    setPaletteBackgroundInert(true);
    palette.hidden = false;
    palette.setAttribute("aria-hidden", "false");
    state.commandQuery = "";
    state.selectedCommand = 0;
    const input = byId("palette-query");
    if (input) {
      input.value = "";
      input.setAttribute("aria-expanded", "true");
      requestAnimationFrame(() => input.focus());
    }
    renderPalette();
    window.ProductivityShell?.prepareCommandSearch?.().then(renderPalette).catch(() => {});
  }

  function closePalette({ restoreFocus = true } = {}) {
    const palette = byId("command-palette");
    if (!palette) return;
    palette.hidden = true;
    palette.setAttribute("aria-hidden", "true");
    byId("palette-query")?.setAttribute("aria-expanded", "false");
    setPaletteBackgroundInert(false);
    const target = paletteReturnFocus;
    paletteReturnFocus = null;
    if (restoreFocus) {
      const previous = target && target !== document.body && target.isConnected && !target.closest("[inert]");
      (previous ? target : byId("pf-command-trigger"))?.focus();
    }
  }

  function openMemorySearch(query, returnFocus = null) {
    if (window.ProductivityShell?.runCommand?.("navigate-memory", { query, returnFocus })) return;
    runPanel("mem");
  }

  function paletteMove(delta) {
    const rows = [...document.querySelectorAll("#palette-list .palette-item")];
    if (!rows.length) return;
    state.selectedCommand = (state.selectedCommand + delta + rows.length) % rows.length;
    syncPaletteSelection();
    rows[state.selectedCommand].scrollIntoView({ block: "nearest" });
  }

  function paletteActivate() {
    const rows = [...document.querySelectorAll("#palette-list .palette-item")];
    rows[state.selectedCommand]?.click();
  }

  function bindPalette() {
    byId("palette-open")?.addEventListener("click", openPalette);
    byId("pf-command-trigger")?.addEventListener("click", openPalette);
    byId("palette-close")?.addEventListener("click", closePalette);
    byId("command-palette")?.addEventListener("click", event => {
      if (event.target === byId("command-palette")) closePalette();
    });
    byId("palette-query")?.addEventListener("input", event => {
      state.commandQuery = event.target.value;
      state.selectedCommand = 0;
      renderPalette();
    });
    byId("palette-query")?.addEventListener("keydown", event => {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        paletteMove(1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        paletteMove(-1);
      } else if (event.key === "Enter") {
        event.preventDefault();
        paletteActivate();
      } else if (event.key === "Home") {
        event.preventDefault();
        state.selectedCommand = 0;
        syncPaletteSelection();
      } else if (event.key === "End") {
        event.preventDefault();
        const rows = [...document.querySelectorAll("#palette-list .palette-item")];
        state.selectedCommand = Math.max(0, rows.length - 1);
        syncPaletteSelection();
      }
    });
    document.addEventListener("keydown", event => {
      const palette = byId("command-palette");
      const open = palette && !palette.hidden;
      if ((event.metaKey || event.ctrlKey) && (event.code === "KeyK" || event.key.toLocaleLowerCase() === "k")) {
        event.preventDefault();
        open ? closePalette() : openPalette();
        return;
      }
      if (event.key === "Escape" && open) {
        event.preventDefault();
        event.stopImmediatePropagation();
        closePalette();
        return;
      }
      if (event.key === "Tab" && open) {
        const focusable = [...palette.querySelectorAll("button:not([disabled]):not([tabindex='-1']),input:not([disabled]):not([tabindex='-1'])")]
          .filter(node => node.offsetParent !== null && node.getAttribute("aria-hidden") !== "true");
        if (!focusable.length) {
          event.preventDefault();
          return;
        }
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
        return;
      }
      const active = document.activeElement;
      const typing = active && /INPUT|TEXTAREA|SELECT/.test(active.tagName);
      if (!typing && event.key === "/") {
        event.preventDefault();
        openPalette();
      }
    }, true);
  }

  function bindSystemNodes() {
    document.querySelectorAll("[data-status-panel]").forEach(button => {
      button.addEventListener("click", () => {
        const systemId = button.dataset.systemId;
        const target = ["obsidian", "calendar", "memory"].includes(systemId) ? "pamyat" : "orkestrator";
        if (typeof fire === "function") fire(target);
        if (typeof addPulse === "function") {
          addPulse(target === "pamyat" ? "pamyat" : "orkestrator", target === "pamyat" ? "orkestrator" : "pamyat", 0x70d6ff);
        }
        runPanel(button.dataset.statusPanel);
      });
    });
  }

  function bindPrimaryNavigation() {
    byId("new-task")?.addEventListener("click", () => runPanel("chat"));
    byId("focus-open")?.addEventListener("click", () => {
      runPanel(state.context === "estate" ? "stats" : "today");
    });
    byId("rail-system-open")?.addEventListener("click", () => runPanel("system"));
  }

  function bindPanelRecents() {
    document.addEventListener("click", event => {
      const trigger = event.target.closest("[data-panel]");
      if (trigger?.dataset.panel) {
        rememberCommand(commands.find(item => item.panel === trigger.dataset.panel)?.id || trigger.dataset.panel);
      }
    }, true);
  }

  function bindMobileDock() {
    document.querySelectorAll("[data-mobile-panel]").forEach(button => {
      button.addEventListener("click", () => runPanel(button.dataset.mobilePanel));
    });
  }

  function bindKnowledgeStats() {
    if (window.JarvisKnowledgeStats) {
      state.knowledge = { stats: window.JarvisKnowledgeStats };
    }
    window.addEventListener("jarvis:knowledge-stats", event => {
      state.knowledge = { stats: event.detail || {} };
      renderCoreStats();
      if (state.context === "work") renderContext();
    });
  }

  function observeChatWorkspace() {
    const chat = byId("chat-workspace");
    if (!chat) return;
    const sync = () => document.body.classList.toggle("workspace-chat", chat.classList.contains("open"));
    new MutationObserver(sync).observe(chat, { attributes: true, attributeFilter: ["class"] });
    sync();
  }

  function init() {
    document.body.classList.add("ncc-ready");
    if (!contexts[state.context]) state.context = "personal";
    bindPalette();
    bindPanelRecents();
    bindKnowledgeStats();
    observeChatWorkspace();
    // Legacy dashboard is initialised only when its actual HUD exists.  The
    // owner workspace intentionally mounts no hidden HUD and therefore starts
    // no legacy analytics/health polling in the background.
    if (document.querySelector(".hud")) {
      bindContextSwitch();
      bindSystemNodes();
      bindPrimaryNavigation();
      bindMobileDock();
      renderContext();
      refreshDashboard();
      window.setInterval(() => {
        if (!document.hidden) refreshDashboard();
      }, 30000);
    }
  }

  window.NeuralCommandCenter = {
    refresh: refreshDashboard,
    refreshFromLocal,
    openPalette,
    setContext,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();

/* ======================================================================
   JarvisDialog — Phase 5 replacement for native alert()/confirm().
   Native dialogs block the whole tab, can't be styled, and don't fit a
   single-file HUD design (index.html previously used ~42 raw alert()/
   confirm() calls across the diary/finance/health/skills panels).
   Public API (all on window.JarvisDialog):
     .confirm({title, message, confirmText, cancelText}) -> Promise<boolean>
     .warn   ({title, message, confirmText, cancelText}) -> Promise<boolean>  (danger-styled)
     .success(message, {title} = {})  -> void  (auto-dismiss toast)
     .error  (message, {title} = {})  -> void  (auto-dismiss toast, longer)
   confirm()/warn() resolve false on Cancel, Escape, or backdrop click —
   never throw, so call sites can safely `if (!(await JarvisDialog.warn(...))) return;`
   ====================================================================== */
window.JarvisDialog = (() => {
  "use strict";

  let modalState = null; // {backdrop, resolve, previouslyFocused}
  let modalSequence = 0;
  const modalInertState = new Map();

  function setModalBackgroundInert(inert) {
    const targets = [
      document.querySelector(".hud"),
      document.getElementById("productivity-shell"),
      document.getElementById("overlay"),
      document.getElementById("command-palette"),
      document.getElementById("chat-workspace"),
      document.querySelector(".mobile-dock"),
    ].filter(Boolean);
    targets.forEach(target => {
      if (inert) {
        if (!modalInertState.has(target)) {
          modalInertState.set(target, target.hasAttribute("inert"));
        }
        target.setAttribute("inert", "");
      } else if (modalInertState.has(target)) {
        if (modalInertState.get(target)) target.setAttribute("inert", "");
        else target.removeAttribute("inert");
      }
    });
    if (!inert) modalInertState.clear();
  }

  function closeModal(result) {
    if (!modalState) return;
    const { backdrop, resolve, previouslyFocused } = modalState;
    modalState = null;
    backdrop.classList.remove("is-open");
    document.removeEventListener("keydown", onModalKeydown, true);
    window.setTimeout(() => backdrop.remove(), 160);
    setModalBackgroundInert(false);
    if (previouslyFocused && typeof previouslyFocused.focus === "function") {
      previouslyFocused.focus();
    }
    resolve(result);
  }

  function onModalKeydown(event) {
    if (!modalState) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
      closeModal(false);
      return;
    }
    if (event.key === "Tab") {
      const focusables = modalState.backdrop.querySelectorAll(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
      );
      if (!focusables.length) return;
      const list = Array.prototype.slice.call(focusables);
      const first = list[0];
      const last = list[list.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  }

  function openModal({ title, message, confirmText, cancelText, danger, iconGlyph }) {
    return new Promise(resolve => {
      if (modalState) closeModal(false); // одно модальное окно за раз
      const previouslyFocused = document.activeElement;
      const titleId = `jc-modal-title-${++modalSequence}`;
      const backdrop = document.createElement("div");
      backdrop.className = "jc-modal-backdrop";
      backdrop.setAttribute("role", "presentation");
      backdrop.innerHTML = `
        <div class="jc-modal${danger ? " is-danger" : ""}" role="alertdialog" aria-modal="true" aria-labelledby="${titleId}">
          <div class="jc-modal-icon">${iconGlyph || (danger ? "⚠️" : "❓")}</div>
          <h3 class="jc-modal-title" id="${titleId}"></h3>
          <p class="jc-modal-body"></p>
          <div class="jc-modal-actions">
            <button type="button" class="jc-btn" data-role="cancel"></button>
            <button type="button" class="jc-btn ${danger ? "jc-btn-danger" : "jc-btn-primary"}" data-role="confirm"></button>
          </div>
        </div>`;
      backdrop.querySelector(".jc-modal-title").textContent = title || (danger ? "Подтверди действие" : "Подтверждение");
      backdrop.querySelector(".jc-modal-body").textContent = message || "";
      backdrop.querySelector('[data-role="cancel"]').textContent = cancelText || "Отмена";
      backdrop.querySelector('[data-role="confirm"]').textContent = confirmText || "Подтвердить";
      backdrop.addEventListener("click", event => {
        if (event.target === backdrop) closeModal(false);
      });
      backdrop.querySelector('[data-role="cancel"]').addEventListener("click", () => closeModal(false));
      backdrop.querySelector('[data-role="confirm"]').addEventListener("click", () => closeModal(true));
      setModalBackgroundInert(true);
      document.body.appendChild(backdrop);
      modalState = { backdrop, resolve, previouslyFocused };
      document.addEventListener("keydown", onModalKeydown, true);
      requestAnimationFrame(() => {
        backdrop.classList.add("is-open");
        backdrop.querySelector('[data-role="cancel"]').focus();
      });
    });
  }

  function toastRoot() {
    let root = document.getElementById("jc-toast-root");
    if (!root) {
      root = document.createElement("div");
      root.id = "jc-toast-root";
      root.className = "jc-toast-stack";
      root.setAttribute("aria-live", "polite");
      document.body.appendChild(root);
    }
    return root;
  }

  function toast(message, { title, kind = "info", duration = 4000 } = {}) {
    const root = toastRoot();
    const el = document.createElement("div");
    const cls = kind === "success" ? "jc-toast-success" : kind === "error" ? "jc-toast-error" : "";
    el.className = `jc-toast ${cls}`.trim();
    const icon = kind === "success" ? "✅" : kind === "error" ? "⛔" : "ℹ️";
    el.innerHTML = `
      <span class="jc-toast-icon">${icon}</span>
      <span class="jc-toast-text"></span>
      <button type="button" class="jc-toast-close" aria-label="Закрыть уведомление">✕</button>`;
    const textEl = el.querySelector(".jc-toast-text");
    textEl.textContent = title ? `${title} — ${message}` : String(message ?? "");
    root.appendChild(el);
    requestAnimationFrame(() => el.classList.add("is-visible"));
    let dismissed = false;
    const dismiss = () => {
      if (dismissed) return;
      dismissed = true;
      el.classList.remove("is-visible");
      window.setTimeout(() => el.remove(), 200);
    };
    el.querySelector(".jc-toast-close").addEventListener("click", dismiss);
    if (duration > 0) window.setTimeout(dismiss, duration);
  }

  return {
    confirm(opts = {}) {
      return openModal({ ...opts, danger: false });
    },
    warn(opts = {}) {
      return openModal({ ...opts, danger: true });
    },
    success(message, opts = {}) {
      toast(message, { ...opts, kind: "success", duration: opts.duration ?? 3500 });
    },
    error(message, opts = {}) {
      toast(message, { ...opts, kind: "error", duration: opts.duration ?? 6000 });
    },
  };
})();

/* ======================================================================
   JarvisCharts — small reusable SVG/CSS chart builders (Phase 3).
   No dependency, no canvas: everything is a template string of markup
   using the .jc-* classes from neural-command-center.css. Every function
   here answers one of the five Command Center questions — none are
   decorative-only (see index.html PANELS.cc for which question each is
   wired to).
   ====================================================================== */
window.JarvisCharts = (() => {
  "use strict";

  const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
  ));

  function barRows(items, { max, unit = "", variantOf } = {}) {
    if (!items.length) return "";
    const top = max ?? Math.max(1, ...items.map(i => i.value));
    return `<div class="jc-bar-rows">${items.map(item => {
      const pct = Math.max(2, Math.min(100, (item.value / top) * 100));
      const variant = variantOf ? variantOf(item) : "";
      return `<div class="jc-bar-row">
        <span class="jc-bar-row-label" title="${esc(item.label)}">${esc(item.label)}</span>
        <span class="jc-bar-track"><span class="jc-bar-fill${variant ? " is-" + variant : ""}" style="width:${pct}%"></span></span>
        <span class="jc-bar-value">${esc(item.display ?? item.value)}${unit}</span>
      </div>`;
    }).join("")}</div>`;
  }

  // Current pipeline distribution. The backend has no transition history,
  // so this deliberately does not infer conversion or "lost" opportunities
  // from differences between independently counted current stages.
  function funnel(stages) {
    if (!stages.length) return "";
    const top = Math.max(1, ...stages.map(s => s.value));
    const rows = [];
    stages.forEach((stage, index) => {
      const pct = Math.max(2, Math.min(100, (stage.value / top) * 100));
      rows.push(`<div class="jc-funnel-row">
        <span class="jc-bar-row-label" title="${esc(stage.label)}">${esc(stage.label)}</span>
        <span class="jc-bar-track"><span class="jc-bar-fill" style="width:${pct}%"></span></span>
        <span class="jc-bar-value">${esc(stage.value)}</span>
      </div>`);
    });
    return `<div class="jc-funnel">${rows.join("")}</div>`;
  }

  // Sparkline: one polyline + filled area + endpoint dot + first/last labels.
  // points: [{x: label, y: number}]
  function sparkline(points, { width = 280, height = 52, formatValue } = {}) {
    if (!points.length) return "";
    const values = points.map(p => p.y);
    const min = Math.min(...values, 0);
    const max = Math.max(...values, 1);
    const span = max - min || 1;
    const stepX = points.length > 1 ? width / (points.length - 1) : 0;
    const coords = points.map((p, i) => {
      const x = points.length > 1 ? i * stepX : width / 2;
      const y = height - ((p.y - min) / span) * (height - 8) - 4;
      return [x, y];
    });
    const linePath = coords.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const areaPath = `${linePath} L${width},${height} L0,${height} Z`;
    const [lastX, lastY] = coords[coords.length - 1];
    const fmt = formatValue || (v => String(v));
    const gradientId = `jcSparkFill${Math.random().toString(36).slice(2, 9)}`;
    return `<svg class="jc-sparkline" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="Тренд">
      <defs><linearGradient id="${gradientId}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="var(--acc2)" stop-opacity=".55"/>
        <stop offset="100%" stop-color="var(--acc2)" stop-opacity="0"/>
      </linearGradient></defs>
      <path class="jc-spark-area" d="${areaPath}" fill="url(#${gradientId})"/>
      <path class="jc-spark-line" d="${linePath}"/>
      <circle class="jc-spark-dot" cx="${lastX.toFixed(1)}" cy="${lastY.toFixed(1)}" r="2.6"/>
    </svg>
    <div class="jc-sparkline-foot"><span>${esc(points[0].x)}</span><span>${esc(fmt(points[points.length - 1].y))} · ${esc(points[points.length - 1].x)}</span></div>`;
  }

  return { barRows, funnel, sparkline, esc };
})();

/* Canonical semantic statuses used across cards, queues and system health. */
window.JarvisStatus = (() => {
  "use strict";
  const labels = {
    success: "Готово",
    warning: "Внимание",
    error: "Ошибка",
    pending: "Ожидает",
    processing: "В работе",
    blocked: "Заблокировано",
  };
  const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
  ));
  function badge(status, label) {
    const normalized = Object.prototype.hasOwnProperty.call(labels, status) ? status : "pending";
    return `<span class="jc-badge jc-badge-${normalized}" data-status="${normalized}">${esc(label || labels[normalized])}</span>`;
  }
  return { badge, labels: { ...labels } };
})();

// Последний шаг инициализации visual layer. Inline boot в index.html ждёт
// именно этот сигнал, поэтому ни медленная загрузка файла, ни холодный cache
// не могут открыть Command Center до появления JarvisAPI/Charts/Status.
window.JarvisFrontendReady = true;
window.dispatchEvent(new CustomEvent("jarvis:frontend-ready"));
