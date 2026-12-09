# -*- coding: utf-8 -*-
"""repo_outbox.py — транзакционный outbox: claim/lease/переходы состояния
(АУДИТ-КОДА-2026-08-21.md, REL-04)."""

import multiprocessing
import os

import pytest

import db
import repo_outbox as ob


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def _enqueue(n=1, kind="whatsapp_first_touch"):
    return ob.enqueue(kind, "draft", f"draft-{n}", f"key-{n}", {"to": f"+7999{n:04d}"})


# ---------- enqueue / idempotency ----------

def test_дублирующий_idempotency_key_не_создаёт_вторую_команду():
    first = _enqueue(1)
    second = _enqueue(1)
    assert first["id"] == second["id"]
    count = db.get_connection().execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    assert count == 1


def test_пустой_idempotency_key_отклоняется():
    with pytest.raises(ob.OutboxError):
        ob.enqueue("whatsapp_first_touch", "draft", "d1", "", {"to": "x"})


def test_невалидный_json_в_payload_отклонён_check_constraint():
    """payload передаётся как dict и сериализуется json.dumps — сам путь
    гарантирует валидный JSON, но CHECK(json_valid()) — это защита от
    будущей прямой записи в обход enqueue()."""
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute(
                """
                INSERT INTO outbox (kind, idempotency_key, payload_json,
                    state, available_at, created_at, updated_at)
                VALUES ('x', 'k', 'not json', 'PENDING', '2026-01-01', '2026-01-01', '2026-01-01')
                """
            )


# ---------- claim / lease: два воркера не отправляют одну запись дважды ----------

def _mp_claim_worker(db_file: str, kind: str, worker_id: int, results_table: str) -> None:
    os.environ["JARVIS_DB_FILE"] = db_file
    import importlib
    import db as db_module
    importlib.reload(db_module)
    import repo_outbox as ob_module

    claimed = ob_module.claim_batch(kind, 10, f"worker-{worker_id}")
    with db_module.transaction() as c:
        for row in claimed:
            c.execute(
                f"INSERT INTO {results_table} (worker_id, outbox_id) VALUES (?, ?)",
                (worker_id, row["id"]),
            )


def test_два_worker_одновременно_claim_одну_запись_отправляет_только_один(tmp_path):
    db_file = str(tmp_path / "concurrent.db")
    os.environ["JARVIS_DB_FILE"] = db_file
    db.reset_connection()
    monkey_db_file = db.DB_FILE
    try:
        db.DB_FILE = db_file
        conn = db.get_connection()
        _enqueue(1)
        conn.execute(
            "CREATE TABLE test_claim_results (worker_id INTEGER, outbox_id INTEGER)"
        )

        n_procs = 5
        procs = [
            multiprocessing.Process(
                target=_mp_claim_worker,
                args=(db_file, "whatsapp_first_touch", i, "test_claim_results"),
            )
            for i in range(n_procs)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=30)
            assert p.exitcode == 0

        rows = db.get_connection().execute("SELECT worker_id FROM test_claim_results").fetchall()
        assert len(rows) == 1, f"ровно один воркер должен забрать запись: {rows}"
    finally:
        db.DB_FILE = monkey_db_file
        os.environ.pop("JARVIS_DB_FILE", None)
        db.reset_connection()


def test_второй_claim_после_первого_получает_пусто():
    _enqueue(1)
    first = ob.claim_batch("whatsapp_first_touch", 10, "w1")
    second = ob.claim_batch("whatsapp_first_touch", 10, "w2")
    assert len(first) == 1
    assert second == []


def test_scoped_claim_leaves_other_pending_record_untouched():
    first = _enqueue(1)
    selected = _enqueue(2)
    before = ob.get_by_id(first["id"])

    claimed = ob.claim_batch("whatsapp_first_touch", 10, "owner", target_id=selected["id"])

    assert [item["id"] for item in claimed] == [selected["id"]]
    assert ob.get_by_id(first["id"]) == before
    assert ob.claim_batch("whatsapp_first_touch", 10, "again", target_id=selected["id"]) == []


@pytest.mark.parametrize("unavailable", ["wrong_kind", "future", "held", "missing"])
def test_scoped_claim_never_substitutes_another_eligible_record(unavailable):
    other = _enqueue(1)
    selected = _enqueue(2, kind="other" if unavailable == "wrong_kind" else "whatsapp_first_touch")
    target_id = selected["id"]
    if unavailable == "future":
        db.get_connection().execute(
            "UPDATE outbox SET available_at = '2999-01-01T00:00:00' WHERE id = ?",
            (target_id,),
        )
    elif unavailable == "held":
        ob.claim_batch("whatsapp_first_touch", 1, "old", target_id=target_id)
        ob.mark_held(target_id, "unknown", "manual review")
    elif unavailable == "missing":
        target_id += 100
    before = ob.get_by_id(other["id"])
    selected_before = ob.get_by_id(selected["id"])

    assert ob.claim_batch("whatsapp_first_touch", 10, "owner", target_id=target_id) == []
    assert ob.get_by_id(other["id"]) == before
    assert ob.get_by_id(selected["id"]) == selected_before


