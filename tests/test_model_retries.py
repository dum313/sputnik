# -*- coding: utf-8 -*-
"""Точечные проверки повторов запросов к моделям."""

from types import SimpleNamespace

import pytest

import config
import models


def _response(content="", tool_calls=None):
    """Обычный (непотоковый) ответ — так отвечает облачный OpenAI."""
    message = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        reasoning=None,
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _кадр(content=None, tool_calls=None):
    delta = SimpleNamespace(
        content=content, reasoning_content=None, tool_calls=tool_calls
    )
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _поток(content="", tool_calls=None):
    """Потоковый ответ — так отвечает LM Studio, по кусочкам.

    Список кадров, а не генератор: один и тот же ответ иногда нужно
    прочитать дважды.
    """
    кадры = []
    if tool_calls:
        кадры.append(_кадр(tool_calls=[
            SimpleNamespace(
                index=i, id=в.id,
                function=SimpleNamespace(
                    name=в.function.name, arguments=в.function.arguments),
            )
            for i, в in enumerate(tool_calls)
        ]))
    if content:
        кадры.append(_кадр(content=content))
    return кадры or [_кадр()]


def test_strip_thinking_is_plain_fast_function(monkeypatch):
    """Чистка текста не должна ждать и не должна быть обёрнута retry."""
    monkeypatch.setattr(
        models.time,
        "sleep",
        lambda _seconds: pytest.fail("strip_thinking не должен вызывать sleep"),
    )

    assert models.strip_thinking("<think>черновик</think>Готовый ответ") == "Готовый ответ"
    assert not hasattr(models.strip_thinking, "__wrapped__")


def test_openai_request_retries_transient_timeout(monkeypatch):
    """Временный транспортный сбой повторяется с ограниченной задержкой."""
    calls = []
    waits = []

    def create(**_kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("temporary timeout")
        return _response("готово")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setattr(models, "get_openai_client", lambda: client)
    monkeypatch.setattr(models.time, "sleep", waits.append)
    monkeypatch.setattr(config, "MAX_RETRIES", 3)

    assert models._query_openai("model", "role", "task") == "готово"
    assert len(calls) == 2
    assert waits == [1.0]


def test_openai_request_does_not_retry_validation_error(monkeypatch):
    """Неверные параметры не исправятся от повторного запроса."""
    calls = []
    waits = []

    def create(**_kwargs):
        calls.append(1)
        raise ValueError("invalid model")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setattr(models, "get_openai_client", lambda: client)
    monkeypatch.setattr(models.time, "sleep", waits.append)
    monkeypatch.setattr(config, "MAX_RETRIES", 3)

    with pytest.raises(ValueError, match="invalid model"):
        models._query_openai("model", "role", "task")

    assert len(calls) == 1
    assert waits == []


def test_tool_side_effect_is_not_duplicated_when_next_request_retries(monkeypatch):
    """Сбой после инструмента повторяет только запрос модели, не сам инструмент."""
    import web_tools

    tool_call = SimpleNamespace(
        id="call-1",
        function=SimpleNamespace(
            name="task_add",
            arguments='{"text":"позвонить клиенту"}',
        ),
    )
    provider_results = [
        _поток(tool_calls=[tool_call]),
        TimeoutError("temporary timeout"),
        _поток("задача добавлена"),
    ]
    provider_calls = []
    tool_calls = []
    waits = []

    def create(**_kwargs):
        provider_calls.append(1)
        item = provider_results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def run_tool(name, arguments):
        tool_calls.append((name, arguments))
        return "сохранено"

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setattr(web_tools, "run_agent_tool", run_tool)
    monkeypatch.setattr(models.time, "sleep", waits.append)
    monkeypatch.setattr(config, "MAX_RETRIES", 3)

    result = models._chat_with_tools(client, "model", "role", "task")

    assert result == "задача добавлена"
    assert len(provider_calls) == 3
    assert tool_calls == [
        ("task_add", {"text": "позвонить клиенту"}),
    ]
    assert waits == [1.0]


def test_embedded_failure_after_mutation_does_not_replay_via_fallback(monkeypatch):
    """После записи MLX-цикл не начинается заново через LM Studio."""
    import embedded_model
    import web_tools

    embedded_results = [
        '{"tool_calls":[{"name":"task_add","arguments":{"text":"позвонить"}}]}',
        TimeoutError("temporary timeout"),
        TimeoutError("temporary timeout"),
        TimeoutError("temporary timeout"),
    ]
    embedded_calls = []
    tool_calls = []
    waits = []

    def chat(_messages, max_tokens):
        embedded_calls.append(max_tokens)
        item = embedded_results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def run_tool(name, arguments):
        tool_calls.append((name, arguments))
        return "сохранено"

    monkeypatch.setattr(embedded_model, "ENABLED", True)
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(embedded_model, "chat", chat)
    monkeypatch.setattr(web_tools, "run_agent_tool", run_tool)
    monkeypatch.setattr(models.time, "sleep", waits.append)
    monkeypatch.setattr(config, "MAX_RETRIES", 3)
    monkeypatch.setattr(
        models,
        "get_local_client",
        lambda: pytest.fail("LM Studio не должен повторять выполненное действие"),
    )

    with pytest.raises(models._UnsafeToReplayError):
        models._query_local("model", "role", "task", web_search=True)

    assert len(embedded_calls) == 4
    assert tool_calls == [("task_add", {"text": "позвонить"})]
    assert waits == [1.0, 2.0]
