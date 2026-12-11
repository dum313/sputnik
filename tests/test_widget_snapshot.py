from datetime import datetime, timedelta, timezone

import pytest

import db
import google_calendar
import local_agenda
import repo_tasks
import utils
import widget_snapshot


@pytest.fixture
def clock(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "widget.db"))
    local = datetime(2026, 1, 15, 12, 0, tzinfo=timezone(timedelta(hours=7)))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: local)
    monkeypatch.setattr(local_agenda, "configured", lambda: False)
    monkeypatch.setattr(google_calendar, "status", lambda: {"connected": False})
    yield local
    db.reset_connection()


def test_empty_and_disconnected(clock):
    assert widget_snapshot.snapshot() == {
        "updated_at": int(clock.timestamp()), "meeting": None, "calendar": "unconfigured",
        "task": None, "pledge": None,
    }


def test_nearest_timed_meeting_and_canonical_task_and_pledge(clock, monkeypatch):
    soon = (clock + timedelta(minutes=20)).isoformat()
    monkeypatch.setattr(local_agenda, "configured", lambda: True)
    monkeypatch.setattr(local_agenda, "list_upcoming", lambda days: [
        {"id": "all-day", "all_day": True},
        {"id": "later", "title": "Позже", "start": (clock + timedelta(days=1)).isoformat()},
        {"id": "near", "title": "Встреча", "start": soon, "location": "Не отправлять"},
    ])
    ordinary = repo_tasks.add_task("Задача", "2026-01-15 18:00")
    repo_tasks.add_task("Позже", "2026-01-16")
    repo_tasks.add_task("Без срока", "")
    early = repo_tasks.add_task("Прошедший срок", "2026-01-15")
    for index, (due, received) in enumerate([("2026-01-14", 1), ("2026-01-20", 0),
                                               ("2026-01-10", 0)]):
        tracked = repo_tasks.add_task("Обещание", due)
        db.get_connection().execute("INSERT INTO pledge_tracking(source_key,task_id,received) VALUES (?,?,?)",
                                    (f"sample-{index}", tracked["id"], received))
    repo_tasks.complete_task(early["id"])
    snapshot = widget_snapshot.snapshot()
    assert snapshot["meeting"] == {"id": "near", "source": "local", "title": "Встреча",
                                   "at": int(datetime.fromisoformat(soon).timestamp())}
    assert snapshot["task"]["id"] == str(ordinary["id"])
    assert snapshot["pledge"]["id"] == str(tracked["id"])
    assert snapshot["calendar"] == "ready"


def test_calendar_unavailable_keeps_task(clock, monkeypatch):
    def unavailable(days):
        raise google_calendar.CalendarError("Недоступен")

    monkeypatch.setattr(google_calendar, "status", lambda: {"connected": True})
    monkeypatch.setattr(google_calendar, "list_upcoming", unavailable)
    task = repo_tasks.add_task("Без срока", "")
    snapshot = widget_snapshot.snapshot()
    assert snapshot["calendar"] == "unavailable"
    assert snapshot["meeting"] is None
    assert snapshot["task"] == {"id": str(task["id"]), "title": "Без срока", "at": None}


def test_widget_tap_opens_exact_cabinet_card():
    from pathlib import Path
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.sync_api")
    interface = Path(__file__).resolve().parents[1] / "interface"
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Для проверки нужен Chromium Playwright")
        browser = driver.chromium.launch(executable_path=driver.chromium.executable_path)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            def serve(route):
                url = urlsplit(route.request.url)
                if url.hostname != "sputnik.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=interface / "index.html", content_type="text/html")
                if url.path.startswith("/assets/"):
                    asset = interface / "assets" / Path(url.path).name
                    if asset.is_file():
                        return route.fulfill(path=asset)
                if url.path == "/api/tasks/41":
                    return route.fulfill(json={"id": 41, "text": "Выбранная карточка", "done": False})
                if url.path == "/api/meeting-brief":
                    assert "event=meeting42" in url.query and "source=local" in url.query
                    return route.fulfill(json={"source": "local", "projects": [], "event": {
                        "id": "meeting42", "title": "Выбранная встреча", "start": "2026-01-15T15:00:00+07:00"}})
                return route.fulfill(json={"tasks": [], "files": [], "messages": [], "clients": [], "items": []})
            page.route("**/*", serve)
            for kind in ("task", "pledge"):
                page.goto("http://sputnik.test/?widget=" + kind + "&id=41")
                playwright.expect(page.locator("#context-drawer-title")).to_have_text("Выбранная карточка")
            page.goto("http://sputnik.test/?widget=meeting&id=meeting42&source=local")
            playwright.expect(page.locator("#meeting-brief")).to_contain_text("Выбранная встреча")
        finally:
            browser.close()
