"""Синтетические вложения во временном профиле. Реальное OCR использует только macOS."""
import base64
import io
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import uuid

import pytest

import app
import attachments_inbox as files
import db
import inbox
import mobile_companion as mobile


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "profile" / "test.db"))
    monkeypatch.setattr(files, "resume", lambda: None)
    link = mobile.create_pairing(tmp_path, "127.0.0.1")
    folder = tmp_path / ".sputnik-mobile"
    auth = mobile._pair(folder, {"code": parse_qs(urlsplit(link).query)["code"][0]})
    yield folder, auth["token"]
    db.reset_connection()


def send(profile, identity, raw=b"%PDF-placeholder", mime="application/pdf", name="Макет.pdf", **extra):
    h = {"Content-Type": mime, "Content-Length": str(len(raw)), "X-Sputnik-Id": identity,
         "X-Sputnik-Captured-At": "2030-04-09T13:00:00+07:00",
         "X-Sputnik-Filename": base64.urlsafe_b64encode(name.encode()).rstrip(b"=").decode(), **extra}
    return files.receive(SimpleNamespace(headers=h, rfile=io.BytesIO(raw)), *profile)


def test_receipt_replay_binding_type_and_source(profile):
    identity = str(uuid.uuid4())
    assert send(profile, identity) == send(profile, identity) == {"ok": True, "id": identity}
    assert [r["id"] for r in inbox.list_page()["items"]] == [identity]
    for options, status in [({"name": "Прочее.pdf"},409), ({"raw": b"%PDF-other"},409),
                            ({"mime": "image/png"},400), ({"name": "../test.pdf"},400),
                            ({"Content-Length": str(files.MAX_BYTES + 1)},413), ({"X-Sputnik-Captured-At": "tomorrow"},400)]:
        with pytest.raises(mobile.MobileError) as err:
            send(profile, identity, **options)
        assert err.value.status == status
    original = app.app.test_client().get("/api/inbox/" + identity + "/attachment/original")
    assert original.data == b"%PDF-placeholder" and original.cache_control.no_store
    assert original.headers["Content-Disposition"].startswith("attachment;")
    mobile.revoke_all(profile[0].parent)
    with pytest.raises(mobile.MobileError) as err:
        send(profile, identity)
    assert err.value.status == 401


def test_index_resumes_after_failure_search_page_and_create_task(profile, monkeypatch):
    identity = str(uuid.uuid4())
    send(profile, identity)
    attempts = []

    def extract(_data, _mime, operation, page):
        if operation == "preview":
            assert page == 3
            return b"test-jpeg"
        attempts.append(page)
        if len(attempts) == 2:
            raise OSError("temporary")
        return {"count":3, "pages": ["Начало", "Середина"] if page == 1 else ["Ждём\nответ до пятницы."]}

    monkeypatch.setattr(files, "_native", extract)
    files._drain()
    assert files.details(identity)["state"] == "error"
    client = app.app.test_client()
    base = "/api/inbox/" + identity
    assert client.post(base + "/attachment/retry").json["ok"]
    files._drain()
    assert attempts == [1,3,3] and files.details(identity)["state"] == "ready"
    hit, = client.get("/api/inbox/attachments/search", query_string={"q":"ЖДЕМ ответ"}).json["items"]
    assert (hit["id"], hit["page"], hit["name"]) == (identity,3,"Макет.pdf")
    assert client.get(base + "/attachment/page/3").data == b"test-jpeg"
    assert client.get(base + "/attachment/page/4").status_code == 404
    task = {"action":"task","tasks":[{"title":"Подтвердить ответ", "due":"2099-05-21"}]}
    result = client.post(base + "/review", json=task).json["item"]
    assert result["reviewed_at"] and result["tasks"][0]["due"] == "2099-05-21"
    assert client.get(base + "/attachment").json["item"]["id"] == identity
    assert files.search("ОТВЕТ до пятницы")[0]["page"] == 3


@pytest.mark.skipif(sys.platform != "darwin", reason="Vision и PDFKit доступны на Mac")
def test_native_pdf_text_scan_and_image_preview(tmp_path):
    from pathlib import Path
    Image = pytest.importorskip("PIL.Image")
    ImageDraw = pytest.importorskip("PIL.ImageDraw")
    ImageFont = pytest.importorskip("PIL.ImageFont")
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    image = Image.new("RGB", (1300,330), "white")
    font_path = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
    if not font_path.exists():
        pytest.skip("Для печатного тестового изображения требуется системный шрифт Arial")
    font = ImageFont.truetype(str(font_path), 46)
    ImageDraw.Draw(image).text((50,80), "Ответ до пятницы", fill="black", font=font)
    png = tmp_path / "scan.png"
    image.save(png)
    pdf = io.BytesIO()
    writer = canvas.Canvas(pdf)
    writer.drawString(30,720, "First synthetic page")
    writer.showPage()
    writer.drawImage(str(png), 30,500,width=540,height=137)
    writer.showPage()
    writer.save()
    raw = pdf.getvalue()
    result = files._native(raw,"application/pdf","extract",1)
    assert result["count"] == 2
    assert "First synthetic page" in result["pages"][0]
    assert "ответ до пятницы" in files._fold(result["pages"][1])
    assert files._native(raw,"application/pdf","preview",2).startswith(b"\xff\xd8\xff")
    for kind, fmt in (("image/png","PNG"), ("image/jpeg","JPEG")):
        original = io.BytesIO()
        image.save(original, fmt)
        page, = files._native(original.getvalue(),kind,"extract",1)["pages"]
        assert "ответ до пятницы" in files._fold(page)
