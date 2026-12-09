# -*- coding: utf-8 -*-
"""Команда чата: передача результата, настройки ролей и отсутствие повторов."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

import agent_team
import config
import progress


@pytest.fixture(autouse=True)
def локальный_режим(monkeypatch):
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setattr(config, "MODEL_LOCAL", "synthetic-local-model")
    progress._reset_for_tests()
    yield
    progress._reset_for_tests()


def test_команда_передаёт_данные_между_тремя_локальными_ролями(monkeypatch):
    calls = []
    outputs = ["Черновик: 2+2=4", "Проверка: расчёт верен", "4"]

    def query(**kwargs):
        calls.append(kwargs)
        return outputs[len(calls) - 1]

    monkeypatch.setattr(agent_team.models, "query_agent", query)
    run_id = progress.start("Сколько будет 2+2?")
    result = agent_team.invoke_team_chat("Сколько будет 2+2?", "Роль владельца")

    assert result["answer"] == "4"
    assert result["provider"] == "local"
    assert [call["provider"] for call in calls] == ["local"] * 3
    assert [call["model"] for call in calls] == ["synthetic-local-model"] * 3
    assert [call["reasoning"] for call in calls] == [False, True, False]
    assert [call["web_search"] for call in calls] == [True, False, False]
    assert [call["mode"] for call in calls] == ["PERSONAL", None, "PERSONAL"]
    assert calls[0]["task"] == "Сколько будет 2+2?"
    assert outputs[0] in calls[1]["task"]
    assert outputs[0] in calls[2]["task"] and outputs[1] in calls[2]["task"]
    assert "Сколько будет 2+2?" in calls[1]["task"] and "Сколько будет 2+2?" in calls[2]["task"]
    assert [step["id"] for step in result["steps"]] == ["assistant", "analyst", "editor"]
    assert all(step["status"] == "success" for step in result["steps"])
    assert all("output" not in step for step in result["steps"])
    events = progress.snapshot(run_id)["events"]
    assert [event["text"] for event in events if event["kind"] == "agent"] == [
        "Исполнитель завершил работу", "Аналитик завершил работу", "Редактор завершил работу",
    ]


def test_размышления_каждой_роли_можно_менять_независимо(monkeypatch):
    calls = []
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: calls.append(kw) or "Готово")
    reasoning = {"assistant": True, "analyst": False, "editor": True}

    result = agent_team.invoke_team_chat("Тестовый запрос", "Тестовая роль", reasoning=reasoning)

    assert [call["reasoning"] for call in calls] == [True, False, True]
    assert {step["id"]: step["reasoning"] for step in result["steps"]} == reasoning
    assert agent_team.default_settings()["reasoning"] == {"assistant": False, "analyst": True, "editor": False}


def test_настройки_строго_валидируются_и_не_делят_вложенный_словарь():
    settings = agent_team.validate_settings({"enabled": False, "reasoning": {"editor": True}})
    assert settings == {"enabled": False, "reasoning": {"assistant": False, "analyst": True, "editor": True}}
    settings["reasoning"]["assistant"] = True
    assert agent_team.default_settings()["reasoning"]["assistant"] is False


@pytest.mark.parametrize("settings", [
    [], "true", {"enabled": 1}, {"enabled": "true"}, {"provider": "openai"},
    {"reasoning": False}, {"reasoning": {"assistant": 1}},
    {"reasoning": {"analyst": "false"}}, {"reasoning": {"untrusted": True}},
])
def test_неизвестные_поля_и_неявные_bool_отклоняются(settings):
    with pytest.raises(ValueError):
        agent_team.validate_settings(settings)


def test_ошибочные_настройки_не_доходят_до_модели(monkeypatch):
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: pytest.fail("model called"))
    with pytest.raises(ValueError):
        agent_team.invoke_team_chat("Запрос", "Роль", reasoning={"provider": "openai"})


def test_команда_не_переключается_в_платное_облако(monkeypatch):
    monkeypatch.setattr(config, "MODE", "cloud")
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: pytest.fail("model called"))
    with pytest.raises(PermissionError, match="только с локальной моделью"):
        agent_team.invoke_team_chat("Запрос", "Роль")


@pytest.mark.parametrize("failure_index", [0, 1, 2])
def test_сбой_стадии_не_повторяет_исполнителя_и_не_выдаёт_черновик(monkeypatch, failure_index):
    calls = []

    def query(**kwargs):
        calls.append(kwargs)
        if len(calls) - 1 == failure_index:
            raise RuntimeError("synthetic-secret-from-provider-error")
        return "synthetic-private-draft"

    monkeypatch.setattr(agent_team.models, "query_agent", query)
    with pytest.raises(agent_team.TeamRunError) as caught:
        agent_team.invoke_team_chat("Запрос", "Роль")

    error = caught.value
    assert len(calls) == failure_index + 1
    assert sum(call["web_search"] for call in calls) == 1
    assert [step["status"] for step in error.steps] == (
        ["success"] * failure_index + ["error"] + ["skipped"] * (2 - failure_index)
    )
    public_error = json.dumps(error.steps, ensure_ascii=False) + str(error)
    assert "synthetic-secret" not in public_error and "synthetic-private-draft" not in public_error
    assert not hasattr(error, "answer")


def test_пустой_результат_агента_не_считается_успехом(monkeypatch):
    calls = []
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: calls.append(kw) or "  ")
    with pytest.raises(agent_team.TeamRunError) as caught:
        agent_team.invoke_team_chat("Запрос", "Роль")
    assert len(calls) == 1 and caught.value.agent_id == "assistant"


def test_отмена_до_первой_стадии_не_вызывает_модель(monkeypatch):
    run_id = progress.start("Запрос")
    progress.request_cancel(run_id)
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: pytest.fail("model called"))
    with pytest.raises(progress.RunCancelled):
        agent_team.invoke_team_chat("Запрос", "Роль")


def test_отмена_после_действия_исполнителя_не_запускает_аналитика(monkeypatch):
    run_id = progress.start("Запрос")
    calls = []

    def query(**kwargs):
        calls.append(kwargs)
        progress.request_cancel(run_id)
        return "Результат исполнителя"

    monkeypatch.setattr(agent_team.models, "query_agent", query)
    with pytest.raises(progress.RunCancelled):
        agent_team.invoke_team_chat("Запрос", "Роль")
    assert len(calls) == 1


def test_команда_не_пишет_общую_память_и_историю(monkeypatch, tmp_path):
    files = [tmp_path / "chat.json", tmp_path / "memory.json"]
    for path in files:
        path.write_text("synthetic-owner-original", encoding="utf-8")
    monkeypatch.setenv("CHAT_FILE", str(files[0]))
    monkeypatch.setattr(config, "PAMYAT_FILE", str(files[1]))
    monkeypatch.setattr(agent_team.models, "query_agent", lambda **kw: "Готово")

    agent_team.invoke_team_chat("Запрос", "Роль")

    assert all(path.read_text(encoding="utf-8") == "synthetic-owner-original" for path in files)


def test_параллельные_запросы_не_смешивают_черновики_и_настройки(monkeypatch):
    barrier = threading.Barrier(2)

    def query(**kwargs):
        task = kwargs["task"]
        tag = "QUERY_A" if "QUERY_A" in task else "QUERY_B"
        assert not ("QUERY_A" in task and "QUERY_B" in task)
        if kwargs["web_search"]:
            barrier.wait(timeout=3)
            return "draft_" + tag
        if kwargs["mode"] is None:
            assert kwargs["reasoning"] is (tag == "QUERY_A")
            return "review_" + tag
        assert "draft_" + tag in task and "review_" + tag in task
        return "final_" + tag

    monkeypatch.setattr(agent_team.models, "query_agent", query)

    def run(tag):
        return agent_team.invoke_team_chat(tag, "Роль", reasoning={"analyst": tag == "QUERY_A"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ["QUERY_A", "QUERY_B"]))

    assert [result["answer"] for result in results] == ["final_QUERY_A", "final_QUERY_B"]
