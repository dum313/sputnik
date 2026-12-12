"""Повторы задач. Завершение экземпляра и добавление следующего используют одну транзакцию."""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import uuid

from flask import Blueprint, jsonify, request

import db
import mobile_reminders
import repo_tasks
import utils

blueprint = Blueprint("recurrence", __name__)


class Conflict(ValueError):
    pass


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS task_series (
        id TEXT PRIMARY KEY, digest TEXT NOT NULL, title TEXT NOT NULL, rule TEXT NOT NULL,
        weekday INTEGER NOT NULL, clock TEXT NOT NULL, steps TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1)""")
    # История переживает удаление обычной задачи. task_id использует AUTOINCREMENT таблицы tasks.
    conn.execute("""CREATE TABLE IF NOT EXISTS task_occurrences (
        task_id INTEGER PRIMARY KEY, series TEXT NOT NULL REFERENCES task_series(id), number INTEGER NOT NULL,
        due TEXT NOT NULL, steps TEXT NOT NULL, checked TEXT NOT NULL DEFAULT '[]',
        state TEXT NOT NULL DEFAULT 'open', finished_at TEXT, UNIQUE(series,number))""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS task_series_current ON task_occurrences(series)
                    WHERE state='open'""")
    conn.execute("""CREATE TABLE IF NOT EXISTS task_series_receipts (
        request_id TEXT PRIMARY KEY, digest TEXT NOT NULL)""")


def _installed(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_occurrences'").fetchone()


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (AttributeError, ValueError, TypeError):
        raise ValueError("Нужен идентификатор операции.") from None


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _definition(body):
    title, rule = body.get("title"), body.get("rule")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 300 or rule not in ("weekly", "weekdays", "months_after"):
        raise ValueError("Укажите название задачи и правило повтора.")
    due = body.get("due")
    try:
        instant = datetime.fromisoformat(due)
        if instant.year >= 9999 or due not in (instant.strftime("%Y-%m-%d"), instant.strftime("%Y-%m-%dT%H:%M"),
                                               instant.strftime("%Y-%m-%d %H:%M")):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("Укажите дату первого выполнения и, при необходимости, время.") from None
    if rule == "weekdays" and instant.weekday() >= 5:
        raise ValueError("Первый срок для повтора по будням должен быть рабочим днём.")
    steps = body.get("steps", [])
    if not isinstance(steps, list) or len(steps) > 16 or any(
            not isinstance(s, str) or not 1 <= len(s.strip()) <= 100 for s in steps):
        raise ValueError("Допустимо до 16 пунктов по 100 знаков.")
    steps = [s.strip() for s in steps]
    if len(set(steps)) != len(steps):
        raise ValueError("Названия пунктов должны различаться.")
    return title.strip(), rule, due.replace("T", " "), steps


def _following(rule, weekday, clock, due, at, skipped):
    original = date.fromisoformat(due[:10])
    if rule == "months_after":
        base = max(original, at.date()) if skipped else at.date()
        year, month = base.year + int(base.month == 12), base.month % 12 + 1
        day = date(year, month, min(base.day, calendar.monthrange(year, month)[1]))
    else:
        base = original if skipped else max(original, at.date())
        if rule == "weekly":
            day = base + timedelta(days=(weekday - base.weekday()) % 7 or 7)
        else:
            day = base + timedelta(days=1)
            if day.weekday() >= 5:
                day += timedelta(days=7 - day.weekday())
    return day.isoformat() + clock


def _new_occurrence(conn, identity, number, title, due, encoded_steps):
    task = repo_tasks.add_task(title, due, conn=conn)
    conn.execute("INSERT INTO task_occurrences(task_id,series,number,due,steps) VALUES(?,?,?,?,?)",
                 (task["id"], identity, number, due, encoded_steps))
    return task["id"]


def finished(conn, task_id, at=None, *, skipped=False):
    if not _installed(conn):
        return
    row = conn.execute("""SELECT o.series,o.number,o.due,s.title,s.rule,s.weekday,s.clock,s.steps,s.active
        FROM task_occurrences o JOIN task_series s ON s.id=o.series WHERE o.task_id=? AND o.state='open'""",
                       (task_id,)).fetchone()
    if row is None:
        return
    now = utils.krasnoyarsk_now()
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at)
        except ValueError:
            at = None
    at = at or now
    at = at.replace(tzinfo=now.tzinfo) if at.tzinfo is None else at.astimezone(now.tzinfo)
    conn.execute("UPDATE task_occurrences SET state=?,finished_at=? WHERE task_id=?",
                 ("skipped" if skipped else "done", at.isoformat(timespec="seconds"), task_id))
    if row["active"]:
        try:
            due = _following(row["rule"], row["weekday"], row["clock"], row["due"], at, skipped)
        except (ValueError, OverflowError):  # Достигнут конец представимого календаря.
            conn.execute("UPDATE task_series SET active=0,revision=revision+1 WHERE id=?", (row["series"],))
            return
        _new_occurrence(conn, row["series"], row["number"] + 1, row["title"], due, row["steps"])


def removed(conn, task_id):
    if not _installed(conn):
        return
    row = conn.execute("SELECT series FROM task_occurrences WHERE task_id=? AND state='open'", (task_id,)).fetchone()
    if row:
        conn.execute("UPDATE task_occurrences SET state='removed',finished_at=? WHERE task_id=?",
                     (utils.krasnoyarsk_now().isoformat(timespec="seconds"), task_id))
        conn.execute("UPDATE task_series SET active=0, revision=revision+1 WHERE id=?", (row["series"],))


_OUTDATED = """SELECT o.task_id,t.id,t.completed_at,t.updated_at FROM task_occurrences o
    LEFT JOIN tasks t ON t.id=o.task_id WHERE o.state='open' AND (t.done OR t.id IS NULL)"""


def _reconcile(conn):
    # Выполнения и удаления во время временного возврата на старый выпуск.
    for row in conn.execute(_OUTDATED).fetchall():
        if row["id"] is None:
            removed(conn, row["task_id"])
        else:
            at = None
            for stamp in (row["completed_at"], row["updated_at"]):
                try:
                    at = datetime.fromisoformat(stamp)
                except (ValueError, TypeError):
                    continue
                if at.tzinfo is None:
                    at = at.replace(tzinfo=timezone.utc)
                break
            finished(conn, row["task_id"], at)


def reconcile_profile():
    conn = db.get_connection()
    if _installed(conn) and conn.execute(_OUTDATED + " LIMIT 1").fetchone():
        if conn.in_transaction:
            _reconcile(conn)
        else:
            with db.transaction() as writer:
                _reconcile(writer)


def rescheduled(conn, task_id, due):
    # Разовый перенос меняет срок экземпляра. День недели и время будущих
    # повторов меняются только в настройках серии.
    if not _installed(conn) or not isinstance(due, str):
        return
    try:
        date.fromisoformat(due[:10])
    except ValueError:
        return
    conn.execute("UPDATE task_occurrences SET due=? WHERE task_id=? AND state='open'", (due, task_id))


def _checked(value, count):
    if (not isinstance(value, list) or len(value) > count or
            any(type(i) is not int or i < 0 or i >= count for i in value) or len(set(value)) != len(value)):
        raise ValueError("Проверьте выбранные пункты.")
    return sorted(value)


def day_data(conn, ids):
    if not ids or not _installed(conn):
        return {}
    holes = ",".join("?" for _ in ids)
    rows = conn.execute(f"""SELECT task_id,steps,checked,series FROM task_occurrences
        WHERE task_id IN ({holes}) AND state='open'""", ids)
    return {r["task_id"]: {"series": r["series"], "steps": json.loads(r["steps"]), "checked": json.loads(r["checked"])}
            for r in rows}


def _moment(body):
    now = utils.krasnoyarsk_now()
    captured = body.get("captured_at")
    if captured is None:
        return now
    try:
        at = datetime.fromisoformat(captured)
        if at.tzinfo is None or not 1970 <= at.year <= 9998:
            raise ValueError
        return min(at.astimezone(now.tzinfo), now)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Проверьте время отметки.") from None


def act(body):
    operation = body.get("action")
    if operation not in ("repeat_checks", "repeat_skip", "repeat_done"):
        raise ValueError("Неизвестное действие с повтором.")
    key = body.get("id")
    if not isinstance(key, str) or not key.startswith("task:") or not key[5:].isascii() or not key[5:].isdigit() or len(key) > 24:
        raise ValueError("Нужен номер задачи.")
    task_id = int(key[5:])
    if not 1 <= task_id < 2**63:
        raise ValueError("Нужен номер задачи.")
    nonce = _uuid(body.get("request_id"))
    signature = _digest([operation, task_id, body.get("version"), body.get("before"), body.get("checked"), body.get("captured_at")])
    with db.transaction() as conn:
        _schema(conn)
        old = conn.execute("SELECT digest FROM task_series_receipts WHERE request_id=?", (nonce,)).fetchone()
        if old:
            if old["digest"] != signature:
                raise Conflict("Номер отметки уже использован.")
            return {"ok": True}
        task = conn.execute(mobile_reminders._SELECT + " WHERE t.id=?", (task_id,)).fetchone()
        current = conn.execute("SELECT * FROM task_occurrences WHERE task_id=? AND state='open'", (task_id,)).fetchone()
        if not task or task["done"] or not current or mobile_reminders._version(task) != body.get("version"):
            raise Conflict("Выполнение уже изменилось на другом устройстве.")
        if operation == "repeat_checks":
            count = len(json.loads(current["steps"]))
            before, after = (_checked(body.get(field), count) for field in ("before", "checked"))
            # Merge only the explicitly changed checkboxes; independent offline edits commute.
            actual = set(json.loads(current["checked"]))
            actual.update(set(after) - set(before))
            actual.difference_update(set(before) - set(after))
            conn.execute("UPDATE task_occurrences SET checked=? WHERE task_id=?", (json.dumps(sorted(actual)), task_id))
        else:
            at = _moment(body)
            kind = "task_skipped" if operation == "repeat_skip" else "task_completed"
            repo_tasks.complete_task(task_id, conn=conn, activity_at=at.replace(tzinfo=None).isoformat(timespec="seconds"),
                                     activity_kind=kind, occurrence_at=at)
        conn.execute("INSERT INTO task_series_receipts VALUES (?,?)", (nonce, signature))
    return {"ok": True}


def _series(conn, identity):
    row = conn.execute("SELECT * FROM task_series WHERE id=?", (identity,)).fetchone()
    if not row:
        raise KeyError()
    result = dict(row)
    del result["digest"]
    result["steps"] = json.loads(result["steps"])
    latest = conn.execute("""SELECT task_id,state,checked FROM task_occurrences
        WHERE series=? ORDER BY number DESC LIMIT 1""", (identity,)).fetchone()
    result.update(current=None, resumable=None)
    if latest and latest["state"] in ("open", "stopped"):
        task = conn.execute(mobile_reminders._SELECT + " WHERE t.id=? AND t.done=0", (latest["task_id"],)).fetchone()
        if task:
            key = "current" if latest["state"] == "open" else "resumable"
            result[key] = {"id": f"task:{task['id']}", "due": task["due"], "version": mobile_reminders._version(task),
                           "checked": json.loads(latest["checked"])}
    return result


def _create(body):
    title, rule, due, steps = _definition(body)
    identity = _uuid(body.get("request_id"))
    task_id = body.get("task_id")
    if task_id is not None and (type(task_id) is not int or not 0 < task_id < 2**63):
        raise ValueError("Нужен номер задачи.")
    signature = _digest([title, rule, due, steps, task_id, body.get("version")])
    with db.transaction() as conn:
        _schema(conn)
        old = conn.execute("SELECT digest FROM task_series WHERE id=?", (identity,)).fetchone()
        if old:
            if old[0] != signature:
                raise Conflict("Номер серии уже использован.")
            _reconcile(conn)
            return _series(conn, identity)
        encoded = json.dumps(steps, ensure_ascii=False)
        conn.execute("INSERT INTO task_series(id,digest,title,rule,weekday,clock,steps) VALUES(?,?,?,?,?,?,?)",
                     (identity, signature, title, rule, date.fromisoformat(due[:10]).weekday(), due[10:], encoded))
        if task_id is None:
            _new_occurrence(conn, identity, 1, title, due, encoded)
        else:
            task = conn.execute(mobile_reminders._SELECT + " WHERE t.id=?", (task_id,)).fetchone()
            if (not task or task["done"] or task["text"] != title or mobile_reminders._version(task) != body.get("version")
                    or conn.execute("SELECT 1 FROM task_occurrences WHERE task_id=?", (task_id,)).fetchone()
                    or conn.execute("SELECT 1 FROM pledge_tracking WHERE task_id=?", (task_id,)).fetchone()):
                raise Conflict("Можно настроить повтор только для открытой обычной задачи.")
            repo_tasks.set_due(task_id, due, conn=conn)
            conn.execute("INSERT INTO task_occurrences(task_id,series,number,due,steps) VALUES(?,?,1,?,?)",
                         (task_id, identity, due, encoded))
        return _series(conn, identity)


def _edit(conn, identity, body):
    item = _series(conn, identity)
    operation = body.get("action")
    if operation not in (None, "stop", "resume"):
        raise ValueError("Неизвестное действие с серией.")
    resume = operation == "resume"
    current = item["resumable"] if resume else item["current"]
    if (resume == bool(item["active"]) or body.get("revision") != item["revision"]
            or (not resume and not current) or body.get("version") != (current["version"] if current else None)):
        raise Conflict("Серия изменилась. Откройте актуальное выполнение.")
    if operation == "stop":
        conn.execute("UPDATE task_series SET active=0,revision=revision+1 WHERE id=?", (identity,))
        conn.execute("UPDATE task_occurrences SET state='stopped',finished_at=? WHERE series=? AND state='open'",
                     (utils.krasnoyarsk_now().isoformat(timespec="seconds"), identity))
        conn.execute("UPDATE tasks SET version=version+1 WHERE id=?", (int(current["id"][5:]),))
    else:
        title, rule, due, steps = _definition(body)
        encoded = json.dumps(steps, ensure_ascii=False)
        conn.execute("UPDATE task_series SET title=?,rule=?,steps=?,weekday=?,clock=?,active=1,revision=revision+1 WHERE id=?",
                     (title, rule, encoded, date.fromisoformat(due[:10]).weekday(), due[10:], identity))
        if current:
            task_id = int(current["id"][5:])
            old_checks = {item["steps"][i] for i in current["checked"]}
            checked = [i for i, step in enumerate(steps) if step in old_checks]
            conn.execute("UPDATE tasks SET text=? WHERE id=?", (title, task_id))
            repo_tasks.set_due(task_id, due, conn=conn)
            conn.execute("UPDATE task_occurrences SET due=?,steps=?,checked=?,state='open',finished_at=NULL WHERE task_id=?",
                         (due, encoded, json.dumps(checked), task_id))
        else:
            number = conn.execute("SELECT MAX(number)+1 FROM task_occurrences WHERE series=?", (identity,)).fetchone()[0]
            _new_occurrence(conn, identity, number, title, due, encoded)
    return _series(conn, identity)


@blueprint.errorhandler(ValueError)
def _error(exc):
    return jsonify(error=str(exc)), 409 if isinstance(exc, Conflict) else 400


@blueprint.errorhandler(KeyError)
def _missing(_exc):
    return jsonify(error="Серия не найдена."), 404


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ValueError("Проверьте сведения о повторе.")
    return body


@blueprint.route("/api/repeats", methods=["GET", "POST"])
def repeats():
    if request.method == "POST":
        return jsonify(_create(_body()))
    with db.transaction() as conn:
        _schema(conn)
        _reconcile(conn)
        return jsonify(items=[dict(r) for r in conn.execute("SELECT id,title,rule,active FROM task_series ORDER BY active DESC,rowid DESC")])


@blueprint.get("/api/repeats/task/<int:task_id>")
def task_repeat(task_id):
    if task_id >= 2**63:
        raise KeyError()
    with db.transaction() as conn:
        _schema(conn)
        _reconcile(conn)
        row = conn.execute("SELECT series FROM task_occurrences WHERE task_id=?", (task_id,)).fetchone()
        if row:
            return jsonify(series=row["series"])
        task = conn.execute(mobile_reminders._SELECT + " WHERE t.id=? AND t.done=0 AND p.task_id IS NULL", (task_id,)).fetchone()
        return jsonify(series=None, task={"id": task["id"], "text": task["text"], "due": task["due"],
                                          "version": mobile_reminders._version(task)} if task else None)


@blueprint.route("/api/repeats/<uuid:identity>", methods=["GET", "POST"])
def detail(identity):
    with db.transaction() as conn:
        _schema(conn)
        _reconcile(conn)
        if request.method == "POST":
            return jsonify(_edit(conn, str(identity), _body()))
        item = _series(conn, str(identity))
        before = request.args.get("before", "2147483647")
        if not before.isascii() or not before.isdigit() or len(before) > 10:
            raise ValueError("Проверьте страницу истории.")
        history = conn.execute("""SELECT number,due,steps,checked,state,finished_at FROM task_occurrences
            WHERE series=? AND state!='open' AND number<? ORDER BY number DESC LIMIT 31""",
                               (str(identity), int(before))).fetchall()
        item["history"] = [{**dict(row), "steps": json.loads(row["steps"]), "checked": json.loads(row["checked"])} for row in history[:30]]
        item["before"] = history[29]["number"] if len(history) > 30 else None
        return jsonify(item)


@blueprint.post("/api/repeats/action")
def change_occurrence():
    return jsonify(act(_body()))
