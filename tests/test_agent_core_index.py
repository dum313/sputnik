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
        assert results["counts"] == {"shared": 0, "personal": 0, "graph_lines": 0, "documents": 0, "total": 0}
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


def _selected_folder(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    source.mkdir()
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    for name in ("DATA_DIR", "KNOW_DIR", "LOG_DIR", "DIARY_DIR"):
        monkeypatch.setattr(agent_core, name, str(tmp_path / "profile" / name))
    return source


def test_search_returns_relative_titles_and_matching_excerpts(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    (source / "планы").mkdir()
    (source / "планы" / "Отчёт.md").write_text("Итоги работ", encoding="utf-8")
    (source / "заметка.txt").write_text("описание " * 50 + "отчёт по расходам", encoding="utf-8")
    (source / "нет.md").write_text("сводка по расходам", encoding="utf-8")
    agent_core.index_workspace(source)

    matches = agent_core.search_index("ОТЧЕТ")
    assert [m["path"] for m in matches] == ["планы/Отчёт.md", "заметка.txt"]
    assert "отчёт" in matches[1]["snippet"]
    assert len(matches[1]["snippet"]) <= 202
    assert agent_core.search_index("планы итоги", limit=1) == [matches[0]]
    assert agent_core.search_index("отчёт расходы несуществующее") == []
    assert agent_core.search_index("") == []


def test_search_never_returns_stale_documents_or_another_profile(tmp_path, monkeypatch):
    import os

    source = _selected_folder(tmp_path, monkeypatch)
    doc = source / "заметка.txt"
    doc.write_text("видимая запись", encoding="utf-8")
    agent_core.index_workspace(source)
    assert agent_core.search_index("запись")

    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "empty-profile"))
    assert agent_core.search_index("запись") == []
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "profile" / "KNOW_DIR"))
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", "")
    assert agent_core.search_index("запись") == []
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(other))
    assert agent_core.search_index("запись") == []
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))

    before = doc.stat()
    replacement = source / "new.txt"
    replacement.write_text("архивна запись", encoding="utf-8")
    assert replacement.stat().st_size == before.st_size
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, doc)
    assert agent_core.search_index("запись") == []
    agent_core.index_workspace(source)
    assert agent_core.search_index("запись") == [{"path": doc.name, "snippet": "архивна запись"}]
    doc.unlink()
    assert agent_core.search_index("запись") == []
    source.rename(tmp_path / "old-source")
    source.mkdir()
    assert agent_core.search_index("запись") == []


def test_reindex_reads_only_new_or_modified_files_and_never_walks_during_search(tmp_path, monkeypatch):
    import builtins

    source = _selected_folder(tmp_path, monkeypatch)
    docs = [source / f"заметка-{i}.md" for i in range(4)]
    for doc in docs:
        doc.write_text("сводка", encoding="utf-8")
    legacy = tmp_path / "profile" / "KNOW_DIR" / "index.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"files": [{"path": "old.md", "snippet": "сводка"}]}), encoding="utf-8")
    assert agent_core.search_index("сводка") == []
    agent_core.index_workspace(source)
    assert legacy.stat().st_mode & 0o077 == 0
    reads = []
    original = builtins.open

    def counted(path, *args, **kwargs):
        if str(path) in {str(doc) for doc in docs}:
            reads.append(str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counted)
    agent_core.index_workspace(source)
    assert reads == []
    docs[1].write_text("сводка обновлена", encoding="utf-8")
    docs[2].unlink()
    agent_core.index_workspace(source)
    assert reads == [str(docs[1])]
    reads.clear()

    def unexpected_walk(*args, **kwargs):
        raise AssertionError("Поиск не должен обходить выбранную папку.")

    monkeypatch.setattr(agent_core.os, "walk", unexpected_walk)
    assert len(agent_core.search_index("сводка")) == 3
    assert reads == []


def test_copied_profile_index_requires_rebuild_and_links_respect_exclusions(tmp_path, monkeypatch):
    import shutil

    source = _selected_folder(tmp_path, monkeypatch)
    (source / "public.md").write_text("открытый материал", encoding="utf-8")
    (source / "alias.md").symlink_to(source / "public.md")
    hidden = source / ".local.md"
    hidden.write_text("закрытый материал", encoding="utf-8")
    (source / "hidden-link.md").symlink_to(hidden)
    agent_core.index_workspace(source)

    assert len(agent_core.search_index("открытый")) == 2
    assert agent_core.search_index("закрытый") == []

    profile = tmp_path / "copy"
    profile.mkdir()
    index = tmp_path / "profile" / "KNOW_DIR" / "index.json"
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(profile))
    shutil.copy2(index, profile / "index.json")
    assert agent_core.search_index("материал") == []
    agent_core.index_workspace(source)
    assert len(agent_core.search_index("открытый")) == 2
