# -*- coding: utf-8 -*-
"""Tests for client conversations (Whisper и LLM замоканы)."""

import os
import json
import pytest
from concurrent.futures import ThreadPoolExecutor

import config
import conversations as cv
import db
import repo_workflow as wf


@pytest.fixture(autouse=True)
def conv_env(tmp_path, monkeypatch):
    monkeypatch.setattr(cv, "CONVERSATIONS_DIR", str(tmp_path / "разговоры"))
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(tmp_path / "k" / "память.md"))
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield tmp_path
    db.reset_connection()


ANALYSIS = {
    "клиент": "Иван Петров",
    "суть": "Обсудили двушку в Эко",
    "договорённости": ["Показ в субботу 12:00", "Бюджет до 6,5 млн"],
    "следующий_шаг": "Отправить подборку",
    "срок": "завтра",
}


class TestProcessConversation:
    def _mock_llm(self, monkeypatch, answer=None):
        import models
        monkeypatch.setattr(models, "query_agent",
                            lambda **kw: json.dumps(answer or ANALYSIS, ensure_ascii=False))

    def test_text_file_full_cycle(self, conv_env, monkeypatch):
        self._mock_llm(monkeypatch)
        cv.ensure_dirs()
        src = os.path.join(cv.CONVERSATIONS_DIR, "иван.txt")
        with open(src, "w", encoding="utf-8") as f:
            f.write("Клиент: хочу двушку в Эко до 6.5 млн...")

        results = cv.process_new_conversations()
        assert len(results) == 1 and results[0]["ok"]
        r = results[0]
        assert r["client"] == "Иван Петров"
        assert len(r["agreements"]) == 2
        # расшифровка сохранена
        content = open(r["note"], encoding="utf-8").read()
        assert "Иван Петров" in content and "Показ в субботу" in content
        # задача создана
        import tasks_planner
        tasks = tasks_planner.list_tasks()
        assert any("Отправить подборку" in t["text"] for t in tasks)
        # память пополнена
        import diary
        assert "Иван Петров" in diary.get_personal_memory()
        # граф пополнен
        import knowledge_graph
        assert "Иван Петров" in knowledge_graph.query("Иван")

    def test_process_conversation_принимает_сырой_путь_напрямую(self, conv_env, monkeypatch):
        """screenshots.py вызывает conversations.process_conversation()
        напрямую на файле, которого process_new_conversations() ещё не
        видела (свой собственный индекс/дедуп) — process_conversation()
        обязана сама переименовать файл под identity, а не требовать,
        чтобы это уже было сделано заранее."""
        self._mock_llm(monkeypatch)
        cv.ensure_dirs()
        raw_path = os.path.join(cv.CONVERSATIONS_DIR, "скрин-xyz.txt")
        with open(raw_path, "w", encoding="utf-8") as f:
            f.write("[Переписка со скриншота xyz.png]\n\nтекст переписки")

        result = cv.process_conversation(raw_path)
        assert result["ok"] is True
        assert result["client"] == "Иван Петров"
        assert not os.path.exists(raw_path)  # переименован, не оставлен как есть
        renamed = [n for n in os.listdir(cv.CONVERSATIONS_DIR) if n.endswith("__скрин-xyz.txt")]
        assert len(renamed) == 1

    def test_no_double_processing(self, conv_env, monkeypatch):
        self._mock_llm(monkeypatch)
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "a.txt"), "w", encoding="utf-8") as f:
            f.write("текст")
        assert len(cv.process_new_conversations()) == 1
        assert cv.process_new_conversations() == []

    def test_невалидный_json_не_считается_успехом_но_расшифровка_сохранена(self, conv_env, monkeypatch):
        """АУДИТ REL-03: раньше analyze() на мусор от модели возвращал {},
        а process_conversation() всё равно писал "ok": True с фейковыми
        дефолтами ("неизвестен" и т.д.) — то есть провал анализа выглядел
        как обычный успех, и в граф/память/задачи улетали пустышки. Теперь
        classification=INVALID_JSON, note не пишется (нечего осмысленно
        писать), а сама расшифровка не теряется — она уже в
        workflow_steps.output_ref шага "read" (SQLite) и в исходном файле,
        который process_conversation() переименовал, но не тронул."""
        import models
        monkeypatch.setattr(models, "query_agent", lambda **kw: "не json")
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "b.txt"), "w", encoding="utf-8") as f:
            f.write("какой-то разговор")
        results = cv.process_new_conversations()
        assert results[0]["ok"] is False
        assert results[0]["pending"] is True
        assert results[0]["classification"] == "INVALID_JSON"
        assert results[0]["client"] is None
        assert results[0]["note"] is None

        # Исходный файл не потерян — просто переименован под identity.
        renamed = [n for n in os.listdir(cv.CONVERSATIONS_DIR) if n.endswith("__b.txt")]
        assert len(renamed) == 1
        content = open(os.path.join(cv.CONVERSATIONS_DIR, renamed[0]), encoding="utf-8").read()
        assert "какой-то разговор" in content

        # Расшифровка также надёжно лежит в SQLite (шаг "read" уже DONE).
        # АУДИТ-КОДА-2026-08-23.md, DIA-02: run ключуется по content_hash
        # переименованного файла, а не по uuid из его имени.
        run = wf.find_run("conversation", cv._content_hash(
            os.path.join(cv.CONVERSATIONS_DIR, renamed[0])))
        assert run["state"] not in ("COMMITTED",)
        read_step = wf.get_step(run["id"], "read")
        assert read_step["state"] == "DONE"
        assert "какой-то разговор" in read_step["output_ref"]

        # Ни граф, ни задача не пополнились фейковыми дефолтами.
        import knowledge_graph
        assert knowledge_graph.query("неизвестен") == ""
        import tasks_planner
        assert tasks_planner.list_tasks() == []

    def test_partial_json_без_реального_содержимого_коммитится_как_partial(self, conv_env, monkeypatch):
        """Валидный JSON, но модель честно не нашла ничего конкретного —
        клиент "неизвестен", без договорённостей/следующего шага/сути.
        Это не мусор (INVALID_JSON), а осмысленный, просто пустой ответ —
        PARTIAL, и run всё равно коммитится (не блокирует ретраями то, что
        никогда не станет лучше)."""
        self._mock_llm(monkeypatch, answer={
            "клиент": "неизвестен", "суть": "", "договорённости": [],
            "следующий_шаг": "", "срок": "",
        })
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "c.txt"), "w", encoding="utf-8") as f:
            f.write("невнятный текст")
        results = cv.process_new_conversations()
        assert results[0]["ok"] is True
        assert results[0]["classification"] == "PARTIAL"
        assert results[0]["client"] == "неизвестен"
        assert os.path.exists(results[0]["note"])

        renamed = [n for n in os.listdir(cv.CONVERSATIONS_DIR) if n.endswith("__c.txt")]
        run = wf.find_run("conversation", cv._content_hash(
            os.path.join(cv.CONVERSATIONS_DIR, renamed[0])))
        assert run["state"] == "COMMITTED"

    def test_постоянный_сбой_анализа_переводит_run_в_held_после_лимита_попыток(
        self, conv_env, monkeypatch
    ):
        import models
        monkeypatch.setattr(
            models, "query_agent",
            lambda **kw: (_ for _ in ()).throw(RuntimeError("модель недоступна")),
        )
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "d.txt"), "w", encoding="utf-8") as f:
            f.write("текст разговора")

        for _ in range(cv.CONVERSATION_MAX_STEP_ATTEMPTS):
            cv.process_new_conversations()

        renamed = [n for n in os.listdir(cv.CONVERSATIONS_DIR) if n.endswith("__d.txt")]
        run = wf.find_run("conversation", cv._content_hash(
            os.path.join(cv.CONVERSATIONS_DIR, renamed[0])))
        assert run["state"] == "HELD"

        # Дальше не повторяется автоматически.
        held_results = cv.process_new_conversations()
        assert held_results == []

    def test_одноимённый_но_разный_по_содержимому_файл_не_теряется(self, conv_env, monkeypatch):
        """Баг REL-03: файл удалили и заменили новым под тем же именем —
        раньше идентичность была именем файла, и такой файл считался уже
        обработанным навсегда."""
        self._mock_llm(monkeypatch)
        cv.ensure_dirs()
        path = os.path.join(cv.CONVERSATIONS_DIR, "e.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("первый разговор")
        first = cv.process_new_conversations()
        assert len(first) == 1 and first[0]["ok"]

        # Файл с тем же именем "e.txt" снова появляется (например, скачан
        # заново) — это ДРУГОЕ событие, не дубликат первого.
        with open(path, "w", encoding="utf-8") as f:
            f.write("второй разговор, другое содержимое")
        second = cv.process_new_conversations()
        assert len(second) == 1 and second[0]["ok"]

    def test_одинаковое_содержимое_под_разными_именами_не_дублирует_обработку(
        self, conv_env, monkeypatch
    ):
        """АУДИТ-КОДА-2026-08-23.md, DIA-02: раньше identity run'а была
        случайным uuid на КАЖДОЕ новое имя файла — байт-в-байт один и тот же
        разговор, случайно сохранённый/выгруженный под двумя разными
        именами, обрабатывался дважды: два LLM-вызова, две заметки, две
        одинаковые задачи в план дня. Теперь run ключуется по содержимому —
        второй файл должен найти уже COMMITTED run первого и не порождать
        повторных побочных эффектов, хотя оба файла остаются на диске под
        своими именами (защита от перезаписи не нарушена)."""
        llm_calls = []
        import models

        def counting_llm(**kw):
            llm_calls.append(1)
            return json.dumps(ANALYSIS, ensure_ascii=False)

        monkeypatch.setattr(models, "query_agent", counting_llm)
        cv.ensure_dirs()
        content = "Клиент: хочу двушку в Эко до 6.5 млн, звоните завтра."
        with open(os.path.join(cv.CONVERSATIONS_DIR, "экспорт-1.txt"), "w", encoding="utf-8") as f:
            f.write(content)
        with open(os.path.join(cv.CONVERSATIONS_DIR, "экспорт-2-копия.txt"), "w", encoding="utf-8") as f:
            f.write(content)  # байт-в-байт то же содержимое, другое имя

        results = cv.process_new_conversations()

        assert len(llm_calls) == 1, f"LLM вызван {len(llm_calls)} раз вместо 1 — дубликат обработки"
        real = [r for r in results if not r.get("skipped")]
        skipped = [r for r in results if r.get("skipped")]
        assert len(real) == 1, f"ожидался один реально обработанный результат: {results}"
        assert len(skipped) == 1 and skipped[0]["skip_reason"] == "already_committed"

        import tasks_planner
        matching_tasks = [t for t in tasks_planner.list_tasks() if "Отправить подборку" in t["text"]]
        assert len(matching_tasks) == 1, f"задача создана {len(matching_tasks)} раз вместо 1"

        # Оба файла на диске сохранены под своими именами (не потеряны,
        # не перезаписаны друг другом) — защита от перезаписи не нарушена.
        renamed = [n for n in os.listdir(cv.CONVERSATIONS_DIR) if "__экспорт-" in n]
        assert len(renamed) == 2

    def test_uuid_переименование_защищает_от_перезаписи_расшифровки(self, conv_env, monkeypatch):
        """Два файла с одинаковым stem, но разными расширениями раньше
        писали в ОДИН и тот же note-путь (stem.md), затирая друг друга."""
        self._mock_llm(monkeypatch, answer={
            "клиент": "А", "суть": "", "договорённости": [], "следующий_шаг": "", "срок": "",
        })
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "звонок.txt"), "w", encoding="utf-8") as f:
            f.write("текст один")

        import diary
        monkeypatch.setattr(diary, "transcribe", lambda p: "текст два")
        with open(os.path.join(cv.CONVERSATIONS_DIR, "звонок.m4a"), "wb") as f:
            f.write(b"fake-audio-bytes")

        results = cv.process_new_conversations()
        assert len(results) == 2
        notes = {r["note"] for r in results if r.get("note")}
        assert len(notes) == 2  # два РАЗНЫХ файла заметок, ни один не затёрт
        for note_path in notes:
            assert os.path.exists(note_path)

    def test_audio_goes_through_transcribe(self, conv_env, monkeypatch):
        self._mock_llm(monkeypatch)
        import diary
        monkeypatch.setattr(diary, "transcribe", lambda p: "расшифровка звонка")
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "звонок.m4a"), "wb") as f:
            f.write(b"fake")
        results = cv.process_new_conversations()
        assert results[0]["ok"]
        assert "расшифровка звонка" in open(results[0]["note"], encoding="utf-8").read()

    def test_skips_unknown_extensions(self, conv_env, monkeypatch):
        self._mock_llm(monkeypatch)
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "фото.jpg"), "wb") as f:
            f.write(b"x")
        assert cv.process_new_conversations() == []

    def test_parallel_scans_process_source_once(self, conv_env, monkeypatch):
        self._mock_llm(monkeypatch)
        cv.ensure_dirs()
        with open(os.path.join(cv.CONVERSATIONS_DIR, "once.txt"), "w", encoding="utf-8") as f:
            f.write("текст одного разговора")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _item: cv.process_new_conversations(), range(2)
            ))
        assert sorted(len(batch) for batch in results) == [0, 1]
        import tasks_planner
        assert sum(
            "Отправить подборку" in task["text"]
            for task in tasks_planner.list_tasks()
        ) == 1
