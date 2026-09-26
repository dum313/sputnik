# -*- coding: utf-8 -*-
"""Тесты аналитики."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analytics  # noqa: E402
import db  # noqa: E402
import repo_clients  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def _seed_clients(clients):
    for c in clients:
        repo_clients.add_client(**c)


def test_funnel_and_summary():
    _seed_clients([
        {"name": "А", "stage": "Новый", "wants": "2-к до 6 млн", "nextcall": "завтра"},
        {"name": "Б", "stage": "Новый", "wants": "студия", "nextcall": ""},
        {"name": "В", "stage": "Сделка", "wants": "ЖК «Сказочный»", "nextcall": ""},
        {"name": "Г", "stage": "Отказ", "wants": "", "nextcall": ""},
    ])
    s = analytics.summary()
    assert s["total"] == 4
    assert s["active"] == 2
    assert s["closed_won"] == 1
    assert s["closed_lost"] == 1
    stages = {f["stage"]: f["count"] for f in s["funnel"]}
    assert stages["Новый"] == 2
    # зависшие: только активные без next call (Б); закрытые не считаются
    assert [c["name"] for c in s["stuck"]] == ["Б"]
    names = [w["name"] for w in s["wants"]]
    assert "2-комн" in names and "Студии" in names and "ЖК Сказочный" in names


def test_empty_file():
    s = analytics.summary()
    assert s["total"] == 0 and s["funnel"] == []


def test_crm_audit_finds_missing_fields_and_duplicate_phones():
    _seed_clients([
        {"name": "А", "phone": "+7 999 111-22-33", "stage": "В работе",
         "wants": "", "nextcall": ""},
        {"name": "Б", "phone": "8 (999) 111-22-33", "stage": "Ожидание",
         "wants": "2-к", "nextcall": "2026-07-27"},
        {"name": "В", "phone": "", "stage": "Закрыт",
         "wants": "", "nextcall": ""},
    ])

    audit = analytics.crm_audit()
    assert audit["missing_nextcall"] == 1
    assert audit["missing_phone"] == 1
    assert audit["missing_wants"] == 2
    assert audit["duplicate_phone_groups"] == 1
    assert audit["duplicates"][0]["phone_tail"] == "2233"