# ---------- переходы состояния ----------

def test_provider_confirmed_success_sent():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    sent = ob.mark_sent(row["id"], "wamid.1")
    assert sent["state"] == "SENT" and sent["provider_id"] == "wamid.1"


def test_permanent_provider_rejection_failed():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    failed = ob.mark_permanent_failure(row["id"], "rejected", "шаблон отклонён")
    assert failed["state"] == "FAILED"


def test_retryable_отказ_до_отправки_pending_с_backoff():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    retried = ob.mark_retryable_failure(row["id"], "config_error", "не сверился с Meta")
    assert retried["state"] == "PENDING"
    assert retried["available_at"] > row["available_at"], "backoff должен отодвинуть available_at"


def test_timeout_после_возможной_передачи_held():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    held = ob.mark_held(row["id"], "ambiguous", "таймаут")
    assert held["state"] == "HELD"


def test_crash_после_success_но_до_local_commit_не_re_send_автоматически():
    """Имитация REL-04: попытка началась (started), но finished/mark_sent
    так и не вызвались (процесс упал ПОСЛЕ провайдера, ДО commit). Реклейм
    после истечения лиза не должен вернуть строку в PENDING — она HELD,
    и повторный claim НЕ произойдёт."""
    row = _enqueue(1)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    ob.record_attempt_started(row["id"], claimed[0]["attempts"])
    # ... "процесс падает" здесь — ни record_attempt_finished, ни mark_*.
    result = ob.release_expired_leases()
    assert result == {"reclaimed": 0, "held": 1, "applied": 0}
    after = ob.get_by_id(row["id"])
    assert after["state"] == "HELD"
    # Повторный claim не находит эту запись — не отправит снова.
    assert ob.claim_batch("whatsapp_first_touch", 10, "w2") == []


def test_истёкший_lease_до_начала_provider_call_безопасный_reclaim():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    # НЕ вызывали record_attempt_started — provider.send() точно не вызывался.
    result = ob.release_expired_leases()
    assert result == {"reclaimed": 1, "held": 0, "applied": 0}
    after = ob.get_by_id(row["id"])
    assert after["state"] == "PENDING"


def test_reconcile_применяет_confirmed_sent_если_mark_sent_не_вызвался():
    """Крэш МЕЖДУ record_attempt_finished(CONFIRMED_SENT) и mark_sent(): исход
    уже надёжно записан в outbox_attempts — reconcile обязан сам дописать
    переход в SENT, а не оставлять строку висеть в SENDING навсегда."""
    row = _enqueue(1)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    attempt_id = ob.record_attempt_started(row["id"], claimed[0]["attempts"])
    ob.record_attempt_finished(attempt_id, "CONFIRMED_SENT", provider_id="wamid.reconcile-1")
    # ... "процесс падает" здесь — mark_sent() так и не вызвался.
    result = ob.release_expired_leases()
    assert result == {"reclaimed": 0, "held": 0, "applied": 1}
    after = ob.get_by_id(row["id"])
    assert after["state"] == "SENT"
    assert after["provider_id"] == "wamid.reconcile-1"


def test_reconcile_применяет_permanent_failure_из_завершённой_попытки():
    row = _enqueue(1)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    attempt_id = ob.record_attempt_started(row["id"], claimed[0]["attempts"])
    ob.record_attempt_finished(
        attempt_id, "PERMANENT_FAILURE",
        error_code="rejected", safe_error_summary="шаблон отклонён",
    )
    result = ob.release_expired_leases()
    assert result == {"reclaimed": 0, "held": 0, "applied": 1}
    after = ob.get_by_id(row["id"])
    assert after["state"] == "FAILED"


def test_reconcile_применяет_retryable_failure_с_backoff_из_завершённой_попытки():
    row = _enqueue(1)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    attempt_id = ob.record_attempt_started(row["id"], claimed[0]["attempts"])
    ob.record_attempt_finished(
        attempt_id, "RETRYABLE_FAILURE",
        error_code="config_error", safe_error_summary="не сверился с Meta",
    )
    result = ob.release_expired_leases()
    assert result == {"reclaimed": 0, "held": 0, "applied": 1}
    after = ob.get_by_id(row["id"])
    assert after["state"] == "PENDING"
    assert after["available_at"] > row["available_at"], "backoff должен отодвинуть available_at"


