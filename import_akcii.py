# -*- coding: utf-8 -*-
"""
Импорт листов «Акции» и «Ипотека» из единой рабочей базы в базу застройщиков.

Запуск:  python3 import_akcii.py "путь/к/файлу.xlsx"

Дописывает в data/knowledge/застройщики.json разделы:
  - "акции"   — акции по ЖК (планировка, цена, ПВ, статус)
  - "ипотека" — ипотечные программы (ставка, период, лимит)
Агенты видят это через инструмент developers_info.
"""

import os
import re
import sys
import json
from datetime import datetime

from import_developers import _source_date_from_name

_BASE = os.path.dirname(os.path.abspath(__file__))
DEVELOPERS_FILE = os.path.join(_BASE, "data", "knowledge", "застройщики.json")


def _c(v):
    return re.sub(r"\s+", " ", str(v).strip()) if v is not None else ""


def _find_header(ws, key):
    """Найти строку заголовков по колонке, содержащей key (напр. 'жк')."""
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=8, values_only=True), 1):
        cells = [_c(c).lower() for c in row]
        if any(key in c for c in cells):
            return i, cells
    return None, []


def _rows_as_dicts(ws, key):
    start, headers = _find_header(ws, key)
    if not start:
        return []
    idx = {h: n for n, h in enumerate(headers)}
    out = []
    for row in ws.iter_rows(min_row=start + 1, values_only=True):
        d = {}
        for h, n in idx.items():
            if h and n < len(row):
                d[h] = _c(row[n])
        if any(d.values()):
            out.append(d)
    return out


def _first(data, *names):
    """Первое непустое поле среди вариантов заголовка таблицы."""
    for name in names:
        value = data.get(name, "")
        if value:
            return value
    return ""


def parse(path):
    import openpyxl
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Файл не найден: {path}")
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:
        raise RuntimeError(f"Не удалось прочитать xlsx: {e}") from e

    akcii = []
    if "Акции" in wb.sheetnames:
        for d in _rows_as_dicts(wb["Акции"], "жк"):
            if not d.get("жк"):
                continue
            akcii.append({
                "жк": d.get("жк", ""),
                "дом": d.get("дом", ""),
                "планировка": d.get("планировка", ""),
                "тип": d.get("тип квартиры", ""),
                "механика": d.get("механика акции", ""),
                "пв_от": d.get("частичный пв от, ₽", "") or d.get("частичный пв от", ""),
                "цена": d.get("цена, ₽", "") or d.get("цена", ""),
                "площадь": d.get("площадь, м²", "") or d.get("площадь", ""),
                "статус": d.get("статус", ""),
                "действует_до": _first(
                    d, "действует до", "срок действия", "дата окончания", "до"
                ),
                "проверено": datetime.now().date().isoformat(),
            })

    ipoteka = []
    if "Ипотека" in wb.sheetnames:
        for d in _rows_as_dicts(wb["Ипотека"], "ставка"):
            prog = d.get("программа / условие", "") or d.get("программа", "")
            if not prog and not d.get("ставка"):
                continue
            ipoteka.append({
                "программа": prog,
                "ставка": d.get("ставка", ""),
                "период": d.get("период", ""),
                "лимит": d.get("лимит кредита", "") or d.get("лимит", ""),
                "пв": d.get("пв / скидка", "") or d.get("пв", ""),
                "для_каких": d.get("для каких случаев", ""),
                "статус": d.get("статус проверки", "") or d.get("статус", ""),
                "действует_до": _first(
                    d, "действует до", "срок действия", "дата окончания", "до"
                ),
                "проверено": datetime.now().date().isoformat(),
            })

    return akcii, ipoteka


def main(path):
    data = {"обновлено": datetime.now().strftime("%Y-%m-%d"),
            "источник": os.path.basename(path),
            "novostroyki": [], "izhs": []}
    if os.path.exists(DEVELOPERS_FILE):
        try:
            with open(DEVELOPERS_FILE, "r", encoding="utf-8") as f:
                data.update(json.load(f))
        except (OSError, json.JSONDecodeError):
            pass

    akcii, ipoteka = parse(path)
    data["акции"] = akcii
    data["ипотека"] = ipoteka
    data["обновлено"] = datetime.now().strftime("%Y-%m-%d")
    data["дата_источника"] = _source_date_from_name(path)

    os.makedirs(os.path.dirname(DEVELOPERS_FILE), exist_ok=True)
    with open(DEVELOPERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    print(f"✅ Акций: {len(akcii)}, ипотечных программ: {len(ipoteka)}")
    print(f"   База: {DEVELOPERS_FILE}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Использование: python3 import_akcii.py файл.xlsx")
        sys.exit(1)
    try:
        main(sys.argv[1])
    except (FileNotFoundError, RuntimeError) as e:
        print(f"Ошибка: {e}")
        sys.exit(1)
