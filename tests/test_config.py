# -*- coding: utf-8 -*-
"""
Unit tests for config module.
"""

import pytest
import config


class TestModeValidation:
    """Test MODE configuration."""
    
    def test_valid_mode_offline(self, monkeypatch):
        """MODE=offline is valid."""
        monkeypatch.setenv("MODE", "offline")
        # Config validates on import, so this is tested at module load
        import importlib
        importlib.reload(config)
        assert config.MODE == "offline"
    
    def test_valid_mode_cloud(self, monkeypatch):
        """MODE=cloud is valid."""
        monkeypatch.setenv("MODE", "cloud")
        import importlib
        importlib.reload(config)
        assert config.MODE == "cloud"


class TestAPIKeyValidation:
    """Test API key retrieval and validation."""
    
    def test_get_anthropic_key_valid(self, monkeypatch):
        """Get valid Anthropic API key."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-valid-key-12345")
        key = config.get_api_key("anthropic")
        assert key == "sk-ant-valid-key-12345"
    
    def test_get_anthropic_key_placeholder(self, monkeypatch):
        """Reject placeholder Anthropic API key."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-вставь-сюда-ключ")
        key = config.get_api_key("anthropic")
        assert key is None
    
    def test_get_openai_key_valid(self, monkeypatch):
        """Get valid OpenAI API key."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-valid-openai-key")
        key = config.get_api_key("openai")
        assert key == "sk-valid-openai-key"
    
    def test_get_openai_key_missing(self, monkeypatch):
        """Missing OpenAI API key."""
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        key = config.get_api_key("openai")
        assert key is None
    
    def test_get_local_key(self):
        """Local model always has 'key'."""
        key = config.get_api_key("local")
        assert key == "lm-studio"


class TestProviderAccess:
    """Test provider access checking."""
    
    def test_has_anthropic_access(self, monkeypatch):
        """Check Anthropic access with valid key."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
        assert config.has_provider_access("anthropic") is True
    
    def test_no_anthropic_access(self, monkeypatch):
        """Check Anthropic access without key."""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        assert config.has_provider_access("anthropic") is False
    
    def test_always_local_access(self):
        """Local provider always available."""
        assert config.has_provider_access("local") is True


class TestStartupValidation:
    """Test startup configuration validation."""
    
    def test_offline_mode_valid(self, monkeypatch):
        """Offline mode with LOCAL_BASE_URL is valid."""
        monkeypatch.setenv("MODE", "offline")
        monkeypatch.setenv("LOCAL_BASE_URL", "http://localhost:1234/v1")
        # Re-import to validate
        import importlib
        importlib.reload(config)
        errors = config.validate_startup()
        assert len(errors) == 0
    
    def test_cloud_mode_with_key(self, monkeypatch):
        """Cloud mode with API key is valid."""
        monkeypatch.setenv("MODE", "cloud")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
        import importlib
        importlib.reload(config)
        errors = config.validate_startup()
        assert len(errors) == 0
    
    def test_cloud_mode_no_keys(self, monkeypatch):
        """Cloud mode without API keys is invalid."""
        monkeypatch.setenv("MODE", "cloud")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        import importlib
        importlib.reload(config)
        errors = config.validate_startup()
        assert len(errors) > 0
        assert any("API" in err for err in errors)


class TestConstants:
    """Test configuration constants."""
    
    def test_model_constants_exist(self):
        """Model name constants are defined."""
        assert config.MODEL_CLAUDE_FAST
        assert config.MODEL_CLAUDE_SMART
        assert config.MODEL_GPT
        assert config.MODEL_LOCAL
    
    def test_file_paths_exist(self):
        """File path constants are defined."""
        assert config.PAMYAT_FILE
        assert config.ERRORS_LOG_FILE
    
    def test_retry_config(self):
        """Retry configuration exists."""
        assert config.MAX_RETRIES > 0
        assert config.API_TIMEOUT > 0
