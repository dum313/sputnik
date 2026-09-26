# -*- coding: utf-8 -*-
"""import_akcii.py и import_vozrazheniya.py: одинаковый пробел был у обоих —
__main__ передавал путь в openpyxl.load_workbook без проверки существования
файла и без try/except, так что отсутствующий/битый xlsx падал голым
traceback вместо понятной русской ошибки (Этап 9)."""

import pytest

import import_akcii
import import_vozrazheniya


def test_import_akcii_отсутствующий_файл_даёт_понятную_ошибку(tmp_path):
    missing = tmp_path / "нет.xlsx"
    with pytest.raises(FileNotFoundError):
        import_akcii.parse(str(missing))


def test_import_akcii_битый_xlsx_даёт_понятную_ошибку(tmp_path):
    broken = tmp_path / "битый.xlsx"
    broken.write_bytes(b"not an xlsx")
    with pytest.raises(RuntimeError):
        import_akcii.parse(str(broken))


def test_import_vozrazheniya_отсутствующий_файл_даёт_понятную_ошибку(tmp_path):
    missing = tmp_path / "нет.xlsx"
    with pytest.raises(FileNotFoundError):
        import_vozrazheniya.parse(str(missing))


def test_import_vozrazheniya_битый_xlsx_даёт_понятную_ошибку(tmp_path):
    broken = tmp_path / "битый.xlsx"
    broken.write_bytes(b"not an xlsx")
    with pytest.raises(RuntimeError):
        import_vozrazheniya.parse(str(broken))
