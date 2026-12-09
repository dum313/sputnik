# -*- coding: utf-8 -*-
"""
Workflow-фундамент для дневника и разговоров с клиентами — репозиторий
поверх SQLite (`workflow_runs`, `workflow_steps`, миграция 8 в db.py).
АУДИТ-КОДА-2026-08-21.md, REL-02/REL-03.

Раньше "обработано" у дневника ставилось ДО извлечения памяти/графа/задач:
провал одного из шагов терялся молча и никогда не повторялся. У разговоров —
наоборот, ПОСЛЕ всех шагов, но identity была именем файла — два файла с
одинаковым stem затирали друг друга. Здесь run переходит в COMMITTED только
когда все обязательные шаги DONE, а identity — не имя файла: в diary.py это
content-hash (тем он и был фактически раньше), в conversations.py — UUID.

Репозиторий сам не решает, нужно ли выполнять шаг заново — это решает
вызывающий код через is_step_done() ПЕРЕД самой работой (транскрипцией,
вызовом LLM и т.д.), тем же паттерном "мехинизм не политика", что и в
repo_outbox.py."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime
from typing import Any, Callable

import db

RUN_STATES = ("RECEIVED", "PROCESSING", "COMMITTED", "FAILED", "HELD")
STEP_STATES = ("PENDING", "RUNNING", "DONE", "FAILED", "SKIPPED")
_step_lock_guard = threading.Lock()
_owned_step_locks: dict[tuple[str, int, str], int] = {}
_owned_step_threads: dict[tuple[str, int, str], threading.Thread] = {}


class WorkflowError(RuntimeError):
    """Нарушение инварианта workflow (неизвестный run/шаг, недопустимый переход)."""


class WorkflowIntegrityError(WorkflowError):
    """Тот же (kind, source_id), но другой content_hash — не гонка, а баг
    вызывающего кода (или подмена содержимого под тем же именем/UUID)."""


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _run_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def _step_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def _step_lock_key(run_id: int, step_name: str) -> tuple[str, int, str]:
    return os.path.realpath(db.DB_FILE), int(run_id), str(step_name)


def _try_step_lock(run_id: int, step_name: str) -> int | None:
    """Живой процесс держит flock до complete/fail/skip или своего выхода.

    В отличие от timeout этот признак не объявляет медленный LLM умершим.
    В файле только служебные pid/время; текст записи владельца туда не идёт.
    """
    key = _step_lock_key(run_id, step_name)
    # Поток тоже может аварийно закончиться, пока сам сервер остаётся жив.
    # Чужой процесс проверяется kernel flock; свой погибший поток известен
    # без таймаутов и без догадок по возрасту started_at.
    abandoned = None
    with _step_lock_guard:
        owner = _owned_step_threads.get(key)
        if owner is not None and not owner.is_alive():
            abandoned = _owned_step_locks.pop(key, None)
            _owned_step_threads.pop(key, None)
    if abandoned is not None:
        _unlock_step_descriptor(abandoned)
    directory = os.path.join(os.path.dirname(key[0]), ".workflow-locks")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    step_hash = hashlib.sha256(key[2].encode("utf-8")).hexdigest()[:24]
    path = os.path.join(directory, f"{key[1]}-{step_hash}.lock")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _unlock_step_descriptor(descriptor: int) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def _release_step_lock(run_id: int, step_name: str) -> None:
    with _step_lock_guard:
        descriptor = _owned_step_locks.pop(_step_lock_key(run_id, step_name), None)
        _owned_step_threads.pop(_step_lock_key(run_id, step_name), None)
    if descriptor is not None:
        _unlock_step_descriptor(descriptor)


def _hold_interrupted_step(c: sqlite3.Connection, run_id: int, step_name: str) -> None:
    now = _now_iso()
    summary = "Процесс остановился во время шага; результат требует ручной сверки, автоматический повтор отключён"
    c.execute(
        "UPDATE workflow_steps SET state = 'FAILED', completed_at = ?, "
        "last_error_code = 'interrupted_unknown_outcome', last_error_summary = ? "
        "WHERE run_id = ? AND step_name = ? AND state = 'RUNNING'",
        (now, summary, run_id, step_name),
    )
    c.execute(
        "UPDATE workflow_runs SET state = 'HELD', updated_at = ?, "
        "last_error_code = 'interrupted_unknown_outcome', last_error_summary = ? "
        "WHERE id = ? AND state != 'COMMITTED'",
        (now, summary, run_id),
    )


def _recover_run_steps(c: sqlite3.Connection, run_id: int) -> int:
    recovered = 0
    for row in c.execute(
        "SELECT step_name FROM workflow_steps WHERE run_id = ? AND state = 'RUNNING'",
        (run_id,),
    ).fetchall():
        descriptor = _try_step_lock(run_id, row["step_name"])
        if descriptor is None:
            continue  # владелец шага жив; даже очень долгий шаг не трогаем
        try:
            _hold_interrupted_step(c, run_id, row["step_name"])
            recovered += 1
        finally:
            _unlock_step_descriptor(descriptor)
    return recovered


def recover_orphaned_steps() -> int:
    """Найти остановленные процессы и сделать их видимыми в «Решениях».

    Только локальное изменение статуса; никаких инструментов/отправок и
    повторов. Вызывается при повторном открытии run и чтении диагностики.
    """
    def recover(c):
        run_ids = [row[0] for row in c.execute(
            "SELECT DISTINCT run_id FROM workflow_steps WHERE state = 'RUNNING'",
        ).fetchall()]
        return sum(_recover_run_steps(c, run_id) for run_id in run_ids)
    connection = db.get_connection()
    return recover(connection) if connection.in_transaction else _run(None, recover)


def _run(conn: sqlite3.Connection | None, fn: Callable[[sqlite3.Connection], Any]) -> Any:
    """Общий optional-conn паттерн repo_*.py (см. repo_outbox.py._run)."""
    if conn is not None:
        return fn(conn)
    with db.transaction() as c:
        return fn(c)


# ===== Runs =====

def start_or_get_run(
    kind: str, source_id: str, content_hash: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """Идемпотентно по UNIQUE(kind, source_id): повторный вызов с тем же
    (kind, source_id) возвращает уже существующий run, а не создаёт второй.
    Если существующий run имеет ДРУГОЙ content_hash — это не гонка двух
    вызовов одного и того же события, а рассогласование данных вызывающего
    кода (например, source_id случайно переиспользован для другого
    содержимого) — поднимаем ошибку вместо того, чтобы молча продолжить."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        now = _now_iso()
        try:
            cur = c.execute(
                """
                INSERT INTO workflow_runs
                    (kind, source_id, content_hash, state, created_at, updated_at)
                VALUES (?, ?, ?, 'RECEIVED', ?, ?)
                """,
                (kind, source_id, content_hash, now, now),
            )
            return _run_to_dict(
                c.execute("SELECT * FROM workflow_runs WHERE id = ?", (cur.lastrowid,)).fetchone()
            )
        except sqlite3.IntegrityError:
            existing = c.execute(
                "SELECT * FROM workflow_runs WHERE kind = ? AND source_id = ?",
                (kind, source_id),
            ).fetchone()
            if existing is None:
                raise
            existing = _run_to_dict(existing)
            if existing["content_hash"] != content_hash:
                raise WorkflowIntegrityError(
                    f"workflow run (kind={kind!r}, source_id={source_id!r}) уже существует "
                    f"с другим content_hash — это не гонка, а рассогласование данных"
                )
            _recover_run_steps(c, existing["id"])
            return _run_to_dict(c.execute(
                "SELECT * FROM workflow_runs WHERE id = ?", (existing["id"],),
            ).fetchone())

    return _run(conn, _do)


