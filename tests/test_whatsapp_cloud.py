# -*- coding: utf-8 -*-
"""Официальный WhatsApp-адаптер тестируется без обращения к Meta."""

import hashlib
import hmac
from types import SimpleNamespace

import pytest
import requests

import config
import whatsapp_cloud as whatsapp


@pytest.fixture(autouse=True)
def safe_config(monkeypatch):
    monkeypatch.setattr(whatsapp, "webhook_relay_ready", lambda: True)
    monkeypatch.setattr(whatsapp, "meta_webhook_verification_fresh", lambda: True)
    monkeypatch.setattr(
        whatsapp._PUBLIC_WEBHOOK_SESSION,
        "get",
        lambda _url, **kwargs: SimpleNamespace(ok=True, status_code=200, text=hmac.new(
            config.WHATSAPP_CLOUD_APP_SECRET.encode(),
            f"jarvis-relay-response|{kwargs['params']['jarvis_probe']}".encode(),
            hashlib.sha256,
        ).hexdigest()),
    )
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_ACCESS_TOKEN", "synthetic-token")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "123456789")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", "waba-synthetic")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_API_VERSION", "v99.0")
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_APPROVED_TEMPLATES",
        "newbuild_first_touch:ru",
    )
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
        '{"newbuild_first_touch:ru":"Здравствуйте, {{1}}! Актуален подбор новостройки?"}',
    )
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
        '{"newbuild_first_touch:ru":"Здравствуйте, {{1}}! Актуален подбор новостройки?"}',
    )
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_TIMEOUT_SECONDS", 15.0)
    monkeypatch.setattr(config, "EXTRA_CA_BUNDLE", "")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_APP_SECRET", "synthetic-app-secret")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_VERIFY_TOKEN", "synthetic-verify")
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL", "https://example.test/webhooks/whatsapp")
    monkeypatch.setattr(
        requests,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(
            ok=True,
            status_code=200,
            json=lambda: {"data": [{
                "name": "newbuild_first_touch",
                "language": "ru",
                "status": "APPROVED",
                "category": "MARKETING",
                "components": [{
                    "type": "BODY",
                    "text": "Здравствуйте, {{1}}! Актуален подбор новостройки?",
                }],
            }]},
        ),
    )


def test_missing_configuration_fails_before_network(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_ACCESS_TOKEN", "")
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: pytest.fail("network"))

    with pytest.raises(whatsapp.WhatsAppConfigError):
        whatsapp.send_approved_template(
            to="+70000000000",
            template_name="newbuild_first_touch",
            language="ru",
            parameters=["Клиент"],
            idempotency_key="synthetic-key",
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test/webhooks/whatsapp",
        "https://example.test/",
        "https://127.0.0.1/webhooks/whatsapp",
        "https://user:secret@example.test/webhooks/whatsapp",
    ],
)
def test_channel_status_requires_narrow_public_webhook_url(monkeypatch, url):
    monkeypatch.setattr(config, "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL", url)
    status = whatsapp.channel_status()
    assert status["configured"] is False
    assert any("/webhooks/whatsapp" in item for item in status["missing"])


def test_unreachable_public_webhook_blocks_before_meta_or_send(monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise requests.Timeout("private tunnel diagnostic")

    monkeypatch.setattr(whatsapp._PUBLIC_WEBHOOK_SESSION, "get", unavailable)
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: pytest.fail("Meta GET"))
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: pytest.fail("provider POST"))

    with pytest.raises(whatsapp.WhatsAppConfigError) as error:
        whatsapp.verify_remote_template("newbuild_first_touch", "ru", ["Клиент"])

    assert "private tunnel diagnostic" not in str(error.value)


def test_unapproved_template_fails_before_network(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: pytest.fail("network"))

    with pytest.raises(whatsapp.WhatsAppPolicyError):
        whatsapp.send_approved_template(
            to="+70000000000",
            template_name="not_approved",
            language="ru",
            parameters=[],
            idempotency_key="synthetic-key",
        )


def test_adapter_sends_template_payload_and_returns_provider_id(monkeypatch):
    captured = {}

    def post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return SimpleNamespace(
            ok=True,
            status_code=200,
            json=lambda: {"messages": [{"id": "wamid.synthetic"}]},
        )

    monkeypatch.setattr(requests, "post", post)
    result = whatsapp.send_approved_template(
        to="+7 (000) 000-00-00",
        template_name="newbuild_first_touch",
        language="ru",
        parameters=["Тестовый клиент"],
        idempotency_key="stable-synthetic-key",
    )

    assert result == {"ok": True, "provider_message_id": "wamid.synthetic"}
    assert captured["json"]["type"] == "template"
    assert "text" not in captured["json"]
    assert captured["json"]["to"] == "70000000000"
    # Meta не документирует idempotency header для этого endpoint: локальный
    # outbox хранит ключ, но не отправляет провайдеру выдуманный заголовок.
    assert "X-Idempotency-Key" not in captured["headers"]


