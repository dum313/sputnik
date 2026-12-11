# -*- coding: utf-8 -*-
"""
«Диспетчер дня»: обзор задач, быстрые действия и дедуплицированные напоминания.

Модуль не привязан к Flask или macOS. Внешний планировщик может раз в минуту
вызывать ``poll()``. Для показа уведомлений передаётся функция
``notifier(notification)``, где ``notification`` — готовый JSON-словарь.
Если notifier не передан, события только возвращаются вызывающему коду.

Пользовательский текст задачи передаётся notifier-у и возвращается из poll,
но никогда не сохраняется в служебном журнале. На диск попадают только
технические идентификаторы, времена, типы событий и числовые параметры.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Optional

import db
import google_calendar
import repo_tasks
import storage
import tasks_planner
import utils


_BASE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.environ.get(
    "DAY_DISPATCHER_SETTINGS_FILE",
    os.path.join(_BASE, "data", "day_dispatcher_settings.json"),
)
STATE_FILE = os.environ.get(
    "DAY_DISPATCHER_STATE_FILE",
    os.path.join(_BASE, "data", "day_dispatcher_state.json"),
)

DEFAULT_SETTINGS = {
    "enabled": True,
    "morning_time": "08:00",
    "notify_minutes": [60, 15, 0],
}
# "activity" и "seq" раньше жили здесь — теперь activity-журнал в SQLite
# (repo_tasks.py, Этап 3): завершение/снуз задачи и запись о них были двумя
# отдельными mutate_json на РАЗНЫХ файлах, и crash между ними терял событие
# или оставлял задачу изменённой без следа (АУДИТ-КОДА-2026-08-21.md,
# BIZ-04). sent/last_poll — чисто дедуп доставки уведомлений, отдельная
# забота, остаются в JSON как были.
DEFAULT_STATE = {
    "version": 1,
    "last_poll": None,
    "sent": {},
}

MAX_SENT_MARKERS = 1000
MAX_SNOOZE_MINUTES = 7 * 24 * 60
MAX_CALENDAR_EVENT_MINUTES = 8 * 60
MAX_NOTIFY_MINUTES = 24 * 60
MORNING_CATCHUP_MINUTES = 120

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_LOCK = threading.RLock()
_UNSET = object()

Notifier = Callable[[dict[str, Any]], Any]


def _coerce_now(now: Optional[datetime]) -> datetime:
    if now is None:
        # Сроки в SQLite — календарные даты и часы кабинета без смещения.
        return utils.krasnoyarsk_now().replace(tzinfo=None)
    if not isinstance(now, datetime):
        raise TypeError("now должен быть datetime")
    return now


def _comparison_now(now: datetime) -> datetime:
    """Сроки tasks_planner локальные и без timezone — сравниваем так же."""
    return now.replace(tzinfo=None)


def _iso(now: datetime) -> str:
    return now.isoformat(timespec="seconds")


def _validate_task_id(task_id: Any) -> int:
    if isinstance(task_id, bool):
        raise ValueError("task_id должен быть положительным целым числом")
    try:
        normalized = int(task_id)
    except (TypeError, ValueError):
        raise ValueError("task_id должен быть положительным целым числом")
    if normalized <= 0 or str(task_id).strip() not in {
        str(normalized),
        f"+{normalized}",
    }:
        raise ValueError("task_id должен быть положительным целым числом")
    return normalized


def _validate_minutes(minutes: Any, *, maximum: int, name: str) -> int:
    if isinstance(minutes, bool):
        raise ValueError(f"{name} должен быть целым числом")
    try:
        normalized = int(minutes)
    except (TypeError, ValueError):
        raise ValueError(f"{name} должен быть целым числом")
    if isinstance(minutes, float) and not minutes.is_integer():
        raise ValueError(f"{name} должен быть целым числом")
    if normalized < 0 or normalized > maximum:
        raise ValueError(f"{name} должен быть от 0 до {maximum}")
    return normalized


def _normalize_settings(raw: Any) -> dict[str, Any]:
    source = raw if isinstance(raw, Mapping) else {}

    enabled = source.get("enabled", DEFAULT_SETTINGS["enabled"])
    if not isinstance(enabled, bool):
        enabled = DEFAULT_SETTINGS["enabled"]

    morning_time = source.get("morning_time", DEFAULT_SETTINGS["morning_time"])
    if not isinstance(morning_time, str) or not _TIME_RE.fullmatch(morning_time):
        morning_time = DEFAULT_SETTINGS["morning_time"]

    raw_minutes = source.get(
        "notify_minutes", DEFAULT_SETTINGS["notify_minutes"]
    )
    if not isinstance(raw_minutes, list):
        raw_minutes = DEFAULT_SETTINGS["notify_minutes"]
    notify_minutes = []
    for value in raw_minutes:
        try:
            minute = _validate_minutes(
                value,
                maximum=MAX_NOTIFY_MINUTES,
                name="notify_minutes",
            )
        except ValueError:
            continue
        if minute not in notify_minutes:
            notify_minutes.append(minute)
    notify_minutes.sort(reverse=True)

    return {
        "enabled": enabled,
        "morning_time": morning_time,
        "notify_minutes": notify_minutes,
    }


def get_settings() -> dict[str, Any]:
    """Вернуть нормализованные настройки диспетчера."""
    with _LOCK:
        return _normalize_settings(
            storage.load_json(SETTINGS_FILE, DEFAULT_SETTINGS)
        )


def update_settings(
    changes: Optional[Mapping[str, Any]] = None,
    *,
    enabled: Any = _UNSET,
    morning_time: Any = _UNSET,
    notify_minutes: Any = _UNSET,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Атомарно обновить настройки.

    Можно передать JSON-подобный ``changes`` либо именованные параметры.
    Неизвестные поля отклоняются, чтобы опечатка не выглядела успешной.
    """
    current_time = _coerce_now(now)
    requested: dict[str, Any] = {}
    if changes is not None:
        if not isinstance(changes, Mapping):
            raise TypeError("changes должен быть словарём")
        unknown = set(changes) - set(DEFAULT_SETTINGS)
        if unknown:
            raise ValueError(
                "Неизвестные настройки: " + ", ".join(sorted(unknown))
            )
        requested.update(changes)
    for key, value in (
        ("enabled", enabled),
        ("morning_time", morning_time),
        ("notify_minutes", notify_minutes),
    ):
        if value is not _UNSET:
            requested[key] = value

    if "enabled" in requested and not isinstance(requested["enabled"], bool):
        raise ValueError("enabled должен быть true или false")
    if "morning_time" in requested:
        value = requested["morning_time"]
        if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
            raise ValueError("morning_time должен быть в формате HH:MM")
    if "notify_minutes" in requested:
        values = requested["notify_minutes"]
        if not isinstance(values, (list, tuple)):
            raise ValueError("notify_minutes должен быть списком")
        normalized_minutes = []
        for value in values:
            minute = _validate_minutes(
                value,
                maximum=MAX_NOTIFY_MINUTES,
                name="notify_minutes",
            )
            if minute not in normalized_minutes:
                normalized_minutes.append(minute)
        normalized_minutes.sort(reverse=True)
        requested["notify_minutes"] = normalized_minutes

    with _LOCK:
        def apply(data: Any) -> dict[str, Any]:
            normalized = _normalize_settings(data)
            normalized.update(requested)
            if not isinstance(data, dict):
                raise TypeError("Файл настроек должен содержать объект")
            data.clear()
            data.update(normalized)
            return dict(normalized)

        result = storage.mutate_json(SETTINGS_FILE, DEFAULT_SETTINGS, apply)
        _append_activity(
            "settings_updated",
            current_time,
            data={"fields": sorted(requested)},
        )
        return result


