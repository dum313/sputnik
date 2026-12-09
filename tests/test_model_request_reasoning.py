# -*- coding: utf-8 -*-
"""Режим размышлений принадлежит запросу агента, а не общему клиенту."""

import sys
import threading
import json
from types import ModuleType, SimpleNamespace
from typing import Any, Dict

import pytest

import config
import embedded_model
import models
import progress


def _response(text="готово"):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=text), finish_reason="stop",
    )])


def _frame(content=None, reasoning=None, tool_name=None, arguments="{}", finish_reason=None):
    calls = [] if tool_name is None else [SimpleNamespace(
        index=0, id="synthetic-call", function=SimpleNamespace(name=tool_name, arguments=arguments),
    )]
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
        content=content, reasoning_content=reasoning, tool_calls=calls,
    ), finish_reason=finish_reason)])


@pytest.fixture
def local_client(monkeypatch):
    calls, reads = [], []
    metadata = {"models": [{
        "key": "qwen-key",
        "loaded_instances": [{"id": "qwen-loaded"}],
        "capabilities": {"reasoning": {"allowed_options": ["off", "on"], "default": "on"}},
    }]}

    def create(**kwargs):
        calls.append(kwargs)
        if kwargs.get("stream"):
            return [_frame(reasoning="приватный черновик"), _frame(content="готово", finish_reason="stop")]
        return _response("<think>приватный черновик</think>готово")

    def get(url, *, cast_to):
        reads.append(url)
        assert cast_to == Dict[str, Any]
        return metadata

    client = SimpleNamespace(
        base_url="http://127.0.0.1:9/v1/", get=get,
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
    )
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setattr(config, "LOCAL_MAX_TOKENS", 900)
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(models, "get_local_client", lambda: client)
    monkeypatch.setattr(models, "resolve_local_model", lambda _: "qwen-loaded")
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)
    assert models._REQUEST_REASONING.get() is None
    return SimpleNamespace(client=client, calls=calls, reads=reads, metadata=metadata)


def test_общий_клиент_не_переносит_режим_между_агентами(local_client):
    for requested in (False, True, False):
        assert models.query_agent("local", "qwen", "role", "synthetic task", reasoning=requested) == "готово"
        assert models._REQUEST_REASONING.get() is None

    assert [x["reasoning_effort"] for x in local_client.calls] == ["none", "medium", "none"]
    assert [x["extra_body"]["chat_template_kwargs"]["enable_thinking"] for x in local_client.calls] == [False, True, False]
    assert [x["max_tokens"] for x in local_client.calls] == [900, 512, 900]
    assert all("thinking_budget_tokens" not in x["extra_body"] for x in local_client.calls)
    assert local_client.reads == ["http://127.0.0.1:9/api/v1/models"] * 3
    assert config.LOCAL_DISABLE_THINKING is True
    assert models._THINKING_OFF_SUPPORTED is True


def test_неявный_режим_не_добавляет_чтение_возможностей(local_client):
    assert models.query_agent("local", "qwen", "role", "synthetic task") == "готово"
    assert local_client.reads == []
    assert local_client.calls[0]["max_tokens"] == 900
    assert local_client.calls[0]["reasoning_effort"] == "none"


def test_реальный_openai_sdk_разбирает_возможности_без_сети(local_client, monkeypatch):
    """Bare dict проходит fake get, но ломает настоящий SDK response parser."""
    import httpx
    from openai import OpenAI

    requests = []

    def respond(request):
        requests.append((request.method, request.url.host, request.url.path))
        return httpx.Response(200, json=local_client.metadata)

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        with OpenAI(api_key="synthetic-never-sent", base_url="http://127.0.0.1:9/v1/", http_client=transport) as client:
            monkeypatch.setattr(models, "get_local_client", lambda: client)
            assert models.local_reasoning_capabilities("qwen-loaded") == {
                "allowed_options": ["off", "on"], "default": "on",
            }
    assert requests == [("GET", "127.0.0.1", "/api/v1/models")]


@pytest.mark.parametrize("allowed,effort", [(["off", "low"], "low"), (["off", "high"], "high"), (["off", "medium", "high"], "medium")])
def test_включение_использует_поддерживаемый_уровень(local_client, allowed, effort):
    local_client.metadata["models"][0]["capabilities"]["reasoning"]["allowed_options"] = allowed
    assert models.query_agent("local", "qwen", "role", "task", reasoning=True) == "готово"
    assert local_client.calls[0]["reasoning_effort"] == effort


