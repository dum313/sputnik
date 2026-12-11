"""Общие входящие в синтетическом профиле."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest

import app
import db
import inbox
import mobile_companion as mobile
import mobile_reminders
import quick_capture
import repo_tasks
import utils


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "test.db"))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2031, 5, 6, 10, tzinfo=timezone(timedelta(hours=7))))
    yield tmp_path
    db.reset_connection()


def test_offline_mobile_to_desktop_review_and_reminder(profile):
    token_url = mobile.create_pairing(profile, "127.0.0.1", 5058)
    code = parse_qs(urlsplit(token_url).query)["code"][0]
    folder = profile / ".sputnik-mobile"
    token = mobile._pair(folder, {"code": code})["token"]
    ident = str(uuid.uuid4())
    payload = {"kind": "inbox", "request_id": ident, "captured_at": "2031-05-05T20:00:00Z",
               "text": "Проверить рисунок https://example.invalid/drawing"}
    for _ in range(2):
        mobile._capture(folder, token, payload)
    client = app.app.test_client()
    item, = client.get("/api/inbox").json["items"]
    assert item["id"] == ident and item["source_url"] == "https://example.invalid/drawing"
    assert item["captured_at"] == "2031-05-06T03:00:00+07:00"
    assert not repo_tasks.list_tasks()
    route = "/api/inbox/" + ident + "/review"
    body = {"action": "watch", "tasks": [{"title": "Проверить рисунок", "due": "2031-05-06 11:00"}]}
    assert client.post(route, json={"action": "watch", "tasks": [{"title": "Проверить"}]}).status_code == 400
    item = client.post(route, json=body).json["item"]
    assert client.post(route, json=body).json["item"] == item
    assert client.post(route, json={"action": "archive"}).status_code == 409
    assert not client.get("/api/inbox").json["items"]
    task, = item["tasks"]
    assert quick_capture.task_capture(task["id"])["selection"] == payload["text"]
    reminder, = mobile_reminders.snapshot()["items"]
    assert reminder["kind"] == "pledge"
    receive = "/api/inbox/%s/tasks/%d/receive" % (ident, task["id"])
    for _ in range(2):
        assert client.post(receive).json["item"]["tasks"][0]["received"] == 1
    assert not repo_tasks.list_tasks()
    assert len(client.get("/api/inbox?state=reviewed").json["items"]) == 1
    with pytest.raises(mobile.MobileError) as error:
        mobile._capture(folder, token, dict(payload, source_url="https://example.invalid/changed"))
    assert error.value.status == 409


def test_parallel_review_and_transaction_rollback(profile, monkeypatch):
    identity = str(uuid.uuid4())
    inbox.add(identity, "Исходник", source="mac")
    tasks = [{"title": "Первая задача"}, {"title": "Вторая задача"}]
    add = repo_tasks.add_task

    def fail_on_second(text, *args, **kwargs):
        if text == tasks[1]["title"]:
            raise RuntimeError("synthetic failure")
        return add(text, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(repo_tasks, "add_task", fail_on_second)
        with pytest.raises(RuntimeError):
            inbox.review(identity, "task", tasks)
    assert not repo_tasks.list_tasks() and inbox.get(identity)["reviewed_at"] is None

    def retry(_):
        try:
            return inbox.review(identity, "task", tasks)
        finally:
            db.reset_connection()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(retry, range(8)))
    assert all(item == results[0] for item in results) and len(repo_tasks.list_tasks()) == 2
    for task in results[0]["tasks"]:
        repo_tasks.remove_task(task["id"])
    assert all(item["id"] is None for item in inbox.get(identity)["tasks"])
    assert not inbox.list_page("open")["items"]


def test_voice_separate_confirmations_preserve_transcript_and_unsent_drafts(profile):
    ident = str(uuid.uuid4())
    inbox.add(ident, "", source="voice")
    drafts = [{"title": "Первый шаг"}, {"title": "Второй шаг"}]
    text = "Исходная расшифровка с двумя поручениями."
    inbox.set_transcript(ident, text, drafts)
    first = [dict(drafts[0], draft_index=0)]
    assert not inbox.review(ident, "task", first)["reviewed_at"]
    assert len(inbox.list_page()["items"]) == 1
    second = [dict(drafts[1], draft_index=1, title="Уточнённый шаг")]
    assert inbox.review(ident, "task", second)["reviewed_at"]
    result = inbox.review(ident, "task", first)
    assert result["transcript"] == text and len(result["tasks"]) == 2
    assert all(quick_capture.task_capture(t["id"])["selection"] == text for t in result["tasks"])
    changed = [dict(drafts[0], draft_index=0, title="Изменённый первый шаг")]
    with pytest.raises(inbox.Conflict):
        inbox.review(ident, "task", changed)


def test_page_history_form_validation(profile):
    client = app.app.test_client()
    ident = str(uuid.uuid4())
    assert client.post("/api/inbox", json={"request_id": ident, "text": "Пример", "source_url": "javascript:void(0)"}).status_code == 400
    item = client.post("/api/inbox", json={"request_id": ident, "text": "Пример"}).json["item"]
    assert item["source"] == "mac"
    assert client.post("/api/inbox", json={"request_id": ident, "text": "Другой пример"}).status_code == 409
    assert client.get("/api/inbox?before=9223372036854775808").status_code == 400
    for index in range(30):
        inbox.add(uuid.uuid4(), "Пример %d" % index, source="mac")
    first = inbox.list_page()
    assert len(first["items"]) == 30
    assert [i["id"] for i in inbox.list_page(before=first["before"])["items"]] == [ident]


def test_browser_shared_entry_edit_confirm_and_history(profile):
    playwright = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1] / "interface"
    client = app.app.test_client()
    with playwright.sync_playwright() as engine:
        if not Path(engine.chromium.executable_path).is_file():
            pytest.skip("Нужен Chromium Playwright")
        with engine.chromium.launch(executable_path=engine.chromium.executable_path) as browser:
            page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            page.set_default_timeout(5000)

            def serve(route):
                url = urlsplit(route.request.url)
                if url.hostname != "sputnik.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=root / "index.html", content_type="text/html")
                if url.path.startswith("/assets/"):
                    return route.fulfill(path=root / "assets" / Path(url.path).name)
                if url.path.startswith("/api/inbox"):
                    res = client.open(url.path, method=route.request.method, query_string=url.query,
                                      json=route.request.post_data_json)
                    return route.fulfill(status=res.status_code, json=res.json)
                return route.fulfill(json={})

            page.route("**/*", serve)
            page.goto("http://sputnik.test/?panel=inbox")
            playwright.expect(page.locator("#pf-section-title")).to_have_text("Входящие")
            page.get_by_label("Текст входящего").fill("Сверить тестовый макет")
            page.get_by_label("Ссылка на источник").fill("https://example.invalid/source")
            page.get_by_role("button", name="Во входящие", exact=True).click()
            page.get_by_role("button", name="Взять на контроль").click()
            page.get_by_label("Название задачи").fill("Получить ответ по макету")
            page.get_by_label("Когда проверить").fill("2031-05-06T14:30")
            page.get_by_role("button", name="Подтвердить контроль").click()
            playwright.expect(page.get_by_text("Новых входящих нет.", exact=True)).to_be_visible()
            page.get_by_role("button", name="Разобранные", exact=True).click()
            playwright.expect(page.get_by_role("link", name="Открыть источник")).to_have_attribute("href", "https://example.invalid/source")
            page.get_by_role("button", name="Результат получен").click()
            playwright.expect(page.get_by_text("Получено · 2031-05-06 14:30")).to_be_visible()
            assert not repo_tasks.list_tasks()
