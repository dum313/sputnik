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
    today: ["Сегодня", ""],
    cases: ["Дела", ""],
    handoffs: ["С другого устройства", ""],
    inbox: ["Входящие", "Общая очередь телефона и Mac."],
    decisions: ["Решения", "Действия, ожидающие подтверждения."],
    clients: ["Клиенты", "Контакты и следующие шаги."],
    tasks: ["Задачи", "План и выполненные задачи."],
    finance: ["Финансы", "Доходы, расходы и цели."],
    memory: ["Память", "Поиск по записям и карте знаний."],
    diary: ["Дневник", "Записи и заметки."],
    health: ["Здоровье", "Состояние компонентов Джарвиса."],
    personality: ["Характер", "Режим общения и постоянные черты."],
    skills: ["Навыки", "Подключённые возможности."],
    settings: ["Настройки", "Параметры рабочего пространства."],
  };

  const COMMANDS = [
    { id: "navigate-today" }, { id: "navigate-inbox" }, { id: "navigate-decisions" },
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
    refreshVisibleTasks: null,
    pendingTaskActions: new Set(),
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
    legacyPanel: null, closingForCommand: false,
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
    const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(raw);
    const parsed = new Date(raw.replace(/^(\d{4}-\d{2}-\d{2}) /, "$1T"));
    return Number.isNaN(parsed.getTime()) ? raw : new Intl.DateTimeFormat("ru-RU", {
      day: "2-digit", month: "short", year: "numeric",
      ...(dateOnly ? { timeZone: "UTC" } : {}),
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

  function section(title, id = "") {
    const node = el("section", "pf-section pf-content-section");
    if (id) node.id = id;
    const head = el("div", "pf-section-head");
    const copy = el("div");
    copy.append(el("h2", "", title));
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
        node.hidden = Number(taskCount) === 0;
        node.textContent = String(taskCount);
        node.setAttribute("aria-label", "Активных задач: " + taskCount);
        node.closest("button")?.setAttribute("aria-label", "Задачи — активных: " + taskCount);
      });
    }
    if (Number.isFinite(Number(decisionCount))) updateDecisionCounts(decisionCount);
  }

  function updateDecisionCounts(count, failed = 0) {
    const badge = failed === 3 ? "?" : failed ? count + "+" : String(count);
    const label = failed === 3 ? "Очереди решений недоступны" : failed
      ? "Решений не менее " + count + ". Часть очередей недоступна" : "Ожидающих решений: " + count;
    [ui.decisionCount, ui.mobileDecisionCount].filter(Boolean).forEach(node => {
      node.hidden = count === 0 && !failed;
      node.textContent = badge;
      node.setAttribute("aria-label", label);
      node.closest("button")?.setAttribute("aria-label", "Решения. " + label);
    });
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

  function localModelPanel(isCurrent, inSettings = false) {
    const endpoint = "/api/local-models";
    const panel = section(inSettings ? "Модель для чата" : "Чат");
    panel.node.dataset.localModelSetup = "";
    const message = el("p", "pf-local-model-message");
    message.setAttribute("role", "status");
    const picker = el("div", "pf-local-model-picker");
    picker.id = "pf-local-model-picker";
    picker.hidden = !inSettings;
    const toggle = button("Выбрать модель", () => {
      picker.hidden = !picker.hidden;
      updateControls();
    });
    toggle.setAttribute("aria-controls", picker.id);
    if (!inSettings) {
      panel.actions.append(button("Открыть чат", () => openLegacy("chat")), toggle);
    }
    const field = el("label", "pf-local-model-field");
    const select = el("select");
    field.append(el("span", "", "Модель для чата"), select);
    const detail = el("p", "pf-local-model-detail");
    const hints = el("div", "pf-local-model-hints");
    const actions = el("div", "pf-actions");
    const save = button("Сохранить выбор", choose);
    const reload = button("Проверить снова", refresh);
    actions.append(save, reload);
    picker.append(field, detail, hints, actions);
    panel.body.append(message, picker);

    let data = null;
    let options = [];
    let busy = false;

    function selectedOption() {
      return options.find(option => option.id === select.value);
    }

    function canSave() {
      if (busy || !selectedOption()?.ready) return false;
      if (data.pending_id) return select.value !== data.pending_id;
      return select.value !== data.current_id || data.preference_saved === false || Boolean(data.unavailable_saved_label);
    }

    function describe(option) {
      const backend = option.backend === "mlx" ? "MLX" : "LM Studio";
      let readiness = "Готова к подключению";
      if (option.ready && option.id === data.current_id) readiness = "Используется";
      else if (option.unavailable_reason === "load_failed") readiness = "Ошибка запуска";
      else if (!option.ready) readiness = option.unavailable_reason === "offline_required"
        ? "Нужен локальный режим" : "Найден файл";
      const labels = [backend, readiness];
      if (option.id === data.pending_id) labels.push("Выбрана для перезапуска");
      if (option.id === data.recommended_id) labels.push("Рекомендуемая");
      return labels.join(" · ");
    }

    function updateControls() {
      const selected = selectedOption();
      field.hidden = options.length === 0;
      detail.hidden = !selected;
      detail.textContent = selected ? selected.label + " · " + describe(selected) : "";
      save.hidden = !options.some(option => option.ready);
      // aria-disabled оставляет фокус на кнопке во время запроса и после записи.
      save.setAttribute("aria-disabled", String(!canSave()));
      reload.setAttribute("aria-disabled", String(busy));
      select.disabled = busy || !options.some(option => option.ready);
      toggle.textContent = picker.hidden
        ? (data?.current_id || data?.pending_id ? "Сменить модель" : "Выбрать модель")
        : "Скрыть список";
      toggle.setAttribute("aria-expanded", String(!picker.hidden));
    }

    function render(snapshot) {
      data = snapshot;
      options = list(data.options).filter(option => option?.id && option.label);
      const previous = select.value;
      const pending = options.find(option => option.id === data.pending_id);
      const current = options.find(option => option.ready && option.id === data.current_id);
      const ready = options.filter(option => option.ready);
      const selected = [previous, data.pending_id, data.current_id, data.recommended_id]
        .find(id => ready.some(option => option.id === id));
      const placeholder = el("option", "", "Нет доступной модели");
      placeholder.value = "";
      placeholder.disabled = true;
      const elements = options.map(option => {
        const item = el("option", "", option.label + " · " + describe(option));
        item.value = option.id;
        item.disabled = !option.ready;
        return item;
      });
      select.replaceChildren(...(ready.length ? elements : [placeholder, ...elements]));
      select.value = selected || ready[0]?.id || "";
      hints.replaceChildren();
      const unavailable = options.filter(option => !option.ready);
      const offlineRequired = unavailable.some(option => option.unavailable_reason === "offline_required");
      if (offlineRequired) hints.append(el("p", "", "Для выбора локальной модели запусти Джарвиса в локальном режиме."));
      else {
        const failedMlx = unavailable.filter(option => option.unavailable_reason === "load_failed");
        if (failedMlx.length) hints.append(el("p", "", failedMlx.map(option => option.label).join(", ")
          + " · MLX. Не удалось загрузить модель. Проверь её файлы и перезапусти Джарвиса."));
        const mlx = unavailable.filter(option => option.backend === "mlx" && option.unavailable_reason !== "load_failed");
        const studio = unavailable.filter(option => option.backend === "lmstudio");
        if (mlx.length) {
          const note = el("p");
          note.append(mlx.map(option => option.label).join(", ") + " · MLX. На Mac с Apple Silicon установи зависимости в папке Джарвиса командой ",
            el("code", "", ".venv/bin/python3 -m pip install -r requirements_runtime.txt"), ". Затем обнови список.");
          hints.append(note);
        }
        if (studio.length) {
          hints.append(el("p", "", studio.map(option => option.label).join(", ")
            + " · LM Studio. Открой модель в LM Studio, запусти локальный сервер и обнови список."));
        }
      }
      if (!options.length && !data.lmstudio_error) hints.append(el("p", "", "Если модель установлена в LM Studio, запусти её локальный сервер и обнови список."));
      if (data.running_without_files && !data.pending_id) {
        message.textContent = "Используется " + data.running_without_files + ". Файлы модели больше не найдены на диске.";
      } else if (data.unavailable_saved_label || (data.pending_id && !pending?.ready && !data.lmstudio_error)) {
        const label = text(data.unavailable_saved_label) || text(pending?.label);
        message.textContent = (current ? "Используется " + current.label + ". " : "")
          + "Сохранённая модель" + (label ? " «" + label + "»" : "") + " сейчас недоступна.";
      } else if (pending?.ready) {
        message.textContent = (pending.label ? pending.label + " — выбрана" : "Модель выбрана") + ", применится после перезапуска.";
      } else if (current) {
        message.textContent = "Используется " + current.label + ".";
      } else if (data.lmstudio_error && !ready.length) {
        message.textContent = "";
      } else if (!options.length) {
        message.textContent = "Модели не найдены.";
      } else {
        message.textContent = ready.length ? "Для чата можно выбрать модель." : "Файлы найдены. Требуется настройка.";
      }
      if (data.lmstudio_error) {
        message.textContent = [message.textContent, "Не удалось обновить список LM Studio."].filter(Boolean).join(" ");
      }
      updateControls();
    }

    async function refresh() {
      if (busy || !isCurrent()) return;
      busy = true;
      message.textContent = "Ищу модели…";
      updateControls();
      try {
        const snapshot = await readJSON(endpoint, { ttl: 0, force: true, timeoutMs: 4500 });
        if (!snapshot?.ok || !Array.isArray(snapshot.options)) throw new Error();
        if (isCurrent()) render(snapshot);
      } catch (_error) {
        if (isCurrent()) message.textContent = "Не удалось обновить список.";
      } finally {
        busy = false;
        if (isCurrent()) updateControls();
      }
    }

    async function choose() {
      if (!canSave() || !isCurrent()) return;
      const id = select.value;
      busy = true;
      message.textContent = "Сохраняю выбор…";
      updateControls();
      try {
        const result = await window.JarvisAPI.requestJSON(endpoint, { method: "POST", body: JSON.stringify({ id }), timeoutMs: 4500 });
        if (!result?.ok) throw new Error();
        if (!isCurrent()) return;
        const change = result.restart_required
          ? { pending_id: id }
          : { pending_id: null, current_id: id, status: "ready" };
        render({ ...data, ...change, preference_saved: true, unavailable_saved_label: null });
        if (!result.restart_required) message.textContent = "Выбор сохранён. " + message.textContent;
      } catch (error) {
        if (isCurrent()) message.textContent = text(error?.data?.error) || "Не удалось сохранить выбор модели. Попробуй ещё раз.";
      } finally {
        busy = false;
        if (isCurrent()) updateControls();
      }
    }

    select.addEventListener("change", updateControls);
    refresh();
    return panel.node;
  }

  function quickTaskForm(onSaved) {
    const form = el("form", "pf-quick-task");
    form.noValidate = true;
    const label = el("label", "pf-quick-label", "Что нужно сделать?");
    const input = el("input");
    label.htmlFor = input.id = "pf-quick-task-input";
    input.type = "text";
    input.autocomplete = "off";
    input.placeholder = "Название задачи и необязательный срок";

    const submit = el("button", "pf-button pf-primary-action", "Добавить задачу");
    submit.type = "submit";
    submit.addEventListener("click", event => {
      if (event.detail && !input.value.trim()) {
        event.preventDefault();
        input.focus();
      }
    });
    const line = el("div", "pf-quick-line");
    line.append(input, submit);

    const preview = el("p", "pf-quick-preview");
    preview.id = "pf-quick-preview";
    preview.setAttribute("aria-live", "polite");
    const feedback = el("p", "pf-quick-feedback");
    feedback.id = "pf-quick-feedback";
    feedback.setAttribute("role", "status");
    input.setAttribute("aria-describedby", preview.id + " " + feedback.id);

    const editor = el("div", "pf-quick-editor");
    editor.id = "pf-quick-due-editor";
    const date = el("input"), time = el("input");
    date.type = "date";
    date.min = "1000-01-01";
    date.max = "9999-12-31";
    time.type = "time";
    for (const [caption, control] of [["Дата", date], ["Время (по желанию)", time]]) {
      const field = el("label", "", caption);
      field.append(control);
      editor.append(field);
    }
    const controls = el("div", "pf-quick-controls");
    const edit = button("Изменить срок", () => {
      editor.hidden = false;
      draw();
      date.focus();
    });
    edit.setAttribute("aria-controls", editor.id);
    const remove = button("Убрать срок", () => {
      editor.hidden = true;
      draft = { ...draft, due: null, clarification: "" };
      input.value = draft.text;
      date.value = time.value = "";
      feedback.textContent = "";
      draw();
      input.focus();
    });
    controls.append(edit, remove);
    form.append(label, line, preview, controls, editor, feedback);

    let draft = null, pending = null, timer, busy = false;
    let lastPayload = "", requestId = "";
    const setFeedback = (message, error = false) => {
      feedback.textContent = message;
      feedback.dataset.error = String(error);
    };
    const dueValue = () => editor.hidden ? draft?.due : date.value + (time.value ? " " + time.value : "");
    const needsDate = () => !editor.hidden && (!date.value || !date.validity.valid || !time.validity.valid);
    function draw() {
      submit.textContent = input.value.trim() ? "Сохранить" : "Добавить задачу";
      controls.hidden = !draft;
      if (!draft) editor.hidden = true;
      edit.textContent = draft?.due ? "Изменить срок" : "Указать срок";
      edit.hidden = !editor.hidden;
      remove.hidden = editor.hidden && !draft?.due;
      edit.setAttribute("aria-expanded", String(!editor.hidden));
      preview.textContent = "";
      if (!draft) return;
      const due = dueValue();
      let schedule = "Без срока";
      if (needsDate()) schedule = draft.clarification || "Укажите дату";
      else if (due) {
        const [day, clock] = due.split(" ");
        schedule = "Срок " + day.split("-").reverse().join(".") + (clock ? " в " + clock : "");
        if (задачаПросрочена({ due })) schedule += " · срок уже прошёл";
      }
      preview.textContent = (draft.text ? "«" + draft.text + "» · " : "Введите название задачи. ") + schedule;
    }

    function getDraft() {
      if (!form.isConnected) return Promise.resolve(null);
      if (draft) return Promise.resolve(draft);
      if (pending) return pending;
      const request = window.JarvisAPI.requestJSON("/api/tasks/preview", {
        method: "POST", body: JSON.stringify({ text: input.value }),
      }).then(result => {
        if (request !== pending || !form.isConnected) return null;
        draft = result;
        const [day = "", clock = ""] = (result.due || "").split(" ");
        date.value = day;
        time.value = clock;
        editor.hidden = !result.clarification;
        draw();
        return result;
      }).catch(() => {
        if (request === pending) setFeedback("Не удалось проверить срок. Повторите сохранение.", true);
        return null;
      }).finally(() => { if (request === pending) pending = null; });
      pending = request;
      return request;
    }

    function resetPreview() {
      clearTimeout(timer);
      pending = draft = null;
      setFeedback("");
      draw();
    }
    input.addEventListener("input", () => {
      resetPreview();
      if (input.value.trim()) timer = setTimeout(getDraft, 160);
    });
    for (const control of [date, time]) control.addEventListener("input", () => {
      if (!needsDate()) {
        // Сохраняем исправление в самой строке: следующая правка названия
        // должна разобрать выбранный срок, включая отсутствие времени.
        input.value = draft.text + " " + dueValue();
      }
      setFeedback("");
      draw();
    });
    form.addEventListener("keydown", event => {
      if (event.key === "Enter" && (event.repeat || event.isComposing)) event.preventDefault();
    });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (busy) return;
      if (!input.value.trim()) {
        setFeedback("Введите название задачи.", true);
        input.focus();
        return;
      }
      busy = true;
      submit.disabled = true;
      clearTimeout(timer);
      const reviewed = Boolean(draft);
      let saved = null;
      try {
        const item = await getDraft();
        if (!item || !form.isConnected) return;
        if (!item.text) {
          setFeedback("Введите название задачи перед сроком.", true);
          input.focus();
          return;
        }
        if (needsDate()) {
          setFeedback(item.clarification || "Проверьте дату и время.", true);
          (!date.value || !date.validity.valid ? date : time).focus();
          return;
        }
        if (!reviewed && item.due) {
          setFeedback("Проверьте срок и нажмите Enter для сохранения.");
          input.focus();
          return;
        }
        input.readOnly = date.readOnly = time.readOnly = true;
        edit.disabled = remove.disabled = true;
        setFeedback("Сохраняю…");
        const payload = { text: item.text, due: dueValue() || "" };
        const serialized = JSON.stringify(payload);
        if (serialized !== lastPayload) {
          requestId = window.crypto.randomUUID();
          lastPayload = serialized;
        }
        const result = await window.JarvisAPI.requestJSON("/api/tasks", {
          method: "POST", body: JSON.stringify({ ...payload, request_id: requestId }),
        });
        if (!result.ok || !result.entry?.id) throw new Error("save");
        lastPayload = requestId = "";
        input.value = "";
        resetPreview();
        setFeedback("Задача добавлена.");
        window.JarvisAPI.invalidate("/api/tasks");
        window.JarvisAPI.invalidate("/api/day/overview");
        window.dispatchEvent(new CustomEvent("jarvis:data-changed", {
          detail: { entity: "task", action: "add", id: result.entry.id },
        }));
        saved = result.entry;
      } catch (error) {
        setFeedback(error.status === 409 ? error.message : "Не удалось сохранить задачу. Повторите сохранение.", true);
      } finally {
        busy = false;
        submit.disabled = edit.disabled = remove.disabled = false;
        input.readOnly = date.readOnly = time.readOnly = false;
        if (form.isConnected && document.activeElement === document.body) input.focus();
      }
      if (saved) {
        try { await onSaved(saved); }
        catch (_error) { setFeedback("Задача добавлена. Не удалось обновить план дня.", true); }
      }
    });
    draw();
    return form;
  }

  function dayScheduleForm() {
    const panel = el("details", "pf-schedule");
    panel.append(el("summary", "", "Распланировать день"));
    const form = el("form");
    const field = (label, control) => {
      const wrapper = el("label", "", label);
      wrapper.append(control);
      return wrapper;
    };
    const until = el("input");
    until.type = "time"; until.value = "18:00"; until.required = true;
    const source = el("select");
    source.add(new Option("Основной Google Календарь", "calendar"));
    source.add(new Option("Укажу встречи вручную", "manual"));
    const intervals = el("input");
    intervals.placeholder = "09:00–10:00, 14:30–15:00";
    const manual = field("Занятые часы (пусто, если встреч нет)", intervals);
    manual.hidden = true;
    const choices = el("div", "pf-schedule-choices");
    const submit = el("button", "pf-button pf-primary-action", "Подобрать окна");
    submit.type = "submit"; submit.disabled = true;
    const result = el("div");
    result.setAttribute("aria-live", "polite");
    form.append(field("До какого времени (Красноярск)", until), field("Занятость", source),
                manual, choices, submit, result);
    panel.append(form);
    let generation = 0;
    let taskState;
    const invalidate = () => {
      generation++;
      result.replaceChildren();
      submit.disabled = !choices.querySelector("input:checked");
    };
    source.addEventListener("change", () => { manual.hidden = source.value !== "manual"; invalidate(); });
    form.addEventListener("input", invalidate);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const tasks = [...choices.children].filter(node => node.querySelector("input:checked")).map(node => ({
        id: Number(node.dataset.id), minutes: Number(node.querySelector('[type="number"]').value),
      }));
      const request = { until: until.value, tasks };
      if (source.value === "manual") {
        const parts = intervals.value.trim() ? intervals.value.split(/[,;\n]/) : [];
        const ranges = parts.map(part => /^\s*(\d\d:\d\d)\s*[-–—]\s*(\d\d:\d\d)\s*$/.exec(part));
        if (ranges.some(range => !range)) {
          result.replaceChildren(empty("Введи занятое время в формате 09:00–10:00, 14:30–15:00.", true));
          return;
        }
        request.manual_busy = ranges.map(range => ({ start: range[1], end: range[2] }));
      }
      const token = ++generation;
      submit.disabled = true;
      result.replaceChildren(empty("Подбираю свободные окна…"));
      try {
        const plan = await window.JarvisAPI.requestJSON("/api/day/schedule", {
          method: "POST", body: JSON.stringify(request), timeoutMs: 30000,
        });
        if (generation !== token || !panel.isConnected) return;
        result.replaceChildren(el("p", "pf-source-note", plan.source === "manual"
          ? "Предпросмотр по указанным вручную встречам." : "Предпросмотр по основному Google Календарю."));
        for (const slot of plan.scheduled) {
          result.append(row(slot.text, slot.start.slice(11, 16) + "–" + slot.end.slice(11, 16)));
        }
        if (plan.unscheduled.length) result.append(el("h3", "", "Не помещаются"));
        for (const task of plan.unscheduled) {
          const line = row(task.text, task.reason);
          const move = button("На завтра", () => runTaskAction(task, "tomorrow", move));
          line.append(move); result.append(line);
        }
      } catch (error) {
        if (generation === token) result.replaceChildren(empty((error.message || "План недоступен.") +
          (source.value === "calendar" ? " Можно указать встречи вручную." : ""), true));
      } finally {
        if (generation === token) submit.disabled = false;
      }
    });
    function update(overview) {
      const tasks = list(overview?.timeline).filter(task => !task.done && ["overdue", "today", "undated"].includes(task.bucket));
      const signature = JSON.stringify([Boolean(overview), tasks.map(task => [task.id, task.text, task.due])]);
      if (signature === taskState) return;
      taskState = signature;
      const previous = new Map([...choices.querySelectorAll("[data-id]")].map(node =>
        [node.dataset.id, [node.querySelector('[type="checkbox"]').checked, node.querySelector('[type="number"]').value]]));
      choices.replaceChildren();
      for (const task of tasks) {
        const item = el("div", "pf-schedule-choice");
        item.dataset.id = String(task.id);
        const saved = previous.get(item.dataset.id);
        const check = el("input"); check.type = "checkbox"; check.checked = saved ? saved[0] : true;
        const name = el("label"); name.append(check, document.createTextNode(" " + task.text));
        const minutes = el("input"); minutes.type = "number"; minutes.min = "1"; minutes.max = "480";
        minutes.value = saved ? saved[1] : "30"; minutes.required = true; minutes.disabled = !check.checked;
        minutes.setAttribute("aria-label", "Длительность в минутах: " + task.text);
        check.addEventListener("change", () => { minutes.disabled = !check.checked; });
        item.append(name, field("мин", minutes)); choices.append(item);
      }
      if (!tasks.length) choices.append(empty(overview ? "На сегодня нет задач для распределения." : "Нужен список задач."));
      invalidate();
    }
    return { panel, update };
  }

  async function renderToday(token) {
    const active = () => token === state.navToken && state.activeView === "today";
    const now = section("Сейчас", "pf-now-section");
    const today = section("План дня", "pf-today-section");
    const decisions = section("Требуют решения", "pf-decisions-section");
    const clients = section("Клиенты без следующего шага", "pf-clients-section");
    const goal = section("Главная цель", "pf-goal-section");
    now.node.classList.add("pf-now");
    now.actions.append(button("Дела", () => navigate("cases")));
    now.actions.append(button("С другого устройства", () => navigate("handoffs")));
    now.actions.append(button("К ближайшей встрече", () => openLegacy("meeting")));
    const nextTask = el("div");
    const form = quickTaskForm(refreshAfterTaskChange);
    const schedule = dayScheduleForm();
    now.body.append(nextTask, taskActionNotice(), form, schedule.panel);
    [today, decisions, clients, goal].forEach(block => { block.node.hidden = true; });
    today.actions.append(button("Все задачи", () => navigate("tasks")));
    decisions.actions.append(button("Открыть все", () => navigate("decisions")));
    clients.actions.append(button("Все клиенты", () => navigate("clients")));
    goal.actions.append(button("Управлять целями", () => openGoalForm()));
    ui.view.replaceChildren(now.node, today.node, localModelPanel(active), decisions.node, clients.node, goal.node);
    for (const pulse of [ui.overduePulse, ui.decisionPulse, ui.clientPulse, ui.financePulse, ui.healthPulse]) {
      pulse.hidden = true;
    }

    let overviewData = null;
    let calendarData = null;
    let overviewSettled = false;
    let calendarSettled = false;
    let calendarFailed = false;
    const focusReasons = {
      overdue: "Срок уже прошёл — это ближайшее обязательство.",
      next_today: "Это ближайший срок на сегодня.",
      undated: "Первая активная задача без срока.",
      next_upcoming: "Ближайшая запланированная задача.",
    };

    const drawNow = () => {
      if (!active()) return;
      const focus = overviewData?.focus;
      nextTask.replaceChildren();
      if (focus) {
        const reason = focusReasons[text(focus.reason)] || "Первая задача в плане.";
        const detail = focus.due ? formatDate(focus.due) + " · " + reason : reason;
        const focusRow = row(text(focus.text) || "Задача", detail, status(focus.overdue ? "Просрочено" : "В плане", focus.overdue ? "overdue" : "active"), trigger => openContext("task", focus, trigger), "pf-task-row");
        nextTask.append(taskWithActions(focus, focusRow));
      } else if (!overviewData) {
        nextTask.append(empty("Не удалось загрузить план. Можно добавить задачу.", true));
      } else {
        nextTask.append(el("p", "pf-first-task", "Добавьте задачу, чтобы начать план на день. Для этого модель не нужна."));
      }
    };

    const drawToday = () => {
      if (!active()) return;
      if (!overviewSettled && !calendarSettled) return;
      const day = overviewData?.date || currentDate();
      const todayTasks = list(overviewData?.timeline).filter(item => !item.done && ["overdue", "today"].includes(item.bucket));
      const events = list(calendarData?.events).filter(item => datePart(item.start) === day);
      const combined = [...todayTasks.map(item => ({ kind: "task", item })), ...events.map(item => ({ kind: "event", item }))];
      const completed = Number(overviewData?.summary?.completed_today) || list(overviewData?.timeline).filter(item => item.done).length;
      today.node.hidden = !(combined.length || completed || (overviewSettled && !overviewData) || calendarFailed);
      renderList(today.body, combined.slice(0, 6), entry => entry.kind === "task"
        ? taskWithActions(entry.item, row(text(entry.item.text), entry.item.due ? "Срок: " + formatDate(entry.item.due) : "Срок не указан", status(entry.item.overdue ? "Просрочено" : "Задача", entry.item.overdue ? "overdue" : "active"), trigger => openContext("task", entry.item, trigger), "pf-task-row"))
        : row(text(entry.item.title), "Календарь: " + formatDate(entry.item.start), status("К встрече", "info"), () => openLegacy("meeting", { id: entry.item.id, source: "google" }), "pf-calendar-row"),
      пустойПланДня(overviewSettled, calendarSettled, Boolean(overviewData), calendarFailed));
      if (combined.length && overviewSettled && !overviewData) today.body.append(empty("План задач недоступен; показаны только доступные события календаря.", true));
      if (combined.length > 6) today.body.append(el("p", "pf-source-note", "Ещё " + (combined.length - 6) + " пунктов доступны в разделе «Задачи»."));
      if (completed) {
        const disclosure = el("details", "pf-completed-disclosure");
        disclosure.append(el("summary", "", "Выполнено сегодня: " + completed));
        const completedRows = el("div"); disclosure.append(completedRows);
        renderList(completedRows, list(overviewData.timeline).filter(item => item.done), item => row(text(item.text), item.completed_at ? "Готово: " + formatDate(item.completed_at) : "Выполнено сегодня", status("Готово", "success"), trigger => openContext("task", item, trigger), "pf-task-row"), "Подробности выполненных задач не переданы.");
        today.body.append(disclosure);
      }
    };

    let overviewRequest = 0;
    function refreshOverview(afterSave = false) {
      const request = ++overviewRequest;
      return readJSON("/api/day/overview", { ttl: 0, force: true, timeoutMs: 4500 }).then(data => {
        if (!active() || request !== overviewRequest) return;
        overviewData = data; overviewSettled = true; state.overview = data;
        const timeline = list(data?.timeline); state.tasks = timeline;
        const overdue = Number(data?.summary?.overdue) || timeline.filter(item => !item.done && (item.overdue || item.bucket === "overdue")).length;
        updateCounts(data?.summary?.active);
        ui.overduePulse.textContent = "Просрочено: " + overdue;
        ui.overduePulse.hidden = !overdue;
        schedule.update(data);
        drawNow(); drawToday();
      }).catch(() => {
        if (!active() || request !== overviewRequest) return;
        overviewData = null; overviewSettled = true;
        ui.overduePulse.hidden = true;
        schedule.update(null);
        drawNow(); drawToday();
        if (afterSave) throw new Error("Не удалось обновить план");
      });
    }
    state.refreshVisibleTasks = () => refreshOverview(true);
    refreshOverview();

    readJSON("/api/google-calendar/status", { timeoutMs: 4500 }).then(data => {
      if (!active()) return;
      if (!data?.connected) { calendarFailed = true; return; }
      return readJSON("/api/google-calendar/events?days=7", { ttl: 0, timeoutMs: 4500 });
    }).then(data => {
      if (active()) { calendarData = data; calendarSettled = true; drawToday(); }
    }).catch(() => { if (active()) { calendarFailed = true; calendarSettled = true; drawToday(); } });

    const decisionSources = { actions: {}, outbox: {}, workflow: {} };
    let decisionSettled = 0;
    let decisionFailed = 0;
    const drawDecisions = () => {
      if (!active()) return;
      state.decisions = collectDecisions(decisionSources.actions, decisionSources.outbox, decisionSources.workflow);
      updateCounts(undefined, state.decisions.length);
      ui.decisionPulse.textContent = "Решения: " + state.decisions.length;
      ui.decisionPulse.hidden = !state.decisions.length && !decisionFailed;
      decisions.node.hidden = !state.decisions.length && !decisionFailed;
      renderList(decisions.body, state.decisions.slice(0, 4), item => row(item.displayTitle, item.why + " · Последствие: " + item.consequence, status(item.danger ? "Осторожно" : "Решить", item.danger ? "error" : "pending"), trigger => openContext("decision", item, trigger), "pf-decision-row"), decisionSettled === 3 && decisionFailed === 3 ? "Очереди решений сейчас недоступны." : "В доступных очередях нет ожидающих решений.");
      if (decisionFailed) {
        const label = decisionFailed === 3 ? "Решения: недоступно" : "Решения: минимум " + state.decisions.length + " · часть очередей недоступна";
        if (ui.decisionPulse) ui.decisionPulse.textContent = label;
        updateDecisionCounts(state.decisions.length, decisionFailed);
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
      ui.clientPulse.textContent = "Без контакта: " + missing.length;
      ui.clientPulse.hidden = !missing.length;
      clients.node.hidden = !missing.length;
      renderList(clients.body, missing.slice(0, 4), item => row(text(item.name) || "Клиент", "Этап: " + (text(item.stage) || "не указан") + " · последний контакт: " + (text(item.last_contact || item.last_contact_at) ? formatDate(item.last_contact || item.last_contact_at) : "данных нет") + " · сигнал: следующий контакт не назначен; отдельный текст шага API не передаёт · рекомендация: " + clientRecommendation(item), status("Нет контакта", "warning"), trigger => openContext("client", item, trigger), "pf-client-row"), "У всех доступных активных карточек назначен следующий контакт.");
    }).catch(() => { if (active()) { clients.node.hidden = false; clients.body.replaceChildren(empty("Клиентская база сейчас недоступна.", true)); if (ui.clientPulse) ui.clientPulse.textContent = "Без контакта: недоступно"; } });

    readJSON("/api/goals?status=active", { timeoutMs: 4500 }).then(data => {
      if (!active()) return;
      state.goals = list(data?.goals);
      const primary = selectPrimaryGoal(state.goals);
      goal.body.replaceChildren();
      goal.node.hidden = !primary;
      if (!primary) return;
      goal.body.append(goalCard(primary));
    }).catch(() => { if (active()) { goal.node.hidden = false; goal.body.replaceChildren(empty("Цели недоступны.", true)); } });

    readJSON("/api/finance", { ttl: 0, timeoutMs: 4500 }).then(data => {
      if (!active()) return; state.finance = data; const summary = data?.summary;
      ui.financePulse.hidden = !summary?.count;
      ui.financePulse.textContent = "Месяц: " + (summary ? money(summary.balance) : "нет данных");
    }).catch(() => { if (active() && ui.financePulse) ui.financePulse.textContent = "Месяц: недоступно"; });

    readJSON("/api/health", { ttl: 0, timeoutMs: 4500 }).then(data => {
      if (!active()) return; applyHealthState(data);
      ui.healthPulse.hidden = data?.overall !== "error";
    }).catch(() => { if (active()) applyHealthState(null); });
  }

  async function renderDecisions(token) {
    const results = await Promise.allSettled([readJSON("/api/actions", { ttl: 0 }), readJSON("/api/outbox", { ttl: 0 }), readJSON("/api/workflow/status", { ttl: 0 })]);
    if (token !== state.navToken) return;
    state.decisions = collectDecisions(fulfilled(results[0]) || {}, fulfilled(results[1]) || {}, fulfilled(results[2]) || {});
    const failed = results.filter(result => result.status === "rejected").length;
    updateDecisionCounts(state.decisions.length, failed);
    const block = section("Очередь решений");
    renderList(block.body, state.decisions, item => row(item.displayTitle, item.why + " · Последствие: " + item.consequence, status(item.danger ? "Осторожно" : item.source === "action" ? "Подтвердить" : "Остановлено", item.danger ? "error" : item.source === "action" ? "pending" : "blocked"), trigger => openContext("decision", item, trigger), "pf-decision-row"), failed ? "В доступных очередях решений нет." : "Очередь чиста.");
    if (failed) {
      if (!state.decisions.length) block.body.replaceChildren();
      block.body.append(empty(failed === 3 ? "Не удалось загрузить очереди решений." : "Часть очередей решений недоступна.", true));
      block.actions.append(button("Повторить", () => navigate("decisions")));
    }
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
    const block = section("Клиентская база");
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
    if (options.focusSearch && document.activeElement === ui.title) search.focus();
  }

  function taskGroup(task, today) {
    if (task.done) return "completed";
    const due = datePart(task.due);
    if (!due) return "anytime";
    if (due <= today) return "today";
    return "upcoming";
  }

  async function renderTasks(token, options = {}) {
    const block = section("Все задачи"); block.actions.append(button("Добавить задачу", focusQuickTask, true));
    if (window.SputnikRecurrence) block.actions.append(window.SputnikRecurrence.button());
    let requestNumber = 0;
    let loaded = false;
    const filters = el("div", "pf-filter-bar");
    [["today", "Сегодня"], ["upcoming", "Предстоящие"], ["anytime", "Без срока"], ["completed", "Выполнены"]].forEach(([id, label]) => {
      const item = button(label, () => { state.taskFilter = id; draw(); }); item.className = "pf-filter"; item.setAttribute("data-task-filter", id); filters.append(item);
    });
    const search = el("input", "pf-search-input"); search.type = "search"; search.placeholder = "Поиск задач…"; search.setAttribute("data-task-search", ""); search.setAttribute("aria-label", "Поиск задач");
    const resultsBox = el("div"); block.body.append(filters, search, taskActionNotice(), resultsBox);
    const draw = () => {
      filters.querySelectorAll("[data-task-filter]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.taskFilter === state.taskFilter)));
      if (!loaded) return;
      const q = normal(search.value);
      const today = currentDate();
      const filtered = state.tasks.filter(item => taskGroup(item, today) === state.taskFilter && (!q || normal(item.text).includes(q)));
      renderList(resultsBox, filtered, item => {
        const overdue = задачаПросрочена(item);
        const blocked = item.blocked || text(item.status) === "blocked";
        const label = item.done ? "Выполнено" : blocked ? "Заблокировано" : overdue ? "Просрочено" : item.due ? formatDate(item.due) : "Без срока";
        const taskRow = row(text(item.text), blocked ? "Причина: " + (text(item.blocked_reason || item.reason) || "не указана") : item.due ? "Срок: " + formatDate(item.due) : "Срок не указан", status(label, item.done ? "success" : blocked ? "blocked" : overdue ? "overdue" : "active"), trigger => openContext("task", item, trigger), "pf-task-row");
        return taskWithActions(item, taskRow);
      }, "В этой группе задач нет.");
    };
    async function refreshTasks() {
      const request = ++requestNumber;
      try {
        const data = await readJSON("/api/tasks?include_done=1", { ttl: 0, force: true });
        if (token !== state.navToken || request !== requestNumber) return;
        state.tasks = list(data.tasks);
        state.entityTasks = state.tasks.slice();
        updateCounts(state.tasks.filter(item => !item.done).length);
        loaded = true;
        draw();
      } catch (_error) {
        if (token !== state.navToken || request !== requestNumber) return;
        loaded = false;
        ui.taskCount.hidden = false;
        ui.taskCount.textContent = "?";
        ui.taskCount.setAttribute("aria-label", "Число задач неизвестно");
        ui.taskCount.closest("button")?.setAttribute("aria-label", "Задачи. Число задач неизвестно");
        const retry = button("Повторить", async () => {
          retry.disabled = true;
          await refreshTasks();
          if (token === state.navToken && document.activeElement === document.body) {
            (loaded ? search : resultsBox.querySelector("button"))?.focus();
          }
        });
        resultsBox.replaceChildren(empty("Не удалось загрузить задачи.", true), retry);
        return false;
      }
    }
    state.refreshVisibleTasks = refreshTasks;
    resultsBox.append(empty("Загружаю задачи…"));
    search.addEventListener("input", draw);
    draw();
    ui.view.replaceChildren(block.node);
    await refreshTasks();
    if (token === state.navToken && options.focusSearch && document.activeElement === ui.title) search.focus();
  }

  function taskActionNotice() {
    const notice = el("p", "pf-task-feedback");
    notice.setAttribute("role", "status");
    return notice;
  }

  function taskWithActions(item, taskRow) {
    if (!item.id || item.done) return taskRow;
    const group = el("div", "pf-inline-actions");
    group.dataset.taskId = String(item.id);
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "Действия с задачей «" + text(item.text) + "»");
    for (const [action, label] of [["complete", "Готово"], ["tomorrow", "На завтра"]]) {
      const control = button(label, () => runTaskAction(item, action, control));
      control.disabled = state.pendingTaskActions.has(group.dataset.taskId);
      group.append(control);
    }
    const wrap = el("div", "pf-task-action-row");
    wrap.append(taskRow, group);
    return wrap;
  }

  function setTaskPending(id, pending) {
    if (pending) state.pendingTaskActions.add(id);
    else state.pendingTaskActions.delete(id);
    ui.view.querySelectorAll(".pf-inline-actions[data-task-id]").forEach(group => {
      if (group.dataset.taskId !== id) return;
      group.querySelectorAll("button").forEach(control => { control.disabled = pending; });
    });
  }

  async function refreshAfterTaskChange() {
    state.commandPrepared = false;
    state.entityTasks = [];
    // Запись могла завершиться уже после перехода на другой экран.
    if (state.refreshVisibleTasks) {
      if (await state.refreshVisibleTasks() === false) throw new Error("Не удалось обновить задачи");
    } else {
      const data = await readJSON("/api/day/overview", { ttl: 0, force: true });
      if (!state.refreshVisibleTasks) updateCounts(data.summary?.active);
    }
  }

  async function runTaskAction(item, action, trigger) {
    const id = String(item.id);
    if (state.pendingTaskActions.has(id)) return;
    const token = state.navToken;
    const notice = ui.view.querySelector(".pf-task-feedback");
    const hadFocus = document.activeElement === trigger;
    const success = action === "complete" ? "Задача выполнена." : "Задача перенесена на завтра.";
    notice.textContent = "";
    setTaskPending(id, true);
    let saved = false;
    try {
      await window.JarvisAPI.requestJSON("/api/day/action", { method: "POST", body: JSON.stringify({ action, task_id: item.id }), ttl: 0 });
      saved = true;
      window.JarvisAPI.invalidate("/api/tasks");
      window.JarvisAPI.invalidate("/api/day/overview");
      window.dispatchEvent(new CustomEvent("jarvis:data-changed", { detail: { entity: "task", id: item.id, action } }));
      await refreshAfterTaskChange();
      notice.dataset.error = "false";
      notice.textContent = success;
    } catch (_error) {
      notice.dataset.error = "true";
      notice.textContent = saved ? success + " Не удалось обновить список." : "Не удалось подтвердить изменение задачи. Проверьте её состояние.";
    } finally {
      setTaskPending(id, false);
      if (hadFocus && token === state.navToken && document.activeElement === document.body) {
        const fallback = state.activeView === "today" ? "#pf-quick-task-input" : `[data-task-filter="${state.taskFilter}"]`;
        (trigger.isConnected ? trigger : ui.view.querySelector(fallback))?.focus();
      }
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
    const block = section("Финансовый обзор"); block.actions.append(button("Добавить операцию", () => openLegacy("fin"), true));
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
    renderList(recentRows, list(state.finance?.recent).slice().reverse(), item => row(text(item.note) || text(item.category) || "Операция", formatDate(item.date) + " · " + (item.kind === "income" ? "доход" : "расход"), status((item.kind === "income" ? "+" : "−") + money(item.amount), item.kind === "income" ? "success" : "info"), trigger => openContext("finance", item, trigger), "pf-finance-row"), state.finance ? "Операций пока нет." : "Список операций недоступен.");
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
      let request = 0;
      const search = async () => {
        const attempt = ++request;
        const q = text(input.value); if (!q) return out.replaceChildren(empty("Введите запрос — поиск не запускается без него."));
        out.replaceChildren(empty("Ищу…"));
        try {
          const data = await readJSON("/api/memory/search/all?q=" + encodeURIComponent(q) + "&limit=8&max_chars=3000", { ttl: 0 });
          if (!current()) return;
          if (attempt !== request) return;
          const rows = [
            ...list(data.shared).map(item => [text(item.text), text(item.timestamp) || "Общая память"]),
            ...list(data.personal).map(item => [text(item.text), item.line ? "Личная память · строка " + item.line : "Личная память"]),
            ...text(data.knowledge_graph).split("\n").filter(Boolean).map(line => [line, "Граф знаний"]),
            ...list(data.documents).map(item => [text(item.path), text(item.snippet), item]),
            ...list(data.attachments).map(hit => [text(hit.name), text(hit.snippet),
              { ...hit, attachment: true, label: "Страница " + hit.page }]),
          ];
          renderList(out, rows, ([title, excerpt, documentHit]) => {
            if (!documentHit) return row(title, excerpt, status("Найдено", "info"), null, "pf-memory-row");
            return row(title, excerpt, status(documentHit.label + " · Открыть", "info"),
              () => documentHit.attachment ? window.SputnikInbox.openAttachment(documentHit) :
                window.SputnikDocument.open(documentHit), "pf-memory-row");
          }, "Совпадений не найдено.");
        } catch (_error) { if (current() && attempt === request) out.replaceChildren(empty("Поиск памяти сейчас недоступен.", true)); }
      };
      form.addEventListener("submit", event => { event.preventDefault(); search(); });
      const documents = el("details", "pf-completed-disclosure");
      const indexStatus = el("p", "pf-source-note");
      indexStatus.setAttribute("role", "status");
      const updateIndex = async pickFolder => {
        refresh.disabled = choose.disabled = true;
        try {
          let folder = "";
          if (pickFolder) {
            indexStatus.textContent = "Выберите папку в окне macOS.";
            const choice = await window.JarvisAPI.requestJSON("/api/index/choose-folder", { method: "POST", timeoutMs: 185000 });
            if (choice.cancelled) { indexStatus.textContent = "Выбор отменён."; return; }
            folder = choice.folder;
          }
          indexStatus.textContent = "Индексирую выбранную папку…";
          const result = await window.JarvisAPI.requestJSON("/api/index/run", { method: "POST", timeoutMs: 0 });
          if (!current()) return;
          indexStatus.textContent = (folder ? folder + " · " : "") + "Файлов в индексе: " + result.count;
          if (input.value.trim()) await search();
        } catch (error) {
          if (current()) indexStatus.textContent = error.message || "Не удалось обновить индекс.";
        } finally { refresh.disabled = choose.disabled = false; }
      };
      const choose = button("Выбрать папку на Mac", () => updateIndex(true));
      const refresh = button("Обновить индекс", () => updateIndex(false));
      documents.append(el("summary", "", "Поиск по документам"), el("p", "pf-source-note",
        "Выберите папку с текстами, PDF или DOCX. Индекс хранится на этом компьютере. Нажмите на результат, чтобы открыть найденное место."), choose, refresh, indexStatus);
      panel.append(documents);
      if (query) search();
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
    const block = section("Поиск и записи"); const panel = el("div", "pf-memory-panel"); memoryTabs(block.body, panel, text(options.query)); block.actions.append(button("Открыть старую панель", () => openLegacy("mem"))); ui.view.replaceChildren(block.node);
  }

  async function renderDiary(token) {
    const results = await Promise.allSettled([readJSON("/api/diary/list", { ttl: 0 }), readJSON("/api/diary/notes"), readJSON("/api/diary/stats", { ttl: 0 }), readJSON("/api/progress", { ttl: 0 }), readJSON("/api/workflow/status", { ttl: 0 })]);
    if (token !== state.navToken) return;
    const data = fulfilled(results[0]); const notes = fulfilled(results[1]); const stats = fulfilled(results[2]); const progress = fulfilled(results[3]); const workflow = fulfilled(results[4]) || {};
    const block = section("Записи");
    block.actions.append(button("Новая запись", () => openLegacy("diary"), true),
      button("Обещания", () => openLegacy("pledges")));
    block.body.append(summaryGrid([["Файлов", stats?.file_count ?? "—"], ["Обработано", stats?.supported_processed ?? "—"], ["Заметок", notes ? list(notes.notes).length : "—"], ["Фоновых процессов", progress ? list(progress["фоновые"]).length : "—"]]));
    const diaryRows = el("div"); block.body.append(diaryRows);
    renderList(diaryRows, list(data?.diary), item => row(text(item.name) || "Запись", [text(item.status) || "new", item.size ? String(item.size) + " байт" : ""].filter(Boolean).join(" · "), status(text(item.status) || "Новая", item.status === "processed" ? "success" : item.status === "error" ? "error" : "info"), () => openLegacy("diary"), "pf-diary-row"), data ? "Записей пока нет." : "Дневник недоступен.");
    const held = list(workflow.diary?.held || workflow.diary_held);
    const failures = el("div", "pf-subsection"); failures.append(el("h3", "", "Ошибки, требующие решения"));
    renderList(failures, held, item => row(text(item.title) || text(item.name) || "Остановленная запись", text(item.last_error_summary) || text(item.error) || "Причина не передана", status("Решить", "error"), () => navigate("decisions"), "pf-diary-row"), results[4].status === "rejected" ? "Список ошибок недоступен." : "Ошибок, ожидающих владельца, нет.");
    block.body.append(failures);
    ui.view.replaceChildren(block.node);
  }

  async function renderHealth(token) {
    let data;
    try { data = await readJSON("/api/health", { ttl: 0 }); } catch (_error) { data = null; }
    if (token !== state.navToken) return;
    const block = section("Состояние компонентов"); block.node.setAttribute("data-health-surface", ""); block.actions.append(button("Полная диагностика", () => openLegacy("system")));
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
    const block = section("Характер Джарвиса"); const profile = data?.profile;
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
    const block = section("Подключённые навыки"); block.actions.append(button("Управлять", () => openLegacy("skills")));
    renderList(block.body, list(data?.skills), item => row(text(item.name) || text(item.id), [list(item.triggers).join(", "), text(item.schedule)].filter(Boolean).join(" · ") || "Триггеры и расписание не указаны", status("Активен", "success"), () => openLegacy("skills"), "pf-skill-row"), data ? "Навыки не найдены." : "Список навыков недоступен.");
    ui.view.replaceChildren(block.node);
  }

  function updateSettingsPanel() {
    const block = section("Обновления Спутника");
    const version = el("p", "pf-source-note");
    const automatic = el("p", "pf-source-note");
    const notice = el("p", "pf-source-note");
    notice.setAttribute("role", "status");
    let enabled = false;
    const request = (url, options) => window.JarvisAPI.requestJSON(url, options);
    const check = button("Проверить обновления", () => change("/api/updates/check"));
    const toggle = button("Включить автообновление", () =>
      change("/api/updates/automatic", {enabled: !enabled}));
    block.actions.append(check, toggle);
    block.body.append(version, automatic, notice);

    async function refresh(preserveNotice = false) {
      const data = await request("/api/updates", {});
      if (!data.ok) throw new Error(data.message);
      version.textContent = "Версия на этом Mac · " + data.current;
      enabled = Boolean(data.automatic?.enabled);
      const elsewhere = Boolean(data.automatic?.bound_elsewhere);
      automatic.textContent = elsewhere ? "Автообновление подключено к другой копии Спутника."
        : enabled ? "Mac проверяет выпуски при входе и затем каждый час."
        : "Автообновление выключено.";
      toggle.textContent = enabled ? "Выключить автообновление" : "Включить автообновление";
      toggle.disabled = elsewhere;
      check.disabled = false;
      if (data.pending) {
        notice.textContent = "Версия " + data.pending + " готова. Завершите Спутник и откройте снова для установки.";
      } else if (!preserveNotice) {
        notice.textContent = data.message || "";
      }
    }

    async function change(url, payload) {
      check.disabled = toggle.disabled = true;
      notice.textContent = payload ? "Меняю настройки…" : "Проверяю выпуск на GitHub…";
      try {
        const options = {method: "POST", timeoutMs: 160000};
        if (payload) options.body = JSON.stringify(payload);
        const result = await request(url, options);
        if (result.ok === false) throw new Error(result.message);
        notice.textContent = result.message || "Настройка сохранена.";
        await refresh(true);
      } catch (error) {
        notice.textContent = error.message || "Не удалось завершить операцию.";
        try { await refresh(true); } catch (_) { check.disabled = false; }
      }
    }
    check.disabled = toggle.disabled = true;
    refresh().catch(error => {
      notice.textContent = error.message || "Не удалось проверить установленную версию.";
      check.disabled = false;
    });
    return block.node;
  }

  function mobileSettingsPanel(active) {
    const block = section("Приложение для Android");
    const download = el("a", "pf-button pf-secondary-action", "Скачать приложение для Android");
    download.href = "https://github.com/dum313/sputnik/releases/download/sputnik-v1.5.0/sputnik-android.apk";
    download.target = "_blank";
    download.rel = "noopener noreferrer";
    download.referrerPolicy = "no-referrer";
    const note = el("p", "pf-source-note");
    const feedback = el("p", "pf-source-note");
    feedback.setAttribute("role", "status");
    const network = el("select");
    network.setAttribute("aria-label", "Сеть для Android");
    const controls = el("div", "pf-actions");
    const pairBox = el("div");
    const request = (suffix = "", options = {}) =>
      window.JarvisAPI.requestJSON("/api/mobile" + suffix, {ttl: 0, cache: "no-store", ...options});

    let current = null;
    let busy = false;
    let timer, expiry;
    const toggle = button("Включить связь", () =>
      run(async () => {
        clearCode();
        current = await request("/connection", {method: "POST", timeoutMs: 65000,
          body: JSON.stringify({enabled: !current.enabled, host: network.value || null})});
      }));
    const pair = button("Подключить телефон", () => run(async () => {
      clearCode();
      const data = await request("/pair", {method: "POST"});
      if (!active()) return;
      const field = el("input");
      field.readOnly = true;
      field.value = data.uri;
      field.autocomplete = "off";
      field.setAttribute("aria-label", "Строка подключения");
      const copy = button("Скопировать строку", async () => {
        try {
          await navigator.clipboard.writeText(field.value);
          feedback.textContent = "Строка скопирована.";
        } catch (_) {
          field.select();
          feedback.textContent = "Нажмите ⌘C, чтобы скопировать выделенную строку.";
        }
      });
      pairBox.append(el("p", "pf-source-note",
        "Откройте приложение на Android. Отсканируйте QR камерой телефона или вставьте строку подключения. Код действует 5 минут."));
      if (window.SputnikPairQR && window.qrcodegen) pairBox.append(window.SputnikPairQR(data.uri));
      pairBox.append(field, copy);
      expiry = window.setTimeout(() => {
        clearCode();
        if (active()) feedback.textContent = "Срок кода истёк. Получите новый код для подключения.";
      }, data.expires_in * 1000);
    }));
    const revoke = button("Отозвать все привязки", () => {
      if (!window.confirm("Отключить привязанные телефоны и отменить текущий код?")) return;
      run(async () => {
        await request("/revoke", {method: "POST"});
        clearCode();
        current = await request();
        feedback.textContent = "Привязки отозваны.";
      });
    });
    const retry = button("Обновить состояние", () => run(refresh));
    block.actions.append(download);
    controls.append(network, toggle, pair, revoke, retry);
    block.body.append(el("p", "pf-source-note", "Привязанный телефон сможет управлять всем вашим кабинетом Спутника."), note, controls, feedback, pairBox);

    function clearCode() {
      window.clearTimeout(expiry);
      pairBox.replaceChildren();
    }

    function render() {
      const options = current?.interfaces || [];
      const available = options.some(i => i.host === current?.host);
      const selected = current?.host || network.value;
      network.replaceChildren();
      for (const item of options) network.add(new Option(item.label + " · " + item.host, item.host));
      if (current?.host && !available) network.add(new Option("Сеть недоступна · " + current.host, current.host));
      if (selected && [...network.options].some(o => o.value === selected)) network.value = selected;
      const enabled = Boolean(current?.enabled);
      network.disabled = busy || enabled || !options.length;
      toggle.textContent = enabled ? "Выключить связь" : "Включить связь";
      toggle.disabled = busy || !current || current.bound_elsewhere || (!enabled && !options.length);
      pair.disabled = busy || !current?.listening || !available;
      revoke.hidden = !(current?.device_count || pairBox.childElementCount);
      revoke.disabled = busy || current?.bound_elsewhere;
      retry.disabled = busy;
      if (!current) note.textContent = "Проверяю связь с Android…";
      else if (current.bound_elsewhere) note.textContent = "К Android подключена другая копия Спутника.";
      else if (!enabled) note.textContent = options.length
        ? "Для подключения выберите общую сеть Wi-Fi или Tailscale на обоих устройствах."
        : "Подключите Mac к Wi-Fi или Tailscale, затем обновите состояние.";
      else if (!available) note.textContent = "Выбранная сеть недоступна. Выключите связь и выберите доступную сеть.";
      else if (!current.listening) note.textContent = "Служба ещё не принимает подключения. Проверьте состояние через несколько секунд.";
      else note.textContent = "Mac готов принимать подключения.";
      if (current && !current.bound_elsewhere && (current.enabled || current.device_count)) {
        note.textContent += " Привязано устройств · " + current.device_count;
      }
    }

    async function refresh() {
      const data = await request();
      if (current && (data.device_count > current.device_count || !data.enabled) && pairBox.childElementCount) {
        clearCode();
        feedback.textContent = data.enabled ? "Телефон подключён." : "";
      }
      current = data;
    }

    async function run(fn) {
      if (busy || !active()) return;
      window.clearTimeout(timer);
      busy = true;
      feedback.textContent = "";
      render();
      try { await fn(); }
      catch (err) { feedback.textContent = err.message || "Не удалось проверить связь."; }
      finally {
        busy = false;
        if (active()) {
          render();
          if (current?.enabled && (!current.listening || pairBox.childElementCount)) {
            timer = window.setTimeout(() => run(refresh), 4000);
          }
        } else clearCode();
      }
    }
    run(refresh);
    return block.node;
  }

  async function renderSettings(token) {
    const active = () => token === state.navToken;
    const block = section("Настройки рабочего пространства");
    block.actions.append(button("Изменить настройки", () => openLegacy("settings"), true));
    ui.view.replaceChildren(localModelPanel(active, true), updateSettingsPanel(), mobileSettingsPanel(active), block.node);
    const [data, team] = await Promise.all([
      readJSON("/api/day/overview").catch(() => null),
      readJSON("/api/agent-team").catch(() => null),
    ]);
    if (!active()) return;
    const settings = data?.settings;
    if (!settings) block.body.append(empty("Настройки диспетчера недоступны.", true));
    else block.body.append(summaryGrid([["Уведомления", settings.enabled ? "Включены" : "Выключены"], ["Утренний обзор", text(settings.morning_time) || "не задан"], ["Напоминания", list(settings.notify_minutes).length ? list(settings.notify_minutes).join(", ") + " мин" : "не заданы"]]));
    if (team?.agents && window.JarvisAgentTeam) block.body.append(window.JarvisAgentTeam.controls(team.agents));
    else block.body.append(empty("Настройки команды временно недоступны.", true));
    if (/Mac/i.test(navigator.platform)) {
      block.body.append(el("p", "pf-source-note", "Быстрый ввод на Mac: выделите текст в приложении и выберите «Службы → Сохранить в Спутник». Сочетание клавиш можно изменить в настройках клавиатуры macOS."));
    }
    const advanced = el("details", "pf-advanced-settings");
    const actions = el("div", "pf-actions");
    actions.append(button("Система", () => openLegacy("system")), button("Календарь", () => openLegacy("calendar")), button("Журнал", () => openLegacy("log")));
    advanced.append(el("summary", "", "Дополнительные инструменты"), actions, el("p", "pf-source-note", "Календарь подключается по желанию. После подключения его события появятся в плане дня."));
    block.body.append(advanced);
  }

  const RENDERERS = { cases: (_, options) => window.SputnikCases.mount(ui.view, options.caseId), handoffs: () => window.SputnikHandoff.mount(ui.view), inbox: (_, options) => window.SputnikInbox.mount(ui.view, options.resume), today: renderToday, decisions: renderDecisions, clients: renderClients, tasks: renderTasks, finance: renderFinance, memory: renderMemory, diary: renderDiary, health: renderHealth, personality: renderPersonality, skills: renderSkills, settings: renderSettings };

  async function navigate(view, options = {}) {
    if (!VIEW_META[view]) return false;
    state.started = true; state.activeView = view; const token = ++state.navToken;
    state.refreshVisibleTasks = null;
    closeMobileSidebar(); closeContext({ restoreFocus: false });
    if (view !== "memory") window.JarvisKnowledgeMap?.suspend?.();
    root.dataset.activeView = view;
    document.querySelectorAll("[data-pf-view]").forEach(item => {
      const active = item.dataset.pfView === view;
      if (active) item.setAttribute("aria-current", "page"); else item.removeAttribute("aria-current");
    });
    const mobileMore = ui.mobileNav?.querySelector("[data-pf-more]");
    if (mobileMore) ["today", "decisions", "clients", "tasks"].includes(view) ? mobileMore.removeAttribute("aria-current") : mobileMore.setAttribute("aria-current", "page");
    const [title, subtitle] = VIEW_META[view];
    ui.title.textContent = title;
    ui.subtitle.textContent = view === "today"
      ? new Intl.DateTimeFormat("ru-RU", { weekday: "long", day: "numeric", month: "long", timeZone: "Asia/Krasnoyarsk" }).format(new Date())
      : subtitle;
    if (options.focus !== false) ui.title.focus();
    ui.view.setAttribute("aria-busy", "true"); ui.view.replaceChildren(empty("Загрузка…"));
    try { await RENDERERS[view](token, options); }
    catch (_error) { if (token === state.navToken) { const block = section(title); block.body.append(empty("Раздел сейчас недоступен. Данные не были изменены.", true)); block.actions.append(button("Повторить", () => navigate(view, { ...options, focus: false }))); ui.view.replaceChildren(block.node); } }
    finally { if (token === state.navToken) { ui.view.setAttribute("aria-busy", "false"); window.dispatchEvent(new CustomEvent("jarvis:productivity-view", { detail: { view } })); } }
    return token === state.navToken;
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
    if (["task", "client", "goal", "finance"].includes(type) && Number.isSafeInteger(Number(item.id)) && Number(item.id) > 0 && window.SputnikHandoff)
      ui.contextActions.append(window.SputnikHandoff.sendButton(() => ({kind:type, id:Number(item.id)})));
    if (type === "task" && Number.isSafeInteger(Number(item.id)) && Number(item.id)>0 && window.SputnikCases)
      ui.contextActions.append(window.SputnikCases.linkButton(() => ({kind:"task",id:Number(item.id)})));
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
      const captured = el("div", "pf-subsection");
      ui.details.append(captured);
      if (window.SputnikRecurrence) ui.details.append(window.SputnikRecurrence.button(item));
      readJSON("/api/tasks/" + item.id + "/capture", { ttl: 0 }).then(data => {
        if (!captured.isConnected || !data.capture) return;
        captured.append(el("h3", "", "Выделенный текст"), el("p", "pf-capture-text", data.capture.selection));
        const evidence = data.capture.intake;
        if (evidence?.page) {
          captured.append(button("Открыть страницу " + evidence.page, () =>
            window.SputnikInbox.openAttachment({ id: evidence.entry_id, page: evidence.page, name: evidence.name })));
        } else if (evidence?.entry_id) {
          captured.append(button("Открыть переписку", async () => {
            try {
              const {item} = await readJSON("/api/inbox/" + evidence.entry_id, {ttl: 0});
              await navigate("inbox", {resume: {item, focus: true}});
            } catch (error) { window.JarvisDialog.error(error.message || "Входящее недоступно."); }
          }));
        }
        if (data.capture.source_url && /^(https?:\/\/|message:)/i.test(data.capture.source_url)) {
          const source = el("a", "pf-button pf-secondary-action", "Открыть источник");
          source.href = data.capture.source_url;
          source.rel = "noopener noreferrer";
          source.target = "_blank";
          captured.append(source);
        }
      }).catch(() => { if (captured.isConnected) captured.textContent = "Сохранённый фрагмент недоступен."; });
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
    closeCommandLayers();
    if (returnFocus && document.contains(returnFocus) && !returnFocus.closest("[inert]")) returnFocus.focus();
    const registry = window.JarvisPanels;
    if (registry && typeof registry[panel] === "function") {
      state.legacyPanel = panel;
      registry[panel](options);
      return true;
    }
    return false;
  }

  function openGoalForm() {
    if (!openLegacy("cc")) return false;
    // Карточки обзора догружаются асинхронно. Держим выбранную форму выше них.
    const goals = document.getElementById("cc-goals");
    goals?.parentElement?.prepend(goals);
    requestAnimationFrame(() => {
      if (goals?.isConnected && document.querySelector("#overlay.show")) goals.querySelector("#cc-goal-add")?.click();
    });
    return true;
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
    updateDecisionCounts(state.decisions.length, results.filter(result => result.status === "rejected").length);
    return state.decisions.length;
  }

  function searchEntities(query, options = {}) {
    const q = normal(query); if (!q) return []; const limit = Math.max(1, Math.min(30, Number(options.limit) || 10)); const output = [];
    (state.entityClients.length ? state.entityClients : state.clients).forEach(item => { if (normal([item.name, item.phone, item.wants, item.stage, item.nextcall].join(" ")).includes(q)) output.push({ id: "entity-client-" + item.id, kind: "client", icon: "К", label: text(item.name) || "Клиент", note: [text(item.stage), text(item.nextcall) ? "контакт " + item.nextcall : "следующий контакт не назначен"].filter(Boolean).join(" · "), entity: { type: "client", record: item } }); });
    (state.entityTasks.length ? state.entityTasks : state.tasks).forEach(item => { if (normal([item.text, item.due].join(" ")).includes(q)) output.push({ id: "entity-task-" + item.id, kind: "task", icon: "З", label: text(item.text) || "Задача", note: item.done ? "Выполнено" : text(item.due) ? "Срок " + item.due : "Без срока", entity: { type: "task", record: item } }); });
    return output.slice(0, limit);
  }

  function closeCommandLayers() {
    state.closingForCommand = true;
    try {
      document.querySelector("#overlay.show #sheet-x")?.click();
      document.querySelector("#chat-workspace.open #chat-close")?.click();
    } finally {
      state.closingForCommand = false;
    }
    closeMobileSidebar();
    closeContext({ restoreFocus: false });
  }

  async function focusQuickTask() {
    if (state.activeView !== "today" || !document.getElementById("pf-quick-task-input")) {
      await navigate("today", { focus: false });
    }
    document.getElementById("pf-quick-task-input")?.focus();
  }

  function runCommand(command, payload = {}) {
    const id = typeof command === "string" ? command : command?.id;
    const entity = payload.entity;
    if (!(entity?.type && entity.record) && !COMMANDS.some(item => item.id === id)) return false;
    closeCommandLayers();
    if (entity?.type && entity.record) {
      navigate(entity.type === "client" ? "clients" : "tasks").then(current => {
        if (current && document.activeElement === ui.title) openContext(entity.type, entity.record, ui.title);
      });
      return true;
    }
    if (id.startsWith("navigate-")) { navigate(id.slice(9), { query: payload.query }); return true; }
    if (id === "add-task") { focusQuickTask(); return true; }
    if (id === "add-finance") { const opened = openLegacy("fin"); if (opened) window.setTimeout(() => document.getElementById("f-amount")?.focus(), 80); return opened; }
    if (id === "create-goal") return openGoalForm();
    if (id === "open-decisions") { navigate("decisions"); return true; } if (id === "ask-jarvis") return openLegacy("chat", payload);
    if (id === "open-settings") { navigate("settings"); return true; }
    if (id === "search-clients") { navigate("clients", { focusSearch: true }); return true; }
    if (id === "search-tasks") { navigate("tasks", { focusSearch: true }); return true; }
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
      if (!document.getElementById("command-palette")?.hidden) return;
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
      const panel = state.legacyPanel;
      state.legacyPanel = null;
      if (state.closingForCommand || (state.activeView === "settings" && ["system", "calendar", "log"].includes(panel))) return;
      const previous = document.activeElement;
      const focusLabel = previous?.getAttribute?.("aria-label") || previous?.textContent;
      navigate(state.activeView, { focus: false }).then(current => {
        if (!current || document.activeElement !== document.body) return;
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
  if (!state.started) navigate(new URLSearchParams(location.search).get("panel") === "inbox" ? "inbox" : "today", { focus: false });
})();
