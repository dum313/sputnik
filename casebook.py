"""Дела владельца: ближайший шаг, ожидаемый ответ и история выбранных источников."""
from __future__ import annotations

import hashlib
import json
import unicodedata
import uuid

from flask import Blueprint, jsonify, request

import attachments_inbox
import db
import diary_pledges
import handoff
import inbox
import utils

blueprint = Blueprint("casebook", __name__)


def _schema(c):
    c.execute("""CREATE TABLE IF NOT EXISTS casebook (
        seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, title TEXT NOT NULL, folded TEXT NOT NULL,
        next_step TEXT NOT NULL DEFAULT '', waiting TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 1)""")
    c.execute("""CREATE TABLE IF NOT EXISTS case_events (
        seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, case_id TEXT NOT NULL REFERENCES casebook(id),
        kind TEXT NOT NULL, title TEXT NOT NULL, data TEXT NOT NULL, stamp TEXT NOT NULL,
        signature TEXT NOT NULL, ref_key TEXT, removed INTEGER NOT NULL DEFAULT 0)""")
    c.execute("""CREATE INDEX IF NOT EXISTS case_question_order ON case_events(case_id,seq)
                 WHERE kind='question'""")
    c.execute("CREATE INDEX IF NOT EXISTS case_events_order ON case_events(case_id,seq)")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS case_ref ON case_events(case_id,ref_key) WHERE removed=0")


def _fold(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().replace("ё", "е").split())


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Некорректный идентификатор.") from None


def _text(value, maximum, empty=False):
    if not isinstance(value, str) or len(value) > maximum or "\0" in value or (not empty and not value.strip()):
        raise ValueError(f"Введите текст длиной до {maximum} знаков.")
    return value.strip()


def _body():
    if request.content_length is not None and request.content_length > 96 * 1024:
        raise ValueError("Слишком длинная запись.")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ValueError("Ожидается запись.")
    return body


def _cursor():
    before = request.args.get("before", "")
    if before and (len(before) > 19 or not before.isascii() or not before.isdecimal() or not 0 < int(before) < 2**63):
        raise ValueError("Некорректная страница.")
    return int(before) if before else 2**63 - 1


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Conflict(ValueError):
    pass


@blueprint.errorhandler(ValueError)
def invalid(error):
    return jsonify(error=str(error)), 409 if isinstance(error, Conflict) else 400


@blueprint.errorhandler(LookupError)
def missing(error):
    return jsonify(error=str(error) or "Источник недоступен."), 404


def _case(c, identity):
    row = c.execute("SELECT id,title,next_step,waiting,version FROM casebook WHERE id=?", (str(identity),)).fetchone()
    if not row:
        raise LookupError("Дело не найдено.")
    return dict(row)


def _page(rows):
    return {"items": [dict(row) for row in rows[:30]], "before": rows[29]["seq"] if len(rows) > 30 else None}


@blueprint.route("/api/cases", methods=["GET", "POST"])
def collection():
    if request.method == "GET":
        query = _fold(_text(request.args.get("q", ""), 200, empty=True))
        before = _cursor()
        with db.transaction() as c:
            _schema(c)
            rows = c.execute("""SELECT seq,id,title,next_step,waiting FROM casebook
                WHERE seq<? AND instr(folded,?)>0 ORDER BY seq DESC LIMIT 31""", (before, query)).fetchall()
        return jsonify(_page(rows))
    body = _body()
    identity = _uuid(body.get("request_id"))
    title = _text(body.get("title"), 150)
    with db.transaction() as c:
        _schema(c)
        c.execute("""INSERT INTO casebook(id,title,folded) VALUES (?,?,?)
                     ON CONFLICT(id) DO NOTHING""", (identity,title,_fold(title)))
        item = _case(c, identity)
        if title != item["title"]:
            raise Conflict("Этот запрос уже создал другое дело.")
        return jsonify(item)


