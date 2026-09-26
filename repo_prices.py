# -*- coding: utf-8 -*-
"""
Цены ЖК — репозиторий поверх SQLite (табл. `price_observations`).

Раньше одна запись `данные["жк"][имя]` несла ОДНО число «квартира_от» на
весь ЖК плюс необязательный `по_комнатам`, и при неудачной попытке
обновления (`проверить_жк` вернула ошибку) вся запись перезаписывалась
целиком — `за_метр=None, квартира_от=None` затирали последнюю известную
цену просто из-за временного сбоя источника (АУДИТ-КОДА-2026-08-21.md,
BIZ-01). Здесь у каждого (project_id, room_type) своя строка с раздельными
`amount_kopecks` (last-known-good) и `refresh_attempted_at`/`refresh_status` —
`record_price_failure()` не трогает первое, только второе.

room_type — закрытый список (см. db.py, миграция 5), а не свободная строка:
`подобрать()` в podborka.py не может случайно подставить цену `studio` под
запрос «двушка», потому что `two_room` и `studio` — разные строки таблицы,
и там физически нет кода, который бы читал одно вместо другого не спросив.

project_id — canonical: «ЖК Портовый», «Портовый», «портовый (домклик)» дают
одну и ту же строку через canonical_project_id(), а не через рассинхронизированные
regex в разных модулях (это и было причиной «8 записей невидимы» из аудита).
"""

from __future__ import annotations

import math
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import db

ROOM_TYPES = (
    "any", "per_meter", "studio", "one_room", "two_room", "three_room",
    "four_room", "five_room", "euro_two", "euro_three",
)

# Старый формат по_комнатам: {0: studio, 1: one_room, ...}. Ключи 0-5 —
# ровно то, что уже умеет разбирать _ШАБЛОНЫ_КОМНАТ в prices.py.
_LEGACY_ROOM_COUNT_MAP = {
    0: "studio", 1: "one_room", 2: "two_room",
    3: "three_room", 4: "four_room", 5: "five_room",
}
# Обратное отображение — для чтения запроса клиента («двушка» → 2 → two_room).
ROOM_COUNT_TO_TYPE = dict(_LEGACY_ROOM_COUNT_MAP)


def room_type_from_room_count(count: int) -> str | None:
    return _LEGACY_ROOM_COUNT_MAP.get(count)


def canonical_project_id(name: str, developer: str = "") -> str:
    """«ЖК Портовый», «Портовый (через домклик)», «жк портовый» → один id.

    Явная, тестируемая функция вместо разных regex в prices.py/podborka.py,
    которые расходились (BIZ-02: «8 записей невидимы из-за расхождения»).
    """
    normalized = re.sub(r"^\s*жк\.?\s+", "", str(name or "").strip(), flags=re.IGNORECASE)
    normalized = re.sub(r"\s*\([^)]*\)\s*$", "", normalized)  # "(через домклик)" и т.п.
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return normalized


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    kopecks = row["amount_kopecks"]
    return {
        "project_id": row["project_id"],
        "developer": row["developer"],
        "room_type": row["room_type"],
        "amount": (kopecks / 100) if kopecks is not None else None,
        "source": row["source"],
        "observed_at": row["observed_at"],
        "refresh_attempted_at": row["refresh_attempted_at"],
        "refresh_status": row["refresh_status"],
        "error_code": row["error_code"],
    }


def _to_kopecks(amount: Any) -> int:
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise ValueError(f"Цена должна быть числом: {amount!r}")
    if not math.isfinite(value):
        raise ValueError("Цена должна быть конечным числом (не NaN/Infinity)")
    if value <= 0:
        raise ValueError(f"Цена должна быть положительной: {amount!r}")
    kopecks = round(value * 100)
    if kopecks <= 0:
        raise ValueError(f"Цена должна быть положительной: {amount!r}")
    return kopecks


