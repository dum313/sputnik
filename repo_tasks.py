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

import hashlib
import json as json_module
import sqlite3
from datetime import datetime, time, timedelta, timezone
from typing import Any

import db
import utils


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "text": row["text"],
        "due": row["due"],
        "done": bool(row["done"]),
        "notified": bool(row["notified"]),
        "created": (row["created_at"] or "")[:10],
    }


class TaskCreationConflict(ValueError):
    """Этот запрос уже завершился с другими данными или его задача удалена."""


def add_task(
    text: str, due: str | None = None, *, conn: sqlite3.Connection | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """`conn` — необязательный: вызывающий код может завести задачу в одной
    транзакции с другой записью (например, workflow_steps.complete_step()
    для diary.py — тогда создание задачи и отметка шага DONE либо
    применяются вместе, либо не применяются вовсе)."""
    values = (str(text or "").strip(), due or None)
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        if request_id:
            payload_hash = hashlib.sha256(json_module.dumps(values).encode()).hexdigest()
            previous = c.execute(
                "SELECT payload_hash, task_id FROM task_creation_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise TaskCreationConflict("Такой запрос уже создал задачу с другими данными.")
                if previous["task_id"] is None:
                    raise TaskCreationConflict("Задача уже была создана, а затем удалена.")
                row = c.execute("SELECT * FROM tasks WHERE id = ?", (previous["task_id"],)).fetchone()
                return _row_to_dict(row)
        cur = c.execute(
            "INSERT INTO tasks (text, due, created_at, updated_at) "
            "VALUES (?, ?, datetime('now'), datetime('now'))", values,
        )
        if request_id:
            c.execute(
                "INSERT INTO task_creation_requests (request_id, payload_hash, task_id) VALUES (?, ?, ?)",
                (request_id, payload_hash, cur.lastrowid),
            )
        row = c.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_dict(row)

    if conn is not None:
        return _do(conn)
    with db.transaction() as c:
        return _do(c)


def get_task(task_id: Any) -> dict[str, Any] | None:
    conn = db.get_connection()
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_dict(row) if row else None


def list_tasks(day: str | None = None, include_done: bool = False) -> list[dict[str, Any]]:
    import recurrence
    recurrence.reconcile_profile()
    conn = db.get_connection()
    query = "SELECT * FROM tasks"
    if not include_done:
        query += " WHERE done = 0"
    rows = conn.execute(query).fetchall()
    tasks = [_row_to_dict(row) for row in rows]
    if day:
        tasks = [t for t in tasks if (t.get("due") or "").startswith(day) or not t.get("due")]
    return sorted(tasks, key=lambda t: (t.get("due") or "9999", t.get("id", 0)))


def day_overview_snapshot(now: datetime) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    """Активные задачи, выполненные в этот местный день, общий размер и журнал."""
    import recurrence
    recurrence.reconcile_profile()
    day = now.date()
    next_day = day + timedelta(days=1)
    zone = now.tzinfo or utils.krasnoyarsk_now().tzinfo
    since = datetime.combine(day, time.min, zone).astimezone(timezone.utc)
    until = datetime.combine(next_day, time.min, zone).astimezone(timezone.utc)
    # События содержат местное время кабинета. У старых задач без события
    # осталось время SQLite (UTC). Дата срока ничего не говорит о завершении.
    # Первые границы используют индекс даже для старых ISO-значений со смещением,
    # точные границы затем проверяют только несколько соседних календарных дат.
    params = {
        "day": day.isoformat(), "next_day": next_day.isoformat(),
        "min_date": (since.date() - timedelta(days=1)).isoformat(),
        "max_date": (until.date() + timedelta(days=2)).isoformat(),
        "since": since.isoformat(), "until": until.isoformat(),
    }
    conn = db.get_connection()
    # Конкурентное добавление/завершение не должно разнести счётчики и строки
    # по разным снимкам. SAVEPOINT работает и внутри транзакции вызывающего кода.
    conn.execute("SAVEPOINT day_overview")
    try:
        rows = conn.execute("""
            SELECT * FROM tasks WHERE done = 0
            UNION ALL
            SELECT * FROM tasks WHERE id IN (
                SELECT task_id FROM task_activity
                WHERE kind IN ('task_completed', 'task_completed_bulk')
                  AND at >= :day AND at < :next_day
                UNION ALL
                SELECT t.id FROM tasks AS t
                WHERE t.done = 1 AND t.completed_at >= :min_date AND t.completed_at < :max_date
                  AND julianday(t.completed_at) >= julianday(:since)
                  AND julianday(t.completed_at) < julianday(:until)
                  AND NOT EXISTS (
                      SELECT 1 FROM task_activity AS a WHERE a.task_id = t.id
                        AND a.kind IN ('task_completed', 'task_completed_bulk', 'task_skipped')
                  )
            ) AND done
        """, params).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        activity = list_activity(limit=20)
    finally:
        conn.execute("RELEASE day_overview")
    return [_row_to_dict(row) for row in rows], total, activity


def complete_task(
    task_id: Any,
    *,
    conn: sqlite3.Connection | None = None,
    activity_at: str | None = None,
    activity_kind: str = "task_completed",
    occurrence_at: datetime | None = None,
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
        if changed:
            import recurrence
            recurrence.finished(c, task_id, occurrence_at or activity_at, skipped=activity_kind == "task_skipped")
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
        import recurrence
        recurrence.removed(c, task_id)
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
        if cur.rowcount:
            import recurrence
            recurrence.rescheduled(c, task_id, due)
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
    today = utils.krasnoyarsk_now().date()
    since = (today - timedelta(days=days - 1)).isoformat()
    rows = conn.execute(
        "SELECT substr(at, 1, 10) AS day, COUNT(*) AS n FROM task_activity "
        "WHERE kind IN ('task_completed', 'task_completed_bulk') AND at >= ? "
        "GROUP BY day ORDER BY day",
        (since,),
    ).fetchall()
    by_day = {row["day"]: row["n"] for row in rows}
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
