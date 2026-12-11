# -*- coding: utf-8 -*-

from datetime import datetime
import json
import threading

import pytest

import db
import day_dispatcher
import repo_tasks
import storage


@pytest.fixture
def dispatcher_files(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(day_dispatcher, "SETTINGS_FILE", str(settings_file))
    monkeypatch.setattr(day_dispatcher, "STATE_FILE", str(state_file))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield settings_file, state_file
    db.reset_connection()


def _seed_tasks(*tasks):
    """Задачи с явным id/done/notified — напрямую в SQLite, в обход
    repo_tasks.add_task() (который не даёт задавать их при создании)."""
    with db.transaction() as c:
        for t in tasks:
            completed_at = "2026-07-27 00:00:00" if t.get("done") else None
            c.execute(
                "INSERT INTO tasks (id, text, due, done, notified, "
                "created_at, completed_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))",
                (
                    t["id"], t["text"], t.get("due"),
                    int(bool(t.get("done"))), int(bool(t.get("notified"))),
                    t.get("created", "2026-07-27") + " 00:00:00",
                    completed_at,
                ),
            )


def _activity_rows():
    conn = db.get_connection()
    return [dict(row) for row in conn.execute(
        "SELECT * FROM task_activity ORDER BY id"
    )]


def _task(task_id, text, due, *, done=False, notified=False):
    return {
        "id": task_id,
        "text": text,
        "due": due,
        "done": done,
        "notified": notified,
        "created": "2026-07-27",
    }


def test_overview_has_timeline_focus_settings_and_safe_activity(
    dispatcher_files,
):
    _seed_tasks(
        _task(1, "Просроченный приватный текст", "2026-07-27 08:00"),
        _task(2, "Встреча", "2026-07-27 11:00"),
        _task(3, "Без срока", None),
        _task(4, "Готово", "2026-07-27 09:00", done=True),
        _task(5, "Завтра", "2026-07-28 10:00"),
    )
    now = datetime(2026, 7, 27, 10, 0)

    day_dispatcher.complete(999, now=now)
    overview = day_dispatcher.get_overview(now=now)

    assert overview["date"] == "2026-07-27"
    assert overview["greeting"] == "Доброе утро"
    assert overview["summary"] == {
        "active": 4,
        "today": 1,
        "overdue": 1,
        "undated": 1,
        "completed_today": 1,
    }
    assert [item["bucket"] for item in overview["timeline"]] == [
        "overdue",
        "today",
        "undated",
        "completed",
    ]
    assert overview["focus"]["id"] == 1
    assert overview["focus"]["reason"] == "overdue"
    assert overview["settings"]["notify_minutes"] == [60, 15, 0]
    assert overview["activity"][0]["kind"] == "task_not_found"
    assert "text" not in json.dumps(
        overview["activity"], ensure_ascii=False
    ).lower()
    assert "приватный" not in json.dumps(
        overview["activity"], ensure_ascii=False
    ).lower()


def test_complete_uses_tasks_planner_and_records_only_identifier(
    dispatcher_files,
):
    _settings_file, state_file = dispatcher_files
    _seed_tasks(_task(7, "Позвонить конкретному человеку", "2026-07-27 12:00"))
    now = datetime(2026, 7, 27, 11, 0)

    result = day_dispatcher.complete(7, now=now)

    assert result == {
        "ok": True,
        "task_id": 7,
        "completed_at": "2026-07-27T11:00:00",
    }
    assert repo_tasks.get_task(7)["done"] is True
    # Личный текст задачи не должен попасть ни в JSON-состояние, ни в
    # activity-журнал SQLite — только технический task_id.
    raw_state = state_file.read_text(encoding="utf-8") if state_file.exists() else ""
    assert "Позвонить" not in raw_state
    activity = _activity_rows()
    assert activity[-1]["kind"] == "task_completed"
    assert activity[-1]["task_id"] == 7
    assert "Позвонить" not in json.dumps(activity, ensure_ascii=False)


def test_snooze_atomically_moves_due_and_resets_old_notification(
    dispatcher_files,
):
    _seed_tasks(_task(2, "Скрытый текст", "2026-07-27 09:00", notified=True))

    result = day_dispatcher.snooze(
        2,
        30,
        now=datetime(2026, 7, 27, 10, 5),
    )

    assert result["ok"] is True
    assert result["due"] == "2026-07-27 10:35"
    stored = repo_tasks.get_task(2)
    assert stored["due"] == "2026-07-27 10:35"
    assert stored["notified"] is False
    activity = _activity_rows()
    assert activity[-1]["kind"] == "task_snoozed"
    assert json.loads(activity[-1]["data_json"])["minutes"] == 30
    assert "Скрытый текст" not in json.dumps(activity, ensure_ascii=False)


def test_settings_are_validated_normalized_and_atomic(dispatcher_files):
    _settings_file, _state_file = dispatcher_files

    settings = day_dispatcher.update_settings(
        {
            "enabled": False,
            "morning_time": "07:35",
            "notify_minutes": [0, 15, 60, 15],
        },
        now=datetime(2026, 7, 27, 7, 0),
    )

    assert settings == {
        "enabled": False,
        "morning_time": "07:35",
        "notify_minutes": [60, 15, 0],
    }
    assert day_dispatcher.get_settings() == settings
    assert storage.load_json(_settings_file, {}) == settings
    with pytest.raises(ValueError):
        day_dispatcher.update_settings({"morning_time": "25:00"})
    with pytest.raises(ValueError):
        day_dispatcher.update_settings({"unknown": True})


def test_poll_emits_60_15_0_once_and_never_persists_task_text(
    dispatcher_files,
):
    _settings_file, state_file = dispatcher_files
    _seed_tasks(_task(1, "Личный секрет задачи", "2026-07-27 10:00"))
    delivered = []

    for hour, minute, expected in (
        (9, 0, 60),
        (9, 45, 15),
        (10, 0, 0),
    ):
        now = datetime(2026, 7, 27, hour, minute)
        first = day_dispatcher.poll(
            now=now,
            notifier=lambda event: delivered.append(event),
        )
        second = day_dispatcher.poll(
            now=now,
            notifier=lambda event: delivered.append(event),
        )
        reminders = [
            item
            for item in first["notifications"]
            if item["kind"] == "task_reminder"
        ]
        assert [item["minutes_before"] for item in reminders] == [expected]
        assert second["notifications"] == []

    task_events = [
        event for event in delivered if event["kind"] == "task_reminder"
    ]
    assert [event["minutes_before"] for event in task_events] == [60, 15, 0]
    assert all(event["message"] == "Личный секрет задачи" for event in task_events)
    state_text = state_file.read_text(encoding="utf-8")
    assert "Личный секрет задачи" not in state_text
    assert "message" not in state_text
    activity = _activity_rows()
    assert "Личный секрет задачи" not in json.dumps(activity, ensure_ascii=False)


def test_poll_sends_morning_summary_once_and_disabled_mode_is_quiet(
    dispatcher_files,
):
    _seed_tasks(_task(1, "Сегодня", "2026-07-27 12:00"))
    delivered = []
    now = datetime(2026, 7, 27, 8, 0)

    first = day_dispatcher.poll(now, notifier=delivered.append)
    second = day_dispatcher.poll(now, notifier=delivered.append)

    assert [item["kind"] for item in first["notifications"]] == [
        "morning_overview"
    ]
    assert second["notifications"] == []
    day_dispatcher.update_settings(enabled=False, now=now)
    quiet = day_dispatcher.poll(
        datetime(2026, 7, 28, 8, 0),
        notifier=delivered.append,
    )
    assert quiet["enabled"] is False
    assert quiet["notifications"] == []


def test_morning_summary_catches_up_after_short_sleep_not_in_evening(
    dispatcher_files,
):
    delivered = []
    caught_up = day_dispatcher.poll(
        datetime(2026, 7, 27, 8, 35),
        notifier=delivered.append,
    )

    assert [item["kind"] for item in caught_up["notifications"]] == [
        "morning_overview"
    ]

    dispatcher_files[1].unlink()
    too_late = day_dispatcher.poll(
        datetime(2026, 7, 27, 18, 0),
        notifier=delivered.append,
    )
    assert too_late["notifications"] == []


def test_completed_overdue_task_is_counted_on_completion_day(
    dispatcher_files,
):
    _seed_tasks(_task(19, "Старое дело", "2026-07-26 12:00"))
    now = datetime(2026, 7, 27, 10, 0)

    day_dispatcher.complete(19, now=now)
    overview = day_dispatcher.get_overview(now=now)

    assert overview["summary"]["completed_today"] == 1
    assert overview["timeline"][0]["id"] == 19
    assert overview["timeline"][0]["bucket"] == "completed"


def test_overview_keeps_single_and_bulk_completions_after_twenty_newer_events(dispatcher_files):
    now = datetime(2026, 7, 27, 12, 0)
    _seed_tasks(
        _task(1, "Вчерашний срок", "2026-07-26"),
        _task(2, "Без срока", None),
        _task(3, "Старое завершение", None),
    )
    day_dispatcher.complete(1, now=now)
    assert repo_tasks.complete_task(2, activity_at=now.isoformat(), activity_kind="task_completed_bulk")
    assert repo_tasks.complete_task(3, activity_at="2026-07-26T12:00:00")
    for _ in range(22):
        repo_tasks.record_activity("task_not_found", now.isoformat())

    overview = day_dispatcher.get_overview(now=now)
    assert len(overview["activity"]) == 20
    assert {item["kind"] for item in overview["activity"]} == {"task_not_found"}
    assert {task["id"] for task in overview["timeline"]} == {1, 2}
    assert {task["bucket"] for task in overview["timeline"]} == {"completed"}
    assert overview["summary"]["completed_today"] == 2
    assert overview["progress"] == {"done": 3, "total": 3}


def test_overview_migrates_legacy_completions_at_local_midnight(dispatcher_files, monkeypatch):
    now = datetime.fromisoformat("2026-07-27T12:00:00+07:00")
    with monkeypatch.context() as old:
        old.setattr(db, "MIGRATIONS", [(v, sql) for v, sql in db.MIGRATIONS if v < 14])
        _seed_tasks(*(_task(i, "Архивная задача", "2026-07-27", done=True) for i in range(1, 5)))
        with db.transaction() as c:
            c.executemany("UPDATE tasks SET completed_at = ? WHERE id = ?", [
                ("2026-07-26 16:59:59", 1), ("2026-07-26 17:00:00", 2),
                ("2026-07-27T23:59:59+07:00", 3), ("2026-07-27 17:00:00", 4),
            ])
        db.reset_connection()
    overview = day_dispatcher.get_overview(now=now)
    assert [task["id"] for task in overview["timeline"]] == [2, 3]
    assert overview["summary"]["completed_today"] == 2
    assert overview["progress"] == {"done": 4, "total": 4}


def test_failed_notifier_is_not_deduplicated_and_can_retry(
    dispatcher_files,
):
    _seed_tasks(_task(3, "Повторить уведомление", "2026-07-27 10:00"))
    now = datetime(2026, 7, 27, 9, 45)

    failed = day_dispatcher.poll(
        now,
        notifier=lambda _event: (_ for _ in ()).throw(RuntimeError("fail")),
    )
    delivered = []
    retried = day_dispatcher.poll(
        datetime(2026, 7, 27, 9, 46),
        notifier=delivered.append,
    )

    assert failed["notifications"] == []
    assert all(item["error"] == "notifier_failed" for item in failed["failures"])
    task_retries = [
        item for item in retried["notifications"]
        if item["kind"] == "task_reminder"
    ]
    delivered_tasks = [
        item for item in delivered if item["kind"] == "task_reminder"
    ]
    assert len(task_retries) == 1
    assert len(delivered_tasks) == 1
    assert delivered_tasks[0]["minutes_before"] == 15
    assert delivered_tasks[0]["remaining_minutes"] == 14


def test_move_to_tomorrow_uses_now_not_stale_due(dispatcher_files):
    """АУДИТ-КОДА-2026-08-21.md, BIZ-04: задача, просроченная на месяц,
    после «перенести на завтра» должна оказаться завтра от СЕГОДНЯ, а не
    на день позже своей старой (давно прошедшей) даты."""
    _seed_tasks(_task(42, "Просрочено давно", "2026-06-01 09:00"))
    now = datetime(2026, 8, 21, 10, 0)

    result = day_dispatcher.move_to_tomorrow(42, now=now)

    assert result["ok"] is True
    assert result["due"] == "2026-08-22 09:00"  # завтра от now, время сохранено


def test_parallel_poll_delivers_each_event_once(dispatcher_files):
    _seed_tasks(_task(11, "Один раз", "2026-07-27 10:00"))
    now = datetime(2026, 7, 27, 9, 0)
    start = threading.Barrier(3)
    delivered = []
    delivered_lock = threading.Lock()

    def notifier(event):
        with delivered_lock:
            delivered.append(event["id"])

    def worker():
        start.wait(timeout=1)
        day_dispatcher.poll(now, notifier=notifier)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    start.wait(timeout=1)
    for thread in threads:
        thread.join(timeout=2)

    assert all(not thread.is_alive() for thread in threads)
    assert len(delivered) == len(set(delivered)) == 2
