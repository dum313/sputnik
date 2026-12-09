# -*- coding: utf-8 -*-
"""Сквозная проверка outbox_worker.py + первое_касание.py + provider_adapter.py
(АУДИТ-КОДА-2026-08-21.md, REL-04) — полный путь: enqueue -> claim -> send ->
SENT/HELD/CANCELLED, без единого реального сетевого вызова (FakeAdapter)."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import config
import db
import outbox_worker as worker
import provider_adapter
import repo_outbox as ob
import первое_касание as touch

WORK_TIME = datetime(2026, 8, 11, 10, 0, tzinfo=ZoneInfo("Asia/Krasnoyarsk"))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    monkeypatch.setattr(touch, "STORE_FILE", str(tmp_path / "first-touch.json"))
    monkeypatch.setattr(touch, "_now", lambda: WORK_TIME)
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APPROVED_TEMPLATES", "newbuild_first_touch:ru")
    monkeypatch.setattr(
        config, "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
        '{"newbuild_first_touch:ru":"Здравствуйте, {{1}}! Актуален подбор новостройки?"}',
    )
    worker._ADAPTERS.clear()
    yield
    db.reset_connection()
    worker._ADAPTERS.clear()


def _client(client_id=1, phone="+70000000000"):
    return {"id": client_id, "name": "Тест", "phone": phone, "wants": "двушку",
            "note": "", "stage": "Новый"}


def _approved_draft(client=None):
    client = client or _client()
    record = touch.create_draft(
        client, channel="whatsapp",
        generator=lambda *_: "Здравствуйте! Актуален подбор новостройки?",
    )
    touch.set_consent(
        record["id"], granted=True, source="форма на сайте",
        granted_at="2026-08-10T12:00:00+07:00", business_name="Тестовый бизнес",
        consent_text_version="2026-08-v1",
    )
    touch.queue_draft(record["id"])
    touch.approve_draft(record["id"])
    return touch.get_record(record["id"])


class _FakeAdapter:
    def __init__(self, result_or_factory):
        self._result_or_factory = result_or_factory
        self.calls = []

    def send_message(self, command):
        self.calls.append(command)
        if callable(self._result_or_factory):
            return self._result_or_factory(command)
        return self._result_or_factory


def _register(result_or_factory):
    adapter = _FakeAdapter(result_or_factory)
    worker.register_adapter("whatsapp_first_touch", lambda: adapter)
    return adapter


def test_confirmed_success_сквозной_путь_до_sent():
    record = _approved_draft()
    client = _client()
    enq = touch.enqueue_for_send(record["id"])
    adapter = _register(provider_adapter.ProviderResult(
        status=provider_adapter.CONFIRMED_SENT, provider_id="wamid.ok"))

    result = worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])

    assert result["processed"] == 1 and result["errors"] == []
    assert len(adapter.calls) == 1 and adapter.calls[0]["to"] == client["phone"]
    assert touch.get_record(record["id"])["status"] == "SENT"
    assert ob.get_by_id(enq["outbox"]["id"])["state"] == "SENT"


def test_owner_confirmation_sends_only_selected_pending_record(monkeypatch):
    import action_center
    import app as app_module

    first_client = _client(1, "+70000000001")
    selected_client = _client(2, "+70000000002")
    first = _approved_draft(first_client)
    selected = _approved_draft(selected_client)
    first_outbox = touch.enqueue_for_send(first["id"])["outbox"]
    selected_outbox = touch.enqueue_for_send(selected["id"])["outbox"]
    untouched = ob.get_by_id(first_outbox["id"])
    monkeypatch.setattr(app_module, "_load_clients", lambda: [first_client, selected_client])
    adapter = _register(provider_adapter.ProviderResult(
        status=provider_adapter.CONFIRMED_SENT, provider_id="wamid.selected",
    ))
    action_center._center.clear()
    try:
        client = app_module.app.test_client()
        queued = client.post(f"/api/first-touch/{selected['id']}/approve")
        assert queued.status_code == 202
        assert adapter.calls == []
        action_id = queued.get_json()["action"]["id"]

        confirmed = client.post(f"/api/actions/{action_id}/confirm")
        duplicate = client.post(f"/api/actions/{action_id}/confirm")

        assert confirmed.status_code == 200
        assert duplicate.status_code == 409
        assert len(adapter.calls) == 1
        assert adapter.calls[0]["to"] == selected_client["phone"]
        assert ob.get_by_id(selected_outbox["id"])["state"] == "SENT"
        assert touch.get_record(selected["id"])["status"] == "SENT"
        assert ob.get_by_id(first_outbox["id"]) == untouched
        assert touch.get_record(first["id"])["status"] == "APPROVED"
        assert ob.list_attempts(first_outbox["id"]) == []
    finally:
        action_center._center.clear()


def test_stop_после_enqueue_отправки_нет_и_provider_не_вызван():
    record = _approved_draft()
    client = _client()
    enq = touch.enqueue_for_send(record["id"])
    touch.set_suppressed(record["client_id"], suppressed=True, reason="передумал")
    adapter = _register(provider_adapter.ProviderResult(status=provider_adapter.CONFIRMED_SENT,
                                                          provider_id="never"))

    worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])

    assert adapter.calls == [], "provider.send_message не должен был вызываться после STOP"
    assert ob.get_by_id(enq["outbox"]["id"])["state"] == "CANCELLED"
    assert touch.get_record(record["id"])["status"] != "SENT"


def test_unknown_outcome_переводит_в_held_а_не_в_failed_или_sent():
    record = _approved_draft()
    client = _client()
    enq = touch.enqueue_for_send(record["id"])
    _register(provider_adapter.ProviderResult(status=provider_adapter.UNKNOWN,
                                                error_code="ambiguous", safe_error_summary="таймаут"))

    worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])

    assert touch.get_record(record["id"])["status"] == "HELD"
    assert ob.get_by_id(enq["outbox"]["id"])["state"] == "HELD"


def test_permanent_failure_переводит_draft_в_policy_blocked():
    record = _approved_draft()
    client = _client()
    enq = touch.enqueue_for_send(record["id"])
    _register(provider_adapter.ProviderResult(status=provider_adapter.PERMANENT_FAILURE,
                                                error_code="rejected", safe_error_summary="отклонён"))

    worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])

    assert touch.get_record(record["id"])["status"] == "POLICY_BLOCKED"
    assert ob.get_by_id(enq["outbox"]["id"])["state"] == "FAILED"


def test_retryable_failure_возвращает_draft_в_approved_и_outbox_в_pending():
    record = _approved_draft()
    client = _client()
    enq = touch.enqueue_for_send(record["id"])
    _register(provider_adapter.ProviderResult(status=provider_adapter.RETRYABLE_FAILURE,
                                                error_code="config_error", safe_error_summary="сбой сверки"))

    worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])

    assert touch.get_record(record["id"])["status"] == "APPROVED"
    outbox_row = ob.get_by_id(enq["outbox"]["id"])
    assert outbox_row["state"] == "PENDING"
    assert outbox_row["available_at"] > enq["outbox"]["available_at"]


def test_повторный_restart_worker_не_дублирует_sent():
    """"Перезапуск" — повторный вызов run_once() после успешной отправки.
    Строка уже SENT, claim_batch её не находит — второй send не произойдёт."""
    record = _approved_draft()
    client = _client()
    touch.enqueue_for_send(record["id"])
    adapter = _register(provider_adapter.ProviderResult(status=provider_adapter.CONFIRMED_SENT,
                                                          provider_id="wamid.once"))

    worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])
    second = worker.run_once("whatsapp_first_touch", clients_loader=lambda: [client])

    assert len(adapter.calls) == 1, "второй запуск не должен снова вызвать provider"
    assert second["claimed"] == 0


def test_дублирующий_enqueue_for_send_не_создаёт_вторую_запись():
    record = _approved_draft()
    first = touch.enqueue_for_send(record["id"])
    second = touch.enqueue_for_send(record["id"])
    assert first["outbox"]["id"] == second["outbox"]["id"]
    count = db.get_connection().execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    assert count == 1


def test_lease_истёк_после_unknown_outcome_реконсиляция_даёт_held_не_повтор():
    """АУДИТ REL-04: воркер "падает" ровно после начала отправки (started
    записан), но до finish/mark_*. reconcile_once() — единственный источник
    правды после restart, не claim_batch заново."""
    record = _approved_draft()
    enq = touch.enqueue_for_send(record["id"])
    claimed = ob.claim_batch("whatsapp_first_touch", 10, "worker-crashed", lease_seconds=-1)
    ob.record_attempt_started(claimed[0]["id"], claimed[0]["attempts"])

    reconciled = worker.reconcile_once()
    assert reconciled == {"reclaimed": 0, "held": 1, "applied": 0}
    assert ob.get_by_id(enq["outbox"]["id"])["state"] == "HELD"

    # следующий run_once() не пытается снова отправить — claim ничего не находит.
    adapter = _register(provider_adapter.ProviderResult(status=provider_adapter.CONFIRMED_SENT,
                                                          provider_id="never"))
    worker.run_once("whatsapp_first_touch", clients_loader=lambda: [_client()])
    assert adapter.calls == []


def test_backup_restore_сохраняет_outbox_и_held(tmp_path, monkeypatch):
    """DATA-03: outbox — таблицы в том же jarvis.db, что и остальное —
    отдельный backup target не нужен, но восстановление должно сохранить
    SENT/HELD корректно (см. также test_backup.py для валидатора реестра)."""
    import backup

    monkeypatch.setattr(backup, "_BASE", str(tmp_path))
    monkeypatch.setattr(backup, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis.db"))
    db.reset_connection()

    sent_row = ob.enqueue("whatsapp_first_touch", "draft", "d1", "k1", {"to": "+1"})
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    ob.mark_sent(sent_row["id"], "wamid.sent")
    held_row = ob.enqueue("whatsapp_first_touch", "draft", "d2", "k2", {"to": "+2"})
    ob.claim_batch("whatsapp_first_touch", 10, "w2")
    ob.mark_held(held_row["id"], "ambiguous", "таймаут")

    path = backup.make_backup()
    assert backup.validate_backup(path, test_restore=True)["ok"] is True

    import shutil
    import sqlite3
    shutil.rmtree(tmp_path / "data")
    db.reset_connection()

    import zipfile
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name == backup.MANIFEST_NAME:
                continue
            destination = tmp_path / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, open(destination, "wb") as target:
                target.write(source.read())

    db.reset_connection()
    restored_sent = ob.get_by_id(sent_row["id"])
    restored_held = ob.get_by_id(held_row["id"])
    assert restored_sent["state"] == "SENT" and restored_sent["provider_id"] == "wamid.sent"
    assert restored_held["state"] == "HELD"
    # SENT не отправляется повторно после восстановления.
    assert ob.claim_batch("whatsapp_first_touch", 10, "w3") == []
