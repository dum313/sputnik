"""Общие входящие текущего профиля. Исходник, решение и задачи связаны в SQLite."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from contextlib import nullcontext
from datetime import datetime, time

import db
import repo_tasks
import utils
from quick_capture import source_link


class Conflict(ValueError):
    pass


def _schema(conn):
    # Добавочные таблицы не меняют формат задач и читаются независимо от версии клиента.
    conn.execute("""CREATE TABLE IF NOT EXISTS inbox_entries (
        seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
        text TEXT NOT NULL, annotation TEXT NOT NULL, source_url TEXT NOT NULL,
        captured_at TEXT NOT NULL, transcript TEXT NOT NULL DEFAULT '',
        suggestions TEXT NOT NULL DEFAULT '[]', reviewed_at TEXT,
        decision TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS inbox_by_state ON inbox_entries((reviewed_at IS NULL), seq)")
    conn.execute("""CREATE TABLE IF NOT EXISTS inbox_tasks (
        entry_id TEXT NOT NULL REFERENCES inbox_entries(id), position INTEGER NOT NULL,
        task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL, title TEXT NOT NULL, due TEXT, draft_index INTEGER,
        PRIMARY KEY(entry_id, position), UNIQUE(entry_id, draft_index))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS intake_confirmations (
        entry_id TEXT NOT NULL, position INTEGER NOT NULL, candidate TEXT NOT NULL,
        page INTEGER NOT NULL, quote TEXT NOT NULL, signature TEXT NOT NULL,
        PRIMARY KEY(entry_id, candidate), UNIQUE(entry_id, position),
        FOREIGN KEY(entry_id, position) REFERENCES inbox_tasks(entry_id, position))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS inbox_decisions (
        entry_id TEXT NOT NULL REFERENCES inbox_entries(id), signature TEXT NOT NULL,
        decided_at TEXT NOT NULL, action TEXT NOT NULL,
        PRIMARY KEY(entry_id,signature))""")


def _identity(value):
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError):
        raise ValueError("Некорректный идентификатор входящего.") from None


def _text(value, limit, message):
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError(message)
    return value.strip()


def capture_link(url, text):
    if url:
        safe = source_link(url)
        if not safe:
            raise ValueError("Введите ссылку на страницу или письмо.")
        return safe
    for match in re.finditer(r"https?://[^\s<>\"«»]+", text, re.I):
        safe = source_link(match.group().rstrip(".,;:!?)]}"))
        if safe:
            return safe
    return ""


def _entry(conn, row):
    if row is None:
        raise KeyError("Входящее не найдено.")
    result = dict(row)
    result["history"] = [dict(step) for step in conn.execute(
        "SELECT decided_at,action FROM inbox_decisions WHERE entry_id=? ORDER BY rowid", (row["id"],))]
    result["suggestions"] = json.loads(result["suggestions"])
    result["tasks"] = [dict(task) for task in conn.execute(
        """SELECT it.task_id AS id, it.title, it.draft_index, it.due AS confirmed_due, t.text, t.due,
            t.done, p.received, ic.quote, ic.page
            FROM inbox_tasks it LEFT JOIN tasks t ON t.id=it.task_id
            LEFT JOIN intake_confirmations ic ON ic.entry_id=it.entry_id AND ic.position=it.position
            LEFT JOIN pledge_tracking p ON p.task_id=t.id
            WHERE it.entry_id=? ORDER BY it.position""", (row["id"],))]
    return result


def _get(conn, identity):
    return _entry(conn, conn.execute("SELECT * FROM inbox_entries WHERE id=?", (identity,)).fetchone())


def get(identity):
    with db.transaction() as conn:
        _schema(conn)
        return _get(conn, _identity(identity))


