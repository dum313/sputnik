# -*- coding: utf-8 -*-
"""Tests for dialog history (продолжение разговора)."""

import os
import pytest

import memory


@pytest.fixture(autouse=True)
def dialog_file(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DIALOG_FILE", str(tmp_path / "dialog.json"))


class TestDialog:
    def test_empty_by_default(self):
        assert memory.load_dialog() == []
        assert memory.get_dialog_as_text() == ""

    def test_append_and_format(self):
        memory.append_dialog("Подборка двушек", "Уточните бюджет и район")
        memory.append_dialog("Бюджет 6 млн, Взлётка", "Вот 4 варианта: ...")
        text = memory.get_dialog_as_text()
        assert "Пользователь: Подборка двушек" in text
        assert "Ассистент: Уточните бюджет" in text
        assert "Бюджет 6 млн" in text

    def test_keeps_only_last_turns(self):
        for i in range(10):
            memory.append_dialog(f"вопрос {i}", f"ответ {i}")
        turns = memory.load_dialog()
        assert len(turns) == memory.MAX_DIALOG_TURNS
        assert turns[-1]["user"] == "вопрос 9"
        assert turns[0]["user"] == f"вопрос {10 - memory.MAX_DIALOG_TURNS}"

    def test_clear(self):
        memory.append_dialog("а", "б")
        memory.clear_dialog()
        assert memory.load_dialog() == []
        assert memory.get_dialog_as_text() == ""

    def test_long_texts_truncated(self):
        memory.append_dialog("х" * 5000, "у" * 5000)
        turns = memory.load_dialog()
        assert len(turns[0]["user"]) <= 1000
        assert len(turns[0]["assistant"]) <= 2000


class TestDialogInOrchestration:
    def test_dialog_context_reaches_agents(self, monkeypatch, tmp_path):
        """После первого запуска второй видит историю диалога."""
        import agents
        import models
        import config

        monkeypatch.setattr(config, "PAMYAT_FILE", str(tmp_path / "pamyat.json"))

        received = []
        def mock_query(**kwargs):
            received.append(kwargs.get("task", ""))
            return "Уточните бюджет"
        monkeypatch.setattr(models, "query_agent", mock_query)

        agents.orchestrate_command("Подбери квартиру Ивану")
        received.clear()
        agents.orchestrate_command("Бюджет 6 млн")

        assert any("ИСТОРИЯ ДИАЛОГА" in t and "Подбери квартиру Ивану" in t
                   for t in received)
