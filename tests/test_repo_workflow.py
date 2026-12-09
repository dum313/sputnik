# -*- coding: utf-8 -*-
"""repo_workflow.py — workflow-фундамент дневника/разговоров (REL-02/REL-03)."""

from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import os
import threading

import pytest

import db
import repo_workflow as wf


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    for key in list(getattr(wf, "_owned_step_locks", {})):
        if key[0] == os.path.realpath(db.DB_FILE):
            wf._release_step_lock(key[1], key[2])
    db.reset_connection()


def _claim_workflow_in_child(path, ready=None, release=None):
    db.reset_connection()
    db.DB_FILE = path
    run = wf.start_or_get_run("conversation", "crash-source", "synthetic-content-hash")
    wf.mark_run_processing(run["id"])
    assert wf.begin_step(run["id"], "task")["claimed"]
    if ready is not None:
        ready.set()
    if release is not None:
        release.wait(timeout=20)
        wf.complete_step(run["id"], "task")
    # os._exit воспроизводит потерю процесса без очистки в Python.
    os._exit(0)


def test_после_остановки_процесса_шаг_требует_сверки_и_не_повторяется():
    context = multiprocessing.get_context("spawn")
    process = context.Process(target=_claim_workflow_in_child, args=(db.DB_FILE,))
    process.start()
    process.join(timeout=20)
    try:
        assert process.exitcode == 0
        run = wf.start_or_get_run("conversation", "crash-source", "synthetic-content-hash")
        assert run["state"] == "HELD"
        assert run["last_error_code"] == "interrupted_unknown_outcome"
        step = wf.get_step(run["id"], "task")
        assert step["state"] == "FAILED"
        assert step["attempts"] == 1
        assert wf.begin_step(run["id"], "task")["claimed"] is False
        assert wf.begin_step(run["id"], "another-effect")["claimed"] is False
        assert wf.get_step(run["id"], "task")["attempts"] == 1
        assert wf.counts_by_state("conversation")["HELD"] == 1
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)


def test_живой_долгий_шаг_не_считается_остановленным():
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    process = context.Process(target=_claim_workflow_in_child, args=(db.DB_FILE, ready, release))
    process.start()
    try:
        assert ready.wait(timeout=20)
        run = wf.start_or_get_run("conversation", "crash-source", "synthetic-content-hash")
        assert run["state"] == "PROCESSING"
        assert wf.recover_orphaned_steps() == 0
        assert wf.begin_step(run["id"], "task")["claimed"] is False
        release.set()
        process.join(timeout=20)
        assert process.exitcode == 0
        assert wf.get_step(run["id"], "task")["state"] == "DONE"
    finally:
        release.set()
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)


def test_остановленный_поток_становится_held_при_живом_сервере():
    run = wf.start_or_get_run("diary", "thread-death", "synthetic-hash")
    def abandoned_worker():
        try:
            assert wf.begin_step(run["id"], "memory")["claimed"]
        finally:
            db.reset_connection()
    worker = threading.Thread(target=abandoned_worker)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert wf.recover_orphaned_steps() == 1
    assert wf.get_run(run["id"])["state"] == "HELD"
    assert wf.begin_step(run["id"], "memory")["claimed"] is False


def test_start_or_get_run_идемпотентен_по_kind_и_source_id():
    first = wf.start_or_get_run("diary", "hash-1", "hash-1")
    second = wf.start_or_get_run("diary", "hash-1", "hash-1")
    assert first["id"] == second["id"]
    assert first["state"] == "RECEIVED"


def test_start_or_get_run_с_другим_content_hash_кидает_ошибку():
    wf.start_or_get_run("conversation", "uuid-1", "hash-a")
    with pytest.raises(wf.WorkflowIntegrityError):
        wf.start_or_get_run("conversation", "uuid-1", "hash-b")


def test_find_run_возвращает_none_если_не_создан():
    assert wf.find_run("diary", "нет-такого") is None


def test_шаг_done_не_выполняется_повторно_по_is_step_done():
    run = wf.start_or_get_run("diary", "h1", "h1")
    assert wf.is_step_done(run["id"], "transcribe") is False
    wf.begin_step(run["id"], "transcribe")
    assert wf.is_step_done(run["id"], "transcribe") is False
    wf.complete_step(run["id"], "transcribe", output_ref="текст")
    assert wf.is_step_done(run["id"], "transcribe") is True
    step = wf.get_step(run["id"], "transcribe")
    assert step["output_ref"] == "текст"
    assert step["attempts"] == 1


def test_commit_if_all_done_переводит_run_только_когда_все_шаги_done():
    run = wf.start_or_get_run("diary", "h2", "h2")
    wf.begin_step(run["id"], "transcribe")
    wf.complete_step(run["id"], "transcribe")
    after_one = wf.commit_if_all_done(run["id"], ["transcribe", "memory"])
    assert after_one["state"] != "COMMITTED"

    wf.begin_step(run["id"], "memory")
    wf.complete_step(run["id"], "memory")
    after_both = wf.commit_if_all_done(run["id"], ["transcribe", "memory"])
    assert after_both["state"] == "COMMITTED"
    assert after_both["committed_at"] is not None


def test_commit_if_all_done_не_трогает_run_пока_есть_failed_шаг():
    run = wf.start_or_get_run("diary", "h3", "h3")
    wf.begin_step(run["id"], "transcribe")
    wf.complete_step(run["id"], "transcribe")
    wf.begin_step(run["id"], "memory")
    wf.fail_step(run["id"], "memory", "llm_error", "модель недоступна")
    after = wf.commit_if_all_done(run["id"], ["transcribe", "memory"])
    assert after["state"] != "COMMITTED"


