"""Встречи из файла iCalendar, выбранного владельцем для подготовки на этом Mac."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import os
from pathlib import Path
import stat
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import agent_core
from google_calendar import CalendarError
import storage
import utils


def _setting():
    return os.path.join(agent_core.KNOW_DIR, "meeting-calendar.json")


def _source():
    path = storage.load_json(_setting(), "")
    return Path(path) if isinstance(path, str) and os.path.isabs(path) else None


def configured():
    return _source() is not None


def status():
    path = _source()
    return {"configured": path is not None, "filename": path.name if path else ""}


def _read(path):
    from icalendar import Calendar

    if path.suffix.casefold() != ".ics":
        raise CalendarError("Выберите календарь в формате .ics.")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CalendarError("Выберите обычный файл .ics.")
            raw = stream.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise CalendarError("Для локального календаря нужен файл до 16 МБ.")
        calendar = Calendar.from_ical(raw)
        if calendar.name != "VCALENDAR":
            raise ValueError("VCALENDAR")
        return calendar
    except OSError as exc:
        raise CalendarError("Файл календаря недоступен. Выберите его снова.") from exc
    except ValueError as exc:
        raise CalendarError("Файл не удалось прочитать как календарь iCalendar.") from exc


def select(path):
    selected = Path(path).resolve(strict=True)
    _read(selected)
    storage.save_json(_setting(), str(selected))
    return status()


def disconnect():
    storage.save_json(_setting(), "")
    return status()


def _local_datetime(value, zone):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=zone)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=zone)
    raise ValueError("Некорректное время встречи")


def list_upcoming(days=30):
    import recurring_ical_events

    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError("Период календаря должен быть от 1 до 30 дней.")
    path = _source()
    if path is None:
        return []
    calendar = _read(path)
    now = utils.krasnoyarsk_now()
    until = now + timedelta(days=days)
    try:
        zone_name = calendar.get("X-WR-TIMEZONE")
        zone = ZoneInfo(str(zone_name)) if zone_name else now.tzinfo
        # Сохраняем исключения и перенесённые экземпляры повторяющихся встреч.
        occurrences = recurring_ical_events.of(calendar).between(
            now.astimezone(zone).date() - timedelta(days=1),
            until.astimezone(zone).date() + timedelta(days=2),
        )
        events = []
        for entry in occurrences:
            if str(entry.get("STATUS", "")).upper() == "CANCELLED":
                continue
            start_value = entry.decoded("DTSTART")
            start = _local_datetime(start_value, zone).astimezone(now.tzinfo)
            end = _local_datetime(entry.decoded("DTEND"), zone).astimezone(now.tzinfo)
            if start >= until or end < now or (end == now and start != end):
                continue
            uid = str(entry.get("UID", ""))
            if not uid:
                continue
            series = sha256(uid.encode()).hexdigest()
            instance = entry.decoded("RECURRENCE-ID", start_value)
            key = sha256(f"{series}/{instance.isoformat()}".encode()).hexdigest()
            all_day = not isinstance(start_value, datetime)
            events.append({
                "id": key, "series_id": series,
                "title": str(entry.get("SUMMARY") or "Без названия"),
                "start": start_value.isoformat() if all_day else start.isoformat(),
                "end": entry.decoded("DTEND").isoformat() if all_day else end.isoformat(),
                "all_day": all_day, "timezone": str(zone), "location": str(entry.get("LOCATION", "")),
            })
        return sorted(events, key=lambda e: (e["start"], e["id"]))
    except (ValueError, TypeError, KeyError, ZoneInfoNotFoundError, OverflowError) as exc:
        raise CalendarError("Не удалось прочитать даты или повторения встреч в файле .ics.") from exc