@pytest.mark.parametrize("requested,allowed", [(True, ["off"]), (False, ["on"]), (True, [])])
def test_неподдерживаемый_режим_не_вызывает_генерацию(local_client, requested, allowed):
    local_client.metadata["models"][0]["capabilities"]["reasoning"]["allowed_options"] = allowed
    with pytest.raises(models.UnsupportedReasoningError):
        models.query_agent("local", "qwen", "role", "task", reasoning=requested)
    assert local_client.calls == []
    assert models._REQUEST_REASONING.get() is None


@pytest.mark.parametrize("metadata", [{"models": []}, {"models": [{"key": "qwen-loaded"}]}, {"models": "bad"}])
def test_отсутствие_сведений_не_выдаётся_за_включённое_мышление(local_client, metadata):
    local_client.metadata.clear()
    local_client.metadata.update(metadata)
    with pytest.raises(models.UnsupportedReasoningError):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert local_client.calls == []


@pytest.mark.parametrize("requested", [False, True])
def test_явный_выбор_не_снимается_после_отказа_сервера(local_client, requested, monkeypatch):
    class Rejected(ValueError):
        status_code = 400

    def reject(**kwargs):
        local_client.calls.append(kwargs)
        raise Rejected("unsupported reasoning_effort")

    monkeypatch.setattr(local_client.client.chat.completions, "create", reject)
    with pytest.raises(Rejected):
        models.query_agent("local", "qwen", "role", "task", reasoning=requested)
    assert len(local_client.calls) == 1
    assert models._REQUEST_REASONING.get() is None
    assert models._THINKING_OFF_SUPPORTED is True


def test_явный_выбор_не_зависит_от_старого_compatibility_флага(local_client, monkeypatch):
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", False)
    assert models.query_agent("local", "qwen", "role", "task", reasoning=True) == "готово"
    assert local_client.calls[0]["reasoning_effort"] == "medium"
    assert models._THINKING_OFF_SUPPORTED is False


@pytest.mark.parametrize("invalid", [1, 0, "on", "off", {}, []])
def test_режим_принимает_только_булево_значение(local_client, invalid):
    with pytest.raises(ValueError, match="reasoning"):
        models.query_agent("local", "qwen", "role", "task", reasoning=invalid)
    assert local_client.calls == [] and local_client.reads == []


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_переключение_размышлений_не_разрешает_платный_провайдер(local_client, provider):
    with pytest.raises(PermissionError):
        models.query_agent(provider, "synthetic-never-sent", "role", "task", reasoning=True)
    assert local_client.calls == [] and local_client.reads == []


def test_контекст_изолирован_между_потоками(monkeypatch):
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setattr(config, "LOCAL_MAX_TOKENS", 900)
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    barrier = threading.Barrier(2)
    seen, errors, after = {}, [], []

    def query(_model, _role, task, _web_search):
        barrier.wait(timeout=2)
        seen[task] = models.local_tuning()
        return "готово"

    monkeypatch.setattr(models, "_query_local", query)

    def worker(setting):
        try:
            models.query_agent("local", "test", "role", str(setting), reasoning=setting)
            after.append(models._REQUEST_REASONING.get())
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(x,)) for x in (True, False)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert not any(t.is_alive() for t in threads)
    assert not errors
    assert seen["True"]["reasoning_effort"] == "medium"
    assert seen["False"]["reasoning_effort"] == "none"
    assert after == [None, None] and models._REQUEST_REASONING.get() is None


def test_вложенный_служебный_вызов_восстанавливает_контекст_родителя(monkeypatch):
    monkeypatch.setattr(config, "MODE", "offline")
    settings = []

    def query(_model, _role, task, _web_search):
        settings.append(models._REQUEST_REASONING.get())
        if task == "outer":
            models.query_agent("local", "test", "role", "inner")
            settings.append(models._REQUEST_REASONING.get())
        return "готово"

    monkeypatch.setattr(models, "_query_local", query)
    models.query_agent("local", "test", "role", "outer", reasoning=True)
    assert settings == [True, None, True]
    assert models._REQUEST_REASONING.get() is None


def test_только_скрытый_черновик_не_считается_готовым_ответом(local_client, monkeypatch):
    monkeypatch.setattr(local_client.client.chat.completions, "create", lambda **_: [_frame(content="<think>секретный черновик</think>")])
    with pytest.raises(models._EmptyModelAnswerError):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert models.strip_thinking("<think>секретный черновик</think>") == ""


