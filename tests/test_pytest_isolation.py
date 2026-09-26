# -*- coding: utf-8 -*-
"""Регрессия ранней pytest-изоляции до collection.

Здесь намеренно нет monkeypatch для dialog_archive.ARCHIVE_FILE:
тест проверяет именно безопасный модульный default, полученный из
DIALOG_ARCHIVE_FILE до импорта production-модулей.
"""

from pathlib import Path

import dialog_archive
import memory


def test_memory_append_dialog_never_targets_working_archive(
    isolated_session_root: Path,
    monkeypatch,
):
    project_root = Path(__file__).resolve().parents[1]
    working_archive = (project_root / "data" / "архив-разговоров.jsonl").resolve()
    isolated_archive = Path(dialog_archive.ARCHIVE_FILE).resolve()

    assert isolated_archive != working_archive
    assert isolated_archive.is_relative_to(isolated_session_root)

    # Короткая dialog.json-память пока не имеет env-переопределения,
    # поэтому здесь подменяем только её; путь архива остаётся default.
    monkeypatch.setattr(
        memory,
        "DIALOG_FILE",
        str(isolated_session_root / "data" / "dialog-regression.json"),
    )

    written_paths = []
    original_append_jsonl = dialog_archive.storage.append_jsonl

    def guarded_append_jsonl(path, item):
        resolved = Path(path).resolve()
        assert resolved != working_archive
        assert resolved.is_relative_to(isolated_session_root)
        written_paths.append(resolved)
        original_append_jsonl(path, item)

    monkeypatch.setattr(dialog_archive.storage, "append_jsonl", guarded_append_jsonl)

    memory.append_dialog("pytest isolation marker", "isolated archive")

    assert written_paths == [isolated_archive]
    assert any(
        record.get("вопрос") == "pytest isolation marker"
        for record in dialog_archive.load_all()
    )
