# -*- coding: utf-8 -*-
"""
Финансы и список покупок — репозиторий поверх SQLite (табл.
`finance_transactions`, `finance_budgets`, `shopping_items`).

Деньги хранятся только целыми копейками (INTEGER, CHECK > 0) — раньше
`float(amount)` принимал NaN/Infinity/отрицательные суммы молча, и они
портили суммы/лимиты без единой ошибки в коде (АУДИТ-КОДА-2026-08-21.md,
BIZ-05). `_to_kopecks()` — единственная точка входа денег в хранилище:
любое неконечное/неположительное значение отклоняется здесь, до SQL —
`app.py`'s `/api/finance` уже ловит `ValueError` из `add_transaction` и
отдаёт 400 «Неверная сумма» (этот путь был написан заранее, просто раньше
finance.py никогда не поднимал исключение).

Направление операции кодирует `kind` (income/expense), а не знак суммы —
`amount_kopecks` в базе всегда положительный.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from typing import Any

import db

_VALID_KINDS = {"income", "expense"}


def _to_kopecks(amount: Any) -> int:
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise ValueError(f"Сумма должна быть числом: {amount!r}")
    if not math.isfinite(value):
        raise ValueError("Сумма должна быть конечным числом (не NaN/Infinity)")
    kopecks = round(value * 100)
    if kopecks <= 0:
        raise ValueError("Сумма должна быть положительным числом больше нуля")
    return kopecks


def _from_kopecks(kopecks: int) -> float:
    return kopecks / 100


def _tx_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "date": row["date"],
        "amount": round(_from_kopecks(row["amount_kopecks"]), 2),
        "category": row["category"],
        "note": row["note"],
        "kind": row["kind"],
    }


def add_transaction(
    amount: Any,
    category: str = "прочее",
    note: str = "",
    kind: str = "expense",
    when: str | None = None,
) -> dict[str, Any]:
    """Записать операцию. kind: expense (расход) | income (доход)."""
    kopecks = _to_kopecks(amount)
    normalized_kind = "income" if kind == "income" else "expense"
    date = when or datetime.now().strftime("%Y-%m-%d")
    with db.transaction() as c:
        cur = c.execute(
            "INSERT INTO finance_transactions "
            "(date, amount_kopecks, kind, category, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now'))",
            (date, kopecks, normalized_kind,
             str(category or "прочее").strip().lower() or "прочее",
             str(note or "").strip()),
        )
        new_id = cur.lastrowid
    return get_transaction(new_id)  # type: ignore[return-value]


def get_transaction(tx_id: Any) -> dict[str, Any] | None:
    conn = db.get_connection()
    row = conn.execute(
        "SELECT * FROM finance_transactions WHERE id = ?", (tx_id,)
    ).fetchone()
    return _tx_to_dict(row) if row else None


def delete_transaction(tx_id: Any) -> bool:
    with db.transaction() as c:
        cur = c.execute("DELETE FROM finance_transactions WHERE id = ?", (tx_id,))
        return cur.rowcount > 0


def reverse_transaction(tx_id: Any, note: str = "") -> dict[str, Any] | None:
    """Исправление ошибочной записи — встречная проводка, а не молчаливое
    изменение истории (рекомендация аудита для денег: correction, не overwrite).
    Пока не вызывается из UI/агента — старый API только удалял операции;
    добавлено как готовый, покрытый тестами путь для следующего шага."""
    original = get_transaction(tx_id)
    if original is None:
        return None
    with db.transaction() as c:
        opposite_kind = "expense" if original["kind"] == "income" else "income"
        kopecks = _to_kopecks(original["amount"])
        cur = c.execute(
            "INSERT INTO finance_transactions "
            "(date, amount_kopecks, kind, category, note, created_at, reverses_id) "
            "VALUES (?, ?, ?, ?, ?, datetime('now'), ?)",
            (datetime.now().strftime("%Y-%m-%d"), kopecks, opposite_kind,
             original["category"], str(note or f"сторно #{tx_id}").strip(), tx_id),
        )
        reversal_id = cur.lastrowid
        c.execute(
            "UPDATE finance_transactions SET reversed_by_id = ? WHERE id = ?",
            (reversal_id, tx_id),
        )
    return get_transaction(reversal_id)


def set_budget(category: str, limit: Any) -> None:
    """Лимит расходов по категории на месяц (0 или меньше = убрать лимит)."""
    category = str(category or "").strip().lower()
    try:
        limit_value = float(limit)
    except (TypeError, ValueError):
        raise ValueError(f"Лимит должен быть числом: {limit!r}")
    with db.transaction() as c:
        if limit_value <= 0:
            c.execute("DELETE FROM finance_budgets WHERE category = ?", (category,))
            return
        kopecks = _to_kopecks(limit_value)
        c.execute(
            "INSERT INTO finance_budgets (category, limit_kopecks) VALUES (?, ?) "
            "ON CONFLICT(category) DO UPDATE SET limit_kopecks = excluded.limit_kopecks",
            (category, kopecks),
        )


def month_summary(month: str | None = None) -> dict[str, Any]:
    """Сводка за месяц (формат месяца: YYYY-MM, по умолчанию текущий)."""
    month = month or datetime.now().strftime("%Y-%m")
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT kind, category, amount_kopecks FROM finance_transactions "
        "WHERE date LIKE ?",
        (month + "%",),
    ).fetchall()

    income_kop = sum(r["amount_kopecks"] for r in rows if r["kind"] == "income")
    expenses_kop = sum(r["amount_kopecks"] for r in rows if r["kind"] == "expense")

    by_category_kop: dict[str, int] = {}
    for r in rows:
        if r["kind"] == "expense":
            by_category_kop[r["category"]] = by_category_kop.get(r["category"], 0) + r["amount_kopecks"]

    budgets_status = []
    for b in conn.execute("SELECT category, limit_kopecks FROM finance_budgets"):
        spent_kop = by_category_kop.get(b["category"], 0)
        budgets_status.append({
            "category": b["category"],
            "limit": round(_from_kopecks(b["limit_kopecks"]), 2),
            "spent": round(_from_kopecks(spent_kop), 2),
            "left": round(_from_kopecks(b["limit_kopecks"] - spent_kop), 2),
            "over": spent_kop > b["limit_kopecks"],
        })

    return {
        "month": month,
        "income": round(_from_kopecks(income_kop), 2),
        "expenses": round(_from_kopecks(expenses_kop), 2),
        "balance": round(_from_kopecks(income_kop - expenses_kop), 2),
        "by_category": {
            k: round(_from_kopecks(v), 2)
            for k, v in sorted(by_category_kop.items(), key=lambda kv: -kv[1])
        },
        "budgets": budgets_status,
        "count": len(rows),
    }


def _last_n_months(n: int, ending: datetime) -> list[str]:
    months = []
    year, month = ending.year, ending.month
    for _ in range(n):
        months.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return list(reversed(months))


def finance_trend(months: int = 6, ending: datetime | None = None) -> dict[str, Any]:
    """Помесячная сводка доход/расход/баланс за последние `months` месяцев —
    Командный центр, Phase 3 "Financial progress chart" (АУДИТ-КОДА-2026-08-23.md,
    консолидированный список пробелов: не было исторического, только
    моментальный снимок текущего месяца через month_summary). Чистая
    read-side агрегация уже существующих строк finance_transactions —
    новых данных/полей не появляется."""
    if months < 1:
        raise ValueError("months должно быть не меньше 1")
    reference = ending or datetime.now()
    month_keys = _last_n_months(months, reference)
    conn = db.get_connection()
    end_year, end_month = reference.year, reference.month + 1
    if end_month == 13:
        end_year, end_month = end_year + 1, 1
    range_start = month_keys[0] + "-01"
    range_end = f"{end_year:04d}-{end_month:02d}-01"
    rows = conn.execute(
        "SELECT substr(date, 1, 7) AS month, kind, SUM(amount_kopecks) AS total "
        "FROM finance_transactions WHERE date >= ? AND date < ? "
        "GROUP BY month, kind",
        (range_start, range_end),
    ).fetchall()
    totals = {(row["month"], row["kind"]): row["total"] for row in rows}
    points = []
    for key in month_keys:
        income_kop = totals.get((key, "income"), 0)
        expenses_kop = totals.get((key, "expense"), 0)
        points.append({
            "month": key,
            "income": round(_from_kopecks(income_kop), 2),
            "expenses": round(_from_kopecks(expenses_kop), 2),
            "balance": round(_from_kopecks(income_kop - expenses_kop), 2),
        })
    return {"months": points}


def recent_transactions(limit: int = 20) -> list[dict[str, Any]]:
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT * FROM finance_transactions ORDER BY date ASC, id ASC"
    ).fetchall()
    txs = [_tx_to_dict(row) for row in rows]
    return txs[-limit:]


# ===== Список покупок =====

def _shopping_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "item": row["item"],
        "done": bool(row["done"]),
        "added": (row["created_at"] or "")[:10],
    }


def shopping_list() -> list[dict[str, Any]]:
    conn = db.get_connection()
    rows = conn.execute("SELECT * FROM shopping_items ORDER BY id").fetchall()
    return [_shopping_to_dict(row) for row in rows]


def shopping_add(item: str) -> dict[str, Any]:
    with db.transaction() as c:
        cur = c.execute(
            "INSERT INTO shopping_items (item, created_at) VALUES (?, datetime('now'))",
            (str(item or "").strip(),),
        )
        new_id = cur.lastrowid
    conn = db.get_connection()
    row = conn.execute("SELECT * FROM shopping_items WHERE id = ?", (new_id,)).fetchone()
    return _shopping_to_dict(row)


def shopping_toggle(item_id: Any) -> bool:
    with db.transaction() as c:
        row = c.execute(
            "SELECT done FROM shopping_items WHERE id = ?", (item_id,)
        ).fetchone()
        if row is None:
            return False
        c.execute(
            "UPDATE shopping_items SET done = ? WHERE id = ?",
            (0 if row["done"] else 1, item_id),
        )
        return True


def shopping_remove(item_id: Any) -> bool:
    with db.transaction() as c:
        cur = c.execute("DELETE FROM shopping_items WHERE id = ?", (item_id,))
        return cur.rowcount > 0