def add(request_id, text, *, source, captured_at=None, source_url="", annotation="", suggestions=(), conn=None):
    identity = _identity(request_id)
    if source not in {"mac", "selection", "android", "voice", "attachment", "cabinet"}:
        raise ValueError("Неизвестный источник.")
    text = _text(text, 65536, "Сократите текст до 65 536 знаков.")
    if not text and source != "voice":
        raise ValueError("Введите текст входящего.")
    annotation = _text(annotation, 1000, "Сократите комментарий до 1 000 знаков.")
    link = capture_link(source_url, text)
    stamp = captured_at or utils.krasnoyarsk_now()
    if isinstance(stamp, str):
        stamp = datetime.fromisoformat(stamp)
    if not isinstance(stamp, datetime) or stamp.tzinfo is None:
        raise ValueError("Проверьте время создания входящего.")
    stamp = stamp.astimezone(utils.krasnoyarsk_now().tzinfo).isoformat()
    with (nullcontext(conn) if conn is not None else db.transaction()) as c:
        _schema(c)
        old = c.execute("SELECT * FROM inbox_entries WHERE id=?", (identity,)).fetchone()
        if old is not None:
            if ((old["source"], old["text"], old["annotation"], old["source_url"]) !=
                    (source, text, annotation, link) or (captured_at and old["captured_at"] != stamp)):
                raise Conflict("Под этим идентификатором уже сохранено другое входящее.")
            return _entry(c, old)
        c.execute("""INSERT INTO inbox_entries(id,source,text,annotation,source_url,captured_at,suggestions)
                     VALUES (?,?,?,?,?,?,?)""",
                  (identity, source, text, annotation, link, stamp, json.dumps(suggestions, ensure_ascii=False)))
        return _get(c, identity)


def set_transcript(identity, text, suggestions, conn=None):
    identity = _identity(identity)
    text = _text(text, 200000, "Расшифровка слишком длинная.")
    with (nullcontext(conn) if conn is not None else db.transaction()) as c:
        _schema(c)
        result = c.execute("UPDATE inbox_entries SET transcript=?, suggestions=? WHERE id=? AND source='voice'",
                           (text, json.dumps(suggestions, ensure_ascii=False), identity))
        if result.rowcount != 1:
            raise KeyError("Голосовое входящее не найдено.")


def list_page(state="open", before=None):
    if state not in ("open", "reviewed"):
        raise ValueError("Неизвестный фильтр входящих.")
    bound = 2**63 - 1
    if before is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", str(before)) or int(before) >= bound:
            raise ValueError("Проверьте номер страницы.")
        bound = int(before)
    with db.transaction() as conn:
        _schema(conn)
        rows = conn.execute("""SELECT * FROM inbox_entries WHERE (reviewed_at IS NULL)=? AND seq<?
                               ORDER BY seq DESC LIMIT 31""", (state == "open", bound)).fetchall()
        return {"items": [_entry(conn, r) for r in rows[:30]], "before": rows[29]["seq"] if len(rows) > 30 else None}


def _tasks(action, items):
    if action not in ("archive", "task", "watch") or not isinstance(items, list):
        raise ValueError("Выберите действие с входящим.")
    if action == "archive" and len(items) == 0:
        return []
    if action == "archive" or not 1 <= len(items) <= 30 or (action == "watch" and len(items) != 1):
        raise ValueError("Выберите задачи для подтверждения.")
    result = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Проверьте черновик задачи.")
        title = _text(item.get("title"), 500, "Сократите название задачи до 500 знаков.")
        if not title:
            raise ValueError("Введите название задачи.")
        due = item.get("due")
        if due in ("", None):
            due = None
        elif not isinstance(due, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d)?", due):
            raise ValueError("Проверьте срок задачи.")
        if due:
            due = due.replace("T", " ")
            try:
                datetime.fromisoformat(due)
            except ValueError:
                raise ValueError("Такой даты или времени нет.") from None
        if action == "watch" and not due:
            raise ValueError("Укажите, когда проверить результат.")
        index = item.get("draft_index")
        if index is not None and (type(index) is not int or index < 0 or index >= 1000):
            raise ValueError("Проверьте выбранный черновик.")
        result.append((title, due, index))
    indices = [index for _, _, index in result if index is not None]
    if len(set(indices)) != len(indices):
        raise ValueError("Черновик выбран дважды.")
    return result


