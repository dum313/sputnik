"""Сохранение выделенного в macOS текста в задачу текущего профиля."""

from __future__ import annotations

if __name__ == "__main__":
    from scripts.install_update_agent import guard_python_entry
    guard_python_entry(__file__)

import json
import os
import re
import sys
import uuid
from datetime import datetime
from urllib.parse import urlsplit

import config  # Загрузить настройки профиля перед импортом хранилищ.
import db
import repo_tasks
import tasks_planner
import utils


def source_link(value):
    if not isinstance(value, str) or len(value) > 8192 or re.search(r"[\s\x00-\x1f\x7f]", value):
        return ""
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
            return value
        if parts.scheme.lower() == "message" and (parts.netloc or parts.path):
            return value
    except ValueError:
        pass
    return ""


def save_capture(selection, annotation="", source_url="", *, request_id):
    if not isinstance(selection, str) or not selection.strip() or len(selection) > 65536:
        raise ValueError("Выделите от 1 до 65 536 знаков текста.")
    if not isinstance(annotation, str) or len(annotation) > 1000:
        raise ValueError("Сократите подпись до 1 000 знаков.")
    try:
        request_id = str(uuid.UUID(request_id))
    except (TypeError, AttributeError, ValueError):
        raise ValueError("Некорректный идентификатор сохранения.") from None

    # Префикс позволяет разобрать и подпись, и отдельное «завтра в 10:00» теми же правилами.
    prefix = "Выделение"
    draft = tasks_planner.preview_quick_task(f"{prefix} {annotation.strip()}")
    if draft["clarification"]:
        raise ValueError(draft["clarification"])
    title = draft["text"].removeprefix(prefix).strip()
    title = title or " ".join(selection.split())[:120]
    due = draft["due"]
    if due:
        if len(due) == 10:
            due += " 09:00"
        if datetime.fromisoformat(due) <= utils.krasnoyarsk_now().replace(tzinfo=None):
            raise ValueError("Этот срок уже прошёл. Введите будущее время, например «сегодня в 20:30», или уберите срок.")

    link = source_link(source_url) or source_link(selection.strip())
    with db.transaction() as conn:
        task = repo_tasks.add_task(title, due, request_id="capture-" + request_id, conn=conn)
        conn.execute("INSERT INTO capture_sources(task_id, selection, source_url) VALUES (?, ?, ?) "
                     "ON CONFLICT(task_id) DO NOTHING", (task["id"], selection, link))
        row = conn.execute("SELECT selection,source_url FROM capture_sources WHERE task_id=?", (task["id"],)).fetchone()
        if row["selection"] != selection or row["source_url"] != link:
            raise ValueError("Этот запрос уже сохранил другой фрагмент.")
    return task


def task_capture(task_id):
    row = db.get_connection().execute(
        "SELECT selection, source_url FROM capture_sources WHERE task_id=?", (task_id,)
    ).fetchone()
    return {"selection": row["selection"], "source_url": source_link(row["source_url"])} if row else None


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            raise ValueError("Выделение слишком большое.")
        payload = json.loads(raw)
        if payload.get("kind") == "inbox":
            import inbox
            inbox.add(payload["request_id"], payload["selection"], source="selection",
                      annotation=payload.get("annotation", ""), source_url=source_link(payload.get("source_url")))
            due = None
        else:
            task = save_capture(payload["selection"], payload["annotation"], payload["source_url"],
                                request_id=payload["request_id"])
            due = task["due"]
        print(json.dumps({"ok": True, "due": due}, ensure_ascii=False))
        return 0
    except ValueError as exc:
        message = str(exc) if type(exc) is ValueError else "Не удалось прочитать запрос."
    except (KeyError, TypeError):
        message = "Не удалось прочитать запрос."
    except Exception:
        message = "Не удалось сохранить в профиль Спутника. Откройте программу и повторите."
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