def _normalize_state(raw: Any) -> dict[str, Any]:
    source = raw if isinstance(raw, Mapping) else {}
    sent = source.get("sent")
    return {
        "version": 1,
        "last_poll": source.get("last_poll")
        if isinstance(source.get("last_poll"), str)
        else None,
        "sent": dict(sent) if isinstance(sent, Mapping) else {},
    }


def _append_activity(
    kind: str,
    now: datetime,
    *,
    task_id: Optional[int] = None,
    data: Optional[Mapping[str, Any]] = None,
    conn: Any = None,
) -> dict[str, Any]:
    """Записать событие в activity-журнал (SQLite, repo_tasks.py).

    С `conn` — часть уже открытой вызывающим кодом транзакции (см. complete()/
    snooze()/move_to_tomorrow(): задача и событие о ней пишутся одной
    транзакцией, не двумя независимыми mutate_json на разных файлах).
    В служебный журнал разрешены только заранее собранные безопасные
    технические поля; текст задач сюда никогда не передаётся.
    """
    return repo_tasks.record_activity(
        kind, _iso(now), task_id=task_id,
        data=dict(data) if data else None, conn=conn,
    )


def _due_info(task: Mapping[str, Any]) -> tuple[Optional[datetime], bool]:
    due = str(task.get("due") or "").strip()
    if len(due) >= 16:
        try:
            return datetime.strptime(due[:16], "%Y-%m-%d %H:%M"), True
        except ValueError:
            return None, False
    if len(due) == 10:
        try:
            return datetime.strptime(due, "%Y-%m-%d"), False
        except ValueError:
            return None, False
    return None, False


