# -*- coding: utf-8 -*-
"""HTTP-контракт и системная доставка «Диспетчера дня»."""

import app as app_module


def test_tasks_get_completed_history_is_explicit_opt_in(monkeypatch):
    calls = []

    def list_tasks(day=None, include_done=False):
        calls.append((day, include_done))
        return []

    monkeypatch.setattr(app_module.tasks_planner, "list_tasks", list_tasks)
    monkeypatch.setattr(app_module.tasks_planner, "today_plan_text", lambda: "")
    client = app_module.app.test_client()

    assert client.get("/api/tasks").status_code == 200
    assert client.get("/api/tasks?day=2026-08-24&include_done=1").status_code == 200
    assert calls == [(None, False), ("2026-08-24", True)]


def test_quick_preview_endpoint_is_read_only_and_validates_input(monkeypatch):
    def unexpected_write(*args, **kwargs):
        raise AssertionError("Предпросмотр не должен создавать задачу")

    monkeypatch.setattr(app_module.tasks_planner, "add_task", unexpected_write)
    client = app_module.app.test_client()
    response = client.post("/api/tasks/preview", json={"text": "Встреча 2030-07-20 в 9"})
    assert response.status_code == 200
    assert response.get_json() == {"text": "Встреча", "due": "2030-07-20 09:00", "clarification": ""}
    assert client.post("/api/tasks/preview", json={"text": []}).status_code == 400


def test_task_retry_after_lost_response_uses_original_id(tmp_path, monkeypatch):
    import db

    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "retry.db"))
    db.reset_connection()
    try:
        client = app_module.app.test_client()
        request = {"request_id": "synthetic-retry", "text": "Проверить макет", "due": "2030-05-02 10:30"}
        # Сервер завершил запись, но клиент не получил/не обработал первый ответ.
        assert client.post("/api/tasks", json=request).status_code == 200
        first, = client.get("/api/tasks").get_json()["tasks"]
        db.reset_connection()
        repeated = client.post("/api/tasks", json=request)
        assert repeated.status_code == 200
        assert repeated.get_json()["entry"] == first
        assert client.post("/api/tasks", json={**request, "text": "Другое дело"}).status_code == 409
        assert client.get("/api/tasks").get_json()["tasks"] == [first]
    finally:
        db.reset_connection()


def test_day_overview_exposes_dispatcher_without_mutation(monkeypatch):
    overview = {
        "date": "2026-07-27",
        "greeting": "Добрый день",
        "summary": {"active": 2, "today": 1, "overdue": 0, "completed_today": 1},
        "timeline": [],
        "focus": None,
        "settings": {"enabled": True, "morning_time": "08:00", "notify_minutes": [60, 15, 0]},
        "activity": [],
    }
    monkeypatch.setattr(app_module.day_dispatcher, "get_overview", lambda: dict(overview))
    monkeypatch.setattr(app_module.macos_notifications, "is_available", lambda: True)

    response = app_module.app.test_client().get("/api/day/overview")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["date"] == "2026-07-27"
    assert payload["summary"]["active"] == 2
    assert payload["notification_available"] is True


def test_day_actions_validate_and_route_to_exact_task(monkeypatch):
    calls = []
    monkeypatch.setattr(
        app_module.day_dispatcher,
        "complete",
        lambda task_id: calls.append(("complete", task_id)) or {"ok": True, "task_id": task_id},
    )
    monkeypatch.setattr(
        app_module.day_dispatcher,
        "snooze",
        lambda task_id, minutes: calls.append(("snooze", task_id, minutes))
        or {"ok": True, "task_id": task_id, "minutes": minutes},
    )
    client = app_module.app.test_client()

    completed = client.post(
        "/api/day/action",
        json={"action": "complete", "task_id": 7},
    )
    snoozed = client.post(
        "/api/day/action",
        json={"action": "snooze", "task_id": 8, "minutes": 15},
    )
    unknown = client.post(
        "/api/day/action",
        json={"action": "delete", "task_id": 7},
    )

    assert completed.status_code == 200
    assert snoozed.status_code == 200
    assert unknown.status_code == 400
    assert calls == [("complete", 7), ("snooze", 8, 15)]


