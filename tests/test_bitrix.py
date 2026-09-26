# -*- coding: utf-8 -*-
"""Тесты Bitrix24-клиента (без сети)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import bitrix  # noqa: E402


def test_configured_reflects_webhook_url(monkeypatch):
    monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "")
    assert bitrix.configured() is False
    monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", "https://portal.bitrix24.ru/rest/1/secret/")
    assert bitrix.configured() is True


def test_request_failure_never_leaks_webhook_key_in_exception(monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, SEC-02: тот же класс утечки, что и у
    Telegram — вебхук-ключ Bitrix24 лежит прямо в URL, и requests-исключение
    печатает URL целиком, если его не перехватить и не обернуть."""
    import requests

    secret = "abc123secretWebhookKeyForTestingOnly456"
    monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", f"https://portal.bitrix24.ru/rest/1/{secret}")

    def fake_post(url, **kwargs):
        raise requests.ConnectionError(
            f"HTTPSConnectionPool(host='portal.bitrix24.ru'): "
            f"Max retries exceeded with url: /rest/1/{secret}/crm.contact.list"
        )

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(RuntimeError) as error:
        bitrix._call("crm.contact.list")

    assert secret not in str(error.value)
    assert "bitrix24.ru" not in str(error.value)


def test_get_clients_summary_failure_message_has_no_webhook_key(monkeypatch):
    secret = "def456anotherSecretForTestingOnly789"
    monkeypatch.setattr(config, "BITRIX_WEBHOOK_URL", f"https://portal.bitrix24.ru/rest/1/{secret}")

    def failing_call(method, params=None):
        raise RuntimeError(f"Bitrix24 запрос не удался: {ConnectionError.__name__}")

    monkeypatch.setattr(bitrix, "_call", failing_call)

    result = bitrix.get_clients_summary()

    assert secret not in result
