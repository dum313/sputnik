# -*- coding: utf-8 -*-
"""
Импорт файла «Контроль клиентов» (xlsx) в Джарвиса.

Запуск:  python3 import_clients.py "путь/к/файлу.xlsx"

Что делает:
1. Лист «Клиенты» → мини-CRM (SQLite, repo_clients.py), слияние по телефону.
2. «История действий» → журнал (data/история-действий.jsonl) + граф знаний.
3. «Правила», «Сценарии», «Скрипт звонка», «Система касаний», «Воронка»
   → навык «Ведение клиентов» (skills/ведение-клиентов.md).
"""

import json
import os
import re
import sys

import config
import repo_clients

_BASE = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(_BASE, "data", "история-действий.jsonl")


def _c(v):
    return re.sub(r"\s+", " ", str(v).strip()) if v is not None else ""


def _find_header(ws, must_have):
    """Найти строку заголовков по обязательной колонке."""
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=8, values_only=True), 1):
        if any(_c(c).lower() == must_have for c in row):
            headers = [_c(c).lower() for c in row]
            return i, headers
    return None, []


def import_clients(ws):
    """Лист «Клиенты» → мини-CRM (SQLite, слияние по телефону)."""
    start, headers = _find_header(ws, "имя")
    if not start:
        return 0
    idx = {h: n for n, h in enumerate(headers)}

    def get(row, name):
        n = idx.get(name)
        return _c(row[n]) if n is not None and n < len(row) else ""

    count = 0
    for row in ws.iter_rows(min_row=start + 1, values_only=True):
        name = get(row, "имя")
        if not name:
            continue
        phone = get(row, "телефон")
        wants = " · ".join(x for x in [get(row, "запрос"), get(row, "бюджет")] if x)
        note = " · ".join(x for x in [
            get(row, "ключ"), get(row, "crm #id") and f"CRM {get(row, 'crm #id')}",
            get(row, "источник"), get(row, "приоритет") and f"приоритет: {get(row, 'приоритет')}",
            get(row, "город")] if x)
        repo_clients.upsert_by_phone(
            phone,
            name=name,
            wants=wants,
            stage=get(row, "статус") or "Новый",
            nextcall=get(row, "следующий шаг") or get(row, "дата следующего шага") or "",
            note=note,
        )
        count += 1
    return count


def import_history(ws):
    """«История действий» → jsonl + граф знаний (последние события)."""
    start, headers = _find_header(ws, "дата")
    if not start:
        return 0
    idx = {h: n for n, h in enumerate(headers)}

    def get(row, name):
        n = idx.get(name)
        return _c(row[n]) if n is not None and n < len(row) else ""

    os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
    entries, triples = [], []
    for row in ws.iter_rows(min_row=start + 1, values_only=True):
        name = get(row, "имя")
        if not name:
            continue
        e = {
            "date": get(row, "дата"), "time": get(row, "время"),
            "client": name, "channel": get(row, "канал"),
            "action": get(row, "действие"), "result": get(row, "результат"),
            "note": get(row, "crm-примечание"),
            "next": get(row, "следующий шаг"),
        }
        entries.append(e)
        if e["result"]:
            triples.append((name, f"{e['date']} {e['action']}".strip(), e["result"][:80]))
        if e["next"]:
            triples.append((name, "следующий шаг", e["next"][:80]))

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    try:
        import knowledge_graph
        # последние 40 событий, чтобы не раздувать граф
        knowledge_graph.add_triples(triples[-40:], source="контроль-клиентов.xlsx")
    except Exception:
        pass
    return len(entries)


def _sheet_lines(ws, max_rows=40, max_cols=6):
    """Лист → компактные строки «колонка: значение»."""
    lines = []
    for row in ws.iter_rows(min_row=1, max_row=max_rows, values_only=True):
        cells = [_c(c) for c in row[:max_cols] if _c(c)]
        if len(cells) >= 2:
            lines.append(" | ".join(cells))
    return lines


def build_skill(wb):
    """Регламенты из файла → навык «Ведение клиентов»."""
    sections = []
    for sheet, title in [("Правила и справочники", "Правила"),
                         ("Контроль ответа", "Чек-лист перед каждым ответом"),
                         ("Сценарии общения", "Сценарии общения"),
                         ("Скрипт звонка", "Скрипт короткого звонка"),
                         ("Система касаний", "Система 9 касаний"),
                         ("Воронка до встречи", "Воронка до встречи")]:
        if sheet in wb.sheetnames:
            lines = _sheet_lines(wb[sheet])
            if lines:
                sections.append(f"## {title}\n" + "\n".join(f"- {l}" for l in lines))

    content = (
        "---\n"
        "название: Ведение клиентов\n"
        "триггеры: как вести клиента, недозвон, касание, что написать клиенту, "
        "статус клиента, регламент\n"
        "---\n\n"
        "# Навык: Ведение клиентов (регламент владельца)\n\n"
        "> Импортировано из «Контроль клиентов». Это ЗАКОН при работе с клиентами.\n\n"
        "## Главные правила\n"
        "- Ни один активный клиент не остаётся без следующего шага.\n"
        "- После КАЖДОГО контакта: обновить статус клиента + записать в историю "
        "(инструмент client_update).\n"
        "- Не выдумывать цены и ставки — сверяться с базой (developers_info).\n"
        "- Искать клиента по CRM ID, телефону или имени (crm_clients).\n\n"
        + "\n\n".join(sections) + "\n"
    )
    os.makedirs(config.SKILLS_DIR, exist_ok=True)
    path = os.path.join(config.SKILLS_DIR, "ведение-клиентов.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Использование: python3 import_clients.py файл.xlsx")
        sys.exit(1)
    xlsx_path = sys.argv[1]
    if not os.path.isfile(xlsx_path):
        print(f"Файл не найден: {xlsx_path}")
        sys.exit(1)
    import openpyxl
    try:
        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    except Exception as e:
        print(f"Не удалось прочитать xlsx: {e}")
        sys.exit(1)
    n_clients = import_clients(wb["Клиенты"]) if "Клиенты" in wb.sheetnames else 0
    n_history = import_history(wb["История действий"]) if "История действий" in wb.sheetnames else 0
    skill_path = build_skill(wb)
    print(f"✅ Клиентов: {n_clients} → SQLite (repo_clients.py)")
    print(f"   Историй действий: {n_history} → {HISTORY_FILE}")
    print(f"   Навык-регламент: {skill_path}")
