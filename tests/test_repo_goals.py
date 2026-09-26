# -*- coding: utf-8 -*-
"""repo_goals.py — личные цели с измеримым прогрессом (Командный центр,
JARVIS DESIGN SYSTEM AND COMMAND CENTER IMPLEMENTATION, Phase 2/3).

Раньше в проекте не было ни одной сущности "цель с target/current" —
только месячный лимит по категории (finance_budgets) и плоские задачи."""

import pytest

import db
import repo_goals


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_add_goal_создаёт_активную_цель_с_нулевым_прогрессом():
    goal = repo_goals.add_goal("Накопить на ПВ", 500000, unit="₽", category="финансы")
    assert goal["status"] == "active"
    assert goal["current_value"] == 0
    assert goal["progress_pct"] == 0.0
    assert goal["target_value"] == 500000


def test_add_goal_сразу_выполненная_не_остаётся_active():
    goal = repo_goals.add_goal("Уже накоплено", 10, current_value=10)
    assert goal["status"] == "done"
    assert goal["progress_pct"] == 100.0


def test_add_goal_пустое_название_отклоняется():
    with pytest.raises(ValueError):
        repo_goals.add_goal("   ", 100)


@pytest.mark.parametrize("bad_target", [0, -5, "не число", float("nan"), float("inf")])
def test_add_goal_отклоняет_некорректный_target(bad_target):
    with pytest.raises(ValueError):
        repo_goals.add_goal("Цель", bad_target)


def test_update_progress_считает_процент():
    goal = repo_goals.add_goal("Прочитать книги", 12, unit="книг")
    updated = repo_goals.update_progress(goal["id"], 6)
    assert updated["current_value"] == 6
    assert updated["progress_pct"] == 50.0
    assert updated["status"] == "active"


def test_update_progress_достижение_target_переводит_в_done():
    goal = repo_goals.add_goal("Закрыть сделки", 10, unit="сделок")
    updated = repo_goals.update_progress(goal["id"], 10)
    assert updated["status"] == "done"
    assert updated["progress_pct"] == 100.0


def test_update_progress_несуществующей_цели_возвращает_none():
    assert repo_goals.update_progress(999999, 5) is None


def test_update_progress_отклоняет_отрицательное_значение():
    goal = repo_goals.add_goal("Цель", 100)
    with pytest.raises(ValueError):
        repo_goals.update_progress(goal["id"], -1)


def test_list_goals_по_умолчанию_только_active():
    a = repo_goals.add_goal("Активная", 10)
    b = repo_goals.add_goal("Готовая", 10)
    repo_goals.update_progress(b["id"], 10)  # -> done
    active = repo_goals.list_goals()
    ids = {g["id"] for g in active}
    assert a["id"] in ids
    assert b["id"] not in ids


def test_list_goals_status_none_возвращает_все():
    a = repo_goals.add_goal("Активная", 10)
    b = repo_goals.add_goal("Готовая", 10)
    repo_goals.update_progress(b["id"], 10)
    all_goals = repo_goals.list_goals(status=None)
    ids = {g["id"] for g in all_goals}
    assert {a["id"], b["id"]} <= ids


def test_delete_goal_удаляет_и_подтверждает_отсутствие():
    goal = repo_goals.add_goal("Удалить меня", 10)
    assert repo_goals.delete_goal(goal["id"]) is True
    assert repo_goals.get_goal(goal["id"]) is None


def test_delete_goal_несуществующей_возвращает_false():
    assert repo_goals.delete_goal(999999) is False


@pytest.mark.parametrize("column", ["target_value", "current_value"])
def test_sql_constraint_отклоняет_нечисловое_значение(column):
    conn = db.get_connection()
    values = {
        "title": "Повреждённая цель",
        "category": "личное",
        "target_value": 10,
        "current_value": 0,
        "unit": "",
        "status": "active",
        "created_at": "2026-08-24T12:00:00",
        "updated_at": "2026-08-24T12:00:00",
    }
    values[column] = "не число"
    with pytest.raises(__import__("sqlite3").IntegrityError):
        conn.execute(
            "INSERT INTO goals (title, category, target_value, current_value, unit, "
            "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(values[key] for key in (
                "title", "category", "target_value", "current_value", "unit",
                "status", "created_at", "updated_at",
            )),
        )
