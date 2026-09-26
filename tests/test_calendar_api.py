# -*- coding: utf-8 -*-
"""Flask API Google Calendar не раскрывает секреты и требует подтверждение."""

import action_center
import app as app_module


def setup_function():
    action_center._center.clear()


def teardown_function():
    action_center._center.clear()


def test_status_is_no_store_and_safe(monkeypatch):
    monkeypatch.setattr(
        app_module.google_calendar,
        "status",
        lambda: {
            "available": True,
            "configured": True,
            "connected": False,
            "timezone": "Asia/Krasnoyarsk",
            "detail": "Нужно подключить.",
        },
    )
    response = app_module.app.test_client().get("/api/google-calendar/status")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert "token" not in str(response.get_json()).lower()


def test_event_route_queues_then_executes_once(monkeypatch):
    created = []
    payload = {
        "title": "Встреча",
        "start": "2026-07-28T15:00+07:00",
        "end": "2026-07-28T16:00+07:00",
        "timezone": "Asia/Krasnoyarsk",
    }
    monkeypatch.setattr(app_module.google_calendar, "find_conflicts", lambda _event: [])
    monkeypatch.setattr(
        app_module.google_calendar,
        "create_event",
        lambda event: created.append(event) or {"title": event["title"]},
    )
    client = app_module.app.test_client()
    proposed = client.post("/api/google-calendar/events", json=payload)
    assert proposed.status_code == 202
    action = proposed.get_json()["action"]
    assert created == []
    assert "payload" not in action
    assert "Asia/Krasnoyarsk" in action["description"]
    assert client.post(f"/api/actions/{action['id']}/confirm").status_code == 200
    assert len(created) == 1
    assert client.post(f"/api/actions/{action['id']}/confirm").status_code == 409
    assert len(created) == 1


def test_cross_site_calendar_write_is_blocked():
    response = app_module.app.test_client().post(
        "/api/google-calendar/events",
        json={},
        headers={
            "Origin": "https://attacker.example",
            "Sec-Fetch-Site": "cross-site",
        },
    )
    assert response.status_code == 403


def test_days_outside_bound_are_rejected():
    response = app_module.app.test_client().get(
        "/api/google-calendar/events?days=31"
    )
    assert response.status_code == 400


def test_conflicts_route_returns_precheck_payload(monkeypatch):
    client = app_module.app.test_client()
    payload = {
        "title": "Пересечение",
        "start": "2026-07-29T12:00+07:00",
        "end": "2026-07-29T13:00+07:00",
        "timezone": "Asia/Krasnoyarsk",
    }
    monkeypatch.setattr(
        app_module.google_calendar,
        "find_conflicts",
        lambda event: [{"title": "Старое", "start": "2026-07-29T12:15+07:00", "end": "2026-07-29T12:45+07:00"}],
    )

    response = client.post("/api/google-calendar/conflicts", json=payload)
    assert response.status_code == 200
    data = response.get_json()
    assert data["ok"] is True
    assert data["count"] == 1
    assert data["conflicts"][0]["title"] == "Старое"
