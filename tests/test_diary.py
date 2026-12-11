# -*- coding: utf-8 -*-
"""Tests for the audio diary module (whisper и LLM замоканы)."""

import os
import json
from types import SimpleNamespace
from datetime import datetime

import pytest

import config
import db
import diary
import repo_workflow as wf


@pytest.fixture
def diary_env(tmp_path, monkeypatch):
    """Изолированные папки дневника, памяти И SQLite (workflow_runs/steps).

    process_recording() теперь заводит workflow-раны по content-hash —
    без собственной SQLite-базы на тест разные тесты с совпадающим
    содержимым файла (например, b"fake") делили бы один и тот же
    workflow_runs.source_id и влияли друг на друга (см. другие repo_*.py
    тесты за тем же паттерном изоляции)."""
    notes = tmp_path / "notes"
    memory_file = tmp_path / "knowledge" / "личная-память.md"
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(notes))
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(memory_file))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield {"notes": notes, "memory": memory_file, "recordings": recordings}
    db.reset_connection()


class TestDiaryNote:
    def test_creates_daily_note(self, diary_env):
        when = datetime(2026, 7, 16, 9, 30)
        path = diary.save_diary_note("Сегодня показ в ЖК Эко.", "rec.m4a", when)
        assert os.path.basename(path) == "2026-07-16.md"
        content = open(path, encoding="utf-8").read()
        assert "Дневник — 16.07.2026" in content
        assert "09:30" in content
        assert "показ в ЖК Эко" in content

    def test_appends_to_same_day(self, diary_env):
        when = datetime(2026, 7, 16, 9, 0)
        p1 = diary.save_diary_note("Первая запись.", when=when)
        p2 = diary.save_diary_note("Вторая запись.", when=when.replace(hour=18))
        assert p1 == p2
        content = open(p1, encoding="utf-8").read()
        assert "Первая запись" in content and "Вторая запись" in content
        assert content.count("# Дневник") == 1

    def test_run_marker_не_дублирует_заметку_при_повторном_вызове(self, diary_env):
        """Нужно для process_recording(): резюме после крэша между записью
        заметки и коммитом workflow-шага "transcribe" не должно дважды
        дописывать один и тот же текст (АУДИТ-КОДА-2026-08-21.md, REL-02)."""
        when = datetime(2026, 7, 16, 9, 0)
        p1 = diary.save_diary_note("Текст записи.", when=when, run_marker="run-abc")
        p2 = diary.save_diary_note("Текст записи.", when=when, run_marker="run-abc")
        assert p1 == p2
        content = open(p1, encoding="utf-8").read()
        assert content.count("Текст записи.") == 1

    def test_run_marker_разный_не_мешает_дописыванию(self, diary_env):
        when = datetime(2026, 7, 16, 9, 0)
        diary.save_diary_note("А.", when=when, run_marker="run-1")
        diary.save_diary_note("Б.", when=when, run_marker="run-2")
        content = open(
            os.path.join(diary_env["notes"], "2026-07-16.md"), encoding="utf-8"
        ).read()
        assert "А." in content and "Б." in content


