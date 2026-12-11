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
        expected = (tp.utils.krasnoyarsk_now() + timedelta(days=1)).strftime("%Y-%m-%d") + " 10:00"
        assert tp._parse_due("завтра 10:00") == expected
        assert tp._parse_due("завтра в 10:00") == expected

    def test_today_no_time(self):
        assert tp._parse_due("сегодня") == tp.utils.krasnoyarsk_now().strftime("%Y-%m-%d")

    def test_iso_and_ru_formats(self):
        assert tp._parse_due("2026-07-20 15:00") == "2026-07-20 15:00"
        assert tp._parse_due("20.07.2026") == "2026-07-20"
        assert tp._parse_due("20.07").endswith("-07-20")

    def test_garbage(self):
        assert tp._parse_due("когда-нибудь") is None
        assert tp._parse_due("") is None


class TestQuickTask:
    @pytest.mark.parametrize(("line", "title", "due"), [
        ("Купить 10 конвертов", "Купить 10 конвертов", None),
        ("Проверить договор от 02.12.2020", "Проверить договор от 02.12.2020", None),
        ("Установить приложение версии 2.5", "Установить приложение версии 2.5", None),
        ("Перенести встречу с 12.12 на 15.12 2030-01-20", "Перенести встречу с 12.12 на 15.12", "2030-01-20"),
        ("Обсудить завтра ремонт", "Обсудить завтра ремонт", None),
        ("Уточнить завтра в офисе детали", "Уточнить завтра в офисе детали", None),
        ("Заполнить анкету 20.07.2026", "Заполнить анкету", "2026-07-20"),
        ("Отправить до 2030-02-28 в 0", "Отправить", "2030-02-28 00:00"),
        ("Позвонить 01.05.2030 в 9:05", "Позвонить", "2030-05-01 09:05"),
    ])
    def test_extracts_only_due_suffix(self, line, title, due):
        assert tp.preview_quick_task(line) == {"text": title, "due": due, "clarification": ""}

    @pytest.mark.parametrize(("line", "title"), [
        ("Перенести встречу с 12.12.2026 на 15.12.2026", "Перенести встречу с 12.12.2026 на 15.12.2026"),
        ("Встретиться завтра или послезавтра", "Встретиться"),
    ])
    def test_two_dates_require_a_choice(self, line, title):
        preview = tp.preview_quick_task(line)
        assert preview["text"] == title
        assert not preview["due"]
        assert preview["clarification"]

    def test_quick_dates_use_the_cabinet_day_and_next_real_date(self, monkeypatch):
        from datetime import timezone
        # Один и тот же момент: в UTC ещё 31 декабря, в кабинете уже 1 января.
        cabinet_now = datetime.fromisoformat("2027-01-01T00:05:00+07:00")
        assert cabinet_now.astimezone(timezone.utc).day == 31
        monkeypatch.setattr(tp.utils, "krasnoyarsk_now", lambda: cabinet_now)
        assert tp.preview_quick_task("Позвонить сегодня")["due"] == "2027-01-01"
        assert tp.preview_quick_task("Позвонить завтра, в 10")["due"] == "2027-01-02 10:00"
        assert tp.preview_quick_task("Подать заявление 29.02")["due"] == "2028-02-29"
        assert tp.preview_quick_task("Подать заявление 31.12")["due"] == "2027-12-31"
        assert tp.preview_quick_task("Сверить договор 31.12.2026")["due"] == "2026-12-31"
        import day_dispatcher
        tp.add_task("Проверить документ", "сегодня 00:04")
        tp.add_task("Подготовить письмо", "сегодня 00:06")
        overview = day_dispatcher.get_overview()
        assert overview["date"] == "2027-01-01"
        assert overview["summary"]["overdue"] == overview["summary"]["today"] == 1
        assert {task["text"] for task in tp.check_reminders()} == {"Проверить документ"}
        assert "Подготовить письмо" in tp.today_plan_text()

    def test_ambiguous_time_does_not_drop_context_after_it(self):
        line = "Позвонить завтра в 10 по согласованию с врачом"
        preview = tp.preview_quick_task(line)
        assert preview["clarification"] and preview["text"] == line

    def test_relative_preview_becomes_fixed_before_saving(self):
        preview = tp.preview_quick_task("Отправить документы завтра в 10")
        assert preview["due"] == (tp.utils.krasnoyarsk_now() + timedelta(days=1)).strftime("%Y-%m-%d") + " 10:00"
        assert tp.list_tasks() == []
        entry = tp.add_task(preview["text"], preview["due"])
        db.reset_connection()
        persisted, = tp.list_tasks()
        assert (persisted["id"], persisted["text"], persisted["due"]) == (
            entry["id"], "Отправить документы", preview["due"],
        )

    @pytest.mark.parametrize("suffix", [
        "завтра в 24:00", "завтра в 10:65", "завтра в 10 или 12", "к 10:00 или 11:00", "в пятницу в 10",
        "31.02.2030", "2030-13-01 в 11", "завтра вечером", "в 10:30",
    ])
    def test_ambiguous_or_invalid_due_requests_clarification(self, suffix):
        preview = tp.preview_quick_task("Позвонить " + suffix)
        assert preview["text"] == "Позвонить"
        assert preview["due"] is None
        assert preview["clarification"]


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
        today = tp.utils.krasnoyarsk_now().strftime("%Y-%m-%d")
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
        past = (tp.utils.krasnoyarsk_now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
        tp.add_task("Напомнить про бронь", past)
        fired = tp.check_reminders()
        assert len(fired) == 1
        # второй раз не срабатывает
        assert tp.check_reminders() == []

    def test_future_not_fired(self):
        future = (tp.utils.krasnoyarsk_now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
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
