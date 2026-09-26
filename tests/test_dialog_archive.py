# -*- coding: utf-8 -*-
"""Архив разговоров: запись, поиск с учётом падежей, уборка."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import dialog_archive  # noqa: E402


@pytest.fixture
def archive(tmp_path, monkeypatch):
    path = tmp_path / "архив.jsonl"
    monkeypatch.setattr(dialog_archive, "ARCHIVE_FILE", str(path))
    return path


def test_append_and_load(archive):
    assert dialog_archive.append("Что по Портовому?", "Комиссия 3%") is True
    records = dialog_archive.load_all()
    assert len(records) == 1
    assert records[0]["вопрос"] == "Что по Портовому?"
    assert records[0]["ответ"] == "Комиссия 3%"
    assert "когда" in records[0]


def test_empty_not_saved(archive):
    assert dialog_archive.append("", "") is False
    assert dialog_archive.load_all() == []


def test_search_finds_by_word(archive):
    dialog_archive.append("Что по Портовому?", "Комиссия 3 процента")
    dialog_archive.append("Погода сегодня?", "Солнечно")

    found = dialog_archive.search("Портовый")
    assert len(found) == 1
    assert "Портовому" in found[0]["вопрос"]


def test_search_handles_cases(archive):
    """Падежи не должны мешать: «подборка» ↔ «подборку»."""
    dialog_archive.append("Сделай подборку для Ивана", "Готово, три варианта")
    assert dialog_archive.search("подборка")
    assert dialog_archive.search("подборки")


def test_search_ranks_by_hits(archive):
    dialog_archive.append("Иван про ипотеку", "Ставка 6%")
    dialog_archive.append("Иван и Ольга смотрели квартиру", "Понравилась")
    found = dialog_archive.search("Иван ипотека", limit=2)
    assert found and "ипотеку" in found[0]["вопрос"]


def test_search_empty_query(archive):
    dialog_archive.append("что-то", "ответ")
    assert dialog_archive.search("") == []


def test_search_as_text_when_nothing(archive):
    text = dialog_archive.search_as_text("несуществующее")
    assert "ничего не нашлось" in text


def test_search_as_text_formats(archive):
    dialog_archive.append("Что по Сказочному?", "Сдача в 2027")
    text = dialog_archive.search_as_text("Сказочный")
    assert "Спрашивал:" in text and "Ответ был:" in text
    assert "Сдача в 2027" in text


def test_stats(archive):
    dialog_archive.append("раз", "ответ")
    dialog_archive.append("два", "ответ")
    st = dialog_archive.stats()
    assert st["записей"] == 2
    assert st["первая"] and st["последняя"]


def test_prune(archive):
    for i in range(10):
        dialog_archive.append(f"вопрос {i}", "ответ")
    removed = dialog_archive.prune(keep=4)
    assert removed == 6
    records = dialog_archive.load_all()
    assert len(records) == 4
    assert records[0]["вопрос"] == "вопрос 6"      # остались последние


def test_broken_line_skipped(archive):
    dialog_archive.append("нормально", "ответ")
    with open(archive, "a", encoding="utf-8") as f:
        f.write("это не json\n")
    assert len(dialog_archive.load_all()) == 1     # битую строку пропустили


def test_memory_writes_to_archive(archive, monkeypatch, tmp_path):
    """Обмен через memory.append_dialog должен попасть в архив."""
    import memory
    monkeypatch.setattr(memory, "DIALOG_FILE", str(tmp_path / "dialog.json"))
    memory.append_dialog("Вопрос в архив", "Ответ в архив")
    records = dialog_archive.load_all()
    assert any(r["вопрос"] == "Вопрос в архив" for r in records)


def test_tool_registered():
    import web_tools
    names = [d["function"]["name"] for d in web_tools.TOOL_DEFINITIONS]
    assert "past_talks" in names
