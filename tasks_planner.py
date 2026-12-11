# -*- coding: utf-8 -*-
"""
План дня и напоминания.

Задачи — в SQLite (repo_tasks.py): срок (дата или дата+время), статус.
Напоминания: планировщик раз в минуту проверяет сроки и показывает
macOS-уведомление (osascript). Агенты работают через инструменты
task_add / task_list / task_done — «напомни позвонить клиенту завтра в 10».
"""

import re
from calendar import isleap
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import logger as log_module
import repo_tasks
import utils


def _parse_due(due: str, *, now: datetime | None = None) -> Optional[str]:
    """Нормализовать срок: 'завтра 10:00', '2026-07-18', '18.07 15:30' → ISO."""
    due = (due or "").strip().lower()
    if not due:
        return None
    now = (now or utils.krasnoyarsk_now()).replace(tzinfo=None)
    # относительные слова
    base = None
    if due.startswith("сегодня"):
        base, rest = now, due[len("сегодня"):].strip()
    elif due.startswith("завтра"):
        base, rest = now + timedelta(days=1), due[len("завтра"):].strip()
    elif due.startswith("послезавтра"):
        base, rest = now + timedelta(days=2), due[len("послезавтра"):].strip()
    if base is not None:
        time_part = rest.replace("в ", "").strip()
        if time_part:
            try:
                h, _, m = time_part.partition(":")
                return base.replace(hour=int(h), minute=int(m or 0),
                                    second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
        return base.strftime("%Y-%m-%d")
    # День и месяц без года разбираем вручную. datetime.strptime("%d.%m")
    # помечен устаревшим в Python 3.14 из-за неоднозначности високосного года.
    yearless = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", due)
    if yearless:
        day, month, hour, minute = yearless.groups()
        try:
            dt = datetime(now.year, int(month), int(day), int(hour or 0), int(minute or 0))
            if dt < now - timedelta(days=1):
                dt = dt.replace(year=now.year + 1)
            return dt.strftime("%Y-%m-%d %H:%M" if hour is not None else "%Y-%m-%d")
        except ValueError:
            return None

    # Явные форматы с годом
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dt%H:%M", "%Y-%m-%d", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            dt = datetime.strptime(due, fmt)
            return dt.strftime("%Y-%m-%d %H:%M" if ("%H" in fmt) else "%Y-%m-%d")
        except ValueError:
            continue
    return None


# Быстрый ввод отделяет срок только в конце названия. Числа внутри
# обычного текста (номер договора, количество) остаются частью задачи.
_QUICK_DATE = re.compile(
    r"(?<!\S)(?:(?P<prep>к|до|на)\s+)?"
    r"(?P<date>послезавтра|завтра|сегодня|\d{4}-\d{1,2}-\d{1,2}|"
    r"\d{1,2}\.\d{1,2}(?:\.\d{2,4})?)(?![\w-]|\.\d)",
    re.IGNORECASE,
)
_QUICK_TIME = re.compile(r"(?:(?:в|к|до)\s+)?(\d{1,2})(?::(\d{2}))?", re.IGNORECASE)
_TIME_INTENT = re.compile(
    r"(?:[\d:]|(?:в|к|до|около|после)\s*(?:$|\d|(?:пол|час|минут|один|два|две|три|четыр|"
    r"пят|шест|сем|восем|девят|десят|двенадцат))|"
    r"(?:утром|вечером|дн[её]м|ночью|или|через)\b)", re.IGNORECASE,
)
_TIME_WORDS = re.compile(
    r"(?:[\d\W]|\b(?:в|к|до|после|около|или|либо|утром|утра|вечером|вечера|дн[её]м|ночи|ночью)\b)+",
    re.IGNORECASE,
)
_UNDATED_TIME = re.compile(
    r"(?<!\S)(?:(?:в|на)\s+(?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)"
    r"(?:\s+в\s+\d{1,2}(?::\d{1,2})?)?|"
    r"(?:(?:в|к|до)\s+\d{1,2}(?::\d{1,2})?|\d{1,2}:\d{1,2})"
    r"(?:\s+(?:или|либо)\s+(?:в\s+)?\d{1,2}(?::\d{1,2})?)?|"
    r"утром|вечером|дн[её]м|ночью)(?:[.!?])?$", re.IGNORECASE,
)
_REFERENCE_WORD = re.compile(r"\b(?:от|за|верс(?:ия|ии|ию)|пункт[ае]?|раздел[ае]?)$", re.I)


def preview_quick_task(line: str, *, now: datetime | None = None) -> Dict[str, Any]:
    """Разобрать пользовательскую строку без записи. Вернуть абсолютный срок."""
    title = line.strip()
    result = {"text": title, "due": None, "clarification": ""}
    dates = list(_QUICK_DATE.finditer(title))
    # При явном сроке после описания переноса более ранняя пара дат
    # («с 12.12 на 15.12») остаётся частью названия.
    if len(dates) > 1:
        first, second = dates[-2:]
        between = title[first.end():second.start("date")].strip().lower()
        if re.fullmatch(r"(?:(?:в\s+)?\d{1,2}(?::\d{2})?\s+)?(?:или|либо|и|на|до|по|[–—-])", between):
            # При переносе «с … на …» обе даты входят в само название.
            # При выборе «завтра или послезавтра» можно выделить название.
            before = title[:first.start()].rstrip()
            if re.search(r"\b(?:или|либо)$", between) and not re.search(r"\b(?:с|от|за)$", before, re.I):
                result["text"] = before
            result["clarification"] = "В строке две даты. Выберите срок или уберите его."
            return result

    if dates:
        match = dates[-1]
        date = match["date"]
        before = title[:match.start()].rstrip()
        tail = title[match.end():].strip(" ,.!?")
        # «Договор от 02.12.2020» и «версия 2.5» содержат реквизит в названии.
        reference = date[0].isdigit() and not match["prep"] and _REFERENCE_WORD.search(before)
        if not reference and (not tail or _TIME_INTENT.match(tail)):
            time = _QUICK_TIME.fullmatch(tail)
            if not tail or _TIME_WORDS.fullmatch(tail):
                result["text"] = before.rstrip(", ")
            if tail and (not time or int(time[1]) > 23 or int(time[2] or 0) > 59):
                result["clarification"] = "Уточните дату и время или уберите срок."
                return result
            now = now or utils.krasnoyarsk_now()
            if re.fullmatch(r"\d{1,2}\.\d{1,2}", date):
                day, month = map(int, date.split("."))
                year = now.year + int((month, day) < (now.month, now.day))
                if (month, day) == (2, 29):
                    while not isleap(year):
                        year += 1
                date += f".{year}"
            if time:
                date += f" {int(time[1]):02d}:{int(time[2] or 0):02d}"
            result["due"] = _parse_due(date, now=now)
            if not result["due"]:
                result["clarification"] = "Укажите существующую дату или уберите срок."
            return result

    time = _UNDATED_TIME.search(title)
    if time:
        result["text"] = title[:time.start()].rstrip()
        result["clarification"] = "Уточните дату и время или уберите срок."
    return result


def add_task(text: str, due: str = "", *, conn=None, request_id: str | None = None) -> Dict[str, Any]:
    """Добавить задачу/напоминание. due: 'завтра 10:00', '18.07', '2026-07-20 15:00'…

    `conn` — прокидывается в repo_tasks.add_task(): вызывающий код (например,
    diary.py, шаг "tasks") может создать задачу в одной транзакции с другой
    записью, чтобы обе применились атомарно или не применились вовсе."""
    entry = repo_tasks.add_task(text.strip(), _parse_due(due), conn=conn, request_id=request_id)
    log_module.log_info("Task added (id=%s)", entry["id"])
    return entry


def list_tasks(day: Optional[str] = None, include_done: bool = False) -> List[Dict[str, Any]]:
    """Задачи: на день (YYYY-MM-DD), либо все активные (с просроченными)."""
    return repo_tasks.list_tasks(day=day, include_done=include_done)


def complete_task(task_id: int) -> bool:
    return repo_tasks.complete_task(
        task_id,
        activity_at=utils.krasnoyarsk_now().replace(tzinfo=None).isoformat(timespec="seconds"),
        activity_data={"ok": True, "source": "tasks_planner"},
    )


def remove_task(task_id: int) -> bool:
    return repo_tasks.remove_task(task_id)


def today_plan_text() -> str:
    """План на сегодня текстом — для агентов и брифинга."""
    current = utils.krasnoyarsk_now()
    today = current.strftime("%Y-%m-%d")
    now = current.strftime("%Y-%m-%d %H:%M")
    active = list_tasks()
    todays = [t for t in active if (t.get("due") or "").startswith(today)]
    overdue = [t for t in active if t.get("due") and t["due"] < today]
    nodate = [t for t in active if not t.get("due")]

    if not (todays or overdue or nodate):
        return "На сегодня задач нет."
    lines = []
    if overdue:
        lines.append("⚠️ Просрочено:")
        lines += [f"  - {t['text']} (было: {t['due']})" for t in overdue]
    if todays:
        lines.append("Сегодня:")
        for t in todays:
            time_str = t["due"][11:] if len(t.get("due") or "") > 10 else ""
            mark = " 🔔" if time_str and t["due"] <= now else ""
            lines.append(f"  - {(time_str + ' — ') if time_str else ''}{t['text']}{mark}")
    if nodate:
        lines.append("Без срока:")
        lines += [f"  - {t['text']}" for t in nodate[:5]]
    return "\n".join(lines)


def check_reminders() -> List[Dict[str, Any]]:
    """
    Найти задачи, срок которых наступил, показать macOS-уведомление,
    пометить как notified. Вызывается планировщиком раз в минуту.
    """
    now = utils.krasnoyarsk_now().strftime("%Y-%m-%d %H:%M")
    fired = repo_tasks.check_reminders(now)
    for task in fired:
        _notify("Напоминание", task["text"])
    return fired


def _notify(title: str, text: str) -> None:
    """macOS-уведомление через единый безопасный адаптер."""
    import macos_notifications

    if macos_notifications.notify(title, text):
        log_module.log_info("Reminder fired")
    else:
        log_module.log_warning("Notification was not delivered")