def _source(context):
    if not isinstance(context, dict):
        raise ValueError("Выберите источник.")
    kind = context.get("kind")
    if kind == "inbox":
        return {"kind":kind, "id":_uuid(context.get("id"))}
    if kind == "quote":
        return {"kind":kind, "note":_text(context.get("note"), 255), "anchor":_text(context.get("anchor"),64)}
    if kind not in ("task", "attachment", "passage", "meeting"):
        raise ValueError("Такой источник нельзя прикрепить к делу.")
    return handoff._context(context)


def _resolve(ref):
    kind = ref["kind"]
    if kind == "inbox":
        try:
            item = inbox.get(ref["id"])
        except KeyError:
            raise LookupError("Входящее недоступно.") from None
        if item["source"] == "attachment":
            item["attachment"] = attachments_inbox.details(item["id"])
        if item["source"] == "voice":
            import voice_inbox
            item["voice"] = voice_inbox.details(item["id"])
        return (item["transcript"] or item["text"] or "Голосовая заметка")[:250], item
    if kind == "meeting":
        import google_calendar
        import meeting_brief
        try:
            _, event = meeting_brief.select_event(ref["id"], ref["source"])
        except (LookupError, ValueError, google_calendar.CalendarError):
            event = None
        if event:
            return event["title"], {key: event.get(key) for key in ("title", "start", "end", "all_day", "location")}
        if "saved_event" in ref:
            return ref["saved_event"]["title"], {**ref["saved_event"], "archived": True}
        raise LookupError("Календарь или встреча сейчас недоступны.")
    if kind == "quote":
        try:
            quote = diary_pledges.source(ref["note"], ref["anchor"])
        except OSError:
            raise LookupError("Реплика изменилась или была удалена.") from None
        return quote["quote"][:250], quote
    return handoff._resolve(ref)


def _questions(c, identity, before=2**63 - 1):
    rows = c.execute("""SELECT q.seq,q.id,q.data FROM case_events q
        WHERE q.case_id=? AND q.kind='question' AND q.seq<? AND NOT EXISTS (
            SELECT 1 FROM case_events a WHERE a.case_id=q.case_id AND a.ref_key='answer:' || q.id AND a.removed=0
        ) ORDER BY q.seq DESC LIMIT 31""", (str(identity), before)).fetchall()
    page = _page(rows)
    for question in page["items"]:
        question["text"] = json.loads(question.pop("data"))["text"]
    return page


@blueprint.get("/api/cases/<uuid:identity>/questions")
def questions(identity):
    before = _cursor()
    with db.transaction() as c:
        _schema(c)
        _case(c, identity)
        return jsonify(_questions(c, identity, before))


@blueprint.get("/api/cases/<uuid:identity>")
def detail(identity):
    before = _cursor()
    with db.transaction() as c:
        _schema(c)
        item = _case(c, identity)
        rows = c.execute("""SELECT seq,id,kind,title,data,stamp FROM case_events
            WHERE case_id=? AND removed=0 AND seq<? ORDER BY seq DESC LIMIT 31""",
                         (str(identity),before)).fetchall()
        page = _page(rows)
        for event in page["items"]:
            data = event["data"] = json.loads(event["data"])
            if event["kind"] == "source" and data["kind"] == "task":
                live = c.execute("""SELECT t.text,t.due,t.done,p.received FROM tasks t
                    LEFT JOIN pledge_tracking p ON p.task_id=t.id WHERE t.id=?""", (data["id"],)).fetchone()
                event["task"] = dict(live) if live else None
            if event["kind"] == "source" and data["kind"] in ("inbox", "attachment"):
                try:
                    tasks = inbox._get(c, data["id"])["tasks"]
                except KeyError:
                    tasks = []
                event["related_tasks"] = [
                    task for task in tasks if task["text"]
                    and (data["kind"] == "inbox" or not task["page"] or task["page"] == data["page"])
                ]
        return jsonify(case=item, history=page, questions=_questions(c, identity))


def _prior(c, event_id, case_id, signature):
    old = c.execute("SELECT case_id,signature FROM case_events WHERE id=?", (event_id,)).fetchone()
    if old and (old["case_id"] != case_id or old["signature"] != signature):
        raise Conflict("Под этим номером уже есть другая запись.")
    return old is not None


