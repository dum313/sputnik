# -*- coding: utf-8 -*-
"""Регрессии аудита: отмена, повторы, непрерывность истории и JSON модели."""

import json
from contextvars import Context
from types import SimpleNamespace

import pytest

import agents
import config
import conversations
import db
import models
import progress
import repo_workflow as wf
import сжатие


class _RejectedThinkingParameter(ValueError):
    status_code = 400


@pytest.fixture(autouse=True)
def progress_state():
    progress._reset_for_tests()
    yield
    progress._reset_for_tests()


def _frame(content=None, name=None, arguments="{}"):
    calls = ([SimpleNamespace(index=0, id="call-1", function=SimpleNamespace(
        name=name, arguments=arguments))] if name else [])
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
        content=content, tool_calls=calls, reasoning_content=None))])


def test_lm_studio_не_повторяет_цикл_после_изменяющего_инструмента(monkeypatch):
    import embedded_model
    import web_tools

    requests, effects = [], []

    def create(**kwargs):
        requests.append(kwargs)
        if len(requests) == 1:
            return [_frame(name="task_add", arguments='{"text":"Тестовая задача"}')]
        raise _RejectedThinkingParameter("unsupported chat_template_kwargs")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(models, "get_local_client", lambda: client)
    monkeypatch.setattr(models, "resolve_local_model", lambda _name: "test-model")
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    monkeypatch.setattr(web_tools, "run_agent_tool", lambda name, args: effects.append(name) or "pending")

    with pytest.raises(models._UnsafeToReplayError):
        models._query_local("test-model", "role", "task", web_search=True)
    assert effects == ["task_add"]
    assert len(requests) == 2
    assert models._THINKING_OFF_SUPPORTED is True


def test_совместимость_thinking_повторяет_только_явно_отклонённый_параметр(monkeypatch):
    import embedded_model

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise _RejectedThinkingParameter("unsupported chat_template_kwargs")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ответ"))])

    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(models, "get_local_client", lambda: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(models, "resolve_local_model", lambda _name: "test-model")
    monkeypatch.setattr(models, "_THINKING_OFF_SUPPORTED", True)
    monkeypatch.setattr(config, "LOCAL_DISABLE_THINKING", True)
    assert models._query_local("test-model", "role", "task") == "ответ"
    assert len(calls) == 2
    assert "extra_body" in calls[0] and "extra_body" not in calls[1]


def test_оборванный_поток_не_исполняет_даже_полностью_собранный_tool(monkeypatch):
    import web_tools

    def stream():
        yield _frame(name="task_add", arguments='{"text":"Тест"}')
        raise ConnectionError("test interrupted")

    monkeypatch.setattr(web_tools, "run_agent_tool", lambda *_args: pytest.fail("частичный поток вызвал инструмент"))
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_kw: stream())))
    with pytest.raises(ConnectionError):
        models._chat_with_tools(client, "model", "role", "task")


def test_отмена_закрывает_поток_до_выполнения_инструмента(monkeypatch):
    import web_tools

    run_id = progress.start("тест")
    closed = []

    def stream():
        try:
            progress.request_cancel(run_id)
            yield _frame(name="task_add", arguments='{"text":"Тест"}')
        finally:
            closed.append(True)

    monkeypatch.setattr(web_tools, "run_agent_tool", lambda *_args: pytest.fail("отмена проигнорирована"))
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_kw: stream())))
    with pytest.raises(RuntimeError, match="Запрос остановлен"):
        models._chat_with_tools(client, "model", "role", "task")
    assert closed == [True]


def test_отмена_до_второго_tool_останавливает_цепочку(monkeypatch):
    import embedded_model
    import web_tools

    run_id = progress.start("тест")
    effects = []
    monkeypatch.setattr(embedded_model, "chat", lambda *_args, **_kw: json.dumps({
        "tool_calls": [{"name": "task_add", "arguments": {"text": "А"}},
                       {"name": "task_add", "arguments": {"text": "Б"}}]}))

    def run_tool(name, _arguments):
        effects.append(name)
        progress.request_cancel(run_id)
        return "pending"

    monkeypatch.setattr(web_tools, "run_agent_tool", run_tool)
    with pytest.raises(RuntimeError, match="Запрос остановлен"):
        models._embedded_chat_with_tools("role", "task")
    assert effects == ["task_add"]


def test_фоновая_задача_не_наследует_отмену_последнего_запроса():
    run_id = progress.start("отменённый")
    progress.request_cancel(run_id)
    Context().run(progress.raise_if_cancelled)


def test_инструменты_относятся_к_своему_контексту_при_параллельных_запусках():
    first_context, second_context = Context(), Context()
    first = first_context.run(progress.start, "первый")
    second = second_context.run(progress.start, "второй")
    first_context.run(progress.emit_tool, "task_list", {})
    assert progress.tools_used(first) == ["task_list"]
    assert progress.tools_used(second) == []