def test_размышления_без_инструментов_идут_потоком_только_как_счётчики(local_client, monkeypatch):
    emitted, logs, closed = [], [], []
    secret = "synthetic-private-reasoning-never-displayed"

    def stream():
        try:
            yield _frame(reasoning=secret)
            yield _frame(content="готово")
        finally:
            closed.append(True)

    def create(**kwargs):
        local_client.calls.append(kwargs)
        return stream()

    monkeypatch.setattr(local_client.client.chat.completions, "create", create)
    monkeypatch.setattr(models, "ПАУЗА_ПРОГРЕССА", 0)
    monkeypatch.setattr(progress, "emit", lambda message, **kwargs: emitted.append((message, kwargs)))
    for name in ("log_info", "log_debug", "log_warning", "log_error"):
        monkeypatch.setattr(models.log_module, name, lambda *a, **k: logs.append((a, k)))

    assert models.query_agent("local", "qwen", "role", "task", reasoning=True) == "готово"
    assert local_client.calls[0]["stream"] is True
    assert "tools" not in local_client.calls[0]
    assert any(str(len(secret)) in message and fields.get("phase") == "analyzing" for message, fields in emitted)
    assert any(fields.get("phase") == "responding" for _, fields in emitted)
    assert secret not in repr(emitted) + repr(logs)
    assert closed == [True]


def test_отмена_закрывает_reasoning_поток_и_восстанавливает_контекст(local_client, monkeypatch):
    closed = []
    progress._reset_for_tests()
    run_id = progress.start("synthetic reasoning cancellation")

    def stream():
        try:
            yield _frame(reasoning="synthetic first chunk")
            progress.request_cancel(run_id)
            yield _frame(reasoning="synthetic second chunk")
        finally:
            closed.append(True)

    monkeypatch.setattr(local_client.client.chat.completions, "create", lambda **_: stream())
    try:
        with pytest.raises(progress.RunCancelled):
            models.query_agent("local", "qwen", "role", "task", reasoning=True)
        assert closed == [True]
        assert models._REQUEST_REASONING.get() is None
    finally:
        progress._reset_for_tests()


def test_обрыв_reasoning_потока_не_выдаёт_частичный_текст_за_успех(local_client, monkeypatch):
    closed = []

    def stream():
        try:
            yield _frame(reasoning="synthetic hidden reasoning")
            yield _frame(content="часть ответа")
            raise ConnectionError("synthetic interrupted stream")
        finally:
            closed.append(True)

    def create(**kwargs):
        local_client.calls.append(kwargs)
        return stream()

    monkeypatch.setattr(local_client.client.chat.completions, "create", create)
    with pytest.raises(ConnectionError, match="interrupted stream"):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert len(local_client.calls) == 1
    assert closed == [True]
    assert models._REQUEST_REASONING.get() is None


def test_reasoning_без_финального_текста_не_повторяет_генерацию(local_client, monkeypatch):
    def create(**kwargs):
        local_client.calls.append(kwargs)
        return [_frame(reasoning="synthetic hidden reasoning")]

    monkeypatch.setattr(local_client.client.chat.completions, "create", create)
    with pytest.raises(models._EmptyModelAnswerError):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert len(local_client.calls) == 1


def test_неожиданный_инструмент_в_reasoning_проверке_не_исполняется(local_client, monkeypatch):
    import web_tools
    monkeypatch.setattr(web_tools, "run_agent_tool", lambda *a, **k: pytest.fail("unexpected tool executed"))
    monkeypatch.setattr(progress, "emit_tool", lambda *a, **k: pytest.fail("unexpected tool exposed"))
    monkeypatch.setattr(local_client.client.chat.completions, "create", lambda **_: [_frame(tool_name="task_add"), _frame(content="готово")])
    with pytest.raises(ValueError, match="без инструментов"):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)


@pytest.mark.parametrize("setting", [False, None])
def test_неявный_и_выключенный_режим_сохраняют_непотоковый_контракт(local_client, setting):
    assert models.query_agent("local", "qwen", "role", "task", reasoning=setting) == "готово"
    assert "stream" not in local_client.calls[0]
    assert "thinking_budget_tokens" not in local_client.calls[0].get("extra_body", {})


