# -*- coding: utf-8 -*-
"""import_developers.py: xlsx -> data/knowledge/застройщики.json.

Раньше parse_xlsx() читал row[0..5] без проверки длины строки (только
row[6]/row[7] были защищены len(row) > N) — лист с меньшим числом
заполненных хвостовых колонок ронял импорт целиком IndexError'ом. Здесь же
проверяется отсутствующий/битый файл — путь через __main__ печатал
исходный traceback вместо понятной русской ошибки."""

import pytest

openpyxl = pytest.importorskip("openpyxl")

import import_developers  # noqa: E402


def _workbook(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Новостройки"
    for row in rows:
        ws.append(row)
    return wb


def test_короткая_строка_без_хвостовых_колонок_не_роняет_импорт(tmp_path):
    """Раньше row[5] (комиссия_домклик) без проверки длины падал IndexError,
    если строка обрывалась раньше 6-й колонки."""
    path = tmp_path / "застройщики.xlsx"
    wb = _workbook([
        ["Застройщик", "ЖК", "Срок", "Контакты", "Комиссия"],  # заголовок
        ["Рога и Копыта", "Сказочный", "2027"],  # короткая строка — 3 колонки
    ])
    wb.save(path)

    parsed = import_developers.parse_xlsx(str(path))

    assert len(parsed["novostroyki"]) == 1
    entry = parsed["novostroyki"][0]
    assert entry["жк"] == "Сказочный"
    assert entry["комиссия_домклик"] == ""  # безопасно пусто, а не падение
    assert entry["акции_си"] == ""


def test_izhs_лист_с_короткими_строками_тоже_не_падает(tmp_path):
    path = tmp_path / "застройщики.xlsx"
    wb = _workbook([["Заголовок"]])
    izhs = wb.create_sheet("ИЖС")
    izhs.append(["Заголовок", "Договор", "Контакты"])
    izhs.append(["Частный застройщик"])  # только одна колонка
    wb.save(path)

    parsed = import_developers.parse_xlsx(str(path))

    assert len(parsed["izhs"]) == 1
    assert parsed["izhs"][0]["застройщик"] == "Частный застройщик"
    assert parsed["izhs"][0]["договор"] == ""
    assert parsed["izhs"][0]["рассрочка"] == ""


def test_отсутствующий_файл_даёт_понятную_ошибку_а_не_голый_traceback(tmp_path):
    missing = tmp_path / "нет-такого-файла.xlsx"
    with pytest.raises(FileNotFoundError):
        import_developers.parse_xlsx(str(missing))


def test_битый_xlsx_даёт_понятную_ошибку(tmp_path):
    broken = tmp_path / "битый.xlsx"
    broken.write_bytes(b"not an xlsx file at all")
    with pytest.raises(RuntimeError):
        import_developers.parse_xlsx(str(broken))
