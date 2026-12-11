from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

import pytest

import agent_core
import config
import day_offline as day
import db
import diary
import google_calendar
import inbox
import local_agenda
import repo_tasks
import utils
from mobile_companion import MobileError


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "day.sqlite"))
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(tmp_path / "notes"))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "index"))
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2031, 2, 24, 10, tzinfo=timezone(timedelta(hours=7))))
    yield tmp_path
    db.reset_connection()


def test_snapshot_without_calendar_or_network_and_safe_completion(profile, monkeypatch):
    def unavailable():
        pytest.fail("Сохранение задач не требует календаря.")
    monkeypatch.setattr(day, "_meetings", unavailable)
    repo_tasks.add_task("Доработать макет")
    repo_tasks.add_task("Заменить подпись", "2031-02-24 14:00")
    repo_tasks.add_task("Завтрашняя", "2031-02-25")
    task, undated = day.snapshot()["tasks"]
    repo_tasks.set_due(int(task["id"].split(":")[1]), "2031-02-25")
    with pytest.raises(MobileError) as conflict:
        day.action(dict(task, action="done", request_id=str(uuid.uuid4())))
    assert conflict.value.status == 409
    request = dict(undated, request_id=str(uuid.uuid4()), action="done")
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(day.action, [request, request])
    assert one == two and one["ok"]
    assert db.get_connection().execute("SELECT count(*) FROM task_activity").fetchone()[0] == 1
    assert day.snapshot()["tasks"] == []


def test_offline_meeting_result_survives_changed_calendar_and_retries(profile):
    body = dict(action="note", request_id=str(uuid.uuid4()), meeting="Макет",
                text="Уточнить второй вариант", captured_at="2031-02-24T12:30:00+07:00")
    first = day.action(body)
    assert day.action(body) == first
    row, = inbox.list_page()["items"]
    assert row["text"] == body["text"] and row["annotation"] == "Итог встречи · Макет"
    assert row["captured_at"] == body["captured_at"]
    with pytest.raises(MobileError) as error:
        day.action(dict(body, text="Подмена текста"))
    assert error.value.status == 409
    assert not repo_tasks.list_tasks()


def test_choose_and_read_whole_material_in_pages(profile, monkeypatch):
    project = profile / "documents" / "Макет"
    project.mkdir(parents=True)
    note = project / "материал.txt"
    paragraphs = [f"Параграф {i}. Синтетический текст для чтения." for i in range(50)]
    note.write_text("\n\n".join(paragraphs))
    agent_core.index_workspace(str(project.parent))
    diary.save_diary_note("Макет.\nКакие цвета выбрать?", when=utils.krasnoyarsk_now())
    event = {"id": "sample", "title": "Макет", "start": "2031-02-24T11:00:00+07:00"}
    monkeypatch.setattr(local_agenda, "configured", lambda: True)
    monkeypatch.setattr(local_agenda, "list_upcoming", lambda days: [event])
    [card] = day.action({"action": "meetings"})["meetings"]
    assert any("цвета" in question for question in card["questions"])
    [doc] = card["documents"]
    [found] = day.action(dict(action="search", query="синтетический"))["documents"]
    assert doc["id"] == found["id"]
    read, first = [], 1
    while first:
        part = day.action(dict(action="material", id=doc["id"], first=first))
        read.extend(p["original"] for p in part["parts"])
        first = part["next"]
    assert read == paragraphs
    note.write_text("Изменилось")
    with pytest.raises(MobileError) as conflict:
        day.action(dict(action="material", id=doc["id"]))
    assert conflict.value.status == 409


def test_unavailable_calendar_and_missing_material(profile, monkeypatch):
    monkeypatch.setattr(local_agenda, "configured", lambda: False)
    monkeypatch.setattr(google_calendar, "status", lambda: {"connected": False})
    assert day.action({"action": "meetings"})["calendar"] == "unconfigured"
    monkeypatch.setattr(google_calendar, "status", lambda: {"connected": True})
    def unavailable(days):
        raise google_calendar.CalendarError("Доступ закрыт")
    monkeypatch.setattr(google_calendar, "list_upcoming", unavailable)
    assert day.action({"action": "meetings"})["calendar"] == "unavailable"
    with pytest.raises(MobileError):
        day.action(dict(action="material", id="../outside"))


def test_offline_attachment_list_and_image_only_second_page(profile):
    import io
    import sys
    if sys.platform != "darwin":
        pytest.skip("Для просмотра страниц нужен PDFKit")
    from PIL import Image
    from reportlab.pdfgen import canvas
    import app
    import attachments_inbox

    pdf, photo = io.BytesIO(), io.BytesIO()
    pages = canvas.Canvas(pdf, pagesize=(240, 320))
    for rgb in ((1, 0, 0), (0, 0, 1)):
        pages.setFillColorRGB(*rgb)
        pages.rect(0, 0, 240, 320, stroke=0, fill=1)
        pages.showPage()
    pages.save()
    Image.new("RGB", (40, 40), "green").save(photo, "PNG")
    client = app.app.test_client()
    for name, mime, raw, page_count in [("Образец.pdf", "application/pdf", pdf.getvalue(), 2),
                                        ("Фигура.png", "image/png", photo.getvalue(), 1)]:
        identity = str(uuid.uuid4())
        with db.transaction() as conn:
            inbox.add(identity, name, source="attachment", conn=conn)
            attachments_inbox._schema(conn)
            conn.execute("INSERT INTO inbox_attachments VALUES (?,?,?,?,?,?,'ready',?)",
                         (identity, name, mime, utils.krasnoyarsk_now().isoformat(), "sample", raw, page_count))
        item = day.action({"action": "attachments"})["items"][0]
        assert item == {"id": identity, "name": name, "mime": mime, "page_count": page_count}
        response = client.get(f"/api/inbox/{identity}/attachment/page/{page_count}")
        assert response.status_code == 200 and response.mimetype == "image/jpeg"
        image = Image.open(io.BytesIO(response.data)).convert("RGB")
        red, green, blue = image.getpixel((image.width//2, image.height//2))
        if page_count == 2:
            assert blue > 180 and red < 50
        else:
            assert green > 80 and blue < 50
