from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import http.client
import json
from pathlib import Path
import socket
import ssl
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import uuid

import pytest

import config
import db
import mobile_companion as mobile
import repo_tasks
import utils


@pytest.fixture
def profile(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "tasks.db"))
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(tmp_path / "notes"))
    yield tmp_path
    db.reset_connection()


def invitation(project, port=5058):
    uri = mobile.create_pairing(project, "127.0.0.1", port)
    return {k: v[0] for k, v in parse_qs(urlsplit(uri).query).items()}


def connect(project):
    code = invitation(project)["code"]
    folder = project / ".sputnik-mobile"
    return folder, mobile._pair(folder, {"code": code})["token"]


def test_secrets_private_atomic_pair_and_revoke(profile):
    assert mobile.device_count(profile) == 0
    mobile.revoke_all(profile)
    assert not (profile / ".sputnik-mobile").exists()
    first, valid = invitation(profile), invitation(profile)
    folder = profile / ".sputnik-mobile"
    assert first["pin"] == valid["pin"] and first["code"] != valid["code"]
    for private in [folder, folder / "identity/key.pem", folder / "devices.sqlite3"]:
        assert private.stat().st_mode & 0o077 == 0
    with pytest.raises(mobile.MobileError):
        mobile._pair(folder, {"code": first["code"]})

    def use_once(_):
        try:
            return mobile._pair(folder, {"code": valid["code"]})["token"]
        except mobile.MobileError:
            return None

    with ThreadPoolExecutor(4) as pool:
        tokens = [token for token in pool.map(use_once, range(4)) if token]
    assert len(tokens) == mobile.device_count(profile) == 1
    raw = (folder / "devices.sqlite3").read_bytes()
    assert tokens[0].encode() not in raw and valid["code"].encode() not in raw
    third = invitation(profile)
    mobile.revoke_all(profile)
    assert mobile.device_count(profile) == 0
    with pytest.raises(mobile.MobileError):
        mobile._pair(folder, {"code": third["code"]})


def test_expiry_and_safe_bind(profile, monkeypatch):
    for host in ("0.0.0.0", "203.0.113.1", "100.128.0.1", "127.0.0.1.invalid", "224.0.0.1", "::"):
        assert not mobile.allowed_host(host)
        with pytest.raises(mobile.MobileError):
            mobile.create_pairing(profile, host)
        with pytest.raises(mobile.MobileError):
            mobile.serve(profile, host)
    assert all(mobile.allowed_host(host) for host in ("127.0.0.1", "10.1.2.3", "192.168.2.1", "100.64.10.20"))
    valid = invitation(profile)
    now = time.time()
    monkeypatch.setattr(mobile.time, "time", lambda: now + mobile.PAIR_SECONDS + 1)
    with pytest.raises(mobile.MobileError):
        mobile._pair(profile / ".sputnik-mobile", {"code": valid["code"]})


