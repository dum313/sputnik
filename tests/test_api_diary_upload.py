# -*- coding: utf-8 -*-
"""API tests for diary upload endpoint."""

import os
from io import BytesIO

import app as app_module


def test_diary_upload_duplicate_is_ok_and_does_not_spawn_worker(monkeypatch):
    client = app_module.app.test_client()

    monkeypatch.setattr(app_module.agent_core, "save_diary_file", lambda _file: None)

    started = {"value": False}

    class DummyThread:
        def __init__(self, *args, **kwargs):
            started["value"] = True
        def start(self):
            started["value"] = "start-called"

    monkeypatch.setattr(app_module.threading, "Thread", DummyThread)

    response = client.post(
        "/api/diary/upload",
        data={"file": (BytesIO(b"duplicate-record"), "note.webm")},
        content_type="multipart/form-data",
    )
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["ok"] is True
    assert payload["duplicate"] is True
    assert payload["transcribing"] is False
    assert started["value"] is False


def test_diary_upload_starts_background_processing(monkeypatch):
    client = app_module.app.test_client()
    monkeypatch.setattr(app_module.agent_core, "save_diary_file", lambda _file: "/tmp/diary/test.webm")

    started = {"value": False}
    def worker():
        started["value"] = True

    monkeypatch.setattr(app_module, "_process_diary_safe", worker)

    class DummyThread:
        def __init__(self, target=None, daemon=False):
            self.target = target
            self.daemon = daemon
        def start(self):
            assert self.target is not None
            self.target()

    monkeypatch.setattr(app_module.threading, "Thread", DummyThread)

    saved_path = "/tmp/diary/test.webm"
    monkeypatch.setattr(app_module.agent_core, "save_diary_file", lambda _file: saved_path)

    response = client.post(
        "/api/diary/upload",
        data={"file": (BytesIO(b"new-record"), "note.webm")},
        content_type="multipart/form-data",
    )
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["ok"] is True
    assert payload["duplicate"] is False
    assert payload["transcribing"] is True
    assert payload["path"] == os.path.relpath(saved_path, app_module.BASE)
    assert started["value"] is True


def test_diary_process_shows_skipped_and_errors(monkeypatch):
    client = app_module.app.test_client()
    captured = {}

    monkeypatch.setattr(app_module.diary, "whisper_status", lambda: {"busy": False})
    def fake_process(*, file=None, force=False, include_skipped=False):
        captured["include_skipped"] = include_skipped
        captured["file"] = file
        captured["force"] = force
        return {
            "processed": [{
                "file": "note1.webm",
                "chars": 120,
                "text": "Расшифровка текста",
                "facts": ["Клиент согласен"],
                "graph_links": 1,
            }],
            "skipped": [{
                "file": "note2.webm",
                "reason": "duplicate_content",
                "message": "Уже есть в дневнике (дубликат по содержимому).",
            }],
            "errors": [{"file": "bad.webm", "error": "не удалось распознать"}],
        }

    monkeypatch.setattr(app_module.diary, "process_new_recordings", fake_process)

    response = client.post("/api/diary/process")
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["ok"] is True
    assert payload["busy"] is False
    assert isinstance(payload["processed"], list)
    assert captured["include_skipped"] is True
    assert captured["file"] is None
    assert captured["force"] is False
    assert payload["processed"][0]["file"] == "note1.webm"
    assert payload["skipped"][0]["file"] == "note2.webm"
    assert payload["errors"][0]["error"] == "не удалось распознать"


def test_diary_process_when_busy_shows_status_and_does_not_call_processing(monkeypatch):
    client = app_module.app.test_client()
    monkeypatch.setattr(app_module.diary, "whisper_status", lambda: {"busy": True})
    monkeypatch.setattr(
        app_module.diary,
        "process_new_recordings",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("не должен вызываться")),
    )

    response = client.post("/api/diary/process")
    payload = response.get_json()

    assert response.status_code == 202
    assert payload["ok"] is True
    assert payload["busy"] is True
    assert payload["processed"] == []
    assert payload["skipped"] == []
    assert payload["errors"] == []
    assert payload["message"] == "Расшифровка уже идёт в фоне."


def test_diary_process_targets_single_file_and_force(monkeypatch):
    client = app_module.app.test_client()
    captured = {}

    monkeypatch.setattr(app_module.diary, "whisper_status", lambda: {"busy": False})

    def fake_process(*, file=None, force=False, include_skipped=False):
        captured.update({"file": file, "force": force, "include_skipped": include_skipped})
        return {
            "processed": [{"file": file, "chars": 10, "text": "Текст", "facts": [], "graph_links": 0}],
            "skipped": [],
            "errors": [],
            "summary": {"processed": 1, "skipped": 0, "errors": 0, "duration_ms": 15},
        }

    monkeypatch.setattr(app_module.diary, "process_new_recordings", fake_process)

    response = client.post(
        "/api/diary/process",
        json={"file": "note.webm", "force": True, "include_skipped": False},
    )
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["ok"] is True
    assert payload["summary"]["processed"] == 1
    assert captured["file"] == "note.webm"
    assert captured["force"] is True
    assert payload["summary"]["duration_ms"] == 15


def test_diary_upload_rejects_file_over_limit(monkeypatch):
    client = app_module.app.test_client()
    monkeypatch.setattr(app_module.config, "DIARY_MAX_FILE_BYTES", 5)

    response = client.post(
        "/api/diary/upload",
        data={"file": (BytesIO(b"123456"), "note.webm")},
        content_type="multipart/form-data",
    )
    payload = response.get_json()

    assert response.status_code == 413
    assert payload["ok"] is False
    assert "слишком большой" in payload["error"]
