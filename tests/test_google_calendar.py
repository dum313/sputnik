# -*- coding: utf-8 -*-
"""Google Calendar: локальная валидация без реальных сетевых запросов."""

import json
import os
import stat

import pytest

import action_center
import google_calendar as calendar


@pytest.fixture(autouse=True)
def calendar_env(tmp_path, monkeypatch):
    directory = tmp_path / "google-calendar"
    monkeypatch.setattr(calendar, "CALENDAR_DIR", str(directory))
    monkeypatch.setattr(calendar, "CLIENT_SECRET_FILE", str(directory / "client_secret.json"))
    monkeypatch.setattr(calendar, "TOKEN_FILE", str(directory / "token.json"))
    calendar._flows.clear()
    action_center._center.clear()
    yield directory
    action_center._center.clear()


def _desktop_secret():
    return {
        "installed": {
            "client_id": "local-id",
            "client_secret": "local-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def test_status_is_safe_and_secret_is_private(calendar_env, monkeypatch):
    monkeypatch.setattr(calendar, "_components_available", lambda: True)
    before = calendar.status()
    assert before["configured"] is False
    assert "path" not in before and "token" not in before

    saved = calendar.save_client_secret(
        json.dumps(_desktop_secret()).encode("utf-8")
    )
    assert saved["configured"] is True
    assert stat.S_IMODE(os.stat(calendar.CLIENT_SECRET_FILE).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(calendar.CALENDAR_DIR).st_mode) == 0o700
    assert "local-secret" not in str(saved)


def test_only_desktop_oauth_json_is_accepted():
    with pytest.raises(ValueError, match="Desktop"):
        calendar.save_client_secret(json.dumps({"web": {}}).encode("utf-8"))


def test_event_normalization_uses_krasnoyarsk_and_bounds_duration():
    event = calendar.normalize_event({
        "title": "Встреча",
        "start": "2026-07-28T15:00",
        "end": "2026-07-28T16:00",
    })
    assert event["timezone"] == "Asia/Krasnoyarsk"
    assert event["start"].endswith("+07:00")
    with pytest.raises(ValueError, match="24"):
        calendar.normalize_event({
            "title": "Слишком долго",
            "start": "2026-07-28T15:00",
            "end": "2026-07-30T16:00",
        })


def test_queue_does_not_write_until_confirmation(monkeypatch):
    payload = {
        "title": "Встреча",
        "start": "2026-07-28T15:00+07:00",
        "end": "2026-07-28T16:00+07:00",
        "timezone": "Asia/Krasnoyarsk",
    }
    created = []
    monkeypatch.setattr(calendar, "find_conflicts", lambda _event: [])
    monkeypatch.setattr(
        calendar,
        "create_event",
        lambda event: created.append(event) or {"title": event["title"]},
    )

    action = calendar.queue_create_action(payload)
    assert created == []
    assert "payload" not in action
    assert "28 июля 2026" in action["description"]
    action_center.confirm_action(action["id"])
    assert len(created) == 1
    with pytest.raises(action_center.ActionConflict):
        action_center.confirm_action(action["id"])
    assert len(created) == 1


class _FakeRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return self.response


class _FakeEvents:
    def __init__(self):
        self.list_kwargs = None
        self.insert_kwargs = None

    def list(self, **kwargs):
        self.list_kwargs = kwargs
        return _FakeRequest({"items": [{
            "id": "1",
            "summary": "Звонок",
            "start": {"dateTime": "2026-07-28T15:00:00+07:00"},
            "end": {"dateTime": "2026-07-28T15:30:00+07:00"},
        }]})

    def insert(self, **kwargs):
        self.insert_kwargs = kwargs
        body = kwargs["body"]
        return _FakeRequest({
            "id": "new",
            "summary": body["summary"],
            "start": body["start"],
            "end": body["end"],
        })


class _FakeService:
    def __init__(self):
        self.events_api = _FakeEvents()

    def events(self):
        return self.events_api


def test_bounded_read_and_primary_calendar_write(monkeypatch):
    service = _FakeService()
    monkeypatch.setattr(calendar, "_service", lambda: service)
    events = calendar.list_upcoming(7)
    assert events[0]["title"] == "Звонок"
    assert service.events_api.list_kwargs["calendarId"] == "primary"
    assert service.events_api.list_kwargs["singleEvents"] is True
    assert service.events_api.list_kwargs["maxResults"] == 50

    calendar.create_event({
        "title": "Встреча",
        "start": "2026-07-28T15:00+07:00",
        "end": "2026-07-28T16:00+07:00",
        "timezone": "Asia/Krasnoyarsk",
    })
    written = service.events_api.insert_kwargs
    assert written["calendarId"] == "primary"
    assert written["body"]["reminders"] == {"useDefault": True}
    assert written["body"]["start"]["timeZone"] == "Asia/Krasnoyarsk"


def test_days_are_strictly_bounded(monkeypatch):
    monkeypatch.setattr(calendar, "_service", lambda: _FakeService())
    with pytest.raises(ValueError):
        calendar.list_upcoming(0)
    with pytest.raises(ValueError):
        calendar.list_upcoming(31)
