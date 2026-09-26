# -*- coding: utf-8 -*-
"""
Задачи и план дня — репозиторий поверх SQLite (табл. `tasks`, `task_activity`).

Раньше day_dispatcher.py менял задачу и дописывал событие в activity-журнал
ДВУМЯ отдельными `storage.mutate_json` на РАЗНЫХ файлах — crash между ними
либо терял событие, либо оставлял задачу изменённой без следа
(АУДИТ-КОДА-2026-08-21.md, BIZ-04). Здесь функции, меняющие задачу, и
`record_activity` принимают необязательный `conn`: вызывающий код открывает
один `db.transaction()` и передаёт соединение в обе функции — либо обе
операции применяются, либо ни одна.

`move_to_tomorrow`/snooze здесь больше не решают дату сами — эта логика
осталась в day_dispatcher.py, но теперь единственный вход, «завтра
относительно чего», — текущее время, а не старый (возможно, месячной
давности) due. Раньше `_move_due_to_tomorrow` прибавляла день к СТАРОМУ due:
просроченная на месяц задача после снуза оставалась в прошлом.
"""

from __future__ import annotations

import json as json_module
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import db


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "text": row["text"],
        "due": row["due"],
        "done": bool(row["done"]),
        "notified": bool(row["notified"]),
        "created": (row["created_at"] or "")[:10],
    }