def test_fail_step_не_переводит_run_в_committed_и_считает_attempts():
    run = wf.start_or_get_run("conversation", "u1", "hash-x")
    wf.begin_step(run["id"], "analyze")
    wf.fail_step(run["id"], "analyze", "invalid_json", "мусор от модели")
    step = wf.get_step(run["id"], "analyze")
    assert step["state"] == "FAILED"
    assert step["attempts"] == 1
    wf.begin_step(run["id"], "analyze")
    assert wf.get_step(run["id"], "analyze")["attempts"] == 2


def test_get_incomplete_runs_возвращает_только_received_и_processing():
    r1 = wf.start_or_get_run("diary", "a", "a")
    r2 = wf.start_or_get_run("diary", "b", "b")
    wf.mark_run_processing(r2["id"])
    r3 = wf.start_or_get_run("diary", "c", "c")
    wf.mark_run_held(r3["id"], "x", "нужна проверка")

    incomplete = wf.get_incomplete_runs("diary")
    ids = {row["id"] for row in incomplete}
    assert ids == {r1["id"], r2["id"]}


def test_mark_run_held_не_терминален_но_не_committed():
    run = wf.start_or_get_run("conversation", "u2", "hash-y")
    held = wf.mark_run_held(run["id"], "invalid_json_limit", "превышен лимит попыток")
    assert held["state"] == "HELD"
    assert held["committed_at"] is None


def test_skip_step_помечает_шаг_skipped_без_ошибки():
    run = wf.start_or_get_run("conversation", "u3", "hash-z")
    wf.skip_step(run["id"], "graph_memory", "classification не SUCCESS/PARTIAL")
    step = wf.get_step(run["id"], "graph_memory")
    assert step["state"] == "SKIPPED"


def test_complete_step_с_classification_success():
    run = wf.start_or_get_run("conversation", "u4", "hash-w")
    wf.begin_step(run["id"], "analyze")
    wf.complete_step(run["id"], "analyze", output_ref="{}", classification="SUCCESS")
    step = wf.get_step(run["id"], "analyze")
    assert step["state"] == "DONE"
    assert step["classification"] == "SUCCESS"


def test_fail_step_с_classification_invalid_json_не_считается_done():
    """Ключевое свойство для REL-03: FAILED с classification=INVALID_JSON
    должен по-прежнему давать is_step_done()==False, иначе анализ никогда
    не повторится на следующем скане."""
    run = wf.start_or_get_run("conversation", "u5", "hash-v")
    wf.begin_step(run["id"], "analyze")
    wf.fail_step(run["id"], "analyze", "invalid_json", "мусор", classification="INVALID_JSON")
    step = wf.get_step(run["id"], "analyze")
    assert step["state"] == "FAILED"
    assert step["classification"] == "INVALID_JSON"
    assert wf.is_step_done(run["id"], "analyze") is False


def test_classification_вне_enum_отклоняется_check_constraint():
    run = wf.start_or_get_run("conversation", "u6", "hash-t")
    wf.begin_step(run["id"], "analyze")
    with pytest.raises(Exception):
        wf.complete_step(run["id"], "analyze", classification="ЧУШЬ")


def test_counts_by_state_считает_только_нужный_kind():
    wf.start_or_get_run("diary", "d1", "d1")
    r2 = wf.start_or_get_run("diary", "d2", "d2")
    wf.mark_run_held(r2["id"], "x", "y")
    wf.start_or_get_run("conversation", "c1", "c1")  # другой kind — не должен попасть

    counts = wf.counts_by_state("diary")
    assert counts["RECEIVED"] == 1
    assert counts["HELD"] == 1
    assert counts["COMMITTED"] == 0
    assert sum(counts.values()) == 2


def test_list_held_отдаёт_только_held_нужного_kind():
    r1 = wf.start_or_get_run("diary", "h1", "h1")
    wf.mark_run_held(r1["id"], "x", "y")
    r2 = wf.start_or_get_run("diary", "h2", "h2")  # RECEIVED — не HELD
    r3 = wf.start_or_get_run("conversation", "c1", "c1")
    wf.mark_run_held(r3["id"], "x", "y")  # другой kind

    held = wf.list_held("diary")
    assert [row["id"] for row in held] == [r1["id"]]


def test_begin_step_под_гонкой_захватывает_ровно_один_вызов(tmp_path, monkeypatch):
    """АУДИТ-КОДА-2026-08-23.md, DIA-03: раньше begin_step() не проверял
    текущее состояние шага — два одновременных вызова для одного и того же
    (run_id, step_name) оба получали RUNNING и оба выполняли работу
    (например, diary.py создавал задачу дважды). Реальная межпоточная
    гонка (не последовательные вызовы) должна дать ровно одно claimed=True."""
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "race.db"))
    db.reset_connection()
    run = wf.start_or_get_run("diary", "race-1", "race-1")

    def attempt(_index):
        return wf.begin_step(run["id"], "tasks")["claimed"]

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))

    assert sum(1 for r in results if r) == 1, f"ожидался ровно 1 claimed=True, получено: {results}"
    step = wf.get_step(run["id"], "tasks")
    assert step["attempts"] == 1, "attempts не должен расти у проигравших попыток"
