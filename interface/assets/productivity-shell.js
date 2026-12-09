(() => {
  "use strict";

  const READY_EVENT = "jarvis:productivity-ready";
  const COMMANDS_READY_EVENT = "jarvis:productivity-commands-ready";
  const SIDEBAR_KEY = "jarvis-productivity-sidebar-collapsed";
  const MOBILE_MEDIA = window.matchMedia("(max-width: 720px)");
  const SCRIM_MEDIA = window.matchMedia("(max-width: 1180px)");
  const root = document.getElementById("productivity-shell");
  if (!root) return;

  const ui = {
    sidebar: document.getElementById("app-sidebar"),
    sidebarToggle: document.getElementById("pf-sidebar-toggle"),
    mobileMenu: document.getElementById("pf-mobile-menu"),
    mobileNav: document.getElementById("pf-mobile-nav"),
    mobileMore: document.querySelector("[data-pf-more]"),
    main: document.getElementById("app-main"),
    view: document.getElementById("pf-view"),
    eyebrow: document.getElementById("pf-section-eyebrow"),
    title: document.getElementById("pf-section-title"),
    subtitle: document.getElementById("pf-section-subtitle"),
    drawer: document.getElementById("context-drawer"),
    drawerTitle: document.getElementById("context-drawer-title"),
    drawerKind: document.getElementById("pf-context-kind"),
    details: document.getElementById("pf-context-details"),
    history: document.getElementById("pf-context-history"),
    related: document.getElementById("pf-context-related"),
    contextActions: document.getElementById("pf-context-actions"),
    contextClose: document.getElementById("pf-context-close"),
    scrim: document.getElementById("pf-context-scrim"),
    taskCount: document.getElementById("pf-task-count"),
    decisionCount: document.getElementById("pf-decision-count"),
    mobileDecisionCount: document.getElementById("pf-mobile-decision-count"),
    healthDot: document.getElementById("pf-health-dot"),
    overduePulse: document.getElementById("pf-overdue-pulse"),
    decisionPulse: document.getElementById("pf-decision-pulse"),
    clientPulse: document.getElementById("pf-client-pulse"),
    financePulse: document.getElementById("pf-finance-pulse"),
    healthPulse: document.getElementById("pf-health-pulse"),
  };

  const VIEW_META = {
    today: ["TODAY", "Сегодня", "Следующее действие, очередь решений и один главный результат."],
    decisions: ["DECISIONS", "Решения", "Только реальные подтверждения и остановленные процессы."],
    clients: ["CLIENTS", "Клиенты", "Следующие шаги без выдуманной истории контактов."],
    tasks: ["TASKS", "Задачи", "Сегодня, предстоящие, без срока и выполненные."],
    finance: ["FINANCE", "Финансы", "Фактический денежный поток и ручной прогресс целей."],
    memory: ["MEMORY", "Память", "Поиск, важное, решения и вторичная Knowledge Map."],
    diary: ["DIARY", "Дневник", "Записи, заметки и фактический статус обработки."],
    health: ["HEALTH", "Здоровье", "Единая поверхность состояния локальных компонентов."],
    personality: ["PERSONALITY", "Характер", "Текущий режим и постоянные черты Джарвиса."],
    skills: ["SKILLS", "Навыки", "Подключённые локальные возможности."],
    settings: ["SETTINGS", "Настройки", "Параметры рабочего пространства и безопасные границы."],
  };

  const COMMANDS = [
    { id: "navigate-today" }, { id: "navigate-decisions" },
    { id: "navigate-clients" }, { id: "navigate-tasks" },
    { id: "navigate-finance" }, { id: "navigate-memory" },
    { id: "navigate-diary" }, { id: "navigate-health" },
    { id: "navigate-personality" }, { id: "navigate-skills" },
    { id: "navigate-settings" }, { id: "add-task" },
    { id: "add-finance" }, { id: "create-goal" },
    { id: "open-decisions" }, { id: "search-clients" },
    { id: "search-tasks" }, { id: "ask-jarvis" },
    { id: "open-settings" },
  ];

  const state = {
    activeView: "today",
    navToken: 0,
    started: false,
    mobileSidebarOpen: false,
    drawerOpen: false,
    drawerReturnFocus: null,
    drawerInert: new Map(),
    taskFilter: "today",
    memoryTab: "search",
    clients: [], tasks: [], decisions: [], goals: [], finance: null,
    entityClients: [], entityTasks: [], overview: null, health: null,
    commandPrepared: false, commandPromise: null, memoryGeneration: 0,
    mobileReturnFocus: null, mobileInert: new Map(),
  };

  const text = value => String(value ?? "").trim();
  const list = value => Array.isArray(value) ? value : [];
  const normal = value => text(value).toLocaleLowerCase("ru").replaceAll("ё", "е");
  const currentDate = () => new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Krasnoyarsk" });
  const datePart = value => text(value).match(/^\d{4}-\d{2}-\d{2}/)?.[0] || "";
  function задачаПросрочена(item, now = new Date()) {
    if (item.done) return false;
    const due = text(item.due), day = datePart(due);
    if (!day) return false;
    const localNow = now.toLocaleString("sv-SE", { timeZone: "Asia/Krasnoyarsk", hour12: false });
    const timed = due.match(/^\d{4}-\d{2}-\d{2}[ T](\d{2}:\d{2})(?::(\d{2}))?$/);
    return timed ? day + " " + timed[1] + ":" + (timed[2] || "00") < localNow : day < localNow.slice(0, 10);
  }
  function пустойПланДня(overviewSettled, calendarSettled, hasOverview, calendarFailed) {
    if (!overviewSettled || !calendarSettled) return "Проверяю задачи и календарь…";
    if (!hasOverview) return calendarFailed ? "План задач и календарь сейчас недоступны." : "План задач сейчас недоступен; отсутствие задач не подтверждено.";
    return calendarFailed ? "Задач на сегодня нет; календарь сейчас недоступен." : "На сегодня нет задач и событий календаря.";
  }
  const money = value => Number.isFinite(Number(value))
    ? new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(Number(value)) + " ₽"
    : "—";
  const formatDate = value => {
    const raw = text(value);
    if (!raw) return "не указан";
    const parsed = new Date(raw);
    return Number.isNaN(parsed.getTime()) ? raw : new Intl.DateTimeFormat("ru-RU", {
      day: "2-digit", month: "short", year: "numeric",
      ...(raw.includes("T") || raw.includes(" ") ? { hour: "2-digit", minute: "2-digit" } : {}),
    }).format(parsed);
  };

  function el(tag, className = "", copy = "") {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (copy !== "") node.textContent = copy;
    return node;
  }

  function button(label, handler, primary = false) {
    const node = el("button", primary ? "pf-button pf-primary-action" : "pf-button pf-secondary-action", label);
    node.type = "button";
    node.addEventListener("click", handler);
    return node;
  }

  function section(label, title, id = "") {
    const node = el("section", "pf-section pf-content-section");
    if (id) node.id = id;
    const head = el("div", "pf-section-head");
    const copy = el("div");
    copy.append(el("span", "pf-section-label", label), el("h2", "", title));
    const actions = el("div", "pf-section-actions pf-actions");
    head.append(copy, actions);
    const body = el("div", "pf-section-body");
    node.append(head, body);
    return { node, body, actions };
  }

  function status(label, kind = "info") {
    const node = el("span", "pf-status", label);
    node.dataset.status = kind;
    return node;
  }

  function row(title, meta, badge, onOpen, className = "") {
    const node = el(onOpen ? "button" : "div", "pf-row pf-entity-row " + className);
    if (onOpen) {
      node.type = "button";
      node.addEventListener("click", () => onOpen(node));
    }
    const main = el("span", "pf-entity-main pf-row-main");
    main.append(el("span", "pf-entity-title pf-row-title", title || "Без названия"));
    if (meta) main.append(el("span", "pf-entity-meta pf-row-meta", meta));
    node.append(main, badge || el("span"));
    return node;
  }

  function empty(copy, error = false) {
    return el("div", error ? "pf-error-state" : "pf-empty-state", copy);
  }

  function summaryGrid(items) {
    const grid = el("div", "pf-summary-grid");
    items.forEach(([label, value]) => {
      const card = el("div", "pf-summary-item");
      card.append(el("span", "", label), el("b", "", String(value ?? "—")));
      grid.append(card);
    });
    return grid;
  }

  async function readJSON(url, options = {}) {
    if (window.JarvisAPI?.get) return window.JarvisAPI.get(url, { ttl: options.ttl ?? 8000, force: options.force, timeoutMs: options.timeoutMs ?? 8000 });
    if (window.JarvisAPI?.requestJSON) return window.JarvisAPI.requestJSON(url, { method: "GET", ttl: options.ttl ?? 0, timeoutMs: options.timeoutMs ?? 8000 });
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), options.timeoutMs ?? 8000);
    const response = await fetch(url, { cache: "no-store", signal: controller.signal }).finally(() => clearTimeout(timeout));
    const data = await response.json();
    if (!response.ok && !url.startsWith("/api/health")) throw new Error(data?.error || "Источник недоступен");
    return data;
  }

  const fulfilled = result => result?.status === "fulfilled" ? result.value : null;

  function updateCounts(taskCount, decisionCount) {
    if (Number.isFinite(Number(taskCount))) {
      [ui.taskCount].filter(Boolean).forEach(node => {
        node.textContent = String(taskCount);
        node.setAttribute("aria-label", "Активных задач: " + taskCount);
        node.closest("button")?.setAttribute("aria-label", "Задачи — активных: " + taskCount);
      });
    }
    if (Number.isFinite(Number(decisionCount))) {
      [ui.decisionCount, ui.mobileDecisionCount].filter(Boolean).forEach(node => {
        node.textContent = String(decisionCount);
        node.setAttribute("aria-label", "Ожидающих решений: " + decisionCount);
        node.closest("button")?.setAttribute("aria-label", "Решения — ожидают: " + decisionCount);
      });
    }
  }

  function isDangerousDecision(item = {}) {
    return /delete|remove|clear|erase|shutdown|stop|отмен|удал|очист|выключ/i.test(text(item.kind || item.action || item.type || item.title));
  }

  function decisionWhy(item, fallback) {
    const summary = text(item.last_error_summary || item.description || item.summary);
    return summary || fallback;
  }

  function collectDecisions(actions = {}, outbox = {}, workflow = {}) {
    const items = [];
    list(actions.pending).forEach(item => {
      const danger = isDangerousDecision(item);
      items.push({
        ...item, contextType: "decision", source: "action", panel: "actions", danger,
        displayTitle: text(item.title) || "Действие ждёт подтверждения",
        why: decisionWhy(item, "Джарвис остановился перед изменением и ждёт твоего выбора."),
        choices: danger ? "Подтвердить необратимое изменение или отменить его." : "Подтвердить действие или оставить данные без изменений.",
        consequence: danger
          ? "Подтверждение выполнит указанное изменение; отмена сохранит текущее состояние."
          : "Подтверждение продолжит действие один раз; отмена ничего не изменит.",
      });
    });
    list(outbox.held).forEach(item => items.push({
      ...item, contextType: "decision", source: "outbox", panel: "decisions",
      displayTitle: "Остановленная отправка #" + text(item.id),
      why: decisionWhy(item, "Сервис не подтвердил итог отправки, поэтому повтор отключён."),
      choices: "Отметить уже отправленным только после проверки у провайдера или отменить отправку.",
      consequence: "Первый вариант фиксирует известный внешний результат без повтора; второй оставляет сообщение неотправленным.",
      danger: false,
    }));
    [["diary", "Дневник", workflow.diary_held], ["conversation", "Разговор", workflow.conversation_held || workflow.conversations_held]].forEach(([key, label, legacyHeld]) => {
      list(workflow[key]?.held || legacyHeld).forEach(item => items.push({
        ...item, contextType: "decision", source: key, panel: "decisions",
        displayTitle: label + " требует решения #" + text(item.id),
        why: decisionWhy(item, "Обработка остановлена, потому что безопасное завершение не подтверждено."),
        choices: "Открыть источник, исправить причину или оставить процесс остановленным.",
        consequence: "Пока решение не принято, запись остаётся остановленной и не запускается повторно.",
        danger: false,
      }));
    });
    return items;
  }

  function renderList(target, items, build, noItems) {
    target.replaceChildren();
    if (!items.length) return target.append(empty(noItems));
    const box = el("div", "pf-list pf-entity-list");
    items.forEach(item => box.append(build(item)));
    target.append(box);
  }

  function selectPrimaryGoal(goals) {
    const active = list(goals).filter(item => text(item.status || "active") === "active");
    const explicit = active.find(item => item.primary === true || item.is_primary === true);
    if (explicit) return explicit;
    return active.slice().sort((a, b) => {
      const aDeadline = datePart(a.deadline) || "9999-12-31";
      const bDeadline = datePart(b.deadline) || "9999-12-31";
      return aDeadline.localeCompare(bDeadline) || Number(a.id || 0) - Number(b.id || 0);
    })[0] || null;
  }

  function goalCard(goal) {
    const current = Number(goal.current_value) || 0;
    const target = Number(goal.target_value) || 0;
    const pct = Math.max(0, Math.min(100, Number.isFinite(Number(goal.progress_pct)) ? Number(goal.progress_pct) : target > 0 ? current / target * 100 : 0));
    const deadline = datePart(goal.deadline);
    const overdue = pct < 100 && deadline && deadline < currentDate();
    const done = pct >= 100 || text(goal.status) === "done";
    const stateLabel = done ? "100% · завершена" : overdue ? Math.round(pct) + "% · срок прошёл" : deadline ? Math.round(pct) + "%" : Math.round(pct) + "% · без срока";
    const card = el("div", "pf-goal-card");
    card.append(row(text(goal.title), String(goal.current_value ?? 0) + " из " + String(goal.target_value ?? 0) + (text(goal.unit) ? " " + text(goal.unit) : "") + " · срок: " + (goal.deadline ? formatDate(goal.deadline) : "не указан"), status(stateLabel, done ? "success" : overdue ? "overdue" : "active"), trigger => openContext("goal", goal, trigger), "pf-goal-row"));
    const progress = el("div", "pf-progress");
    progress.setAttribute("role", "progressbar"); progress.setAttribute("aria-label", "Прогресс цели «" + (text(goal.title) || "Без названия") + "»"); progress.setAttribute("aria-valuenow", String(Math.round(pct))); progress.setAttribute("aria-valuemin", "0"); progress.setAttribute("aria-valuemax", "100");
    const fill = el("span"); fill.style.width = pct + "%"; progress.append(fill);
    card.append(progress, el("p", "pf-row-meta", "Прогресс введён вручную. Прогноз: недостаточно истории."));
    return card;
  }

  function applyHealthState(data) {
    state.health = data;
    const overall = text(data?.overall) || "error";
    const labels = {
      ready: "Система: готова",
      degraded: "Система: есть замечания",
      starting: "Система: запускается",
      error: "Система: требует внимания",
    };
    const label = data ? labels[overall] || "Система: состояние неизвестно" : "Система: недоступна";
    if (ui.healthPulse) { ui.healthPulse.textContent = label; ui.healthPulse.dataset.state = data ? overall : "error"; }
    if (ui.healthDot) {
      ui.healthDot.dataset.state = data ? overall : "error";
      ui.healthDot.setAttribute("aria-label", text(data?.summary) || label);
      ui.healthDot.closest("button")?.setAttribute("aria-label", "Здоровье — " + label.replace(/^Система:\s*/, ""));
    }
  }

  async function renderToday(token) {
    const active = () => token === state.navToken && state.activeView === "today";
    const now = section("NOW", "Сейчас", "pf-now-section");
    const today = section("TODAY", "Сегодня", "pf-today-section");
    const decisions = section("REQUIRES DECISION", "Требуют решения", "pf-decisions-section");
    const clients = section("CLIENTS WITHOUT NEXT ACTION", "Клиенты без следующего шага", "pf-clients-section");
    const goal = section("PRIMARY GOAL", "Главная цель", "pf-goal-section");
    now.node.classList.add("pf-now");
    now.body.append(empty("Определяю следующее действие…"));
    today.body.append(empty("Собираю задачи и календарь независимо…"));
    decisions.body.append(empty("Проверяю безопасные очереди…"));
    clients.body.append(empty("Проверяю карточки без следующего шага…"));
    goal.body.append(empty("Загружаю активную цель…"));
    today.actions.append(button("Все задачи", () => navigate("tasks")));
    decisions.actions.append(button("Открыть все", () => navigate("decisions")));
    clients.actions.append(button("Все клиенты", () => navigate("clients")));
    goal.actions.append(button("Управлять целями", () => openGoalForm()));
    ui.view.replaceChildren(now.node, today.node, decisions.node, clients.node, goal.node);
    if (ui.overduePulse) ui.overduePulse.textContent = "Просрочено: …";
    if (ui.decisionPulse) ui.decisionPulse.textContent = "Решения: …";
    if (ui.clientPulse) ui.clientPulse.textContent = "Без контакта: …";
    if (ui.financePulse) ui.financePulse.textContent = "Месяц: …";
    if (ui.healthPulse) { ui.healthPulse.textContent = "Система: проверяю"; ui.healthPulse.dataset.state = "loading"; }

    let overviewData = null;
    let calendarData = null;
    let overviewSettled = false;
    let calendarSettled = false;
    let calendarFailed = false;
    const focusReasons = {
      overdue: "Срок уже прошёл — это ближайшее обязательство.",
      next_today: "Это ближайший срок на сегодня.",
      undated: "Срочных задач нет; это первая активная задача без срока.",
      next_upcoming: "Очередь на сегодня пуста; это ближайший будущий срок.",
    };

    const drawNow = () => {
      if (!active()) return;
      now.body.replaceChildren(); now.actions.replaceChildren();
      const focus = overviewData?.focus;
      if (focus) {
        const reason = focusReasons[text(focus.reason)] || "Эта задача стоит первой в текущем плане.";
        now.body.append(row(text(focus.text) || "Задача", reason, status(focus.overdue ? "Просрочено" : "Фокус", focus.overdue ? "overdue" : "active"), trigger => openContext("task", focus, trigger), "pf-task-row"));
        now.actions.append(button("Открыть задачу", event => openContext("task", focus, event.currentTarget), true));
      } else {
        now.body.append(empty(overviewData ? "Явного следующего действия нет. Добавь задачу или выбери фокус." : "Не удалось определить следующее действие.", !overviewData));
        now.actions.append(button("Добавить задачу", () => openLegacy("today"), true));
      }
      now.actions.append(button("Спросить Джарвиса", () => openLegacy("chat")));
    };

    const drawToday = () => {
      if (!active()) return;
      if (!overviewSettled && !calendarSettled) return;
      const day = overviewData?.date || currentDate();
      const todayTasks = list(overviewData?.timeline).filter(item => !item.done && ["overdue", "today"].includes(item.bucket));
      const events = list(calendarData?.events).filter(item => datePart(item.start) === day);
      const combined = [...todayTasks.map(item => ({ kind: "task", item })), ...events.map(item => ({ kind: "event", item }))];
      renderList(today.body, combined.slice(0, 6), entry => entry.kind === "task"
        ? row(text(entry.item.text), entry.item.due ? "Срок: " + formatDate(entry.item.due) : "Срок не указан", status(entry.item.overdue ? "Просрочено" : "Задача", entry.item.overdue ? "overdue" : "active"), trigger => openContext("task", entry.item, trigger), "pf-task-row")
        : row(text(entry.item.title), "Календарь: " + formatDate(entry.item.start), status("Событие", "info"), () => openLegacy("calendar"), "pf-calendar-row"),
      пустойПланДня(overviewSettled, calendarSettled, Boolean(overviewData), calendarFailed));
      if (combined.length && overviewSettled && !overviewData) today.body.append(empty("План задач недоступен; показаны только доступные события календаря.", true));
      if (combined.length > 6) today.body.append(el("p", "pf-source-note", "Ещё " + (combined.length - 6) + " пунктов доступны в разделе «Задачи»."));
      if (overviewData) {
        const completed = Number(overviewData.summary?.completed_today) || list(overviewData.timeline).filter(item => item.done).length;
        const disclosure = el("details", "pf-completed-disclosure");
        disclosure.append(el("summary", "", "Выполнено сегодня: " + completed));
        if (completed) {
          const completedRows = el("div"); disclosure.append(completedRows);
          renderList(completedRows, list(overviewData.timeline).filter(item => item.done), item => row(text(item.text), item.completed_at ? "Готово: " + formatDate(item.completed_at) : "Выполнено сегодня", status("Готово", "success"), trigger => openContext("task", item, trigger), "pf-task-row"), "Подробности выполненных задач не переданы.");
        }
        today.body.append(disclosure);
      }
    };

    readJSON("/api/day/overview", { ttl: 0, timeoutMs: 4500 }).then(data => {
      if (!active()) return;
      overviewData = data; overviewSettled = true; state.overview = data;
      const timeline = list(data?.timeline); state.tasks = timeline;
      const overdue = Number(data?.summary?.overdue) || timeline.filter(item => !item.done && (item.overdue || item.bucket === "overdue")).length;
      updateCounts(data?.summary?.active);
      if (ui.overduePulse) ui.overduePulse.textContent = "Просрочено: " + overdue;
      drawNow(); drawToday();
    }).catch(() => { if (active()) { overviewSettled = true; drawNow(); drawToday(); if (ui.overduePulse) ui.overduePulse.textContent = "Просрочено: недоступно"; } });

    readJSON("/api/google-calendar/events?days=7", { ttl: 0, timeoutMs: 4500 }).then(data => {
      if (!active()) return; calendarData = data; calendarSettled = true; drawToday();
    }).catch(() => { if (active()) { calendarFailed = true; calendarSettled = true; drawToday(); } });

    const decisionSources = { actions: {}, outbox: {}, workflow: {} };
    let decisionSettled = 0;
    let decisionFailed = 0;
    const drawDecisions = () => {
      if (!active()) return;
      state.decisions = collectDecisions(decisionSources.actions, decisionSources.outbox, decisionSources.workflow);
      updateCounts(undefined, state.decisions.length);
      if (ui.decisionPulse) ui.decisionPulse.textContent = "Решения: " + state.decisions.length;
      renderList(decisions.body, state.decisions.slice(0, 4), item => row(item.displayTitle, item.why + " · Последствие: " + item.consequence, status(item.danger ? "Осторожно" : "Решить", item.danger ? "error" : "pending"), trigger => openContext("decision", item, trigger), "pf-decision-row"), decisionSettled === 3 && decisionFailed === 3 ? "Очереди решений сейчас недоступны." : "В доступных очередях нет ожидающих решений.");
      if (decisionFailed) {
        const label = decisionFailed === 3 ? "Решения: недоступно" : "Решения: минимум " + state.decisions.length + " · часть очередей недоступна";
        if (ui.decisionPulse) ui.decisionPulse.textContent = label;
        [ui.decisionCount, ui.mobileDecisionCount].filter(Boolean).forEach(node => {
          node.textContent = decisionFailed === 3 ? "?" : state.decisions.length + "+";
          node.setAttribute("aria-label", label); node.closest("button")?.setAttribute("aria-label", label);
        });
        if (state.decisions.length) decisions.body.append(empty("Список неполный: часть очередей сейчас недоступна.", true));
      }
    };
    [["actions", "/api/actions"], ["outbox", "/api/outbox"], ["workflow", "/api/workflow/status"]].forEach(([key, url]) => {
      readJSON(url, { ttl: 0, timeoutMs: 4500 }).then(data => { if (active()) decisionSources[key] = data || {}; })
        .catch(() => { if (active()) decisionFailed += 1; })
        .finally(() => { if (active()) { decisionSettled += 1; drawDecisions(); } });
    });

    readJSON("/api/clients", { timeoutMs: 4500 }).then(data => {
      if (!active()) return;
      state.clients = list(data?.clients);
      const missing = state.clients.filter(item => !text(item.nextcall) && !clientTerminal(item)).sort((a, b) => Number(b.attention_score || b.priority || 0) - Number(a.attention_score || a.priority || 0) || text(a.last_contact || a.last_contact_at || "0000").localeCompare(text(b.last_contact || b.last_contact_at || "0000")) || Number(a.id || 0) - Number(b.id || 0));
      if (ui.clientPulse) ui.clientPulse.textContent = "Без контакта: " + missing.length;
      renderList(clients.body, missing.slice(0, 4), item => row(text(item.name) || "Клиент", "Этап: " + (text(item.stage) || "не указан") + " · последний контакт: " + (text(item.last_contact || item.last_contact_at) ? formatDate(item.last_contact || item.last_contact_at) : "данных нет") + " · сигнал: следующий контакт не назначен; отдельный текст шага API не передаёт · рекомендация: " + clientRecommendation(item), status("Нет контакта", "warning"), trigger => openContext("client", item, trigger), "pf-client-row"), "У всех доступных активных карточек назначен следующий контакт.");
    }).catch(() => { if (active()) { clients.body.replaceChildren(empty("Клиентская база сейчас недоступна.", true)); if (ui.clientPulse) ui.clientPulse.textContent = "Без контакта: недоступно"; } });

    readJSON("/api/goals?status=active", { timeoutMs: 4500 }).then(data => {
      if (!active()) return;
      state.goals = list(data?.goals);
      const primary = selectPrimaryGoal(state.goals);
      goal.body.replaceChildren();
      if (!primary) { goal.body.append(empty("Активная цель не задана.")); return; }
      goal.body.append(goalCard(primary));
    }).catch(() => { if (active()) goal.body.replaceChildren(empty("Цели недоступны.", true)); });

    readJSON("/api/finance", { ttl: 0, timeoutMs: 4500 }).then(data => {
      if (!active()) return; state.finance = data; const summary = data?.summary;
      if (ui.financePulse) ui.financePulse.textContent = "Месяц: " + (summary ? money(summary.balance) : "нет данных");
    }).catch(() => { if (active() && ui.financePulse) ui.financePulse.textContent = "Месяц: недоступно"; });

    readJSON("/api/health", { ttl: 0, timeoutMs: 4500 }).then(data => {
      if (!active()) return; applyHealthState(data);
    }).catch(() => { if (active()) applyHealthState(null); });
  }

  async function renderDecisions(token) {
    const results = await Promise.allSettled([readJSON("/api/actions", { ttl: 0 }), readJSON("/api/outbox", { ttl: 0 }), readJSON("/api/workflow/status", { ttl: 0 })]);
    if (token !== state.navToken) return;
    state.decisions = collectDecisions(fulfilled(results[0]) || {}, fulfilled(results[1]) || {}, fulfilled(results[2]) || {});
    updateCounts(undefined, state.decisions.length);
    const block = section("DECISIONS", "Очередь решений");
    renderList(block.body, state.decisions, item => row(item.displayTitle, item.why + " · Последствие: " + item.consequence, status(item.danger ? "Осторожно" : item.source === "action" ? "Подтвердить" : "Остановлено", item.danger ? "error" : item.source === "action" ? "pending" : "blocked"), trigger => openContext("decision", item, trigger), "pf-decision-row"), results.every(item => item.status === "rejected") ? "Источники решений недоступны." : "Очередь чиста.");
    block.actions.append(button("Центр подтверждений", () => openLegacy("actions")), button("Заблокированные", () => openLegacy("decisions")));
    ui.view.replaceChildren(block.node);
  }

  function clientTerminal(client) {
    return /^(сделка|ключи|закрыт|отказ|не связываться)/i.test(text(client.stage));
  }

  function clientRisk(client) {
    if (clientTerminal(client)) return /^не связываться/i.test(text(client.stage)) ? ["Контакт запрещён", "blocked"] : ["Без действия", "info"];
    if (!text(client.nextcall)) return ["Нет шага", "warning"];
    const due = datePart(client.nextcall);
    if (due && due < currentDate()) return ["Просрочено", "overdue"];
    return ["Назначено", "active"];
  }

  function clientRecommendation(client) {
    if (/^не связываться/i.test(text(client.stage))) return "контакт запрещён статусом карточки";
    if (clientTerminal(client)) return "действие не требуется без нового сигнала";
    const due = datePart(client.nextcall);
    if (!text(client.nextcall)) return "назначить датированный контакт";
    if (due && due < currentDate()) return "связаться или перенести срок контакта";
    return "провести назначенный контакт и зафиксировать результат";
  }

  async function renderClients(token, options = {}) {
    const results = await Promise.allSettled([readJSON("/api/clients")]);
    if (token !== state.navToken) return;
    const data = fulfilled(results[0]); state.clients = list(data?.clients);
    state.entityClients = state.clients.slice();
    const block = section("CLIENTS", "Клиентская база");
    block.actions.append(button("Добавить клиента", () => openLegacy("cli"), true));
    const search = el("input", "pf-search-input"); search.type = "search"; search.placeholder = "Имя, телефон, запрос…"; search.setAttribute("data-client-search", ""); search.setAttribute("aria-label", "Поиск клиентов");
    const resultsBox = el("div"); block.body.append(search, resultsBox);
    const draw = () => {
      const q = normal(search.value);
      const source = q ? state.clients.filter(item => normal([item.name, item.phone, item.wants, item.stage, item.nextcall].join(" ")).includes(q)) : state.clients;
      const filtered = source.slice().sort((a, b) => {
        const rank = item => {
          const due = datePart(item.nextcall);
          if (clientTerminal(item)) return 4;
          if (!text(item.nextcall)) return 0;
          if (due && due < currentDate()) return 1;
          if (due === currentDate()) return 2;
          return 3;
        };
        return rank(a) - rank(b) || text(a.nextcall || "9999").localeCompare(text(b.nextcall || "9999")) || Number(a.id || 0) - Number(b.id || 0);
      });
      renderList(resultsBox, filtered, item => { const risk = clientRisk(item); const recommendation = clientRecommendation(item); return row(text(item.name) || "Клиент", "Этап: " + (text(item.stage) || "не указан") + " · рекомендуемый шаг: " + recommendation + " · срок следующего контакта: " + (text(item.nextcall) ? formatDate(item.nextcall) : "не назначен") + " · последний контакт: " + (text(item.last_contact || item.last_contact_at) ? formatDate(item.last_contact || item.last_contact_at) : "данных нет") + " · запрос: " + (text(item.wants) || "не указан"), status(risk[0], risk[1]), trigger => openContext("client", item, trigger), "pf-client-row"); }, data ? "Клиенты не найдены." : "Не удалось загрузить клиентов.");
    };
    search.addEventListener("input", draw); draw(); ui.view.replaceChildren(block.node);
    if (options.focusSearch) requestAnimationFrame(() => search.focus());
  }

  function taskGroup(task) {
    if (task.done) return "completed";
    const due = datePart(task.due);
    if (!due) return "anytime";
    if (due <= currentDate()) return "today";
    return "upcoming";
  }

  async function renderTasks(token, options = {}) {
    const results = await Promise.allSettled([readJSON("/api/tasks?include_done=1", { ttl: 0 })]);
    if (token !== state.navToken) return;
    state.tasks = list(fulfilled(results[0])?.tasks); state.entityTasks = state.tasks.slice();
    updateCounts(state.tasks.filter(item => !item.done).length);
    const block = section("TASKS", "Все задачи"); block.actions.append(button("Добавить задачу", () => openLegacy("today"), true));
    const filters = el("div", "pf-filter-bar");
    [["today", "Сегодня"], ["upcoming", "Предстоящие"], ["anytime", "Без срока"], ["completed", "Выполнены"]].forEach(([id, label]) => {
      const item = button(label, () => { state.taskFilter = id; draw(); }); item.className = "pf-filter"; item.setAttribute("data-task-filter", id); filters.append(item);
    });
    const search = el("input", "pf-search-input"); search.type = "search"; search.placeholder = "Поиск задач…"; search.setAttribute("data-task-search", ""); search.setAttribute("aria-label", "Поиск задач");
    const resultsBox = el("div"); block.body.append(filters, search, resultsBox);
    const draw = () => {
      filters.querySelectorAll("[data-task-filter]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.taskFilter === state.taskFilter)));
      const q = normal(search.value);
      const filtered = state.tasks.filter(item => taskGroup(item) === state.taskFilter && (!q || normal(item.text).includes(q)));
      renderList(resultsBox, filtered, item => {
        const overdue = задачаПросрочена(item);
        const blocked = item.blocked || text(item.status) === "blocked";
        const label = item.done ? "Выполнено" : blocked ? "Заблокировано" : overdue ? "Просрочено" : item.due ? formatDate(item.due) : "Без срока";
        const wrap = el("div", "pf-task-action-row");
        wrap.append(row(text(item.text), blocked ? "Причина: " + (text(item.blocked_reason || item.reason) || "не указана") : item.due ? "Срок: " + formatDate(item.due) : "Срок не указан", status(label, item.done ? "success" : blocked ? "blocked" : overdue ? "overdue" : "active"), trigger => openContext("task", item, trigger), "pf-task-row"));
        if (!item.done) {
          const actions = el("div", "pf-inline-actions");
          actions.append(button("Готово", event => runTaskAction(item, "complete", event.currentTarget)), button("На завтра", event => runTaskAction(item, "tomorrow", event.currentTarget)));
          wrap.append(actions);
        }
        return wrap;
      }, "В этой группе задач нет.");
    };
    search.addEventListener("input", draw); draw(); ui.view.replaceChildren(block.node);
    if (options.focusSearch) requestAnimationFrame(() => search.focus());
  }

  async function runTaskAction(item, action, trigger) {
    if (!item?.id || !["complete", "tomorrow"].includes(action)) return;
    trigger.disabled = true;
    try {
      await window.JarvisAPI.requestJSON("/api/day/action", { method: "POST", body: JSON.stringify({ action, task_id: item.id }), ttl: 0 });
      window.JarvisAPI.invalidate("/api/tasks"); window.JarvisAPI.invalidate("/api/day/overview");
      window.dispatchEvent(new CustomEvent("jarvis:data-changed", { detail: { entity: "task", id: item.id, action } }));
      await navigate("tasks", { focus: false });
      requestAnimationFrame(() => ui.view.querySelector(`[data-task-filter="${state.taskFilter}"]`)?.focus());
    } catch (_error) {
      trigger.disabled = false;
      window.JarvisDialog?.error?.("Не удалось обновить задачу.");
    }
  }

  async function renderFinance(token) {
    const results = await Promise.allSettled([
      readJSON("/api/finance", { ttl: 0 }),
      readJSON("/api/finance/trend?months=6", { ttl: 0 }),
      readJSON("/api/goals?status=active"),
    ]);
    if (token !== state.navToken) return;
    state.finance = fulfilled(results[0]); state.goals = list(fulfilled(results[2])?.goals);
    const block = section("FINANCE", "Финансовый обзор"); block.actions.append(button("Добавить операцию", () => openLegacy("fin"), true));
    const summary = state.finance?.summary;
    if (!summary) block.body.append(empty("Финансовые данные недоступны.", true));
    else {
      block.body.append(summaryGrid([
        ["Итог месяца", money(summary.balance)],
        ["Доход за месяц", money(summary.income)],
        ["Расход за месяц", money(summary.expenses)],
        ["Операций", summary.count ?? 0],
      ]));
      block.body.append(el("p", "pf-source-note", "Итог месяца " + (text(summary.month) || "за выбранный период") + ": " + money(summary.balance) + ". Это cashflow месяца, не общий остаток. Время свежести API не передаётся."));
    }
    const trendBlock = el("div", "pf-subsection"); trendBlock.append(el("h3", "", "Динамика cashflow за 6 месяцев"));
    const trendRows = el("div"); trendBlock.append(trendRows);
    const trend = list(fulfilled(results[1])?.months);
    renderList(trendRows, trend, item => row(text(item.month) || "Месяц", "Доход: " + money(item.income) + " · расход: " + money(item.expenses), status(money(item.balance), Number(item.balance) >= 0 ? "success" : "overdue"), null, "pf-finance-row"), results[1].status === "rejected" ? "Динамика временно недоступна; текущий месяц выше остаётся достоверным." : "История cashflow пока пуста.");
    block.body.append(trendBlock);
    const goals = state.goals.filter(item => normal(item.category) === "финансы");
    const goalBlock = el("div", "pf-subsection"); goalBlock.append(el("h3", "", "Главная финансовая цель"));
    const primaryFinanceGoal = selectPrimaryGoal(goals);
    if (primaryFinanceGoal) goalBlock.append(goalCard(primaryFinanceGoal));
    else goalBlock.append(empty(results[2].status === "rejected" ? "Цели недоступны; денежный поток показан независимо." : "Финансовая цель не задана."));
    block.body.append(goalBlock);
    const recent = el("div", "pf-subsection"); recent.append(el("h3", "", "Последние операции")); const recentRows = el("div"); recent.append(recentRows);
    renderList(recentRows, list(state.finance?.recent).slice().reverse(), item => row(text(item.note) || text(item.category) || "Операция", formatDate(item.date) + " · " + (item.kind === "income" ? "доход" : "расход"), status((item.kind === "income" ? "+" : "−") + money(item.amount), item.kind === "income" ? "success" : "info"), trigger => openContext("finance", item, trigger), "pf-finance-row"), "Операций пока нет.");
    block.body.append(recent); ui.view.replaceChildren(block.node);
  }

  const KNOWLEDGE_MAP_TAB_SELECTOR = '[data-memory-tab="knowledge-map"]';

  function memoryTabs(container, panel, query = "") {
    const tabs = el("div", "pf-memory-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Разделы памяти");
    panel.id = "pf-memory-tabpanel";
    panel.setAttribute("role", "tabpanel");
    [["search", "Поиск"], ["important", "Важное"], ["recent-decisions", "Недавние решения"], ["knowledge-map", "Knowledge Map"]].forEach(([id, label]) => {
      const tab = button(label, () => activateMemoryTab(id, panel));
      tab.className = "pf-memory-tab"; tab.id = "pf-memory-tab-" + id; tab.setAttribute("data-memory-tab", id); tab.setAttribute("role", "tab"); tab.setAttribute("aria-controls", panel.id); tab.tabIndex = -1; tabs.append(tab);
    });
    tabs.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      const items = [...tabs.querySelectorAll('[role="tab"]')];
      const index = Math.max(0, items.indexOf(document.activeElement));
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + items.length) % items.length;
      event.preventDefault(); items[next].focus(); items[next].click();
    });
    container.append(tabs, panel);
    activateMemoryTab(query ? "search" : state.memoryTab, panel, query);
  }

  async function activateMemoryTab(tab, panel, query = "") {
    if (tab === "knowledge-map" && state.memoryTab === tab && panel.querySelector("[data-knowledge-map-host]")?.isConnected && window.JarvisKnowledgeMap?.isMounted?.()) return;
    const generation = ++state.memoryGeneration;
    const current = () => generation === state.memoryGeneration && panel.isConnected && state.memoryTab === tab;
    if (panel.querySelector("[data-knowledge-map-host]")) window.JarvisKnowledgeMap?.suspend?.();
    state.memoryTab = tab;
    panel.parentElement?.querySelectorAll("[data-memory-tab]").forEach(item => {
      const selected = item.dataset.memoryTab === tab;
      item.setAttribute("aria-selected", String(selected)); item.tabIndex = selected ? 0 : -1;
      if (selected) panel.setAttribute("aria-labelledby", item.id);
    });
    if (tab !== "knowledge-map") window.JarvisKnowledgeMap?.suspend?.();
    panel.replaceChildren();
    if (tab === "search") {
      const form = el("form", "pf-search-form"); const input = el("input", "pf-search-input"); input.type = "search"; input.placeholder = "Что найти в памяти?"; input.value = query; input.setAttribute("aria-label", "Поиск в памяти");
      const submit = button("Найти", () => {}); submit.type = "submit"; const out = el("div"); form.append(input, submit); panel.append(form, out);
      const search = async () => {
        const q = text(input.value); if (!q) return out.replaceChildren(empty("Введите запрос — поиск не запускается без него."));
        out.replaceChildren(empty("Ищу…"));
        try {
          const data = await readJSON("/api/memory/search/all?q=" + encodeURIComponent(q) + "&limit=8&max_chars=3000", { ttl: 0 });
          if (!current()) return;
          const rows = [...list(data.shared).map(item => [text(item.text), text(item.timestamp) || "Общая память"]), ...list(data.personal).map(item => [text(item.text), item.line ? "Личная память · строка " + item.line : "Личная память"]), ...text(data.knowledge_graph).split("\n").filter(Boolean).map(line => [line, "Граф знаний"])];
          renderList(out, rows, item => row(item[0], item[1], status("Найдено", "info"), null, "pf-memory-row"), "Совпадений не найдено.");
        } catch (_error) { if (current()) out.replaceChildren(empty("Поиск памяти сейчас недоступен.", true)); }
      };
      form.addEventListener("submit", event => { event.preventDefault(); search(); });
      if (query) search(); else input.focus();
      return;
    }
    if (tab === "important") {
      panel.append(empty("Загружаю важное…"));
      try {
        const data = await readJSON("/api/memory/personal");
        if (!current()) return;
        const lines = text(data.memory).split("\n").map(line => line.replace(/^\s*(?:[-*#>]+|\d+[.)])\s*/, "").trim()).filter(Boolean).slice(0, 30);
        panel.replaceChildren(empty("API не ранжирует факты по важности; ниже показана личная память без ложного приоритета."));
        const listHost = el("div"); panel.append(listHost);
        renderList(listHost, lines, line => row(line, "Личная память · важность не размечена", status("Память", "info"), null, "pf-memory-row"), "Личная память пуста.");
      } catch (_error) { if (current()) panel.replaceChildren(empty("Личная память недоступна.", true)); }
      return;
    }
    if (tab === "recent-decisions") {
      panel.append(empty("Загружаю решения…"));
      try {
        const data = await readJSON("/api/actions", { ttl: 0 });
        if (!current()) return;
        renderList(panel, list(data.history), item => row(text(item.title), formatDate(item.updated_at) + " · " + (text(item.status) || "статус не указан"), status(text(item.status) || "История", item.status === "confirmed" ? "success" : "info"), trigger => openContext("decision", { ...item, displayTitle: item.title, why: item.description, panel: "actions", source: "history" }, trigger), "pf-memory-row"), "Истории решений пока нет.");
      } catch (_error) { if (current()) panel.replaceChildren(empty("История решений недоступна.", true)); }
      return;
    }
    if (tab === "knowledge-map") {
      const template = document.createElement("template");
      template.innerHTML = '<div class="pf-knowledge-map" data-knowledge-map-host data-map-state="idle"></div>';
      panel.append(empty("Вторичная визуализация: позиции узлов служебные и не означают семантическую близость; связи показываются только из доступного контракта графа."));
      const host = template.content.firstElementChild; panel.append(host); await mountKnowledgeMap(host, generation);
    }
  }

  async function mountKnowledgeMap(host, generation) {
    host.dataset.mapState = "loading";
    try {
      const knowledgeMap = window.JarvisKnowledgeMap;
      if (!knowledgeMap || typeof knowledgeMap.mount !== "function") {
        host.dataset.mapState = "unavailable"; host.append(empty("Knowledge Map недоступна. Данные памяти не удалены.")); return;
      }
      // Lazy mount belongs only to the activateMemoryTab click flow.
      const mounted = await window.JarvisKnowledgeMap.mount(host);
      if (generation !== state.memoryGeneration || !host.isConnected || state.memoryTab !== "knowledge-map") {
        return;
      }
      host.dataset.mapState = mounted === false ? "unavailable" : "ready";
      if (mounted === false) host.append(empty("Knowledge Map не удалось подключить к этой поверхности."));
      else window.dispatchEvent(new CustomEvent("jarvis:knowledge-map-mounted", { detail: { host } }));
    } catch (_error) {
      if (generation === state.memoryGeneration && host.isConnected && state.memoryTab === "knowledge-map") {
        window.JarvisKnowledgeMap?.suspend?.();
        host.dataset.mapState = "error"; host.append(empty("Knowledge Map недоступна; остальные данные памяти сохранены.", true));
      }
    }
  }

  async function renderMemory(token, options = {}) {
    if (token !== state.navToken) return;
    const block = section("MEMORY", "Память"); const panel = el("div", "pf-memory-panel"); memoryTabs(block.body, panel, text(options.query)); block.actions.append(button("Открыть старую панель", () => openLegacy("mem"))); ui.view.replaceChildren(block.node);
  }

  async function renderDiary(token) {
    const results = await Promise.allSettled([readJSON("/api/diary/list", { ttl: 0 }), readJSON("/api/diary/notes"), readJSON("/api/diary/stats", { ttl: 0 }), readJSON("/api/progress", { ttl: 0 }), readJSON("/api/workflow/status", { ttl: 0 })]);
    if (token !== state.navToken) return;
    const data = fulfilled(results[0]); const notes = fulfilled(results[1]); const stats = fulfilled(results[2]); const progress = fulfilled(results[3]); const workflow = fulfilled(results[4]) || {};
    const block = section("DIARY", "Дневник"); block.actions.append(button("Новая запись", () => openLegacy("diary"), true));
    block.body.append(summaryGrid([["Файлов", stats?.file_count ?? "—"], ["Обработано", stats?.supported_processed ?? "—"], ["Заметок", list(notes?.notes).length], ["Фоновых процессов", list(progress?.["фоновые"]).length]]));
    const diaryRows = el("div"); block.body.append(diaryRows);
    renderList(diaryRows, list(data?.diary), item => row(text(item.name) || "Запись", [text(item.status) || "new", item.size ? String(item.size) + " байт" : ""].filter(Boolean).join(" · "), status(text(item.status) || "Новая", item.status === "processed" ? "success" : item.status === "error" ? "error" : "info"), () => openLegacy("diary"), "pf-diary-row"), data ? "Записей пока нет." : "Дневник недоступен.");
    const held = list(workflow.diary?.held || workflow.diary_held);
    const failures = el("div", "pf-subsection"); failures.append(el("h3", "", "Ошибки, требующие решения"));
    renderList(failures, held, item => row(text(item.title) || text(item.name) || "Остановленная запись", text(item.last_error_summary) || text(item.error) || "Причина не передана", status("Решить", "error"), () => navigate("decisions"), "pf-diary-row"), "Ошибок, ожидающих владельца, нет.");
    block.body.append(failures);
    ui.view.replaceChildren(block.node);
  }

  async function renderHealth(token) {
    let data;
    try { data = await readJSON("/api/health", { ttl: 0 }); } catch (_error) { data = null; }
    if (token !== state.navToken) return;
    const block = section("HEALTH", "Состояние компонентов"); block.node.setAttribute("data-health-surface", ""); block.actions.append(button("Полная диагностика", () => openLegacy("system")));
    if (!data) block.body.append(empty("Диагностика недоступна.", true));
    else {
      block.body.append(empty(text(data.summary) || "Сводка не передана.")); const componentRows = el("div"); block.body.append(componentRows);
      const stateLabels = { ready: "Готов", installed: "Установлен", partial: "Частично подключён", loading: "Запускается", starting: "Запускается", setup: "Нужно настроить", missing: "Не настроен", disabled: "Выключен", error: "Ошибка", warn: "Замечание", unknown: "Нет данных" };
      renderList(componentRows, list(data.components), item => {
        const raw = text(item.state) || "unknown";
        const critical = item.required === true && ["error", "missing", "disabled"].includes(raw);
        return row(text(item.label) || text(item.id) || "Компонент", (text(item.detail) || "Подробности не переданы") + " · " + (item.required ? "обязательный" : "необязательный"), status(stateLabels[raw] || "Нет данных", raw === "ready" || raw === "installed" ? "success" : critical || raw === "error" ? "error" : "warning"), null, "pf-health-row");
      }, "Компоненты не переданы.");
      block.body.append(el("p", "pf-source-note", "Состояние получено текущим запросом; отдельная отметка времени и признак устаревания API не передаются."));
    }
    applyHealthState(data);
    ui.view.replaceChildren(block.node);
  }

  async function renderPersonality(token) {
    let data; try { data = await readJSON("/api/personality"); } catch (_error) { data = null; }
    if (token !== state.navToken) return;
    const block = section("PERSONALITY", "Характер Джарвиса"); const profile = data?.profile;
    if (!profile) block.body.append(empty("Профиль характера недоступен.", true));
    else {
      const modes = [
        ["PERSONAL", "Наставник", "Повседневные вопросы и разбор дня", "Живой тон и следующий конкретный шаг"],
        ["PLANNING", "Планировщик", "Задачи, сроки и порядок дня", "Чёткая структура без лишних ответвлений"],
        ["STRATEGY", "Стратег", "Долгосрочные решения", "Сравнивает варианты и прямо называет компромиссы"],
        ["FINANCE", "Финансовый", "Бюджет и расчёты", "Точность цифр важнее выразительности"],
        ["ENGINEERING", "Инженер", "Код и автоматизация", "Техническая точность и проверяемый результат"],
        ["SALES_CLIENT", "Клиентский", "Тексты для клиента", "Профессиональный тон без служебных деталей"],
      ];
      const activeMode = text(profile.mode) || "PERSONAL";
      const intro = el("p", "pf-source-note", "Выбери назначение — оно меняет стиль ответа, но не отменяет факты и безопасные подтверждения. Обновлено: " + formatDate(profile.updated_at));
      const grid = el("div", "pf-mode-grid");
      modes.forEach(([mode, name, purpose, behavior]) => {
        const card = el("button", "pf-mode-card"); card.type = "button"; card.dataset.mode = mode; card.setAttribute("aria-pressed", String(mode === activeMode));
        card.append(el("b", "", name), el("span", "", "Назначение: " + purpose), el("small", "", "Поведение: " + behavior));
        card.addEventListener("click", async () => {
          card.disabled = true;
          try {
            await window.JarvisAPI.requestJSON("/api/personality", { method: "PUT", body: JSON.stringify({ mode }) });
            window.JarvisAPI.invalidate("/api/personality");
            grid.querySelectorAll("[data-mode]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.mode === mode)));
            window.dispatchEvent(new CustomEvent("jarvis:data-changed", { detail: { entity: "personality", mode } }));
          } catch (_error) { window.JarvisDialog?.error?.("Не удалось сохранить режим."); }
          finally { card.disabled = false; }
        });
        grid.append(card);
      });
      block.body.append(intro, grid);
      const traitsDetails = el("details", "pf-traits-details"); traitsDetails.append(el("summary", "", "Тонкая настройка постоянных черт"));
      const traitNames = { ambition: "Амбициозность", first_principles: "Мышление от основ", systems_thinking: "Системность", initiative: "Инициативность", directness: "Прямота", challenge_user: "Готовность спорить", discipline: "Дисциплина", automation_bias: "Склонность автоматизировать", humor: "Юмор", irony: "Ирония", risk_tolerance: "Допуск риска", verbosity: "Подробность" };
      const traits = Object.entries(profile).filter(([key, value]) => !["mode", "updated_at"].includes(key) && Number.isFinite(Number(value))); const traitRows = el("div"); traitsDetails.append(traitRows);
      renderList(traitRows, traits, ([key, value]) => row(traitNames[key] || key.replaceAll("_", " "), "Текущее значение", status(Math.round(Number(value) * 100) + "%", "info"), null, "pf-personality-row"), "Черты не переданы.");
      block.body.append(traitsDetails);
    }
    ui.view.replaceChildren(block.node);
  }

  async function renderSkills(token) {
    let data; try { data = await readJSON("/api/skills"); } catch (_error) { data = null; }
    if (token !== state.navToken) return;
    const block = section("SKILLS", "Подключённые навыки"); block.actions.append(button("Управлять", () => openLegacy("skills")));
    renderList(block.body, list(data?.skills), item => row(text(item.name) || text(item.id), [list(item.triggers).join(", "), text(item.schedule)].filter(Boolean).join(" · ") || "Триггеры и расписание не указаны", status("Активен", "success"), () => openLegacy("skills"), "pf-skill-row"), data ? "Навыки не найдены." : "Список навыков недоступен.");
    ui.view.replaceChildren(block.node);
  }

  async function renderSettings(token) {
    const [data, team] = await Promise.all([
      readJSON("/api/day/overview").catch(() => null),
      readJSON("/api/agent-team").catch(() => null),
    ]);
    if (token !== state.navToken) return;
    const block = section("SETTINGS", "Настройки рабочего пространства"); block.actions.append(button("Изменить настройки", () => openLegacy("settings"), true)); const settings = data?.settings;
    if (!settings) block.body.append(empty("Настройки диспетчера недоступны.", true));
    else block.body.append(summaryGrid([["Уведомления", settings.enabled ? "Включены" : "Выключены"], ["Утренний обзор", text(settings.morning_time) || "не задан"], ["Напоминания", list(settings.notify_minutes).length ? list(settings.notify_minutes).join(", ") + " мин" : "не заданы"]]));
    if (team?.agents && window.JarvisAgentTeam) block.body.append(window.JarvisAgentTeam.controls(team.agents));
    else block.body.append(empty("Настройки команды временно недоступны.", true));
    const advanced = el("details", "pf-advanced-settings"); advanced.append(el("summary", "", "Дополнительные инструменты")); const actions = el("div", "pf-actions"); actions.append(button("Система", () => openLegacy("system")), button("Календарь", () => openLegacy("calendar")), button("Журнал", () => openLegacy("log"))); advanced.append(actions); block.body.append(advanced); ui.view.replaceChildren(block.node);
  }

  const RENDERERS = { today: renderToday, decisions: renderDecisions, clients: renderClients, tasks: renderTasks, finance: renderFinance, memory: renderMemory, diary: renderDiary, health: renderHealth, personality: renderPersonality, skills: renderSkills, settings: renderSettings };

  async function navigate(view, options = {}) {
    if (!VIEW_META[view]) return false;
    state.started = true; state.activeView = view; const token = ++state.navToken;
    closeMobileSidebar(); closeContext({ restoreFocus: false });
    if (view !== "memory") window.JarvisKnowledgeMap?.suspend?.();
    root.dataset.activeView = view;
    document.querySelectorAll("[data-pf-view]").forEach(item => {
      const active = item.dataset.pfView === view;
      if (active) item.setAttribute("aria-current", "page"); else item.removeAttribute("aria-current");
    });
    const mobileMore = ui.mobileNav?.querySelector("[data-pf-more]");
    if (mobileMore) ["today", "decisions", "clients", "tasks"].includes(view) ? mobileMore.removeAttribute("aria-current") : mobileMore.setAttribute("aria-current", "page");
    const meta = VIEW_META[view]; ui.eyebrow.textContent = meta[0]; ui.title.textContent = meta[1]; ui.subtitle.textContent = meta[2]; ui.view.setAttribute("aria-busy", "true"); ui.view.replaceChildren(empty("Загрузка…"));
    try { await RENDERERS[view](token, options); }
    catch (_error) { if (token === state.navToken) { const block = section("UNAVAILABLE", meta[1]); block.body.append(empty("Раздел сейчас недоступен. Данные не были изменены.", true)); block.actions.append(button("Повторить", () => navigate(view, { ...options, focus: false }))); ui.view.replaceChildren(block.node); } }
    finally { if (token === state.navToken) { ui.view.setAttribute("aria-busy", "false"); if (options.focus !== false) requestAnimationFrame(() => ui.title.focus()); window.dispatchEvent(new CustomEvent("jarvis:productivity-view", { detail: { view } })); } }
    return true;
  }

  function setFields(target, fields) {
    const grid = el("dl", "pf-field-grid");
    fields.forEach(([label, value]) => { const field = el("div", "pf-field"); field.append(el("dt", "", label), el("dd", "", text(value) || "не указано")); grid.append(field); }); target.append(grid);
  }

  function contextActions(type, item) {
    const panels = { task: "today", client: "cli", decision: item.panel || "decisions", goal: "cc", finance: "fin" };
    const open = button(type === "decision" ? "Открыть очередь" : "Открыть форму", () => openLegacy(panels[type]), true);
    if (type === "decision" && item.danger) open.classList.add("pf-danger-action");
    ui.contextActions.append(open);
    if (type === "decision") ui.contextActions.append(button("Оставить без решения", () => closeContext()));
  }

  function openContext(type, item = {}, trigger = null) {
    if (!["task", "client", "decision", "goal", "finance"].includes(type)) return false;
    closeMobileSidebar(); state.drawerOpen = true; state.drawerReturnFocus = trigger || document.activeElement;
    root.dataset.contextOpen = "true"; root.setAttribute("data-context-open", "true"); ui.drawer.classList.add("is-open"); ui.drawer.inert = false; ui.drawer.setAttribute("aria-hidden", "false"); ui.drawer.dataset.contextType = type;
    ui.drawerKind.textContent = ({ task: "ЗАДАЧА", client: "КЛИЕНТ", decision: "РЕШЕНИЕ", goal: "ЦЕЛЬ", finance: "ФИНАНСЫ" })[type];
    ui.drawerTitle.textContent = text(item.displayTitle || item.title || item.text || item.name || item.note || item.category) || "Детали";
    [ui.details, ui.history, ui.related, ui.contextActions].forEach(node => node.replaceChildren());
    if (type === "task") {
      const overdue = задачаПросрочена(item);
      setFields(ui.details, [["Срок", item.due ? formatDate(item.due) : "не указан"], ["Статус", item.done ? "выполнено" : (item.overdue || overdue) ? "просрочено" : "активно"], ["Создано", item.created ? formatDate(item.created) : "данных нет"]]);
    }
    if (type === "client") setFields(ui.details, [["Этап", item.stage || "не указан"], ["Главная потребность", item.wants || "не указана"], ["Рекомендуемый следующий шаг", item.next_action || clientRecommendation(item)], ["Срок следующего контакта", item.next_action_due || item.nextcall ? formatDate(item.next_action_due || item.nextcall) : "не назначен"], ["Источник шага", item.next_action ? "карточка клиента" : "рекомендация интерфейса; отдельное поле API не передаётся"], ["Последний контакт", item.last_contact || item.last_contact_at ? formatDate(item.last_contact || item.last_contact_at) : "данных нет"], ["Телефон", item.phone || "не указан"], ["Заметка", item.note || "не указана"]]);
    if (type === "decision") setFields(ui.details, [["Что произошло", item.displayTitle || item.title], ["Почему нужно решение", item.why || item.description || "не передано"], ["Доступные варианты", item.choices || "Открыть исходный инструмент и выбрать доступное действие"], ["Последствия", item.consequence || "До явного выбора процесс останется остановленным"], ["Осторожность", item.danger ? "изменение может быть необратимым" : "автоматического повтора нет"], ["Статус", item.status || item.state || "ожидает"]]);
    if (type === "goal") setFields(ui.details, [["Прогресс", String(item.current_value ?? 0) + " из " + String(item.target_value ?? 0) + (item.unit ? " " + item.unit : "")], ["Дедлайн", item.deadline ? formatDate(item.deadline) : "не указан"], ["Прогноз", "недостаточно истории"]]);
    if (type === "finance") setFields(ui.details, [["Сумма", money(item.amount)], ["Тип", item.kind === "income" ? "доход" : "расход"], ["Категория", item.category || "не указана"], ["Дата", formatDate(item.date)]]);
    if (type === "client") {
      const communications = list(item.recent_communication || item.communications);
      if (communications.length) renderList(ui.history, communications, entry => row(text(entry.text || entry.summary) || "Контакт", formatDate(entry.date || entry.created_at), status(text(entry.channel) || "Контакт", "info"), null, "pf-client-row"), "История контактов пуста.");
      else ui.history.append(empty("История и недавние сообщения в текущем API не передаются."));
    }
    else if (item.created_at || item.updated_at || item.created) setFields(ui.history, [["Создано", item.created_at || item.created], ["Обновлено", item.updated_at || "данных нет"]]);
    else ui.history.append(empty("Отдельная история в текущем API не передаётся."));
    if (type === "client" && state.tasks.some(task => Number(task.client_id) === Number(item.id))) {
      renderList(ui.related, state.tasks.filter(task => Number(task.client_id) === Number(item.id)), task => row(text(task.text), task.due ? "Срок: " + formatDate(task.due) : "Без срока", status(task.done ? "Готово" : "Задача", task.done ? "success" : "active"), trigger => openContext("task", task, trigger), "pf-task-row"), "Связанных задач нет.");
    }
    else if (type === "finance" && state.goals.some(goal => normal(goal.category) === "финансы")) setFields(ui.related, [["Финансовая цель", state.goals.find(goal => normal(goal.category) === "финансы").title]]);
    else ui.related.append(empty("Связанные объекты в текущем API не передаются."));
    contextActions(type, item); ui.drawer.scrollTop = 0; syncScrim();
    if (SCRIM_MEDIA.matches) setDrawerBackgroundInert(true);
    ui.drawer.setAttribute("aria-modal", String(SCRIM_MEDIA.matches)); requestAnimationFrame(() => ui.drawerTitle.focus()); return true;
  }

  function setDrawerBackgroundInert(inert) {
    [ui.main, ui.sidebar, ui.mobileNav].filter(Boolean).forEach(node => {
      if (inert) { if (!state.drawerInert.has(node)) state.drawerInert.set(node, node.inert); node.inert = true; }
      else if (state.drawerInert.has(node)) node.inert = state.drawerInert.get(node);
    });
    if (!inert) state.drawerInert.clear();
  }

  function closeContext(options = {}) {
    if (!state.drawerOpen) return false;
    const restoreFocus = options.restoreFocus !== false; state.drawerOpen = false; setDrawerBackgroundInert(false);
    root.dataset.contextOpen = "false"; root.setAttribute("data-context-open", "false"); ui.drawer.classList.remove("is-open"); ui.drawer.setAttribute("aria-hidden", "true"); ui.drawer.setAttribute("aria-modal", "false"); ui.drawer.inert = true; syncScrim();
    const target = state.drawerReturnFocus; state.drawerReturnFocus = null;
    if (restoreFocus) {
      const fallback = document.querySelector(`[data-pf-view="${state.activeView}"]`) || ui.title;
      const focusTarget = target && document.contains(target) && !target.closest("[inert]") ? target : fallback;
      if (focusTarget) requestAnimationFrame(() => focusTarget.focus());
    }
    return true;
  }

  function openLegacy(panel, options) {
    const returnFocus = state.drawerOpen ? state.drawerReturnFocus : null;
    closeContext({ restoreFocus: false }); closeMobileSidebar();
    if (returnFocus && document.contains(returnFocus) && !returnFocus.closest("[inert]")) returnFocus.focus();
    const registry = window.JarvisPanels;
    if (registry && typeof registry[panel] === "function") { registry[panel](options); return true; }
    return false;
  }

  function openGoalForm() {
    if (!openLegacy("cc")) return false;
    requestAnimationFrame(() => document.getElementById("cc-goal-add")?.click()); return true;
  }

  function setSidebarCollapsed(collapsed) {
    root.dataset.sidebarCollapsed = String(Boolean(collapsed)); ui.sidebarToggle.setAttribute("aria-expanded", String(!collapsed));
    const copy = ui.sidebarToggle.querySelector(".pf-toggle-copy"); if (copy) copy.textContent = collapsed ? "Развернуть" : "Свернуть";
    try { localStorage.setItem(SIDEBAR_KEY, String(Boolean(collapsed))); } catch (_error) {}
  }

  function openMobileSidebar(trigger = document.activeElement) {
    state.mobileReturnFocus = trigger;
    [ui.main, ui.mobileNav].filter(Boolean).forEach(node => { if (!state.mobileInert.has(node)) state.mobileInert.set(node, node.inert); node.inert = true; });
    state.mobileSidebarOpen = true; root.dataset.mobileSidebarOpen = "true"; ui.sidebar.classList.add("is-open", "is-mobile-open"); ui.mobileMenu.setAttribute("aria-expanded", "true"); ui.mobileMore?.setAttribute("aria-expanded", "true"); syncScrim(); requestAnimationFrame(() => ui.sidebar.querySelector("[data-pf-view]")?.focus());
  }
  function closeMobileSidebar({ restoreFocus = false } = {}) {
    if (!state.mobileSidebarOpen) return;
    state.mobileSidebarOpen = false; root.dataset.mobileSidebarOpen = "false"; ui.sidebar.classList.remove("is-open", "is-mobile-open"); ui.mobileMenu.setAttribute("aria-expanded", "false"); ui.mobileMore?.setAttribute("aria-expanded", "false");
    state.mobileInert.forEach((value, node) => { node.inert = value; }); state.mobileInert.clear(); syncScrim();
    const target = state.mobileReturnFocus; state.mobileReturnFocus = null;
    if (restoreFocus) requestAnimationFrame(() => (target && document.contains(target) && !target.closest("[inert]") ? target : ui.mobileMenu)?.focus());
  }
  function syncScrim() { const visible = state.drawerOpen ? SCRIM_MEDIA.matches : state.mobileSidebarOpen && MOBILE_MEDIA.matches; ui.scrim.hidden = !visible; ui.scrim.classList.toggle("is-open", visible); }

  function focusTrap(event, container) {
    const focusable = [...container.querySelectorAll('button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])')].filter(node => !node.hidden && !node.closest("[hidden],[inert]") && node.getClientRects().length > 0 && getComputedStyle(node).visibility !== "hidden");
    if (!focusable.length) return event.preventDefault(); const first = focusable[0], last = focusable[focusable.length - 1];
    if (!focusable.includes(document.activeElement)) { event.preventDefault(); (event.shiftKey ? last : first).focus(); return; }
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  }

  async function prepareCommandSearch() {
    if (state.commandPrepared) return true; if (state.commandPromise) return state.commandPromise;
    state.commandPromise = Promise.allSettled([readJSON("/api/clients"), readJSON("/api/tasks?include_done=1", { ttl: 0 })]).then(results => {
      const clients = fulfilled(results[0]); const tasks = fulfilled(results[1]);
      if (clients) state.entityClients = list(clients.clients);
      if (tasks) state.entityTasks = list(tasks.tasks);
      state.commandPrepared = Boolean(clients || tasks);
      if (state.commandPrepared) window.dispatchEvent(new CustomEvent(COMMANDS_READY_EVENT));
      return state.commandPrepared;
    }).finally(() => { state.commandPromise = null; }); return state.commandPromise;
  }

  async function refreshDecisionCount() {
    const results = await Promise.allSettled([readJSON("/api/actions", { ttl: 0 }), readJSON("/api/outbox", { ttl: 0 }), readJSON("/api/workflow/status", { ttl: 0 })]);
    state.decisions = collectDecisions(fulfilled(results[0]) || {}, fulfilled(results[1]) || {}, fulfilled(results[2]) || {});
    updateCounts(undefined, state.decisions.length);
    return state.decisions.length;
  }

  function searchEntities(query, options = {}) {
    const q = normal(query); if (!q) return []; const limit = Math.max(1, Math.min(30, Number(options.limit) || 10)); const output = [];
    (state.entityClients.length ? state.entityClients : state.clients).forEach(item => { if (normal([item.name, item.phone, item.wants, item.stage, item.nextcall].join(" ")).includes(q)) output.push({ id: "entity-client-" + item.id, kind: "client", icon: "К", label: text(item.name) || "Клиент", note: [text(item.stage), text(item.nextcall) ? "контакт " + item.nextcall : "следующий контакт не назначен"].filter(Boolean).join(" · "), entity: { type: "client", record: item } }); });
    (state.entityTasks.length ? state.entityTasks : state.tasks).forEach(item => { if (normal([item.text, item.due].join(" ")).includes(q)) output.push({ id: "entity-task-" + item.id, kind: "task", icon: "З", label: text(item.text) || "Задача", note: item.done ? "Выполнено" : text(item.due) ? "Срок " + item.due : "Без срока", entity: { type: "task", record: item } }); });
    return output.slice(0, limit);
  }

  function runCommand(command, payload = {}) {
    const id = typeof command === "string" ? command : command?.id; if (!id) return false;
    if (payload.entity?.type && payload.entity?.record) { navigate(payload.entity.type === "client" ? "clients" : "tasks", { focus: false }).then(() => openContext(payload.entity.type, payload.entity.record, payload.returnFocus)); return true; }
    if (id.startsWith("navigate-")) { const view = id.slice(9); if (!VIEW_META[view]) return false; navigate(view, { focus: false, query: payload.query }); return true; }
    if (id === "add-task") { const opened = openLegacy("today"); if (opened) window.setTimeout(() => document.getElementById("day-add-text")?.focus(), 80); return opened; }
    if (id === "add-finance") { const opened = openLegacy("fin"); if (opened) window.setTimeout(() => document.getElementById("f-amount")?.focus(), 80); return opened; }
    if (id === "create-goal") return openGoalForm();
    if (id === "open-decisions") { navigate("decisions"); return true; } if (id === "ask-jarvis") return openLegacy("chat", payload);
    if (id === "open-settings") { navigate("settings"); return true; }
    if (id === "search-clients") { navigate("clients", { focus: false, focusSearch: true }).then(() => ui.view.querySelector("[data-client-search]")?.focus()); return true; }
    if (id === "search-tasks") { navigate("tasks", { focus: false, focusSearch: true }).then(() => ui.view.querySelector("[data-task-search]")?.focus()); return true; }
    return false;
  }

  function bind() {
    document.querySelectorAll("[data-pf-view]").forEach(item => item.addEventListener("click", event => { event.preventDefault(); navigate(item.dataset.pfView); }));
    document.querySelectorAll(".pf-nav").forEach(nav => nav.addEventListener("keydown", event => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return; const items = [...nav.querySelectorAll("[data-pf-view]")]; if (!items.length) return; event.preventDefault(); const index = Math.max(0, items.indexOf(document.activeElement)); const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length; items[next].focus();
    }));
    ui.sidebarToggle.addEventListener("click", () => setSidebarCollapsed(root.dataset.sidebarCollapsed !== "true"));
    ui.mobileMenu.addEventListener("click", event => state.mobileSidebarOpen ? closeMobileSidebar({ restoreFocus: true }) : openMobileSidebar(event.currentTarget));
    ui.mobileNav?.querySelector("[data-pf-more]")?.addEventListener("click", event => openMobileSidebar(event.currentTarget));
    ui.contextClose.addEventListener("click", () => closeContext());
    ui.scrim.addEventListener("click", () => state.drawerOpen ? closeContext() : closeMobileSidebar({ restoreFocus: true }));
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && state.drawerOpen) { event.preventDefault(); event.stopImmediatePropagation(); closeContext(); return; }
      if (event.key === "Escape" && state.mobileSidebarOpen) { event.preventDefault(); event.stopImmediatePropagation(); closeMobileSidebar({ restoreFocus: true }); return; }
      if (event.key === "Tab" && state.drawerOpen && SCRIM_MEDIA.matches) { focusTrap(event, ui.drawer); return; }
      if (event.key === "Tab" && state.mobileSidebarOpen && MOBILE_MEDIA.matches) { focusTrap(event, ui.sidebar); return; }
      const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "");
      if (!typing && (event.metaKey || event.ctrlKey) && (event.code === "KeyB" || event.key.toLocaleLowerCase() === "b")) { event.preventDefault(); setSidebarCollapsed(root.dataset.sidebarCollapsed !== "true"); }
    }, true);
    MOBILE_MEDIA.addEventListener?.("change", () => { if (!MOBILE_MEDIA.matches) closeMobileSidebar(); syncScrim(); });
    SCRIM_MEDIA.addEventListener?.("change", () => { if (state.drawerOpen) { setDrawerBackgroundInert(SCRIM_MEDIA.matches); ui.drawer.setAttribute("aria-modal", String(SCRIM_MEDIA.matches)); } syncScrim(); });
    window.addEventListener("jarvis:decisions-changed", () => {
      window.JarvisAPI?.invalidate?.("/api/actions"); window.JarvisAPI?.invalidate?.("/api/outbox"); window.JarvisAPI?.invalidate?.("/api/workflow/status");
      if (["today", "decisions"].includes(state.activeView)) navigate(state.activeView, { focus: false });
      else refreshDecisionCount().catch(() => {});
    });
    window.addEventListener("jarvis:legacy-sheet-closed", () => {
      // Формы сохраняют через несколько существующих API. После закрытия
      // перечитываем сервер, иначе успешная запись невидима до перезагрузки.
      ["/api/tasks", "/api/clients", "/api/day/overview", "/api/finance",
        "/api/goals", "/api/personality", "/api/diary"].forEach(path => window.JarvisAPI?.invalidate?.(path));
      state.entityClients = []; state.entityTasks = []; state.commandPromise = null;
      const previous = document.activeElement;
      const focusLabel = previous?.getAttribute?.("aria-label") || previous?.textContent;
      navigate(state.activeView, { focus: false }).then(() => {
        const target = [...ui.view.querySelectorAll("button, input")].find(node =>
          (node.getAttribute("aria-label") || node.textContent) === focusLabel);
        (target || ui.title).focus();
      });
    });
  }

  try { setSidebarCollapsed(localStorage.getItem(SIDEBAR_KEY) === "true"); } catch (_error) { setSidebarCollapsed(false); }
  bind();
  window.ProductivityShell = { navigate, runCommand, searchEntities, openContext, closeContext, openLegacy, prepareCommandSearch, commands: COMMANDS.slice() };
  window.dispatchEvent(new CustomEvent(COMMANDS_READY_EVENT));
  window.dispatchEvent(new CustomEvent(READY_EVENT));
  if (!state.started) navigate("today", { focus: false });
})();
