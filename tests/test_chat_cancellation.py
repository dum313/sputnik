"""Ранняя отмена: запуск зарегистрирован до очереди и подготовки контекста."""

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

import agent_team
import app as server
import progress


@pytest.fixture
def chat_spies(monkeypatch):
    progress._reset_for_tests()
    calls = {"history_reads": 0, "queries": [], "saved": [], "context_reads": 0}

    def history():
        calls["history_reads"] += 1
        return []

    def context():
        calls["context_reads"] += 1
        return ""

    monkeypatch.setattr(server, "_load_chat", history)
    monkeypatch.setattr(server, "_save_chat", lambda rows: calls["saved"].append(list(rows)))
    monkeypatch.setattr(server.utils, "system_fact_answer", lambda *a, **kw: None)
    monkeypatch.setattr(server.utils, "load_user_context", context)
    monkeypatch.setattr(server.diary, "get_personal_memory", lambda: "")
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: calls["queries"].append(kw) or "Итог")
    import сжатие
    import tool_hints
    monkeypatch.setattr(сжатие, "контекст", lambda history: "")
    monkeypatch.setattr(tool_hints, "hint_for", lambda message: "")
    yield calls
    progress._reset_for_tests()


def _post_chat(run_id):
    # Каждый поток использует собственный Flask-клиент и request context.
    return server.app.test_client().post("/api/chat", json={
        "message": "Синтетическая задача", "team": {}, "run_id": run_id,
    })


def test_остановка_во_время_сжатия_истории_принята_до_модели(chat_spies, monkeypatch):
    import сжатие
    entered = threading.Event()
    release = threading.Event()
    run_id = "synthetic-cancel-compression"

    def blocked_context(history):
        entered.set()
        assert release.wait(5)
        return "Синтетический контекст"

    monkeypatch.setattr(сжатие, "контекст", blocked_context)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_post_chat, run_id)
        try:
            assert entered.wait(3)
            status = progress.snapshot(run_id, include_history=False)
            assert status["run_id"] == run_id and status["running"]
            cancelled = server.app.test_client().post(f"/api/progress/{run_id}/cancel")
            assert cancelled.status_code == 200
            assert cancelled.get_json()["cancel_requested"] is True
        finally:
            release.set()
        response = pending.result(timeout=5)

    assert response.status_code == 409 and response.get_json()["cancelled"] is True
    assert chat_spies["queries"] == [] and chat_spies["saved"] == []
    assert chat_spies["context_reads"] == 0
    assert progress.snapshot(run_id)["phase"] == "cancelled"


def test_остановка_в_очереди_не_читает_историю_после_освобождения_блокировки(chat_spies, monkeypatch):
    registered = threading.Event()
    run_id = "synthetic-cancel-queued"
    original_start = progress.start

    def start(*args, **kwargs):
        result = original_start(*args, **kwargs)
        registered.set()
        return result

    monkeypatch.setattr(progress, "start", start)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with server._chat_lock:
            pending = pool.submit(_post_chat, run_id)
            assert registered.wait(3)
            assert progress.snapshot(run_id)["phase"] == "queued"
            cancelled = server.app.test_client().post(f"/api/progress/{run_id}/cancel")
            assert cancelled.status_code == 200
            assert chat_spies["history_reads"] == 0
            assert chat_spies["queries"] == [] and chat_spies["saved"] == []
        response = pending.result(timeout=5)

    assert response.status_code == 409 and response.get_json()["cancelled"] is True
    assert chat_spies["history_reads"] == 0
    assert chat_spies["queries"] == [] and chat_spies["saved"] == []
    assert progress.snapshot(run_id)["phase"] == "cancelled"


def test_исключение_отмены_при_сжатии_не_превращается_в_fallback(chat_spies, monkeypatch):
    import сжатие

    def cancelled_context(history):
        raise progress.RunCancelled("Синтетическая отмена")

    monkeypatch.setattr(сжатие, "контекст", cancelled_context)
    response = _post_chat("synthetic-cancel-context-exception")

    assert response.status_code == 409 and response.get_json()["cancelled"] is True
    assert chat_spies["queries"] == [] and chat_spies["saved"] == []
    assert progress.snapshot("synthetic-cancel-context-exception")["phase"] == "cancelled"


def test_системный_факт_завершает_зарегистрированный_запуск_без_модели(chat_spies, monkeypatch):
    monkeypatch.setattr(server.utils, "system_fact_answer", lambda *a, **kw: "Системный факт")
    response = _post_chat("synthetic-direct-fact")

    assert response.status_code == 200 and response.get_json()["answer"] == "Системный факт"
    assert response.get_json()["run_id"] == "synthetic-direct-fact"
    assert chat_spies["queries"] == [] and len(chat_spies["saved"]) == 1
    status = progress.snapshot("synthetic-direct-fact")
    assert status["phase"] == "completed" and status["running"] is False


def test_невалидные_настройки_отклоняются_до_регистрации_и_истории(chat_spies, monkeypatch):
    monkeypatch.setattr(progress, "start", lambda *a, **kw: pytest.fail("progress created before validation"))
    response = server.app.test_client().post("/api/chat", json={
        "message": "Синтетическая задача", "team": {"reasoning": {"analyst": "true"}},
    })

    assert response.status_code == 400
    assert chat_spies["history_reads"] == 0 and chat_spies["queries"] == [] and chat_spies["saved"] == []


def test_ошибка_подготовки_завершает_запуск_без_секретов_и_истории(chat_spies, monkeypatch):
    def failed_context():
        raise RuntimeError("synthetic-secret-not-for-ui")

    monkeypatch.setattr(server.utils, "load_user_context", failed_context)
    response = _post_chat("synthetic-context-error")

    assert response.status_code == 500 and chat_spies["saved"] == [] and chat_spies["queries"] == []
    assert "synthetic-secret" not in response.get_data(as_text=True)
    status = progress.snapshot("synthetic-context-error")
    assert status["phase"] == "error" and status["running"] is False
    assert "synthetic-secret" not in str(status)
