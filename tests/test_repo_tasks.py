# -*- coding: utf-8 -*-
"""repo_tasks.py — SQLite source of truth для задач (Этап 3)."""

import sqlite3

import pytest

import db
import repo_tasks as tasks


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_add_and_list_task():
    created = tasks.add_task("Позвонить Ивану", "2026-08-22 10:00")
    assert created["id"] > 0
    assert created["text"] == "Позвонить Ивану"
    assert created["done"] is False
    assert tasks.list_tasks() == [created]


def test_creation_receipts_after_migration_preserve_legacy_tasks(monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(db, "MIGRATIONS", [(v, sql) for v, sql in db.MIGRATIONS if v < 13])
        original = tasks.add_task("Существующая задача", "2026-04-01")
        db.reset_connection()
    assert tasks.get_task(original["id"]) == original
    assert tasks.add_task("Существующая задача", "2026-04-01")["id"] != original["id"]


def test_concurrent_task_creation_replays_once_and_cannot_restore_a_deleted_task():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    db.get_connection()
    start = Barrier(2)
    def submit():
        try:
            start.wait(timeout=5)
            return tasks.add_task("Одна задача", request_id="concurrent-create")
        finally:
            db.reset_connection()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        first, second = [future.result() for future in futures]
    assert first == second
    assert tasks.list_tasks() == [first]
    tasks.remove_task(first["id"])
    with pytest.raises(tasks.TaskCreationConflict, match="удалена"):
        tasks.add_task("Одна задача", request_id="concurrent-create")
    assert tasks.list_tasks() == []


def test_list_tasks_excludes_done_by_default():
    t = tasks.add_task("Сделать X")
    tasks.complete_task(t["id"])
    assert tasks.list_tasks() == []
    assert tasks.list_tasks(include_done=True)[0]["done"] is True


def test_list_tasks_filters_by_day():
    tasks.add_task("Сегодня", "2026-08-22 10:00")
    tasks.add_task("Завтра", "2026-08-23 10:00")
    tasks.add_task("Без срока")
    today = [t["text"] for t in tasks.list_tasks(day="2026-08-22")]
    assert "Сегодня" in today
    assert "Без срока" in today  # задачи без срока видны на любой день
    assert "Завтра" not in today


def test_complete_task_sets_completed_at_and_is_idempotent():
    t = tasks.add_task("X")
    assert tasks.complete_task(t["id"]) is True
    assert tasks.complete_task(t["id"]) is False  # уже выполнена
    conn = db.get_connection()
    row = conn.execute("SELECT completed_at FROM tasks WHERE id=?", (t["id"],)).fetchone()
    assert row["completed_at"] is not None


def test_completed_at_done_consistency_enforced_even_via_repo():
    t = tasks.add_task("X")
    tasks.complete_task(t["id"])
    conn = db.get_connection()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tasks SET completed_at = NULL WHERE id = ?", (t["id"],))


def test_remove_task():
    t = tasks.add_task("Удалить меня")
    assert tasks.remove_task(t["id"]) is True
    assert tasks.get_task(t["id"]) is None
    assert tasks.remove_task(t["id"]) is False


def test_set_due_updates_active_task_only():
    t = tasks.add_task("X", "2026-01-01")
    updated = tasks.set_due(t["id"], "2026-08-23")
    assert updated["due"] == "2026-08-23"

    tasks.complete_task(t["id"])
    assert tasks.set_due(t["id"], "2026-09-01") is None  # выполненную не двигаем


def test_set_due_resets_notified_flag():
    t = tasks.add_task("X", "2026-01-01 09:00")
    tasks.mark_notified([t["id"]])
    updated = tasks.set_due(t["id"], "2026-01-02 09:00")
    assert updated["notified"] is False


def test_check_reminders_fires_once_and_marks_notified():
    t = tasks.add_task("Напомнить", "2026-08-21 10:00")
    fired = tasks.check_reminders("2026-08-21 10:05")
    assert [f["id"] for f in fired] == [t["id"]]

    fired_again = tasks.check_reminders("2026-08-21 10:06")
    assert fired_again == []  # notified уже стоит


def test_check_reminders_ignores_future_and_dateless():
    tasks.add_task("Без срока")
    tasks.add_task("В будущем", "2026-12-31 10:00")
    assert tasks.check_reminders("2026-08-21 10:00") == []


def test_record_activity_and_list_activity_newest_first():
    tasks.record_activity("task_completed", "2026-08-21T10:00:00", task_id=1, data={"ok": True})
    tasks.record_activity("task_snoozed", "2026-08-21T10:05:00", task_id=1, data={"minutes": 30})

    activity = tasks.list_activity()
    assert [a["kind"] for a in activity] == ["task_snoozed", "task_completed"]
    assert activity[0]["data"] == {"minutes": 30}


def test_complete_task_and_activity_are_atomic_via_shared_transaction():
    """АУДИТ-КОДА-2026-08-21.md, BIZ-04: обе операции — одна транзакция."""
    t = tasks.add_task("X")
    with db.transaction() as c:
        ok = tasks.complete_task(t["id"], conn=c)
        tasks.record_activity("task_completed", "2026-08-21T10:00:00", task_id=t["id"],
                               data={"ok": ok}, conn=c)

    assert tasks.get_task(t["id"])["done"] is True
    activity = tasks.list_activity()
    assert activity[0]["kind"] == "task_completed"
    assert activity[0]["task_id"] == t["id"]


def test_atomic_transaction_rolls_back_both_on_failure():
    t = tasks.add_task("X")
    with pytest.raises(ValueError):
        with db.transaction() as c:
            tasks.complete_task(t["id"], conn=c)
            tasks.record_activity("task_completed", "now", task_id=t["id"], conn=c)
            raise ValueError("синтетический сбой после обеих операций")

    assert tasks.get_task(t["id"])["done"] is False  # откатилось
    assert tasks.list_activity() == []  # тоже откатилось


def test_add_task_с_conn_виден_в_той_же_транзакции_и_откатывается_вместе():
    """Нужно для diary.py (Этап 4): создание задачи из дневниковой записи и
    отметка workflow-шага DONE должны быть одной транзакцией — либо задача
    создана и шаг отмечен, либо ни то, ни другое."""
    with db.transaction() as c:
        created = tasks.add_task("Позвонить клиенту", conn=c)
        assert created["id"] > 0
        # видно в той же транзакции до commit (общее thread-local соединение)
        assert tasks.get_task(created["id"])["text"] == "Позвонить клиенту"

    assert tasks.get_task(created["id"]) is not None  # закоммитилось

    with pytest.raises(ValueError):
        with db.transaction() as c:
            tasks.add_task("Не должно сохраниться", conn=c)
            raise ValueError("синтетический сбой после add_task")

    assert [t["text"] for t in tasks.list_tasks(include_done=True)] == ["Позвонить клиенту"]


class TestCompletionTrend:
    """completion_trend() — Командный центр, Phase 3 "Task completion trend"."""

    def test_возвращает_запрошенное_число_дней_по_порядку(self):
        result = tasks.completion_trend(days=7)
        assert len(result["days"]) == 7
        dates = [p["date"] for p in result["days"]]
        assert dates == sorted(dates)

    def test_без_активности_все_дни_нулевые(self):
        result = tasks.completion_trend(days=3)
        assert all(p["completed"] == 0 for p in result["days"])

    def test_считает_одиночные_и_bulk_завершения_за_сегодня(self, monkeypatch):
        from datetime import datetime
        local_now = datetime.fromisoformat("2030-01-01T00:05:00+07:00")
        monkeypatch.setattr(tasks.utils, "krasnoyarsk_now", lambda: local_now)
        today = "2030-01-01T00:05:00"
        tasks.record_activity("task_completed", today, task_id=1)
        tasks.record_activity("task_completed", today, task_id=2)
        tasks.record_activity("task_completed_bulk", today, task_id=4)
        tasks.record_activity("task_not_found", today, task_id=3)
        result = tasks.completion_trend(days=1)
        assert result["days"][0]["completed"] == 3

    def test_days_меньше_единицы_вызывает_ошибку(self):
        with pytest.raises(ValueError):
            tasks.completion_trend(days=0)