def _round_up_to_minutes(value: datetime, step: int = 15) -> datetime:
    if step <= 0:
        return value.replace(second=0, microsecond=0)
    remainder = value.minute % step
    if remainder == 0:
        return value.replace(second=0, microsecond=0)
    return value.replace(second=0, microsecond=0) + timedelta(minutes=(step - remainder))


def _calendar_start_from_task(task: Mapping[str, Any], now: datetime) -> datetime:
    """Найти подходящее начало календарного события из задачи.

    Если у задачи есть точный срок — используем его.
    Если есть только дата — ставим 10:00 этой даты.
    Если срок просрочен или не задан — предлагаем ближайшее окно.
    """
    due_at, has_time = _due_info(task)
    current = _comparison_now(now)
    if due_at is None:
        return _round_up_to_minutes(current + timedelta(minutes=10), 15)
    if due_at < current:
        return _round_up_to_minutes(current + timedelta(minutes=10), 15)
    if not has_time:
        return datetime.combine(due_at.date(), datetime.min.time()).replace(hour=10)
    return due_at


def _is_overdue(
    due_at: Optional[datetime],
    has_time: bool,
    now: datetime,
) -> bool:
    if due_at is None:
        return False
    if has_time:
        return due_at < _comparison_now(now)
    return due_at.date() < now.date()


def _public_task(
    task: Mapping[str, Any],
    now: datetime,
    *,
    bucket: str,
) -> dict[str, Any]:
    due_at, has_time = _due_info(task)
    return {
        "id": task.get("id"),
        "text": str(task.get("text") or ""),
        "due": task.get("due"),
        "time": due_at.strftime("%H:%M") if due_at and has_time else None,
        "done": bool(task.get("done")),
        "overdue": _is_overdue(due_at, has_time, now)
        and not task.get("done"),
        "bucket": bucket,
    }


def _classify(
    task: Mapping[str, Any],
    now: datetime,
) -> tuple[str, int, datetime]:
    due_at, has_time = _due_info(task)
    fallback = datetime.max
    if due_at is None:
        return "undated", 3, fallback
    if _is_overdue(due_at, has_time, now) and not task.get("done"):
        return "overdue", 0, due_at
    if due_at.date() == now.date():
        if task.get("done"):
            return "completed", 4, due_at
        return "today", 1 if has_time else 2, due_at
    if due_at.date() > now.date():
        return "upcoming", 5, due_at
    return "past", 6, due_at


def _move_due_to_tomorrow(task: Mapping[str, Any], now: datetime) -> str:
    """
    Перенос задачи на завтра — всегда от ТЕКУЩЕГО времени, не от старого due.

    Раньше дата завтра считалась как due_at.date() + 1 день: для задачи,
    просроченной на месяц, «перенос на завтра» давал дату всё равно в
    прошлом (АУДИТ-КОДА-2026-08-21.md, BIZ-04). Время дня, если оно было
    у задачи, сохраняется — переносится только дата.
    """
    due_at, has_time = _due_info(task)
    base = _comparison_now(now)
    target_date = base.date() + timedelta(days=1)
    if due_at is None or not has_time:
        return target_date.strftime("%Y-%m-%d")
    return datetime.combine(target_date, due_at.time()).strftime("%Y-%m-%d %H:%M")