def test_отменённая_оркестрация_не_сохраняет_ответ_и_не_запускает_критика(monkeypatch):
    run_id = progress.start("тест")
    queried, saved = [], []
    available = [{"id": "assistant", "label": "Тест", "provider": "local", "model": "stub", "role": "role"},
                 {"id": "critic", "label": "Критик", "provider": "local", "model": "stub", "role": "role"}]
    monkeypatch.setattr(agents, "get_active_agents", lambda: available)
    monkeypatch.setattr(agents, "filter_available_agents", lambda items: items)
    monkeypatch.setattr(agents.skills_module, "find_skill_for_task", lambda _task: None)
    monkeypatch.setattr(agents.memory, "clear_memory", lambda: None)
    monkeypatch.setattr(agents.memory, "get_dialog_as_text", lambda: "")
    monkeypatch.setattr(agents.memory, "get_memory_as_text", lambda: "")
    monkeypatch.setattr(agents.memory, "append_to_memory", lambda *_args: saved.append(True))

    def query(**_kwargs):
        queried.append(True)
        progress.request_cancel(run_id)
        return "не сохранять"

    monkeypatch.setattr(models, "query_agent", query)
    with pytest.raises(RuntimeError, match="Запрос остановлен"):
        agents.orchestrate_command("обезличенный тест")
    assert queried == [True]
    assert saved == []


def _turns(count, offset=0):
    return [{"role": "user" if i % 2 else "assistant", "text": f"сообщение {offset+i}"}
            for i in range(count)]


def test_штатное_сжатие_вызывает_реальный_контракт_query_agent(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(сжатие, "ПАМЯТЬ_ФАЙЛ", str(tmp_path / "summary.json"))
    monkeypatch.setattr(models, "query_agent", lambda **kwargs: calls.append(kwargs) or "точная справка")
    assert "точная справка" in сжатие.контекст(_turns(30))
    assert len(calls) == 1
    assert {"provider", "model", "role", "task"}.issubset(calls[0])


def test_девять_реплик_до_первой_справки_не_выпадают(tmp_path, monkeypatch):
    monkeypatch.setattr(сжатие, "ПАМЯТЬ_ФАЙЛ", str(tmp_path / "summary.json"))
    history = _turns(17)
    context = сжатие.контекст(history, спросить=lambda _prompt: pytest.fail("ещё рано сжимать"))
    for item in history:
        assert item["text"] in context


def test_скользящая_история_сохраняет_старую_справку_и_пересчитывает_новое(tmp_path, monkeypatch):
    monkeypatch.setattr(сжатие, "ПАМЯТЬ_ФАЙЛ", str(tmp_path / "summary.json"))
    calls = []

    def summarize(prompt):
        calls.append(prompt)
        return "старая договорённость" if len(calls) == 1 else "старая договорённость и новые факты"

    сжатие.контекст(_turns(200), спросить=summarize)
    shifted = _turns(200, offset=2)
    result = сжатие.контекст(shifted, спросить=summarize)
    assert len(calls) == 1
    assert "сообщение 192" in result and "сообщение 201" in result
    result = сжатие.контекст(_turns(200, offset=10), спросить=summarize)
    assert len(calls) == 2
    assert "старая договорённость" in calls[1]
    assert "сообщение 192" in calls[1] and "сообщение 201" in calls[1]
    assert "старая договорённость и новые факты" in result


def test_старый_кэш_без_якоря_обновляется_после_предела_200(tmp_path, monkeypatch):
    monkeypatch.setattr(сжатие, "ПАМЯТЬ_ФАЙЛ", str(tmp_path / "summary.json"))
    сжатие.сохранить("старая договорённость", покрыто=192)
    calls = []
    сжатие.контекст(_turns(200, offset=12), спросить=lambda prompt: calls.append(prompt) or "новая справка")
    assert len(calls) == 1
    assert "сообщение 203" in calls[0] and "старая договорённость" in calls[0]
    assert сжатие.загрузить()["якорь"]


@pytest.mark.parametrize("field,value", [
    ("договорённости", None), ("договорённости", "текст"),
    ("договорённости", [42]), ("клиент", 42), ("следующий_шаг", []), ("срок", None),
])
def test_неверная_схема_разговора_проваливает_шаг_с_возможностью_повтора(
    tmp_path, monkeypatch, field, value,
):
    monkeypatch.setattr(conversations, "CONVERSATIONS_DIR", str(tmp_path / "conversations"))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    try:
        conversations.ensure_dirs()
        source = tmp_path / "conversations" / "source.txt"
        source.write_text("Обезличенный разговор", encoding="utf-8")
        answer = {"клиент": "Тест", "суть": "обсуждение", "договорённости": [],
                  "следующий_шаг": "", "срок": "", field: value}
        monkeypatch.setattr(models, "query_agent", lambda **_kw: json.dumps(answer, ensure_ascii=False))
        result = conversations.process_conversation(str(source))
        assert result["ok"] is False and result["pending"] is True
        assert result["classification"] == "INVALID_JSON"
        run = db.get_connection().execute("SELECT id FROM workflow_runs").fetchone()
        step = wf.get_step(run["id"], "analyze")
        assert step["state"] == "FAILED" and step["attempts"] == 1
        assert db.get_connection().execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert not list((tmp_path / "conversations" / "расшифровки").glob("*.md"))
    finally:
        db.reset_connection()


@pytest.mark.parametrize("answer", ["не JSON", "[{", '[{"text":42}]', '[{"text":"Дело","due":[]}]'])
def test_сломанный_ответ_извлечения_задач_не_означает_что_дел_нет(monkeypatch, answer):
    import diary
    monkeypatch.setattr(models, "query_agent", lambda **_kw: answer)
    with pytest.raises(ValueError):
        diary.extract_tasks("Обезличенная запись")


@pytest.mark.parametrize("answer", ["не JSON", "[[", '[["Тест","связь"]]', '[["Тест","связь",null]]'])
def test_сломанный_ответ_графа_не_означает_что_фактов_нет(monkeypatch, answer):
    import knowledge_graph
    monkeypatch.setattr(models, "query_agent", lambda **_kw: answer)
    with pytest.raises(ValueError):
        knowledge_graph.extract_triples("Обезличенная запись")


def test_явные_пустые_ответы_модели_допустимы(monkeypatch):
    import diary
    import knowledge_graph
    monkeypatch.setattr(models, "query_agent", lambda **_kw: "[]")
    assert diary.extract_tasks("Нет дел") == []
    assert knowledge_graph.extract_triples("Нет фактов") == []
    monkeypatch.setattr(models, "query_agent", lambda **_kw: "НЕТ ВАЖНОГО.")
    assert diary.extract_memory("Нет важного") == []
    monkeypatch.setattr(models, "query_agent", lambda **_kw: "  ")
    with pytest.raises(ValueError):
        diary.extract_memory("Обезличенная запись")


def test_повтор_после_невалидного_анализа_дневника_восстанавливает_задачу_один_раз(tmp_path, monkeypatch):
    import diary
    import tasks_planner

    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(tmp_path / "notes"))
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(tmp_path / "knowledge/memory.md"))
    db.reset_connection()
    transcribed, task_calls = [], []
    monkeypatch.setattr(diary, "transcribe", lambda _path: transcribed.append(True) or "Нужно выполнить тестовое дело")

    def query(**kwargs):
        if kwargs["role"] == diary.MEMORY_EXTRACTION_ROLE:
            return "НЕТ ВАЖНОГО"
        if kwargs["role"] == diary.TASK_EXTRACTION_ROLE:
            task_calls.append(True)
            return "испорченный ответ" if len(task_calls) == 1 else '[{"text":"Тестовое дело","due":""}]'
        return "[]"

    monkeypatch.setattr(models, "query_agent", query)
    source = tmp_path / "recording.m4a"
    source.write_bytes(b"synthetic-recording")
    try:
        diary.process_recording(str(source))
        run = wf.find_run("diary", diary._file_hash(str(source)))
        assert run["state"] != "COMMITTED"
        assert wf.get_step(run["id"], "tasks")["state"] == "FAILED"
        assert tasks_planner.list_tasks() == []
        diary.process_recording(str(source))
        assert wf.get_run(run["id"])["state"] == "COMMITTED"
        assert [task["text"] for task in tasks_planner.list_tasks()] == ["Тестовое дело"]
        assert len(transcribed) == 1
        assert diary.process_recording(str(source))["skip_reason"] == "duplicate_content"
        assert len(tasks_planner.list_tasks()) == 1
    finally:
        db.reset_connection()


