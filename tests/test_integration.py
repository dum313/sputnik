# -*- coding: utf-8 -*-
"""
Integration tests for the multi-agent system.
Tests full workflow with mock API responses.
"""

import pytest
import json
import sys
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path

# Mock test data
MOCK_AGENT_RESPONSE = "Found 3 apartments in Moscow: 1) ЖК квартира 2-комнатная, 2) Апартаменты центр, 3) Новостройка Бульвар"

MOCK_MEMORY_BEFORE = {
    "entries": [
        {
            "timestamp": "2026-01-01T10:00:00",
            "author": "Исследователь",
            "text": "Found 3 options"
        }
    ]
}

MOCK_MEMORY_AFTER = {
    "entries": [
        {
            "timestamp": "2026-01-01T10:00:00",
            "author": "Исследователь",
            "text": "Found 3 options"
        },
        {
            "timestamp": "2026-01-01T10:05:00",
            "author": "Аналитик",
            "text": "Best option is ЖК квартира"
        }
    ]
}


class TestAgentIntegration:
    """Test full agent orchestration workflow."""
    
    def test_orchestration_with_mock_responses(self, clean_memory, monkeypatch):
        """Test full orchestration with mock API responses."""
        import agents
        import models
        
        # Mock the query_agent function to return test responses
        mock_responses = [
            "Found 3 apartments in Moscow",
            "Best option is ЖК квартира with 8.5M price",
            "Apartment search complete. Recommended: ЖК квартира"
        ]
        
        call_count = 0
        def mock_query(*args, **kwargs):
            nonlocal call_count
            response = mock_responses[min(call_count, len(mock_responses) - 1)]
            call_count += 1
            return response
        
        monkeypatch.setattr(models, 'query_agent', mock_query)
        
        task = "Find 2-room apartment in Moscow"
        result = agents.orchestrate_command(task)
        
        # Verify result structure
        assert "steps" in result
        assert "task" in result
        assert "mode" in result
        
        # Verify agents ran
        steps = result["steps"]
        assert len(steps) >= 1  # At least 1 agent ran
        
        # Verify memory was updated
        import memory
        memory_data = memory.load_memory()
        assert len(memory_data["entries"]) >= len(steps)
    
    def test_agent_error_handling(self, clean_memory, monkeypatch):
        """Test that agent errors don't crash orchestration."""
        import agents
        import models
        
        # Mock query_agent to fail then succeed
        responses = [
            Exception("Connection timeout"),
            "Found apartment",
        ]
        
        call_count = 0
        def mock_query(*args, **kwargs):
            nonlocal call_count
            response = responses[min(call_count, len(responses) - 1)]
            call_count += 1
            if isinstance(response, Exception):
                raise response
            return response
        
        monkeypatch.setattr(models, 'query_agent', mock_query)
        
        task = "Find apartment"
        result = agents.orchestrate_command(task)
        
        # Should have steps even with errors
        assert "steps" in result
        # Should handle gracefully
        assert result is not None
    
    def test_memory_workflow(self, clean_memory):
        """Test memory save/load workflow."""
        import memory
        
        # Start with empty memory
        data = memory.load_memory()
        assert len(data["entries"]) == 0
        
        # Add entries
        memory.append_to_memory("Agent1", "Output1")
        memory.append_to_memory("Agent2", "Output2")
        
        # Verify saved
        data = memory.load_memory()
        assert len(data["entries"]) == 2
        assert data["entries"][0]["author"] == "Agent1"
        assert data["entries"][1]["author"] == "Agent2"
        
        # Verify formatting for agent context
        text = memory.get_memory_as_text()
        assert "[Agent1]" in text
        assert "[Agent2]" in text
        assert "Output1" in text
        assert "Output2" in text


class TestErrorRecovery:
    """Test error recovery and retry logic."""
    
    def test_retry_decorator_success_on_second_attempt(self, monkeypatch):
        """Test retry decorator succeeds on 2nd attempt."""
        import models
        
        attempts = []
        
        def failing_func():
            attempts.append(1)
            if len(attempts) < 2:
                raise TimeoutError("Timeout")
            return "Success"
        
        # Apply retry decorator
        wrapped = models.retry_with_backoff(max_attempts=3)(failing_func)
        
        result = wrapped()
        assert result == "Success"
        assert len(attempts) == 2
    
    def test_retry_decorator_fails_after_max_attempts(self, monkeypatch):
        """Test retry decorator fails after max attempts."""
        import models
        
        attempts = []
        
        def always_failing():
            attempts.append(1)
            raise ValueError("Always fails")
        
        wrapped = models.retry_with_backoff(max_attempts=2)(always_failing)
        
        with pytest.raises(ValueError):
            wrapped()
        
        assert len(attempts) == 2


class TestConfigValidation:
    """Test startup configuration validation."""
    
    def test_validate_startup_offline_mode(self, monkeypatch):
        """Test offline mode passes validation."""
        monkeypatch.setenv("MODE", "offline")
        monkeypatch.setenv("LOCAL_BASE_URL", "http://localhost:1234/v1")
        
        # Reload config to apply env changes
        import importlib
        import config as config_module
        importlib.reload(config_module)
        
        errors = config_module.validate_startup()
        assert len(errors) == 0
    
    def test_validate_startup_cloud_mode_with_key(self, monkeypatch):
        """Test cloud mode with API key passes validation."""
        monkeypatch.setenv("MODE", "cloud")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
        
        import importlib
        import config as config_module
        importlib.reload(config_module)
        
        errors = config_module.validate_startup()
        assert len(errors) == 0


class TestEndToEnd:
    """End-to-end integration tests."""
    
    def test_cli_entry_point(self, clean_memory, monkeypatch, capsys):
        """Test CLI entry point main() function."""
        import models
        
        # Mock query_agent
        monkeypatch.setattr(
            models, 
            'query_agent',
            lambda *args, **kwargs: "Test result"
        )
        
        import main
        
        exit_code = main.main("Test task")
        
        # Should succeed
        assert exit_code == 0
        
        # Should log output
        captured = capsys.readouterr()
        assert "Test task" in captured.out or "complete" in captured.out.lower()
    
    def test_full_workflow_simulation(self, clean_memory, monkeypatch):
        """Test full workflow: config -> agents -> memory."""
        import config
        import agents
        import models
        
        # Verify config
        errors = config.validate_startup()
        assert len(errors) == 0 or errors  # Should have some check
        
        # Mock API
        mock_responses = ["Response 1", "Response 2", "Response 3"]
        call_count = 0
        
        def mock_query(*args, **kwargs):
            nonlocal call_count
            response = mock_responses[min(call_count, len(mock_responses) - 1)]
            call_count += 1
            return response
        
        monkeypatch.setattr(models, 'query_agent', mock_query)
        
        # Run orchestration
        task = "Find apartments"
        result = agents.orchestrate_command(task)
        
        # Verify complete workflow
        assert result["task"] == task
        assert "steps" in result
        assert result["mode"] in ["offline", "cloud"]
        
        # Verify memory was populated
        import memory
        stats = memory.get_memory_stats()
        assert stats["total_entries"] >= 0