def get_overview(now: Optional[datetime] = None) -> dict[str, Any]:
    """Собрать готовый JSON-обзор текущего дня."""
    current_time = _coerce_now(now)
    with _LOCK:
        tasks, total, activity = repo_tasks.day_overview_snapshot(current_time)
        classified = []
        for task in tasks:
            bucket, order, due_at = _classify(task, current_time)
            if task.get("done"):
                bucket, order = "completed", 4
            classified.append((task, bucket, order, due_at))
        timeline_rows = [
            (task, bucket, order, due_at)
            for task, bucket, order, due_at in classified
            if bucket in {"overdue", "today", "undated", "completed"}
        ]
        timeline_rows.sort(
            key=lambda row: (
                row[2],
                row[3],
                int(row[0].get("id") or 0),
            )
        )
        timeline = [
            _public_task(task, current_time, bucket=bucket)
            for task, bucket, _order, _due_at in timeline_rows
        ]

        focus_candidates = [
            (task, bucket, order, due_at)
            for task, bucket, order, due_at in classified
            if not task.get("done")
            and bucket in {"overdue", "today", "undated", "upcoming"}
        ]
        focus_candidates.sort(
            key=lambda row: (
                row[2],
                row[3],
                int(row[0].get("id") or 0),
            )
        )
        focus = None
        if focus_candidates:
            task, bucket, _order, _due_at = focus_candidates[0]
            focus = _public_task(task, current_time, bucket=bucket)
            focus["reason"] = {
                "overdue": "overdue",
                "today": "next_today",
                "undated": "undated",
                "upcoming": "next_upcoming",
            }[bucket]

        hour = current_time.hour
        if hour < 6:
            greeting = "Доброй ночи"
        elif hour < 12:
            greeting = "Доброе утро"
        elif hour < 18:
            greeting = "Добрый день"
        else:
            greeting = "Добрый вечер"

        active_classified = [bucket for task, bucket, _, _ in classified if not task["done"]]
        summary = {
            "active": len(active_classified),
            "today": active_classified.count("today"),
            "overdue": active_classified.count("overdue"),
            "undated": active_classified.count("undated"),
            "completed_today": len(tasks) - len(active_classified),
        }
        return {
            "date": current_time.date().isoformat(),
            "greeting": greeting,
            "progress": {
                "done": total - len(active_classified),
                "total": total,
            },
            "summary": summary,
            "timeline": timeline,
            "focus": focus,
            "settings": get_settings(),
            "activity": activity,
        }


def _clock_today(value: str, now: datetime) -> datetime:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise ValueError("Укажи часы и минуты в формате ЧЧ:ММ.")
    hour, minute = map(int, value.split(":"))
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _free_windows(start: datetime, end: datetime, busy) -> list[tuple[datetime, datetime]]:
    windows = []
    cursor = start
    for begin, finish in sorted(busy):
        if finish <= cursor or begin >= end:
            continue
        if cursor < begin:
            windows.append((cursor, begin))
        rounded = finish.replace(second=0, microsecond=0)
        cursor = max(cursor, rounded if finish == rounded else rounded + timedelta(minutes=1))
    if cursor < end:
        windows.append((cursor, end))
    return windows


