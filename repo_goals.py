# -*- coding: utf-8 -*-
"""
Личные цели — репозиторий поверх SQLite (табл. `goals`, миграция 11).

Джарвис уже умел показывать месячный лимит по категории (repo_finance.py,
finance_budgets) и плоский список задач (repo_tasks.py), но нигде не было
цели с измеримым прогрессом и дедлайном («накопить 500 000 ₽ до декабря»,
«закрыть 10 сделок в этом квартале») — этот пробел зафиксирован в
АУДИТ-КОДА-2026-08-23.md (консолидированный список: "нет объекта цели
нигде"). Командный центр (Phase 2 "Личное развитие", Phase 3 диаграмма
"Goal progress") — первый настоящий потребитель.

Не про деньги конкретно: target_value/current_value — обычные REAL с
произвольной unit ("₽", "сделок", "кг", "книг"), не копейки.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from typing import Any

import db

_VALID_STATUSES = {"active", "done", "archived"}


def _goal_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    target = row["target_value"]
    current = row["current_value"]
    progress_pct = 0.0
    if target > 0:
        progress_pct = round(min(100.0, max(0.0, current / target * 100.0)), 1)
    return {
        "id": row["id"],
        "title": row["title"],
        "category": row["category"],
        "target_value": target,
        "current_value": current,
        "unit": row["unit"],
        "deadline": row["deadline"],
        "status": row["status"],
        "progress_pct": progress_pct,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _to_finite_float(value: Any, label: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} должно быть числом: {value!r}")
    if not math.isfinite(parsed):
        raise ValueError(f"{label} должно быть конечным числом (не NaN/Infinity)")
    return parsed


def _to_positive_float(value: Any, label: str) -> float:
    parsed = _to_finite_float(value, label)
    if parsed <= 0:
        raise ValueError(f"{label} должно быть больше нуля")
    return parsed


def _to_nonnegative_float(value: Any, label: str) -> float:
    parsed = _to_finite_float(value, label)
    if parsed < 0:
        raise ValueError(f"{label} не может быть отрицательным")
    return parsed


def add_goal(
    title: str,
    target_value: Any,
    *,
    category: str = "личное",
    current_value: Any = 0,
    unit: str = "",
    deadline: str | None = None,
) -> dict[str, Any]:
    title = str(title or "").strip()
    if not title:
        raise ValueError("Название цели не может быть пустым")
    target = _to_positive_float(target_value, "Целевое значение")
    current = _to_nonnegative_float(current_value, "Текущее значение")
    status = "done" if current >= target else "active"
    now = datetime.now().isoformat(timespec="seconds")
    with db.transaction() as c:
        cur = c.execute(
            "INSERT INTO goals "
            "(title, category, target_value, current_value, unit, deadline, "
            " status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (title, str(category or "личное").strip().lower() or "личное",
             target, current, str(unit or "").strip(),
             str(deadline).strip() if deadline else None, status, now, now),
        )
        new_id = cur.lastrowid
    return get_goal(new_id)  # type: ignore[return-value]


def get_goal(goal_id: Any) -> dict[str, Any] | None:
    conn = db.get_connection()
    row = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
    return _goal_to_dict(row) if row else None


def list_goals(status: str | None = "active") -> list[dict[str, Any]]:
    """status=None вернёт цели любого статуса; по умолчанию — только активные."""
    conn = db.get_connection()
    if status:
        rows = conn.execute(
            "SELECT * FROM goals WHERE status = ? ORDER BY "
            "(deadline IS NULL), deadline ASC, id ASC",
            (status,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM goals ORDER BY (deadline IS NULL), deadline ASC, id ASC"
        ).fetchall()
    return [_goal_to_dict(row) for row in rows]


def update_progress(goal_id: Any, current_value: Any) -> dict[str, Any] | None:
    """Задать текущий прогресс (не прибавить — задать абсолютное значение,
    как и на клиенте: слайдер/поле ввода показывают итог, не дельту).
    Автоматически переводит цель в status=done, если прогресс достиг target."""
    current = _to_nonnegative_float(current_value, "Текущее значение")
    now = datetime.now().isoformat(timespec="seconds")
    with db.transaction() as c:
        row = c.execute("SELECT target_value FROM goals WHERE id = ?", (goal_id,)).fetchone()
        if row is None:
            return None
        new_status = "done" if current >= row["target_value"] else "active"
        c.execute(
            "UPDATE goals SET current_value = ?, status = ?, updated_at = ? WHERE id = ?",
            (current, new_status, now, goal_id),
        )
    return get_goal(goal_id)


def delete_goal(goal_id: Any) -> bool:
    with db.transaction() as c:
        cur = c.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
        return cur.rowcount > 0
