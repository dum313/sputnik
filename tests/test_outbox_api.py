# -*- coding: utf-8 -*-
"""Outbox: реконсиляция по расписанию (Этап 3b) + read/HELD API (Этап 3c).

Планировщик APScheduler запускается только под `if __name__ == "__main__"`
в app.py — здесь тестируется напрямую сам _reconcile_outbox_safe(), без
запуска реального APScheduler (см. tests/test_api_diary_upload.py за тем же
паттерном для других `_..._safe`-обёрток)."""

import pytest

import app as app_module
import db
import repo_outbox as ob


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_reconcile_outbox_safe_вызывает_только_reconcile_once(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "outbox_worker.reconcile_once",
        lambda *a, **kw: calls.append(1) or {"reclaimed": 0, "held": 0, "applied": 0},
    )
    result = app_module._reconcile_outbox_safe()
    assert calls == [1]
    assert result == {"reclaimed": 0, "held": 0, "applied": 0}


def test_background_recovery_does_not_claim_or_send_pending(monkeypatch):
    pending = ob.enqueue("whatsapp_first_touch", "draft", "pending", "pending", {})
    interrupted = ob.enqueue("whatsapp_first_touch", "draft", "interrupted", "interrupted", {})
    claimed = ob.claim_batch(
        "whatsapp_first_touch", 1, "old-worker", lease_seconds=-1,
        target_id=interrupted["id"],
    )
    ob.record_attempt_started(interrupted["id"], claimed[0]["attempts"])
    before = ob.get_by_id(pending["id"])
    forbidden_calls = []

    def forbidden(*args, **kwargs):
        forbidden_calls.append(True)
        raise AssertionError("Background recovery must not dispatch messages")

    for name in ("run_once", "run_batch", "_adapter_for"):
        monkeypatch.setattr(f"outbox_worker.{name}", forbidden)
    monkeypatch.setattr(ob, "claim_batch", forbidden)
    monkeypatch.setattr("provider_adapter.WhatsAppFirstTouchAdapter.send_message", forbidden)

    result = app_module._reconcile_outbox_safe()

    assert result == {"reclaimed": 0, "held": 1, "applied": 0}
    assert forbidden_calls == []
    assert ob.get_by_id(pending["id"]) == before
    assert ob.get_by_id(interrupted["id"])["state"] == "HELD"
    assert ob.list_attempts(pending["id"]) == []