def test_task_retry_after_commit_and_midnight(profile, monkeypatch):
    folder, token = connect(profile)
    now = datetime(2026, 1, 7, 23, 58, tzinfo=timezone(timedelta(hours=7)))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: now)
    event = {"kind": "task", "text": "Проверить макет завтра в 11:30", "request_id": str(uuid.uuid4())}
    write = repo_tasks.add_task

    def interrupted(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError("test interruption")

    with monkeypatch.context() as patch:
        patch.setattr(repo_tasks, "add_task", interrupted)
        with pytest.raises(OSError):
            mobile._capture(folder, token, event)
    now += timedelta(days=1)
    mobile._capture(folder, token, event)
    mobile._capture(folder, token, event)
    assert mobile._today() == {"supports_inbox": True, "items": [{"title": "Проверить макет", "due": "2026-01-08 11:30"}]}
    with pytest.raises(mobile.MobileError, match="другим текстом"):
        mobile._capture(folder, token, {**event, "kind": "note"})


def test_note_retry_keep_original_diary_day(profile, monkeypatch):
    import diary
    folder, token = connect(profile)
    now = datetime(2026, 1, 7, 23, 58, tzinfo=timezone(timedelta(hours=7)))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: now)
    event = {"kind": "note", "text": "Тестовая заметка с телефона", "request_id": str(uuid.uuid4())}
    write = diary.save_diary_note

    def interrupted(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError("test interruption")

    with monkeypatch.context() as patch:
        patch.setattr(diary, "save_diary_note", interrupted)
        with pytest.raises(OSError):
            mobile._capture(folder, token, event)
    now += timedelta(days=1)
    mobile._capture(folder, token, event)
    notes = list(Path(config.DIARY_NOTES_DIR).glob("*.md"))
    assert len(notes) == 1 and notes[0].name == "2026-01-07.md"
    assert notes[0].read_text().count(event["text"]) == 1


def test_real_tls_routes_and_remote_revocation(profile, monkeypatch):
    def cabinet(handler, folder, device):
        assert handler.path == "/v1/cabinet/test" and folder == profile / ".sputnik-mobile"
        assert device and handler.headers["Authorization"] == "Bearer " + device
        handler._json(201, {"method": handler.command})
    monkeypatch.setitem(sys.modules, "mobile_cabinet", SimpleNamespace(handle=cabinet))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    details = invitation(profile, port)
    cert = profile / ".sputnik-mobile/identity/cert.pem"
    tls = ssl.create_default_context(cafile=str(cert))
    tls.check_hostname = False  # Дополнительно сверяем точный сертификат из локальной привязки.
    stop = threading.Event()
    thread = threading.Thread(target=mobile.serve, args=(profile, "127.0.0.1", port),
                              kwargs={"should_stop": stop.is_set})
    thread.start()

    def call(method, path, payload=None, token=None, **headers):
        with closing(http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=tls)) as conn:
            conn.connect()
            assert sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == details["pin"]
            if token:
                headers["Authorization"] = "Bearer " + token
            conn.request(method, path, json.dumps(payload).encode() if payload else None,
                         {"Content-Type": "application/json", **headers})
            response = conn.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if raw else None

    try:
        for _ in range(100):
            try:
                status, _ = call("GET", "/v1/today")
                break
            except ConnectionRefusedError:
                time.sleep(.02)
        else:
            pytest.fail("Не запустился локальный тестовый сервер")
        assert status == 401
        assert call("GET", "/v1/cabinet/test")[0] == 401
        assert call("POST", "/v1/pair", {"code": details["code"]}, Origin="null")[0] == 403
        status, reply = call("POST", "/v1/pair", {"code": details["code"]})
        assert status == 200
        token = reply["token"]
        assert call("GET", "/api/updates", token=token)[0] == 404
        assert call("GET", "/v1/cabinet/test", token=token, Origin="null")[0] == 403
        for verb in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"):
            assert call(verb, "/v1/cabinet/test", token=token) == (201, None if verb == "HEAD" else {"method": verb})
        assert call("GET", "/v1/today", token=token) == (200, {"items": [], "supports_inbox": True})
        event = {"kind": "task", "text": "Задача с телефона", "request_id": str(uuid.uuid4())}
        assert call("POST", "/v1/capture", event, token=token) == (200, {"ok": True})
        assert call("POST", "/v1/capture", event, token=token) == (200, {"ok": True})
        assert len(repo_tasks.list_tasks()) == 1
        assert call("GET", "/v1/today", token=token) == (200, {"items": [{"title": event["text"], "due": ""}], "supports_inbox": True})
        assert call("GET", "/v1/reminders")[0] == 401
        assert call("POST", "/v1/reminder-action", {"action": "done"})[0] == 401
        due = (utils.krasnoyarsk_now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        recorded = repo_tasks.add_task("Проверить деталь", due)
        status, snapshot = call("GET", "/v1/reminders?after=0", token=token)
        assert status == 200 and snapshot["next_after"] == 0
        item, = snapshot["items"]
        payload = {"id": item["id"], "action": "done", "version": item["version"],
                   "request_id": str(uuid.uuid4())}
        status, result = call("POST", "/v1/reminder-action", payload, token=token)
        assert status == 200 and result["ok"]
        assert call("POST", "/v1/reminder-action", payload, token=token) == (200, result)
        assert repo_tasks.get_task(recorded["id"])["done"]
        assert call("DELETE", "/v1/device", token=token)[0] == 200
        assert call("GET", "/v1/today", token=token)[0] == 401
        assert call("POST", "/v1/cabinet/test", token=token)[0] == 401
        assert mobile.device_count(profile) == 0
    finally:
        stop.set()
        thread.join(timeout=20)
    assert not thread.is_alive()


def test_offline_capture_uses_phone_time_for_deadline_and_diary_day(profile, monkeypatch):
    folder, token = connect(profile)
    monkeypatch.setattr(utils, "krasnoyarsk_now",
                        lambda: datetime(2026, 3, 9, tzinfo=timezone(timedelta(hours=7))))
    stamp = "2026-02-01T23:50:01+05:00"  # В Красноярске уже 2 февраля.
    payload = {"kind": "task", "text": "Проверить эскиз завтра в 12", "captured_at": stamp,
               "request_id": str(uuid.uuid4())}
    mobile._capture(folder, token, payload)
    mobile._capture(folder, token, payload)
    assert [task["due"] for task in repo_tasks.list_tasks()] == ["2026-02-03 12:00"]
    with pytest.raises(mobile.MobileError) as conflict:
        mobile._capture(folder, token, {**payload, "captured_at": "2026-03-01T23:50:01+05:00"})
    assert conflict.value.status == 409
    note = {**payload, "kind": "note", "request_id": str(uuid.uuid4())}
    mobile._capture(folder, token, note)
    mobile._capture(folder, token, note)
    content = (Path(config.DIARY_NOTES_DIR) / "2026-02-02.md").read_text()
    assert "01:50" in content and content.count(payload["text"]) == 1
    # Сохраняется совместимость с квитанцией 1.1, созданной до обновления Mac:
    # старый сервер игнорировал неизвестное поле captured_at.
    legacy = {"kind": "task", "text": "Старый запрос", "request_id": str(uuid.uuid4())}
    mobile._capture(folder, token, legacy)
    mobile._capture(folder, token, {**legacy, "captured_at": stamp})
    assert len(repo_tasks.list_tasks()) == 2
    for invalid in ("без даты", "2026-01-01T00:00:00", 0, True):
        with pytest.raises(mobile.MobileError):
            mobile._capture(folder, token, {**payload, "captured_at": invalid})
