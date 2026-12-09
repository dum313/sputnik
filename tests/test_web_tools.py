# -*- coding: utf-8 -*-
"""Tests for agent tools (web_tools, bitrix) и tool-calling цикла."""

import json
import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock

import config
import web_tools
import bitrix
import models


class TestHtmlToText:
    def test_strips_tags_and_scripts(self):
        html = "<html><script>var x=1;</script><body><h1>ЖК Эко</h1><p>Цена 6 млн</p></body></html>"
        text = web_tools._html_to_text(html)
        assert "ЖК Эко" in text
        assert "Цена 6 млн" in text
        assert "var x" not in text


class TestWebSearchFallback:
    def test_bing_fallback_used_when_ddgs_fails(self, monkeypatch):
        monkeypatch.setattr(web_tools, "_bing_fallback", lambda q, n=5: [
            {"title": "ЖК Эко", "href": "https://x.ru", "body": "новостройка"}])
        # ddgs в песочнице недоступен/падает — должен сработать fallback
        result = web_tools.web_search("жк эко красноярск")
        assert "ЖК Эко" in result and "https://x.ru" in result

    def test_all_backends_fail_soft_message(self, monkeypatch):
        def boom(q, n=5):
            raise ConnectionError("нет сети")
        monkeypatch.setattr(web_tools, "_bing_fallback", boom)
        result = web_tools.web_search("тест")
        assert "недоступен" in result
        assert "developers_info" in result  # подсказка модели, куда идти вместо веба


class TestFetchPageAndBrowserPagePolicy:
    """АУДИТ-КОДА-2026-08-21.md, SEC-04: адрес отклоняется ДО любого
    реального сетевого запроса/запуска Playwright — эти тесты не должны
    требовать ни живой сети, ни установленного playwright."""

    def test_fetch_page_отклоняет_приватный_адрес_без_сети(self):
        ответ = web_tools.fetch_page("http://127.0.0.1:5050/api/clients")
        assert "Страница не открыта" in ответ

    def test_fetch_page_помечает_untrusted_и_добавляет_предупреждение(self, monkeypatch):
        import web_policy

        class _Успешная:
            def get(self, *_a, **_k):
                raise AssertionError("не должно быть вызвано напрямую")

        monkeypatch.setattr(web_tools, "сетевая_сессия", lambda: _Успешная())
        monkeypatch.setattr(web_policy, "fetch", lambda session, url: {
            "text": "<html><body>ЖК Эко, цена от 5 млн</body></html>",
            "final_url": url, "content_type": "text/html",
            "trust": web_policy.TRUST_UNTRUSTED_EXTERNAL_CONTENT,
        })
        web_policy.begin_tool_sequence()
        ответ = web_tools.fetch_page("https://arban.ru/portovyy")
        assert "ЖК Эко" in ответ
        assert "ВНЕШНЕЙ страницы" in ответ
        assert web_policy.untrusted_content_seen() is True

    def test_browser_page_отклоняет_приватный_адрес_без_playwright(self):
        """Не должно падать ImportError, даже если playwright не установлен —
        адрес отсеивается раньше, чем модуль вообще импортируется."""
        ответ = web_tools.browser_page("http://169.254.169.254/latest/meta-data/")
        assert "Страница не открыта" in ответ


class TestRunTool:
    def test_unknown_tool(self):
        assert "Неизвестный инструмент" in web_tools.run_tool("nope", {})

    def test_bad_arguments(self):
        result = web_tools.run_tool("fetch_page", {"wrong_arg": 1})
        assert "Неверные аргументы" in result

    def test_tool_exception_is_caught(self, monkeypatch):
        def boom(**kw):
            raise RuntimeError("сеть упала")
        monkeypatch.setitem(web_tools._TOOL_FUNCTIONS, "web_search", boom)
        result = web_tools.run_tool("web_search", {"query": "x"})
        assert "Ошибка инструмента" in result


class TestCrmClients:
    def test_local_fallback_when_bitrix_not_configured(self, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "")
        # web_tools ищет klienty.json рядом с собой — подменять не будем,
        # просто проверим, что не падает и отвечает текстом
        result = web_tools.crm_clients()
        assert isinstance(result, str) and result

    def test_bitrix_used_when_configured(self, monkeypatch):
        monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "https://x.bitrix24.ru/rest/1/key/")
        monkeypatch.setattr(bitrix, "get_clients_summary", lambda q="": "Bitrix данные")
        assert web_tools.crm_clients() == "Bitrix данные"


