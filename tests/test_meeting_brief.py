"""Подготовка к вымышленным встречам и переход к исходным материалам."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import pytest

import agent_core
import app
import config
import db
import diary
import google_calendar
import local_agenda
import repo_tasks
import utils


@pytest.fixture()
def meetings(tmp_path, monkeypatch):
    now = datetime(2030, 4, 5, 10, tzinfo=timezone(timedelta(hours=7)))
    docs = tmp_path / "documents"
    for name in ("Мастерская", "Выставка"):
        (docs / name).mkdir(parents=True)
        (docs / name / "смета.txt").write_text("Оглавление.\n\nМатериалы и смета на освещение.", encoding="utf-8")
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(docs))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "index"))
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(tmp_path / "notes"))
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "scheduled.db"))
    monkeypatch.setattr(app, "CHAT_FILE", str(tmp_path / "chat.json"))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: now)
    agent_core.index_workspace(str(docs))
    def event(key, hours, title, series=""):
        return {"id": key, "start": (now + timedelta(hours=hours)).isoformat(), "all_day": False,
                "series_id": series, "title": title, "location": ""}
    events = [dict(event("allday", 1, "Весь день"), all_day=True), event("past", -1, "Истёкшая"),
              event("current", 1, "Встреча", "series"), event("future", 2, "Следующий раз", "series")]
    monkeypatch.setattr(local_agenda, "configured", lambda: True)
    monkeypatch.setattr(local_agenda, "list_upcoming", lambda days: events)
    def no_google(*args):
        pytest.fail("При выбранном локальном календаре Google не требуется")
    monkeypatch.setattr(google_calendar, "list_upcoming", no_google)
    diary.save_diary_note("Мастерская.\nЯ пришлю смету к пятнице.\nКакой светильник подойдёт?", when=now)
    diary.save_diary_note("Выставка.\nЯ куплю билеты.", when=now)
    diary.save_diary_note("Мастерская и Выставка.\nЯ закажу оформление.", when=now)
    repo_tasks.add_task("Мастерская — проверить цвет")
    repo_tasks.add_task("Выставка — сверить билеты")
    yield events
    db.reset_connection()


def test_next_meeting_scoped_choice_persists_and_sources_open(meetings, tmp_path, monkeypatch):
    client = app.app.test_client()
    first = client.get("/api/meeting-brief").get_json()
    assert first["event"]["id"] == "current" and first["source"] == "local" and not first["project"]
    assert set(first["projects"]) == {"Мастерская", "Выставка"}
    url = "/api/meeting-brief?event=current&source=local"
    chosen = client.post(url, json={"kind":"folder", "project":"Мастерская", "scope":first["scope"]})
    assert chosen.status_code == 200
    brief = chosen.get_json()
    card, = brief["agreements"]
    question, = brief["questions"]
    assert card["quote"].startswith("Я пришлю") and not card["closed"]
    quote = client.get("/api/diary/pledge-source", query_string={"note":card["note"], "anchor":card["anchor"]})
    assert quote.get_json()["quote"] == card["quote"]
    opened = client.get("/api/diary/pledge-source", query_string={"note":question["note"], "anchor":question["anchor"], "kind":"question"})
    assert opened.get_json()["quote"] == "Какой светильник подойдёт?"
    assert [task["text"] for task in brief["tasks"]] == ["Мастерская — проверить цвет"]
    task_url = "/api/tasks/" + str(brief["tasks"][0]["id"])
    assert client.get(task_url).get_json()["text"] == "Мастерская — проверить цвет"
    repo_tasks.remove_task(brief["tasks"][0]["id"])
    assert client.get(task_url).status_code == 404
    doc, = brief["documents"]
    assert doc["path"] == "Мастерская/смета.txt"
    assert agent_core.document_passage(doc["source_id"], doc["position"])
    db.reset_connection()
    assert client.get("/api/meeting-brief?event=future").get_json()["project"] == "Мастерская"

    # Замена папки исключает использование старой привязки в новом источнике.
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(tmp_path / "missing"))
    assert client.get(url).get_json()["project"] is None
    assert client.post(url, json={"kind":"folder","project":"Мастерская","scope":first["scope"]}).status_code == 400


def test_exact_project_ambiguous_title_direct_chat_and_unavailable(meetings, monkeypatch):
    client = app.app.test_client()
    meetings[2]["title"] = "Мастерская и Выставка"
    assert client.get("/api/meeting-brief").get_json()["project"] is None
    meetings[2]["title"] = "Мастерская — освещение"
    brief = client.get("/api/meeting-brief").get_json()
    assert brief["project"] == "Мастерская"
    assert brief["documents"][0]["label"] == "Абзац 2"
    chat = client.post("/api/chat", json={"message":"Подготовь меня к следующей встрече"}).get_json()
    assert chat["meeting_brief"] is True and "Мастерская" not in str(client.get("/api/chat/history").get_json())
    meetings.clear()
    assert client.get("/api/meeting-brief").get_json()["event"] is None
    assert client.get("/api/meeting-brief?event=gone").status_code == 404
    monkeypatch.setattr(local_agenda, "configured", lambda: False)
    def offline(_):
        raise google_calendar.CalendarNotReady("Календарь не подключён.")
    monkeypatch.setattr(google_calendar, "list_upcoming", offline)
    assert client.get("/api/meeting-brief").status_code == 409


def test_project_topic_without_documents_and_explicit_google(meetings, monkeypatch):
    monkeypatch.setattr(google_calendar, "list_upcoming", lambda _: meetings)
    client = app.app.test_client()
    url = "/api/meeting-brief?event=current&source=google"
    chosen = client.post(url, json={"kind":"topic", "project":"Выставка"}).get_json()
    assert chosen["project"] == "Выставка" and chosen["source"] == "google"
    assert chosen["agreements"][0]["quote"] == "Я куплю билеты."
    assert not client.get("/api/meeting-brief?event=current&source=local").get_json()["project"]


def test_mac_browser_binds_project_and_opens_real_quote_and_document(meetings, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app.app, threaded=True)
    port = server.server_port
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setitem(app.app.config, "SERVER_NAME", f"127.0.0.1:{port}")
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as driver:
            chromium = driver.chromium
            if not Path(chromium.executable_path).is_file():
                pytest.skip("Для проверки нужен Chromium Playwright")
            with chromium.launch(executable_path=chromium.executable_path) as browser:
                page = browser.new_page(reduced_motion="reduce")
                page.set_default_timeout(6000)
                def serve(route):
                    url = urlsplit(route.request.url)
                    if url.hostname != "127.0.0.1" or url.port != port:
                        return route.abort()
                    if url.path.startswith("/api/") and not url.path.startswith(
                        ("/api/meeting-brief","/api/diary/pledge-source","/api/index/passage/","/api/chat")
                    ):
                        return route.fulfill(json={})
                    return route.continue_()
                page.route("**/*", serve)
                page.goto(f"http://127.0.0.1:{port}/")
                page.get_by_role("button",name="Открыть чат").first.click()
                page.locator("#chat-input").fill("Подготовь меня к следующей встрече")
                page.locator("#chat-send").click()
                panel = page.locator("#meeting-brief")
                panel.get_by_label("Проект встречи").select_option("Мастерская")
                panel.get_by_role("button", name="Связать со встречей").click()
                panel.get_by_role("button", name="Открыть реплику").click()
                playwright.expect(panel.locator("mark")).to_have_text("Я пришлю смету к пятнице.")
                panel.get_by_role("button", name="Какой светильник подойдёт?").click()
                playwright.expect(panel.locator("mark")).to_have_text("Какой светильник подойдёт?")
                panel.get_by_role("button", name="Мастерская/смета.txt", exact=False).click()
                playwright.expect(page.get_by_role("dialog",name="Найденное место в документе")).to_contain_text("Оглавление")
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_google_next_follows_pages_and_excludes_declined(monkeypatch):
    now = utils.krasnoyarsk_now()
    when = (now + timedelta(hours=1)).isoformat()
    item = {"id":"kept", "summary":"Разбор материалов", "recurringEventId":"series",
            "start":{"dateTime":when}, "end":{"dateTime":(now+timedelta(hours=2)).isoformat()}}
    class FakeEvents:
        def events(self):
            return self

        def list(self, **query):
            self.second = "pageToken" in query
            if self.second:
                assert query["pageToken"] == "more"
            return self

        def execute(self):
            if self.second:
                return {"items":[item]}
            return {"items":[dict(item, id="declined", attendees=[{"self":True,"responseStatus":"declined"}]),
                             dict(item, id="cancelled", status="cancelled")], "nextPageToken":"more"}
    monkeypatch.setattr(google_calendar, "_service", FakeEvents)
    result, = google_calendar.list_upcoming(30)
    assert result["id"] == "kept" and result["series_id"] == "series"