@blueprint.post("/api/cases/<uuid:identity>/events")
def append_event(identity):
    body = _body()
    case_id, event_id = str(identity), _uuid(body.get("request_id"))
    kind = body.get("kind")
    revision, ref_key = None, None
    if kind == "source":
        data = _source(body.get("source"))
        # Подсветка меняется в зависимости от запроса, но абзац остаётся тем же.
        ref_key = _json({k:v for k,v in data.items() if k != "highlights"})
    elif kind == "answer":
        question_id = _uuid(body.get("question_id"))
        data = {"question_id": question_id, "text": _text(body.get("text"), 4000)}
        ref_key = "answer:" + question_id
    elif kind in ("note", "result", "question"):
        data = {"text": _text(body.get("text"), 4000)}
    elif kind == "status":
        data = {k:_text(body.get(k), 500, empty=True) for k in ("next_step", "waiting")}
        revision = body.get("version")
        if type(revision) is not int:
            raise ValueError("Обновите карточку и повторите изменение.")
    else:
        raise ValueError("Выберите действие.")
    signature = hashlib.sha256(_json([kind,data,revision]).encode()).hexdigest()
    with db.transaction() as c:
        _schema(c)
        _case(c, identity)
        if _prior(c,event_id,case_id,signature):
            return jsonify(ok=True)
        if kind == "source" and c.execute("SELECT 1 FROM case_events WHERE case_id=? AND ref_key=? AND removed=0",
                                 (case_id,ref_key)).fetchone():
            return jsonify(ok=True)
    title = ""
    if kind == "source":
        title, record = _resolve(data)
        if data["kind"] == "meeting":
            data["saved_event"] = record
    with db.transaction() as c:
        if _prior(c,event_id,case_id,signature):
            return jsonify(ok=True)
        if kind == "answer":
            question = c.execute("SELECT data FROM case_events WHERE case_id=? AND id=? AND kind='question'",
                                 (case_id, question_id)).fetchone()
            if not question:
                raise LookupError("Вопрос в этом деле не найден.")
            prior_answer = c.execute("SELECT signature FROM case_events WHERE case_id=? AND ref_key=? AND removed=0",
                                     (case_id, ref_key)).fetchone()
            if prior_answer:
                if prior_answer["signature"] == signature:
                    return jsonify(ok=True)
                raise Conflict("Вопрос уже закрыт. Обновите карточку, чтобы прочитать ответ.")
            title = json.loads(question["data"])["text"]
        if kind == "status":
            if c.execute("UPDATE casebook SET next_step=?,waiting=?,version=version+1 WHERE id=? AND version=?",
                         (data["next_step"],data["waiting"],case_id,revision)).rowcount != 1:
                raise Conflict("Состояние дела изменилось на другом устройстве. Обновите карточку.")
        c.execute("""INSERT INTO case_events(id,case_id,kind,title,data,stamp,signature,ref_key) VALUES (?,?,?,?,?,?,?,?)
                     ON CONFLICT(case_id,ref_key) WHERE removed=0 DO NOTHING""",
                  (event_id,case_id,kind,title,_json(data),utils.krasnoyarsk_now().isoformat(timespec="seconds"),signature,ref_key))
    return jsonify(ok=True)


@blueprint.route("/api/cases/<uuid:identity>/sources/<uuid:event_id>", methods=["GET", "DELETE"])
def linked_source(identity, event_id):
    with db.transaction() as c:
        _schema(c)
        row = c.execute("SELECT data FROM case_events WHERE id=? AND case_id=? AND kind='source' AND removed=0",
                        (str(event_id),str(identity))).fetchone()
        if not row:
            raise LookupError("Эта связь больше не существует.")
        if request.method == "DELETE":
            c.execute("UPDATE case_events SET removed=1 WHERE id=?", (str(event_id),))
            return jsonify(ok=True)
    ref = json.loads(row["data"])
    _, record = _resolve(ref)
    return jsonify(source=ref, record=record)
