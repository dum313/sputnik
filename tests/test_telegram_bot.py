# -*- coding: utf-8 -*-
"""Тесты Telegram-бота (без сети)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import telegram_bot  # noqa: E402


def test_allowed_chat_ids_parsing(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "123, -456;789")
    assert telegram_bot.allowed_chat_ids() == [123, -456, 789]


def test_allowed_chat_ids_empty(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "")
    assert telegram_bot.allowed_chat_ids() == []


def test_help_command():
    assert "Джарвис" in telegram_bot.handle_text("/start")
    assert "Джарвис" in telegram_bot.handle_text("помощь")


def test_easter_egg():
    assert "Ультрон" in telegram_bot.handle_text("/джарвис")


def test_no_start_without_token(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    assert telegram_bot.start_bot() is False


def test_api_connection_failure_never_leaks_token_in_exception(monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, SEC-02: requests-исключения печатают URL
    целиком, а URL Telegram несёт токен в пути — действующий токен так
    попал в errors.log. _api() обязан отдавать исключение без URL/токена."""
    import requests

    token = "123456789:AAExampleTokenValueForTestingOnly1234"
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", token)

    def fake_post(url, **kwargs):
        raise requests.ConnectionError(
            f"HTTPSConnectionPool(host='api.telegram.org'): "
            f"Max retries exceeded with url: /bot{token}/sendMessage"
        )

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(telegram_bot.TelegramAPIError) as error:
        telegram_bot._api("sendMessage", chat_id=1, text="hi")

    assert token not in str(error.value)
    assert "api.telegram.org" not in str(error.value)


def test_send_message_logs_no_token_on_failure(monkeypatch):
    import requests

    token = "987654321:BBExampleTokenValueForTestingOnly5678"
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", token)

    def fake_post(url, **kwargs):
        raise requests.ConnectionError(f"... /bot{token}/sendMessage ...")

    monkeypatch.setattr(requests, "post", fake_post)

    logged = []
    monkeypatch.setattr(
        telegram_bot.log_module, "log_warning", lambda msg: logged.append(msg)
    )

    telegram_bot.send_message(1, "привет")

    assert logged
    assert token not in logged[0]


def test_download_voice_logs_no_token_on_failure(monkeypatch):
    import requests

    token = "111222333:CCExampleTokenValueForTestingOnly9012"
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", token)
    monkeypatch.setattr(
        telegram_bot, "_api", lambda *a, **kw: {"result": {"file_path": "voice/x.oga"}}
    )

    def fake_get(url, **kwargs):
        raise requests.ConnectionError(f"... /file/bot{token}/voice/x.oga ...")

    monkeypatch.setattr(requests, "get", fake_get)

    logged = []
    monkeypatch.setattr(
        telegram_bot.log_module, "log_warning", lambda msg: logged.append(msg)
    )

    assert telegram_bot._download_voice("file123") is None
    assert logged
    assert token not in logged[0]
