"""Три ближайших действия на домашнем экране привязанного телефона."""

from datetime import datetime

import db
import google_calendar
import local_agenda
import meeting_brief
import mobile_reminders
import utils


def _title(value):
    return " ".join(value.split())[:120]


def _meeting(now):
    if not local_agenda.configured() and not google_calendar.status()["connected"]:
        return None, "unconfigured"
    try:
        source, event = meeting_brief.select_event()
        if event is None:
            return None, "ready"
        stamp = datetime.fromisoformat(event["start"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=now.tzinfo)
        return {"id": event["id"], "source": source, "title": _title(event["title"]),
                "at": int(stamp.timestamp())}, "ready"
    except (google_calendar.CalendarError, ValueError, OSError, ImportError):
        return None, "unavailable"


def snapshot():
    now = utils.krasnoyarsk_now()
    stamp = int(now.timestamp())
    meeting, calendar = _meeting(now)
    best = {}
    rows = db.get_connection().execute("""
        SELECT t.id, t.text, t.due, p.source_key FROM tasks AS t
        LEFT JOIN pledge_tracking AS p ON p.task_id=t.id
        WHERE t.done=0 AND COALESCE(p.received, 0)=0
    """)
    for row in rows:
        at = mobile_reminders._due_at(row["due"], now.tzinfo)
        if row["source_key"] is not None:
            if at is None or at >= stamp:
                continue
            kind = "pledge"
        else:
            kind = "task"
        # Сначала самое раннее дело со сроком. При равенстве — старейшая запись.
        key = (at is None, at or 0, row["id"])
        if kind not in best or key < best[kind][0]:
            best[kind] = key, {"id": str(row["id"]), "title": _title(row["text"]), "at": at}
    return {"updated_at": stamp, "calendar": calendar, "meeting": meeting,
            "task": best["task"][1] if "task" in best else None,
            "pledge": best["pledge"][1] if "pledge" in best else None}
