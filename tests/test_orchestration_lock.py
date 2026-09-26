# -*- coding: utf-8 -*-
"""Защита общей памяти от параллельных запусков оркестратора."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import agents
import config
import memory
import self_learning


def _agent(agent_id: str):
    return {
        "id": agent_id,
        "label": agent_id,
        "provider": "local",
        "model": "test",
        "role": agent_id,
        "web_search": False,
    }


def test_parallel_orchestrations_do_not_overlap_shared_memory(
    monkeypatch, tmp_path
):
    """Один pamyat.json обслуживает полные запуски строго по очереди."""
    monkeypatch.setattr(config, "PAMYAT_FILE", str(tmp_path / "pamyat.json"))
    monkeypatch.setattr(memory, "DIALOG_FILE", str(tmp_path / "dialog.json"))
    monkeypatch.setattr(agents, "get_active_agents", lambda: [_agent("worker")])
    monkeypatch.setattr(agents, "filter_available_agents", lambda items: items)
    monkeypatch.setattr(agents.skills_module, "find_skill_for_task", lambda task: None)
    monkeypatch.setattr(memory, "get_dialog_as_text", lambda: "")
    monkeypatch.setattr(self_learning, "log_experience", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        agents.utils,
        "format_task_for_agent",
        lambda task, shared: f"TASK={task}\nMEMORY={shared}",
    )

    state_lock = threading.Lock()
    start_barrier = threading.Barrier(2)
    active_queries = 0
    maximum_active_queries = 0

    def query_agent(**kwargs):
        nonlocal active_queries, maximum_active_queries
        with state_lock:
            active_queries += 1
            maximum_active_queries = max(maximum_active_queries, active_queries)
        time.sleep(0.05)
        with state_lock:
            active_queries -= 1
        return kwargs["task"].splitlines()[0]

    monkeypatch.setattr(agents.models, "query_agent", query_agent)

    def run(task):
        start_barrier.wait()
        return agents.orchestrate_command(task)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ("первый", "второй")))

    assert maximum_active_queries == 1
    assert {result["task"] for result in results} == {"первый", "второй"}
    assert all(len(result["steps"]) == 1 for result in results)


def test_orchestration_locks_are_scoped_to_memory_path(tmp_path):
    """Разные файлы памяти не получают один глобальный рабочий lock."""
    first = agents._orchestration_lock_for(str(tmp_path / "a" / "pamyat.json"))
    same = agents._orchestration_lock_for(str(tmp_path / "a" / ".." / "a" / "pamyat.json"))
    second = agents._orchestration_lock_for(str(tmp_path / "b" / "pamyat.json"))

    assert first is same
    assert first is not second
