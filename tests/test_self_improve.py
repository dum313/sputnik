# -*- coding: utf-8 -*-
"""Измеримое самоулучшение: замер, опыт, откат при отсутствии пользы."""

import json
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import self_improve as si  # noqa: E402


def _write_experience(path, records):
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


@pytest.fixture
def knowledge(tmp_path, monkeypatch):
    monkeypatch.setattr(si, "_knowledge_dir", lambda: str(tmp_path))
    return tmp_path


def _record(minutes_ago, task="подбери квартиру Ивану", success=True,
            tools=None, skill="Подборка"):
    rec = {
        "time": (datetime.now() - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds"),
        "task": task, "skill": skill, "success": success, "summary": "готово",
    }
    if tools is not None:
        rec["tools_used"] = tools
    return rec


# ---------- замер ----------

def test_measure_empty(knowledge):
    assert si.measure()["задач"] == 0


def test_measure_counts_success(knowledge):
    _write_experience(si._experience_path(), [
        _record(10, success=True), _record(20, success=True),
        _record(30, success=False), _record(40, success=True),
    ])
    m = si.measure()
    assert m["задач"] == 4
    assert m["доведено_до_конца"] == 75.0


def test_tools_not_counted_when_never_recorded(knowledge):
    """Старые записи без поля не должны давать ложный «0% инструментов»."""
    _write_experience(si._experience_path(),
                      [_record(i * 10) for i in range(1, 6)])
    m = si.measure()
    assert m["с_инструментами"] is None, "нельзя считать долю без данных"


def test_tools_counted_when_recorded(knowledge):
    _write_experience(si._experience_path(), [
        _record(10, tools=["crm_clients"]),
        _record(20, tools=[]),
        _record(30, tools=["calculate", "web_search"]),
        _record(40, tools=[]),
    ])
    m = si.measure()
    assert m["с_инструментами"] == 50.0


def test_repeat_question_lowers_quality(knowledge):
    """Переспрос через минуту — признак, что ответ не подошёл."""
    похожие = [
        _record(2, task="какая комиссия у застройщика Портовый"),
        _record(1, task="комиссия застройщика Портовый какая"),
    ]
    _write_experience(si._experience_path(), похожие + [_record(i * 30) for i in range(1, 7)])
    m = si.measure()
    assert m["переспросов"] > 0


def test_thumbs_shift_quality(knowledge):
    базовые = [_record(i * 10) for i in range(1, 11)]
    _write_experience(si._experience_path(), базовые)
    без_оценок = si.measure()["качество"]

    с_минусами = [dict(r, **{"оценка": "👎"}) for r in базовые]
    _write_experience(si._experience_path(), с_минусами)
    assert si.measure()["качество"] < без_оценок


def test_reliability_threshold(knowledge):
    _write_experience(si._experience_path(), [_record(5), _record(10)])
    assert si.measure()["достоверно"] is False


# ---------- опыты ----------

@pytest.fixture
def skill_file(tmp_path):
    path = tmp_path / "навык.md"
    path.write_text("исходный текст навыка", encoding="utf-8")
    return str(path)


def test_experiment_needs_baseline(knowledge, skill_file):
    _write_experience(si._experience_path(), [_record(10)])   # мало данных
    res = si.start_experiment(skill_file, "тон", "новый текст", "станет лучше")
    assert res["ok"] is False
    assert "Мало данных" in res["error"]


def test_experiment_applies_and_backs_up(knowledge, skill_file):
    _write_experience(si._experience_path(), [_record(i * 10) for i in range(1, 12)])
    res = si.start_experiment(skill_file, "короче", "новый текст", "короче — лучше")
    assert res["ok"] is True
    assert open(skill_file, encoding="utf-8").read() == "новый текст"
    assert os.path.exists(res["опыт"]["копия"]), "копия для отката обязана быть"


def test_only_one_experiment_at_a_time(knowledge, skill_file):
    _write_experience(si._experience_path(), [_record(i * 10) for i in range(1, 12)])
    si.start_experiment(skill_file, "а", "текст 1", "гипотеза 1")
    second = si.start_experiment(skill_file, "б", "текст 2", "гипотеза 2")
    assert second["ok"] is False, "два опыта разом — не понять, что подействовало"


def _pretend_week_passed(minutes: int = 90):
    """Сдвинуть начало опыта в прошлое — будто испытательный срок прошёл.

    Иначе задачи, записанные в тесте «минуту назад», окажутся раньше старта
    опыта и в замер не попадут.
    """
    данные = si._load_experiments()
    for опыт in данные.get("опыты", []):
        if опыт.get("состояние") == "идёт":
            опыт["начат"] = (datetime.now() - timedelta(minutes=minutes)
                             ).isoformat(timespec="seconds")
    si._save_experiments(данные)


def test_rollback_when_no_improvement(knowledge, skill_file):
    """Не помогло — возвращаем как было."""
    _write_experience(si._experience_path(),
                      [_record(120 + i * 10) for i in range(1, 12)])
    si.start_experiment(skill_file, "тон", "новый текст", "гипотеза")
    _pretend_week_passed()

    # после начала опыта работа пошла хуже: половина задач с ошибкой
    записи = [_record(120 + i * 10) for i in range(1, 12)]
    записи += [_record(i, success=(i % 2 == 0)) for i in range(1, 11)]
    _write_experience(si._experience_path(), записи)

    res = si.check_experiment(force=True)
    assert res["ok"] is True
    assert res["улучшение"] is False
    assert open(skill_file, encoding="utf-8").read() == "исходный текст навыка"


def test_keeps_change_when_better(knowledge, skill_file):
    плохие = [_record(120 + i * 10, success=(i % 3 != 0)) for i in range(1, 12)]
    _write_experience(si._experience_path(), плохие)
    si.start_experiment(skill_file, "тон", "новый текст", "гипотеза")
    _pretend_week_passed()

    хорошие = плохие + [_record(i, success=True) for i in range(1, 11)]
    _write_experience(si._experience_path(), хорошие)

    res = si.check_experiment(force=True)
    assert res["улучшение"] is True
    assert open(skill_file, encoding="utf-8").read() == "новый текст"


def test_check_too_early(knowledge, skill_file):
    _write_experience(si._experience_path(), [_record(i * 10) for i in range(1, 12)])
    si.start_experiment(skill_file, "тон", "новый", "гипотеза")
    res = si.check_experiment(force=False)
    assert res["ok"] is False and "рано" in res["error"]


# ---------- отчёт ----------

def test_report_readable(knowledge):
    _write_experience(si._experience_path(),
                      [_record(i * 60, tools=["crm_clients"]) for i in range(1, 15)])
    text = si.report()
    assert "Как я работаю" in text
    assert "Доведено до конца" in text


def test_report_when_no_tasks(knowledge):
    _write_experience(si._experience_path(), [])
    assert "задач не было" in si.report()
