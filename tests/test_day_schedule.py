"""Распределение задач на синтетических расписаниях, без обращения к календарю."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

import app as app_module
import day_dispatcher as day
import google_calendar as calendar


ZONE = ZoneInfo("Asia/Krasnoyarsk")
START = datetime(2030, 6, 14, 9, 0, tzinfo=ZONE)


def task(key, due=""):
    return {"id": key, "text": f"Учебное дело {key}", "due": due, "done": False}


@pytest.fixture
def planning(monkeypatch):
    monkeypatch.setattr(day.utils, "krasnoyarsk_now", lambda: START)
    monkeypatch.setattr(day.tasks_planner, "list_tasks", lambda: [task(1), task(2), task(3)])
    monkeypatch.setattr(calendar, "busy_intervals", lambda *_: pytest.fail("Запрос в календарь"))
    return app_module.app.test_client()


@pytest.mark.parametrize("offset", range(20))
def test_calendar_windows_do_not_overlap_on_twenty_agendas(planning, monkeypatch, offset):
    gap = 15 + offset
    busy = [(START + timedelta(minutes=gap), START + timedelta(minutes=gap + 30)),
            (START + timedelta(minutes=gap + 15), START + timedelta(minutes=gap + 40))]
    monkeypatch.setattr(calendar, "busy_intervals", lambda *_: list(reversed(busy)))
    entries = [{"id": 1, "minutes": 50}, {"id": 2, "minutes": gap}, {"id": 3, "minutes": 90}]
    plan = planning.post("/api/day/schedule", json={"until": "11:15", "tasks": entries}).get_json()
    assert plan["source"] == "calendar"
    assert [slot["id"] for slot in plan["scheduled"]] == [2, 1]
    assert [slot["id"] for slot in plan["unscheduled"]] == [3]
    occupied = busy.copy()
    for slot in plan["scheduled"]:
        start, end = map(datetime.fromisoformat, (slot["start"], slot["end"]))
        assert end - start == timedelta(minutes=slot["minutes"])
        assert START <= start < end <= START.replace(hour=11, minute=15)
        assert all(start >= finish or end <= begin for begin, finish in occupied)
        occupied.append((start, end))


def test_short_task_does_not_split_only_long_window(planning):
    plan = planning.post("/api/day/schedule", json={
        "until": "11:00", "manual_busy": [{"start": "10:00", "end": "10:40"}],
        "tasks": [{"id": 1, "minutes": 20}, {"id": 2, "minutes": 60}]}).get_json()
    assert [slot["id"] for slot in plan["scheduled"]] == [2, 1]
    assert not plan["unscheduled"]


def test_manual_selection_validates_deadlines_timezones_and_past_cutoffs(planning, monkeypatch):
    monkeypatch.setattr(day.tasks_planner, "list_tasks", lambda: [
        task(1, "2030-06-14"), task(2, "2030-06-14 09:30"), task(3, "2030-07-01")])
    plan = day.preview_schedule({"until": "10:00", "manual_busy": []}, START.astimezone(timezone.utc))
    assert [slot["id"] for slot in plan["scheduled"]] == [2, 1]
    assert plan["source"] == "manual"
    assert plan["scheduled"][0]["start"] == START.isoformat()
    exact = planning.post("/api/day/schedule", json={
        "until": "11:00", "manual_busy": [{"start": "09:00", "end": "09:20"}],
        "tasks": [{"id": 2, "minutes": 15}]}).get_json()
    assert not exact["scheduled"]
    assert "до срока" in exact["unscheduled"][0]["reason"]
    for payload in ({"until": "08:00"}, {"until": "25:00"}, {"tasks": [{"id": 4}]},
                    {"tasks": [{"id": 1, "minutes": 0}]}, {"tasks": [{"id": 1}, {"id": 1}]},
                    {"manual_busy": [{"start": "12:00", "end": "11:00"}]}):
        assert planning.post("/api/day/schedule", json=payload).status_code == 400


def test_schedule_chat_calendar_unavailable_and_empty(planning, monkeypatch):
    def disconnected(*_):
        raise calendar.CalendarNotReady("Календарь недоступен.")
    monkeypatch.setattr(calendar, "busy_intervals", disconnected)
    failed = planning.post("/api/day/schedule", json={})
    assert failed.status_code == 409
    assert "scheduled" not in failed.get_json()
    command = "Распланируй день до шести"
    assert "вручную" in app_module._task_list_answer(command)
    monkeypatch.setattr(calendar, "busy_intervals", lambda *_: [])
    answer = app_module._task_list_answer(command)
    assert "План до 18:00" in answer
    assert "09:00–09:30" in answer
    monkeypatch.setattr(day.tasks_planner, "list_tasks", lambda: [])
    assert "нет" in app_module._task_list_answer(command)


def test_busy_reader_exhausts_pages_skips_free_and_declined_and_converts_all_day(monkeypatch):
    event = {"start": {"date": "2030-06-14"}, "end": {"date": "2030-06-15"}}
    second = {"start": {"dateTime": "2030-06-14T03:00:50Z"}, "end": {"dateTime": "2030-06-14T03:30:05Z"}}
    class Events:
        def events(self):
            return self

        def list(self, **args):
            assert args["singleEvents"] and args["calendarId"] == "primary"
            self.page = args["pageToken"]
            return self

        def execute(self):
            if not self.page:
                return {"items": [dict(event, transparency="transparent"), dict(event, status="cancelled"),
                                  dict(event, attendees=[{"self": True, "responseStatus": "declined"}]), event],
                        "timeZone": "Europe/Moscow", "nextPageToken": "next"}
            return {"items": [second]}

    monkeypatch.setattr(calendar, "_service", Events)
    actual = calendar.busy_intervals(START, START + timedelta(hours=2))
    assert actual == [(START.replace(hour=4), START.replace(hour=4) + timedelta(days=1)),
                      (START.replace(hour=10, second=50), START.replace(hour=10, minute=30, second=5))]
    assert day._free_windows(START, START + timedelta(hours=2), actual[1:])[-1][0] == START.replace(hour=10, minute=31)
    assert day._free_windows(START, START + timedelta(hours=2), actual) == []


def test_select_durations_and_manual_meeting_in_mac_browser(planning):
    playwright = pytest.importorskip("playwright.sync_api")
    interface = Path(__file__).resolve().parents[1] / "interface"
    tasks = [dict(task(1), bucket="undated"), dict(task(2), bucket="undated")]
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Нужен Chromium Playwright")
        browser = driver.chromium.launch(executable_path=driver.chromium.executable_path)
        try:
            page = browser.new_page()
            def serve(route):
                url = urlsplit(route.request.url)
                if url.hostname != "jarvis.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=interface / "index.html", content_type="text/html")
                if "/assets/" in url.path and (interface / "assets" / Path(url.path).name).is_file():
                    return route.fulfill(path=interface / "assets" / Path(url.path).name)
                if url.path == "/api/day/overview":
                    return route.fulfill(json={"date": "2030-06-14", "timeline": tasks, "summary": {"active": 2}})
                if url.path == "/api/day/schedule":
                    response = planning.post(url.path, json=route.request.post_data_json)
                    return route.fulfill(status=response.status_code, json=response.get_json())
                return route.fulfill(json={})

            page.route("**/*", serve)
            page.goto("http://jarvis.test/")
            panel = page.locator(".pf-schedule")
            panel.locator("summary").click()
            panel.get_by_label("До какого времени").fill("10:00")
            panel.get_by_label("Занятость").select_option("manual")
            panel.get_by_label("Занятые часы").fill("09:00–09:35")
            panel.get_by_label("Длительность в минутах: Учебное дело 1").fill("20")
            panel.get_by_role("button", name="Подобрать окна").click()
            playwright.expect(panel).to_contain_text("09:35–09:55")
            playwright.expect(panel).to_contain_text("Не помещаются")
            playwright.expect(panel.get_by_role("button", name="На завтра")).to_be_visible()
        finally:
            browser.close()
