# -*- coding: utf-8 -*-
"""Tests for knowledge graph (LLM замокан)."""

import pytest
from concurrent.futures import ThreadPoolExecutor

import config
import knowledge_graph as kg


@pytest.fixture(autouse=True)
def graph_env(tmp_path, monkeypatch):
    """Граф в изолированной папке."""
    monkeypatch.setattr(
        config, "PERSONAL_MEMORY_FILE", str(tmp_path / "k" / "память.md")
    )


class TestAddTriples:
    def test_adds_nodes_and_edges(self):
        added = kg.add_triples([
            ("Иван Петров", "хочет", "двушка до 6 млн"),
            ("Иван Петров", "телефон", "+79001234567"),
        ])
        assert added == 2
        s = kg.stats()
        assert s["nodes"] == 3 and s["edges"] == 2

    def test_deduplicates_edges(self):
        kg.add_triples([("Иван", "хочет", "двушку")])
        added = kg.add_triples([("Иван", "хочет", "двушку")])
        assert added == 0
        assert kg.stats()["edges"] == 1

    def test_merges_nodes_by_case_and_inflection(self):
        kg.add_triples([("ЖК Эко", "цена", "6 млн")])
        kg.add_triples([("жк эко", "застройщик", "СМ.СИТИ")])
        # «ЖК Эко» и «жк эко» — один узел
        assert kg.stats()["nodes"] == 3

    def test_skips_empty(self):
        assert kg.add_triples([("", "хочет", "х"), ("а", "", "б")]) == 0

    def test_parallel_additions_do_not_overwrite_each_other(self):
        def add(number):
            return kg.add_triples([
                (f"Клиент {number}", "хочет", f"Объект {number}")
            ])

        with ThreadPoolExecutor(max_workers=8) as pool:
            assert sum(pool.map(add, range(20))) == 20
        assert kg.stats()["edges"] == 20


class TestQuery:
    def test_finds_relevant_subgraph(self):
        kg.add_triples([
            ("Иван Петров", "хочет", "двушка до 6 млн"),
            ("Иван Петров", "показ", "ЖК Эко"),
            ("Анна", "хочет", "студия"),
        ])
        result = kg.query("напиши Ивану про показ")
        assert "Иван Петров" in result
        assert "ЖК Эко" in result
        assert "Анна" not in result

    def test_inflected_query(self):
        kg.add_triples([("ЖК Сказочный", "комиссия", "5%")])
        result = kg.query("что по Сказочному?")
        assert "5%" in result

    def test_empty_graph(self):
        assert kg.query("Иван") == ""

    def test_no_match(self):
        kg.add_triples([("Иван", "хочет", "двушку")])
        assert kg.query("совершенно другое") == ""


class TestExtractTriples:
    def test_parses_json_answer(self, monkeypatch):
        import models
        monkeypatch.setattr(
            models, "query_agent",
            lambda **kw: 'Вот факты: [["Иван", "хочет", "двушку"], ["Иван", "бюджет", "6 млн"]]',
        )
        triples = kg.extract_triples("текст")
        assert len(triples) == 2
        assert triples[0] == ("Иван", "хочет", "двушку")

    def test_bad_json(self, monkeypatch):
        import models
        monkeypatch.setattr(models, "query_agent", lambda **kw: "не json")
        with pytest.raises(ValueError, match="JSON-массив"):
            kg.extract_triples("текст")

    def test_llm_failure_propagates_instead_of_looking_like_no_triples(self, monkeypatch):
        """АУДИТ-КОДА-2026-08-23.md, DIA-01: сбой вызова модели должен
        доходить до diary.py's process_recording() try/except →
        _fail_diary_step() → retry/HELD, а не тихо становиться []."""
        import models
        def boom(**kw):
            raise ConnectionError("нет сервера")
        monkeypatch.setattr(models, "query_agent", boom)
        with pytest.raises(ConnectionError):
            kg.extract_triples("текст")

    def test_learn_from_text(self, monkeypatch):
        import models
        monkeypatch.setattr(
            models, "query_agent", lambda **kw: '[["А", "связь", "Б"]]'
        )
        assert kg.learn_from_text("текст", source="тест") == 1
        graph = kg.load_graph()
        assert graph["edges"][0]["source"] == "тест"


class TestGrowthTrend:
    """record_daily_snapshot()/growth_trend() — Командный центр, Phase 3
    "Knowledge growth timeline"."""

    def test_снимок_записывает_текущий_размер(self):
        import datetime as dt
        kg.add_triples([("А", "связь", "Б")])
        entry = kg.record_daily_snapshot(now=dt.datetime(2026, 8, 24))
        assert entry == {"date": "2026-08-24", "nodes": 2, "edges": 1}

    def test_повторный_снимок_в_тот_же_день_обновляет_а_не_дублирует(self):
        import datetime as dt
        today = dt.datetime(2026, 8, 24)
        kg.add_triples([("А", "связь", "Б")])
        kg.record_daily_snapshot(now=today)
        kg.add_triples([("А", "связь2", "В")])
        kg.record_daily_snapshot(now=today)
        trend = kg.growth_trend(days=30)
        assert len(trend["days"]) == 1
        assert trend["days"][0]["edges"] == 2

    def test_разные_дни_накапливаются_по_возрастанию(self):
        import datetime as dt
        kg.record_daily_snapshot(now=dt.datetime(2026, 8, 22))
        kg.add_triples([("А", "связь", "Б")])
        kg.record_daily_snapshot(now=dt.datetime(2026, 8, 23))
        kg.add_triples([("В", "связь", "Г")])
        kg.record_daily_snapshot(now=dt.datetime(2026, 8, 24))
        trend = kg.growth_trend(days=30)
        assert [p["date"] for p in trend["days"]] == ["2026-08-22", "2026-08-23", "2026-08-24"]
        assert trend["days"][-1]["edges"] == 2

    def test_без_снимков_пустой_список(self):
        assert kg.growth_trend(days=30) == {"days": []}

    def test_days_меньше_единицы_вызывает_ошибку(self):
        with pytest.raises(ValueError):
            kg.growth_trend(days=0)
