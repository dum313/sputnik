# -*- coding: utf-8 -*-
"""STOP-команда WhatsApp немедленно попадает в глобальный стоп-лист."""

import hashlib
import hmac
import json

import pytest

import action_center
import app as app_module
import config
import db
import repo_clients


@pytest.fixture(autouse=True)
def isolated_webhook_state(tmp_path, monkeypatch):
    monkeypatch.setattr(
        app_module.whatsapp_cloud,
        "WEBHOOK_STATE_FILE",
        str(tmp_path / "whatsapp-webhook-state.json"),
    )
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def _event(text="Не пишите мне", phone="70000000000"):
    return {
        "entry": [{
            "id": "waba-test",
            "changes": [{"value": {
                "metadata": {"phone_number_id": "phone-test"},
                "messages": [{
                    "id": "wamid.inbound.synthetic",
                    "from": phone,
                    "type": "text",
                    "text": {"body": text},
                }],
            }}],
        }],
    }


def _signed(raw, secret):
    digest = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": "sha256=" + digest, "Content-Type": "application/json"}


def test_signed_stop_suppresses_contact_and_updates_crm(tmp_path, monkeypatch):
    client_record = repo_clients.add_client(
        name="Тестовый Клиент", phone="+70000000000", stage="Новый",
    )
    store = tmp_path / "touch.json"
    monkeypatch.setattr(app_module.первое_касание, "STORE_FILE", str(store))
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "app-secret")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-test")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "phone-test")

    draft = app_module.первое_касание.create_draft(
        client_record,
        channel="telegram",
        generator=lambda *_: "Здравствуйте",
    )
    raw = json.dumps(_event(), ensure_ascii=False).encode()
    response = app_module.app.test_client().post(
        "/webhooks/whatsapp", data=raw, headers=_signed(raw, "app-secret")
    )

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "opt_outs": 1}
    assert app_module.первое_касание.get_record(draft["id"])["suppressed"] is True
    assert repo_clients.get_client(client_record["id"])["stage"] == "Не связываться"


def test_invalid_signature_and_other_account_cannot_suppress(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.первое_касание, "STORE_FILE", str(tmp_path / "touch.json"))
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "app-secret")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-test")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "phone-test")
    raw = json.dumps(_event()).encode()
    client = app_module.app.test_client()

    assert client.post(
        "/webhooks/whatsapp", data=raw,
        headers={"X-Hub-Signature-256": "sha256=bad", "Content-Type": "application/json"},
    ).status_code == 401

    other = _event()
    other["entry"][0]["id"] = "other-waba"
    other_raw = json.dumps(other).encode()
    response = client.post(
        "/webhooks/whatsapp", data=other_raw, headers=_signed(other_raw, "app-secret")
    )
    assert response.get_json() == {"ok": True, "opt_outs": 0}


def test_stop_without_crm_match_is_durable_for_later_reimport(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.первое_касание, "STORE_FILE", str(tmp_path / "touch.json"))
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "app-secret")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-test")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "phone-test")
    raw = json.dumps(_event()).encode()

    response = app_module.app.test_client().post(
        "/webhooks/whatsapp", data=raw, headers=_signed(raw, "app-secret")
    )
    replacement = {
        "id": 77,
        "name": "Новый Импорт",
        "phone": "+70000000000",
        "stage": "Новый",
    }
    draft = app_module.первое_касание.create_draft(
        replacement, channel="whatsapp", generator=lambda *_: "текст"
    )

    assert response.get_json() == {"ok": True, "opt_outs": 1}
    assert draft["suppressed"] is True


def test_same_signed_stop_event_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.первое_касание, "STORE_FILE", str(tmp_path / "touch.json"))
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "app-secret")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-test")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "phone-test")
    raw = json.dumps(_event()).encode()
    client = app_module.app.test_client()

    first = client.post(
        "/webhooks/whatsapp", data=raw, headers=_signed(raw, "app-secret")
    )
    second = client.post(
        "/webhooks/whatsapp", data=raw, headers=_signed(raw, "app-secret")
    )
    audit = open(app_module.первое_касание._audit_path(), encoding="utf-8").read()

    assert first.status_code == 200
    assert second.status_code == 200
    assert audit.count('"event": "suppressed"') == 1
