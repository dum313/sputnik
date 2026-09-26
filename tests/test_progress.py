# -*- coding: utf-8 -*-

import threading

import pytest

import progress


@pytest.fixture(autouse=True)
def clean_progress():
    progress._reset_for_tests()
    yield
    progress._reset_for_tests()


def test_backwards_compatible_lifecycle_and_snapshot_shape():
    run_id = progress.start()
    progress.emit("🧠 Джарвис думает")
    progress.finish()

    snap = progress.snapshot(run_id)

    assert snap["run_id"] == run_id
    assert snap["running"] is False
    assert snap["phase"] == "completed"
    assert [event["text"] for event in snap["events"]] == [
        "⚡ Оркестратор распределяет задачу",
        "🧠 Джарвис думает",
        "🏁 Готово",
    ]
    assert [event["seq"] for event in snap["events"]] == [1, 2, 3]
    assert all(event["ts"].endswith("Z") for event in snap["events"])
    assert snap["events"][1]["phase"] == "analyzing"


def test_start_records_task_mode_and_recent_history():
    first = progress.start("Подготовь мой день", mode="chat")
    progress.finish()
    second = progress.start("Проверь ЖК", mode="team")

    snap = progress.snapshot(second)

    assert snap["task"] == "Проверь ЖК"
    assert snap["mode"] == "team"
    assert snap["phase"] == "queued"
    assert [item["run_id"] for item in snap["recent_runs"][:2]] == [second, first]
    assert "events" not in snap["recent_runs"][0]


def test_tool_event_has_structured_phase_kind_and_safe_metadata():
    run_id = progress.start()
    progress.emit_tool("web_search", {"query": "новости Красноярска"})

    event = progress.snapshot(run_id)["events"][-1]

    assert event["phase"] == "searching"
    assert event["kind"] == "tool"
    assert event["data"] == {"tool": "web_search"}
    assert "новости Красноярска" in event["text"]


def test_parallel_threads_do_not_mix_events():
    barrier = threading.Barrier(2)
    results = {}

    def worker(name):
        run_id = progress.start(f"task-{name}", mode="test")
        barrier.wait(timeout=2)
        for index in range(4):
            progress.emit(f"{name}-{index}")
        progress.finish()
        results[name] = (run_id, progress.snapshot(run_id))

    threads = [
        threading.Thread(target=worker, args=("alpha",)),
        threading.Thread(target=worker, args=("beta",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert set(results) == {"alpha", "beta"}
    for name, (run_id, snap) in results.items():
        assert snap["run_id"] == run_id
        own_text = " ".join(event["text"] for event in snap["events"])
        other = "beta" if name == "alpha" else "alpha"
        assert f"{name}-0" in own_text
        assert other not in own_text


def test_bind_routes_worker_thread_to_explicit_run():
    run_id = progress.start("desktop worker")
    done = threading.Event()

    def worker():
        progress.bind(run_id)
        progress.emit("worker-event")
        done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=2)

    assert done.is_set()
    assert progress.snapshot(run_id)["events"][-1]["text"] == "worker-event"


def test_cancel_request_is_soft_until_executor_confirms_cancellation():
    run_id = progress.start()

    assert progress.request_cancel(run_id) is True
    requested = progress.snapshot(run_id)
    assert requested["cancel_requested"] is True
    assert requested["running"] is True
    assert requested["phase"] != "cancelled"

    progress.finish(cancelled=True, run_id=run_id)
    stopped = progress.snapshot(run_id)
    assert stopped["running"] is False
    assert stopped["phase"] == "cancelled"
    assert stopped["events"][-1]["text"] == "⏹ Остановлено"


def test_error_is_structured_and_finish_is_idempotent():
    run_id = progress.start()
    first = progress.finish(error=RuntimeError("model offline"))
    second = progress.finish(run_id=run_id)

    assert first["phase"] == "error"
    assert second["phase"] == "error"
    assert second["error"] == "model offline"
    assert second["event_count"] == first["event_count"]


def test_snapshot_without_runs_keeps_old_keys():
    snap = progress.snapshot()

    assert snap["running"] is False
    assert snap["events"] == []
    assert snap["recent_runs"] == []