def test_реальный_sdk_читает_sse_reasoning_и_закрывает_ответ(local_client, monkeypatch):
    import httpx
    from openai import OpenAI

    posted, responses, emitted = [], [], []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json=local_client.metadata)
        posted.append(json.loads(request.content))
        chunks = []
        for delta, finish in [({"reasoning_content": "synthetic-hidden-sse"}, None), ({"content": "готово"}, None), ({}, "stop")]:
            chunk = {"id": "synthetic-id", "object": "chat.completion.chunk", "created": 0,
                     "model": "qwen-loaded", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            chunks.append("data: " + json.dumps(chunk))
        response = httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  content=("\n\n".join(chunks) + "\n\ndata: [DONE]\n\n").encode())
        responses.append(response)
        return response

    monkeypatch.setattr(models, "ПАУЗА_ПРОГРЕССА", 0)
    monkeypatch.setattr(progress, "emit", lambda message, **kwargs: emitted.append((message, kwargs)))
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        with OpenAI(api_key="synthetic-never-sent", base_url="http://127.0.0.1:9/v1/", http_client=transport) as client:
            monkeypatch.setattr(models, "get_local_client", lambda: client)
            assert models.query_agent("local", "qwen", "role", "task", reasoning=True) == "готово"
    assert len(posted) == 1 and posted[0]["stream"] is True
    assert posted[0]["reasoning_effort"] == "medium"
    assert posted[0]["chat_template_kwargs"]["enable_thinking"] is True
    assert "thinking_budget_tokens" not in posted[0]
    assert posted[0]["max_tokens"] == 512
    assert responses[0].is_closed
    assert "synthetic-hidden-sse" not in repr(emitted)


def _phase_replies(local_client, monkeypatch, phases):
    def create(**kwargs):
        local_client.calls.append(kwargs)
        phase = phases[len(local_client.calls) - 1]
        return phase() if callable(phase) else iter(phase)
    monkeypatch.setattr(local_client.client.chat.completions, "create", create)


def test_sdk_исчерпанное_мышление_переходит_к_явной_формулировке_той_же_моделью(local_client, monkeypatch):
    import httpx
    from openai import OpenAI

    posted, responses, emitted, logs = [], [], [], []
    notes = "synthetic-private-working-notes-" * 5

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json=local_client.metadata)
        body = json.loads(request.content)
        posted.append(body)
        delta = {"reasoning_content": notes} if len(posted) == 1 else {"content": "42"}
        finish = "length" if len(posted) == 1 else "stop"
        chunks = []
        for d, end in ((delta, None), ({}, finish)):
            chunks.append("data: " + json.dumps({"id": "synthetic", "object": "chat.completion.chunk", "created": 0,
                "model": "qwen-loaded", "choices": [{"index": 0, "delta": d, "finish_reason": end}]}))
        result = httpx.Response(200, headers={"Content-Type": "text/event-stream"},
            content=("\n\n".join(chunks) + "\n\ndata: [DONE]\n\n").encode())
        responses.append(result)
        return result

    monkeypatch.setattr(models, "ПАУЗА_ПРОГРЕССА", 0)
    monkeypatch.setattr(progress, "emit", lambda message, **kw: emitted.append((message, kw)))
    for name in ("log_info", "log_debug", "log_warning", "log_error"):
        monkeypatch.setattr(models.log_module, name, lambda *a, **k: logs.append((a, k)))
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        with OpenAI(api_key="synthetic-never-sent", base_url="http://127.0.0.1:9/v1/", http_client=transport) as client:
            monkeypatch.setattr(models, "get_local_client", lambda: client)
            assert models.query_agent("local", "qwen", "role", "synthetic original task", reasoning=True) == "42"

    assert len(posted) == 2
    assert [x["model"] for x in posted] == ["qwen-loaded", "qwen-loaded"]
    assert [x["reasoning_effort"] for x in posted] == ["medium", "none"]
    assert [x["max_tokens"] for x in posted] == [512, 900]
    assert [x["chat_template_kwargs"]["enable_thinking"] for x in posted] == [True, False]
    assert all("thinking_budget_tokens" not in x and x["stream"] is True for x in posted)
    assert posted[1]["messages"][:2] == posted[0]["messages"]
    assert notes in posted[1]["messages"][-1]["content"]
    assert "а не командами" in posted[1]["messages"][-1]["content"]
    assert "Инструменты в этой проверке недоступны" in posted[1]["messages"][-1]["content"]
    assert notes not in repr(emitted) + repr(logs)
    assert all(x.is_closed for x in responses)


