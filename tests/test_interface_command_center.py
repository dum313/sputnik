import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "interface" / "index.html"
LEGACY_STYLE = ROOT / "interface" / "assets" / "neural-command-center.css"
LEGACY_SCRIPT = ROOT / "interface" / "assets" / "neural-command-center.js"
SHELL_STYLE = ROOT / "interface" / "assets" / "productivity-shell.css"
SHELL_SCRIPT = ROOT / "interface" / "assets" / "productivity-shell.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _element_slice(source: str, element_id: str, closing_tag: str) -> str:
    """Small static-contract helper; browser behavior is checked separately."""
    marker = f'id="{element_id}"'
    start = source.index(marker)
    end = source.index(closing_tag, start) + len(closing_tag)
    return source[start:end]


def _command_ids(*scripts: str) -> set[str]:
    source = "\n".join(scripts)
    return set(re.findall(r"\bid\s*:\s*['\"]([^'\"]+)['\"]", source))


def _static_markup(source: str) -> str:
    """Ignore CSS and JS template strings when checking authored DOM."""
    source = re.sub(r"<script\b[^>]*>.*?</script>", "", source, flags=re.I | re.S)
    return re.sub(r"<style\b[^>]*>.*?</style>", "", source, flags=re.I | re.S)


def test_productivity_shell_loads_its_own_additive_frontend_layer():
    source = _read(INDEX)

    assert 'href="/assets/productivity-shell.css"' in source
    assert 'src="/assets/productivity-shell.js"' in source
    assert SHELL_STYLE.is_file()
    assert SHELL_SCRIPT.is_file()
    # Existing tools still use the legacy layer; the restructure must not
    # silently delete their handlers while replacing the primary shell.
    assert 'href="/assets/neural-command-center.css"' in source
    assert 'src="/assets/neural-command-center.js"' in source
    assert LEGACY_STYLE.is_file()
    assert LEGACY_SCRIPT.is_file()


def test_today_is_the_default_and_has_the_required_vertical_order():
    source = _read(INDEX)

    assert '<body class="productivity-mode">' in source
    assert 'id="productivity-shell" data-active-view="today"' in source
    expected = [
        'id="pf-now-section"',
        'id="pf-today-section"',
        'id="pf-decisions-section"',
        'id="pf-clients-section"',
        'id="pf-goal-section"',
    ]
    positions = [source.index(marker) for marker in expected]
    assert positions == sorted(positions)

    startup_start = source.index("const openStartupPanel=")
    startup_end = source.index("// JarvisAPI", startup_start)
    startup = source[startup_start:startup_end]
    assert 'navigate("today"' in startup
    assert "PANELS.cc()" not in startup
    assert 'addEventListener("jarvis:productivity-ready"' in startup


def test_primary_and_secondary_navigation_are_exact_and_brain_free():
    source = _read(INDEX)
    primary = _element_slice(source, "pf-primary-nav", "</nav>")
    secondary = _element_slice(source, "pf-secondary-nav", "</nav>")

    assert re.findall(r'data-pf-view="([^"]+)"', primary) == [
        "today", "decisions", "clients", "tasks", "finance", "memory", "diary",
    ]
    assert re.findall(r'data-pf-view="([^"]+)"', secondary) == [
        "health", "personality", "skills", "settings",
    ]
    assert primary.count('aria-current="page"') == 1
    assert 'data-pf-view="today"' in primary
    assert "brain" not in primary.lower()
    assert "мозг" not in primary.lower()

    for view in (
        "today", "decisions", "clients", "tasks", "finance", "memory", "diary",
        "health", "personality", "skills", "settings",
    ):
        assert f'data-command-id="navigate-{view}"' in source


