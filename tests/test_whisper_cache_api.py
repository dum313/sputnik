# -*- coding: utf-8 -*-
"""API tests for Whisper cache management."""

import app as app_module


def test_whisper_cache_status():
    client = app_module.app.test_client()
    status = {
        "cache_root": "/tmp/whisper-cache",
        "size_bytes": 1024,
        "size_human": "1.0 KB",
        "files": 3,
        "exists": True,
        "exists_hub": True,
        "cached": True,
    }
    app_module.diary.whisper_cache_status = lambda: status

    response = client.get("/api/whisper/cache")
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["size_bytes"] == 1024
    assert payload["cached"] is True


def test_whisper_cache_clear_requires_free_state(monkeypatch):
    client = app_module.app.test_client()
    monkeypatch.setattr(app_module.diary, "whisper_status", lambda: {"busy": True})

    response = client.post("/api/whisper/cache/clear", json={"dry_run": True})

    assert response.status_code == 409
    assert "busy" in response.get_json()["error"].lower()


def test_whisper_cache_clear(monkeypatch):
    client = app_module.app.test_client()
    monkeypatch.setattr(app_module.diary, "whisper_status", lambda: {"busy": False})
    monkeypatch.setattr(
        app_module.diary,
        "clear_whisper_cache",
        lambda dry_run=False: {
            "removed_files": 4,
            "removed_bytes": 12345,
            "size_human": "12.1 KB",
            "dry_run": dry_run,
            "cache_root": "/tmp/whisper-cache",
        },
    )

    response = client.post("/api/whisper/cache/clear", json={"dry_run": True})
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["ok"] is True
    assert payload["removed_files"] == 4
    assert payload["size_human"] == "12.1 KB"
    assert payload["busy"] is False
