# -*- coding: utf-8 -*-
"""
Транзакционный outbox — репозиторий поверх SQLite (`outbox`, `outbox_attempts`,
миграция 7 в db.py). АУДИТ-КОДА-2026-08-21.md, REL-04.

Раньше "первое касание" вызывало провайдера напрямую внутри одной функции
(первое_касание.execute_send): перевести запись в SENDING, позвать
WhatsApp, записать SENT/HELD — если процесс падал между HTTP-ответом
провайдера и локальной записью результата, запись зависала в SENDING
навсегда, и никто не мог сказать, ушло ли сообщение. Здесь claim (взять в
работу) и запись результата — раздельные, атомарные шаги: `claim_batch()`
переводит PENDING->SENDING под лизом ОДНОЙ транзакцией (`db.transaction()`
уже берёт `BEGIN IMMEDIATE` — второй воркер физически не может забрать ту
же строку, см. test_db.py::test_concurrent_processes_do_not_lose_updates
для доказательства этого свойства на этом же фундаменте), а
`mark_sent`/`mark_held`/... переводят строго ИЗ SENDING и никогда не
позволяют вернуть SENT обратно в PENDING.

`release_expired_leases()` — ключевое решение REL-04: истёкший лиз НЕ
переводится обратно в PENDING вслепую. Он проверяет `outbox_attempts`
(добавлена запись `started_at` ПЕРЕД вызовом провайдера, `finished_at`+
`result` — после): если для текущей попытки нет записи вообще — провайдер
ни разу не вызывался, реклейм безопасен (PENDING). Если запись есть, но
`finished_at IS NULL` — вызов провайдера начался, и неизвестно, что было
дальше; строка уходит в HELD, а не повторяется автоматически.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Callable

import db

STATES = ("PENDING", "SENDING", "SENT", "HELD", "FAILED", "CANCELLED")
ATTEMPT_RESULTS = ("CONFIRMED_SENT", "RETRYABLE_FAILURE", "PERMANENT_FAILURE", "UNKNOWN")

DEFAULT_LEASE_SECONDS = 120
MAX_BACKOFF_SECONDS = 3600


class OutboxError(RuntimeError):
    """Нарушение инварианта outbox (неизвестное состояние, недопустимый переход)."""


class InvalidTransitionError(OutboxError):
    """Строка не в ожидаемом состоянии для этого перехода — не обошли, а отказали."""


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["payload"] = json.loads(data.pop("payload_json"))
    return data


def _run(conn: sqlite3.Connection | None, fn: Callable[[sqlite3.Connection], Any]) -> Any:
    """Общий optional-conn паттерн repo_*.py: составной вызывающий код может
    передать своё соединение, чтобы несколько операций легли в одну
    транзакцию (см. repo_tasks.py)."""
    if conn is not None:
        return fn(conn)
    with db.transaction() as c:
        return fn(c)


def _backoff_seconds(attempts: int) -> int:
    return min(60 * (2 ** max(0, attempts - 1)), MAX_BACKOFF_SECONDS)


# ===== Создание =====

def enqueue(
    kind: str,
    aggregate_type: str,
    aggregate_id: str,
    idempotency_key: str,
    payload: dict[str, Any],
    *,
    available_at: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Поставить команду в очередь. Повторный enqueue с тем же
    idempotency_key НЕ создаёт вторую команду — возвращает уже существующую
    (см. АУДИТ REL-04, тест "дублирующий idempotency_key")."""
    key = str(idempotency_key or "").strip()
    if not key:
        raise OutboxError("idempotency_key не может быть пустым")
    payload_json = json.dumps(payload, ensure_ascii=False)

    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        now = _now_iso()
        try:
            cursor = c.execute(
                """
                INSERT INTO outbox
                    (kind, aggregate_type, aggregate_id, idempotency_key,
                     payload_json, state, available_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (kind, aggregate_type, aggregate_id, key, payload_json,
                 available_at or now, now, now),
            )
        except sqlite3.IntegrityError:
            existing = c.execute(
                "SELECT * FROM outbox WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is None:
                raise
            return _row_to_dict(existing)
        row = c.execute(
            "SELECT * FROM outbox WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
        return _row_to_dict(row)

    return _run(conn, _do)


# ===== Claim/lease =====

def claim_batch(
    kind: str,
    limit: int,
    lease_owner: str,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    target_id: int | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    """Атомарно перевести до `limit` PENDING-строк этого kind (с наступившим
    available_at) в SENDING под лизом. Вся операция — одна SQL-транзакция
    (BEGIN IMMEDIATE через db.transaction/переданный conn), поэтому два
    параллельных claim_batch() не могут забрать одну и ту же строку.
    target_id дополнительно ограничивает выбор одной подтверждённой
    записью; kind, PENDING и available_at проверяются и для неё."""
    def _do(c: sqlite3.Connection) -> list[dict[str, Any]]:
        now = _now_iso()
        lease_until = (datetime.now() + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
        candidates = c.execute(
            """
            SELECT id FROM outbox
            WHERE kind = ? AND state = 'PENDING' AND available_at <= ?
                AND (? IS NULL OR id = ?)
            ORDER BY available_at ASC
            LIMIT ?
            """,
            (kind, now, target_id, target_id, int(limit)),
        ).fetchall()
        claimed: list[dict[str, Any]] = []
        for (row_id,) in candidates:
            cursor = c.execute(
                """
                UPDATE outbox
                SET state = 'SENDING', attempts = attempts + 1,
                    lease_owner = ?, lease_until = ?, updated_at = ?
                WHERE id = ? AND state = 'PENDING'
                """,
                (lease_owner, lease_until, now, row_id),
            )
            if cursor.rowcount:
                row = c.execute("SELECT * FROM outbox WHERE id = ?", (row_id,)).fetchone()
                claimed.append(_row_to_dict(row))
        return claimed

    return _run(conn, _do)


def release_expired_leases(
    *, conn: sqlite3.Connection | None = None
) -> dict[str, int]:
    """Разобрать SENDING-строки с истёкшим лизом. Реклейм в PENDING — только
    если по этой попытке НЕТ записи в outbox_attempts (provider.send()
    физически не вызывался). Если запись есть, но finished_at пуст —
    результат неизвестен, строка уходит в HELD (никогда не в PENDING).
    Если попытка уже ЗАВЕРШИЛАСЬ (finished_at заполнен, result известен), но
    локальный переход из SENDING не применился (крэш между
    record_attempt_finished и mark_sent/mark_permanent_failure/...) —
    применяем недостающий переход прямо здесь: исход уже надёжно записан в
    outbox_attempts, это не гадание, а дописывание прерванного локального
    коммита. Возвращает {"reclaimed": N, "held": N, "applied": N}."""
    def _do(c: sqlite3.Connection) -> dict[str, int]:
        now = _now_iso()
        expired = c.execute(
            "SELECT id, attempts FROM outbox WHERE state = 'SENDING' AND lease_until < ?",
            (now,),
        ).fetchall()
        reclaimed = held = applied = 0
        for row_id, attempts in expired:
            attempt = c.execute(
                """
                SELECT finished_at, result, provider_id, error_code, safe_error_summary
                FROM outbox_attempts
                WHERE outbox_id = ? AND attempt_no = ?
                ORDER BY id DESC LIMIT 1
                """,
                (row_id, attempts),
            ).fetchone()
            if attempt is None:
                # provider.send() ни разу не вызывался для этой попытки —
                # безопасный реклейм, ничего не могло уйти наружу.
                backoff = _backoff_seconds(attempts)
                available_at = (datetime.now() + timedelta(seconds=backoff)).isoformat(timespec="seconds")
                cursor = c.execute(
                    """
                    UPDATE outbox
                    SET state = 'PENDING', lease_owner = NULL, lease_until = NULL,
                        available_at = ?, updated_at = ?
                    WHERE id = ? AND state = 'SENDING'
                    """,
                    (available_at, now, row_id),
                )
                reclaimed += cursor.rowcount
            elif attempt["finished_at"] is None:
                # Вызов провайдера начался, но не завершился — результат
                # неизвестен. HELD, не PENDING (АУДИТ REL-04, unknown outcome).
                cursor = c.execute(
                    """
                    UPDATE outbox
                    SET state = 'HELD', lease_owner = NULL, lease_until = NULL,
                        last_error_code = 'lease_expired_unknown_outcome',
                        last_error_summary = ?, updated_at = ?
                    WHERE id = ? AND state = 'SENDING'
                    """,
                    ("Лиз истёк после начала отправки — результат неизвестен, "
                     "нужна ручная сверка", now, row_id),
                )
                held += cursor.rowcount
            else:
                # Попытка завершилась и её исход уже известен — дописываем
                # прерванный локальный переход тем же соединением.
                result = attempt["result"]
                error_code = attempt["error_code"] or ""
                safe_summary = attempt["safe_error_summary"] or ""
                try:
                    if result == "CONFIRMED_SENT":
                        mark_sent(row_id, attempt["provider_id"], conn=c)
                    elif result == "PERMANENT_FAILURE":
                        mark_permanent_failure(row_id, error_code, safe_summary, conn=c)
                    elif result == "RETRYABLE_FAILURE":
                        mark_retryable_failure(row_id, error_code, safe_summary, conn=c)
                    else:  # UNKNOWN
                        mark_held(
                            row_id,
                            error_code or "reconciled_unknown_result",
                            safe_summary or "Реконсиляция: исход попытки неизвестен",
                            conn=c,
                        )
                    applied += 1
                except OutboxError:
                    # Известный исход нельзя было применить безопасно
                    # (например, provider_id уже занят другой строкой) —
                    # не роняем весь reconcile, переводим в HELD на сверку.
                    mark_held(
                        row_id,
                        "reconcile_transition_failed",
                        "Реконсиляция: не удалось применить известный исход попытки",
                        conn=c,
                    )
                    held += 1
        return {"reclaimed": reclaimed, "held": held, "applied": applied}

    return _run(conn, _do)


# ===== Журнал попыток =====

def record_attempt_started(
    outbox_id: int, attempt_no: int, *, conn: sqlite3.Connection | None = None
) -> int:
    def _do(c: sqlite3.Connection) -> int:
        cursor = c.execute(
            """
            INSERT INTO outbox_attempts (outbox_id, attempt_no, started_at)
            VALUES (?, ?, ?)
            """,
            (outbox_id, attempt_no, _now_iso()),
        )
        return cursor.lastrowid

    return _run(conn, _do)


def record_attempt_finished(
    attempt_id: int,
    result: str,
    *,
    provider_id: str = "",
    error_code: str = "",
    safe_error_summary: str = "",
    conn: sqlite3.Connection | None = None,
) -> None:
    if result not in ATTEMPT_RESULTS:
        raise OutboxError(f"Неизвестный результат попытки: {result!r}")

    def _do(c: sqlite3.Connection) -> None:
        c.execute(
            """
            UPDATE outbox_attempts
            SET finished_at = ?, result = ?, provider_id = ?, error_code = ?,
                safe_error_summary = ?
            WHERE id = ?
            """,
            (_now_iso(), result, provider_id or None, error_code,
             safe_error_summary, attempt_id),
        )

    _run(conn, _do)


def list_attempts(outbox_id: int) -> list[dict[str, Any]]:
    conn_ = db.get_connection()
    rows = conn_.execute(
        "SELECT * FROM outbox_attempts WHERE outbox_id = ? ORDER BY attempt_no", (outbox_id,)
    ).fetchall()
    return [dict(row) for row in rows]


# ===== Переходы состояния (все — строго ИЗ SENDING, кроме cancel) =====

def _transition_from_sending(
    c: sqlite3.Connection, outbox_id: int, new_state: str, extra_sql: str, extra_params: tuple
) -> dict[str, Any]:
    now = _now_iso()
    cursor = c.execute(
        f"""
        UPDATE outbox
        SET state = ?, lease_owner = NULL, lease_until = NULL, updated_at = ?
            {extra_sql}
        WHERE id = ? AND state = 'SENDING'
        """,
        (new_state, now, *extra_params, outbox_id),
    )
    if cursor.rowcount == 0:
        raise InvalidTransitionError(
            f"outbox #{outbox_id}: переход в {new_state} допустим только из SENDING"
        )
    return _row_to_dict(c.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone())


def mark_sent(
    outbox_id: int, provider_id: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """SENDING -> SENT. `provider_id` уникален по частичному индексу
    (idx_outbox_provider_id) — если он уже привязан к другой строке, это
    сигнал о путанице identity/дублировании, не рядовая ошибка записи."""
    if not str(provider_id or "").strip():
        raise OutboxError("mark_sent требует provider_id")

    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        try:
            return _transition_from_sending(
                c, outbox_id, "SENT",
                ", provider_id = ?, sent_at = ?, last_error_code = '', last_error_summary = ''",
                (provider_id, _now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise OutboxError(
                f"provider_id {provider_id!r} уже привязан к другой записи outbox"
            ) from exc

    return _run(conn, _do)


def mark_permanent_failure(
    outbox_id: int, error_code: str, safe_error_summary: str,
    *, conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        return _transition_from_sending(
            c, outbox_id, "FAILED",
            ", last_error_code = ?, last_error_summary = ?",
            (error_code, safe_error_summary),
        )

    return _run(conn, _do)


def mark_retryable_failure(
    outbox_id: int, error_code: str, safe_error_summary: str,
    *, backoff_seconds: int | None = None, conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """SENDING -> PENDING с отложенным available_at (backoff растёт с
    attempts). НЕ путать с release_expired_leases: здесь результат попытки
    ИЗВЕСТЕН (provider.send() вернул типизированный retryable-отказ ДО
    фактической отправки) — это не unknown outcome."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        row = c.execute("SELECT attempts FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
        attempts = row["attempts"] if row else 0
        delay = backoff_seconds if backoff_seconds is not None else _backoff_seconds(attempts)
        available_at = (datetime.now() + timedelta(seconds=delay)).isoformat(timespec="seconds")
        now = _now_iso()
        cursor = c.execute(
            """
            UPDATE outbox
            SET state = 'PENDING', lease_owner = NULL, lease_until = NULL,
                available_at = ?, last_error_code = ?, last_error_summary = ?,
                updated_at = ?
            WHERE id = ? AND state = 'SENDING'
            """,
            (available_at, error_code, safe_error_summary, now, outbox_id),
        )
        if cursor.rowcount == 0:
            raise InvalidTransitionError(
                f"outbox #{outbox_id}: retryable-failure допустим только из SENDING"
            )
        return _row_to_dict(c.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone())

    return _run(conn, _do)


def mark_held(
    outbox_id: int, error_code: str, safe_error_summary: str,
    *, conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        return _transition_from_sending(
            c, outbox_id, "HELD",
            ", last_error_code = ?, last_error_summary = ?",
            (error_code, safe_error_summary),
        )

    return _run(conn, _do)


def resolve_held_as_sent(
    outbox_id: int, provider_id: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """Reconciliation подтвердила: HELD-запись на самом деле была отправлена
    (найдена по provider_id/webhook) — человек или reconciler явно это
    признаёт, а не тихая замена неопределённости на успех."""
    if not str(provider_id or "").strip():
        raise OutboxError("resolve_held_as_sent требует provider_id")

    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        now = _now_iso()
        try:
            cursor = c.execute(
                """
                UPDATE outbox
                SET state = 'SENT', provider_id = ?, sent_at = ?,
                    last_error_code = '', last_error_summary = '', updated_at = ?
                WHERE id = ? AND state = 'HELD'
                """,
                (provider_id, now, now, outbox_id),
            )
        except sqlite3.IntegrityError as exc:
            raise OutboxError(
                f"provider_id {provider_id!r} уже привязан к другой записи outbox"
            ) from exc
        if cursor.rowcount == 0:
            raise InvalidTransitionError(
                f"outbox #{outbox_id}: resolve_held_as_sent допустим только из HELD"
            )
        return _row_to_dict(c.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone())

    return _run(conn, _do)


def cancel_pre_send(
    outbox_id: int, reason: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """SENDING -> CANCELLED — ТОЛЬКО когда вызывающий код может доказать,
    что provider.send() физически ещё не был вызван (например: STOP найден
    внутри gate-проверки ПЕРЕД самим сетевым вызовом, АУДИТ REL-04 §6,
    "STOP-проверка №2"). Не путать с cancel() ниже — эта функция существует
    отдельно и названа иначе специально, чтобы нельзя было случайно
    отменить строку, для которой отправка уже могла уйти в сеть."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        return _transition_from_sending(
            c, outbox_id, "CANCELLED",
            ", last_error_code = 'cancelled_pre_send', last_error_summary = ?",
            (reason[:300],),
        )

    return _run(conn, _do)


def cancel(
    outbox_id: int, reason: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """PENDING или HELD -> CANCELLED. НЕ из SENDING (что-то может быть в
    полёте — см. cancel_pre_send() для доказанного "точно не в полёте"
    случая) и НЕ из SENT/FAILED (уже терминальны по-другому)."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        now = _now_iso()
        cursor = c.execute(
            """
            UPDATE outbox
            SET state = 'CANCELLED', last_error_code = 'cancelled',
                last_error_summary = ?, updated_at = ?
            WHERE id = ? AND state IN ('PENDING', 'HELD')
            """,
            (reason[:300], now, outbox_id),
        )
        if cursor.rowcount == 0:
            raise InvalidTransitionError(
                f"outbox #{outbox_id}: отмена допустима только из PENDING/HELD"
            )
        return _row_to_dict(c.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone())

    return _run(conn, _do)


# ===== Ручное разрешение HELD (Центр действий, никогда не автоматически) =====

def _insert_resolution(
    c: sqlite3.Connection, outbox_id: int, resolution_kind: str,
    provider_id: str | None, note: str, resolved_by: str,
) -> None:
    c.execute(
        """
        INSERT INTO outbox_resolutions
            (outbox_id, resolution_kind, provider_id, note, resolved_at, resolved_by)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (outbox_id, resolution_kind, provider_id, note, _now_iso(), resolved_by),
    )


def resolve_held_manually(
    outbox_id: int, *, provider_id: str | None = None, note: str = "",
    resolved_by: str = "local_owner", conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Человек вручную подтвердил, что HELD-запись на самом деле была
    отправлена (например, увидел сообщение в WhatsApp своими глазами) — это
    ОТДЕЛЬНЫЙ путь от resolve_held_as_sent() (тот — для reconciler/webhook,
    provider_id там обязателен). Здесь настоящий provider_id может быть
    просто неизвестен — тогда пишем NULL, а не выдумываем плейсхолдер.
    Полный аудит-трейл — в outbox_resolutions."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        now = _now_iso()
        pid = str(provider_id or "").strip() or None
        try:
            cursor = c.execute(
                """
                UPDATE outbox
                SET state = 'SENT', provider_id = ?, sent_at = ?,
                    last_error_code = '', last_error_summary = '', updated_at = ?
                WHERE id = ? AND state = 'HELD'
                """,
                (pid, now, now, outbox_id),
            )
        except sqlite3.IntegrityError as exc:
            raise OutboxError(
                f"provider_id {pid!r} уже привязан к другой записи outbox"
            ) from exc
        if cursor.rowcount == 0:
            raise InvalidTransitionError(
                f"outbox #{outbox_id}: ручное подтверждение допустимо только из HELD "
                f"(повторное подтверждение или запись не в HELD — отклонено)"
            )
        _insert_resolution(c, outbox_id, "MANUAL_CONFIRMED", pid, note, resolved_by)
        return _row_to_dict(c.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone())

    return _run(conn, _do)


def cancel_held_manually(
    outbox_id: int, *, note: str = "", resolved_by: str = "local_owner",
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Человек вручную решил, что HELD-запись отправлять не нужно —
    HELD -> CANCELLED, с тем же аудит-трейлом, что и у подтверждения."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        now = _now_iso()
        cursor = c.execute(
            """
            UPDATE outbox
            SET state = 'CANCELLED', last_error_code = 'cancelled_manually',
                last_error_summary = ?, updated_at = ?
            WHERE id = ? AND state = 'HELD'
            """,
            (note[:300], now, outbox_id),
        )
        if cursor.rowcount == 0:
            raise InvalidTransitionError(
                f"outbox #{outbox_id}: ручная отмена HELD допустима только из HELD"
            )
        _insert_resolution(c, outbox_id, "MANUAL_CANCELLED", None, note, resolved_by)
        return _row_to_dict(c.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone())

    return _run(conn, _do)


def list_resolutions(outbox_id: int) -> list[dict[str, Any]]:
    """Аудит-трейл ручных решений по одной записи outbox, самые новые первыми."""
    rows = db.get_connection().execute(
        "SELECT * FROM outbox_resolutions WHERE outbox_id = ? ORDER BY id DESC",
        (outbox_id,),
    ).fetchall()
    return [dict(row) for row in rows]


# ===== Чтение =====

def get_by_id(outbox_id: int) -> dict[str, Any] | None:
    row = db.get_connection().execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
    return _row_to_dict(row) if row else None


def find_by_idempotency_key(key: str) -> dict[str, Any] | None:
    row = db.get_connection().execute(
        "SELECT * FROM outbox WHERE idempotency_key = ?", (key,)
    ).fetchone()
    return _row_to_dict(row) if row else None


def list_pending(kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    conn_ = db.get_connection()
    if kind:
        rows = conn_.execute(
            "SELECT * FROM outbox WHERE state = 'PENDING' AND kind = ? "
            "ORDER BY available_at LIMIT ?", (kind, limit),
        ).fetchall()
    else:
        rows = conn_.execute(
            "SELECT * FROM outbox WHERE state = 'PENDING' ORDER BY available_at LIMIT ?", (limit,)
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def list_held(kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    conn_ = db.get_connection()
    if kind:
        rows = conn_.execute(
            "SELECT * FROM outbox WHERE state = 'HELD' AND kind = ? "
            "ORDER BY updated_at DESC LIMIT ?", (kind, limit),
        ).fetchall()
    else:
        rows = conn_.execute(
            "SELECT * FROM outbox WHERE state = 'HELD' ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def counts_by_state() -> dict[str, int]:
    conn_ = db.get_connection()
    rows = conn_.execute("SELECT state, COUNT(*) FROM outbox GROUP BY state").fetchall()
    result = {state: 0 for state in STATES}
    result.update({row[0]: row[1] for row in rows})
    return result


def oldest_pending_age_seconds() -> float | None:
    row = db.get_connection().execute(
        "SELECT MIN(available_at) FROM outbox WHERE state = 'PENDING'"
    ).fetchone()
    if not row or not row[0]:
        return None
    return (datetime.now() - datetime.fromisoformat(row[0])).total_seconds()


def expired_lease_count() -> int:
    row = db.get_connection().execute(
        "SELECT COUNT(*) FROM outbox WHERE state = 'SENDING' AND lease_until < ?",
        (_now_iso(),),
    ).fetchone()
    return row[0] if row else 0
