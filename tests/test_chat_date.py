# -*- coding: utf-8 -*-
"""Чат не должен угадывать текущую дату языковой моделью."""

from datetime import datetime

import app
import models


def test_chat_answers_date_without_calling_model(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "CHAT_FILE", str(tmp_path / "chat.json"))
    monkeypatch.setattr(
        app.utils,
        "krasnoyarsk_now",
        lambda: datetime(2026, 7, 26, 21, 15),
    )

    def model_must_not_run(*args, **kwargs):
        raise AssertionError("модель не должна определять системную дату")

    monkeypatch.setattr(models, "query_agent", model_must_not_run)
    client = app.app.test_client()

    first = client.post("/api/chat", json={"message": "Какой сегодня день?"})
    second = client.post("/api/chat", json={"message": "Уверен?"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.get_json()["answer"] == "Сегодня воскресенье, 26 июля 2026 года."
    assert second.get_json()["answer"] == "Сегодня воскресенье, 26 июля 2026 года."


def test_chat_uses_personal_mode(tmp_path, monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, Personality/Этап 5: главный браузерный чат —
    один из entrypoint'ов, которые обязаны идти через слой характера."""
    monkeypatch.setattr(app, "CHAT_FILE", str(tmp_path / "chat.json"))
    captured = {}

    def fake_query_agent(**kwargs):
        captured.update(kwargs)
        return "ответ"

    monkeypatch.setattr(models, "query_agent", fake_query_agent)
    client = app.app.test_client()

    response = client.post("/api/chat", json={"message": "Как лучше спланировать день?"})

    assert response.status_code == 200
    assert captured.get("mode") == "PERSONAL"
