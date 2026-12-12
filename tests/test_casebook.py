"""Общие дела проверяются на вымышленных материалах двух локальных сессий."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Response

import app
import attachments_inbox
import db
import inbox
import repo_tasks
from tests.test_handoff import profile, server


def post(client, path, **data):
    return client.post(path, json={"request_id": str(uuid4()), **data})


def test_case_history_sources_and_shared_conflict(profile):
    mac, wrapped, auth = profile
    phone = Client(wrapped, Response)
    root = "/api/cases"
    assert phone.get(root).status_code == 401
    created = post(mac,root,title="Пробный чертёж").json
    case = root + "/" + created["id"]
    events = case + "/events"
    assert phone.get(root+"?q=ЧЕРТЕЖ",headers=auth).json["items"][0]["id"] == created["id"]
    first = {"kind":"status","request_id":str(uuid4()),"version":1,"next_step":"Снять размеры","waiting":"Ответ мастерской"}
    assert phone.post(events,headers=auth,json=first).status_code == 200
    assert mac.post(events,json=first).status_code == 200
    assert post(mac,events,kind="status",version=1,next_step="Устаревшее",waiting="").status_code == 409
    assert post(mac,events,kind="result",text="Образец согласован").status_code == 200
    task = repo_tasks.add_task("Сверить рисунок")
    mark = {"kind":"source","source":{"kind":"task","id":task["id"]}}
    assert post(mac,events,**mark).status_code == 200
    assert post(mac,events,**mark).status_code == 200
    repo_tasks.complete_task(task["id"])
    detail = phone.get(case,headers=auth).json
    assert detail["case"]["next_step"] == "Снять размеры"
    history = detail["history"]["items"]
    assert [row["kind"] for row in history] == ["source","result","status"]
    assert history[0]["task"]["done"] and history[0]["task"]["text"] == task["text"]
    source = case+"/sources/"+history[0]["id"]
    assert mac.get(source).json["record"]["id"] == task["id"]
    assert mac.delete(source).status_code == 200
    assert repo_tasks.get_task(task["id"])["done"] and mac.get(source).status_code == 404


def test_concurrent_link_exact_attachment_and_live_inbox(profile):
    mac, _, _ = profile
    case = "/api/cases/"+post(mac,"/api/cases",title="Образец").json["id"]
    identity = str(uuid4())
    original = inbox.add(identity, "Образец.pdf", source="attachment")
    with db.transaction() as conn:
        attachments_inbox._schema(conn)
        conn.execute("""INSERT INTO inbox_attachments(id,name,mime,stamp,digest,original,state,page_count)
                        VALUES (?,?,'application/pdf','','',?,'ready',3)""", (identity,original["text"],b""))
    def link(_):
        with app.app.test_client() as c:
            return post(c,case+"/events",kind="source",source={"kind":"attachment","id":identity,"page":2}).status_code
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(link,range(4))) == [200]*4
    rows=mac.get(case).json["history"]["items"]
    assert len(rows)==1 and rows[0]["title"].endswith("стр. 2")
    url=case+"/sources/"+rows[0]["id"]
    assert mac.get(url).json["source"]=={"kind":"attachment","id":identity,"page":2}
    assert post(mac,case+"/events",kind="source",source={"kind":"attachment","id":identity,"page":4}).status_code == 404
    assert post(mac,case+"/events",kind="source",source={"kind":"inbox","id":identity}).status_code==200
    inbox.review(identity,"task",[{"title":"Забрать образец","due":None}])
    rows=mac.get(case).json["history"]["items"]
    assert all(row["related_tasks"][0]["text"] == "Забрать образец" for row in rows)
    assert mac.get(case+"/sources/"+rows[0]["id"]).json["record"]["reviewed_at"]
    with db.transaction() as conn:
        position = conn.execute("SELECT position FROM inbox_tasks WHERE entry_id=?", (identity,)).fetchone()[0]
        conn.execute(
            "INSERT INTO intake_confirmations VALUES (?,?,?,?,?,?)",
            (identity, position, "sample", 3, "Забрать образец", "sample"),
        )
    by_source = {event["data"]["kind"]: event for event in mac.get(case).json["history"]["items"]}
    assert by_source["inbox"]["related_tasks"][0]["page"] == 3
    assert by_source["attachment"]["related_tasks"] == []


def test_mac_and_phone_browsers_share_the_same_case(profile,monkeypatch):
    driver=pytest.importorskip("playwright.sync_api")
    _,wrapped,auth=profile
    task=repo_tasks.add_task("Сверить толщину")
    with server(app.app) as mp, server(wrapped) as pp, driver.sync_playwright() as engine:
        monkeypatch.setenv("PORT",str(mp))
        monkeypatch.setitem(app.app.config,"SERVER_NAME",f"127.0.0.1:{mp}")
        if not Path(engine.chromium.executable_path).is_file():
            pytest.skip("Нужен Chromium")
        with engine.chromium.launch(executable_path=engine.chromium.executable_path) as browser:
            mac=browser.new_page()
            phone=browser.new_page(viewport={"width":390,"height":844})
            from urllib.parse import urlsplit
            def setup(page,port,headers):
                def local(route):
                    parsed=urlsplit(route.request.url)
                    if parsed.hostname!="127.0.0.1" or parsed.port!=port:
                        return route.abort()
                    if parsed.path.startswith("/api/") and not parsed.path.startswith(("/api/cases","/api/tasks")):
                        return route.fulfill(json={})
                    return route.continue_(headers={**route.request.headers,**headers})
                page.route("**/*",local)
                page.set_default_timeout(6000)
                page.goto(f"http://127.0.0.1:{port}/?panel=cases")
            setup(mac,mp,{})
            setup(phone,pp,auth)
            mac.get_by_label("Название нового дела").fill("Стеллаж")
            mac.get_by_role("button",name="Создать дело").click()
            mac.get_by_label("Ближайший шаг").fill("Выбрать высоту")
            mac.get_by_label("От кого и чего ждём").fill("Размеры от мастерской")
            mac.get_by_role("button",name="Сохранить состояние").click()
            driver.expect(mac.get_by_text("Сохранено.",exact=True)).to_be_visible()
            mac.get_by_label("Новый вопрос").fill("Какой высоты будет полка?")
            mac.get_by_role("button", name="Задать вопрос").click()
            driver.expect(mac.get_by_text("Вопрос добавлен.")).to_be_visible()
            phone.get_by_label("Поиск по названию дела").fill("стел")
            phone.get_by_role("button",name="Найти дела").click()
            phone.get_by_role("button",name="Стеллаж").click()
            driver.expect(phone.get_by_label("Ближайший шаг")).to_have_value("Выбрать высоту")
            questions = phone.get_by_role("region", name="Открытые вопросы")
            driver.expect(questions.get_by_text("Какой высоты будет полка?")).to_be_visible()
            questions.get_by_text("Ответить", exact=True).click()
            questions.get_by_label("Ответ на вопрос").fill("Два метра")
            questions.get_by_role("button", name="Закрыть с ответом").click()
            driver.expect(questions.get_by_text("Открытых вопросов нет.")).to_be_visible()
            mac.get_by_role("button", name="Обновить карточку").click()
            driver.expect(mac.get_by_text("Два метра", exact=True)).to_be_visible()
            phone.get_by_label("Вид записи").select_option("result")
            phone.get_by_label("Добавить в историю").fill("Размеры получены")
            phone.get_by_role("button",name="Записать",exact=True).click()
            driver.expect(phone.get_by_text("Запись добавлена.",exact=True)).to_be_visible()
            mac.evaluate("(item) => window.ProductivityShell.openContext('task',item)",task)
            mac.get_by_role("button",name="Прикрепить к делу").click()
            picker=mac.get_by_role("dialog",name="Выберите дело")
            picker.get_by_role("button",name="Стеллаж").click()
            driver.expect(picker).not_to_be_visible()
            phone.get_by_role("button",name="Обновить карточку").click()
            driver.expect(phone.get_by_text("Размеры получены",exact=True)).to_be_visible()
            phone.get_by_role("button",name="Сверить толщину").click()
            driver.expect(phone.get_by_role("dialog", name="Сверить толщину").get_by_role("heading", name="Сверить толщину")).to_have_text("Сверить толщину")


def test_past_meeting_keeps_exact_event_details(profile, monkeypatch):
    import meeting_brief

    mac, _, _ = profile
    event = {"id": "sample", "title": "Проверка полки", "start": "2025-01-15", "all_day": True}
    monkeypatch.setattr(meeting_brief, "select_event", lambda *args: ("local", event))
    case = "/api/cases/" + post(mac, "/api/cases", title="Полка").json["id"]
    source = {"kind": "meeting", "source": "local", "id": event["id"]}
    assert post(mac, case + "/events", kind="source", source=source).status_code == 200
    row = mac.get(case).json["history"]["items"][0]
    url = case + "/sources/" + row["id"]
    assert mac.get(url).json["record"]["start"] == event["start"]
    monkeypatch.setattr(meeting_brief, "select_event", lambda *args: ("local", None))
    saved = mac.get(url).json["record"]
    assert saved["archived"] and saved["title"] == event["title"]



def test_answering_a_question_from_two_sessions_is_safe(profile):
    mac, _, _ = profile
    case = "/api/cases/" + post(mac, "/api/cases", title="Образец покрытия").json["id"]
    other = "/api/cases/" + post(mac, "/api/cases", title="Этикетка").json["id"]
    question = str(uuid4())
    assert post(mac, case + "/events", kind="question", request_id=question, text="Какой цвет?").status_code == 200
    answer = {"kind": "answer", "text": "Синий", "question_id": question}
    assert post(mac, other + "/events", **answer).status_code == 404
    with ThreadPoolExecutor(4) as pool:
        def submit(_):
            with app.app.test_client() as client:
                return post(client, case + "/events", **answer).status_code
        assert list(pool.map(submit, range(4))) == [200] * 4
    assert post(mac, case + "/events", **{**answer, "text": "Белый"}).status_code == 409
    result = mac.get(case).json
    assert result["questions"]["items"] == []
    assert [row["kind"] for row in result["history"]["items"]] == ["answer", "question"]
    assert result["history"]["items"][0]["title"] == "Какой цвет?"
    assert result["history"]["items"][0]["data"]["text"] == "Синий"
