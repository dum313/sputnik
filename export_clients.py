# -*- coding: utf-8 -*-
"""
Экспорт клиентов обратно в Excel — в формате рабочей таблицы пользователя
(«Контроль клиентов»). Для Вики и как подстраховка: Джарвис остаётся
основным местом работы, таблица — выгрузка.

Файлы: data/экспорт/клиенты-ГГГГММДД-ЧЧММ.xlsx
"""

import os
import secrets
import tempfile
from datetime import datetime
from typing import Any, Dict, List

import logger as log_module
import repo_clients

_BASE = os.path.dirname(os.path.abspath(__file__))
EXPORT_DIR = os.environ.get("EXPORT_DIR", os.path.join(_BASE, "data", "экспорт"))

COLUMNS = [
    ("Имя", "name", 22),
    ("Телефон", "phone", 18),
    ("Что ищет", "wants", 46),
    ("Этап", "stage", 20),
    ("Следующий звонок", "nextcall", 17),
    ("Заметки", "note", 50),
]


def _load_clients() -> List[Dict[str, Any]]:
    return repo_clients.list_clients()


def export_xlsx() -> str:
    """Выгрузить клиентов в xlsx. Возвращает путь к файлу."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    clients = _load_clients()
    os.makedirs(EXPORT_DIR, exist_ok=True)
    path = os.path.join(
        EXPORT_DIR, f"клиенты-{datetime.now().strftime('%Y%m%d-%H%M%S')}-"
        f"{secrets.token_hex(4)}.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Клиенты"

    head_fill = PatternFill("solid", fgColor="2F5FA3")
    head_font = Font(bold=True, color="FFFFFF", size=11)
    thin = Border(*[Side(style="thin", color="D9DEE7")] * 4)
    warn_fill = PatternFill("solid", fgColor="FFF3CD")

    for col, (title, _, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill, cell.font = head_fill, head_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}1"

    today = datetime.now().strftime("%Y-%m-%d")
    for row, c in enumerate(clients, start=2):
        overdue = bool(c.get("nextcall")) and str(c["nextcall"]) <= today
        for col, (_, key, _w) in enumerate(COLUMNS, start=1):
            value = c.get(key, "")
            cell = ws.cell(row=row, column=col, value=value)
            # CRM содержит текст, а не инструкции Excel. openpyxl иначе
            # превращает строку с '=' в исполняемую формулу при открытии.
            if isinstance(value, str):
                cell.data_type = "s"
            cell.border = thin
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if overdue:
                cell.fill = warn_fill

    ws.cell(row=len(clients) + 3, column=1,
            value=f"Выгружено из Джарвиса {datetime.now().strftime('%d.%m.%Y %H:%M')} · "
                  f"клиентов: {len(clients)} · жёлтым — просроченный звонок")
    # Незавершённая ZIP-запись не должна появляться в списке выгрузок.
    fd, temporary = tempfile.mkstemp(prefix=".клиенты-", suffix=".tmp", dir=EXPORT_DIR)
    os.close(fd)
    try:
        wb.save(temporary)
        with open(temporary, "rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        wb.close()
        if os.path.exists(temporary):
            os.unlink(temporary)
    log_module.log_info(f"Экспорт клиентов: {path} ({len(clients)} строк)")
    return path


def list_exports() -> List[str]:
    os.makedirs(EXPORT_DIR, exist_ok=True)
    return sorted((n for n in os.listdir(EXPORT_DIR) if n.endswith(".xlsx")),
                  reverse=True)
