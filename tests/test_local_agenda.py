"""Локальный календарь для подготовки к встречам: повторения и выбор источника."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import agent_core
import app
import google_calendar
import local_agenda as agenda


def event(uid, *fields):
    return "\r\n".join(["BEGIN:VEVENT", "UID:" + uid, "DTSTAMP:20300101T000000Z", *fields, "END:VEVENT"])


def calendar(path, *events):
    path.write_text("\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Example//EN",
                                 "X-WR-TIMEZONE:Asia/Krasnoyarsk", *events, "END:VCALENDAR", ""]))


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "knowledge"))
    clock = datetime(2030, 6, 7, 10, tzinfo=ZoneInfo("Asia/Krasnoyarsk"))
    monkeypatch.setattr(agenda.utils, "krasnoyarsk_now", lambda: clock)
    return tmp_path / "Расписание.ics"


def test_recurrences_and_selected_file_are_current(profile):
    weekly = event("weekly", "SUMMARY:Разбор макета", "DTSTART:20300607T110000",
                   "DTEND:20300607T120000", "RRULE:FREQ=WEEKLY;COUNT=3", "EXDATE:20300614T110000")
    moved = event("weekly", "SUMMARY:Разбор после переноса", "RECURRENCE-ID:20300621T110000",
                  "DTSTART:20300622T140000", "DTEND:20300622T150000")
    obsolete = event("gone", "SUMMARY:Отмена", "STATUS:CANCELLED",
                     "DTSTART:20300608T111500", "DTEND:20300608T114500")
    today = event("today", "SUMMARY:Выставка", "DTSTART;VALUE=DATE:20300607", "DTEND;VALUE=DATE:20300608")
    calendar(profile, weekly, moved, obsolete, today)
    agenda.select(profile)
    results = agenda.list_upcoming()
    assert [row["title"] for row in results] == ["Выставка", "Разбор макета", "Разбор после переноса"]
    first, last = results[1:]
    assert first["id"] != last["id"] and first["series_id"] == last["series_id"]
    assert first["start"] == "2030-06-07T11:00:00+07:00"
    assert last["start"] == "2030-06-22T14:00:00+07:00"
    calendar(profile, today)
    assert [row["title"] for row in agenda.list_upcoming()] == ["Выставка"]
    profile.unlink()
    with pytest.raises(google_calendar.CalendarError):
        agenda.list_upcoming()


def test_native_choice_and_cancel_do_not_replace_valid_calendar(profile, monkeypatch):
    calendar(profile)
    invalid = profile.with_name("broken.ics")
    invalid.write_text("test")
    monkeypatch.setattr(app.sys, "platform", "darwin")
    answers = iter([str(profile), "", str(invalid)])
    monkeypatch.setattr(app.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(stdout=next(answers) + "\n"))
    client = app.app.test_client()
    url = "/api/meeting-calendar"
    assert not client.get(url).json["configured"]
    assert client.post(url + "/choose").json == {"configured": True, "filename": profile.name}
    assert client.post(url + "/choose").json == {"cancelled": True}
    assert client.post(url + "/choose").status_code == 400
    assert client.get(url).json["filename"] == profile.name
    assert not client.post(url + "/disconnect").json["configured"]
    assert profile.exists()
