# -*- coding: utf-8 -*-
"""import_clients.py: xlsx → SQLite (repo_clients.py), слияние по телефону.

Раньше писал klienty.json напрямую через open(...,"w"), в обход storage.py
(АУДИТ-КОДА-2026-08-21.md, DATA-04); теперь идёт через repo_clients."""

import pytest

openpyxl = pytest.importorskip("openpyxl")

import db  # noqa: E402
import import_clients  # noqa: E402
import repo_clients  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def _sheet(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Имя", "Телефон", "Запрос", "Бюджет", "Статус", "Следующий шаг"])
    for row in rows:
        ws.append(row)
    return ws


def test_import_creates_new_clients():
    ws = _sheet([
        ["Иван Петров", "+7 999 111-22-33", "2-комн", "6 млн", "Новый", "завтра"],
        ["Ольга Смирнова", "+7 999 444-55-66", "студия", "", "Показ", ""],
    ])
    count = import_clients.import_clients(ws)
    assert count == 2
    names = {c["name"] for c in repo_clients.list_clients()}
    assert names == {"Иван Петров", "Ольга Смирнова"}


def test_import_merges_existing_client_by_phone():
    repo_clients.add_client(name="Иван (старая карточка)", phone="+79991112233", stage="Новый")

    ws = _sheet([["Иван Петров", "89991112233", "2-комн", "", "Показ", "2026-09-01"]])
    count = import_clients.import_clients(ws)

    assert count == 1
    clients = repo_clients.list_clients()
    assert len(clients) == 1  # не дубль — слияние по нормализованному телефону
    assert clients[0]["name"] == "Иван Петров"
    assert clients[0]["stage"] == "Показ"


def test_rows_without_name_are_skipped():
    ws = _sheet([["", "+79990000000", "", "", "", ""]])
    assert import_clients.import_clients(ws) == 0
    assert repo_clients.list_clients() == []
