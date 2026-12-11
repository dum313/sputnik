"""Передача реального контекста между кабинетом владельца и привязанным телефоном."""
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from werkzeug.serving import make_server
from werkzeug.test import Client
from werkzeug.wrappers import Response

import agent_core
import attachments_inbox
import app
import db
import inbox
import mobile_cabinet
import mobile_companion
import repo_tasks
import voice_inbox


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "db.sqlite"))
    link = mobile_companion.create_pairing(tmp_path, "127.0.0.1")
    code = parse_qs(urlsplit(link).query)["code"][0]
    token = mobile_companion._pair(tmp_path / ".sputnik-mobile", {"code": code})["token"]
    wrapped = mobile_cabinet._owner_app(app.app, tmp_path)
    yield app.app.test_client(), wrapped, {"Authorization": "Bearer " + token}
    db.reset_connection()


def test_direction_idempotency_and_revocation(profile, tmp_path):
    owner, wrapped, auth = profile
    phone = Client(wrapped, Response)
    task = repo_tasks.add_task("Проверить макет")
    body = {"request_id": str(uuid4()), "context": {"kind": "task", "id": task["id"]}}
    link = "/api/handoffs/" + body["request_id"]
    assert phone.get("/api/handoffs").status_code == 401
    assert owner.post("/api/handoffs", json=body).json["recipient"] == "android"
    assert owner.post("/api/handoffs", json=body).status_code == 200
    assert owner.get("/api/handoffs").json["items"] == []
    assert owner.get(link).status_code == 404 and owner.delete(link).status_code == 404
    listing = phone.get("/api/handoffs", headers=auth).json["items"]
    assert [row["id"] for row in listing] == [body["request_id"]]
    assert phone.get(link, headers=auth).json["record"]["id"] == task["id"]
    assert phone.post("/api/handoffs", json=body, headers=auth).status_code == 409
    assert phone.delete(link, headers=auth).status_code == 200
    assert owner.post("/api/handoffs", json=body).status_code == 200
    assert not phone.get("/api/handoffs", headers=auth).json["items"]
    mobile_companion.revoke_all(tmp_path)
    assert phone.get(link, headers=auth).status_code == 401


def test_attachment_handoff_keeps_page_and_uses_current_source(profile):
    owner, wrapped, auth = profile
    phone = Client(wrapped, Response)
    identity = str(uuid4())
    name = "Макет.pdf"
    inbox.add(identity, name, source="attachment")
    with db.transaction() as conn:
        attachments_inbox._schema(conn)
        conn.execute("""INSERT INTO inbox_attachments(id,name,mime,stamp,digest,original,state,page_count)
                        VALUES (?,?,'application/pdf','','',?,'ready',3)""", (identity,name,b""))
    ctx = {"kind":"attachment", "id":identity, "page":3}
    body = {"context":ctx, "request_id":str(uuid4())}
    assert phone.post("/api/handoffs", json=body, headers=auth).status_code == 200
    item, = owner.get("/api/handoffs").json["items"]
    assert item["label"] == "Макет.pdf · стр. 3"
    assert owner.get("/api/handoffs/" + item["id"]).json == {"context":ctx, "record":{"name":name}}
    assert phone.post("/api/handoffs", json={"context":dict(ctx, page=4), "request_id":str(uuid4())},
                      headers=auth).status_code == 404


@contextmanager
def server(application):
    listener = make_server("127.0.0.1", 0, application, threaded=True)
    worker = Thread(target=listener.serve_forever, daemon=True)
    worker.start()
    try:
        yield listener.server_port
    finally:
        listener.shutdown()
        worker.join(timeout=3)
        listener.server_close()