def add_task(
    text: str, due: str | None = None, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """`conn` — необязательный: вызывающий код может завести задачу в одной
    транзакции с другой записью (например, workflow_steps.complete_step()
    для diary.py — тогда создание задачи и отметка шага DONE либо
    применяются вместе, либо не применяются вовсе)."""
    def _do(c: sqlite3.Connection) -> int:
        cur = c.execute(
            "INSERT INTO tasks (text, due, created_at, updated_at) "
            "VALUES (?, ?, datetime('now'), datetime('now'))",
            (str(text or "").strip(), due or None),
        )
        return cur.lastrowid

    if conn is not None:
        new_id = _do(conn)
    else:
        with db.transaction() as c:
            new_id = _do(c)
    return get_task(new_id)  # type: ignore[return-value]


def get_task(task_id: Any) -> dict[str, Any] | None:
    conn = db.get_connection()
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_dict(row) if row else None


def list_tasks(day: str | None = None, include_done: bool = False) -> list[dict[str, Any]]:
    conn = db.get_connection()
    query = "SELECT * FROM tasks"
    if not include_done:
        query += " WHERE done = 0"
    rows = conn.execute(query).fetchall()
    tasks = [_row_to_dict(row) for row in rows]
    if day:
        tasks = [t for t in tasks if (t.get("due") or "").startswith(day) or not t.get("due")]
    return sorted(tasks, key=lambda t: (t.get("due") or "9999", t.get("id", 0)))


def complete_task(
    task_id: Any,
    *,
    conn: sqlite3.Connection | None = None,
    activity_at: str | None = None,
    activity_kind: str = "task_completed",
    activity_data: dict[str, Any] | None = None,
) -> bool:
    """Завершить задачу; при ``activity_at`` атомарно записать событие.

    Старый API задач и голосовой инструмент раньше меняли только ``tasks``,
    поэтому тренд Командного центра видел лишь путь day_dispatcher. Явный
    ``activity_at`` позволяет всем штатным входам сохранить изменение и
    аудит-событие одной транзакцией, не меняя поведение низкоуровневых
    вызовов репозитория в миграциях и тестах.
    """
    def _do(c: sqlite3.Connection) -> bool:
        cur = c.execute(
            "UPDATE tasks SET done = 1, completed_at = datetime('now'), "
            "updated_at = datetime('now'), version = version + 1 "
            "WHERE id = ? AND done = 0",
            (task_id,),
        )
        changed = cur.rowcount > 0
        if changed and activity_at:
            payload = json_module.dumps(activity_data, ensure_ascii=False) if activity_data else None
            c.execute(
                "INSERT INTO task_activity (task_id, kind, at, data_json) VALUES (?, ?, ?, ?)",
                (task_id, str(activity_kind), str(activity_at), payload),
            )
        return changed

    if conn is not None:
        return _do(conn)
    with db.transaction() as c:
        return _do(c)


def remove_task(task_id: Any) -> bool:
    with db.transaction() as c:
        cur = c.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0


def set_due(
    task_id: Any,
    due: str,
    *,
    reset_notified: bool = True,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    """Перенести срок активной (не выполненной) задачи. `due` вычисляет
    вызывающий код (day_dispatcher.py) — репозиторий только атомарно пишет."""
    def _do(c: sqlite3.Connection) -> bool:
        notified_clause = ", notified = 0" if reset_notified else ""
        cur = c.execute(
            f"UPDATE tasks SET due = ?, updated_at = datetime('now'), "
            f"version = version + 1{notified_clause} WHERE id = ? AND done = 0",
            (due, task_id),
        )
        return cur.rowcount > 0

    changed = _do(conn) if conn is not None else None
    if conn is None:
        with db.transaction() as c:
            changed = _do(c)
    return get_task(task_id) if changed else None


def mark_notified(task_ids: list[Any]) -> None:
    if not task_ids:
        return
    with db.transaction() as c:
        c.executemany(
            "UPDATE tasks SET notified = 1 WHERE id = ?",
            [(task_id,) for task_id in task_ids],
        )


def check_reminders(now_str: str) -> list[dict[str, Any]]:
    """Задачи, срок которых наступил и уведомление ещё не отправлено."""
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT * FROM tasks WHERE done = 0 AND notified = 0 "
        "AND due IS NOT NULL AND length(due) > 10 AND due <= ?",
        (now_str,),
    ).fetchall()
    fired = [_row_to_dict(row) for row in rows]
    mark_notified([t["id"] for t in fired])
    return fired


def record_activity(
    kind: str,
    at_iso: str,
    *,
    task_id: Any = None,
    data: dict[str, Any] | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    payload = json_module.dumps(data, ensure_ascii=False) if data else None

    def _do(c: sqlite3.Connection) -> int:
        cur = c.execute(
            "INSERT INTO task_activity (task_id, kind, at, data_json) VALUES (?, ?, ?, ?)",
            (task_id, str(kind), at_iso, payload),
        )
        return cur.lastrowid

    row_id = _do(conn) if conn is not None else None
    if conn is None:
        with db.transaction() as c:
            row_id = _do(c)

    return {
        "id": f"activity-{row_id}",
        "at": at_iso,
        "kind": str(kind),
        **({"task_id": int(task_id)} if task_id is not None else {}),
        **({"data": data} if data else {}),
    }


def completion_trend(days: int = 14) -> dict[str, Any]:
    """Число выполненных задач по дням за последние `days` дней —
    Командный центр, Phase 3 "Task completion trend" (АУДИТ-КОДА-2026-08-23.md,
    консолидированный список пробелов: не было исторического представления
    завершения задач, только моментальный снимок дня). Чистая read-side
    агрегация task_activity — новых данных не появляется. Учитываются
    одиночные и массовые штатные завершения."""
    if days < 1:
        raise ValueError("days должно быть не меньше 1")
    conn = db.get_connection()
    since = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT substr(at, 1, 10) AS day, COUNT(*) AS n FROM task_activity "
        "WHERE kind IN ('task_completed', 'task_completed_bulk') AND at >= ? "
        "GROUP BY day ORDER BY day",
        (since,),
    ).fetchall()
    by_day = {row["day"]: row["n"] for row in rows}
    today = datetime.now().date()
    points = []
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        points.append({"date": day, "completed": by_day.get(day, 0)})
    return {"days": points}


def list_activity(limit: int = 20) -> list[dict[str, Any]]:
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT * FROM task_activity ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    result = []
    for row in rows:
        item: dict[str, Any] = {
            "id": f"activity-{row['id']}",
            "at": row["at"],
            "kind": row["kind"],
        }
        if row["task_id"] is not None:
            item["task_id"] = row["task_id"]
        if row["data_json"]:
            item["data"] = json_module.loads(row["data_json"])
        result.append(item)
    return result
