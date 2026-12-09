# -*- coding: utf-8 -*-
"""
Клиенты (мини-CRM) — репозиторий поверх SQLite (табл. `clients`).

Раньше klienty.json читался/писался напрямую минимум в 4 местах (app.py,
analytics.py, export_clients.py, import_clients.py — последний вообще мимо
storage.py) — один источник правды был размазан по проекту, и правки в
одном месте не подхватывались другими. Здесь — единственная точка входа для
списка/поиска/CRUD клиентов; вызывающий код по-прежнему получает обычные
dict с теми же ключами (id/name/phone/wants/stage/nextcall/note), что и
раньше — first_touch.list_candidates() и подобные принимают его как callable
loader и не замечают разницы.

Удаление — soft-delete (`deleted_at`): раньше `_action_delete_client` стирал
запись из списка безвозвратно одним mutate_json; здесь то же поведение
снаружи (клиент пропадает из /api/clients), но восстановимо изнутри.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

import db
import logger as log_module

_ROW_FIELDS = ("id", "name", "phone", "wants", "stage", "nextcall", "note")


def normalize_phone(value: Any) -> str:
    """Только цифры, российский 8XXXXXXXXXX приводится к 7XXXXXXXXXX.

    АУДИТ-КОДА-2026-08-23.md, MIG-01: короче 10 цифр — заведомо не настоящий
    номер, а частый плейсхолдер вроде "+7"/"+7-" (даёт digits="7"). Без этой
    проверки такой плейсхолдер — непустое значение, поэтому два РАЗНЫХ
    клиента с одинаковой привычкой оставлять "+7" вместо телефона тихо
    сливались бы в одну запись через phone_norm, даже не доходя до резервного
    ключа по note (_note_fallback_key) — тот применяется только когда
    phone_norm пуст."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if len(digits) < 10:
        return ""
    return digits


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {field: row[field] for field in _ROW_FIELDS}


def list_clients() -> list[dict[str, Any]]:
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT id, name, phone, wants, stage, nextcall, note "
        "FROM clients WHERE deleted_at IS NULL ORDER BY id"
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_client(client_id: Any) -> dict[str, Any] | None:
    conn = db.get_connection()
    row = conn.execute(
        "SELECT id, name, phone, wants, stage, nextcall, note "
        "FROM clients WHERE id = ? AND deleted_at IS NULL",
        (client_id,),
    ).fetchone()
    return _row_to_dict(row) if row else None


def get_client_version(client_id: Any) -> int | None:
    """Текущая версия строки — для optimistic-lock перед update_client(...,
    expected_version=...). Не в основном dict клиента: version — деталь
    конкурентного доступа, а не то, что должен видеть /api/clients."""
    conn = db.get_connection()
    row = conn.execute(
        "SELECT version FROM clients WHERE id = ? AND deleted_at IS NULL",
        (client_id,),
    ).fetchone()
    return row["version"] if row else None


