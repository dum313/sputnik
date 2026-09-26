# -*- coding: utf-8 -*-
"""Пустой ответ «думающей» модели не должен доходить до пользователя.

Qwen3.5 иногда тратит весь лимит токенов на размышления и возвращает
content="". В логах LM Studio это видно как completion_tokens=1037 при
reasoning_tokens=1036. Раньше такой ответ уходил в чат пустотой.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import models  # noqa: E402


class _Сообщение:
    def __init__(self, content, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _Ответ:
    def __init__(self, content, tool_calls=None):
        self.choices = [type("C", (), {"message": _Сообщение(content, tool_calls)})()]


class _Клиент:
    """Заглушка LM Studio: отдаёт заранее заданные ответы по очереди."""

    def __init__(self, *ответы):
        self.ответы = list(ответы)
        self.вызовов = 0
        self.completions = self
        self.chat = self

    def create(self, **kwargs):
        self.вызовов += 1
        self.последние_сообщения = kwargs.get("messages", [])
        return self.ответы.pop(0) if self.ответы else _Ответ("")


def test_answer_text_strips_and_handles_none():
    assert models._answer_text(_Сообщение(None)) == ""
    assert models._answer_text(_Сообщение("\n\n")) == ""
    assert models._answer_text(_Сообщение("  ответ  ")) == "ответ"


def test_retry_returns_second_attempt():
    клиент = _Клиент(_Ответ("вот ответ"))
    текст = models._retry_for_answer(клиент, "qwen", [{"role": "user", "content": "?"}])
    assert текст == "вот ответ"
    assert клиент.вызовов == 1


def test_retry_asks_for_answer_without_thinking():
    клиент = _Клиент(_Ответ("ответ"))
    models._retry_for_answer(клиент, "qwen", [{"role": "user", "content": "?"}])
    просьба = клиент.последние_сообщения[-1]["content"]
    assert "размышлени" in просьба.lower()


def test_two_empty_answers_give_honest_message():
    """Второй пустой ответ — честное объяснение, а не пустая строка."""
    клиент = _Клиент(_Ответ(""))
    текст = models._retry_for_answer(клиент, "qwen", [{"role": "user", "content": "?"}])
    assert текст == models.ОТВЕТ_НЕ_НАПИСАН
    assert текст.strip(), "пустоту показывать нельзя"


def test_retry_survives_broken_connection():
    class _Падает(_Клиент):
        def create(self, **kwargs):
            raise ConnectionError("LM Studio закрылся")

    текст = models._retry_for_answer(_Падает(), "qwen", [])
    assert текст == models.ОТВЕТ_НЕ_НАПИСАН
