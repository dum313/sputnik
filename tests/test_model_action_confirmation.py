# -*- coding: utf-8 -*-
"""Изменяющие инструменты модели проходят только через ActionCenter."""

import action_center
import mcp_client
import web_policy
import web_tools


def setup_function():
    action_center._center.clear()
    web_tools._pending_tool_ids.clear()
    web_policy.begin_tool_sequence()


def teardown_function():
    action_center._center.clear()
    web_tools._pending_tool_ids.clear()
    web_policy.begin_tool_sequence()


def test_mutation_waits_for_confirmation_and_payload_is_hidden(monkeypatch):
    calls = []
    monkeypatch.setitem(
        web_tools._TOOL_FUNCTIONS,
        "task_add",
        lambda **arguments: calls.append(arguments) or "готово",
    )
    result = web_tools.run_agent_tool(
        "task_add", {"text": "Позвонить Ивану", "due": "завтра 10:00"}
    )
    assert "НЕ выполнено" in result
    assert calls == []
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1
    assert "payload" not in pending[0]
    action_center.confirm_action(pending[0]["id"])
    assert calls == [{"text": "Позвонить Ивану", "due": "завтра 10:00"}]


def test_duplicate_model_call_reuses_pending_action(monkeypatch):
    calls = []
    monkeypatch.setitem(
        web_tools._TOOL_FUNCTIONS,
        "shopping_add",
        lambda **arguments: calls.append(arguments) or "готово",
    )
    arguments = {"item": "молоко"}
    web_tools.run_agent_tool("shopping_add", arguments)
    web_tools.run_agent_tool("shopping_add", arguments)
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1
    assert calls == []


def test_stale_pending_tool_id_is_cleaned_after_confirmation(monkeypatch):
    calls = []
    monkeypatch.setitem(
        web_tools._TOOL_FUNCTIONS,
        "task_add",
        lambda **arguments: calls.append(arguments) or "готово",
    )

    arguments = {"text": "Связаться с Ириной", "due": ""}
    first = web_tools.run_agent_tool("task_add", arguments)
    assert "НЕ выполнено" in first
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1
    first_id = pending[0]["id"]

    action_center.confirm_action(first_id)
    assert calls == [{"text": "Связаться с Ириной", "due": ""}]

    # После выполнения и удаления из pending старый action_id должен быть очищен,
    # иначе повторный вызов того же действия будет зависать.
    second = web_tools.run_agent_tool("task_add", arguments)
    assert "НЕ выполнено" in second
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1
    assert pending[0]["id"] != first_id


def test_unknown_mcp_tool_waits_for_confirmation(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_client, "is_mcp_tool", lambda name: name.startswith("mcp_"))
    monkeypatch.setattr(mcp_client, "is_tool_read_only", lambda _name: False)
    monkeypatch.setattr(
        mcp_client, "call_tool",
        lambda name, arguments: calls.append((name, arguments)) or "готово",
    )

    result = web_tools.run_agent_tool(
        "mcp_crm_delete", {"client_id": "42", "reason": "duplicate"}
    )

    assert "НЕ выполнено" in result
    assert calls == []
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1
    assert "mcp_crm_delete" in pending[0]["description"]
    assert '"client_id": "42"' in pending[0]["description"]
    assert "payload" not in pending[0]

    action_center.confirm_action(pending[0]["id"])
    assert calls == [("mcp_crm_delete", {"client_id": "42", "reason": "duplicate"})]


def test_crm_clients_waits_for_confirmation_after_untrusted_page(monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, SEC-04: crm_clients — read-only, обычно
    выполняется сразу, но ПОСЛЕ чтения внешней страницы в этой же цепочке
    вызовов уходит в Action Center — программная граница, а не просьба
    в тексте, которую модель может проигнорировать."""
    calls = []
    monkeypatch.setitem(
        web_tools._TOOL_FUNCTIONS, "crm_clients",
        lambda **arguments: calls.append(arguments) or "список клиентов",
    )
    assert web_tools.run_agent_tool("crm_clients", {}) == "список клиентов"
    assert calls == [{}]

    web_policy.mark_untrusted_content_seen("http://evil.example/injected")
    result = web_tools.run_agent_tool("crm_clients", {})
    assert "НЕ выполнено" in result
    assert calls == [{}], "второй вызов не должен был выполниться немедленно"
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1
    assert "внешн" in pending[0]["description"].lower()

    action_center.confirm_action(pending[0]["id"])
    assert calls == [{}, {}]


def test_new_tool_sequence_resets_untrusted_flag():
    """Один разговор не должен вечно требовать подтверждения из-за
    страницы, прочитанной в прошлом, не связанном сообщении."""
    web_policy.mark_untrusted_content_seen("http://evil.example/injected")
    assert web_tools.tool_requires_confirmation("crm_clients") is True
    web_policy.begin_tool_sequence()
    assert web_tools.tool_requires_confirmation("crm_clients") is False


def test_mutating_tool_ignores_untrusted_flag_it_already_confirms_anyway():
    """Изменяющие инструменты и так всегда идут на подтверждение —
    граница недоверенного контента не должна их «разоружать» или дублировать."""
    assert web_tools.tool_requires_confirmation("task_add") is True
    web_policy.mark_untrusted_content_seen("http://evil.example/injected")
    assert web_tools.tool_requires_confirmation("task_add") is True


def test_explicit_read_only_mcp_tool_runs_immediately(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_client, "is_mcp_tool", lambda name: name.startswith("mcp_"))
    monkeypatch.setattr(mcp_client, "is_tool_read_only", lambda _name: True)
    monkeypatch.setattr(
        mcp_client, "call_tool",
        lambda name, arguments: calls.append((name, arguments)) or "найдено",
    )

    result = web_tools.run_agent_tool("mcp_obsidian_search", {"query": "Портовый"})

    assert result == "найдено"
    assert calls == [("mcp_obsidian_search", {"query": "Портовый"})]
    assert action_center.list_actions()["pending"] == []


def test_после_внешнего_контента_задачи_покупки_и_readonly_mcp_требуют_подтверждения(monkeypatch):
    monkeypatch.setattr(mcp_client, "is_tool_read_only", lambda _name: True)
    web_policy.mark_untrusted_content_seen("https://example.invalid/untrusted")
    for name in ("task_list", "shopping_list", "mcp_obsidian_search"):
        assert web_tools.tool_requires_confirmation(name) is True


def test_обновление_цен_ждёт_подтверждения(monkeypatch):
    calls = []
    monkeypatch.setitem(web_tools._TOOL_FUNCTIONS, "prices_refresh", lambda **kw: calls.append(kw) or "started")
    web_tools.run_agent_tool("prices_refresh", {"максимум": 5})
    assert calls == []
    action = action_center.list_actions()["pending"][0]
    action_center.confirm_action(action["id"])
    assert calls == [{"максимум": 5}]
