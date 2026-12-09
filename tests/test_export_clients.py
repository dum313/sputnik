# -*- coding: utf-8 -*-
"""Тесты экспорта клиентов в xlsx."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import export_clients  # noqa: E402
import repo_clients  # noqa: E402

openpyxl = pytest.importorskip("openpyxl")


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_export_xlsx(tmp_path, monkeypatch):
    repo_clients.add_client(name="Иван", phone="+7 900", wants="2-к до 6 млн",
                             stage="Показ", nextcall="2020-01-01", note="тест")
    repo_clients.add_client(name="Ольга", phone="", wants="студия",
                             stage="Новый", nextcall="", note="")
    monkeypatch.setattr(export_clients, "EXPORT_DIR", str(tmp_path / "экспорт"))

    path = export_clients.export_xlsx()
    assert os.path.exists(path)

    wb = openpyxl.load_workbook(path)
    ws = wb.active
    assert ws.cell(row=1, column=1).value == "Имя"
    assert ws.cell(row=2, column=1).value == "Иван"
    assert ws.cell(row=3, column=4).value == "Новый"
    assert len(export_clients.list_exports()) == 1


def test_выгрузка_хранит_формулы_клиента_как_текст_и_не_заменяет_прошлую(tmp_path, monkeypatch):
    formula = '=HYPERLINK("https://example.invalid/", "synthetic")'
    repo_clients.add_client(name=formula, phone="+70000000000", wants="=1+1", note="@SUM(1,2)")
    monkeypatch.setattr(export_clients, "EXPORT_DIR", str(tmp_path))
    first = export_clients.export_xlsx()
    original = open(first, "rb").read()
    second = export_clients.export_xlsx()
    assert first != second
    assert open(first, "rb").read() == original
    workbook = openpyxl.load_workbook(second)
    try:
        assert workbook.active["A2"].value == formula
        assert workbook.active["A2"].data_type == "s"
        assert workbook.active["C2"].value == "=1+1"
        assert workbook.active["C2"].data_type == "s"
    finally:
        workbook.close()
    assert len(list(tmp_path.glob("*.xlsx"))) == 2
    assert not list(tmp_path.glob("*.tmp"))


def test_сбой_сборки_не_публикует_повреждённую_выгрузку(tmp_path, monkeypatch):
    export_dir = tmp_path / "exports"
    monkeypatch.setattr(export_clients, "EXPORT_DIR", str(export_dir))
    def broken_save(workbook, path):
        with open(path, "wb") as stream:
            stream.write(b"partial")
        raise OSError("synthetic disk failure")
    monkeypatch.setattr(openpyxl.Workbook, "save", broken_save)
    with pytest.raises(OSError):
        export_clients.export_xlsx()
    assert list(export_dir.iterdir()) == []