def test_transfer_live_paragraph_and_edited_voice_rows_both_ways(profile, tmp_path, monkeypatch):
    driver = pytest.importorskip("playwright.sync_api")
    _, wrapped, auth = profile
    docs = tmp_path / "documents"
    docs.mkdir()
    document = docs / "Образец.txt"
    document.write_text("Вступление.\n\nСинтетический абзац о рисунке.", encoding="utf-8")
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(docs))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "index"))
    agent_core.index_workspace(str(docs))
    hit, = agent_core.search_index("рисунке", locations=True)
    identity = str(uuid4())
    inbox.add(identity, "", source="voice")
    transcript = "Отправить эскиз. Проверить результат."
    inbox.set_transcript(identity, transcript, [{"title":"Отправить эскиз","due":None}, {"title":"Проверить результат","due":None}])
    with db.transaction() as conn:
        voice_inbox._schema(conn)
        conn.execute("INSERT INTO voice_inbox VALUES (?, '', '', ?, 'ready')", (identity, b""))

    with server(app.app) as mac_port, server(wrapped) as phone_port, driver.sync_playwright() as engine:
        monkeypatch.setenv("PORT", str(mac_port))
        monkeypatch.setitem(app.app.config, "SERVER_NAME", "127.0.0.1:" + str(mac_port))
        if not Path(engine.chromium.executable_path).is_file():
            pytest.skip("Нужен браузер Chromium")
        with engine.chromium.launch(executable_path=engine.chromium.executable_path) as browser:
            mac = browser.new_page()
            phone = browser.new_page(viewport={"width":390, "height":844})
            def setup(page, port, headers):
                def local(route):
                    url = urlsplit(route.request.url)
                    if url.hostname != "127.0.0.1" or url.port != port:
                        return route.abort()
                    if url.path.startswith("/api/") and not url.path.startswith(("/api/handoffs", "/api/inbox", "/api/index/passage/")):
                        return route.fulfill(json={})
                    return route.continue_(headers={**route.request.headers, **headers})
                page.route("**/*", local)
                page.set_default_timeout(6000)
                page.goto("http://127.0.0.1:" + str(port) + "/")
            setup(mac, mac_port, {})
            setup(phone, phone_port, auth)
            mac.evaluate("hit => window.SputnikDocument.open(hit)", hit)
            reader = mac.get_by_role("dialog", name="Найденное место в документе")
            reader.get_by_role("button", name="Продолжить на телефоне").click()
            driver.expect(reader).to_contain_text("Доступно на телефоне")
            phone.get_by_role("button", name="С другого устройства").click()
            phone.get_by_role("button", name="Образец.txt", exact=False).click()
            opened = phone.get_by_role("dialog", name="Найденное место в документе")
            driver.expect(opened.locator(".pf-found-passage")).to_have_text("Синтетический абзац о рисунке.")
            driver.expect(opened.locator("mark")).to_contain_text("рисунк")
            opened.get_by_role("button", name="Закрыть").click()
            phone.goto(f"http://127.0.0.1:{phone_port}/?panel=inbox")
            phone.get_by_role("button", name="Создать задачу", exact=True).click()
            phone.get_by_label("Название задачи").first.fill("Сохранённая правка")
            phone.get_by_label("Срок (Красноярск", exact=False).first.fill("2040-01-02T12:30")
            phone.get_by_label("Добавить этот черновик").last.uncheck()
            phone.get_by_role("button", name="Продолжить на Mac").click()
            driver.expect(phone.get_by_text("Доступно на Mac.")).to_be_visible()
            reader.get_by_role("button", name="Закрыть").click()
            mac.get_by_role("button", name="С другого устройства").click()
            mac.get_by_role("button", name="Черновик ·", exact=False).click()
            driver.expect(mac.get_by_label("Название задачи").first).to_have_value("Сохранённая правка")
            driver.expect(mac.get_by_label("Срок (Красноярск", exact=False).first).to_have_value("2040-01-02T12:30")
            driver.expect(mac.get_by_label("Добавить этот черновик").last).not_to_be_checked()
            assert not repo_tasks.list_tasks()
            mac.get_by_role("button", name="Добавить в план", exact=True).click()
            driver.expect(mac.get_by_text("Выбранные задачи добавлены.", exact=False)).to_be_visible()
            assert [task["text"] for task in repo_tasks.list_tasks()] == ["Сохранённая правка"]