def test_day_action_reports_validation_and_missing_task(monkeypatch):
    client = app_module.app.test_client()
    monkeypatch.setattr(
        app_module.day_dispatcher,
        "complete",
        lambda _task_id: (_ for _ in ()).throw(ValueError("Неверный task_id")),
    )

    invalid = client.post(
        "/api/day/action",
        json={"action": "complete", "task_id": "bad"},
    )
    assert invalid.status_code == 400
    assert invalid.get_json()["error"] == "Неверный task_id"

    monkeypatch.setattr(
        app_module.day_dispatcher,
        "complete",
        lambda task_id: {"ok": False, "task_id": task_id},
    )
    missing = client.post(
        "/api/day/action",
        json={"action": "complete", "task_id": 404},
    )
    assert missing.status_code == 404


def test_day_action_prepares_google_calendar_action(monkeypatch):
    captured = {}

    def payload_factory(task_id, now=None, duration_minutes=60):
        captured["task_id"] = task_id
        captured["duration_minutes"] = duration_minutes
        return {
            "title": "Встреча с клиентом",
            "description": "Тест",
            "start": "2026-07-27 15:00",
            "end": "2026-07-27 16:00",
            "timezone": "Asia/Krasnoyarsk",
        }

    def queue(payload):
        captured["queued"] = payload
        return {"id": "ac_1", "kind": "calendar.create", "title": "Создать событие"}

    monkeypatch.setattr(
        app_module.day_dispatcher,
        "task_calendar_payload",
        payload_factory,
    )
    monkeypatch.setattr(app_module.google_calendar, "queue_create_action", queue)

    client = app_module.app.test_client()
    response = client.post(
        "/api/day/action",
        json={"action": "calendar", "task_id": 7, "duration_minutes": 75},
    )

    assert response.status_code == 202
    data = response.get_json()
    assert data["requires_confirmation"] is True
    assert data["action"]["kind"] == "calendar.create"
    assert captured["task_id"] == 7
    assert captured["duration_minutes"] == 75
    assert captured["queued"]["timezone"] == "Asia/Krasnoyarsk"
    assert captured["queued"]["start"] == "2026-07-27 15:00"


def test_day_settings_returns_normalized_values(monkeypatch):
    captured = []

    def update(changes):
        captured.append(changes)
        return {
            "enabled": changes["enabled"],
            "morning_time": changes["morning_time"],
            "notify_minutes": sorted(set(changes["notify_minutes"]), reverse=True),
        }

    monkeypatch.setattr(app_module.day_dispatcher, "update_settings", update)
    response = app_module.app.test_client().post(
        "/api/day/settings",
        json={
            "enabled": True,
            "morning_time": "07:45",
            "notify_minutes": [0, 15, 60, 15],
        },
    )

    assert response.status_code == 200
    assert captured[0]["morning_time"] == "07:45"
    assert response.get_json()["settings"]["notify_minutes"] == [60, 15, 0]


def test_notification_adapter_uses_event_text_as_arguments(monkeypatch):
    captured = {}

    def notify(title, message, subtitle="", sound="Glass"):
        captured.update(
            title=title,
            message=message,
            subtitle=subtitle,
            sound=sound,
        )
        return True

    monkeypatch.setattr(app_module.macos_notifications, "notify", notify)
    delivered = app_module._deliver_day_notification(
        {
            "title": "Джарвис · через 15 минут",
            "message": "Позвонить клиенту",
            "due": "2026-07-27 18:00",
        }
    )

    assert delivered is True
    assert captured == {
        "title": "Джарвис · через 15 минут",
        "message": "Позвонить клиенту",
        "subtitle": "2026-07-27 18:00",
        "sound": "Glass",
    }