def test_повтор_разговора_под_другим_именем_после_сбоя_не_дублирует_память(tmp_path, monkeypatch):
    import diary

    monkeypatch.setattr(conversations, "CONVERSATIONS_DIR", str(tmp_path / "conversations"))
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(tmp_path / "knowledge/memory.md"))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    answer = {"клиент": "Тест", "суть": "Обезличенная запись",
              "договорённости": ["Уникальная тестовая договорённость"],
              "следующий_шаг": "", "срок": ""}
    monkeypatch.setattr(models, "query_agent", lambda **_kw: json.dumps(answer, ensure_ascii=False))
    original_complete = wf.complete_step
    failures = []

    def fail_after_memory(run_id, step_name, **kwargs):
        if step_name == "graph_memory" and not failures:
            failures.append(True)
            raise RuntimeError("synthetic commit failure after memory append")
        return original_complete(run_id, step_name, **kwargs)

    monkeypatch.setattr(wf, "complete_step", fail_after_memory)
    try:
        conversations.ensure_dirs()
        first = tmp_path / "conversations" / "first.txt"
        second = tmp_path / "conversations" / "second.txt"
        first.write_text("Один обезличенный разговор", encoding="utf-8")
        result = conversations.process_conversation(str(first))
        assert result["ok"] is False and result["pending"] is True
        second.write_text("Один обезличенный разговор", encoding="utf-8")
        result = conversations.process_conversation(str(second))
        assert result["ok"] is True
        assert diary.get_personal_memory().count("Уникальная тестовая договорённость") == 1
    finally:
        db.reset_connection()
