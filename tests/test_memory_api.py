# -*- coding: utf-8 -*-
"""API tests for shared-memory endpoints."""

import os

import app as app_module
import config
import diary


def test_memory_search_requires_query():
    client = app_module.app.test_client()
    response = client.get("/api/memory/search")
    assert response.status_code == 400
    assert response.get_json()["error"] == "Пустой запрос"


def test_memory_search_endpoint_works(clean_memory):
    import memory

    client = app_module.app.test_client()
    memory.append_to_memory("Исследователь", "Ставка на ЖК Эко закрыта")
    memory.append_to_memory("Аналитик", "Клиент Ивану нужен звонок")
    response = client.get("/api/memory/search?q=иван&limit=10")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["query"] == "иван"
    assert isinstance(payload["results"], list)
    assert payload["total"] == len(payload["results"])
    assert payload["results"][0]["author"] == "Аналитик"


def test_memory_search_limits_and_caps(clean_memory):
    import memory

    client = app_module.app.test_client()
    memory.append_to_memory("А", "ivan")
    response = client.get("/api/memory/search?q=ivan&max_chars=3")
    assert response.status_code == 200
    data = response.get_json()
    assert len(data["results"]) == 1
    assert data["results"][0]["text"].endswith("…")


def test_memory_search_all_endpoint(tmp_path, monkeypatch, clean_memory):
    memory_file = tmp_path / "knowledge" / "личная-память.md"
    os.makedirs(memory_file.parent, exist_ok=True)
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(memory_file))

    import memory

    memory.append_to_memory("Исследователь", "Клиент Иван, показ запланирован")
    diary.append_to_personal_memory(["Клиент Иван: позвонить в 18:00"])

    client = app_module.app.test_client()
    response = client.get("/api/memory/search/all?q=иван&limit=5")
    assert response.status_code == 200
    data = response.get_json()
    assert data["query"] == "иван"
    assert data["counts"]["shared"] >= 1
    assert data["counts"]["personal"] >= 1
    assert isinstance(data["shared"], list)
    assert isinstance(data["personal"], list)


def test_search_all_includes_only_current_explicit_document_source(tmp_path, monkeypatch, clean_memory):
    import agent_core

    source = tmp_path / "chosen"
    source.mkdir()
    (source / "notes.md").write_text("Порядок подготовки выставки", encoding="utf-8")
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "index"))
    client = app_module.app.test_client()
    assert client.post("/api/index/run").status_code == 200
    url = "/api/memory/search/all?q=выставки"
    found = client.get(url).get_json()
    assert found["counts"]["documents"] == 1
    assert found["documents"][0]["path"] == "notes.md"
    assert "выставки" in found["documents"][0]["snippet"]
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", "")
    assert client.get(url).get_json()["documents"] == []


def test_personal_memory_search_requires_query(tmp_path, monkeypatch):
    memory_file = tmp_path / "knowledge" / "личная-память.md"
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(memory_file))
    client = app_module.app.test_client()
    response = client.get("/api/memory/personal/search")
    assert response.status_code == 400
    assert response.get_json()["error"] == "Пустой запрос"


def test_personal_memory_search_endpoint(tmp_path, monkeypatch):
    memory_file = tmp_path / "knowledge" / "личная-память.md"
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(memory_file))

    path = str(memory_file)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    diary.append_to_personal_memory(["Клиент Иван, срок 18:00"])

    client = app_module.app.test_client()
    response = client.get("/api/memory/personal/search?q=иван&limit=5")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["query"] == "иван"
    assert payload["total"] == len(payload["results"]) == 1
    assert "Иван" in payload["results"][0]["text"]


def test_personal_memory_clear_requires_confirmation(tmp_path, monkeypatch):
    memory_file = tmp_path / "knowledge" / "личная-память.md"
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(memory_file))

    diary.append_to_personal_memory(["Клиент Иван: напоминание"], when=None)
    client = app_module.app.test_client()

    started = client.post("/api/memory/personal/clear")
    assert started.status_code == 202
    payload = started.get_json()
    assert payload["requires_confirmation"] is True
    action = payload["action"]
    assert action["kind"] == "clear_personal_memory"

    confirmed = client.post(f"/api/actions/{action['id']}/confirm")
    assert confirmed.status_code == 200
    assert diary.get_personal_memory(max_chars=10) == ""
