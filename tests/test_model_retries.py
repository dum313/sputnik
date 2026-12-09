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
    monkeypatch.setattr(config, "MODE", "cloud")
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
    monkeypatch.setattr(config, "MODE", "cloud")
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


def test_local_request_передаёт_request_level_reasoning_none_и_legacy_control(monkeypatch):
    import embedded_model
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return _response("4")

    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(models, "resolve_local_model", lambda _model: "qwen-test")
    monkeypatch.setattr(models, "get_local_client", lambda: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)

    assert models._query_local("qwen-test", "role", "2+2?") == "4"
    assert len(calls) == 1
    assert calls[0]["reasoning_effort"] == "none"
    assert calls[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_local_tuning_не_выключает_reasoning_если_владелец_это_не_включил(monkeypatch):
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", False)
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)
    assert "reasoning_effort" not in models.local_tuning()
    assert "extra_body" not in models.local_tuning()


@pytest.mark.parametrize("status,message,expected", [
    (400, "Unsupported parameter reasoning_effort", True),
    (422, "extra inputs not permitted: reasoning_effort", True),
    (400, "unknown chat_template_kwargs", True),
    (500, "Unsupported parameter reasoning_effort", False),
    (401, "Unsupported parameter reasoning_effort", False),
    (400, "Unsupported model", False),
    (None, "Unsupported parameter reasoning_effort", False),
])
def test_thinking_fallback_только_явная_HTTP_валидация_параметра(status, message, expected):
    error = ValueError(message)
    error.status_code = status
    assert models._thinking_parameter_rejected(error) is expected


def test_reasoning_none_HTTP_400_повторяет_только_неисполненный_запрос(monkeypatch):
    import embedded_model
    calls = []

    class UnsupportedParameter(ValueError):
        status_code = 400

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise UnsupportedParameter("Unsupported parameter reasoning_effort")
        return _response("готово")

    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(models, "resolve_local_model", lambda _model: "local-test")
    monkeypatch.setattr(models, "get_local_client", lambda: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)

    assert models._query_local("local-test", "role", "task") == "готово"
    assert len(calls) == 2
    assert calls[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in calls[1] and "extra_body" not in calls[1]


@pytest.mark.parametrize("finish_reason,content", [("length", ""), ("stop", "  "), (None, None)])
def test_пустой_local_content_не_успех_и_не_повтор_цикла(monkeypatch, finish_reason, content):
    import embedded_model
    calls, infos = [], []

    def create(**kwargs):
        calls.append(kwargs)
        response = _response(content)
        response.choices[0].finish_reason = finish_reason
        response.choices[0].message.reasoning_content = "synthetic private reasoning is never an answer"
        return response

    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(models, "resolve_local_model", lambda _model: "qwen-test")
    monkeypatch.setattr(models, "get_local_client", lambda: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(models.log_module, "log_info", infos.append)
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)

    with pytest.raises(models._EmptyModelAnswerError, match="итоговый ответ"):
        models._query_local("qwen-test", "role", "2+2?")
    assert len(calls) == 1
    assert not any("Local model response" in message for message in infos)
    assert models._THINKING_OFF_SUPPORTED is True