def preview_schedule(options: dict[str, Any], now: Optional[datetime] = None) -> dict[str, Any]:
    """Распределить дела до указанного часа; сроки и события сохраняются."""
    if not isinstance(options, dict):
        raise ValueError("Нужны настройки плана.")
    current = utils.krasnoyarsk_now()
    if now is not None:
        zone = current.tzinfo
        current = now.astimezone(zone) if now.tzinfo else now.replace(tzinfo=zone)
    start = current.replace(second=0, microsecond=0)
    if current > start:
        start += timedelta(minutes=1)
    end = _clock_today(options.get("until", "18:00"), current)
    if start >= end:
        raise ValueError("До выбранного времени сегодня уже нет свободных минут.")
    requested = options.get("tasks")
    active = tasks_planner.list_tasks()
    by_id = {task["id"]: task for task in active}
    if requested is None:
        requested = [{"id": task["id"], "minutes": 30} for task in active
                     if not task["due"] or task["due"][:10] <= current.date().isoformat()]
    if not isinstance(requested, list):
        raise ValueError("Нужен список задач для планирования.")
    tasks = []
    seen = set()
    for item in requested:
        if not isinstance(item, dict):
            raise ValueError("Проверь выбранные задачи.")
        key = _validate_task_id(item.get("id"))
        if key not in by_id or key in seen:
            raise ValueError("Список задач изменился. Обнови выбор.")
        seen.add(key)
        minutes = _validate_minutes(item.get("minutes", 30), maximum=MAX_CALENDAR_EVENT_MINUTES, name="Длительность")
        if minutes < 1:
            raise ValueError("Длительность должна быть хотя бы одну минуту.")
        task = by_id[key]
        deadline = end
        due, timed = _due_info(task)
        if timed and due > current.replace(tzinfo=None):
            deadline = min(end, due.replace(tzinfo=current.tzinfo))
        tasks.append((deadline, task, minutes))

    result = {"timezone": "Asia/Krasnoyarsk", "until": end.strftime("%H:%M"),
              "source": "calendar", "scheduled": [], "unscheduled": []}
    if "manual_busy" in options:
        intervals = options["manual_busy"]
        if not isinstance(intervals, list):
            raise ValueError("Проверь список занятых интервалов.")
        busy = []
        for interval in intervals:
            if not isinstance(interval, dict):
                raise ValueError("Проверь занятый интервал.")
            begin = _clock_today(interval.get("start"), current)
            finish = _clock_today(interval.get("end"), current)
            if begin >= finish:
                raise ValueError("Конец занятого интервала должен быть позже начала.")
            busy.append((begin, finish))
        result["source"] = "manual"
    elif tasks:
        busy = google_calendar.busy_intervals(start, end)
    else:
        result["source"] = "no_tasks"
        return result

    windows = _free_windows(start, end, busy)
    # При равном сроке ставим длинное дело первым, чтобы короткая задача
    # не раздробила единственное подходящее окно. Вывод сортируем по времени.
    tasks.sort(key=lambda row: (row[0], row[1]["due"] or "9999", -row[2], row[1]["id"]))
    for deadline, task, minutes in tasks:
        entry = {"id": task["id"], "text": task["text"], "minutes": minutes}
        duration = timedelta(minutes=minutes)
        for index, (begin, finish) in enumerate(windows):
            if begin + duration <= min(finish, deadline):
                stop = begin + duration
                result["scheduled"].append({**entry, "start": begin.isoformat(), "end": stop.isoformat()})
                windows[index] = (stop, finish)
                break
        else:
            entry["reason"] = "Нет окна до срока задачи" if deadline < end else "Нет окна нужной длительности"
            result["unscheduled"].append(entry)
    result["scheduled"].sort(key=lambda entry: entry["start"])
    return result


def schedule_chat_answer(question: str) -> str | None:
    match = re.fullmatch(r"(?:распланируй|спланируй)(?: мой)? день(?: до (.+))?", question)
    if not match:
        return None
    words = {"пяти": "17:00", "шести": "18:00", "семи": "19:00", "восьми": "20:00"}
    until = match[1] or "18:00"
    until = words.get(until.removesuffix(" вечера"), until)
    numeric = re.fullmatch(r"([0-9]{1,2})(?::([0-5][0-9]))?( вечера)?", until)
    if numeric:
        hour = int(numeric[1])
        if numeric[3] and 1 <= hour <= 11:
            hour += 12
        until = f"{hour:02d}:{numeric[2] or '00'}"
    try:
        plan = preview_schedule({"until": until})
    except ValueError as exc:
        return str(exc)
    except google_calendar.CalendarError as exc:
        return f"{exc} В разделе «Сегодня» можно указать занятые часы вручную."
    if plan["source"] == "no_tasks":
        return "Активных задач на сегодня нет."
    lines = [f"План до {until} по Красноярску. Учтён основной Google Календарь, на каждую задачу отведено 30 минут."]
    for entry in plan["scheduled"]:
        lines.append(f"• {entry['start'][11:16]}–{entry['end'][11:16]} — {entry['text']}")
    if plan["unscheduled"]:
        lines.append("Не помещаются:")
        lines.extend(f"• {item['text']} — {item['reason']}" for item in plan["unscheduled"])
    lines.append("Выбрать задачи, изменить длительность или перенести дело можно в разделе «Сегодня».")
    return "\n".join(lines)


