# -*- coding: utf-8 -*-
"""
Импорт листа «Возражения и скрипты» в быструю шпаргалку продажника.

Запуск:  python3 import_vozrazheniya.py "data/Единая-рабочая-база.xlsx"

Кладёт в data/knowledge/возражения.json проработанную карту возражений:
категория, фраза клиента, что выяснить, первый ответ, ключевой вопрос,
аргумент, следующий шаг, стоп-сигнал. Работает без модели — мгновенно.
"""

import json
import os
import re
import sys

_BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(_BASE, "data", "knowledge", "возражения.json")

# Как называются колонки на листе → наши короткие ключи
COLS = {
    "категория": "категория",
    "фраза клиента": "фраза",
    "что выяснить": "выяснить",
    "готовый первый ответ": "первый_ответ",
    "ключевой вопрос": "вопрос",
    "ответ / аргумент": "аргумент",
    "следующий шаг": "шаг",
    "ошибка / стоп-сигнал": "стоп",
}


def _c(v):
    return re.sub(r"\s+", " ", str(v).strip()) if v is not None else ""


def parse(path):
    import openpyxl
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Файл не найден: {path}")
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:
        raise RuntimeError(f"Не удалось прочитать xlsx: {e}") from e
    if "Возражения и скрипты" not in wb.sheetnames:
        return [], {}
    ws = wb["Возражения и скрипты"]

    # Ищем строку заголовков таблицы возражений
    header_row, headers = None, []
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True), 1):
        cells = [_c(c).lower() for c in row]
        if "категория" in cells and any("фраза" in c for c in cells):
            header_row, headers = i, cells
            break
    if not header_row:
        return [], {}

    idx = {h: n for n, h in enumerate(headers)}
    items = []
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        rec = {}
        for col, key in COLS.items():
            n = idx.get(col)
            if n is not None and n < len(row):
                rec[key] = _c(row[n])
        if rec.get("категория") and rec.get("фраза"):
            items.append(rec)

    # Методика из шапки: 5 шагов работы с возражением
    method = {}
    for row in ws.iter_rows(min_row=1, max_row=header_row, values_only=True):
        cells = [_c(c) for c in row if _c(c)]
        if len(cells) >= 5 and cells[0].startswith("1."):
            steps = cells
        elif len(cells) >= 5 and method.get("шаги"):
            method["описание"] = cells
    for row in ws.iter_rows(min_row=1, max_row=header_row, values_only=True):
        cells = [_c(c) for c in row if _c(c)]
        if cells and cells[0].startswith("1. ВЫСЛУШАТЬ"):
            method["шаги"] = cells
        elif cells and cells[0].startswith("Не спорить"):
            method["как"] = cells

    return items, method


def main(path):
    items, method = parse(path)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"возражения": items, "методика": method}, f,
                  ensure_ascii=False, indent=1)
    print(f"✅ Возражений: {len(items)}")
    for it in items[:5]:
        print(f"   · {it['категория']}: {it['фраза'][:50]}")
    print(f"   Файл: {OUT}")


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        _BASE, "data", "Единая-рабочая-база.xlsx")
    try:
        main(src)
    except (FileNotFoundError, RuntimeError) as e:
        print(f"Ошибка: {e}")
        sys.exit(1)