class TestPersonalMemory:
    def test_append_and_read(self, diary_env):
        diary.append_to_personal_memory(
            ["Клиент Иван хочет двушку до 6 млн", "Показ в пятницу 15:00"],
            when=datetime(2026, 7, 16),
        )
        text = diary.get_personal_memory()
        assert "Иван" in text
        assert "16.07.2026" in text

    def test_empty_when_no_file(self, diary_env):
        assert diary.get_personal_memory() == ""

    def test_run_marker_не_дублирует_факт_при_повторном_вызове(self, diary_env):
        diary.append_to_personal_memory(["Факт А"], run_marker="run-xyz")
        diary.append_to_personal_memory(["Факт А"], run_marker="run-xyz")
        assert diary.get_personal_memory().count("Факт А") == 1

    def test_run_marker_разный_дописывает_снова(self, diary_env):
        diary.append_to_personal_memory(["Факт А"], run_marker="run-1")
        diary.append_to_personal_memory(["Факт Б"], run_marker="run-2")
        text = diary.get_personal_memory()
        assert "Факт А" in text and "Факт Б" in text

    def test_no_facts_no_file(self, diary_env):
        diary.append_to_personal_memory([])
        assert not os.path.exists(str(diary_env["memory"]))

    def test_truncation(self, diary_env):
        diary.append_to_personal_memory(["факт " + "х" * 100] * 100)
        text = diary.get_personal_memory(max_chars=500)
        assert len(text) < 600
        assert "старые записи скрыты" in text

    def test_search(self, diary_env):
        diary.append_to_personal_memory(
            ["Марина: показ в пятницу в 18:00", "Клиент Иван хочет двушку до 7 млн"],
            when=datetime(2026, 7, 16),
        )
        hits = diary.search_personal_memory("иван")
        assert len(hits) == 1
        assert "Иван" in hits[0]["text"]
        assert hits[0]["line"] > 0
        assert hits[0]["score"] > 0

    def test_search_phrase_is_accurate(self, diary_env):
        diary.append_to_personal_memory(
            [
                "На показе обсуждали ипотеку и первичную планировку",
                "Иван спросил о двушке в ЖК Эко и согласен приехать",
                "Иван хочет посмотреть вторичку поблизости",
            ],
            when=datetime(2026, 7, 16),
        )
        hits = diary.search_personal_memory("Иван хочет посмотреть")
        assert hits and "Иван хочет посмотреть" in hits[0]["text"]
        assert hits[0]["line"] > 0

    def test_search_fuzzy_typos(self, diary_env):
        diary.append_to_personal_memory(
            [
                "Иван согласен обсудить детали по ипотеке",
                "Встреча перенесена на пятницу",
            ],
            when=datetime(2026, 7, 16),
        )
        hits = diary.search_personal_memory("иван соглазен обсудит детали ипотеки")
        assert hits
        assert "Иван согласен обсудить детали по ипотеке" in hits[0]["text"]
        assert hits[0]["score"] > 100

    def test_search_limits_and_context(self, diary_env):
        diary.append_to_personal_memory(["факт " + "а" * 200] * 3)
        hits = diary.search_personal_memory("факт", max_results=1, max_chars=5, context_chars=10)
        assert len(hits) == 1
        assert hits[0]["text"].endswith("…")
        assert hits[0]["context"]

    def test_clear_personal_memory(self, diary_env):
        diary.append_to_personal_memory(["Клиент Иван"])
        assert "Иван" in diary.get_personal_memory()
        diary.clear_personal_memory()
        assert diary.get_personal_memory() == ""


class TestExtractMemory:
    def test_parses_facts(self, diary_env, monkeypatch):
        import models
        monkeypatch.setattr(
            models, "query_agent",
            lambda **kw: "- Клиент Анна: бронь в Сказочном\n- Позвонить застройщику",
        )
        facts = diary.extract_memory("текст записи")
        assert facts == ["Клиент Анна: бронь в Сказочном", "Позвонить застройщику"]

    def test_nothing_important(self, diary_env, monkeypatch):
        import models
        monkeypatch.setattr(models, "query_agent", lambda **kw: "НЕТ ВАЖНОГО")
        assert diary.extract_memory("бла-бла") == []

    def test_llm_error_propagates_instead_of_looking_like_no_facts(self, diary_env, monkeypatch):
        """АУДИТ-КОДА-2026-08-23.md, DIA-01: раньше сбой ВЫЗОВА модели
        (не "фактов нет", а сама отправка запроса упала) тихо превращался в
        []  — неотличимо от честной пустой записи, и process_recording()'s
        retry/HELD-механизм никогда не срабатывал. Теперь исключение должно
        дойти до вызывающего, а не проглатываться здесь."""
        import models
        def boom(**kw):
            raise ConnectionError("нет сервера")
        monkeypatch.setattr(models, "query_agent", boom)
        with pytest.raises(ConnectionError):
            diary.extract_memory("текст")


