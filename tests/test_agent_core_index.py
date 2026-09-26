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