class TestClientUpdate:
    """client_update — мутирующий инструмент агента (Этап 2: SQLite вместо
    прямой записи в klienty.json, АУДИТ-КОДА-2026-08-21.md, DATA-02)."""

    @pytest.fixture(autouse=True)
    def isolated_db(self, tmp_path, monkeypatch):
        import db
        monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
        db.reset_connection()
        # client_update пишет историю действий по абсолютному пути рядом с
        # web_tools.py — здесь только перехватываем сам вызов, чтобы тест не
        # трогал реальный data/история-действий.jsonl проекта.
        monkeypatch.setattr(web_tools.storage, "append_jsonl", lambda *a, **kw: None)
        yield
        db.reset_connection()

    def test_creates_client_when_no_match(self):
        import repo_clients
        result = web_tools.client_update("Новый Клиент", status="Показ", next_step="завтра")
        assert "Новый Клиент" in result or "Показ" in result or result
        clients = repo_clients.list_clients()
        assert len(clients) == 1
        assert clients[0]["name"] == "Новый Клиент"
        assert clients[0]["stage"] == "Показ"
        assert clients[0]["nextcall"] == "завтра"

    def test_updates_existing_client_by_fuzzy_name_match(self):
        import repo_clients
        created = repo_clients.add_client(name="Иван Петров", phone="+7999", stage="Новый")

        web_tools.client_update("Иван", status="Сделка")

        updated = repo_clients.get_client(created["id"])
        assert updated["stage"] == "Сделка"
        assert len(repo_clients.list_clients()) == 1  # не создан дубль

    def test_пустое_и_неоднозначное_имя_не_меняет_карточки(self):
        import repo_clients
        repo_clients.add_client(name="Иван Петров", stage="Новый")
        repo_clients.add_client(name="Иван Сидоров", stage="Новый")
        for name in ("", "   ", "Иван"):
            with pytest.raises(ValueError):
                web_tools.client_update(name, status="Сделка")
        assert all(client["stage"] == "Новый" for client in repo_clients.list_clients())

    def test_подтверждение_связано_с_id_и_версией_клиента(self):
        import action_center
        import repo_clients
        import web_policy
        action_center._center.clear()
        web_policy.begin_tool_sequence()
        client = repo_clients.add_client(name="Анна Тестовая", stage="Новый")
        web_tools.run_agent_tool("client_update", {"name": "Анна", "status": "Сделка"})
        action = action_center.list_actions()["pending"][0]
        assert f"#{client['id']}" in action["description"]
        repo_clients.update_client(client["id"], stage="Показ")
        with pytest.raises(action_center.ActionExecutionError):
            action_center.confirm_action(action["id"])
        assert repo_clients.get_client(client["id"])["stage"] == "Показ"
        action_center._center.clear()

    def test_сбой_задачи_не_выдаёт_ложное_обещание(self, monkeypatch):
        import tasks_planner
        monkeypatch.setattr(tasks_planner, "add_task", lambda *a, **kw: (_ for _ in ()).throw(OSError("synthetic")))
        result = web_tools.client_update("Тестовая запись", next_step="проверить")
        assert "задача НЕ создана" in result
        assert "+задача" not in result



class TestBitrix:
    def test_not_configured(self, monkeypatch):
        monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "")
        assert bitrix.configured() is False

    def test_summary_format(self, monkeypatch):
        monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "https://x/rest/1/k/")
        monkeypatch.setattr(bitrix, "get_contacts", lambda limit=50: [
            {"NAME": "Иван", "LAST_NAME": "Петров",
             "PHONE": [{"VALUE": "+7900"}], "COMMENTS": "двушка"},
        ])
        monkeypatch.setattr(bitrix, "get_deals", lambda limit=50: [
            {"TITLE": "Сделка Эко", "STAGE_ID": "NEW", "OPPORTUNITY": "6000000"},
        ])
        text = bitrix.get_clients_summary()
        assert "Иван Петров" in text and "+7900" in text and "Сделка Эко" in text

    def test_summary_filter(self, monkeypatch):
        monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "https://x/rest/1/k/")
        monkeypatch.setattr(bitrix, "get_contacts", lambda limit=50: [
            {"NAME": "Иван", "LAST_NAME": "", "PHONE": [], "COMMENTS": ""},
            {"NAME": "Анна", "LAST_NAME": "", "PHONE": [], "COMMENTS": ""},
        ])
        monkeypatch.setattr(bitrix, "get_deals", lambda limit=50: [])
        text = bitrix.get_clients_summary("анна")
        assert "Анна" in text and "Иван" not in text


