"""Голосовые входящие на временном профиле, без обращения к микрофону или сети."""
from concurrent.futures import ThreadPoolExecutor
import io
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import uuid
import wave

import pytest

import app
import config
import db
import inbox
import mobile_companion as mobile
import voice_inbox as voice


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "temporary.db"))
    # Tests drive the normal worker explicitly to exercise replay and interruption.
    monkeypatch.setattr(voice, "resume", lambda: None)
    uri = mobile.create_pairing(tmp_path, "127.0.0.1")
    folder = tmp_path / ".sputnik-mobile"
    token = mobile._pair(folder, {"code": parse_qs(urlsplit(uri).query)["code"][0]})["token"]
    yield folder, token
    db.reset_connection()


def recording():
    raw = io.BytesIO()
    with wave.open(raw, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(16000))
    return raw.getvalue()


def upload(profile, identity, data, **headers):
    h = {"Content-Length": str(len(data)), "Content-Type": "audio/wav", "X-Sputnik-Id": identity,
         "X-Sputnik-Captured-At": "2030-01-07T18:00:00+07:00", **headers}
    return voice.receive(SimpleNamespace(headers=h, rfile=io.BytesIO(data)), *profile)


def test_receipt_replay_revocation_and_payload_validation(profile):
    identity, data = str(uuid.uuid4()), recording()
    assert upload(profile, identity, data) == {"id": identity, "ok": True}
    assert upload(profile, identity, data)["ok"]
    for different_audio, headers, status in [
        (data[:-1] + b"!", {}, 409), (data, {"X-Sputnik-Captured-At": "2030-01-07T18:00:01Z"}, 409),
        (data[:22] + bytes(2) + data[24:], {}, 400), (data, {"Content-Length": str(len(data) + 1)}, 400),
        (data, {"Content-Length": str(voice.MAX_SIZE + 2)}, 413), (data, {"Transfer-Encoding": "chunked"}, 400),
        (data, {"X-Sputnik-Captured-At": "2030-01-07"}, 400),
    ]:
        with pytest.raises(mobile.MobileError) as exc:
            upload(profile, identity, different_audio, **headers)
        assert exc.value.status == status
    assert len(inbox.list_page()["items"]) == 1
    folder, _ = profile
    mobile.revoke_all(folder.parent)
    with pytest.raises(mobile.MobileError) as exc:
        upload(profile, identity, data)
    assert exc.value.status == 401


def test_retains_audio_without_model_retries_and_resumes_once(profile, monkeypatch, tmp_path):
    identity, data = str(uuid.uuid4()), recording()
    upload(profile, identity, data)
    monkeypatch.setattr(config, "WHISPER_MODEL", str(tmp_path / "absent"))
    voice._drain()
    assert voice.details(identity)["state"] == "unavailable"
    assert voice.details(identity)["can_retry"]
    client = app.app.test_client()
    endpoint = "/api/inbox/" + identity + "/voice/"
    response = client.get(endpoint + "audio")
    assert response.data == data and response.mimetype == "audio/wav" and response.cache_control.no_store
    assert client.post(endpoint + "retry").json["state"] == "pending"
    assert client.post("/api/inbox/" + str(uuid.uuid4()) + "/voice/retry").status_code == 404

    calls = []
    def transcribe(audio):
        calls.append(audio)
        return "Завтра отправить письмо. В пятницу уточнить решение."
    monkeypatch.setattr(voice, "_transcribe", transcribe)
    with db.transaction() as c:
        c.execute("UPDATE voice_inbox SET state='processing' WHERE id=?", (identity,))
    def recover():
        try:
            voice._drain()
        finally:
            db.reset_connection()
    with ThreadPoolExecutor(max_workers=2) as pool:
        both = [pool.submit(recover) for _ in range(2)]
        for result in both:
            result.result()
    assert calls == [data]
    assert upload(profile, identity, data)["ok"]
    item = client.get("/api/inbox").json["items"][0]
    assert item["voice"]["state"] == "ready" and "решение" in item["transcript"]
    assert item["suggestions"] == [
        {"title": "отправить письмо", "due": "2030-01-08"}, {"title": "уточнить решение", "due": "2030-01-11"}]
    assert not item["tasks"]
    body = {"action": "task", "tasks": [dict(d, draft_index=i) for i, d in enumerate(item["suggestions"])]}
    for _ in range(2):
        assert len(client.post("/api/inbox/" + identity + "/review", json=body).json["item"]["tasks"]) == 2


def test_empty_speech_can_be_played_and_retried(profile, monkeypatch):
    identity, data = str(uuid.uuid4()), recording()
    upload(profile, identity, data)
    monkeypatch.setattr(voice, "_transcribe", lambda audio: "")
    voice._drain()
    assert voice.details(identity)["state"] == "empty"
    assert voice.details(identity)["can_retry"]
    assert not inbox.get(identity)["suggestions"]


def test_action_segmentation_and_capture_time():
    stamp = "2030-01-07T23:55:00+07:00"  # Monday, just before midnight.
    assert voice.drafts("До четверга отправить расчёт, в пятницу уточнить решение.", stamp) == [
        {"title": "отправить расчёт", "due": "2030-01-10"}, {"title": "уточнить решение", "due": "2030-01-11"}]
    assert voice.drafts("Отправить письмо и схему, завтра в 10:30.", stamp) == [
        {"title": "Отправить письмо и схему", "due": "2030-01-08 10:30"}]
    assert not voice.drafts("Это обычная заметка о погоде.", stamp)
