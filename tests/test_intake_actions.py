"""Разбор вымышленной переписки и страниц с сохранением цитат и квитанций."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit
import uuid

import pytest

import app
import attachments_inbox
import db
import inbox
import intake_actions
import quick_capture
import repo_tasks
import utils


SAMPLE = "Пришлите макет до четверга, в пятницу мы дадим ответ."
CAPTURED = "2031-05-05T10:00:00+07:00"  # понедельник


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "demo.sqlite3"))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2031, 5, 6, 10, tzinfo=timezone(timedelta(hours=7))))
    yield
    db.reset_connection()


def fixture_item(attachment=False):
    identity = str(uuid.uuid4())
    if not attachment:
        inbox.add(identity, SAMPLE, captured_at=CAPTURED, source="mac", source_url="https://example.invalid/demo")
    else:
        with db.transaction() as conn:
            inbox.add(identity, "Эскиз.pdf", source="attachment", captured_at=CAPTURED, conn=conn)
            attachments_inbox._schema(conn)
            conn.execute("INSERT INTO inbox_attachments VALUES (?,?,?,?,?,?,'ready',2)",
                         (identity,"Эскиз.pdf","application/pdf",CAPTURED,"fixture",b"%PDF-test"))
            conn.executemany("INSERT INTO inbox_attachment_pages VALUES (?,?,?,?)",
                             [(identity, 1, "Оглавление", "оглавление"),
                              (identity, 2, SAMPLE, attachments_inbox._fold(SAMPLE))])
    return identity


def test_dates_and_ambiguity():
    def parse(text):
        return list(intake_actions.candidates(text, CAPTURED, 0).values())

    a,b = parse(SAMPLE)
    assert (a["kind"], a["due"], a["title"]) == ("task","2031-05-08","Отправить макет")
    assert (b["kind"], b["due"], b["title"]) == ("watch","2031-05-09","Проверить ответ")
    assert a["quote"] in SAMPLE and b["quote"] in SAMPLE
    assert parse("Уточните число завтра в 15:00.")[0]["due"] == "2031-05-06 15:00"
    assert parse("Отправьте макет до 12.01.")[0]["due"] == "2032-01-12"
    assert parse("Пришлите эскиз до 5 июня в 12:30.")[0]["due"] == "2031-06-05 12:30"
    dialogue = parse("Вы: Я отправлю макет до четверга.\nСобеседник: Мы дадим ответ в пятницу.")
    assert [(item["kind"], item["due"]) for item in dialogue] == [("task", "2031-05-08"), ("watch", "2031-05-09")]
    assert parse("Автор: Мы отправим макет завтра.")[0]["kind"] == ""
    for text in ["Мы не сможем отправить до четверга.", "Не нужно присылать завтра.", "Получили смету?",
                 "Сможете прислать эскиз?", "Мы уже отправили макет вчера."]:
        assert not parse(text)
    assert parse("Отправить в пятницу или в понедельник")[0]["due"] == ""
    assert parse("Счёт до пятницы") == []


@pytest.mark.parametrize("attachment", [False, True])
def test_partial_confirms_edit_retry_and_source(profile, attachment):
    ident = fixture_item(attachment)
    path = "/api/inbox/" + ident + "/actions?page=" + ("2" if attachment else "0")
    client = app.app.test_client()
    first, second = client.get(path).json["items"]
    assert not repo_tasks.list_tasks()
    body = {"items":[dict(first,title="Подготовить новый макет")]}
    def confirm(_):
        try:
            return app.app.test_client().post(path,json=body).status_code
        finally:
            db.reset_connection()
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(confirm, range(6))) == [200]*6
    assert client.get(path).json["items"] == [second]
    original = quick_capture.task_capture(repo_tasks.list_tasks()[0]["id"])
    assert original["selection"] == first["quote"]
    assert original["source_url"] == ("" if attachment else "https://example.invalid/demo")
    assert len(repo_tasks.list_tasks()) == 1
    assert client.post(path, json={"items":[first]}).status_code == 409
    body = {"items":[second]}
    assert client.post(path,json=body).json["items"] == []
    saved = inbox.get(ident)["tasks"]
    assert len(saved)==2 and saved[1]["received"]==0
    assert saved[0]["quote"]==first["quote"] and saved[1]["page"]==(2 if attachment else 0)
    evidence = client.get("/api/tasks/" + str(saved[1]["id"]) + "/capture").json["capture"]
    assert evidence["intake"]["entry_id"] == ident and evidence["intake"]["page"] == (2 if attachment else 0)
    assert evidence["selection"] == second["quote"]
    assert client.get("/api/inbox/" + ident).json["item"]["tasks"] == saved
    inbox.review(ident,"archive",[])
    assert client.post(path,json=body).status_code==200
    assert len(repo_tasks.list_tasks())==2


def test_ambiguous_date_validation_and_atomic_batch(profile):
    identity = str(uuid.uuid4())
    inbox.add(identity, "Пришлите эскиз завтра. Проверьте дату в четверг или пятницу.",
              source="mac", captured_at=CAPTURED)
    path = "/api/inbox/" + identity + "/actions"
    client = app.app.test_client()
    first, second = client.get(path).json["items"]
    assert second["due"]==""
    assert client.post(path, json={"items":[first,second]}).status_code==400
    assert not repo_tasks.list_tasks()
    assert client.post(path,json={"items":[first,dict(second,without_due=True)]}).status_code==200


def test_dialog_on_mac_creates_task_from_second_ocr_page(profile, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    identity = fixture_item(True)
    client = app.app.test_client()
    monkeypatch.setattr(attachments_inbox, "_native", lambda *_: b"test jpeg")
    interface = Path(__file__).resolve().parents[1] / "interface"
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Для проверки нужен Chromium")
        with driver.chromium.launch(executable_path=driver.chromium.executable_path) as browser:
            page = browser.new_page(viewport={"width":390,"height":844}, reduced_motion="reduce")
            page.set_default_timeout(6000)
            def serve(route):
                url = urlsplit(route.request.url)
                if url.hostname!="sputnik.test":
                    return route.abort()
                if url.path=="/":
                    return route.fulfill(path=interface / "index.html",content_type="text/html")
                if url.path.startswith("/assets/"):
                    return route.fulfill(path=interface / "assets" / Path(url.path).name)
                if url.path.startswith("/api/inbox"):
                    response = client.open(url.path, method=route.request.method, query_string=url.query,
                                           json=route.request.post_data_json)
                    return route.fulfill(status=response.status_code, body=response.data, content_type=response.mimetype)
                return route.fulfill(json={})
            page.route("**/*",serve)
            page.goto("http://sputnik.test/?panel=inbox")
            page.get_by_role("button",name="Открыть вложение",exact=True).click()
            page.get_by_role("button",name="Следующая страница").click()
            page.get_by_role("button",name="Разобрать страницу в задачи").click()
            dialog=page.get_by_role("dialog",name="Разбор в задачи")
            playwright.expect(dialog.get_by_text("Страница 2 из 2")).to_be_visible()
            fields=dialog.locator("fieldset")
            playwright.expect(fields).to_have_count(2)
            fields.first.get_by_label("Действие",exact=True).fill("Отправить проверенный макет")
            fields.nth(1).get_by_text("Включить в план").click()
            dialog.get_by_role("button",name="Подтвердить выбранные").click()
            playwright.expect(fields).to_have_count(1)
            dialog.get_by_role("button",name="Подтвердить выбранные").click()
            dialog.get_by_role("button",name="Завершить разбор входящего").click()
            playwright.expect(dialog).to_have_count(0)
    tasks = inbox.get(identity)["tasks"]
    assert [t["text"] for t in tasks]==["Отправить проверенный макет","Проверить ответ"]
    assert all(t["page"]==2 for t in tasks)
