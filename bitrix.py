# -*- coding: utf-8 -*-
"""
Bitrix24 через входящий вебхук (REST API).

Настройка (2 минуты):
1. В Bitrix24: Разработчикам → Другое → Входящий вебхук.
2. Права: CRM (crm).
3. Скопируй URL вида https://ваш-портал.bitrix24.ru/rest/1/abc123xyz/
4. В .env добавь: BITRIX_WEBHOOK_URL=этот-url
"""

from typing import Any, Dict, List, Optional

import config
import logger as log_module


def configured() -> bool:
    """Подключён ли Bitrix24."""
    return bool(config.BITRIX_WEBHOOK_URL)


def _call(method: str, params: Optional[Dict[str, Any]] = None) -> Any:
    """Вызов метода REST API Bitrix24."""
    import requests

    url = config.BITRIX_WEBHOOK_URL.rstrip("/") + "/" + method
    try:
        resp = requests.post(url, json=params or {}, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as exc:
        # url содержит вебхук-токен целиком; исключения requests печатают URL
        # в своём тексте — токен не должен попасть в лог/ответ пользователю
        # тем же путём, что Telegram-токен (АУДИТ-КОДА-2026-08-21.md, SEC-02).
        raise RuntimeError(
            f"Bitrix24 запрос не удался: {type(exc).__name__}"
        ) from None
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"Bitrix24: {data.get('error_description', data['error'])}")
    return data.get("result")


def get_contacts(limit: int = 50) -> List[Dict[str, Any]]:
    """Контакты из CRM."""
    result = _call("crm.contact.list", {
        "order": {"DATE_MODIFY": "DESC"},
        "select": ["ID", "NAME", "LAST_NAME", "PHONE", "COMMENTS"],
    })
    return (result or [])[:limit]

def get_deals(limit: int = 50) -> List[Dict[str, Any]]:
    """Сделки из CRM."""
    result = _call("crm.deal.list", {
        "order": {"DATE_MODIFY": "DESC"},
        "select": ["ID", "TITLE", "STAGE_ID", "OPPORTUNITY", "CONTACT_ID", "COMMENTS"],
    })
    return (result or [])[:limit]


def get_clients_summary(query: str = "") -> str:
    """Сводка по клиентам и сделкам для контекста агента."""
    try:
        contacts = get_contacts()
        deals = get_deals()
    except Exception as e:
        log_module.log_error(f"Bitrix24 request failed: {e}")
        return f"Не удалось получить данные из Bitrix24: {e}"

    q = query.strip().lower()
    lines = ["=== Контакты (Bitrix24) ==="]
    for c in contacts:
        name = f"{c.get('NAME', '')} {c.get('LAST_NAME', '')}".strip()
        phones = ", ".join(p.get("VALUE", "") for p in (c.get("PHONE") or []))
        row = f"{name} | тел: {phones} | {c.get('COMMENTS', '') or ''}".strip()
        if not q or q in row.lower():
            lines.append("- " + row)

    lines.append("=== Сделки (Bitrix24) ===")
    for d in deals:
        row = (f"{d.get('TITLE', '')} | стадия: {d.get('STAGE_ID', '')} "
               f"| сумма: {d.get('OPPORTUNITY', '')}")
        if not q or q in row.lower():
            lines.append("- " + row)

    return "\n".join(lines)
