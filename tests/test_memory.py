# -*- coding: utf-8 -*-
"""
Unit tests for memory module.
"""

import json
import pytest
import memory


class TestMemoryIO:
    """Test memory loading and saving."""
    
    def test_load_empty_memory(self, clean_memory):
        """Load empty memory file."""
        data = memory.load_memory()
        assert "entries" in data
        assert data["entries"] == []
    
    def test_load_nonexistent_file(self, temp_dir, monkeypatch):
        """Load when file doesn't exist."""
        nonexistent = f"{temp_dir}/does_not_exist.json"
        monkeypatch.setattr("config.PAMYAT_FILE", nonexistent)
        data = memory.load_memory()
        assert data == {"entries": []}
    
    def test_save_memory(self, clean_memory):
        """Save memory to file."""
        test_data = {
            "entries": [
                {"timestamp": "2026-01-01T10:00:00", "author": "Test", "text": "Hello"}
            ]
        }
        memory.save_memory(test_data)
        
        with open(clean_memory, "r") as f:
            saved = json.load(f)
        
        assert saved == test_data


class TestMemoryAppend:
    """Test appending entries to memory."""
    
    def test_append_single_entry(self, clean_memory):
        """Append one entry to memory."""
        memory.append_to_memory("TestAgent", "Test output")
        
        data = memory.load_memory()
        assert len(data["entries"]) == 1
        assert data["entries"][0]["author"] == "TestAgent"
        assert data["entries"][0]["text"] == "Test output"
    
    def test_append_multiple_entries(self, clean_memory):
        """Append multiple entries."""
        memory.append_to_memory("Agent1", "Output1")
        memory.append_to_memory("Agent2", "Output2")
        memory.append_to_memory("Agent1", "Output3")
        
        data = memory.load_memory()
        assert len(data["entries"]) == 3
        assert data["entries"][0]["author"] == "Agent1"
        assert data["entries"][1]["author"] == "Agent2"
        assert data["entries"][2]["author"] == "Agent1"


class TestMemoryFormatting:
    """Test memory formatting for agent context."""
    
    def test_get_empty_memory_as_text(self, clean_memory):
        """Format empty memory."""
        text = memory.get_memory_as_text()
        assert text == "(shared memory is empty)"
    
    def test_get_memory_as_text(self, clean_memory, sample_memory_data):
        """Format memory with entries."""
        memory.save_memory(sample_memory_data)
        text = memory.get_memory_as_text()
        
        assert "[Исследователь]" in text
        assert "Found 3 options" in text
        assert "[Аналитик]" in text
        assert "Best option" in text

    def test_get_memory_as_text_with_limits(self, clean_memory):
        """Format memory with limits."""
        long_text = "x" * 1500
        memory.save_memory({
            "entries": [
                {"timestamp": "2026-01-01T10:00:00", "author": "А", "text": long_text},
                {"timestamp": "2026-01-01T10:10:00", "author": "B", "text": long_text},
            ]
        })
        text = memory.get_memory_as_text(max_entries=1, max_chars=60)
        assert text.startswith("[B]")
        assert len(text) <= 60
        assert "x" in text


class TestMemorySearch:
    """Test search in shared memory."""

    def test_search_memory_returns_relevant(self, clean_memory):
        memory.append_to_memory("Исследователь", "Найдено ЖК Эко, телефон клиента +79001234567")
        memory.append_to_memory("Аналитик", "Нужна студия на 3 этаже в ЖК Сказочный")
        result = memory.search_memory("Эко")
        assert len(result) >= 1
        assert result[0]["author"] == "Исследователь"
        assert "Эко" in result[0]["text"]

    def test_search_memory_prefers_phrase_match(self, clean_memory):
        memory.append_to_memory("Исследователь", "Иван согласен обсудить условия после показа")
        memory.append_to_memory("Аналитик", "Иван после показа просил прислать варианты")
        result = memory.search_memory("Иван согласен обсудить")
        assert result[0]["author"] == "Исследователь"
        assert "Иван согласен" in result[0]["text"]

    def test_search_memory_fuzzy_tolerates_typos(self, clean_memory):
        memory.append_to_memory("Аналитик", "Иван согласен обсудить детали договора на завтра")
        result = memory.search_memory("иван соглазен обсудит детали договорa")
        assert result
        assert result[0]["author"] == "Аналитик"
        assert result[0]["score"] > 100

    def test_search_memory_prefers_phrase_over_term_only(self, clean_memory):
        memory.append_to_memory("Исследователь", "Иван после показа согласен обсудить планировку.")
        memory.append_to_memory("Аналитик", "Иван после показа был недоволен планировкой.")
        result = memory.search_memory("Иван согласен обсудить планировку")
        assert result
        assert result[0]["author"] == "Исследователь"

    def test_search_memory_normalizes_punctuation(self, clean_memory):
        memory.append_to_memory("Аналитик", "Клиент Иван, готов к показу завтра")
        result = memory.search_memory("Иван,")
        assert len(result) == 1
        assert result[0]["author"] == "Аналитик"

    def test_search_memory_returns_empty_on_empty_query(self, clean_memory):
        memory.append_to_memory("Аналитик", "тест")
        assert memory.search_memory("   ") == []

class TestMemoryStats:
    """Test memory statistics."""
    
    def test_stats_empty(self, clean_memory):
        """Get stats for empty memory."""
        stats = memory.get_memory_stats()
        assert stats["total_entries"] == 0
        assert stats["entries_by_author"] == {}
    
    def test_stats_with_entries(self, clean_memory, sample_memory_data):
        """Get stats with entries."""
        memory.save_memory(sample_memory_data)
        stats = memory.get_memory_stats()
        
        assert stats["total_entries"] == 2
        assert stats["entries_by_author"]["Исследователь"] == 1
        assert stats["entries_by_author"]["Аналитик"] == 1


class TestMemoryClear:
    """Test clearing memory."""
    
    def test_clear_memory(self, clean_memory, sample_memory_data):
        """Clear all memory entries."""
        memory.save_memory(sample_memory_data)
        assert len(memory.load_memory()["entries"]) == 2
        
        memory.clear_memory()
        data = memory.load_memory()
        assert len(data["entries"]) == 0
