"""Проверки локальных карточек на вымышленных фрагментах дневника."""
from datetime import datetime
from pathlib import Path

import pytest

import app
import config
import diary
import diary_pledges


@pytest.fixture
def notes(tmp_path, monkeypatch):
    folder = tmp_path / "notes"
    folder.mkdir()
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(folder))
    return folder


# Отдельные реплики, переплетённые сроки, отрицания и разные говорящие.
DIALOGUES = [
    ("Я пришлю смету в пятницу, а замеры мастер отправит завтра.", [("mine", "в пятницу"), ("waiting", "завтра")]),
    ("Редактор: Я проверю макет.\nЯ: Напишу отзыв.", [("waiting", ""), ("mine", "")]),
    ("Я обещала подготовить плакат сегодня вечером.", [("mine", "сегодня вечером")]),
    ("Тренер пообещал принести сетку.", [("waiting", "")]),
    ("Я привезу форму 12.04.", [("mine", "12.04")]),
    ("Курьер передаст пакет до среды.", [("waiting", "до среды")]),
    ("Координатор: Завтра в 12:30 принесу список.", [("waiting", "Завтра в 12:30")]),
    ("Я сама: Обязуюсь согласовать цвета к концу дня.", [("mine", "к концу дня")]),
    ("Организатор позвонит на следующей неделе.", [("waiting", "на следующей неделе")]),
    ("Позвоню в 17:45. Мастер ответит вечером.", [("mine", "в 17:45"), ("waiting", "вечером")]),
    ("Мастер: Я заеду за формой. Я: Заберу ракетку.", [("waiting", ""), ("mine", "")]),
    ("Я перезвоню через час.", [("mine", "через час")]),
    ("Коллега подпишет макет во вторник.", [("waiting", "во вторник")]),
    ("Чертёж подрядчик вышлет до пятницы.", [("waiting", "до пятницы")]),
    ("Дизайнер: Обещаю исправить цвет к среде.", [("waiting", "к среде")]),
    ("Я обещал проверить размеры.", [("mine", "")]),
    ("Спикер 1: Я отправлю образец.\nСпикер 2: Я подготовлю ответ.", []),
    ("Я отправлю письмо? Нет, пока не знаю. Я не обещал.", []),
    ("Если будет время, я уточню размеры. Может, редактор пришлёт ответ.", []),
    ("Тренер: Я позвоню.\nПринесу мяч завтра.\nЯ: А я куплю воду.", [("waiting", ""), ("waiting", "завтра"), ("mine", "")]),
]


@pytest.mark.parametrize("text, expected", DIALOGUES)
def test_dialogue_roles_deadlines_and_source(notes, text, expected):
    when = datetime(2030, 1, 4, 13, 20)
    diary.save_diary_note(text, when=when)
    page = diary_pledges.list_page()
    cards = page["items"][::-1]
    assert [(item["group"], item["due"]) for item in cards] == expected
    for item in cards:
        assert item["quote"] in text
        assert item["due"] in item["quote"]
        original = diary_pledges.source(item["note"], item["anchor"])
        assert original["quote"] == item["quote"]
        line = (notes / item["note"]).read_text().splitlines()[item["line"] - 1]
        assert line[item["column"]:].startswith(item["quote"])


def test_sources_do_not_follow_links_or_stale_quotes(notes):
    saved = diary.save_diary_note("Я пришлю письмо завтра.", when=datetime(2030, 1, 4))
    with open(saved, "a") as stream:
        stream.write("\n> 🧠 **Собрано воедино:**\n> - Я куплю книгу.\n")
    (notes / "2030-01-07.md").symlink_to(saved)
    (notes / "2030-01-08.md").write_bytes(bytes([255, 254]))
    client = app.app.test_client()
    listed = client.get("/api/diary/pledges").get_json()
    assert listed["unreadable"] == 1
    card, = listed["items"]
    url = "/api/diary/pledge-source"
    params = {"note": card["note"], "anchor": card["anchor"]}
    response = client.get(url, query_string=params)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["quote"] == card["quote"]
    for bad, code in [("../secret.md", 400), ("2030-01-07.md", 404)]:
        assert client.get(url, query_string=dict(params, note=bad)).status_code == code
    Path(saved).write_text(Path(saved).read_text().replace("письмо", "карточку"))
    assert client.get(url, query_string=params).status_code == 404


def test_page_works_backwards_without_duplicate_entries(notes):
    for day in range(1, 23):
        diary.save_diary_note("Я проверю образец.", when=datetime(2030, 1, day))
    page = diary_pledges.list_page()
    older = diary_pledges.list_page(page["before"])
    assert len(page["items"]) == 20 and len(older["items"]) == 2
    assert not older["before"]
    assert len({item["note"] for item in page["items"]+older["items"]}) == 22
    assert "последние 20 дней" in diary_pledges.chat_answer("mine")
    assert diary_pledges.chat_group("Что я обещал и почему?") is None
    assert app.app.test_client().get("/api/diary/pledges?before=bad").status_code == 400