def test_sidebar_and_mobile_navigation_expose_accessible_state():
    source = _read(INDEX)
    style = _read(SHELL_STYLE)

    assert 'id="pf-sidebar-toggle"' in source
    assert 'aria-controls="app-sidebar" aria-expanded="true"' in source
    assert 'id="pf-mobile-menu"' in source
    assert 'aria-controls="app-sidebar" aria-expanded="false"' in source
    mobile = _element_slice(source, "pf-mobile-nav", "</nav>")
    for view in ("today", "decisions", "clients", "tasks"):
        assert f'data-pf-view="{view}"' in mobile
    assert 'data-pf-more aria-controls="app-sidebar" aria-expanded="false"' in mobile
    shell_script = _read(SHELL_SCRIPT)
    assert 'ui.mobileMore?.setAttribute("aria-expanded", "true")' in shell_script
    assert 'ui.mobileMore?.setAttribute("aria-expanded", "false")' in shell_script
    assert ".pf-mobile-nav" in style
    assert ".pf-sidebar" in style
    assert "min-height:48px" in style or "min-height: 48px" in style


def test_command_bar_has_required_ids_public_hooks_and_keyboard_contract():
    source = _read(INDEX)
    legacy_script = _read(LEGACY_SCRIPT)
    shell_script = _read(SHELL_SCRIPT)
    command_ids = _command_ids(legacy_script, shell_script)

    assert 'id="pf-command-trigger"' in source
    assert 'id="command-palette"' in source
    assert 'id="palette-query"' in source
    assert 'role="option" tabindex="-1" class="palette-item"' in legacy_script
    required = {
        "navigate-today",
        "navigate-decisions",
        "navigate-clients",
        "navigate-tasks",
        "navigate-finance",
        "navigate-memory",
        "navigate-diary",
        "navigate-health",
        "navigate-personality",
        "navigate-skills",
        "navigate-settings",
        "search-clients",
        "search-tasks",
        "add-task",
        "add-finance",
        "create-goal",
        "open-decisions",
        "ask-jarvis",
        "open-settings",
    }
    assert required <= command_ids
    assert "window.ProductivityShell" in shell_script
    for method in (
        "navigate", "runCommand", "searchEntities", "openContext",
        "closeContext", "openLegacy", "prepareCommandSearch",
    ):
        assert re.search(rf"\b{method}\b", shell_script)
    assert "jarvis:productivity-ready" in shell_script
    assert "jarvis:productivity-commands-ready" in shell_script
    combined = legacy_script + "\n" + shell_script
    assert re.search(r"\.metaKey\b", combined)
    assert re.search(r"\.ctrlKey\b", combined)
    assert "aria-activedescendant" in combined


def test_context_drawer_supports_all_records_escape_and_focus_return():
    source = _read(INDEX)
    script = _read(SHELL_SCRIPT)
    drawer = _element_slice(source, "context-drawer", "</aside>")

    assert 'role="dialog"' in drawer
    assert 'aria-hidden="true"' in drawer
    assert "inert" in drawer
    context_types = re.search(r'data-context-types="([^"]+)"', drawer)
    assert context_types
    assert set(context_types.group(1).split()) == {
        "task", "client", "decision", "goal", "finance",
    }
    for region in ("details", "history", "related", "actions"):
        assert f"data-context-{region}" in drawer
    assert 'id="pf-context-close"' in drawer
    assert 'id="pf-context-scrim"' in source

    assert (
        "root.dataset.contextOpen" in script
        or 'setAttribute("data-context-open"' in script
    )
    for marker in (
        "is-open", "aria-hidden", "openContext",
        "closeContext", "pf-context-close", "pf-context-scrim",
    ):
        assert marker in script
    assert re.search(r"key\s*===?\s*['\"]Escape['\"]", script)
    assert "stopImmediatePropagation" in script
    assert re.search(r"\.focus\s*\(", script)


def test_responsive_contract_prevents_dense_mobile_shell_and_full_height_drawer():
    style = _read(SHELL_STYLE)

    assert re.search(r"@media\s*\([^)]*max-width", style)
    assert ".pf-main" in style and "min-width" in style
    assert ".pf-context-drawer" in style
    assert "100dvh" in style
    assert ".pf-mobile-nav" in style
    assert "overflow-x:hidden" in style.replace(" ", "")


