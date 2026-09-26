# -*- coding: utf-8 -*-
"""
План дня и напоминания.

Задачи — в SQLite (repo_tasks.py): срок (дата или дата+время), статус.
Напоминания: планировщик раз в минуту проверяет сроки и показывает
macOS-уведомление (osascript). Агенты работают через инструменты
task_add / task_list / task_done — «напомни позвонить Ивану завтра в 10».
"""

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import logger as log_module
import repo_tasks


def _parse_due(due: str) -> Optional[str]:
    """Нормализовать срок: 'завтра 10:00', '2026-07-18', '18.07 15:30' → ISO."""
    due = (due or "").strip().lower()
    if not due:
        return None
    now = datetime.now()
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
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            dt = datetime.strptime(due, fmt)
            return dt.strftime("%Y-%m-%d %H:%M" if ("%H" in fmt) else "%Y-%m-%d")
        except ValueError:
            continue
    return None


def add_task(text: str, due: str = "", *, conn=None) -> Dict[str, Any]:
    """Добавить задачу/напоминание. due: 'завтра 10:00', '18.07', '2026-07-20 15:00'…

    `conn` — прокидывается в repo_tasks.add_task(): вызывающий код (например,
    diary.py, шаг "tasks") может создать задачу в одной транзакции с другой
    записью, чтобы обе применились атомарно или не применились вовсе."""
    entry = repo_tasks.add_task(text.strip(), _parse_due(due), conn=conn)
    log_module.log_info(f"Task added: {entry['text']} (due={entry['due']})")
    return entry


def list_tasks(day: Optional[str] = None, include_done: bool = False) -> List[Dict[str, Any]]:
    """Задачи: на день (YYYY-MM-DD), либо все активные (с просроченными)."""
    return repo_tasks.list_tasks(day=day, include_done=include_done)


def complete_task(task_id: int) -> bool:
    return repo_tasks.complete_task(
        task_id,
        activity_at=datetime.now().isoformat(timespec="seconds"),
        activity_data={"ok": True, "source": "tasks_planner"},
    )


def remove_task(task_id: int) -> bool:
    return repo_tasks.remove_task(task_id)


def today_plan_text() -> str:
    """План на сегодня текстом — для агентов и брифинга."""
    today = datetime.now().strftime("%Y-%m-%d")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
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
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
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