def test_transport_error_is_ambiguous_and_safe(monkeypatch):
    def fail(*_args, **_kwargs):
        raise requests.Timeout("token=must-not-leak")

    monkeypatch.setattr(requests, "post", fail)
    with pytest.raises(whatsapp.AmbiguousDeliveryError) as error:
        whatsapp.send_approved_template(
            to="+70000000000",
            template_name="newbuild_first_touch",
            language="ru",
            parameters=["Тестовый клиент"],
            idempotency_key="synthetic-key",
        )

    assert "must-not-leak" not in str(error.value)


def test_rejected_response_never_exposes_provider_body(monkeypatch):
    monkeypatch.setattr(
        requests,
        "post",
        lambda *_args, **_kwargs: SimpleNamespace(
            ok=False,
            status_code=400,
            text="private provider diagnostics",
        ),
    )

    with pytest.raises(whatsapp.WhatsAppRejectedError) as error:
        whatsapp.send_approved_template(
            to="+70000000000",
            template_name="newbuild_first_touch",
            language="ru",
            parameters=["Тестовый клиент"],
            idempotency_key="synthetic-key",
        )

    assert "private provider diagnostics" not in str(error.value)


def test_remote_template_body_mismatch_blocks_before_send(monkeypatch):
    monkeypatch.setattr(
        requests,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(
            ok=True,
            status_code=200,
            json=lambda: {"data": [{
                "name": "newbuild_first_touch",
                "language": "ru",
                "status": "APPROVED",
                "category": "MARKETING",
                "components": [{"type": "BODY", "text": "Другой текст {{1}}"}],
            }]},
        ),
    )
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: pytest.fail("send"))

    with pytest.raises(whatsapp.WhatsAppPolicyError):
        whatsapp.send_approved_template(
            to="+70000000000",
            template_name="newbuild_first_touch",
            language="ru",
            parameters=["Клиент"],
            idempotency_key="synthetic-key",
        )


@pytest.mark.parametrize("status_code", [408, 409, 425, 429, 500, 504])
def test_ambiguous_http_statuses_are_never_retryable(monkeypatch, status_code):
    monkeypatch.setattr(
        requests,
        "post",
        lambda *_args, **_kwargs: SimpleNamespace(ok=False, status_code=status_code),
    )
    with pytest.raises(whatsapp.AmbiguousDeliveryError):
        whatsapp.send_approved_template(
            to="+70000000000",
            template_name="newbuild_first_touch",
            language="ru",
            parameters=["Клиент"],
            idempotency_key="synthetic-key",
        )


@pytest.mark.parametrize("category", ["UTILITY", "AUTHENTICATION"])
def test_non_marketing_template_is_blocked(monkeypatch, category):
    monkeypatch.setattr(
        requests,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(
            ok=True,
            status_code=200,
            json=lambda: {"data": [{
                "name": "newbuild_first_touch",
                "language": "ru",
                "status": "APPROVED",
                "category": category,
                "components": [{
                    "type": "BODY",
                    "text": "Здравствуйте, {{1}}! Актуален подбор новостройки?",
                }],
            }]},
        ),
    )
    with pytest.raises(whatsapp.WhatsAppPolicyError):
        whatsapp.verify_remote_template("newbuild_first_touch", "ru", ["Клиент"])


@pytest.mark.parametrize("component", ["HEADER", "FOOTER", "BUTTONS"])
def test_unpreviewed_template_components_are_blocked(monkeypatch, component):
    monkeypatch.setattr(
        requests,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(
            ok=True,
            status_code=200,
            json=lambda: {"data": [{
                "name": "newbuild_first_touch",
                "language": "ru",
                "status": "APPROVED",
                "category": "MARKETING",
                "components": [
                    {"type": "BODY", "text": "Здравствуйте, {{1}}! Актуален подбор новостройки?"},
                    {"type": component, "text": "Дополнительный текст"},
                ],
            }]},
        ),
    )
    with pytest.raises(whatsapp.WhatsAppPolicyError):
        whatsapp.verify_remote_template("newbuild_first_touch", "ru", ["Клиент"])
