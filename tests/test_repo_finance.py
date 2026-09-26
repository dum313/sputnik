# -*- coding: utf-8 -*-
"""repo_finance.py — SQLite, целые копейки вместо float (Этап 4, BIZ-05)."""

import math

import pytest

import db
import repo_finance as finance


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_add_transaction_stores_exact_kopecks():
    entry = finance.add_transaction(1500.5, category="Бензин", kind="expense")
    assert entry["amount"] == 1500.5
    conn = db.get_connection()
    row = conn.execute("SELECT amount_kopecks FROM finance_transactions WHERE id=?",
                        (entry["id"],)).fetchone()
    assert row[0] == 150050


@pytest.mark.parametrize("bad_amount", [
    float("nan"), float("inf"), float("-inf"), -100, 0, "не число",
])
def test_add_transaction_rejects_invalid_amounts(bad_amount):
    with pytest.raises(ValueError):
        finance.add_transaction(bad_amount)


def test_income_and_expense_kinds():
    income = finance.add_transaction(1000, kind="income")
    expense = finance.add_transaction(500, kind="expense")
    assert income["kind"] == "income"
    assert expense["kind"] == "expense"


def test_unknown_kind_defaults_to_expense():
    entry = finance.add_transaction(100, kind="бонус")
    assert entry["kind"] == "expense"


def test_delete_transaction():
    entry = finance.add_transaction(100)
    assert finance.delete_transaction(entry["id"]) is True
    assert finance.get_transaction(entry["id"]) is None
    assert finance.delete_transaction(entry["id"]) is False


def test_reverse_transaction_creates_opposite_entry_not_overwrite():
    original = finance.add_transaction(1000, category="еда", kind="expense")
    reversal = finance.reverse_transaction(original["id"])

    assert reversal["kind"] == "income"
    assert reversal["amount"] == 1000.0
    # исходная запись осталась нетронутой — это и есть "не overwrite"
    assert finance.get_transaction(original["id"])["amount"] == 1000.0
    conn = db.get_connection()
    row = conn.execute(
        "SELECT reverses_id, reversed_by_id FROM finance_transactions WHERE id=?",
        (reversal["id"],)
    ).fetchone()
    assert row["reverses_id"] == original["id"]
    original_row = conn.execute(
        "SELECT reversed_by_id FROM finance_transactions WHERE id=?", (original["id"],)
    ).fetchone()
    assert original_row["reversed_by_id"] == reversal["id"]


def test_set_budget_and_month_summary():
    finance.set_budget("еда", 5000)
    finance.add_transaction(3000, category="еда", kind="expense", when="2026-08-10")
    finance.add_transaction(2000, category="транспорт", kind="expense", when="2026-08-11")
    finance.add_transaction(10000, kind="income", when="2026-08-12")

    summary = finance.month_summary("2026-08")

    assert summary["income"] == 10000.0
    assert summary["expenses"] == 5000.0
    assert summary["balance"] == 5000.0
    assert summary["by_category"]["еда"] == 3000.0
    budget = next(b for b in summary["budgets"] if b["category"] == "еда")
    assert budget["spent"] == 3000.0
    assert budget["left"] == 2000.0
    assert budget["over"] is False


def test_budget_over_limit_is_flagged():
    finance.set_budget("развлечения", 1000)
    finance.add_transaction(1500, category="развлечения", when="2026-08-05")
    summary = finance.month_summary("2026-08")
    budget = summary["budgets"][0]
    assert budget["over"] is True


def test_zero_or_negative_limit_removes_budget():
    finance.set_budget("еда", 5000)
    finance.set_budget("еда", 0)
    summary = finance.month_summary()
    assert summary["budgets"] == []


def test_month_summary_only_includes_that_month():
    finance.add_transaction(100, when="2026-07-31")
    finance.add_transaction(200, when="2026-08-01")
    assert finance.month_summary("2026-08")["expenses"] == 200.0
    assert finance.month_summary("2026-07")["expenses"] == 100.0


def test_recent_transactions_ordered_and_limited():
    for i in range(5):
        finance.add_transaction(100 + i, when=f"2026-08-0{i+1}")
    recent = finance.recent_transactions(limit=3)
    assert len(recent) == 3
    assert [t["date"] for t in recent] == ["2026-08-03", "2026-08-04", "2026-08-05"]


def test_shopping_add_toggle_remove():
    item = finance.shopping_add("Молоко")
    assert item["done"] is False
    assert finance.shopping_toggle(item["id"]) is True
    assert finance.shopping_list()[0]["done"] is True
    assert finance.shopping_toggle(item["id"]) is True
    assert finance.shopping_list()[0]["done"] is False
    assert finance.shopping_remove(item["id"]) is True
    assert finance.shopping_list() == []


def test_shopping_toggle_unknown_returns_false():
    assert finance.shopping_toggle(999999) is False


def test_amount_never_produces_nan_in_storage():
    """Прямая регрессия BIZ-05: NaN не должен долетать до базы вообще."""
    with pytest.raises(ValueError):
        finance.add_transaction(float("nan"), kind="expense")
    conn = db.get_connection()
    count = conn.execute("SELECT COUNT(*) FROM finance_transactions").fetchone()[0]
    assert count == 0


class TestFinanceTrend:
    """finance_trend() — Командный центр, Phase 3 "Financial progress"."""

    def test_возвращает_запрошенное_число_месяцев(self):
        import datetime as dt
        result = finance.finance_trend(months=6, ending=dt.datetime(2026, 8, 24))
        assert [p["month"] for p in result["months"]] == [
            "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08",
        ]

    def test_пустой_месяц_даёт_нулевые_значения(self):
        import datetime as dt
        result = finance.finance_trend(months=1, ending=dt.datetime(2026, 8, 24))
        point = result["months"][0]
        assert point == {"month": "2026-08", "income": 0, "expenses": 0, "balance": 0}

    def test_учитывает_реальные_операции_месяца(self):
        import datetime as dt
        finance.add_transaction(1000, kind="income", when="2026-08-05")
        finance.add_transaction(300, kind="expense", when="2026-08-10")
        result = finance.finance_trend(months=1, ending=dt.datetime(2026, 8, 24))
        point = result["months"][0]
        assert point["income"] == 1000
        assert point["expenses"] == 300
        assert point["balance"] == 700

    def test_декабрь_январь_переход_года_не_ломает_порядок(self):
        import datetime as dt
        result = finance.finance_trend(months=3, ending=dt.datetime(2026, 1, 15))
        assert [p["month"] for p in result["months"]] == ["2025-11", "2025-12", "2026-01"]

    def test_months_меньше_единицы_вызывает_ошибку(self):
        with pytest.raises(ValueError):
            finance.finance_trend(months=0)