class TestWhisperCache:
    def test_whisper_model_cached_true_for_repository_cache(self, tmp_path, monkeypatch):
        cache_root = tmp_path / "cache" / "hub"
        snapshot = cache_root / "models--Systran--faster-whisper-small" / "snapshots" / "rev"
        snapshot.mkdir(parents=True)
        (snapshot / "config.json").write_text("{}", encoding="utf-8")

        monkeypatch.setenv("HF_HUB_CACHE", str(cache_root))

        assert diary.whisper_model_cached("small") is True

    def test_whisper_model_cached_false_when_only_lockfile(self, tmp_path, monkeypatch):
        cache_root = tmp_path / "cache" / "hub"
        snapshot = cache_root / "models--Systran--faster-whisper-small" / "snapshots" / "rev"
        snapshot.mkdir(parents=True)
        (snapshot / "download.lock").write_text("lock", encoding="utf-8")

        monkeypatch.setenv("HF_HUB_CACHE", str(cache_root))

        assert diary.whisper_model_cached("small") is False

    def test_whisper_model_cached_local_path(self, tmp_path):
        local = tmp_path / "local-whisper"
        local.mkdir()
        assert diary.whisper_model_cached(str(local)) is True

    def test_whisper_cache_env_uses_project_cache_root(self, tmp_path, monkeypatch):
        cache_root = tmp_path / "custom-hf-cache"
        monkeypatch.setattr(diary.config, "WHISPER_CACHE_DIR", str(cache_root))
        env = diary._whisper_cache_env()
        assert env["HF_HUB_CACHE"] == str(cache_root / "hub")
        assert env["HF_HUB_HOME"] == str(cache_root)
        assert env["HF_HOME"] == str(cache_root)
        assert env["TRANSFORMERS_CACHE"] == str(cache_root / "hub")
        assert env["HF_HUB_DISABLE_TELEMETRY"] == "1"

    def test_whisper_cache_env_overrides_external_vars(self, tmp_path, monkeypatch):
        cache_root = tmp_path / "inner-cache"
        monkeypatch.setenv("HF_HUB_CACHE", "/tmp/extern")
        monkeypatch.setenv("HF_HUB_HOME", "/tmp/extern")
        monkeypatch.setenv("HF_HOME", "/tmp/extern")
        monkeypatch.setattr(diary.config, "WHISPER_CACHE_DIR", str(cache_root))

        env = diary._whisper_cache_env()
        assert env["HF_HUB_CACHE"] == str(cache_root / "hub")
        assert env["HF_HUB_HOME"] == str(cache_root)
        assert env["HF_HOME"] == str(cache_root)

    def test_sidecar_uses_whisper_cache_env(self, tmp_path, monkeypatch):
        cache_root = tmp_path / "custom-voice-cache"
        monkeypatch.setattr(diary.config, "WHISPER_CACHE_DIR", str(cache_root))
        captured = {}
        worker = tmp_path / "audio.wav"
        worker.write_bytes(b"\x00")

        def fake_run(cmd, env=None, **kwargs):
            captured["env"] = env
            return SimpleNamespace(
                returncode=0,
                stdout='{"text":"готово"}',
                stderr="",
            )

        monkeypatch.setattr(diary.subprocess, "run", fake_run)
        text = diary._transcribe_sidecar(str(worker))
        assert text == "готово"
        assert captured["env"] is not None
        assert captured["env"]["HF_HUB_CACHE"] == str(cache_root / "hub")
        assert captured["env"]["HF_HUB_DISABLE_TELEMETRY"] == "1"


