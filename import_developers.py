# -*- coding: utf-8 -*-
"""
Импорт файла «Застройщики и акции» (xlsx) в память Джарвиса.

Запуск:  python3 import_developers.py "путь/к/файлу.xlsx"

Что делает:
1. Разбирает листы «Новостройки» и «ИЖС».
2. Сохраняет базу: data/knowledge/застройщики.json (+ читаемый .md).
3. Заливает ключевые факты в граф знаний (комиссии, сроки, ДомКлик).

Агенты получают доступ через инструмент developers_info («какая комиссия
у Эко?», «кто строит Калину Долину?») и через kg_search.
"""

import os
import re
import sys
import json
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import config

_BASE = os.path.dirname(os.path.abspath(__file__))
DEVELOPERS_FILE = os.path.join(_BASE, "data", "knowledge", "застройщики.json")


def _fmt_commission(value: Any) -> str:
    """0.03 → «3%», '0,93% ОТ 55 М' → как есть, '-' → «нет»."""
    if value is None:
        return ""
    s = str(value).strip()
    if s in {"-", "—", ""}:
        return "нет"
    try:
        num = float(s.replace(",", "."))
        if 0 < num < 1:
            return f"{num * 100:.2f}".rstrip("0").rstrip(".") + "%"
        if 1 <= num <= 15:
            return f"{num:g}%"
    except ValueError:
        pass
    return re.sub(r"\s+", " ", s)


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value).strip()) if value else ""


def _cell(row: tuple, index: int) -> Any:
    """Безопасно достать ячейку строки — строка с меньшим числом
    заполненных хвостовых колонок не должна ронять весь импорт IndexError'ом
    (уже так обрабатывались row[6]/row[7] ниже, здесь то же самое для всех
    остальных индексов)."""
    return row[index] if index < len(row) else None


def _source_date_from_name(path_or_name: str) -> str:
    """Извлечь дату источника из имени вроде «07.07.2026 Застройщики.xlsx»."""
    name = os.path.basename(path_or_name or "")
    patterns = (
        (r"(?<!\d)(\d{2})[.\-_](\d{2})[.\-_](\d{4})(?!\d)", "%d.%m.%Y"),
        (r"(?<!\d)(\d{4})[.\-_](\d{2})[.\-_](\d{2})(?!\d)", "%Y-%m-%d"),
    )
    for pattern, fmt in patterns:
        match = re.search(pattern, name)
        if not match:
            continue
        raw = ".".join(match.groups()) if fmt == "%d.%m.%Y" else "-".join(match.groups())
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _parse_date(value: Any) -> Optional[date]:
    """Разобрать дату из ISO, ДД.ММ.ГГГГ или значения Excel."""
    raw = str(value or "").strip()
    for candidate, fmt in (
        (raw[:10], "%Y-%m-%d"),
        (raw[:10], "%d.%m.%Y"),
        (raw[:8], "%d.%m.%y"),
    ):
        try:
            return datetime.strptime(candidate, fmt).date()
        except ValueError:
            continue
    return None


def freshness_notice(data: Dict[str, Any], today: Optional[date] = None) -> str:
    """Предупреждение, если первоисточник давно не обновлялся."""
    source_date = (
        _parse_date(data.get("дата_источника"))
        or _parse_date(_source_date_from_name(data.get("источник", "")))
        or _parse_date(data.get("обновлено"))
    )
    if source_date is None:
        return (
            "⚠ Дата первоисточника не указана. Перед отправкой клиенту "
            "обязательно перепроверь цены, ставки и сроки действия."
        )
    current = today or date.today()
    age = (current - source_date).days
    if age > config.DEVELOPERS_MAX_AGE_DAYS:
        return (
            f"⚠ БАЗА ТРЕБУЕТ ПРОВЕРКИ: источник от "
            f"{source_date.strftime('%d.%m.%Y')} ({age} дн. назад). "
            "Не отправляй клиенту цены, ставки и акции без повторной проверки."
        )
    return ""