def complete(task_id: Any, now: Optional[datetime] = None) -> dict[str, Any]:
    """Отметить задачу выполненной и записать технический результат.

    Обе операции — одна SQL-транзакция (АУДИТ-КОДА-2026-08-21.md, BIZ-04):
    раньше это были два независимых mutate_json на разных файлах, и crash
    между ними либо терял событие, либо помечал задачу без следа в журнале.
    """
    current_time = _coerce_now(now)
    normalized_id = _validate_task_id(task_id)
    with _LOCK:
        with db.transaction() as c:
            ok = bool(repo_tasks.complete_task(
                normalized_id,
                conn=c,
                activity_at=_iso(current_time),
                activity_data={"ok": True, "source": "day_dispatcher"},
            ))
            if not ok:
                _append_activity(
                    "task_not_found",
                    current_time,
                    task_id=normalized_id,
                    data={"ok": False},
                    conn=c,
                )
        return {
            "ok": ok,
            "task_id": normalized_id,
            "completed_at": _iso(current_time) if ok else None,
        }


def snooze(
    task_id: Any,
    minutes: Any,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Перенести срок задачи относительно текущего времени."""
    current_time = _coerce_now(now)
    normalized_id = _validate_task_id(task_id)
    normalized_minutes = _validate_minutes(
        minutes,
        maximum=MAX_SNOOZE_MINUTES,
        name="minutes",
    )
    if normalized_minutes == 0:
        raise ValueError("minutes должен быть больше нуля")
    due = (
        _comparison_now(current_time) + timedelta(minutes=normalized_minutes)
    ).strftime("%Y-%m-%d %H:%M")

    with _LOCK:
        with db.transaction() as c:
            task = repo_tasks.set_due(normalized_id, due, conn=c)
            ok = task is not None
            _append_activity(
                "task_snoozed" if ok else "task_not_found",
                current_time,
                task_id=normalized_id,
                data={"ok": ok, "minutes": normalized_minutes},
                conn=c,
            )
        return {
            "ok": ok,
            "task_id": normalized_id,
            "minutes": normalized_minutes,
            "due": due if ok else None,
            "task": _public_task(task, current_time, bucket="upcoming")
            if task
            else None,
        }


def move_to_tomorrow(
    task_id: Any,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Перенести задачу на тот же слот завтра.

    Если задача была без срока — ставим на «завтра».
    """
    current_time = _coerce_now(now)
    normalized_id = _validate_task_id(task_id)

    with _LOCK:
        with db.transaction() as c:
            existing = repo_tasks.get_task(normalized_id)
            if existing is None or existing.get("done"):
                task = None
            else:
                new_due = _move_due_to_tomorrow(existing, current_time)
                task = repo_tasks.set_due(normalized_id, new_due, conn=c)
            ok = task is not None
            _append_activity(
                "task_moved_to_tomorrow" if ok else "task_not_found",
                current_time,
                task_id=normalized_id,
                data={"ok": ok},
                conn=c,
            )
        return {
            "ok": ok,
            "task_id": normalized_id,
            "due": _public_task(task, current_time, bucket="upcoming")["due"]
            if task
            else None,
        }


def complete_overdue(now: Optional[datetime] = None) -> dict[str, Any]:
    """
    Массово завершить просроченные незавершённые задачи.

    Возвращает список id закрытых задач и флаг успеха. Вся пачка — одна
    транзакция: раньше задачи менялись одним mutate_json, а событие для
    каждой писалось отдельным mutate_json уже ПОСЛЕ выхода из-под лока —
    crash посреди цикла оставлял часть задач без записи в журнале.
    """
    current_time = _coerce_now(now)

    with _LOCK:
        candidates = [
            task for task in tasks_planner.list_tasks(include_done=False)
            if _classify(task, current_time)[0] == "overdue"
            and isinstance(task.get("id"), int)
        ]
        done_ids: list[int] = []
        with db.transaction() as c:
            for task in candidates:
                task_id = task["id"]
                if repo_tasks.complete_task(
                    task_id,
                    conn=c,
                    activity_at=_iso(current_time),
                    activity_kind="task_completed_bulk",
                    activity_data={"ok": True, "bulk": True},
                ):
                    done_ids.append(task_id)
    return {
        "ok": bool(done_ids),
        "completed": list(done_ids),
        "count": len(done_ids),
    }


def task_calendar_payload(
    task_id: Any,
    now: Optional[datetime] = None,
    *,
    duration_minutes: int = 60,
) -> dict[str, Any]:
    """Подготовить payload события календаря из задачи.

    Метод только собирает событие и не пишет в календарь — для подтверждения
    через центр действий.
    """
    current_time = _coerce_now(now)
    normalized_id = _validate_task_id(task_id)
    task = next(
        (item for item in tasks_planner.list_tasks(include_done=True)
         if int(item.get("id") or 0) == normalized_id),
        None,
    )
    if not task:
        raise ValueError("Задача не найдена")
    if task.get("done"):
        raise ValueError("Выполненную задачу нельзя добавить в календарь")

    title = str(task.get("text") or "").strip()
    if not title:
        raise ValueError("Текст задачи пустой")
    duration = _validate_minutes(
        duration_minutes,
        maximum=MAX_CALENDAR_EVENT_MINUTES,
        name="duration_minutes",
    )
    if duration < 15:
        raise ValueError("Длительность должна быть не меньше 15 минут")

    start = _calendar_start_from_task(task, current_time)
    end = start + timedelta(minutes=duration)
    payload: dict[str, Any] = {
        "title": title,
        "description": f"Задача из плана: {title}"
        + (f" (срок: {task['due']})" if task.get("due") else ""),
        "start": start.strftime("%Y-%m-%d %H:%M"),
        "end": end.strftime("%Y-%m-%d %H:%M"),
    }
    return payload


def _event_id(*parts: Any) -> str:
    digest = hashlib.sha256(
        "|".join(str(part) for part in parts).encode("utf-8")
    ).hexdigest()[:16]
    return f"dispatch-{digest}"


def _morning_notification(
    now: datetime,
    tasks: list[Mapping[str, Any]],
) -> dict[str, Any]:
    active = [task for task in tasks if not task.get("done")]
    classes = [_classify(task, now)[0] for task in active]
    today_count = classes.count("today")
    overdue_count = classes.count("overdue")
    message = f"На сегодня задач: {today_count}."
    if overdue_count:
        message += f" Просрочено: {overdue_count}."
    if not today_count and not overdue_count:
        message = "На сегодня срочных задач нет."
    return {
        "id": _event_id("morning", now.date().isoformat()),
        "kind": "morning_overview",
        "title": "Джарвис · план дня",
        "message": message,
        "date": now.date().isoformat(),
    }


def _task_notification(
    task: Mapping[str, Any],
    due: str,
    minutes_before: int,
    remaining_minutes: Optional[int] = None,
) -> dict[str, Any]:
    task_id = int(task.get("id"))
    remaining = minutes_before if remaining_minutes is None else max(
        0, int(remaining_minutes)
    )
    if remaining == 0:
        title = "Джарвис · время задачи"
    elif remaining == 15:
        title = "Джарвис · через 15 минут"
    elif remaining == 60:
        title = "Джарвис · через час"
    else:
        title = f"Джарвис · через {remaining} мин."
    return {
        "id": _event_id("task", task_id, due, minutes_before),
        "kind": "task_reminder",
        "title": title,
        "message": str(task.get("text") or "Запланированная задача"),
        "task_id": task_id,
        "due": due,
        "minutes_before": minutes_before,
        "remaining_minutes": remaining,
    }


def _safe_sent_marker(notification: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    marker = {
        "at": _iso(now),
        "kind": notification["kind"],
    }
    if notification.get("task_id") is not None:
        marker["task_id"] = int(notification["task_id"])
    if notification.get("minutes_before") is not None:
        marker["minutes_before"] = int(notification["minutes_before"])
    return marker


def poll(
    now: Optional[datetime] = None,
    notifier: Optional[Notifier] = None,
) -> dict[str, Any]:
    """
    Проверить утренний обзор и напоминания 60/15/0.

    Результат JSON:
    ``{checked_at, enabled, notifications, failures}``.
    Успешно возвращённые/доставленные события дедуплицируются на диске.
    Исключение notifier-а не раскрывается в журнал и допускает повторную
    доставку при следующем poll.
    """
    current_time = _coerce_now(now)
    comparison_time = _comparison_now(current_time)
    with _LOCK:
        settings = get_settings()
        state = _normalize_state(storage.load_json(STATE_FILE, DEFAULT_STATE))
        state["last_poll"] = _iso(current_time)
        notifications: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []

        if not settings["enabled"]:
            storage.save_json(STATE_FILE, state)
            return {
                "checked_at": _iso(current_time),
                "enabled": False,
                "notifications": [],
                "failures": [],
            }

        tasks = tasks_planner.list_tasks(include_done=False)
        candidates: list[dict[str, Any]] = []
        morning_hour, morning_minute = map(
            int, settings["morning_time"].split(":")
        )
        morning_at = _comparison_now(current_time).replace(
            hour=morning_hour,
            minute=morning_minute,
            second=0,
            microsecond=0,
        )
        morning_delay = comparison_time - morning_at
        crossed_morning = (
            comparison_time >= morning_at
            and morning_delay <= timedelta(minutes=MORNING_CATCHUP_MINUTES)
        )
        if crossed_morning:
            candidates.append(
                _morning_notification(current_time, tasks)
            )

        notify_offsets = sorted(set(settings["notify_minutes"]))
        for task in tasks:
            due_at, has_time = _due_info(task)
            if due_at is None or not has_time:
                continue
            remaining = math.ceil(
                (due_at - comparison_time).total_seconds() / 60
            )
            # Каждый порог остаётся активным до следующего: если Mac проснулся
            # на минуту позже или первая доставка не удалась, событие не
            # теряется. После пяти минут просрочки новых уведомлений уже нет.
            if remaining < -5:
                continue
            effective_remaining = max(0, remaining)
            eligible = [
                offset for offset in notify_offsets
                if offset >= effective_remaining
            ]
            if not eligible:
                continue
            threshold = min(eligible)
            candidates.append(
                _task_notification(
                    task,
                    str(task.get("due") or ""),
                    threshold,
                    remaining_minutes=effective_remaining,
                )
            )

        for notification in candidates:
            notification_id = notification["id"]
            if notification_id in state["sent"]:
                continue
            try:
                if notifier is not None:
                    delivered = notifier(dict(notification))
                    if delivered is False:
                        raise RuntimeError("notifier returned false")
            except Exception:
                failures.append(
                    {
                        "id": notification_id,
                        "kind": notification["kind"],
                        "task_id": notification.get("task_id"),
                        "error": "notifier_failed",
                    }
                )
                _append_activity(
                    "notification_failed",
                    current_time,
                    task_id=notification.get("task_id"),
                    data={
                        "kind": notification["kind"],
                        "minutes_before": notification.get("minutes_before"),
                    },
                )
                continue

            notifications.append(dict(notification))
            state["sent"][notification_id] = _safe_sent_marker(
                notification, current_time
            )
            _append_activity(
                "notification_sent",
                current_time,
                task_id=notification.get("task_id"),
                data={
                    "kind": notification["kind"],
                    "minutes_before": notification.get("minutes_before"),
                },
            )

        if len(state["sent"]) > MAX_SENT_MARKERS:
            state["sent"] = dict(
                list(state["sent"].items())[-MAX_SENT_MARKERS:]
            )
        storage.save_json(STATE_FILE, state)
        return {
            "checked_at": _iso(current_time),
            "enabled": True,
            "notifications": notifications,
            "failures": failures,
        }