def test_reconcile_outbox_safe_не_роняет_scheduler_при_ошибке(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("боевая ошибка воркера")

    monkeypatch.setattr("outbox_worker.reconcile_once", boom)
    result = app_module._reconcile_outbox_safe()
    assert result == []  # не поднимает исключение наружу — иначе уронит APScheduler


def test_outbox_reconciler_job_зарегистрирован_в_scheduler_блоке():
    """Не запускаем реальный APScheduler (весь блок под __main__) — проверяем
    исходник напрямую, как и для day-dispatcher (см.
    tests/test_interface_day_dispatcher.py)."""
    import pathlib
    source = pathlib.Path(app_module.__file__).read_text(encoding="utf-8")
    assert 'id="outbox-reconciler"' in source


def _held_row_with_secret_payload(*, draft_id="d1", idempotency_key="key-1"):
    row = ob.enqueue(
        "whatsapp_first_touch", "draft", draft_id, idempotency_key,
        {"to": "+79990001122", "draft_id": f"секретный-{draft_id}"},
    )
    ob.claim_batch("whatsapp_first_touch", 10, "w1")
    return ob.mark_held(row["id"], "ambiguous", "таймаут провайдера")


class TestOutboxApi:
    def test_api_outbox_отдаёт_held_без_payload(self):
        held = _held_row_with_secret_payload()
        client = app_module.app.test_client()
        resp = client.get("/api/outbox")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["counts"]["HELD"] == 1
        assert len(data["held"]) == 1
        assert data["held"][0]["id"] == held["id"]
        assert "payload" not in data["held"][0]
        assert "секретный-draft-id" not in str(data)
        assert "+79990001122" not in str(data)

    def test_prepare_confirm_и_execute_переводит_held_в_sent(self):
        held = _held_row_with_secret_payload()
        client = app_module.app.test_client()

        created = client.post(
            "/api/actions",
            json={"kind": "outbox.resolve_held",
                  "payload": {"outbox_id": held["id"], "decision": "confirm",
                              "provider_id": "wamid.реальный", "note": "проверил вручную"}},
        )
        assert created.status_code == 201
        action = created.get_json()["action"]
        assert "payload" not in action

        confirmed = client.post(f"/api/actions/{action['id']}/confirm")
        assert confirmed.status_code == 200

        after = ob.get_by_id(held["id"])
        assert after["state"] == "SENT"
        assert after["provider_id"] == "wamid.реальный"

    def test_prepare_cancel_и_execute_переводит_held_в_cancelled(self):
        held = _held_row_with_secret_payload()
        client = app_module.app.test_client()

        created = client.post(
            "/api/actions",
            json={"kind": "outbox.resolve_held",
                  "payload": {"outbox_id": held["id"], "decision": "cancel",
                              "note": "решено не отправлять"}},
        )
        assert created.status_code == 201
        action_id = created.get_json()["action"]["id"]

        confirmed = client.post(f"/api/actions/{action_id}/confirm")
        assert confirmed.status_code == 200
        assert ob.get_by_id(held["id"])["state"] == "CANCELLED"

    def test_create_action_для_не_held_записи_отклоняется(self):
        row = ob.enqueue("whatsapp_first_touch", "draft", "d2", "key-2", {"to": "x"})
        client = app_module.app.test_client()
        resp = client.post(
            "/api/actions",
            json={"kind": "outbox.resolve_held",
                  "payload": {"outbox_id": row["id"], "decision": "confirm"}},
        )
        assert resp.status_code == 400

    def test_create_action_валидирует_decision(self):
        held = _held_row_with_secret_payload()
        client = app_module.app.test_client()
        resp = client.post(
            "/api/actions",
            json={"kind": "outbox.resolve_held",
                  "payload": {"outbox_id": held["id"], "decision": "мимо"}},
        )
        assert resp.status_code == 400

    def test_оставить_в_held_без_создания_действия_ничего_не_меняет(self):
        held = _held_row_with_secret_payload()
        assert ob.get_by_id(held["id"])["state"] == "HELD"

    def test_после_подтверждения_нет_автоматического_повтора_отправки(self):
        held = _held_row_with_secret_payload()
        client = app_module.app.test_client()
        created = client.post(
            "/api/actions",
            json={"kind": "outbox.resolve_held",
                  "payload": {"outbox_id": held["id"], "decision": "confirm"}},
        )
        client.post(f"/api/actions/{created.get_json()['action']['id']}/confirm")

        ob.release_expired_leases()
        assert ob.claim_batch("whatsapp_first_touch", 10, "w2") == []
        assert ob.get_by_id(held["id"])["state"] == "SENT"

    def test_решение_одной_из_двух_held_записей_не_меняет_соседнюю(self):
        first = _held_row_with_secret_payload(
            draft_id="d-first", idempotency_key="key-first",
        )
        second = _held_row_with_secret_payload(
            draft_id="d-second", idempotency_key="key-second",
        )
        client = app_module.app.test_client()

        created = client.post(
            "/api/actions",
            json={
                "kind": "outbox.resolve_held",
                "payload": {
                    "outbox_id": first["id"],
                    "decision": "confirm",
                    "provider_id": "wamid.only-first",
                },
            },
        )
        assert created.status_code == 201
        action_id = created.get_json()["action"]["id"]
        confirmed = client.post(f"/api/actions/{action_id}/confirm")
        assert confirmed.status_code == 200

        assert ob.get_by_id(first["id"])["state"] == "SENT"
        assert ob.get_by_id(second["id"])["state"] == "HELD"
        listing = client.get("/api/outbox").get_json()
        assert listing["counts"]["HELD"] == 1
        assert {item["id"] for item in listing["held"]} == {second["id"]}

class TestWorkflowStatusApi:
    def test_api_workflow_status_считает_diary_и_conversation_отдельно(self):
        import repo_workflow as wf
        wf.start_or_get_run("diary", "d1", "d1")
        held = wf.start_or_get_run("diary", "d2", "d2")
        wf.mark_run_held(held["id"], "step_attempts_exceeded", "провалилось 5 раз")
        wf.start_or_get_run("conversation", "c1", "c1")

        client = app_module.app.test_client()
        resp = client.get("/api/workflow/status")
        assert resp.status_code == 200
        data = resp.get_json()

        assert data["diary"]["counts"]["RECEIVED"] == 1
        assert data["diary"]["counts"]["HELD"] == 1
        assert len(data["diary"]["held"]) == 1
        assert data["diary"]["held"][0]["source_id"] == "d2"
        assert data["conversation"]["counts"]["RECEIVED"] == 1
        assert data["conversation"]["held"] == []


class TestOutboxActionCenterContract:
    def test_действие_action_center_confirm_cancel_контракт_не_изменился(self):
        """Регрессия: confirm()/cancel() остаются без параметров — вся
        валидация HELD/decision происходит на этапе создания действия."""
        import action_center
        import inspect
        assert list(inspect.signature(action_center.ActionCenter.confirm).parameters) == ["self", "action_id"]
        assert list(inspect.signature(action_center.ActionCenter.cancel).parameters) == ["self", "action_id"]