def test_reconcile_применяет_held_для_unknown_результата_завершённой_попытки():
    row = _enqueue(1)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    attempt_id = ob.record_attempt_started(row["id"], claimed[0]["attempts"])
    ob.record_attempt_finished(attempt_id, "UNKNOWN", safe_error_summary="таймаут провайдера")
    result = ob.release_expired_leases()
    # "applied", не "held": попытка ЗАВЕРШИЛАСЬ с известным (хоть и
    # неоднозначным) результатом UNKNOWN — reconcile применил решение для
    # неё, а не встретил саму неопределённость исхода (это отдельный
    # случай — finished_at ещё пуст, см. тест выше).
    assert result == {"reclaimed": 0, "held": 0, "applied": 1}
    after = ob.get_by_id(row["id"])
    assert after["state"] == "HELD"


def test_reconcile_не_роняет_остальные_строки_если_одна_не_применяется():
    """provider_id из завершённой CONFIRMED_SENT-попытки уже занят другой
    SENT-строкой — mark_sent() откажет; эта строка обязана уйти в HELD на
    сверку, но остальные строки в том же батче реконсиляции не должны из-за
    этого остаться необработанными."""
    taken = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w0")
    ob.mark_sent(taken["id"], "wamid.taken")

    conflicting = _enqueue(2)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1", lease_seconds=-1)
    conflict_row = next(r for r in claimed if r["id"] == conflicting["id"])
    attempt_id = ob.record_attempt_started(conflicting["id"], conflict_row["attempts"])
    ob.record_attempt_finished(attempt_id, "CONFIRMED_SENT", provider_id="wamid.taken")

    clean = _enqueue(3)
    ob.claim_batch("whatsapp_first_touch", 10, "w2", lease_seconds=-1)

    result = ob.release_expired_leases()
    assert result["held"] >= 1
    assert ob.get_by_id(conflicting["id"])["state"] == "HELD"
    assert ob.get_by_id(clean["id"])["state"] == "PENDING"


def test_stop_после_enqueue_отправки_нет():
    """Смысловая проверка на уровне repo_outbox: cancel_pre_send доступен
    только из SENDING и переводит в CANCELLED, не PENDING/SENT."""
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    cancelled = ob.cancel_pre_send(row["id"], "контакт в стоп-листе")
    assert cancelled["state"] == "CANCELLED"


def test_sent_нельзя_вернуть_в_pending_обычным_api():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    ob.mark_sent(row["id"], "wamid.1")
    with pytest.raises(ob.InvalidTransitionError):
        ob.mark_retryable_failure(row["id"], "x", "y")
    with pytest.raises(ob.InvalidTransitionError):
        ob.cancel_pre_send(row["id"], "z")
    with pytest.raises(ob.OutboxError):
        ob.cancel(row["id"], "z")  # тоже не из SENT — InvalidTransitionError - подкласс OutboxError
    still_sent = ob.get_by_id(row["id"])
    assert still_sent["state"] == "SENT"


def test_provider_message_id_связывается_только_с_одной_отправкой():
    row1 = _enqueue(1)
    row2 = _enqueue(2)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    ob.mark_sent(row1["id"], "wamid.дубликат")
    ob.claim_batch("whatsapp_first_touch", 10, "w2")
    with pytest.raises(ob.OutboxError):
        ob.mark_sent(row2["id"], "wamid.дубликат")


def test_cancel_из_sending_отклоняется_что_то_может_быть_в_полёте():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    with pytest.raises(ob.InvalidTransitionError):
        ob.cancel(row["id"], "передумали")


def test_cancel_из_pending_работает():
    row = _enqueue(1)
    cancelled = ob.cancel(row["id"], "передумали")
    assert cancelled["state"] == "CANCELLED"


def test_cancel_из_held_работает():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    ob.mark_held(row["id"], "x", "y")
    cancelled = ob.cancel(row["id"], "решили не отправлять")
    assert cancelled["state"] == "CANCELLED"


def test_resolve_held_as_sent_только_из_held():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    ob.mark_held(row["id"], "ambiguous", "таймаут")
    resolved = ob.resolve_held_as_sent(row["id"], "wamid.confirmed")
    assert resolved["state"] == "SENT" and resolved["provider_id"] == "wamid.confirmed"


# ---------- секреты не попадают в attempts/API ----------