def get_run(run_id: int) -> dict[str, Any] | None:
    row = db.get_connection().execute(
        "SELECT * FROM workflow_runs WHERE id = ?", (run_id,)
    ).fetchone()
    return _run_to_dict(row) if row else None


def find_run(kind: str, source_id: str) -> dict[str, Any] | None:
    row = db.get_connection().execute(
        "SELECT * FROM workflow_runs WHERE kind = ? AND source_id = ?",
        (kind, source_id),
    ).fetchone()
    return _run_to_dict(row) if row else None


def list_held(kind: str, limit: int = 50) -> list[dict[str, Any]]:
    """Для UI (Этап 8) — по образцу repo_outbox.list_held()."""
    recover_orphaned_steps()
    rows = db.get_connection().execute(
        "SELECT * FROM workflow_runs WHERE kind = ? AND state = 'HELD' "
        "ORDER BY updated_at DESC LIMIT ?",
        (kind, limit),
    ).fetchall()
    return [_run_to_dict(row) for row in rows]


def counts_by_state(kind: str) -> dict[str, int]:
    """Для UI (workflow-статус: "дневник обрабатывается"/"нужно действие")
    — по образцу repo_outbox.counts_by_state()."""
    recover_orphaned_steps()
    rows = db.get_connection().execute(
        "SELECT state, COUNT(*) FROM workflow_runs WHERE kind = ? GROUP BY state",
        (kind,),
    ).fetchall()
    result = {state: 0 for state in RUN_STATES}
    result.update({row[0]: row[1] for row in rows})
    return result


