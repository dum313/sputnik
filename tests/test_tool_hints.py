# -*- coding: utf-8 -*-
"""Подсказки по инструментам: маленькая модель должна брать данные, а не выдумывать."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import repo_clients  # noqa: E402
import tool_hints  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


@pytest.mark.parametrize("вопрос,инструмент", [
    ("сколько будет платёж по ипотеке 6 млн на 20 лет", "calculate"),
    ("посчитай цену за метр", "calculate"),
    ("какая комиссия у ЖК Портовый", "developers_info"),
    ("когда сдача дома у застройщика", "developers_info"),
    # «Кому звонить» ведёт в лист обзвона, а НЕ в crm_clients. Раньше здесь
    # ожидался crm_clients, и это закрепляло поломку: инструмент отдавал все
    # 112 клиентов списком, что ответом на вопрос «кому звонить сегодня»
    # не является. Изменено вместе с появлением call_list.py (10.08.2026).
    ("кому звонить сегодня", "call_list_today"),
    ("кого обзвонить", "call_list_today"),
    ("покажи моих клиентов", "crm_clients"),
    ("напомни завтра отправить подборку", "task_add"),
    ("какой у меня план дня", "task_list"),
    ("потратил 1500 на бензин", "finance_add"),
    ("сколько денег осталось в бюджете", "finance_report"),
    ("что я говорил про Сказочный на той неделе", "past_talks"),
    ("найди в интернете отзывы", "web_search"),
    ("какие встречи на неделе", "calendar_upcoming"),
])
def test_hint_points_to_right_tool(вопрос, инструмент):
    hint = tool_hints.hint_for(вопрос)
    assert инструмент in hint, f"для «{вопрос}» ждали {инструмент}, получили:\n{hint}"


def test_no_hint_for_small_talk():
    for фраза in ["привет", "спасибо!", "как дела"]:
        assert tool_hints.hint_for(фраза) == "", f"лишняя подсказка для «{фраза}»"


def test_empty_message():
    assert tool_hints.hint_for("") == ""
    assert tool_hints.hint_for(None) == ""


def test_client_name_from_base():
    """Имя из CRM — самый сильный признак, даже без слова «клиент»."""
    repo_clients.add_client(name="Наталья Крылова")
    repo_clients.add_client(name="Иван Петров")

    hint = tool_hints.hint_for("что там по Наталье?")
    assert "crm_clients" in hint
    assert "Наталья" in hint


def test_unknown_name_no_false_hint():
    repo_clients.add_client(name="Иван Петров")

    hint = tool_hints.hint_for("расскажи про Австралию")
    assert "crm_clients" not in hint


def test_missing_clients_file_is_safe():
    assert tool_hints.hint_for("посчитай 2+2")   # не падает, расчёт находит


def test_hint_has_instruction():
    hint = tool_hints.hint_for("посчитай платёж")
    assert "Вызови подходящий инструмент" in hint
    assert "ДО того" in hint


def test_hint_limited_in_size():
    """Подсказка не должна раздувать запрос — максимум 4 инструмента."""
    hint = tool_hints.hint_for(
        "посчитай платёж клиенту по ЖК напомни завтра бюджет что я говорил поищи")
    tools_mentioned = [line for line in hint.splitlines() if line.startswith("·")]
    assert len(tools_mentioned) <= 4