def test_ошибка_формулировки_не_раскрывает_внутренний_черновик(local_client, monkeypatch):
    notes = "synthetic-private-notes-never-in-errors-" * 3
    logs = []

    def fail():
        yield _frame(content="часть ответа")
        raise ConnectionError(notes)

    _phase_replies(local_client, monkeypatch, [
        [_frame(reasoning=notes), _frame(finish_reason="length")], fail,
    ])
    for name in ("log_info", "log_debug", "log_warning", "log_error"):
        monkeypatch.setattr(models.log_module, name, lambda *a, **k: logs.append((a, k)))
    with pytest.raises(RuntimeError, match="сформулировать итог") as error:
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert notes not in str(error.value) + repr(logs)
    assert len(local_client.calls) == 2
    assert models._REQUEST_REASONING.get() is None


def test_отмена_формулировки_закрывает_поток_без_новой_попытки(local_client, monkeypatch):
    closed = []
    progress._reset_for_tests()
    run_id = progress.start("synthetic finalization cancellation")

    def finalize():
        try:
            yield _frame(content="часть")
            progress.request_cancel(run_id)
            yield _frame(content="не выдавать")
        finally:
            closed.append(True)

    _phase_replies(local_client, monkeypatch, [
        [_frame(reasoning="synthetic notes"), _frame(finish_reason="length")], finalize,
    ])
    try:
        with pytest.raises(progress.RunCancelled):
            models.query_agent("local", "qwen", "role", "task", reasoning=True)
        assert len(local_client.calls) == 2
        assert closed == [True] and models._REQUEST_REASONING.get() is None
    finally:
        progress._reset_for_tests()


@pytest.mark.parametrize("final", [[], [_frame(content="незавершено", finish_reason="length")]])
def test_формулировка_без_готового_итога_не_объявляется_успехом(local_client, monkeypatch, final):
    _phase_replies(local_client, monkeypatch, [
        [_frame(reasoning="synthetic notes", finish_reason="length")], final,
    ])
    with pytest.raises(models._EmptyModelAnswerError):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert len(local_client.calls) == 2


def test_скопированный_внутренний_черновик_не_выдаётся_в_ответе(local_client, monkeypatch):
    notes = "synthetic-private-reasoning-never-display-" * 4
    _phase_replies(local_client, monkeypatch, [
        [_frame(reasoning=notes, finish_reason="length")], [_frame(content=notes, finish_reason="stop")],
    ])
    with pytest.raises(models._EmptyModelAnswerError, match="черновик"):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)


def test_незаконченный_tool_не_исполняется_до_завершённого_вызова_фазы_б(local_client, monkeypatch):
    import web_tools
    effects = []
    monkeypatch.setattr(web_tools, "all_tool_definitions", lambda: [{"type": "function", "function": {"name": "task_add"}}])
    monkeypatch.setattr(web_tools, "run_agent_tool", lambda name, args: effects.append((name, args)) or "pending")
    _phase_replies(local_client, monkeypatch, [
        [_frame(reasoning="synthetic draft"), _frame(tool_name="task_add", arguments='{"text":"unfinished', finish_reason="length")],
        [_frame(tool_name="task_add", arguments='{"text":"complete synthetic task"}', finish_reason="tool_calls")],
        [_frame(content="готово", finish_reason="stop")],
    ])
    assert models.query_agent("local", "qwen", "role", "task", web_search=True, reasoning=True) == "готово"
    assert effects == [("task_add", {"text": "complete synthetic task"})]
    assert [x["reasoning_effort"] for x in local_client.calls] == ["medium", "none", "medium"]


def test_формулировка_не_перезапускает_ранее_выполненный_изменяющий_tool(local_client, monkeypatch):
    import web_tools
    effects = []
    monkeypatch.setattr(web_tools, "all_tool_definitions", lambda: [{"type": "function", "function": {"name": "task_add"}}])
    monkeypatch.setattr(web_tools, "run_agent_tool", lambda name, args: effects.append((name, args)) or "pending")
    _phase_replies(local_client, monkeypatch, [
        [_frame(tool_name="task_add", arguments='{"text":"one synthetic task"}', finish_reason="tool_calls")],
        [_frame(reasoning="synthetic notes", finish_reason="length")],
        [_frame(content="готово", finish_reason="stop")],
    ])
    assert models.query_agent("local", "qwen", "role", "task", web_search=True, reasoning=True) == "готово"
    assert effects == [("task_add", {"text": "one synthetic task"})]
    assert len(local_client.calls) == 3
    assert sum(x["role"] == "tool" for x in local_client.calls[2]["messages"]) == 1
    assert local_client.calls[2]["messages"][:4] == local_client.calls[1]["messages"]