def parse_xlsx(path: str) -> Dict[str, Any]:
    """Разобрать файл в структуру {novostroyki: [...], izhs: [...]}."""
    import openpyxl
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Файл не найден: {path}")
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:
        raise RuntimeError(f"Не удалось прочитать xlsx: {e}") from e

    novostroyki: List[Dict[str, str]] = []
    if "Новостройки" in wb.sheetnames:
        ws = wb["Новостройки"]
        developer = ""
        for row in ws.iter_rows(min_row=2, values_only=True):
            dev, zhk = _clean(_cell(row, 0)), _clean(_cell(row, 1))
            if dev and dev not in {"÷"}:
                developer = dev
            if not zhk:
                continue
            entry = {
                "застройщик": developer,
                "жк": zhk,
                "проверено": datetime.now().date().isoformat(),
                "срок_сдачи": _clean(_cell(row, 2)),
                "контакты": _clean(_cell(row, 3)),
                "комиссия_напрямую": _fmt_commission(_cell(row, 4)),
                "комиссия_домклик": _fmt_commission(_cell(row, 5)),
                "акции_си": _clean(_cell(row, 6)),
                "акции_ипотека": _clean(_cell(row, 7)),
                "только_домклик": "домклик" in zhk.lower(),
            }
            novostroyki.append(entry)

    izhs: List[Dict[str, str]] = []
    if "ИЖС" in wb.sheetnames:
        ws = wb["ИЖС"]
        for row in ws.iter_rows(min_row=2, values_only=True):
            dev = _clean(_cell(row, 0))
            if not dev:
                continue
            izhs.append({
                "застройщик": dev,
                "проверено": datetime.now().date().isoformat(),
                "договор": _clean(_cell(row, 1)),
                "контакты": _clean(_cell(row, 2)),
                "комиссия": _fmt_commission(_cell(row, 3)),
                "материалы": _clean(_cell(row, 5)),
                "без_пв": _clean(_cell(row, 6)),
                "рассрочка": _clean(_cell(row, 7)),
            })

    return {
        "обновлено": datetime.now().strftime("%Y-%m-%d"),
        "источник": os.path.basename(path),
        "дата_источника": _source_date_from_name(path),
        "novostroyki": novostroyki,
        "izhs": izhs,
    }