class TestProcessRecordings:
    @pytest.fixture(autouse=True)
    def _no_real_model_calls(self, monkeypatch):
        """process_recording() зовёт knowledge_graph.learn_from_text() и
        (через extract_tasks) models.query_agent() напрямую — оба пути
        обёрнуты в try/except, так что при недоступности модели просто тихо
        ничего не находят. Но если на localhost:1234 в этот момент реально
        висит LM Studio (соединение принято, ответа нет), запрос без
        таймаута зависает навсегда, а try/except от зависания не спасает.
        conftest.py разрешает localhost намеренно (локальные тестовые
        серверы — это ок), но не защищает от вот такого реального зависшего
        локального сервиса. Мокаем в одной точке (models.query_agent),
        а не в каждом вызывающем месте по отдельности."""
        import models
        monkeypatch.setattr(models, "query_agent", lambda **kw: "[]")

    def _setup_mocks(self, monkeypatch):
        monkeypatch.setattr(diary, "transcribe", lambda p: "Расшифровка записи.")
        monkeypatch.setattr(diary, "extract_memory", lambda t: ["Важный факт"])

    def test_processes_new_files_once(self, diary_env, monkeypatch):
        self._setup_mocks(monkeypatch)
        rec = diary_env["recordings"]
        (rec / "note1.m4a").write_bytes(b"fake")
        (rec / "note2.webm").write_bytes(b"fake-2")
        (rec / "readme.txt").write_text("skip")

        results = diary.process_new_recordings(str(rec))
        assert len(results) == 2

        # Повторный запуск — ничего нового
        results2 = diary.process_new_recordings(str(rec))
        assert results2 == []

        # Память пополнилась
        assert "Важный факт" in diary.get_personal_memory()

    def test_error_in_one_file_does_not_stop(self, diary_env, monkeypatch):
        calls = []
        def flaky(path):
            calls.append(path)
            if "bad" in path:
                raise RuntimeError("битый файл")
            return "ок"
        monkeypatch.setattr(diary, "transcribe", flaky)
        monkeypatch.setattr(diary, "extract_memory", lambda t: [])

        rec = diary_env["recordings"]
        (rec / "bad.m4a").write_bytes(b"x")
        (rec / "good.m4a").write_bytes(b"x")

        results = diary.process_new_recordings(str(rec))
        assert len(results) == 1
        assert results[0]["file"] == "good.m4a"

    def test_silent_file_is_checked_only_once(self, diary_env, monkeypatch):
        calls = []

        def silent(path):
            calls.append(path)
            return ""

        monkeypatch.setattr(diary, "transcribe", silent)
        rec = diary_env["recordings"]
        (rec / "silent.webm").write_bytes(b"silent-video")

        assert diary.process_new_recordings(str(rec)) == []
        assert diary.process_new_recordings(str(rec)) == []
        assert len(calls) == 1

        index = json.loads(
            (diary_env["memory"].parent / "diary-index.json").read_text(encoding="utf-8")
        )
        assert "silent.webm" in index["empty"]
        assert "silent.webm" in index["processed"]
        assert index["hashes"]

    def test_missing_dir(self, diary_env):
        assert diary.process_new_recordings("/nope/nowhere") == []

    def test_process_recording_skips_too_large_file(self, diary_env, monkeypatch):
        monkeypatch.setattr(config, "DIARY_MAX_FILE_BYTES", 5)
        rec = diary_env["recordings"] / "big.m4a"
        rec.write_bytes(b"123456")  # 6 bytes > лимит 5 байт

        result = diary.process_recording(str(rec))

        assert result["skipped"] is True
        assert result["skip_reason"] == "file_too_large"
        assert "лимит" in result["skip_message"]

    def test_process_recording_не_повторяет_whisper_если_transcribe_уже_done(
        self, diary_env, monkeypatch
    ):
        """АУДИТ REL-02: раньше провал шага memory/graph/tasks терял факт
        молча и навсегда (пометка "обработано" ставилась ДО извлечения).
        Теперь run коммитится только когда ВСЕ шаги done, а повтор не
        гоняет Whisper заново — дорогая часть (транскрипция) уже в
        output_ref шага "transcribe"."""
        calls = []

        def counting_transcribe(path):
            calls.append(path)
            return "Расшифровка записи."

        monkeypatch.setattr(diary, "transcribe", counting_transcribe)

        memory_calls = {"n": 0}

        def flaky_memory(text):
            memory_calls["n"] += 1
            if memory_calls["n"] == 1:
                raise RuntimeError("модель недоступна")
            return ["Важный факт"]

        monkeypatch.setattr(diary, "extract_memory", flaky_memory)

        rec = diary_env["recordings"] / "rec.m4a"
        rec.write_bytes(b"once-transcribed-content")

        first = diary.process_recording(str(rec))
        assert first.get("skipped") is not True
        assert len(calls) == 1

        second = diary.process_recording(str(rec))
        assert len(calls) == 1  # Whisper НЕ вызывался повторно
        assert second["facts"] == ["Важный факт"]
        assert "Важный факт" in diary.get_personal_memory()

        run = wf.find_run("diary", diary._file_hash(str(rec)))
        assert run["state"] == "COMMITTED"

    def test_повторный_вызов_после_commit_не_добавляет_вторую_задачу(
        self, diary_env, monkeypatch
    ):
        monkeypatch.setattr(diary, "transcribe", lambda p: "Нужно позвонить клиенту.")
        monkeypatch.setattr(diary, "extract_memory", lambda t: [])
        monkeypatch.setattr(
            diary, "extract_tasks", lambda t: [{"text": "Позвонить клиенту", "due": ""}]
        )

        rec = diary_env["recordings"] / "rec-tasks.m4a"
        rec.write_bytes(b"tasks-once-content")

        first = diary.process_recording(str(rec))
        assert len(first["tasks"]) == 1

        second = diary.process_recording(str(rec))
        assert second.get("skipped") is True
        assert second["skip_reason"] == "duplicate_content"

        import tasks_planner
        assert len(tasks_planner.list_tasks(include_done=True)) == 1

    def test_recorded_pledge_and_forced_reprocessing_share_one_task(self, diary_env, monkeypatch):
        import diary_pledges
        import knowledge_graph
        import repo_tasks

        text = "Я пришлю макет, а мастер пришлёт чертёж завтра."
        monkeypatch.setattr(diary, "transcribe", lambda path: text)
        monkeypatch.setattr(diary, "extract_memory", lambda _: [])
        monkeypatch.setattr(knowledge_graph, "learn_from_text", lambda *args, **kwargs: 0)
        monkeypatch.setattr(diary, "extract_tasks", lambda _: pytest.fail("Повторная обработка обещаний моделью"))
        rec = diary_env["recordings"] / "заметка.m4a"
        rec.write_bytes(b"sample recording for pledge tracking")
        assert not diary.process_recording(str(rec))["tasks"]
        mine = next(c for c in diary_pledges.list_page()["items"] if c["group"] == "mine")
        planned = diary_pledges.change_tracking(mine["note"], mine["anchor"], "plan", 0)
        assert not diary.process_recording(str(rec), force=True)["tasks"]
        current = diary_pledges.list_page()["items"]
        assert len(current) == 2
        mine_again = next(c for c in current if c["group"] == "mine")
        assert mine_again["task_id"] == planned["task_id"] and len(repo_tasks.list_tasks()) == 1
        # Непохожие по происхождению записи с одинаковой фразой остаются отдельными.
        rec.write_bytes(b"different fictional recording")
        assert not diary.process_recording(str(rec))["tasks"]
        assert len(diary_pledges.list_page()["items"]) == 4
        assert diary_pledges.without_pledges(
            "Я передам чертёж. Нужно заказать бумагу.", "заметка.m4a"
        ) == "Нужно заказать бумагу."

    def test_упавший_шаг_graph_не_блокирует_commit_после_повтора(
        self, diary_env, monkeypatch
    ):
        monkeypatch.setattr(diary, "transcribe", lambda p: "Текст записи.")
        monkeypatch.setattr(diary, "extract_memory", lambda t: [])

        import knowledge_graph
        graph_calls = {"n": 0}

        def flaky_graph(text, source=""):
            graph_calls["n"] += 1
            if graph_calls["n"] == 1:
                raise RuntimeError("граф недоступен")
            return 2

        monkeypatch.setattr(knowledge_graph, "learn_from_text", flaky_graph)

        rec = diary_env["recordings"] / "rec-graph.m4a"
        rec.write_bytes(b"graph-retry-content")

        first = diary.process_recording(str(rec))
        assert first.get("skipped") is not True
        assert first["graph_links"] == 0

        second = diary.process_recording(str(rec))
        assert second["graph_links"] == 2

        run = wf.find_run("diary", diary._file_hash(str(rec)))
        assert run["state"] == "COMMITTED"

    def test_run_переходит_в_held_после_превышения_попыток_шага(
        self, diary_env, monkeypatch
    ):
        transcribe_calls = []

        def counting_transcribe(path):
            transcribe_calls.append(path)
            return "Текст записи."

        monkeypatch.setattr(diary, "transcribe", counting_transcribe)
        monkeypatch.setattr(
            diary, "extract_memory",
            lambda t: (_ for _ in ()).throw(RuntimeError("постоянная ошибка модели")),
        )

        rec = diary_env["recordings"] / "rec-held.m4a"
        rec.write_bytes(b"held-content")

        for _ in range(diary.DIARY_MAX_STEP_ATTEMPTS):
            result = diary.process_recording(str(rec))
            assert result.get("skipped") is not True

        run = wf.find_run("diary", diary._file_hash(str(rec)))
        assert run["state"] == "HELD"

        calls_before = len(transcribe_calls)
        held_result = diary.process_recording(str(rec))
        assert held_result["skipped"] is True
        assert held_result["skip_reason"] == "workflow_held"
        assert len(transcribe_calls) == calls_before  # Whisper не вызывался снова

    def test_llm_outage_переходит_в_held_а_не_коммитится_с_нулём_фактов(
        self, diary_env, monkeypatch
    ):
        """АУДИТ-КОДА-2026-08-23.md, DIA-01: сбой на уровне САМОГО вызова
        models.query_agent (не extract_memory целиком, как в тесте выше —
        там подменена вся функция и её внутренний try/except не участвует)
        раньше проглатывался внутри extract_memory/extract_tasks и
        knowledge_graph.extract_triples, и run COMMIT'ился с нулём
        фактов/триплетов/задач — неотличимо от честной пустой записи.
        Теперь исключение должно пройти сквозь настоящие тела этих функций
        и довести run до HELD, как и любой другой сбой шага."""
        import models

        monkeypatch.setattr(diary, "transcribe", lambda path: "Текст записи.")

        def boom(**kw):
            raise ConnectionError("модель недоступна")

        monkeypatch.setattr(models, "query_agent", boom)

        rec = diary_env["recordings"] / "rec-llm-outage.m4a"
        rec.write_bytes(b"llm-outage-content")

        for _ in range(diary.DIARY_MAX_STEP_ATTEMPTS):
            result = diary.process_recording(str(rec))
            assert result.get("skipped") is not True

        run = wf.find_run("diary", diary._file_hash(str(rec)))
        assert run["state"] == "HELD", (
            "LLM-сбой должен доводить run до HELD, а не тихо COMMIT'иться "
            f"с нулём фактов (реальное состояние: {run['state']!r})"
        )

    def test_whisper_cache_status_and_clear(self, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "WHISPER_CACHE_DIR", str(tmp_path / "cache"))
        cache_root = tmp_path / "cache" / "hub"
        (cache_root / "a.txt").parent.mkdir(parents=True, exist_ok=True)
        (cache_root / "a.txt").write_bytes(b"1")

        status = diary.whisper_cache_status()
        assert status["exists"] is True
        assert status["exists_hub"] is True
        assert status["files"] == 1
        assert status["size_bytes"] == 1

        cleared = diary.clear_whisper_cache(dry_run=True)
        assert cleared["dry_run"] is True
        assert cleared["removed_files"] == 1
        assert cleared["removed_bytes"] == 1

        cleared = diary.clear_whisper_cache()
        assert cleared["dry_run"] is False
        assert cleared["removed_files"] == 1
        assert cleared["removed_bytes"] == 1
