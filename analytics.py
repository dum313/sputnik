# -*- coding: utf-8 -*-
"""
Аналитика по клиентской базе: воронка по этапам, застройщики/ЖК в запросах,
«зависшие» клиенты (нет следующего звонка), задачи и бюджет за месяц.

Клиенты, задачи и финансы — все из SQLite (repo_clients.py/tasks_planner.py/
finance.py). Никаких выдумок: только то, что реально записано в данных.
"""

import os
import re
from datetime import datetime
from typing import Any, Dict, List

import repo_clients

_BASE = os.path.dirname(os.path.abspath(__file__))

# Порядок этапов воронки (как в таблице пользователя; незнакомые — в конец)
STAGE_ORDER = [
    "новый", "первый контакт", "квалификация", "подборка", "показ",
    "ожидание", "бронь", "ипотека", "сделка", "дкп", "ключи",
    "закрыт", "отказ", "пауза",
]


def _load_clients() -> List[Dict[str, Any]]:
    return repo_clients.list_clients()


def _stage_key(stage: str) -> int:
    s = stage.strip().lower()
    for i, name in enumerate(STAGE_ORDER):
        if s.startswith(name) or name.startswith(s[:6] or "\0"):
            return i
    return len(STAGE_ORDER)


def _is_closed(stage: str) -> bool:
    """Закрытые этапы, для которых следующий контакт не обязателен."""
    normalized = (stage or "").strip().lower()
    return normalized.startswith(("закрыт", "отказ", "сделка", "ключи"))


def _norm_phone(value: Any) -> str:
    """Нормализовать телефон для поиска дублей без раскрытия номера наружу."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 11 and digits[0] in {"7", "8"}:
        digits = digits[-10:]
    return digits if len(digits) >= 7 else ""


def crm_audit() -> Dict[str, Any]:
    """Проверка качества CRM без автоматического изменения клиентских данных."""
    clients = _load_clients()
    missing_nextcall = []
    missing_phone = []
    missing_wants = []
    missing_stage = []
    phones: Dict[str, List[str]] = {}

    for client in clients:
        name = (client.get("name") or "Без имени").strip() or "Без имени"
        stage = (client.get("stage") or "").strip()
        if not stage:
            missing_stage.append(name)
        if not _is_closed(stage) and not (client.get("nextcall") or "").strip():
            missing_nextcall.append(name)
        if not (client.get("phone") or "").strip():
            missing_phone.append(name)
        if not (client.get("wants") or "").strip():
            missing_wants.append(name)

        phone = _norm_phone(client.get("phone"))
        if phone:
            phones.setdefault(phone, []).append(name)

    duplicates = [
        {
            "phone_tail": phone[-4:],
            "names": names,
        }
        for phone, names in phones.items()
        if len(names) > 1
    ]
    duplicates.sort(key=lambda item: (-len(item["names"]), item["phone_tail"]))

    return {
        "missing_nextcall": len(missing_nextcall),
        "missing_phone": len(missing_phone),
        "missing_wants": len(missing_wants),
        "missing_stage": len(missing_stage),
        "duplicate_phone_groups": len(duplicates),
        "duplicates": duplicates[:10],
        "nextcall_names": missing_nextcall[:20],
    }


def funnel() -> List[Dict[str, Any]]:
    """Воронка: этап → сколько клиентов (в логичном порядке)."""
    counts: Dict[str, int] = {}
    for c in _load_clients():
        stage = (c.get("stage") or "без этапа").strip() or "без этапа"
        counts[stage] = counts.get(stage, 0) + 1
    return [{"stage": s, "count": n}
            for s, n in sorted(counts.items(), key=lambda kv: _stage_key(kv[0]))]


def wants_breakdown(top: int = 8) -> List[Dict[str, Any]]:
    """Что ищут клиенты: упоминания ЖК/типов в поле «wants»."""
    counts: Dict[str, int] = {}
    for c in _load_clients():
        text = (c.get("wants") or "") + " " + (c.get("note") or "")
        for m in re.findall(r"ЖК\s*[«\"]?([А-ЯЁA-Z][\w\- ]{2,25})[»\"]?", text):
            key = "ЖК " + m.strip().rstrip("-, ")
            counts[key] = counts.get(key, 0) + 1
        low = text.lower()
        for typ, label in [("студи", "Студии"), ("1-к", "1-комн"), ("однокомн", "1-комн"),
                           ("2-к", "2-комн"), ("двухкомн", "2-комн"), ("двушк", "2-комн"),
                           ("3-к", "3-комн"), ("трёхкомн", "3-комн"), ("трешк", "3-комн")]:
            if typ in low:
                counts[label] = counts.get(label, 0) + 1
    items = sorted(counts.items(), key=lambda kv: -kv[1])[:top]
    return [{"name": k, "count": v} for k, v in items]


def stuck_clients() -> List[Dict[str, Any]]:
    """«Зависшие»: активный этап, но пустой следующий звонок."""
    out = []
    for c in _load_clients():
        stage = (c.get("stage") or "").strip().lower()
        if _is_closed(stage):
            continue
        if not (c.get("nextcall") or "").strip():
            out.append({"name": c.get("name", "?"),
                        "stage": c.get("stage", ""),
                        "wants": (c.get("wants") or "")[:60]})
    return out


def summary() -> Dict[str, Any]:
    """Полная сводка для экрана аналитики."""
    clients = _load_clients()
    active, closed_won, closed_lost = 0, 0, 0
    for c in clients:
        s = (c.get("stage") or "").strip().lower()
        if s.startswith(("сделка", "ключи", "закрыт")):
            closed_won += 1
        elif s.startswith(("отказ",)):
            closed_lost += 1
        else:
            active += 1

    tasks_stat = {"open": 0, "done": 0}
    try:
        import tasks_planner
        for t in tasks_planner.list_tasks():
            tasks_stat["done" if t.get("done") else "open"] += 1
    except Exception:
        pass

    month_finance = {}
    try:
        import finance
        month_finance = finance.month_summary()
    except Exception:
        pass

    return {
        "generated": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "total": len(clients),
        "active": active,
        "closed_won": closed_won,
        "closed_lost": closed_lost,
        "funnel": funnel(),
        "wants": wants_breakdown(),
        "stuck": stuck_clients(),
        "data_quality": crm_audit(),
        "tasks": tasks_stat,
        "finance": month_finance,
    }