def add_client(
    name: str = "",
    phone: str = "",
    wants: str = "",
    stage: str = "Новый",
    nextcall: str = "",
    note: str = "",
) -> dict[str, Any]:
    with db.transaction() as c:
        cur = c.execute(
            """
            INSERT INTO clients (name, phone, phone_norm, wants, stage, nextcall, note,
                                  created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,
            (
                str(name or "").strip(),
                str(phone or "").strip(),
                normalize_phone(phone),
                str(wants or "").strip(),
                str(stage or "Новый").strip() or "Новый",
                str(nextcall or "").strip(),
                str(note or "").strip(),
            ),
        )
        new_id = cur.lastrowid
    return get_client(new_id)  # type: ignore[return-value]


# Поля, которые разрешено менять через update_client — тот же набор, что
# раньше принимал POST /api/clients/update (stage/nextcall/note), плюс
# остальные редактируемые атрибуты карточки.
_UPDATABLE_FIELDS = ("name", "phone", "wants", "stage", "nextcall", "note")


class ConflictError(RuntimeError):
    """expected_version не совпал с текущей версией записи — кто-то другой
    уже изменил её между вашим чтением и этой записью."""


def update_client(
    client_id: Any,
    *,
    expected_version: int | None = None,
    **fields: Any,
) -> dict[str, Any] | None:
    """Обновить клиента. `expected_version` — необязательный optimistic-lock:

    если передан и не совпадает с текущей версией строки, поднимает
    ConflictError вместо молчаливого перезаписывания чужого изменения
    (Проверка Этап 0.4: «конфликт не должен превращаться в молчаливую
    потерю данных»). Без `expected_version` поведение прежнее — last-write-
    wins, как и у всех существующих вызывающих (backward-compatible).
    """
    updates = {k: v for k, v in fields.items() if k in _UPDATABLE_FIELDS}
    if not updates:
        return get_client(client_id)
    assignments = ", ".join(f"{key} = ?" for key in updates)
    values = [str(v or "").strip() for v in updates.values()]
    with db.transaction() as c:
        if expected_version is not None:
            row = c.execute(
                "SELECT version FROM clients WHERE id = ? AND deleted_at IS NULL",
                (client_id,),
            ).fetchone()
            if row is None:
                return None
            if row["version"] != expected_version:
                raise ConflictError(
                    f"клиент {client_id}: ожидалась версия {expected_version}, "
                    f"фактическая {row['version']}"
                )
        cur = c.execute(
            f"""
            UPDATE clients SET {assignments},
                updated_at = datetime('now'), version = version + 1
            WHERE id = ? AND deleted_at IS NULL
            """,
            [*values, client_id],
        )
        changed = cur.rowcount > 0
        if changed and "phone" in updates:
            c.execute(
                "UPDATE clients SET phone_norm = ? WHERE id = ?",
                (normalize_phone(updates["phone"]), client_id),
            )
    return get_client(client_id) if changed else None


def delete_client(client_id: Any) -> bool:
    with db.transaction() as c:
        cur = c.execute(
            "UPDATE clients SET deleted_at = datetime('now'), updated_at = datetime('now') "
            "WHERE id = ? AND deleted_at IS NULL",
            (client_id,),
        )
        return cur.rowcount > 0


def find_by_phone(phone: Any) -> dict[str, Any] | None:
    phone_norm = normalize_phone(phone)
    if not phone_norm:
        return None
    conn = db.get_connection()
    row = conn.execute(
        "SELECT id, name, phone, wants, stage, nextcall, note "
        "FROM clients WHERE phone_norm = ? AND deleted_at IS NULL",
        (phone_norm,),
    ).fetchone()
    return _row_to_dict(row) if row else None


def upsert_by_phone(
    phone: str,
    *,
    name: str = "",
    wants: str = "",
    stage: str = "Новый",
    nextcall: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Слияние по телефону для xlsx-импорта (import_clients.py): если клиент
    с таким телефоном уже есть — поля перезаписываются, иначе создаётся
    новая запись. Раньше та же логика была на голом dict в памяти и писала
    klienty.json напрямую через open(...,"w"), в обход storage.py
    (АУДИТ-КОДА-2026-08-21.md, DATA-04)."""
    # Поиск и вставка обязаны делить BEGIN IMMEDIATE. UNIQUE по телефону
    # здесь нет намеренно (у разных людей бывает общий номер); лок нужен
    # именно команде слияния, иначе два импортёра оба успеют увидеть None.
    normalized = normalize_phone(phone)
    values = [str(value or "").strip() for value in (name, wants, stage, nextcall, note)]
    with db.transaction() as c:
        existing = c.execute(
            "SELECT id FROM clients WHERE phone_norm = ? AND deleted_at IS NULL ORDER BY id LIMIT 1",
            (normalized,),
        ).fetchone() if normalized else None
        if existing is not None:
            client_id = existing["id"]
            c.execute(
                "UPDATE clients SET name = ?, wants = ?, stage = ?, nextcall = ?, note = ?, "
                "updated_at = datetime('now'), version = version + 1 WHERE id = ?",
                (*values, client_id),
            )
        else:
            cur = c.execute(
                "INSERT INTO clients (name, phone, phone_norm, wants, stage, nextcall, note, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))",
                (values[0], str(phone or "").strip(), normalized, values[1],
                 values[2] or "Новый", values[3], values[4]),
            )
            client_id = cur.lastrowid
        row = c.execute(
            "SELECT id, name, phone, wants, stage, nextcall, note FROM clients WHERE id = ?",
            (client_id,),
        ).fetchone()
        return _row_to_dict(row)


def _note_fallback_key(note: Any) -> str:
    """Резервный ключ дедупликации для записей без телефона (например,
    phone = "Не уточнено"): ведущий "#..." токен в note, если он там есть.
    У всех таких записей phone_norm одинаково пуст, поэтому сам phone_norm
    их различить не может — а по имени/тексту note дедуплицировать нельзя
    (могут совпасть у разных людей). Если токена нет — ключа нет, запись
    не с чем сопоставлять, и она не сливается ни с чем."""
    match = re.match(r"^#\S+", str(note or "").strip())
    return match.group(0) if match else ""


def import_from_json(items: list[dict[str, Any]]) -> int:
    """Одноразовый импорт старого klienty.json — слияние по нормализованному
    телефону, как это раньше делал import_clients.py. Не source of truth.

    Для записей без нормализуемого телефона телефон не может быть ключом
    дедупликации (пуст у всех одинаково) — используется резервный ключ
    _note_fallback_key(). Если и его нет — запись просто вставляется как
    есть при каждом вызове (см. репорт CLI-обёртки migrate_clients.py,
    который считает такие случаи отдельно и не выдаёт их за "смёрджено")."""
    conn = db.get_connection()
    imported = 0
    with db.transaction() as c:
        for item in items:
            if not isinstance(item, dict):
                continue
            phone_norm = normalize_phone(item.get("phone"))
            existing_id = None
            if phone_norm:
                row = c.execute(
                    "SELECT id FROM clients WHERE phone_norm = ? AND deleted_at IS NULL",
                    (phone_norm,),
                ).fetchone()
                existing_id = row[0] if row else None
            else:
                fallback_key = _note_fallback_key(item.get("note"))
                if fallback_key:
                    rows = c.execute(
                        "SELECT id, note FROM clients "
                        "WHERE phone_norm = '' AND deleted_at IS NULL"
                    ).fetchall()
                    for row in rows:
                        if _note_fallback_key(row["note"]) == fallback_key:
                            existing_id = row["id"]
                            break
                    if existing_id is not None:
                        # АУДИТ-КОДА-2026-08-23.md, MIG-02: слияние по
                        # резервному ключу раньше проходило молча — если
                        # у двух РАЗНЫХ клиентов совпадёт ведущий #токен
                        # в note (например, дублирующийся экспорт CRM),
                        # второй тихо терялся без единого следа в логе.
                        log_module.log_warning(
                            "import_from_json: запись без телефона слита с "
                            "id=%s по резервному ключу note (совпал ведущий "
                            "#токен) — если это разные люди, один потерян",
                            existing_id,
                        )
            if existing_id is not None:
                continue
            c.execute(
                """
                INSERT INTO clients (name, phone, phone_norm, wants, stage, nextcall, note,
                                      created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                """,
                (
                    str(item.get("name") or "").strip(),
                    str(item.get("phone") or "").strip(),
                    phone_norm,
                    str(item.get("wants") or "").strip(),
                    str(item.get("stage") or "Новый").strip() or "Новый",
                    str(item.get("nextcall") or "").strip(),
                    str(item.get("note") or "").strip(),
                ),
            )
            imported += 1
    return imported
