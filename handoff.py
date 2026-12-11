"""Продолжение работы между локальным кабинетом и привязанным телефоном."""
from __future__ import annotations

import hashlib
import json
import re
import uuid

from flask import Blueprint, jsonify, request

import agent_core
import db
import inbox
import repo_clients
import repo_finance
import repo_goals
import repo_tasks
import utils

blueprint = Blueprint("handoff", __name__)
_RECORDS = {"task": repo_tasks.get_task, "client": repo_clients.get_client,
            "goal": repo_goals.get_goal, "finance": repo_finance.get_transaction}


def _side():
    return "android" if request.environ.get("sputnik.paired_device") is True else "mac"


def _table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS device_handoffs (
        seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, recipient TEXT NOT NULL,
        digest TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL, payload TEXT,
        created_at TEXT NOT NULL)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS device_handoffs_receiver ON device_handoffs(recipient,seq)
                    WHERE payload IS NOT NULL""")


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Проверьте идентификатор записи.") from None


def _integer(value, low=1, high=2**63-1):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Проверьте номер записи.")
    return value


def _text(value, maximum, empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()) or "\0" in value:
        raise ValueError("Проверьте содержимое передачи.")
    return value


def _context(body):
    if not isinstance(body, dict):
        raise ValueError("Выберите карточку, фрагмент или черновик.")
    kind = _text(body.get("kind"), 20)
    if kind in _RECORDS:
        return {"kind": kind, "id": _integer(body.get("id"))}
    if kind == "meeting":
        source = body.get("source")
        if source not in ("local", "google"):
            raise ValueError("Проверьте календарь встречи.")
        return {"kind": kind, "id": _text(body.get("id"), 1024), "source": source}
    if kind == "passage":
        source = _text(body.get("source_id"), 64)
        if not re.fullmatch("[0-9a-f]{64}", source):
            raise ValueError("Проверьте источник документа.")
        position = _integer(body.get("position"), high=2**31-1)
        ranges = body.get("highlights", [])
        if not isinstance(ranges, list) or len(ranges) > 4096:
            raise ValueError("Проверьте выделение в документе.")
        previous = 0
        for pair in ranges:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("Проверьте выделение в документе.")
            start = _integer(pair[0], low=previous)
            previous = _integer(pair[1], low=start + 1)
        return {"kind": kind, "source_id": source, "position": position, "highlights": ranges}
    if kind == "attachment":
        return {"kind": kind, "id": _uuid(body.get("id")), "page": _integer(body.get("page"), high=2**31-1)}
    if kind == "voice":
        identity = _uuid(body.get("id"))
        action, rows = body.get("action"), body.get("rows")
        if action not in ("task", "watch") or not isinstance(rows, list) or not 1 <= len(rows) <= 30:
            raise ValueError("Проверьте черновик голосовой заметки.")
        checked = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get("selected")) is not bool:
                raise ValueError("Проверьте выбранные строки черновика.")
            index = row.get("index")
            if index is not None:
                index = _integer(index, low=0, high=29)
            due = _text(row.get("due"), 16, empty=True)
            if due and not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", due):
                raise ValueError("Проверьте срок в черновике.")
            checked.append({"index": index, "title": _text(row.get("title"), 500, empty=True),
                            "due": due, "selected": row["selected"]})
        indexes = [r["index"] for r in checked]
        if len(set(indexes)) != len(indexes) or (None in indexes and len(rows) != 1):
            raise ValueError("Проверьте строки черновика.")
        return {"kind": kind, "id": identity, "action": action, "rows": checked}
    raise ValueError("Такой вид передачи не поддерживается.")


def _resolve(context):
    kind = context["kind"]
    if kind == "passage":
        passage = agent_core.document_passage(context["source_id"], context["position"])
        if not passage:
            raise LookupError("Файл изменён или недоступен. Найдите нужное место ещё раз.")
        return passage["path"] + " · " + passage["label"], {"path": passage["path"]}
    if kind == "attachment":
        import attachments_inbox
        meta = attachments_inbox.details(context["id"])
        if not meta or context["page"] > max(1, meta["page_count"]):
            raise LookupError("Эта страница вложения недоступна.")
        name = inbox.get(context["id"])["text"]
        return name + " · стр. " + str(context["page"]), {"name": name}
    if kind == "voice":
        try:
            item = inbox.get(context["id"])
        except KeyError:
            item = None
        if not item or item["source"] != "voice":
            raise LookupError("Голосовая заметка недоступна.")
        import voice_inbox
        item["voice"] = voice_inbox.details(context["id"])
        return "Черновик · " + (item["transcript"] or "Голосовая заметка")[:100], item
    if kind == "meeting":
        import meeting_brief
        import google_calendar
        try:
            _, event = meeting_brief.select_event(context["id"], context["source"])
        except (LookupError, ValueError, google_calendar.CalendarError):
            event = None
        if not event:
            raise LookupError("Календарь или встреча сейчас недоступны.")
        return event["title"], None
    record = _RECORDS[kind](context["id"])
    if not record:
        raise LookupError("Карточка недоступна.")
    label = record.get("text") or record.get("name") or record.get("title") or record.get("note") or record.get("category")
    return label or "Карточка", record


@blueprint.route("/api/handoffs", methods=["GET", "POST"])
def collection():
    side = _side()
    if request.method == "GET":
        before = request.args.get("before")
        if before is not None and (not re.fullmatch(r"[0-9]{1,19}", before) or not 0 < int(before) < 2**63):
            return jsonify(error="Проверьте номер страницы."), 400
        with db.transaction() as conn:
            _table(conn)
            rows = conn.execute("""SELECT seq,id,kind,label,created_at FROM device_handoffs
                WHERE recipient=? AND seq<? AND payload IS NOT NULL ORDER BY seq DESC LIMIT 31""",
                (side, int(before) if before else 2**63-1)).fetchall()
        return jsonify(side=side, items=[dict(row) for row in rows[:30]],
                       before=rows[29]["seq"] if len(rows) > 30 else None)
    recipient = "mac" if side == "android" else "android"
    if request.content_length is not None and request.content_length > 128*1024:
        return jsonify(error="Слишком большой черновик."), 413
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError("Проверьте содержимое передачи.")
        identity = _uuid(body.get("request_id"))
        context = _context(body.get("context"))
        payload = json.dumps(context, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with db.transaction() as conn:
            _table(conn)
            old = conn.execute("SELECT digest,recipient FROM device_handoffs WHERE id=?", (identity,)).fetchone()
        if old is None:
            label, _ = _resolve(context)
            with db.transaction() as conn:
                conn.execute("""INSERT INTO device_handoffs(id,recipient,digest,kind,label,payload,created_at)
                                VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                             (identity, recipient, digest, context["kind"], label[:250], payload, utils.krasnoyarsk_now().isoformat()))
                old = conn.execute("SELECT digest,recipient FROM device_handoffs WHERE id=?", (identity,)).fetchone()
        if old["digest"] != digest or old["recipient"] != recipient:
            return jsonify(error="Под этим номером уже сохранена другая передача."), 409
        return jsonify(id=identity, recipient=recipient)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except LookupError as error:
        return jsonify(error=str(error)), 404


@blueprint.route("/api/handoffs/<uuid:identity>", methods=["GET", "DELETE"])
def detail(identity):
    with db.transaction() as conn:
        _table(conn)
        where = (str(identity), _side())
        row = conn.execute("SELECT payload FROM device_handoffs WHERE id=? AND recipient=?", where).fetchone()
        if row is None:
            return jsonify(error="Передача не найдена."), 404
        if request.method == "DELETE":
            conn.execute("UPDATE device_handoffs SET label='',payload=NULL WHERE id=? AND recipient=?", where)
            return jsonify(ok=True)
    if row["payload"] is None:
        return jsonify(error="Передача уже убрана."), 404
    context = json.loads(row["payload"])
    try:
        _, record = _resolve(context)
    except LookupError as error:
        return jsonify(error=str(error)), 404
    return jsonify(context=context, record=record)