def test_unattributed_meeting_turns_do_not_become_owner_pledges(notes):
    diary.save_diary_note(
        "Я пришлю документ.\n— Обещаю позвонить.\n— Я: Проверю таблицу.\n— Инженер: Пришлю схему.",
        when=datetime(2030, 2, 1), source_file="встреча.wav")
    diary.save_diary_note("Запись встречи: Я принесу макет.", when=datetime(2030, 2, 2))
    cards = diary_pledges.list_page()["items"]
    assert sorted((card["actor"], card["quote"]) for card in cards) == [
        ("Инженер", "Пришлю схему."), ("Я", "Проверю таблицу.")]


def test_open_card_highlights_source_in_browser(notes, tmp_path, monkeypatch):
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.sync_api")
    import db
    import utils
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "browser.db"))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2030, 1, 4, 8))
    expect = playwright.expect
    diary.save_diary_note("Я верну книгу, а мастер подготовит макет завтра.", when=datetime(2030, 1, 4))
    interface = Path(app.__file__).resolve().parent / "interface"
    client = app.app.test_client()

    def serve(route):
        url = urlsplit(route.request.url)
        if url.hostname != "jarvis.test":
            return route.abort()
        if url.path == "/":
            return route.fulfill(path=interface / "index.html", content_type="text/html")
        if "/assets/" in url.path:
            return route.fulfill(path=interface / "assets" / Path(url.path).name)
        if url.path == "/api/chat/history":
            return route.fulfill(json={"messages": [
                {"role": "assistant", "text": "Жду от других — 1.", "pledge_group": "waiting"}]})
        if url.path.startswith("/api/diary/pledge"):
            if route.request.method == "POST":
                response = client.post(url.path, json=route.request.post_data_json)
            else:
                response = client.get(url.path + "?" + url.query)
            return route.fulfill(status=response.status_code, json=response.get_json())
        return route.fulfill(json={})

    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Нужен локальный Chromium Playwright")
        browser = driver.chromium.launch(executable_path=driver.chromium.executable_path)
        try:
            page = browser.new_page()
            page.route("**/*", serve)
            page.goto("http://jarvis.test/", wait_until="domcontentloaded")
            page.evaluate("PANELS.diary()")
            page.locator("#diary-pledges").click()
            expect(page.locator("#pledges-mine")).to_contain_text("Я верну книгу")
            page.locator("#pledges-waiting").get_by_role("button", name="Открыть реплику").click()
            mark = page.locator("#pledges-source mark")
            expect(mark).to_have_text("мастер подготовит макет завтра.")
            expect(mark).to_be_focused()
            expect(mark).to_be_in_viewport()
            expect(page.locator("#pledges-source pre")).to_contain_text("Я верну книгу")
            owner_card = page.locator("#pledges-mine")
            waiting_card = page.locator("#pledges-waiting")
            owner_card.get_by_role("button", name="В план").click()
            expect(owner_card).to_contain_text("В плане")
            waiting_card.get_by_role("button", name="Напомнить проверить").click()
            waiting_card.get_by_label("Проверить по Красноярску").fill("2030-01-07T11:15")
            waiting_card.get_by_role("button", name="Сохранить время").click()
            expect(waiting_card).to_contain_text("Проверить 2030-01-07 11:15")
            waiting_card.get_by_role("button", name="Получено").click()
            expect(waiting_card.get_by_role("button", name="Открыть снова")).to_be_visible()
            page.locator("#sheet-x").click()
            page.evaluate("PANELS.chat()")
            page.get_by_role("button", name="Открыть обещания").click()
            expect(page.locator("#pledges-mine")).to_be_hidden()
            expect(waiting_card).to_contain_text("мастер подготовит")
            expect(waiting_card.get_by_role("button", name="Открыть снова")).to_be_visible()

        finally:
            browser.close()
            db.reset_connection()


def test_chat_links_to_filtered_pledges_without_copying_transcript(notes, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "CHAT_FILE", str(tmp_path / "chat.json"))
    diary.save_diary_note("Я пришлю картонный макет.", when=datetime(2030, 1, 4))
    client = app.app.test_client()
    reply = client.post("/api/chat", json={"message": "Что я обещал?"}).get_json()
    assert reply["pledge_group"] == "mine"
    assert "Сделать мне — 1." in reply["answer"]
    history = client.get("/api/chat/history").get_json()["messages"]
    assert history[-1]["pledge_group"] == "mine"
    assert "картонный" not in str(history)