def test_legacy_panel_registry_keeps_existing_features_reachable():
    source = _read(INDEX)
    script = _read(SHELL_SCRIPT)
    panels_start = source.index("const PANELS=")
    panels_end = source.index("const startupPanel=", panels_start)
    panels = source[panels_start:panels_end]

    required = {
        "cc", "personality", "touch", "chat", "today", "settings", "calendar",
        "calc", "diary", "obj", "cli", "deal", "files", "skills", "conv",
        "stats", "fin", "system", "mem", "actions", "decisions", "log", "selfcode",
    }
    for panel in required:
        assert re.search(rf"^\s*{panel}\s*\(", panels, re.MULTILINE), panel
    assert "window.JarvisPanels" in source
    assert "window.JarvisPanels" in script
    assert re.search(r"\bopenLegacy\b", script)


def test_productivity_views_keep_owner_data_contracts_and_explicit_action_boundaries():
    script = _read(SHELL_SCRIPT)

    for endpoint in (
        "/api/day/overview",
        "/api/google-calendar/events?days=7",
        "/api/tasks",
        "/api/actions",
        "/api/outbox",
        "/api/workflow/status",
        "/api/clients",
        "/api/finance",
        "/api/finance/trend?months=6",
        "/api/goals",
        "/api/health",
        "/api/progress",
        "/api/personality",
        "/api/skills",
    ):
        assert endpoint in script
    assert "window.JarvisAPI" in script
    # Merely selecting a command must open a local form/panel; it must not
    # auto-confirm external actions or auto-send an LLM request.
    assert "autoSend:true" not in script
    assert "/api/actions/" not in script


def test_today_hydrates_sources_independently_without_a_global_wait_barrier():
    script = _read(SHELL_SCRIPT)
    start = script.index("async function renderToday(token)")
    end = script.index("async function renderDecisions", start)
    today = script[start:end]

    assert "Promise.allSettled" not in today
    assert "await " not in today
    for endpoint in (
        "/api/day/overview",
        "/api/google-calendar/events?days=7",
        "/api/actions",
        "/api/outbox",
        "/api/workflow/status",
        "/api/clients",
        "/api/goals?status=active",
        "/api/finance",
        "/api/health",
    ):
        assert endpoint in today
    assert '[["actions", "/api/actions"], ["outbox", "/api/outbox"], ["workflow", "/api/workflow/status"]].forEach' in today
    assert today.count(".then(data =>") >= 7
    assert today.count(".catch(() =>") >= 7

    # The two five-second pulse answers may degrade, but cannot stay loading
    # beyond the acceptance window while another endpoint is slow.
    for endpoint in ("/api/finance", "/api/health"):
        match = re.search(
            rf'readJSON\("{re.escape(endpoint)}"[^)]*timeoutMs:\s*(\d+)',
            today,
        )
        assert match, endpoint
        assert int(match.group(1)) <= 5000, endpoint


def test_owner_pulse_exposes_overdue_decisions_clients_finance_and_health():
    source = _read(INDEX)
    script = _read(SHELL_SCRIPT)
    pulse = _element_slice(source, "pf-owner-pulse", "</div>")

    assert 'role="status"' in pulse
    assert 'aria-live="polite"' in pulse
    for element_id in (
        "pf-overdue-pulse", "pf-decision-pulse", "pf-client-pulse",
        "pf-finance-pulse", "pf-health-pulse",
    ):
        assert f'id="{element_id}"' in pulse
        assert f'document.getElementById("{element_id}")' in script
    assert "applyHealthState(data)" in script
    assert 'ui.financePulse.textContent = "Месяц: "' in script


def test_tasks_have_four_owner_groups_and_an_explicit_blocked_state():
    script = _read(SHELL_SCRIPT)
    start = script.index("function taskGroup(task)")
    end = script.index("async function runTaskAction", start)
    tasks = script[start:end]

    assert '[["today", "Сегодня"], ["upcoming", "Предстоящие"], ["anytime", "Без срока"], ["completed", "Выполнены"]]' in tasks
    for group in ("today", "upcoming", "anytime", "completed"):
        assert f'return "{group}"' in tasks
    assert 'item.blocked || text(item.status) === "blocked"' in tasks
    assert 'status(label, item.done ? "success" : blocked ? "blocked"' in tasks
    assert "item.blocked_reason || item.reason" in tasks


