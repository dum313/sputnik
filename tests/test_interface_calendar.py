# -*- coding: utf-8 -*-
"""Статическая защита интерфейса Google Calendar и Whisper-статуса."""

from pathlib import Path


HTML = (Path(__file__).parents[1] / "interface" / "index.html").read_text(
    encoding="utf-8"
)
SHELL = (
    Path(__file__).parents[1] / "interface" / "assets" / "productivity-shell.js"
).read_text(encoding="utf-8")


def test_calendar_has_one_tab_flow_and_safe_rendering():
    # В owner-shell календарь остаётся доступен как дополнительный инструмент,
    # но больше не требует активной карточки старого HUD в исходном DOM.
    assert 'button("Календарь", () => openLegacy("calendar"))' in SHELL
    assert 'calendar(){ openSheet("🗓 Google Calendar"' in HTML
    for element_id in (
        "calendar-panel",
        "calendar-state",
        "calendar-credentials",
        "calendar-connect",
        "calendar-events",
        "calendar-event-form",
        "calendar-title",
        "calendar-start",
        "calendar-end",
        "calendar-create",
        "calendar-notice",
        "calendar-conflict-wrap",
        "calendar-conflict-state",
        "calendar-conflicts",
    ):
        assert f'id="{element_id}"' in HTML
    calendar_slice = HTML[
        HTML.index('calendar(){ openSheet("🗓 Google Calendar"'):
        HTML.index('calc(){ openSheet("Расчёты"')
    ]
    assert "window.location.assign(data.authorization_url)" in calendar_slice
    assert "window.open" not in calendar_slice
    assert "eventList.replaceChildren()" in calendar_slice
    assert "title.textContent=item.title" in calendar_slice
    assert "ActionCenter.refreshBadge()" in calendar_slice


def test_oauth_callback_reopens_calendar_and_cleans_url():
    assert 'startupPanel.get("panel")==="calendar"' in HTML
    assert 'history.replaceState({},"",window.location.pathname)' in HTML
    assert "PANELS.calendar()" in HTML


def test_whisper_message_reflects_real_cache_instead_of_fake_download():
    assert "качается модель ~500 МБ" not in HTML
    assert "модель уже установлена" in HTML
    assert "/api/diary/status" in HTML
