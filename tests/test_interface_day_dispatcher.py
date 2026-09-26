from pathlib import Path


INDEX = Path(__file__).resolve().parents[1] / "interface" / "index.html"


def _source() -> str:
    return INDEX.read_text(encoding="utf-8")


def _today_source() -> str:
    source = _source()
    start = source.index('today(){ openSheet("☀️ Сегодня"')
    end = source.index("\n\n  calc(){", start)
    return source[start:end]


def test_day_dispatcher_has_kpis_timeline_focus_and_activity():
    source = _source()

    assert 'id="day-dispatcher"' in source
    for element_id in (
        "day-kpi-total",
        "day-kpi-overdue",
        "day-kpi-soon",
        "day-kpi-completed",
        "day-timeline",
        "day-focus",
        "day-activity",
    ):
        assert f'id="{element_id}"' in source
    assert "function renderTimeline(items=[])" in source
    assert "function renderFocus(items=[])" in source
    assert "function renderActivity(items=[])" in source


def test_day_dispatcher_uses_new_api_contract_and_actions():
    source = _today_source()

    assert 'requestJSON("/api/day/overview")' in source
    assert 'postJSON("/api/day/action",payload)' in source
    assert 'postJSON("/api/day/settings",payload)' in source
    assert 'runDayAction("complete",item.id,undefined,card)' in source
    assert 'runDayAction("snooze",item.id,15,card)' in source
    assert 'runDayAction("snooze",item.id,60,card)' in source
    assert 'runDayAction("calendar",item.id,undefined,card)' in source
    assert "task_id:taskId" in source
    assert 'payload.minutes=minutes' in source


def test_day_dispatcher_renders_api_text_with_safe_dom_nodes():
    source = _today_source()

    assert "node.textContent=String(text)" in source
    assert "timeline.replaceChildren()" in source
    assert "focusList.replaceChildren()" in source
    assert "activityList.replaceChildren()" in source
    assert "timeline.innerHTML" not in source
    assert "focusList.innerHTML" not in source
    assert "activityList.innerHTML" not in source
    assert 'document.getElementById("brief-out").textContent=brief' in source


def test_day_dispatcher_has_notification_settings_and_mobile_layout():
    source = _source()

    for element_id in (
        "day-notify-enabled",
        "day-morning-time",
        "day-notify-minutes",
        "day-settings-save",
    ):
        assert f'id="{element_id}"' in source
    assert ".sheet.day-sheet" in source
    assert ".day-kpis{grid-template-columns:repeat(2" in source
    assert ".day-grid{grid-template-columns:1fr}" in source
    assert ".day-task-actions .btn{min-height:44px" in source
    assert 'data-notify-minute="60"' in source
    assert 'data-notify-minute="15"' in source
    assert 'data-notify-minute="0"' in source
    assert 'querySelectorAll("[data-notify-minute]:checked")' in source


def test_existing_briefing_and_evening_flow_remain_available():
    source = _today_source()

    assert 'id="brief-btn"' in source
    assert 'id="evening-btn"' in source
    assert 'body:JSON.stringify({id:"утренний-брифинг"})' in source
    assert 'PANELS.chat();' in source