def _create_review_task(conn, identity, position, action, title, due, index, original, link, now):
    if due:
        end = datetime.fromisoformat(due)
        if len(due) == 10:
            end = datetime.combine(end.date(), time(9) if action == "watch" else time.max)
            if action == "watch":
                due = end.strftime("%Y-%m-%d %H:%M")
        if end <= now.replace(tzinfo=None):
            raise ValueError("Выберите будущий срок.")
    key = f"inbox-{identity}-{position}"
    task = repo_tasks.add_task(title, due, request_id=key, conn=conn)
    conn.execute("INSERT INTO capture_sources(task_id,selection,source_url) VALUES (?,?,?)",
                 (task["id"], original, link))
    conn.execute("INSERT INTO inbox_tasks(entry_id,position,task_id,title,due,draft_index) VALUES (?,?,?,?,?,?)",
                 (identity, position, task["id"], title, due, index))
    if action == "watch":
        conn.execute("INSERT INTO pledge_tracking(source_key,task_id) VALUES (?,?)", (key, task["id"]))


def review(identity, action, tasks):
    identity = _identity(identity)
    selected = _tasks(action, tasks)
    digest = hashlib.sha256(json.dumps([action, selected], ensure_ascii=False).encode()).hexdigest()
    with db.transaction() as conn:
        _schema(conn)
        row = conn.execute("SELECT * FROM inbox_entries WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise KeyError("Входящее не найдено.")
        if conn.execute("SELECT 1 FROM inbox_decisions WHERE entry_id=? AND signature=?", (identity, digest)).fetchone():
            return _entry(conn, row)
        if row["reviewed_at"]:
            raise Conflict("Входящее уже разобрано. Откройте историю.")
        if selected and row["source"] == "voice" and not row["transcript"]:
            raise Conflict("Сначала дождитесь расшифровки.")
        now = utils.krasnoyarsk_now()
        original = row["transcript"] or row["text"]
        existing = conn.execute("SELECT position,draft_index FROM inbox_tasks WHERE entry_id=?", (identity,)).fetchall()
        taken = {task["draft_index"] for task in existing}
        count = len(json.loads(row["suggestions"]))
        for position, (title, due, index) in enumerate(selected, start=len(existing)):
            if index is not None:
                if index >= count or row["source"] != "voice":
                    raise ValueError("Черновик не найден в расшифровке.")
                if index in taken:
                    raise Conflict("Черновик уже подтверждён. Обновите входящие.")
                taken.add(index)
            _create_review_task(conn, identity, position, action, title, due, index, original, row["source_url"], now)
        conn.execute("INSERT INTO inbox_decisions VALUES (?,?,?,?)", (identity, digest, now.isoformat(), action))
        has_remaining = bool(selected) and any(index is not None for _, _, index in selected) and len(taken - {None}) < count
        if not has_remaining:
            conn.execute("UPDATE inbox_entries SET reviewed_at=?, decision=? WHERE id=?",
                         (now.isoformat(), action, identity))
        return _get(conn, identity)


def receive(identity, task_id):
    """Закрыть контроль договорённости вместе с соответствующей задачей плана."""
    identity = _identity(identity)
    with db.transaction() as conn:
        _schema(conn)
        row = conn.execute("""SELECT p.source_key,p.received FROM pledge_tracking p
                              JOIN inbox_tasks t ON t.task_id=p.task_id
                              WHERE t.entry_id=? AND t.task_id=?""", (identity, task_id)).fetchone()
        if row is None:
            raise KeyError("Договорённость не найдена.")
        if not row["received"]:
            stamp = utils.krasnoyarsk_now()
            repo_tasks.complete_task(task_id, conn=conn, activity_at=stamp.replace(tzinfo=None).isoformat(timespec="seconds"),
                                     activity_data={"source": "inbox"})
            conn.execute("UPDATE pledge_tracking SET received=1,revision=revision+1 WHERE source_key=?", (row["source_key"],))
            conn.execute("INSERT INTO inbox_decisions VALUES (?,?,?,?)",
                         (identity, f"receive-{task_id}", stamp.isoformat(), "received"))
        return _get(conn, identity)
