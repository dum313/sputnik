# -*- coding: utf-8 -*-
"""Tests for personal assistant (бюджет и покупки)."""

from datetime import datetime

import pytest

import db
import finance


@pytest.fixture(autouse=True)
def finance_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


class TestTransactions:
    def test_add_expense_and_income(self):
        finance.add_transaction(1500, "транспорт", "бензин")
        finance.add_transaction(100000, "бизнес", "комиссия", kind="income")
        s = finance.month_summary()
        assert s["expenses"] == 1500
        assert s["income"] == 100000
        assert s["balance"] == 98500
        assert s["by_category"] == {"транспорт": 1500}

    def test_delete(self):
        e = finance.add_transaction(500)
        assert finance.delete_transaction(e["id"]) is True
        assert finance.month_summary()["count"] == 0

    def test_month_filter(self):
        finance.add_transaction(100, when="2026-06-15")
        finance.add_transaction(200, when="2026-07-15")
        assert finance.month_summary("2026-06")["expenses"] == 100
        assert finance.month_summary("2026-07")["expenses"] == 200

    def test_category_normalized(self):
        finance.add_transaction(50, "  ПРОДУКТЫ ")
        assert "продукты" in finance.month_summary()["by_category"]


class TestBudgets:
    def test_limit_status(self):
        finance.set_budget("кафе", 5000)
        finance.add_transaction(6000, "кафе")
        b = finance.month_summary()["budgets"][0]
        assert b["over"] is True
        assert b["left"] == -1000

    def test_remove_limit(self):
        finance.set_budget("кафе", 5000)
        finance.set_budget("кафе", 0)
        assert finance.month_summary()["budgets"] == []


class TestSummaryText:
    def test_text_contains_key_numbers(self):
        finance.add_transaction(1500, "транспорт")
        finance.set_budget("транспорт", 1000)
        text = finance.summary_as_text()
        assert "транспорт" in text
        assert "ПРЕВЫШЕН" in text

    def test_empty_month(self):
        assert "пока нет" in finance.summary_as_text()


class TestShopping:
    def test_add_toggle_remove(self):
        e = finance.shopping_add("молоко")
        finance.shopping_add("хлеб")
        assert len(finance.shopping_list()) == 2
        finance.shopping_toggle(e["id"])
        assert finance.shopping_list()[0]["done"] is True
        finance.shopping_remove(e["id"])
        assert len(finance.shopping_list()) == 1

    def test_as_text(self):
        finance.shopping_add("молоко")
        assert "молоко" in finance.shopping_as_text()
        finance.shopping_toggle(finance.shopping_list()[0]["id"])
        assert "пуст" in finance.shopping_as_text()


class TestTools:
    def test_finance_tools(self):
        import web_tools
        r = web_tools.run_tool("finance_add", {"amount": 1500, "category": "транспорт", "note": "бензин"})
        assert "1 500" in r and "транспорт" in r
        report = web_tools.run_tool("finance_report", {})
        assert "транспорт" in report

    def test_shopping_tools(self):
        import web_tools
        assert "молоко" in web_tools.run_tool("shopping_add", {"item": "молоко"})
        assert "молоко" in web_tools.run_tool("shopping_list", {})