def get_incomplete_runs(kind: str) -> list[dict[str, Any]]:
    """Диагностика/наблюдаемость: раны, которые ещё не COMMITTED/FAILED.
    НЕ является механизмом возобновления — оба вызывающих модуля сами
    пересканируют свои директории и заново вычисляют (kind, source_id) по
    самому файлу; start_or_get_run() естественно находит уже начатый run."""
    rows = db.get_connection().execute(
        "SELECT * FROM workflow_runs WHERE kind = ? AND state IN ('RECEIVED', 'PROCESSING') "
        "ORDER BY id",
        (kind,),
    ).fetchall()
    return [_run_to_dict(row) for row in rows]


def mark_run_processing(run_id: int, *, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        c.execute(
            "UPDATE workflow_runs SET state = 'PROCESSING', updated_at = ? "
            "WHERE id = ? AND state IN ('RECEIVED', 'PROCESSING')",
            (_now_iso(), run_id),
        )
        return get_run(run_id)  # type: ignore[return-value]

    return _run(conn, _do)


def commit_if_all_done(
    run_id: int, required_steps: list[str], *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """Перевести run в COMMITTED, если ВСЕ required_steps в состоянии DONE.
    Если нет — ничего не меняет (безопасно вызывать многократно после
    каждого отдельного шага)."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        rows = c.execute(
            "SELECT step_name, state FROM workflow_steps WHERE run_id = ?", (run_id,)
        ).fetchall()
        done = {row["step_name"] for row in rows if row["state"] == "DONE"}
        if not set(required_steps).issubset(done):
            return get_run(run_id)  # type: ignore[return-value]
        now = _now_iso()
        c.execute(
            "UPDATE workflow_runs SET state = 'COMMITTED', committed_at = ?, updated_at = ? "
            "WHERE id = ? AND state != 'COMMITTED'",
            (now, now, run_id),
        )
        return get_run(run_id)  # type: ignore[return-value]

    return _run(conn, _do)


def mark_run_failed(
    run_id: int, error_code: str, error_summary: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        c.execute(
            "UPDATE workflow_runs SET state = 'FAILED', last_error_code = ?, "
            "last_error_summary = ?, updated_at = ? WHERE id = ?",
            (error_code, error_summary, _now_iso(), run_id),
        )
        return get_run(run_id)  # type: ignore[return-value]

    return _run(conn, _do)


def mark_run_held(
    run_id: int, error_code: str, error_summary: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """HELD — как и в repo_outbox.py: не терминальная ошибка, а "нужен
    человек", и никогда не переводится обратно автоматически."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        c.execute(
            "UPDATE workflow_runs SET state = 'HELD', last_error_code = ?, "
            "last_error_summary = ?, updated_at = ? WHERE id = ?",
            (error_code, error_summary, _now_iso(), run_id),
        )
        return get_run(run_id)  # type: ignore[return-value]

    return _run(conn, _do)


# ===== Steps =====

def _get_or_create_step(c: sqlite3.Connection, run_id: int, step_name: str) -> dict[str, Any]:
    row = c.execute(
        "SELECT * FROM workflow_steps WHERE run_id = ? AND step_name = ?",
        (run_id, step_name),
    ).fetchone()
    if row is not None:
        return _step_to_dict(row)
    c.execute(
        "INSERT INTO workflow_steps (run_id, step_name, state) VALUES (?, ?, 'PENDING')",
        (run_id, step_name),
    )
    row = c.execute(
        "SELECT * FROM workflow_steps WHERE run_id = ? AND step_name = ?",
        (run_id, step_name),
    ).fetchone()
    return _step_to_dict(row)


def get_step(run_id: int, step_name: str) -> dict[str, Any] | None:
    row = db.get_connection().execute(
        "SELECT * FROM workflow_steps WHERE run_id = ? AND step_name = ?",
        (run_id, step_name),
    ).fetchone()
    return _step_to_dict(row) if row else None


def is_step_done(run_id: int, step_name: str) -> bool:
    step = get_step(run_id, step_name)
    return bool(step and step["state"] == "DONE")


def begin_step(
    run_id: int, step_name: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """Атомарно перевести шаг PENDING/FAILED -> RUNNING.

    АУДИТ-КОДА-2026-08-23.md, DIA-03: раньше UPDATE не проверял текущее
    состояние — два одновременных вызова для ОДНОГО (run_id, step_name)
    (например, два вызова process_recording() для одного файла, пришедшие
    почти одновременно) оба "выигрывали" и оба выполняли реальную работу
    (LLM-вызов, запись задачи в tasks_planner), дублируя побочные эффекты.
    Теперь UPDATE проходит, только если шаг был PENDING или FAILED — как и
    claim_batch() в repo_outbox.py, весь вызов идёт внутри db.transaction()
    (BEGIN IMMEDIATE), так что _get_or_create_step + UPDATE атомарны как
    единое целое. Возвращаемый dict содержит "claimed": True, только если
    ИМЕННО ЭТОТ вызов реально захватил шаг — вызывающий код ОБЯЗАН
    пропустить работу, если claimed=False (шаг уже RUNNING/DONE/SKIPPED у
    кого-то другого)."""
    descriptor = _try_step_lock(run_id, step_name)
    if descriptor is None:
        step = get_step(run_id, step_name)
        return {**(step or {"run_id": run_id, "step_name": step_name, "state": "RUNNING"}),
                "claimed": False}

    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        _get_or_create_step(c, run_id, step_name)
        run_state = c.execute("SELECT state FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
        if run_state is not None and run_state[0] in ("HELD", "COMMITTED"):
            return {**get_step(run_id, step_name), "claimed": False}
        step = get_step(run_id, step_name)
        if step and step["state"] == "RUNNING":
            # Лок захвачен нами, значит прежнего владельца уже нет.
            # Неизвестный результат нельзя повторять автоматически.
            _hold_interrupted_step(c, run_id, step_name)
            return {**get_step(run_id, step_name), "claimed": False}
        cur = c.execute(
            "UPDATE workflow_steps SET state = 'RUNNING', attempts = attempts + 1, "
            "started_at = ? WHERE run_id = ? AND step_name = ? AND state IN ('PENDING', 'FAILED')",
            (_now_iso(), run_id, step_name),
        )
        step = get_step(run_id, step_name)
        assert step is not None
        step["claimed"] = cur.rowcount > 0
        return step

    try:
        result = _run(conn, _do)
        if result["claimed"]:
            metadata = json.dumps({"pid": os.getpid(), "started_at": _now_iso()}).encode("utf-8")
            os.ftruncate(descriptor, 0)
            os.write(descriptor, metadata)
            os.fsync(descriptor)
            with _step_lock_guard:
                _owned_step_locks[_step_lock_key(run_id, step_name)] = descriptor
                _owned_step_threads[_step_lock_key(run_id, step_name)] = threading.current_thread()
            descriptor = None
        return result
    finally:
        if descriptor is not None:
            _unlock_step_descriptor(descriptor)


def complete_step(
    run_id: int,
    step_name: str,
    *,
    output_ref: str | None = None,
    classification: str = "",
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """`classification` — ось, ОТДЕЛЬНАЯ от state (миграция 9): используется
    conversations.py для SUCCESS/PARTIAL (diary.py его не передаёт, остаётся
    ''). complete_step с classification означает "шаг выполнился, и его
    результат оказался достаточно хорош, чтобы считаться done" — для
    неудачной классификации (INVALID_JSON/FAILED/TIMEOUT) вызывающий код
    должен звать fail_step(), а не complete_step(), иначе is_step_done()
    перестанет ретраить анализ."""
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        _get_or_create_step(c, run_id, step_name)
        c.execute(
            "UPDATE workflow_steps SET state = 'DONE', completed_at = ?, output_ref = ?, "
            "classification = ?, last_error_code = '', last_error_summary = '' "
            "WHERE run_id = ? AND step_name = ?",
            (_now_iso(), output_ref, classification, run_id, step_name),
        )
        return get_step(run_id, step_name)  # type: ignore[return-value]

    result = _run(conn, _do)
    _release_step_lock(run_id, step_name)
    return result


def fail_step(
    run_id: int, step_name: str, error_code: str, error_summary: str,
    *, classification: str = "", conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        _get_or_create_step(c, run_id, step_name)
        c.execute(
            "UPDATE workflow_steps SET state = 'FAILED', completed_at = ?, "
            "last_error_code = ?, last_error_summary = ?, classification = ? "
            "WHERE run_id = ? AND step_name = ?",
            (_now_iso(), error_code, error_summary, classification, run_id, step_name),
        )
        return get_step(run_id, step_name)  # type: ignore[return-value]

    result = _run(conn, _do)
    _release_step_lock(run_id, step_name)
    return result


def skip_step(
    run_id: int, step_name: str, reason: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    def _do(c: sqlite3.Connection) -> dict[str, Any]:
        _get_or_create_step(c, run_id, step_name)
        c.execute(
            "UPDATE workflow_steps SET state = 'SKIPPED', completed_at = ?, "
            "last_error_summary = ? WHERE run_id = ? AND step_name = ?",
            (_now_iso(), reason, run_id, step_name),
        )
        return get_step(run_id, step_name)  # type: ignore[return-value]

    result = _run(conn, _do)
    _release_step_lock(run_id, step_name)
    return result
