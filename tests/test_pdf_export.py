# -*- coding: utf-8 -*-
"""Тесты PDF-подборки."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pdf_export  # noqa: E402

reportlab = pytest.importorskip("reportlab")

SAMPLE = """# Подборка для Ивана

**ЖК «Сказочный»** — от 5,2 млн ₽
- 2-комн, 54 м², сдача IV кв. 2026
- Ипотека от 6%

---

**ЖК EMOTION** — от 6,1 млн ₽
1. 15 этаж, вид на Енисей
2. Отделка под ключ
"""


def test_make_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_export, "PDF_DIR", str(tmp_path))
    path = pdf_export.make_pdf(SAMPLE, client="Иван",
                               contact="Примеров · +7 900 000-00-00")
    assert os.path.exists(path)
    assert path.endswith(".pdf")
    with open(path, "rb") as f:
        assert f.read(5) == b"%PDF-"
    assert os.path.getsize(path) > 1000


def test_make_pdf_empty_lines_and_specials(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_export, "PDF_DIR", str(tmp_path))
    path = pdf_export.make_pdf("Цена < 5 млн & район «Центр»\n\n* пункт")
    assert os.path.exists(path)


def test_list_pdfs(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_export, "PDF_DIR", str(tmp_path))
    pdf_export.make_pdf("Текст", client="Тест")
    assert len(pdf_export.list_pdfs()) == 1
