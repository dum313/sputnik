# -*- coding: utf-8 -*-
"""provider_adapter.py — классификация исключений whatsapp_cloud в
типизированный ProviderResult (АУДИТ-КОДА-2026-08-21.md, REL-04, §4)."""

import pytest

import provider_adapter as pa
import whatsapp_cloud


COMMAND = {
    "to": "+70000000000", "template_name": "newbuild_first_touch",
    "language": "ru", "parameters": [],
}


def test_provider_result_валидирует_статус():
    with pytest.raises(ValueError):
        pa.ProviderResult(status="НЕИЗВЕСТНЫЙ")


def test_успешная_отправка_confirmed_sent(monkeypatch):
    monkeypatch.setattr(
        whatsapp_cloud, "send_approved_template",
        lambda **_kw: {"ok": True, "provider_message_id": "wamid.123"},
    )
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.CONFIRMED_SENT
    assert result.provider_id == "wamid.123"


def test_config_error_до_отправки_retryable(monkeypatch):
    def boom(**_kw):
        raise whatsapp_cloud.WhatsAppConfigError("не удалось сверить шаблон с Meta")
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.RETRYABLE_FAILURE
    assert result.error_code == "config_error"


def test_policy_error_permanent(monkeypatch):
    def boom(**_kw):
        raise whatsapp_cloud.WhatsAppPolicyError("шаблон не одобрен")
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.PERMANENT_FAILURE
    assert result.error_code == "policy_error"


def test_rejected_error_permanent(monkeypatch):
    def boom(**_kw):
        raise whatsapp_cloud.WhatsAppRejectedError("HTTP 400")
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.PERMANENT_FAILURE
    assert result.error_code == "rejected"


def test_ambiguous_delivery_unknown(monkeypatch):
    def boom(**_kw):
        raise whatsapp_cloud.AmbiguousDeliveryError("таймаут")
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.UNKNOWN
    assert result.error_code == "ambiguous"


def test_неопознанное_исключение_тоже_unknown_а_не_падает(monkeypatch):
    """send_message() никогда не бросает наружу — воркер не должен падать
    на непредвиденном исключении адаптера."""
    def boom(**_kw):
        raise RuntimeError("что-то совсем неожиданное")
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.UNKNOWN
    assert result.error_code == "unexpected_exception"


def test_успех_без_message_id_unknown(monkeypatch):
    monkeypatch.setattr(
        whatsapp_cloud, "send_approved_template",
        lambda **_kw: {"ok": True, "provider_message_id": ""},
    )
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == pa.UNKNOWN


def test_секретный_url_не_попадает_в_safe_error_summary(monkeypatch):
    """WhatsAppError уже не несёт токен по конструкции (SEC-02), но
    проверяем, что адаптер и сам не добавляет URL/заголовки в сводку —
    только str(exc), которая у whatsapp_cloud уже безопасна."""
    def boom(**_kw):
        raise whatsapp_cloud.AmbiguousDeliveryError(
            "Ответ WhatsApp не получен; повтор отключён, нужна ручная проверка"
        )
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert "graph.facebook.com" not in result.safe_error_summary
    assert "Bearer" not in result.safe_error_summary


@pytest.mark.parametrize("exc_cls,status,error_code", [
    (whatsapp_cloud.WhatsAppConfigError, pa.RETRYABLE_FAILURE, "config_error"),
    (whatsapp_cloud.WhatsAppPolicyError, pa.PERMANENT_FAILURE, "policy_error"),
    (whatsapp_cloud.WhatsAppRejectedError, pa.PERMANENT_FAILURE, "rejected"),
    (whatsapp_cloud.AmbiguousDeliveryError, pa.UNKNOWN, "ambiguous"),
])
def test_секрет_в_тексте_исключения_редактируется(monkeypatch, exc_cls, status, error_code):
    """АУДИТ-КОДА-2026-08-23.md, OUT-01: раньше все 4 типизированные ветки
    клали str(exc)[:200] в safe_error_summary без единого слоя редакции —
    если ЛЮБОЙ будущий код (не только текущий whatsapp_cloud) когда-нибудь
    положит секрет прямо в текст исключения, он верным путём уйдёт в
    outbox.last_error_summary и наружу через /api/outbox. Проверяем, что
    теперь редактор logger.redact_secrets реально применяется на этом пути —
    не полагаясь на то, что вызывающая сторона всегда была осторожна."""
    def boom(**_kw):
        raise exc_cls("сбой: token=sk-abc123secretvalue000 при отправке")
    monkeypatch.setattr(whatsapp_cloud, "send_approved_template", boom)
    result = pa.WhatsAppFirstTouchAdapter().send_message(COMMAND)
    assert result.status == status
    assert result.error_code == error_code
    assert "sk-abc123secretvalue000" not in result.safe_error_summary
    assert "вырезано" in result.safe_error_summary or "token=" not in result.safe_error_summary
