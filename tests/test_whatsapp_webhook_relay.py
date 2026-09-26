# -*- coding: utf-8 -*-
"""Публичный relay не раскрывает остальные API Джарвиса."""

import hashlib
import hmac
import io
from types import SimpleNamespace

import config
import whatsapp_webhook_relay as relay


def _signature(raw: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return "sha256=" + digest


def test_relay_exposes_only_whatsapp_path(monkeypatch):
    calls = []
    monkeypatch.setattr(relay._LOCAL_SESSION, "post", lambda *args, **kwargs: calls.append((args, kwargs)))

    response = relay.app.test_client().get("/api/clients")

    assert response.status_code == 404
    assert calls == []
    assert {rule.rule for rule in relay.app.url_map.iter_rules()} == {"/webhooks/whatsapp"}
    assert relay._LOCAL_SESSION.trust_env is False


def test_channel_status_fails_closed_when_relay_is_not_ready(monkeypatch):
    import whatsapp_cloud

    monkeypatch.setattr(whatsapp_cloud, "webhook_relay_ready", lambda: False)
    status = whatsapp_cloud.channel_status()

    assert status["configured"] is False
    assert "безопасный локальный webhook relay" in status["missing"]


def test_relay_verification_uses_constant_time_token(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_VERIFY_TOKEN", "synthetic-verify")
    monkeypatch.setattr(relay.whatsapp_cloud, "record_meta_webhook_verification", lambda: None)
    client = relay.app.test_client()

    accepted = client.get(
        "/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=synthetic-verify&hub.challenge=42"
    )
    rejected = client.get(
        "/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=42"
    )

    assert accepted.status_code == 200
    assert accepted.get_data(as_text=True) == "42"
    assert rejected.status_code == 403


def test_meta_verification_is_persisted_privately_and_becomes_fresh(tmp_path, monkeypatch):
    state = tmp_path / "whatsapp-webhook-state.json"
    monkeypatch.setattr(relay.whatsapp_cloud, "WEBHOOK_STATE_FILE", str(state))
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-secret")
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL",
        "https://example.test/webhooks/whatsapp",
    )
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-one")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "phone-one")

    relay.whatsapp_cloud.record_meta_webhook_verification()

    assert relay.whatsapp_cloud.meta_webhook_verification_fresh() is True
    assert state.stat().st_mode & 0o077 == 0

    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL",
        "https://changed.example.test/webhooks/whatsapp",
    )
    assert relay.whatsapp_cloud.meta_webhook_verification_fresh() is False

    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL",
        "https://example.test/webhooks/whatsapp",
    )
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-two")
    assert relay.whatsapp_cloud.meta_webhook_verification_fresh() is False


def test_relay_answers_only_authenticated_end_to_end_probe(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-secret")
    nonce = "synthetic-probe-1234567890"
    signature = hmac.new(
        b"synthetic-secret", f"jarvis-relay|{nonce}".encode(), hashlib.sha256
    ).hexdigest()
    response_proof = hmac.new(
        b"synthetic-secret",
        f"jarvis-relay-response|{nonce}".encode(),
        hashlib.sha256,
    ).hexdigest()
    client = relay.app.test_client()

    accepted = client.get(
        "/webhooks/whatsapp?jarvis_probe=" + nonce,
        headers={"X-Jarvis-Relay-Probe": signature},
    )
    rejected = client.get(
        "/webhooks/whatsapp?jarvis_probe=" + nonce,
        headers={"X-Jarvis-Relay-Probe": "bad"},
    )

    assert accepted.status_code == 200
    assert accepted.get_data(as_text=True) == response_proof
    assert rejected.status_code == 403


def test_relay_rejects_unsigned_body_without_forward(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-secret")
    calls = []
    monkeypatch.setattr(relay._LOCAL_SESSION, "post", lambda *args, **kwargs: calls.append((args, kwargs)))

    response = relay.app.test_client().post(
        "/webhooks/whatsapp", data=b"{}", content_type="application/json"
    )

    assert response.status_code == 401
    assert calls == []


def test_relay_forwards_only_verified_raw_event(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-secret")
    captured = {}

    def forward(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return SimpleNamespace(
            status_code=200,
            content=b'{"ok":true,"opt_outs":1}',
            headers={"Content-Type": "application/json"},
        )

    monkeypatch.setattr(relay._LOCAL_SESSION, "post", forward)
    raw = b'{"entry":[]}'
    signature = _signature(raw, "synthetic-secret")
    response = relay.app.test_client().post(
        "/webhooks/whatsapp",
        data=raw,
        headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "opt_outs": 1}
    assert captured["url"] == relay._internal_webhook_url()
    assert captured["data"] == raw
    assert captured["headers"]["X-Hub-Signature-256"] == signature


def test_relay_fails_closed_when_jarvis_is_down(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-secret")

    def fail(*_args, **_kwargs):
        raise relay.requests.Timeout("private diagnostic")

    monkeypatch.setattr(relay._LOCAL_SESSION, "post", fail)
    raw = b"{}"
    response = relay.app.test_client().post(
        "/webhooks/whatsapp",
        data=raw,
        headers={
            "X-Hub-Signature-256": _signature(raw, "synthetic-secret"),
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 503
    assert "private diagnostic" not in response.get_data(as_text=True)


def test_relay_tracks_configured_local_jarvis_port(monkeypatch):
    monkeypatch.setenv("PORT", "6060")
    assert relay._internal_webhook_url() == "http://127.0.0.1:6060/webhooks/whatsapp"


def test_relay_rejects_streamed_oversized_body_without_content_length(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-secret")
    payload = b"x" * (relay.MAX_BODY_BYTES + 1)
    response = relay.app.test_client().open(
        "/webhooks/whatsapp",
        method="POST",
        input_stream=io.BytesIO(payload),
        content_length=None,
        environ_overrides={"wsgi.input_terminated": True},
    )
    assert response.status_code == 413
