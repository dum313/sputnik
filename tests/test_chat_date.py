# -*- coding: utf-8 -*-
"""Чат не должен угадывать текущую дату языковой моделью."""

from datetime import datetime

import app
import models


def test_task_questions_read_local_agenda_without_model(tmp_path, monkeypatch):
    import db

    monkeypatch.setattr(app, "CHAT_FILE", str(tmp_path / "chat.json"))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "tasks.db"))
    monkeypatch.setattr(app.day_dispatcher, "_coerce_now", lambda _: datetime(2026, 6, 12, 8, 0))

    def unexpected(*args, **kwargs):
        raise AssertionError("Запрос списка задач не требует истории модели или провайдера")

    monkeypatch.setattr(models, "query_agent", unexpected)
    monkeypatch.setattr(app.utils, "load_user_context", unexpected)
    client = app.app.test_client()

    def ask(message):
        response = client.post("/api/chat", json={"message": message})
        assert response.status_code == 200
        return response.get_json()["answer"]

    assert ask("Просроченные задачи") == "Просроченных задач нет."
    client.post("/api/tasks", json={"text": "Вернуть книгу", "due": "2026-06-11"})
    client.post("/api/tasks", json={"text": "Заказать билеты", "due": "2026-06-12T16:00"})
    client.post("/api/tasks", json={"text": "Сдать макет", "due": "2026-06-22"})
    answer = ask("Какие у меня задачи на сегодня?")
    assert "Вернуть книгу" in answer and "16:00 — Заказать билеты" in answer
    assert "Сдать макет" not in answer
    assert "Заказать билеты" not in ask("Покажи просроченные задачи")
    assert app._task_list_answer("Удали просроченные задачи") is None
    assert app._task_list_answer("Какие задачи на сегодня и сколько стоит билет?") is None
    assert len(client.get("/api/chat/history").get_json()["messages"]) == 6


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
