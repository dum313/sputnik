"""Проверки быстрого ввода в отдельной SQLite и на приватном pasteboard macOS."""

from datetime import datetime
from pathlib import Path
import json
import plistlib
import subprocess
import sys
import uuid

import pytest

import app
import db
import quick_capture
import repo_tasks
import utils
from scripts import install_capture_service as installer


@pytest.fixture
def capture_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "tasks.db"))
    db.reset_connection()
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2030, 1, 13, 8))
    yield
    db.reset_connection()


def test_selection_note_source_and_reminder_survive_retries(capture_db):
    request = str(uuid.uuid4())
    args = ("Синтетическая выдержка\nиз двух строк.", "Вернуться завтра", "https://example.invalid/notes")
    task = quick_capture.save_capture(*args, request_id=request)
    assert task["text"] == "Вернуться" and task["due"] == "2030-01-14 09:00"
    assert quick_capture.save_capture(*args, request_id=request)["id"] == task["id"]
    with pytest.raises(ValueError):
        quick_capture.save_capture("Другой фрагмент", *args[1:], request_id=request)
    assert len(repo_tasks.list_tasks()) == 1
    client = app.app.test_client()
    source = "/api/tasks/%s/capture" % task["id"]
    assert client.get(source).get_json()["capture"] == {"selection": args[0], "source_url": args[2]}
    assert repo_tasks.check_reminders("2030-01-14 09:00")[0]["id"] == task["id"]
    assert not repo_tasks.check_reminders("2030-01-14 09:01")
    repo_tasks.remove_task(task["id"])
    assert client.get(source).get_json() == {"capture": None}


def test_capture_validates_time_and_link_and_keeps_full_text(capture_db):
    text = "Тестовый фрагмент " * 40
    task = quick_capture.save_capture(text, source_url="javascript:untrusted()", request_id=str(uuid.uuid4()))
    assert not task["due"] and len(task["text"]) <= 120
    assert quick_capture.task_capture(task["id"]) == {"selection": text, "source_url": ""}
    with pytest.raises(ValueError):
        quick_capture.save_capture(text, "вернуться завтра в 36:50", request_id=str(uuid.uuid4()))
    assert len(repo_tasks.list_tasks()) == 1


def test_capture_does_not_schedule_an_elapsed_time(capture_db, monkeypatch):
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2030, 1, 13, 17))
    key = str(uuid.uuid4())
    for note in ("вернуться сегодня", "вернуться сегодня в 12:00", "вернуться 2030-01-12"):
        with pytest.raises(ValueError, match="будущее время"):
            quick_capture.save_capture("Тестовая идея", note, request_id=key)
    assert not repo_tasks.list_tasks()
    saved = quick_capture.save_capture("Тестовая идея", "вернуться сегодня в 18:00", request_id=key)
    assert saved["due"] == "2030-01-13 18:00"


def test_mac_installer_leaves_existing_service_untouched(tmp_path, monkeypatch):
    folder = tmp_path / "Library" / "Services"
    existing = folder / (installer.NAME + ".app") / "Contents"
    existing.mkdir(parents=True)
    path = existing / "Info.plist"
    before = plistlib.dumps({"CFBundleIdentifier": "org.example.existing"})
    path.write_bytes(before)
    monkeypatch.setattr(installer, "run", lambda *_: pytest.fail("Нельзя заменять чужую службу"))
    with pytest.raises(ValueError):
        installer.install(installer.PROJECT, folder)
    assert path.read_bytes() == before


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit доступен в macOS")
def test_mac_service_reads_only_the_supplied_pasteboard():
    script = (installer.PROJECT / "scripts/macos/capture-service.js").read_text()
    # Выполняем код как скрипт с отдельным буфером, без регистрации службы.
    script += """
    function run() {
      const board = $.NSPasteboard.pasteboardWithUniqueName;
      try {
        board.setStringForType("Проверка выделения", $.NSPasteboardTypeString);
        board.setStringForType("https://example.invalid/source", $.NSPasteboardTypeURL);
        return JSON.stringify(selectedContent(board));
      } finally { board.releaseGlobally; }
    }
    """
    actual = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-"], input=script, text=True,
                            check=True, capture_output=True, timeout=10)
    assert json.loads(actual.stdout) == {"selection": "Проверка выделения", "source_url": "https://example.invalid/source"}


def test_saved_selection_opens_in_task_card(capture_db):
    playwright = pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlsplit
    interface = Path(__file__).resolve().parents[1] / "interface"
    quick_capture.save_capture("Длинная выдержка из тестового документа", "Проверить рисунок завтра",
                               "https://example.invalid/drawing", request_id=str(uuid.uuid4()))
    client = app.app.test_client()
    with playwright.sync_playwright() as engine:
        if not Path(engine.chromium.executable_path).is_file():
            pytest.skip("Нужен Chromium Playwright")
        with engine.chromium.launch(executable_path=engine.chromium.executable_path) as browser:
            page = browser.new_page(reduced_motion="reduce")
            page.set_default_timeout(4500)
            page.clock.set_fixed_time("2030-01-13T09:00:00+07:00")

            def serve(route):
                url = urlsplit(route.request.url)
                if url.hostname != "sputnik.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=interface / "index.html", content_type="text/html")
                if url.path.startswith("/assets/"):
                    return route.fulfill(path=interface / "assets" / Path(url.path).name)
                if url.path == "/api/tasks" or url.path.endswith("/capture"):
                    response = client.get(url.path, query_string=url.query)
                    return route.fulfill(status=response.status_code, json=response.json)
                return route.fulfill(json={})

            page.route("**/*", serve)
            page.goto("http://sputnik.test/")
            page.locator('#app-sidebar [data-pf-view="tasks"]').click()
            page.get_by_role("button", name="Предстоящие", exact=True).click()
            page.get_by_role("button", name="Проверить рисунок", exact=False).first.click()
            playwright.expect(page.get_by_text("Длинная выдержка из тестового документа", exact=True)).to_be_visible()
            playwright.expect(page.get_by_role("link", name="Открыть источник")).to_have_attribute(
                "href", "https://example.invalid/drawing")
