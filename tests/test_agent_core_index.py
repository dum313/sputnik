# -*- coding: utf-8 -*-
"""Регрессия: ночной индекс не должен копировать кэши и личные данные."""

import json

import agent_core


def test_index_workspace_skips_runtime_generated_and_private_files(
        tmp_path, monkeypatch):
    root = tmp_path / "project"
    knowledge = tmp_path / "knowledge"
    diary = tmp_path / "diary"
    logs = tmp_path / "logs"
    root.mkdir()

    (root / "main.py").write_text("print('ok')", encoding="utf-8")
    (root / "README.md").write_text("# Документация", encoding="utf-8")
    (root / "klienty.json").write_text('{"phone": "private"}', encoding="utf-8")

    for dirname in (".venv", ".whisper-venv", ".git", "graphify-out",
                    "__pycache__", "data", "logs"):
        directory = root / dirname
        directory.mkdir()
        (directory / "noise.py").write_text("SECRET = True", encoding="utf-8")

    monkeypatch.setattr(agent_core, "DATA_DIR", str(tmp_path / "data-out"))
    monkeypatch.setattr(agent_core, "DIARY_DIR", str(diary))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(knowledge))
    monkeypatch.setattr(agent_core, "LOG_DIR", str(logs))

    entries = agent_core.index_workspace(str(root))
    paths = {entry["path"] for entry in entries}

    assert paths == {"main.py", "README.md"}
    saved = json.loads((knowledge / "index.json").read_text(encoding="utf-8"))
    assert {entry["path"] for entry in saved["files"]} == paths


def test_fresh_profile_search_and_nightly_update_do_not_import_project_files(tmp_path, monkeypatch):
    import app
    import config

    project = tmp_path / "project"
    profile = tmp_path / "profile"
    source = tmp_path / "selected"
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "example.py").write_text("fixture_marker", encoding="utf-8")
    source.mkdir()
    (source / "note.md").write_text("owner_marker", encoding="utf-8")
    (source / "link.md").symlink_to(project / "tests" / "example.py")

    monkeypatch.setattr(agent_core, "BASE", str(project))
    monkeypatch.setattr(app, "BASE", str(project))
    for name, relative in [("DATA_DIR", "data"), ("KNOW_DIR", "knowledge"),
                           ("DIARY_DIR", "diary"), ("LOG_DIR", "logs")]:
        monkeypatch.setattr(agent_core, name, str(profile / relative))
    monkeypatch.setattr(config, "PAMYAT_FILE", str(profile / "shared.json"))
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(profile / "knowledge" / "memory.md"))
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", "")

    assert agent_core.daily_update() == {"index_count": 0}
    index = profile / "knowledge" / "index.json"
    assert not index.exists()
    client = app.app.test_client()
    response = client.post("/api/index/run")
    assert response.status_code == 400 and response.get_json()["error"]
    assert not index.exists()
    for term in ["fixture_marker", "owner_marker"]:
        results = client.get("/api/memory/search/all", query_string={"q": term}).get_json()
        assert results["counts"] == {"shared": 0, "personal": 0, "graph_lines": 0, "total": 0}
    assert not index.exists()

    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    response = client.post("/api/index/run")
    assert response.status_code == 200 and response.get_json() == {"ok": True, "count": 1}
    files = json.loads(index.read_text(encoding="utf-8"))["files"]
    assert [(item["path"], item["snippet"]) for item in files] == [("note.md", "owner_marker")]
    assert agent_core.daily_update()["index_count"] == 1
    files = json.loads(index.read_text(encoding="utf-8"))["files"]
    assert [(item["path"], item["snippet"]) for item in files] == [("note.md", "owner_marker")]

    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(tmp_path / "missing"))
    response = client.post("/api/index/run")
    assert response.status_code == 400 and response.get_json()["error"]
    assert json.loads(index.read_text(encoding="utf-8"))["files"] == files