def _кадр(content=None, tool_calls=None):
    """Один кадр потока. LM Studio отдаёт ответ именно так — по кусочкам."""
    delta = SimpleNamespace(
        content=content, reasoning_content=None, tool_calls=tool_calls
    )
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _поток(content=None, tool_calls=None):
    """Ответ модели целиком, разложенный на кадры потока."""
    кадры = []
    if tool_calls:
        кадры.append(_кадр(tool_calls=tool_calls))
    if content:
        кадры.append(_кадр(content=content))
    return кадры or [_кадр()]


def _make_tool_call(call_id, name, arguments, index=0):
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class TestChatWithTools:
    def test_direct_answer_no_tools(self):
        client = MagicMock()
        client.chat.completions.create.return_value = _поток(content="Готовый ответ")

        result = models._chat_with_tools(client, "m", "роль", "задача")
        assert result == "Готовый ответ"
        assert client.chat.completions.create.call_count == 1
        assert client.chat.completions.create.call_args.kwargs["stream"] is True

    def test_tool_call_then_answer(self, monkeypatch):
        monkeypatch.setitem(
            web_tools._TOOL_FUNCTIONS, "web_search", lambda query: f"результаты: {query}"
        )
        client = MagicMock()
        client.chat.completions.create.side_effect = [
            _поток(tool_calls=[_make_tool_call("1", "web_search", '{"query": "ЖК Эко"}')]),
            _поток(content="Итог по ЖК Эко"),
        ]

        result = models._chat_with_tools(client, "m", "роль", "задача")
        assert result == "Итог по ЖК Эко"

        # Проверяем, что результат инструмента вернулся модели
        second_call_messages = client.chat.completions.create.call_args_list[1].kwargs["messages"]
        tool_msgs = [m for m in second_call_messages if m.get("role") == "tool"]
        assert tool_msgs and "результаты: ЖК Эко" in tool_msgs[0]["content"]

    def test_round_limit(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_TOOL_ROUNDS", 2)
        monkeypatch.setitem(web_tools._TOOL_FUNCTIONS, "web_search", lambda query: "ещё")

        client = MagicMock()
        петля = [_make_tool_call("1", "web_search", '{"query": "x"}')]
        # 2 раунда с инструментами + финальный запрос без них
        client.chat.completions.create.side_effect = [
            _поток(tool_calls=петля),
            _поток(tool_calls=петля),
            _поток(content="Финал"),
        ]

        result = models._chat_with_tools(client, "m", "роль", "задача")
        assert result == "Финал"
        assert client.chat.completions.create.call_count == 3


class TestEmbeddedChatWithTools:
    def test_json_parser_accepts_code_fence(self):
        calls, final = models._parse_embedded_tool_reply(
            '```json\n{"tool_calls":[{"name":"crm_clients","arguments":{}}]}\n```'
        )
        assert final == ""
        assert calls == [{"name": "crm_clients", "arguments": {}}]

    def test_tool_call_then_final(self, monkeypatch):
        import embedded_model

        monkeypatch.setitem(
            web_tools._TOOL_FUNCTIONS,
            "crm_clients",
            lambda query="": f"клиент найден: {query}",
        )
        replies = iter([
            '{"tool_calls":[{"name":"crm_clients","arguments":{"query":"Иван"}}]}',
            '{"final":"Иван найден в CRM."}',
        ])
        monkeypatch.setattr(
            embedded_model,
            "chat",
            lambda messages, max_tokens=900: next(replies),
        )

        result = models._embedded_chat_with_tools("роль", "Что по Ивану?")
        assert result == "Иван найден в CRM."

    def test_plain_text_is_accepted_as_final(self, monkeypatch):
        import embedded_model

        monkeypatch.setattr(
            embedded_model,
            "chat",
            lambda messages, max_tokens=900: "Привет! Всё хорошо.",
        )
        assert (
            models._embedded_chat_with_tools("роль", "Как дела?")
            == "Привет! Всё хорошо."
        )