def record_price_success(
    project_id: str,
    developer: str,
    room_type: str,
    amount: Any,
    source: str,
    *,
    at: str | None = None,
) -> None:
    """Успешное наблюдение — двигает last-known-good вперёд."""
    if room_type not in ROOM_TYPES:
        raise ValueError(f"Неизвестный room_type: {room_type!r}")
    kopecks = _to_kopecks(amount)
    now = at or _now_iso()
    with db.transaction() as c:
        c.execute(
            """
            INSERT INTO price_observations
                (project_id, developer, room_type, amount_kopecks, source,
                 observed_at, refresh_attempted_at, refresh_status, error_code)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', '')
            ON CONFLICT(project_id, room_type) DO UPDATE SET
                developer = excluded.developer,
                amount_kopecks = excluded.amount_kopecks,
                source = excluded.source,
                observed_at = excluded.observed_at,
                refresh_attempted_at = excluded.refresh_attempted_at,
                refresh_status = 'ok',
                error_code = ''
            """,
            (project_id, str(developer or ""), room_type, kopecks,
             str(source or ""), now, now),
        )


def record_price_failure(
    project_id: str,
    developer: str,
    room_type: str,
    status: str,
    error_code: str = "",
    *,
    at: str | None = None,
) -> None:
    """Неудачная попытка. НЕ трогает amount_kopecks/source/observed_at —
    только метаданные самой попытки (АУДИТ-КОДА-2026-08-21.md, BIZ-01:
    «нельзя записывать None поверх последней корректной цены»)."""
    if room_type not in ROOM_TYPES:
        raise ValueError(f"Неизвестный room_type: {room_type!r}")
    if status not in ("stale", "unavailable", "parse_error"):
        raise ValueError(f"Неизвестный status отказа: {status!r}")
    now = at or _now_iso()
    with db.transaction() as c:
        c.execute(
            """
            INSERT INTO price_observations
                (project_id, developer, room_type, amount_kopecks, source,
                 observed_at, refresh_attempted_at, refresh_status, error_code)
            VALUES (?, ?, ?, NULL, '', NULL, ?, ?, ?)
            ON CONFLICT(project_id, room_type) DO UPDATE SET
                developer = excluded.developer,
                refresh_attempted_at = excluded.refresh_attempted_at,
                refresh_status = excluded.refresh_status,
                error_code = excluded.error_code
            """,
            (project_id, str(developer or ""), room_type, now, status, str(error_code or "")),
        )


def record_project_attempt_failed(
    project_id: str,
    developer: str,
    status: str,
    error_code: str = "",
    *,
    at: str | None = None,
) -> None:
    """Вся страница ЖК не открылась/не распозналась — отмечаем неудачную
    попытку для ВСЕХ уже отслеживаемых room_type этого проекта разом (плюс
    'any', если по проекту ещё вообще ничего не было), не трогая ни одной
    LKG-цены. Иначе «сколько дней назад реально проверяли» расходилось бы
    по разным room_type одного и того же ЖК без причины."""
    now = at or _now_iso()
    conn = db.get_connection()
    existing = [
        row["room_type"] for row in conn.execute(
            "SELECT room_type FROM price_observations WHERE project_id = ?",
            (project_id,),
        )
    ]
    for room_type in (existing or ["any"]):
        record_price_failure(project_id, developer, room_type, status, error_code, at=now)


def get_price(project_id: str, room_type: str) -> dict[str, Any] | None:
    conn = db.get_connection()
    row = conn.execute(
        "SELECT * FROM price_observations WHERE project_id = ? AND room_type = ?",
        (project_id, room_type),
    ).fetchone()
    return _row_to_dict(row) if row else None


def get_prices_for_project(project_id: str) -> dict[str, dict[str, Any]]:
    """Все известные room_type проекта — ключ словаря сам room_type."""
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT * FROM price_observations WHERE project_id = ?", (project_id,)
    ).fetchall()
    return {row["room_type"]: _row_to_dict(row) for row in rows}


def all_projects_summary() -> dict[str, dict[str, dict[str, Any]]]:
    """Один запрос вместо N обращений — для podborka._дома()."""
    conn = db.get_connection()
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for row in conn.execute("SELECT * FROM price_observations"):
        result.setdefault(row["project_id"], {})[row["room_type"]] = _row_to_dict(row)
    return result


def is_stale(observation: dict[str, Any] | None, max_age_days: int) -> bool:
    """Устарела ли LKG-цена. Считается от observed_at (когда цена реально
    подтверждена), а не от refresh_attempted_at (когда её в последний раз
    ПЫТАЛИСЬ проверить) — попытка могла провалиться и не продвинуть дату."""
    if observation is None or observation.get("observed_at") is None:
        return True
    try:
        observed = datetime.fromisoformat(str(observation["observed_at"]))
    except ValueError:
        return True
    return datetime.now() - observed > timedelta(days=max_age_days)