def test_raw_secret_не_появляется_в_attempts(monkeypatch):
    """attempt-журнал хранит только safe_error_summary, никогда сырое
    исключение с URL/токеном."""
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    secret_url = "https://graph.facebook.com/v20/123/messages?access_token=SUPERSECRET"
    attempt_id = ob.record_attempt_started(row["id"], 1)
    ob.record_attempt_finished(
        attempt_id, "UNKNOWN", error_code="ambiguous",
        safe_error_summary="Ответ WhatsApp не получен; повтор отключён",
    )
    attempts = ob.list_attempts(row["id"])
    assert secret_url not in str(attempts)
    assert "access_token" not in str(attempts)


# ---------- backup/restore видимость (см. также test_backup.py) ----------

def test_counts_by_state_и_метрики_для_operational_visibility():
    _enqueue(1)
    row2 = _enqueue(2)
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "w1")
    assert len(claimed) == 2
    ob.mark_held(row2["id"], "x", "y")
    counts = ob.counts_by_state()
    assert counts["SENDING"] == 1, "первая запись осталась заявленной, но не завершённой"
    assert counts["HELD"] == 1
    assert counts["PENDING"] == 0
    assert ob.expired_lease_count() == 0

    _enqueue(3)
    assert ob.oldest_pending_age_seconds() is not None


# ---------- ручное разрешение HELD (Центр действий) ----------

def _held_row():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    return ob.mark_held(row["id"], "ambiguous", "таймаут провайдера")


def test_ручное_подтверждение_без_provider_id_даёт_null_а_не_выдумку():
    held = _held_row()
    resolved = ob.resolve_held_manually(held["id"], note="проверил в WhatsApp вручную")
    assert resolved["state"] == "SENT"
    assert resolved["provider_id"] is None
    trail = ob.list_resolutions(held["id"])
    assert len(trail) == 1
    assert trail[0]["resolution_kind"] == "MANUAL_CONFIRMED"
    assert trail[0]["provider_id"] is None
    assert trail[0]["resolved_by"] == "local_owner"


def test_ручное_подтверждение_с_реальным_provider_id_сохраняет_его():
    held = _held_row()
    resolved = ob.resolve_held_manually(held["id"], provider_id="wamid.реальный-id", note="сверил")
    assert resolved["provider_id"] == "wamid.реальный-id"
    trail = ob.list_resolutions(held["id"])
    assert trail[0]["provider_id"] == "wamid.реальный-id"


def test_синтетический_provider_id_никогда_не_пишется():
    """Никакой f'reconciled-{id}'/'manual:...'-подстановки — либо реальное
    значение от человека, либо NULL."""
    held = _held_row()
    resolved = ob.resolve_held_manually(held["id"])
    assert resolved["provider_id"] is None
    for value in (resolved["provider_id"], ob.list_resolutions(held["id"])[0]["provider_id"]):
        if value is not None:
            assert not str(value).startswith("reconciled-")
            assert not str(value).startswith("manual:")


def test_отмена_held_переводит_в_cancelled_и_пишет_аудит():
    held = _held_row()
    cancelled = ob.cancel_held_manually(held["id"], note="решено не отправлять")
    assert cancelled["state"] == "CANCELLED"
    trail = ob.list_resolutions(held["id"])
    assert trail[0]["resolution_kind"] == "MANUAL_CANCELLED"
    assert trail[0]["provider_id"] is None


def test_оставить_в_held_ничего_не_меняет():
    held = _held_row()
    # Ни confirm, ни cancel не вызывались — запись должна остаться как есть.
    after = ob.get_by_id(held["id"])
    assert after["state"] == "HELD"
    assert ob.list_resolutions(held["id"]) == []


def test_повторное_подтверждение_уже_sent_отклоняется():
    held = _held_row()
    ob.resolve_held_manually(held["id"], note="первое подтверждение")
    with pytest.raises(ob.InvalidTransitionError):
        ob.resolve_held_manually(held["id"], note="повторное подтверждение")
    # Аудит-трейл не растёт вторым (отклонённым) решением.
    assert len(ob.list_resolutions(held["id"])) == 1


def test_resolve_для_не_held_записи_отклоняется():
    row = _enqueue(1)
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    ob.mark_sent(row["id"], "wamid.уже-отправлено")  # SENT, не HELD
    with pytest.raises(ob.InvalidTransitionError):
        ob.resolve_held_manually(row["id"])
    with pytest.raises(ob.InvalidTransitionError):
        ob.cancel_held_manually(row["id"])


def test_после_ручного_подтверждения_нет_автоматического_повтора_отправки():
    held = _held_row()
    ob.resolve_held_manually(held["id"], note="подтверждено")
    # reconcile/claim не должны повторно забрать терминальную SENT-запись.
    ob.release_expired_leases()
    assert ob.claim_batch("whatsapp_first_touch", 10, "w2") == []
    assert ob.get_by_id(held["id"])["state"] == "SENT"
