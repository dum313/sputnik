# -*- coding: utf-8 -*-
"""
Личный помощник: бюджет и список покупок.

Бюджет: доходы/расходы с категориями в SQLite (repo_finance.py, Этап 4
SQLite-фундамента — деньги хранятся целыми копейками, не float), лимиты по
категориям, сводка за месяц. Список покупок — там же.

Агенты работают с этим через инструменты finance_add / finance_report /
shopping_add / shopping_list — можно голосом: «потратил 1500 на бензин».
"""

from typing import Any, Dict, List, Optional

import repo_finance

# Стандартные категории (агент может использовать свои)
DEFAULT_CATEGORIES = [
    "продукты", "транспорт", "жильё", "связь", "кафе", "здоровье",
    "одежда", "развлечения", "бизнес", "прочее",
]


# ===== Бюджет =====

def add_transaction(amount: float, category: str = "прочее",
                    note: str = "", kind: str = "expense",
                    when: Optional[str] = None) -> Dict[str, Any]:
    """
    Записать операцию. kind: expense (расход) | income (доход).
    Возвращает созданную запись. Поднимает ValueError на NaN/Infinity/
    неположительную сумму — так и было задумано вызывающим кодом
    (app.py уже ловит ValueError и отдаёт 400 «Неверная сумма»).
    """
    import logger as log_module
    entry = repo_finance.add_transaction(amount, category, note, kind, when)
    log_module.log_info(f"Finance: {entry['kind']} {entry['amount']} ({entry['category']})")
    return entry


def delete_transaction(tx_id: int) -> bool:
    return repo_finance.delete_transaction(tx_id)


def set_budget(category: str, limit: float) -> None:
    """Лимит расходов по категории на месяц (0 = убрать лимит)."""
    repo_finance.set_budget(category, limit)


def month_summary(month: Optional[str] = None) -> Dict[str, Any]:
    """
    Сводка за месяц (формат месяца: YYYY-MM, по умолчанию текущий).
    Возвращает доходы, расходы, разбивку по категориям и статус лимитов.
    """
    return repo_finance.month_summary(month)


def summary_as_text(month: Optional[str] = None) -> str:
    """Сводка текстом — для агентов и голосовых ответов."""
    s = month_summary(month)
    lines = [
        f"Бюджет за {s['month']}: доходы {s['income']:,.0f} ₽, "
        f"расходы {s['expenses']:,.0f} ₽, итог {s['balance']:+,.0f} ₽.",
    ]
    if s["by_category"]:
        lines.append("Расходы по категориям:")
        for cat, val in s["by_category"].items():
            lines.append(f"  - {cat}: {val:,.0f} ₽")
    for b in s["budgets"]:
        mark = "⚠️ ПРЕВЫШЕН" if b["over"] else f"осталось {b['left']:,.0f} ₽"
        lines.append(f"Лимит «{b['category']}»: {b['spent']:,.0f} из {b['limit']:,.0f} ₽ ({mark})")
    if s["count"] == 0:
        lines.append("Операций в этом месяце пока нет.")
    return "\n".join(lines).replace(",", " ")


def recent_transactions(limit: int = 20) -> List[Dict[str, Any]]:
    return repo_finance.recent_transactions(limit)


def trend(months: int = 6) -> Dict[str, Any]:
    """Помесячная динамика доход/расход/баланс — Командный центр."""
    return repo_finance.finance_trend(months)


# ===== Список покупок =====

def shopping_list() -> List[Dict[str, Any]]:
    return repo_finance.shopping_list()


def shopping_add(item: str) -> Dict[str, Any]:
    return repo_finance.shopping_add(item)


def shopping_toggle(item_id: int) -> bool:
    return repo_finance.shopping_toggle(item_id)


def shopping_remove(item_id: int) -> bool:
    return repo_finance.shopping_remove(item_id)


def shopping_as_text() -> str:
    items = shopping_list()
    active = [i for i in items if not i.get("done")]
    if not active:
        return "Список покупок пуст."
    return "Список покупок:\n" + "\n".join(f"  - {i['item']}" for i in active)