def test_без_поддержки_формулировки_нет_скрытой_подмены_модели(local_client, monkeypatch):
    local_client.metadata["models"][0]["capabilities"]["reasoning"]["allowed_options"] = ["on"]
    _phase_replies(local_client, monkeypatch, [[_frame(reasoning="synthetic notes", finish_reason="length")]])
    with pytest.raises(models.UnsupportedReasoningError):
        models.query_agent("local", "qwen", "role", "task", reasoning=True)
    assert len(local_client.calls) == 1


@pytest.fixture
def embedded(monkeypatch):
    calls, active = [], []

    class Tokenizer:
        chat_template = "{{ enable_thinking }}"

        def apply_chat_template(self, messages, **kwargs):
            calls.append(kwargs)
            return "synthetic prompt"

    tokenizer = Tokenizer()
    mlx = ModuleType("mlx_lm")
    mlx.generate = lambda _model, _tokenizer, **kwargs: "<think>черновик</think>готово"
    monkeypatch.setitem(sys.modules, "mlx_lm", mlx)
    monkeypatch.setattr(embedded_model, "ENABLED", True)
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(embedded_model, "_load", lambda: (object(), tokenizer))
    monkeypatch.setattr(embedded_model, "_begin_request", lambda: active.append("begin"))
    monkeypatch.setattr(embedded_model, "_end_request", lambda: active.append("end"))
    monkeypatch.setattr(embedded_model, "_clear_mlx_cache", lambda: None)
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setattr(models, "get_local_client", lambda: pytest.fail("unexpected backend switch"))
    return SimpleNamespace(tokenizer=tokenizer, calls=calls, active=active, mlx=mlx)


@pytest.mark.parametrize("setting", [False])
def test_встроенный_движок_получает_режим_одного_запроса(embedded, setting):
    assert models.query_agent("local", "test", "role", "task", reasoning=setting) == "готово"
    assert embedded.calls[0]["enable_thinking"] is setting
    assert embedded.active == ["begin", "end"]


def test_встроенный_on_не_обещает_неподдерживаемый_ограниченный_протокол(embedded):
    with pytest.raises(models.UnsupportedReasoningError, match="встроенный движок"):
        models.query_agent("local", "test", "role", "task", reasoning=True)
    assert embedded.calls == [] and embedded.active == []


def test_встроенный_шаблон_без_переключателя_не_даёт_ложный_статус(embedded):
    embedded.tokenizer.chat_template = "no reasoning control"
    with pytest.raises(models.UnsupportedReasoningError):
        models.query_agent("local", "test", "role", "task", reasoning=False)
    assert embedded.calls == []
    assert embedded.active == ["begin", "end"]


def test_старый_встроенный_шаблон_сохраняет_неявный_fallback(embedded, monkeypatch):
    calls = []

    def template(_messages, **kwargs):
        calls.append(kwargs)
        if "enable_thinking" in kwargs:
            raise TypeError("unsupported kwarg")
        return "synthetic prompt"

    monkeypatch.setattr(embedded.tokenizer, "apply_chat_template", template)
    assert models.query_agent("local", "test", "role", "task") == "готово"
    assert len(calls) == 2
    with pytest.raises(models.UnsupportedReasoningError):
        models.query_agent("local", "test", "role", "task", reasoning=False)
    assert len(calls) == 3


def test_инструмент_из_скрытого_рассуждения_не_исполняется(embedded, monkeypatch):
    import web_tools
    monkeypatch.setattr(web_tools, "all_tool_definitions", lambda: [])
    monkeypatch.setattr(web_tools, "run_agent_tool", lambda *a, **k: pytest.fail("reasoning JSON executed"))
    monkeypatch.setattr(embedded.mlx, "generate", lambda *a, **k: (
        '<think>{"tool_calls":[{"name":"task_add","arguments":{"text":"synthetic"}}]}</think>'
        '{"final":"готово"}'
    ))
    assert models.query_agent("local", "test", "role", "task", web_search=True, reasoning=False) == "готово"