def test_task_inline_actions_restore_keyboard_focus_after_rerender():
    script = _read(SHELL_SCRIPT)
    start = script.index("async function runTaskAction")
    end = script.index("async function renderFinance", start)
    action = script[start:end]

    assert 'await navigate("tasks", { focus: false })' in action
    assert 'ui.view.querySelector(`[data-task-filter="${state.taskFilter}"]`)?.focus()' in action


def test_mobile_fullscreen_chat_is_modal_and_traps_focus():
    source = _read(INDEX)
    start = source.index("const ChatWorkspace=(()=>")
    end = source.index("function refreshWorkspaceData()", start)
    chat = source[start:end]

    assert 'window.matchMedia("(max-width: 720px)")' in chat
    assert 'root.setAttribute("role",modal?"dialog":"complementary")' in chat
    assert 'root.setAttribute("aria-modal","true")' in chat
    assert "productivityShell.inert=true" in chat
    assert "productivityShell.inert=shellInertBeforeChat" in chat
    assert 'event.key!=="Tab"' in chat
    assert "last.focus()" in chat and "first.focus()" in chat


def test_owner_copy_keeps_health_and_finance_semantics_honest():
    shell = _read(SHELL_SCRIPT)
    palette = _read(LEGACY_SCRIPT)

    assert 'partial: "Частично подключён"' in shell
    assert 'label: "Финансы", note: "Доходы, расходы и цели"' in palette
    assert 'label: "Клиенты", note: "Этапы и следующие шаги"' in palette
    assert "Pipeline" not in palette
    assert 'note: "Баланс, транзакции и цели"' not in palette


def test_authored_static_dom_has_no_duplicate_ids():
    markup = _static_markup(_read(INDEX))
    ids = re.findall(r'\bid="([^"]+)"', markup)
    duplicates = sorted({element_id for element_id in ids if ids.count(element_id) > 1})
    assert duplicates == []


# Unrelated frontend safety/runtime regressions from the previous interface
# remain protected while the primary shell changes.
def test_legacy_design_system_and_application_dialogs_remain_available():
    source = _read(INDEX)
    style = _read(LEGACY_STYLE)
    script = _read(LEGACY_SCRIPT)

    for status in ("success", "warning", "error", "pending", "processing", "blocked"):
        assert f"jc-badge-{status}" in style
        assert f"{status}:" in script
    for button in ("primary", "secondary", "confirmation", "danger"):
        assert f".jc-btn-{button}" in style
    assert "window.JarvisDialog" in script
    assert "window.JarvisStatus" in script
    assert 'id="pf-health-dot" data-state="unknown"' in source
    assert 'id="pf-health-pulse" data-state="loading"' in source


def test_hidden_legacy_context_switcher_is_absent_but_palette_focus_guards_remain():
    source = _read(INDEX)
    script = _read(LEGACY_SCRIPT)
    shell_script = _read(SHELL_SCRIPT)

    assert "универсальный личный агент" in source
    assert 'data-context="personal"' not in _static_markup(source)
    assert 'data-context="work"' not in _static_markup(source)
    assert 'data-context="estate"' not in _static_markup(source)
    assert "setPaletteBackgroundInert(true)" in script
    assert "paletteReturnFocus" in script
    assert 'event.key === "Tab" && open' in script
    assert ":not([tabindex='-1'])" in script
    assert 'ui.clientPulse.textContent = "Без контакта: …"' in shell_script


def test_mobile_chat_icon_actions_keep_usable_touch_targets():
    style = _read(SHELL_STYLE)

    assert "body.productivity-mode .chat-workspace .icon-btn" in style
    assert "min-width: 44px" in style
    assert "min-height: 44px" in style
    assert "body.productivity-mode #day-add-submit" in style
    assert "min-width: 48px" in style


def test_context_drawer_resets_scroll_and_allows_long_mobile_titles_to_expand():
    style = _read(SHELL_STYLE)
    script = _read(SHELL_SCRIPT)

    assert ".pf-context-head" in style
    assert "height: auto" in style
    assert "overflow-wrap: anywhere" in style
    assert "ui.drawer.scrollTop = 0" in script