def save(data: Dict[str, Any]) -> None:
    """Сохранить json + читаемый md."""
    os.makedirs(os.path.dirname(DEVELOPERS_FILE), exist_ok=True)
    with open(DEVELOPERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    md_path = DEVELOPERS_FILE.replace(".json", ".md")
    lines = [f"# Застройщики и акции (обновлено {data['обновлено']})", ""]
    current_dev = None
    for e in data["novostroyki"]:
        if e["застройщик"] != current_dev:
            current_dev = e["застройщик"]
            lines.append(f"\n## {current_dev}")
        parts = [f"**{e['жк']}**"]
        if e["комиссия_напрямую"] and e["комиссия_напрямую"] != "нет":
            parts.append(f"комиссия {e['комиссия_напрямую']}")
        elif e["комиссия_домклик"] and e["комиссия_домклик"] != "нет":
            parts.append(f"только ДомКлик: {e['комиссия_домклик']}")
        if e["срок_сдачи"]:
            parts.append(f"сдача: {e['срок_сдачи']}")
        lines.append("- " + " · ".join(parts))
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def load_into_graph(data: Dict[str, Any], max_entries: int = 500) -> int:
    """Ключевые факты в граф знаний."""
    import knowledge_graph
    triples = []
    for e in data["novostroyki"][:max_entries]:
        zhk = e["жк"]
        if e["застройщик"]:
            triples.append((zhk, "застройщик", e["застройщик"]))
        if e["комиссия_напрямую"] and e["комиссия_напрямую"] != "нет":
            triples.append((zhk, "комиссия напрямую", e["комиссия_напрямую"]))
        if e["комиссия_домклик"] and e["комиссия_домклик"] != "нет":
            triples.append((zhk, "комиссия ДомКлик", e["комиссия_домклик"]))
        if e["только_домклик"]:
            triples.append((zhk, "бронирование", "только через ДомКлик"))
        if e["срок_сдачи"]:
            triples.append((zhk, "срок сдачи", e["срок_сдачи"][:60]))
    return knowledge_graph.add_triples(triples, source=data["источник"])


# ===== Инструмент для агентов =====

def developers_info(query: str = "") -> str:
    """Поиск по базе застройщиков: ЖК, комиссии, контакты, акции."""
    if not os.path.exists(DEVELOPERS_FILE):
        return "База застройщиков не загружена. Запусти: python3 import_developers.py файл.xlsx"
    with open(DEVELOPERS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    q = query.strip().lower().replace("ё", "е")

    def match(text):
        h = str(text).lower().replace("ё", "е")
        return (not q) or q in h or any(w in h for w in q.split() if len(w) >= 3)

    sections = []
    expired_promos = []

    # --- Застройщики / ЖК (если есть) ---
    dev_rows = []
    for e in data.get("novostroyki", []):
        if match(f"{e['застройщик']} {e['жк']}"):
            row = (f"{e['жк']} ({e['застройщик']}): "
                   f"комиссия напрямую {e['комиссия_напрямую'] or '—'}, "
                   f"ДомКлик {e['комиссия_домклик'] or '—'}")
            if e["срок_сдачи"]:
                row += f", сдача {e['срок_сдачи'][:50]}"
            if e["контакты"]:
                row += f", контакты: {e['контакты'][:70]}"
            dev_rows.append("- " + row)
        if len(dev_rows) >= 15:
            break
    if dev_rows:
        sections.append("Застройщики / ЖК:\n" + "\n".join(dev_rows))

    # --- Акции по ЖК ---
    ak_rows = []
    for a in data.get("акции", []):
        if match(f"{a.get('жк','')} {a.get('дом','')} {a.get('планировка','')} {a.get('тип','')} {a.get('механика','')}"):
            parts = [p for p in [a.get("жк"), a.get("дом"), a.get("планировка"), a.get("тип")] if p]
            row = " ".join(parts)
            expires = _parse_date(a.get("действует_до"))
            if expires and expires < date.today():
                expired_promos.append(
                    f"- {row or 'Акция'} — истекла {expires.strftime('%d.%m.%Y')}, "
                    "НЕ ПРЕДЛАГАТЬ"
                )
                continue
            extra = []
            if a.get("пв_от"):
                extra.append(f"ПВ от {a['пв_от']} ₽")
            if a.get("цена"):
                extra.append(f"цена {a['цена']} ₽")
            if a.get("площадь"):
                extra.append(f"{a['площадь']} м²")
            if a.get("механика"):
                extra.append(a["механика"][:60])
            if a.get("статус"):
                extra.append(a["статус"])
            if expires:
                extra.append(f"действует до {expires.strftime('%d.%m.%Y')}")
            if extra:
                row += " — " + ", ".join(extra)
            ak_rows.append("- " + row)
        if len(ak_rows) >= 15:
            break
    if ak_rows:
        sections.append("Акции:\n" + "\n".join(ak_rows))
    if expired_promos:
        sections.append("Истёкшие акции (не предлагать):\n" + "\n".join(expired_promos[:10]))

    # --- Ипотечные программы (показываем при запросе про ипотеку/ставку или совпадении) ---
    ip = data.get("ипотека", [])
    want_ip = any(k in q for k in ("ипотек", "ставк", "взнос", "рассроч", "кредит")) or not q
    ip_rows = []
    for m in ip:
        if want_ip or match(f"{m.get('программа','')} {m.get('для_каких','')}"):
            row = f"{m.get('программа','')}: ставка {m.get('ставка','—')}"
            if m.get("период"):
                row += f" ({m['период']})"
            if m.get("лимит"):
                row += f", лимит {m['лимит']}"
            if m.get("для_каких"):
                row += f" — {m['для_каких'][:50]}"
            ip_rows.append("- " + row)
        if len(ip_rows) >= 15:
            break
    if ip_rows:
        sections.append("Ипотека:\n" + "\n".join(ip_rows))

    if not sections:
        return (f"По запросу «{query}» в базе ничего нет "
                f"(ЖК: {len(data.get('novostroyki', []))}, акций: {len(data.get('акции', []))}, "
                f"ипотека: {len(data.get('ипотека', []))}).")

    warning = freshness_notice(data)
    header = f"База застройщиков и акций (импортировано {data.get('обновлено', '?')}):\n"
    if warning:
        header += warning + "\n"
    header += "\n"
    return header + "\n\n".join(sections)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Использование: python3 import_developers.py файл.xlsx")
        sys.exit(1)
    try:
        parsed = parse_xlsx(sys.argv[1])
    except (FileNotFoundError, RuntimeError) as e:
        print(f"Ошибка: {e}")
        sys.exit(1)
    save(parsed)
    added = load_into_graph(parsed)
    print(f"✅ Импортировано: {len(parsed['novostroyki'])} ЖК, {len(parsed['izhs'])} ИЖС")
    print(f"   В граф знаний добавлено связей: {added}")
    print(f"   База: {DEVELOPERS_FILE}")
