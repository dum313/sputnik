# -*- coding: utf-8 -*-
"""Tests for tasks planner (план дня и напоминания)."""

from datetime import datetime, timedelta

import pytest

import db
import tasks_planner as tp


@pytest.fixture(autouse=True)
def tasks_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    # уведомления не показываем в тестах
    monkeypatch.setattr(tp, "_notify", lambda *a, **k: None)
    yield
    db.reset_connection()


class TestParseDue:
    def test_tomorrow_with_time(self):
        expected = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d") + " 10:00"
        assert tp._parse_due("завтра 10:00") == expected
        assert tp._parse_due("завтра в 10:00") == expected

    def test_today_no_time(self):
        assert tp._parse_due("сегодня") == datetime.now().strftime("%Y-%m-%d")

    def test_iso_and_ru_formats(self):
        assert tp._parse_due("2026-07-20 15:00") == "2026-07-20 15:00"
        assert tp._parse_due("20.07.2026") == "2026-07-20"
        assert tp._parse_due("20.07").endswith("-07-20")

    def test_garbage(self):
        assert tp._parse_due("когда-нибудь") is None
        assert tp._parse_due("") is None


class TestTasks:
    def test_add_list_complete_remove(self):
        t1 = tp.add_task("Позвонить Ивану", "сегодня 09:00")
        tp.add_task("Купить бумагу")
        assert len(tp.list_tasks()) == 2
        tp.complete_task(t1["id"])
        active = tp.list_tasks()
        assert len(active) == 1 and active[0]["text"] == "Купить бумагу"
        tp.remove_task(active[0]["id"])
        assert tp.list_tasks() == []

    def test_today_plan_text(self):
        today = datetime.now().strftime("%Y-%m-%d")
        tp.add_task("Показ в Эко", "сегодня 15:00")
        tp.add_task("Старое дело", "01.01.2020")
        text = tp.today_plan_text()
        assert "Показ в Эко" in text
        assert "Просрочено" in text

    def test_empty_plan(self):
        assert "задач нет" in tp.today_plan_text()

    def test_complete_task_пишет_activity_для_общего_тренда(self):
        task = tp.add_task("Закрыть через старую панель")
        assert tp.complete_task(task["id"]) is True
        import repo_tasks
        activity = repo_tasks.list_activity()
        assert activity[0]["kind"] == "task_completed"
        assert activity[0]["task_id"] == task["id"]


class TestReminders:
    def test_fires_when_due(self):
        past = (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
        tp.add_task("Напомнить про бронь", past)
        fired = tp.check_reminders()
        assert len(fired) == 1
        # второй раз не срабатывает
        assert tp.check_reminders() == []

    def test_future_not_fired(self):
        future = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
        tp.add_task("Будущее дело", future)
        assert tp.check_reminders() == []

    def test_dateonly_not_fired(self):
        tp.add_task("Без времени", "сегодня")
        assert tp.check_reminders() == []


class TestTools:
    def test_task_tools(self):
        import web_tools
        r = web_tools.run_tool("task_add", {"text": "Позвонить Анне", "due": "завтра 11:00"})
        assert "Позвонить Анне" in r
        assert "Позвонить Анне" not in web_tools.run_tool("task_list", {})  # завтра, не сегодня
        done = web_tools.run_tool("task_done", {"text": "позвонить анне"})
        assert "Готово" in done
