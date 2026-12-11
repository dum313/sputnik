# -*- coding: utf-8 -*-
"""Полная самопроверка работает асинхронно и не трогает личные данные."""

from __future__ import annotations

import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import app as app_module
import backup
import db
import embedded_model
import repo_clients
import self_test
import storage
import tasks_planner


PROJECT = Path(__file__).resolve().parents[1]
INDEX = PROJECT / "interface" / "index.html"


class ImmediateThread:
    """Поток-заглушка для детерминированных unit-тестов менеджера."""

    def __init__(self, *, target, args, **_kwargs):
        self._target = target
        self._args = args

    def start(self):
        self._target(*self._args)


def _eventually_completed(manager, run_id):
    for _ in range(100):
        snapshot = manager.get(run_id)
        if snapshot["status"] in self_test.TERMINAL_STATUSES:
            return snapshot
        threading.Event().wait(0.01)
    raise AssertionError("самопроверка не завершилась")


def test_concurrent_starts_share_one_background_run(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_check(_context):
        calls.append("run")
        entered.set()
        assert release.wait(timeout=2)
        return {"status": "passed", "detail": "готово"}

    manager = self_test.SelfTestManager(
        [self_test.CheckSpec("slow", "Медленная", True, slow_check)]
    )
    first, reused_first = manager.start(str(tmp_path))
    assert entered.wait(timeout=1)

    second, reused_second = manager.start(str(tmp_path))

    assert reused_first is False
    assert reused_second is True
    assert second["run_id"] == first["run_id"]
    assert calls == ["run"]
    release.set()
    finished = _eventually_completed(manager, first["run_id"])
    assert finished["overall"] == "ready"


def test_failed_check_does_not_abort_remaining_and_hides_exception(tmp_path):
    calls = []

    def fail(_context):
        calls.append("fail")
        raise RuntimeError("СЕКРЕТНЫЙ_ТЕЛЕФОН /private/user/file")

    def succeed(_context):
        calls.append("succeed")
        return {"status": "passed", "detail": "Вторая проверка готова"}

    manager = self_test.SelfTestManager(
        [
            self_test.CheckSpec("first", "Первая", True, fail),
            self_test.CheckSpec("second", "Вторая", True, succeed),
        ],
        thread_factory=ImmediateThread,
    )

    result, reused = manager.start(str(tmp_path))

    assert reused is False
    assert calls == ["fail", "succeed"]
    assert result["status"] == "completed"
    assert result["overall"] == "error"
    assert result["summary"]["failed"] == 1
    assert result["summary"]["passed"] == 1
    assert "СЕКРЕТНЫЙ_ТЕЛЕФОН" not in repr(result)
    assert "/private/user/file" not in repr(result)


def test_storage_probe_uses_only_temporary_directory(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sentinel = data_dir / "личные-данные.json"
    sentinel.write_text('{"secret":"не менять"}\n', encoding="utf-8")
    before = sentinel.read_bytes()

    result = self_test._check_storage({"base": str(tmp_path), "port": 5050})

    assert result["status"] == "passed"
    assert sentinel.read_bytes() == before
    assert sorted(path.name for path in data_dir.iterdir()) == [sentinel.name]


def test_data_check_reports_only_counts_and_strictly_detects_damage(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    # Клиенты теперь в SQLite (Этап 2) — self-test должен смотреть туда же,
    # куда смотрит остальной изолированный tmp_path, а не в реальную базу.
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis.db"))
    db.reset_connection()
    repo_clients.add_client(name="СЕКРЕТНОЕ_ИМЯ", phone="СЕКРЕТНЫЙ_ТЕЛЕФОН")
    monkeypatch.setenv("OBJ_FILE", str(tmp_path / "objekty.json"))
    storage.save_json(tmp_path / "objekty.json", [])
    tasks_planner.add_task("СЕКРЕТНАЯ_ЗАДАЧА")

    result = self_test._check_data({"base": str(tmp_path), "port": 5050})

    assert result["status"] == "passed"
    assert result["metrics"] == {"clients": 1, "objects": 0, "tasks": 1}
    public = repr(result)
    assert "СЕКРЕТНОЕ_ИМЯ" not in public
    assert "СЕКРЕТНЫЙ_ТЕЛЕФОН" not in public
    assert "СЕКРЕТНАЯ_ЗАДАЧА" not in public

    # Задачи теперь в SQLite (structурно не может побиться так же, как JSON)
    # — строгую проверку повреждения переносим на оставшийся JSON-источник.
    (tmp_path / "objekty.json").write_text("{повреждено", encoding="utf-8")
    try:
        self_test._check_data({"base": str(tmp_path), "port": 5050})
    except json.JSONDecodeError:
        pass
    else:
        raise AssertionError("повреждённый JSON ошибочно признан исправным")
    db.reset_connection()


def test_model_probe_is_direct_and_unloads_afterwards(monkeypatch):
    unloaded = []
    monkeypatch.setattr(
        embedded_model,
        "status",
        lambda: {
            "state": "installed",
            "active_memory_mb": 4321,
            "cache_memory_mb": 123,
        },
    )
    monkeypatch.setattr(
        embedded_model,
        "try_query_if_idle",
        lambda role, task, max_tokens: "ГОТОВ",
    )
    monkeypatch.setattr(
        embedded_model,
        "unload",
        lambda force=False: unloaded.append(force) or True,
    )

    result = self_test._check_model({})

    assert result["status"] == "passed"
    assert result["metrics"]["model_memory_mb"] == 4321
    assert result["metrics"]["cache_memory_mb"] == 123
    assert unloaded == [True]


def test_try_model_probe_skips_busy_engine(monkeypatch):
    monkeypatch.setattr(embedded_model, "_active_requests", 1)
    monkeypatch.setattr(embedded_model, "_loading", False)
    monkeypatch.setattr(
        embedded_model,
        "_chat_reserved",
        lambda _messages, _tokens: (_ for _ in ()).throw(
            AssertionError("занятый движок нельзя запускать")
        ),
    )

    assert embedded_model.try_query_if_idle("роль", "задача") is None


def test_backup_check_reads_zip_without_creating_new_one(tmp_path, monkeypatch):
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    archive_path = backup_dir / "бэкап-20260727-1200.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("klienty.json", "[]")
        archive.writestr("pamyat.json", '{"entries":[]}')
    monkeypatch.setattr(backup, "BACKUPS_DIR", str(backup_dir))
    monkeypatch.setattr(
        backup,
        "make_backup",
        lambda: (_ for _ in ()).throw(AssertionError("нельзя создавать бэкап")),
    )

    result = self_test._check_backup({})

    assert result["status"] in {"passed", "warning"}
    assert [path.name for path in backup_dir.iterdir()] == [archive_path.name]


def test_memory_measurement_prefers_macos_physical_footprint(monkeypatch):
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(
            returncode=0,
            stdout="Python [123]: 64-bit    Footprint: 190 MB\n",
        )

    monkeypatch.setattr(self_test.subprocess, "run", fake_run)

    assert self_test._current_process_memory_mb() == 190
    assert calls == [["/usr/bin/footprint", str(self_test.os.getpid())]]


def test_self_test_api_is_local_single_flight_and_no_store(monkeypatch):
    run = {
        "run_id": "safe-run",
        "status": "running",
        "overall": "running",
        "started_at": "now",
        "finished_at": None,
        "duration_ms": None,
        "total": 1,
        "completed": 0,
        "current_check": "server",
        "checks": [],
        "summary": None,
    }
    starts = []
    monkeypatch.setattr(
        self_test,
        "start",
        lambda base, port: (starts.append((base, port)) or run, True),
    )
    monkeypatch.setattr(self_test, "snapshot", lambda run_id: {**run, "run_id": run_id})
    client = app_module.app.test_client()

    blocked = client.post(
        "/api/self-test",
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
    )
    started = client.post(
        "/api/self-test",
        json={"path": "/private/secret", "command": "delete"},
        headers={"Origin": "http://127.0.0.1:5050", "Sec-Fetch-Site": "same-origin"},
    )
    status = client.get("/api/self-test/safe-run")

    assert blocked.status_code == 403
    assert started.status_code == 202
    assert started.get_json() == {
        "run_id": "safe-run",
        "status": "running",
        "already_running": True,
    }
    assert starts == [(app_module.BASE, 5050)]
    assert status.status_code == 200
    assert status.headers["Cache-Control"] == "no-store"


def test_unknown_self_test_returns_404(monkeypatch):
    monkeypatch.setattr(
        self_test,
        "snapshot",
        lambda _run_id: (_ for _ in ()).throw(KeyError("missing")),
    )
    response = app_module.app.test_client().get("/api/self-test/missing")
    assert response.status_code == 404


def test_health_panel_has_safe_live_self_test_contract():
    source = INDEX.read_text(encoding="utf-8")
    start = source.index('system(){ openSheet("🩺 Состояние Джарвиса"')
    end = source.index("\n\n  mem(){", start)
    panel = source[start:end]

    assert 'id="health-run"' in panel
    assert "Проверить всё" in panel
    assert 'aria-live="polite"' in panel
    assert 'id="self-test-progress"' in panel
    assert 'fetch(url,{cache:"no-store"' in panel
    assert 'requestJSON("/api/self-test",{method:"POST"})' in panel
    assert '"/api/self-test/"+encodeURIComponent(id)' in panel
    assert 'sessionStorage.setItem(storageKey,runId)' in panel
    assert "healthList.replaceChildren()" in panel
    assert "checkList.replaceChildren()" in panel
    assert "healthList.innerHTML" not in panel
    assert "checkList.innerHTML" not in panel
    assert "return ()=>{" in panel


def test_memory_first_run_is_empty_and_damaged_files_still_fail(tmp_path, monkeypatch):
    shared = tmp_path / "shared.json"
    personal = tmp_path / "user.md"
    monkeypatch.setattr(self_test.config, "PAMYAT_FILE", str(shared))
    monkeypatch.setattr(self_test.config, "PERSONAL_MEMORY_FILE", str(personal))
    result = self_test._check_memory({"base": str(tmp_path)})
    assert result["status"] == "passed"
    assert result["metrics"] == {"shared_entries": 0, "facts": 0, "links": 0}
    assert list(tmp_path.iterdir()) == []
    shared.write_text("{")
    with pytest.raises(ValueError):
        self_test._check_memory({"base": str(tmp_path)})
    shared.write_text('{"entries":[]}')
    (tmp_path / "граф.json").write_text('{"nodes":[],"edges":false}')
    with pytest.raises(TypeError):
        self_test._check_memory({"base": str(tmp_path)})


def test_model_check_distinguishes_empty_profile_lmstudio_and_broken_preference(monkeypatch):
    import local_model_setup

    monkeypatch.setattr(embedded_model, "status", lambda: {"state": "disabled"})
    catalog = {"current_id": None, "options": [], "lmstudio_error": False, "unavailable_saved_label": None}
    monkeypatch.setattr(local_model_setup, "inspect_models", lambda: (catalog, {}))
    assert self_test._check_model({})["status"] == "skipped"
    catalog["unavailable_saved_label"] = "demo/missing"
    assert self_test._check_model({})["status"] == "failed"
    catalog["lmstudio_error"] = True
    assert self_test._check_model({})["status"] == "failed"
    catalog["lmstudio_error"] = False
    catalog.update(current_id="demo-id", unavailable_saved_label=None,
                   options=[{"id": "demo-id", "label": "demo/chat", "backend": "lmstudio", "ready": True}])
    result = self_test._check_model({})
    assert result["status"] == "passed" and "LM Studio" in result["detail"]
