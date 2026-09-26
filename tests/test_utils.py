# -*- coding: utf-8 -*-
"""
Unit tests for utils module.
"""

from datetime import datetime

import pytest
import utils


class TestDescribeError:
    """Test error description for user-friendly messages."""
    
    def test_module_not_found(self):
        """Format ModuleNotFoundError."""
        error = ModuleNotFoundError("No module named 'anthropic'")
        error.name = "anthropic"
        desc = utils.describe_error(error)
        assert "Модуль не установлен" in desc
        assert "anthropic" in desc
    
    def test_connection_error(self):
        """Format connection error."""
        error = ConnectionError("Connection refused to localhost:1234")
        desc = utils.describe_error(error)
        assert "Модель недоступна" in desc
    
    def test_api_key_error(self):
        """Format API key authentication error."""
        error = Exception("401 Unauthorized: Invalid API key")
        desc = utils.describe_error(error)
        assert "аутентификации" in desc or "ключ" in desc
    
    def test_rate_limit_error(self):
        """Format rate limit error."""
        error = Exception("429 Too Many Requests")
        desc = utils.describe_error(error)
        assert "rate limit" in desc or "перегружен" in desc
    
    def test_timeout_error(self):
        """Про таймаут говорим человеку, что именно крутить."""
        error = TimeoutError("Request timed out after 30s")
        desc = utils.describe_error(error)
        assert "не успела ответить" in desc
        assert "LOCAL_TIMEOUT" in desc, "нужно назвать настройку, а не просто ошибку"

    def test_timeout_error_names_real_model(self):
        """Имя модели берём из настроек, а не пишем в коде.

        Раньше здесь было зашито «GPT-OSS-20B», хотя работает Qwen, —
        и подсказка уводила не туда.
        """
        import config
        desc = utils.describe_error(TimeoutError("timed out"))
        assert "GPT-OSS" not in desc
        assert config.MODEL_LOCAL in desc


class TestValidation:
    """Test API key validation."""
    
    def test_validate_api_key_valid_anthropic(self, monkeypatch, mock_env):
        """Validate valid Anthropic key."""
        key = utils.validate_api_key("anthropic")
        assert key is not None
        assert key.startswith("sk-ant-")
    
    def test_validate_api_key_invalid(self, monkeypatch):
        """Validate invalid API key."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "invalid-key")
        key = utils.validate_api_key("anthropic")
        assert key is None
    
    def test_check_provider_available(self, monkeypatch, mock_env):
        """Check provider availability."""
        available = utils.check_provider_available("anthropic")
        assert available is True
    
    def test_check_provider_unavailable(self, monkeypatch):
        """Check unavailable provider."""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        available = utils.check_provider_available("anthropic")
        assert available is False


class TestFormatting:
    """Test prompt and message formatting."""
    
    def test_format_task_for_agent(self):
        """Format task with memory context."""
        task = "Find apartments"
        memory = "[Researcher] Found 3 options"
        
        formatted = utils.format_task_for_agent(task, memory)
        assert "TASK:" in formatted
        assert "Find apartments" in formatted
        assert "TEAM SHARED MEMORY" in formatted
        assert "Found 3 options" in formatted
    
    def test_sanitize_filename(self):
        """Sanitize dangerous filename characters."""
        unsafe = "../../etc/passwd"
        safe = utils.sanitize_filename(unsafe)
        assert ".." not in safe
        assert "/" not in safe
        
        unsafe2 = "diary\\..\\secret.txt"
        safe2 = utils.sanitize_filename(unsafe2)
        assert "/" not in safe2
        assert "\\" not in safe2
        assert ".." not in safe2

    def test_current_date_is_system_fact(self):
        now = datetime(2026, 7, 26, 21, 15)
        answer = utils.system_fact_answer("Какой сегодня день?", now=now)
        assert answer == "Сегодня воскресенье, 26 июля 2026 года."

    def test_confirmation_repeats_trusted_date(self):
        now = datetime(2026, 7, 26, 21, 15)
        answer = utils.system_fact_answer(
            "Уверен?",
            previous_user="Какая сегодня дата?",
            now=now,
        )
        assert answer == "Сегодня воскресенье, 26 июля 2026 года."

    def test_prompt_contains_trusted_system_date(self, monkeypatch):
        monkeypatch.setattr(
            utils,
            "krasnoyarsk_now",
            lambda: datetime(2026, 7, 26, 21, 15),
        )
        formatted = utils.format_task_for_agent("задача", "")
        assert "SYSTEM DATE AND TIME" in formatted
        assert "26 июля 2026 года" in formatted