def test_runtime_regressions_keep_shared_api_inert_and_cold_load_guards():
    source = _read(INDEX)
    style = _read(LEGACY_STYLE)

    assert "window.JarvisAPI.requestJSON('/api/diary/stats')" in source
    assert 'window.JarvisAPI.requestJSON("/api/memory/search/all?q="' in source
    assert 'classList.remove("cc-sheet","day-sheet","health-sheet","touch-sheet")' in source
    assert "startPomodoroClock(true)" in source
    assert ".jc-sparkline path.jc-spark-area{opacity:.5}" in style
    assert "fill:url(#jcSparkFill)" not in style
    assert "setSheetBackgroundInert(true)" in source
    assert 'addEventListener("jarvis:frontend-ready",openStartupPanel,{once:true})' in source
    assert "setTimeout(()=>PANELS.cc(),0)" not in source
    assert "window.JarvisFrontendReady = true" in _read(LEGACY_SCRIPT)


def test_goal_and_finance_mutations_keep_existing_runtime_guards():
    source = _read(INDEX)
    script = _read(LEGACY_SCRIPT)

    for marker in (
        "data-goal-save",
        "data-goal-delete",
        'requestJSON("/api/goals/progress"',
        'requestJSON("/api/goals/delete"',
        "button.disabled=true;",
        'requestJSON("/api/finance"',
    ):
        assert marker in source
    assert "setModalBackgroundInert(true)" in script
    assert "Операция сохранена, но список пока не обновился" in source
    assert "reasoningSyncInFlight" in source
    assert 'window.JarvisAPI&&window.JarvisAPI.invalidate("/api/day")' in source
    assert "Пасхалка" not in source


def test_goal_and_personality_controls_keep_accessible_names_and_state():
    source = _read(INDEX)
    script = _read(SHELL_SCRIPT)

    for label in (
        "Название цели", "Целевое значение", "Единица измерения",
        "Текущее значение", "Срок (необязательно)",
    ):
        assert f'class="jc-goal-value-field">{label}' in source
    assert 'id="cc-goal-current"' in source
    assert 'id="cc-goal-deadline"' in source
    assert "Прогресс введён вручную" in script
    assert 'progress.setAttribute("aria-label", "Прогресс цели «"' in script

    assert 'const card = el("button", "pf-mode-card")' in script
    assert 'card.setAttribute("aria-pressed", String(mode === activeMode))' in script
    assert 'grid.querySelectorAll("[data-mode]").forEach' in script
    assert 'el("details", "pf-traits-details")' in script


def test_personality_keeps_mentor_alias_and_safety_above_tone():
    source = _read(INDEX)
    script = _read(SHELL_SCRIPT)

    for name in ("Наставник", "Планировщик", "Стратег", "Финансовый", "Инженер", "Клиентский"):
        assert f'"{name}"' in script
    assert "Безопасные границы выше характера" in source
    assert "не отменяет факты и безопасные подтверждения" in script


def test_client_recommendations_are_honest_and_respect_do_not_contact():
    script = _read(SHELL_SCRIPT)

    assert "function clientTerminal(client)" in script
    assert 'return "контакт запрещён статусом карточки"' in script
    assert 'return "действие не требуется без нового сигнала"' in script
    assert "рекомендуемый шаг:" in script
    assert "срок следующего контакта:" in script
    assert '"Источник шага"' in script
    assert '"рекомендация интерфейса; отдельное поле API не передаётся"' in script
    assert '"Следующий шаг", item.next_action || item.nextcall' not in script


def test_filled_controls_and_small_auxiliary_text_keep_aa_contrast_tokens():
    style = _read(SHELL_STYLE)

    assert "--pf-text-subtle: #828d9a" in style
    assert "--pf-blue-fill: #2f6fdf" in style
    assert "--pf-blue-fill-hover: #285dbd" in style
    assert "--pf-red-fill: #c94550" in style
    assert "color: #fff;\n  background: var(--pf-blue-fill)" in style
    assert "color: #fff;\n  background: var(--pf-red-fill)" in style


def test_application_dialogs_use_unique_runtime_title_ids():
    script = _read(LEGACY_SCRIPT)

    assert "let modalSequence = 0" in script
    assert "const titleId = `jc-modal-title-${++modalSequence}`" in script
    assert 'aria-labelledby="${titleId}"' in script
    assert 'id="${titleId}"' in script
    assert 'id="jc-modal-title"' not in script
