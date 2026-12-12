"""Сроки из общего плана Спутника и действия из уведомлений привязанного телефона."""

from datetime import datetime, timedelta
import hashlib
import json
import re
import uuid

import db
from mobile_companion import MobileError
import repo_tasks
import utils


PAGE_SIZE = 400
_MAX_ID = 2**63 - 1
_SELECT = """
    SELECT t.id,t.text,t.due,t.done,t.created_at,t.version,p.source_key,p.revision,p.received
    FROM tasks AS t LEFT JOIN pledge_tracking AS p ON p.task_id=t.id
"""


def _due_at(due, zone):
    if not due:
        return None
    try:
        stamp = datetime.fromisoformat(due)
        if len(due) == 10:
            stamp = stamp.replace(hour=9)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=zone)
        return int(stamp.timestamp())
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode("ascii")).hexdigest()


def _version(row):
    # Учитываем привязку и перенос срока в другом окне. Фоновая пометка
    # notified при срабатывании macOS не делает снимок устаревшим.
    return _fingerprint(tuple(row))


def snapshot(after=0):
    if not 0 <= after <= _MAX_ID:
        raise MobileError("Некорректная страница напоминаний.")
    import recurrence
    recurrence.reconcile_profile()
    now = utils.krasnoyarsk_now()
    start = (now.date() - timedelta(days=7)).isoformat()
    end = (now.date() + timedelta(days=31)).isoformat()
    # Запланированное обещание и его контроль представлены в кабинете одной
    # задачей. В телефон отправляем один срок, с тем же id при перепланировании.
    rows = db.get_connection().execute(_SELECT + """
        WHERE t.done=0 AND t.due>=? AND t.due<? AND t.id>?
        ORDER BY t.id LIMIT ?""", (start, end, after, PAGE_SIZE + 1)).fetchall()
    items = []
    for row in rows[:PAGE_SIZE]:
        due = _due_at(row["due"], now.tzinfo)
        if due is not None and not row["received"]:
            items.append({"id": f"task:{row['id']}", "kind": "pledge" if row["source_key"] else "task",
                          "title": row["text"][:180], "due_at": due, "version": _version(row)})
    return {"items": items, "next_after": rows[PAGE_SIZE - 1]["id"] if len(rows) > PAGE_SIZE else 0}


def apply_action(body, *, allow_undated=False):
    key, operation, expected = (body.get(field) for field in ("id", "action", "version"))
    match = re.fullmatch(r"task:([1-9][0-9]{0,18})", key) if isinstance(key, str) else None
    if not match or (task_id := int(match[1])) > _MAX_ID or operation not in ("done", "snooze"):
        raise MobileError("Неизвестная задача или действие.")
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise MobileError("Укажите версию напоминания.")
    try:
        request_id = str(uuid.UUID(body.get("request_id")))
    except (TypeError, ValueError, AttributeError):
        raise MobileError("Некорректный идентификатор действия.") from None
    until = body.get("snooze_until")
    now = utils.krasnoyarsk_now()
    if operation == "snooze":
        # При долгом отсутствии сети цель может уже быть в прошлом: это время,
        # выбранное на телефоне, а не дополнительный час от момента доставки.
        if type(until) is not int or not 0 <= until <= 253402214399:
            raise MobileError("Укажите время переноса в секундах.")
        due = datetime.fromtimestamp(until, tz=now.tzinfo).strftime("%Y-%m-%d %H:%M")
    elif until is not None:
        raise MobileError("Для завершения задачи срок не нужен.")
    signature = _fingerprint((key, operation, expected, until))
    with db.transaction() as conn:
        # Квитанция хранится прямо в событии изменения задачи. Даже при обрыве
        # до HTTP-ответа остаётся одна операция и рабочий откат на старый клиент.
        previous = conn.execute("""
            SELECT data_json FROM task_activity
            WHERE kind IN ('task_completed','task_snoozed')
              AND CASE WHEN json_valid(data_json) THEN json_extract(data_json,'$.mobile_request') END = ?
            LIMIT 1""", (request_id,)).fetchone()
        if previous:
            receipt = json.loads(previous[0])
            if receipt["signature"] != signature:
                raise MobileError("Этот запрос уже использован для другого действия.", 409)
            return receipt["result"]

        row = conn.execute(_SELECT + " WHERE t.id=?", (task_id,)).fetchone()
        if not row:
            raise MobileError("Задача удалена на Mac.", 404)
        if row["done"] or row["received"] or (not row["due"] and not allow_undated) or _version(row) != expected:
            raise MobileError("Напоминание уже изменилось на Mac. Обновите список.", 409)
        if operation == "done":
            import recurrence
            try:
                at = recurrence._moment(body)
            except ValueError as exc:
                raise MobileError(str(exc)) from None
            repo_tasks.complete_task(task_id, conn=conn, occurrence_at=at)
            kind, due_at = "task_completed", None
        else:
            repo_tasks.set_due(task_id, due, conn=conn)
            kind, due_at = "task_snoozed", _due_at(due, now.tzinfo)
        updated = conn.execute(_SELECT + " WHERE t.id=?", (task_id,)).fetchone()
        result = {"ok": True, "version": _version(updated), "due_at": due_at}
        repo_tasks.record_activity(kind, now.replace(tzinfo=None).isoformat(timespec="seconds"),
                                   task_id=task_id, conn=conn, data={
                                       "source": "android", "mobile_request": request_id,
                                       "signature": signature, "result": result,
                                   })
    return result
