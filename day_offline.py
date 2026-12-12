"""Снимок рабочего дня для привязанного телефона и доставка отложенных действий."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import re
import json

import agent_core
import db
import document_index
import google_calendar
import inbox
import local_agenda
import meeting_brief
from mobile_companion import MobileError
import mobile_reminders
import recurrence
import utils


def _documents(rows):
    return [{"id": row["source_id"], "title": row["path"][:400],
             "label": row["label"][:120]} for row in rows]


def _meetings():
    provider, source = (local_agenda, "local") if local_agenda.configured() else (google_calendar, "google")
    if source == "google" and not google_calendar.status()["connected"]:
        return "unconfigured", []
    try:
        events = provider.list_upcoming(7)
        items = []
        for event in events:
            if not event.get("id") or event.get("all_day"):
                continue
            brief = meeting_brief.prepare_event(source, event)
            items.append({
                "id": event["id"], "source": source, "start": event["start"], "title": event["title"][:300],
                "location": (event.get("location") or "")[:300],
                "questions": [q["quote"][:500] for q in brief.get("questions", [])],
                "agreements": [p["quote"][:500] for p in brief.get("agreements", []) if not p["closed"]],
                "tasks": [t["text"][:300] for t in brief.get("tasks", [])],
                "documents": _documents(brief.get("documents", [])),
            })
            if len(items) == 3:
                break
        return "ready", items
    except (google_calendar.CalendarError, ValueError, OSError, ImportError):
        return "unavailable", []


def snapshot():
    recurrence.reconcile_profile()
    now = utils.krasnoyarsk_now()
    end = (now.date() + timedelta(days=1)).isoformat()
    rows = db.get_connection().execute(mobile_reminders._SELECT + """
        WHERE t.done=0 AND COALESCE(p.received,0)=0 AND (COALESCE(t.due,'')='' OR t.due<?)
        ORDER BY (COALESCE(t.due,'')=''),t.due,t.id LIMIT 201""", (end,)).fetchall()
    repeats = recurrence.day_data(db.get_connection(), [row["id"] for row in rows[:200]])
    tasks, size = [], 0
    for row in rows[:200]:
        item = {"id": f"task:{row['id']}", "title": row["text"][:300], "due": row["due"] or "",
                "version": mobile_reminders._version(row)}
        if row["id"] in repeats:
            item["repeat"] = repeats[row["id"]]
        size += len(json.dumps(item, ensure_ascii=False).encode()) + 2
        if size > 480 * 1024:
            break
        tasks.append(item)
    return {"date": now.date().isoformat(), "updated_at": now.isoformat(timespec="seconds"),
            "more_tasks": len(tasks) < len(rows), "tasks": tasks}


def _material(token, first):
    if (not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token)
            or type(first) is not int or not 1 <= first <= 2**31-1):
        raise MobileError("Проверьте выбранный материал.")
    index = agent_core._active_index()
    if not index or not agent_core._is_current(index, token):
        raise MobileError("Материал изменился. Выберите актуальную версию.", 409)
    with document_index.connection(Path(agent_core.KNOW_DIR) / "documents.sqlite3") as conn:
        doc = conn.execute("SELECT path,first_row,last_row FROM documents WHERE token=?", (token,)).fetchone()
        if not doc or first > doc["last_row"]-doc["first_row"]+1:
            raise MobileError("Материал не найден.", 404)
        start = doc["first_row"] + first - 1
        rows = conn.execute("""SELECT label, original FROM passages WHERE rowid>=?
            AND rowid<=? AND token=? ORDER BY rowid LIMIT 16""", (start, doc["last_row"], token)).fetchall()
    if not rows or not agent_core._is_current(index, token):
        raise MobileError("Материал изменился. Выберите актуальную версию.", 409)
    more = start + len(rows) <= doc["last_row"]
    return {"title": doc["path"], "parts": [dict(row) for row in rows],
            "next": first + len(rows) if more else None}


def action(body):
    operation = body.get("action")
    if operation == "meetings":
        status, items = _meetings()
        return {"calendar": status, "meetings": items, "updated_at": utils.krasnoyarsk_now().isoformat(timespec="seconds")}
    if operation in ("repeat_checks", "repeat_skip", "repeat_done"):
        try:
            return recurrence.act(body)
        except recurrence.Conflict as exc:
            raise MobileError(str(exc), 409) from None
        except ValueError as exc:
            raise MobileError(str(exc)) from None
    if operation == "done":
        return mobile_reminders.apply_action(body, allow_undated=True)
    if operation == "attachments":
        import attachments_inbox
        attachments_inbox.resume()
        rows = db.get_connection().execute("""SELECT id,name,mime,page_count FROM inbox_attachments
                                               ORDER BY rowid DESC LIMIT 40""")
        return {"items": [dict(row) for row in rows]}
    if operation == "material":
        return _material(body.get("id"), body.get("first", 1))
    if operation == "search":
        query = body.get("query")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:
            raise MobileError("Введите слово из названия или текста.")
        return {"documents": _documents(agent_core.search_index(query, 12, locations=True))}
    if operation == "note":
        try:
            when = datetime.fromisoformat(body.get("captured_at", ""))
            title, text = body.get("meeting", ""), body.get("text")
            if (when.tzinfo is None or not isinstance(title, str) or len(title) > 350
                    or not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000):
                raise ValueError()
            item = inbox.add(body.get("request_id"), text, source="android", captured_at=when,
                             annotation=f"Итог встречи · {title}" if title else "Итог дня")
            return {"ok": True, "id": item["id"]}
        except inbox.Conflict as exc:
            raise MobileError("Эта запись уже доставлена с другим содержимым.", 409) from exc
        except (ValueError, TypeError, OverflowError):
            raise MobileError("Проверьте текст и время записи.") from None
    raise MobileError("Неизвестное действие с планом дня.")
