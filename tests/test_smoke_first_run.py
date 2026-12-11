# -*- coding: utf-8 -*-
"""smoke_first_run.py — отдельным процессом: скрипт мутирует глобальное
состояние (db.DB_FILE, backup._BASE) без отката, поэтому в текущем pytest-
процессе его звать нельзя — это испортило бы изоляцию всех тестов после."""

from contextlib import contextmanager
from http.cookiejar import CookieJar
import json
import os
import re
import socket
import subprocess
import sys
import time
from zipfile import ZipFile
from pathlib import Path
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from scripts import run_owner_acceptance as acceptance
from scripts.run_local_owner import build_owner_env

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / "smoke_first_run.py"


def test_smoke_script_passes_and_does_not_touch_real_db():
    real_db = PROJECT / "data" / "jarvis.db"
    existed_before = real_db.exists()

    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(PROJECT),
        capture_output=True,
        text=True,
        env={**os.environ, "EMBEDDED_MODEL": "0"},
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Итог: 20/20 проверок пройдено." in result.stdout
    assert real_db.exists() == existed_before, "smoke-скрипт не должен создавать реальный data/jarvis.db"


_ACCEPTANCE_ENTRYPOINT = """
from pathlib import Path
import runpy
from scripts.acceptance_safety import enter_acceptance
from scripts.run_owner_acceptance import PERSISTENCE_ENV_RELATIVE

enter_acceptance(Path.cwd(), PERSISTENCE_ENV_RELATIVE)
runpy.run_path('app.py', run_name='__main__')
"""


@contextmanager
def _isolated_server(snapshot, env, log_path, *, entrypoint=_ACCEPTANCE_ENTRYPOINT):
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-c", entrypoint], cwd=snapshot, env=env,
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            origin = f"http://127.0.0.1:{env['PORT']}"
            browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    with browser.open(origin + "/api/health", timeout=1) as response:
                        if json.load(response).get("service") == "jarvis":
                            break
                except OSError:
                    pass
                time.sleep(0.05)
            else:
                raise AssertionError(log_path.read_text(encoding="utf-8"))
            yield origin, browser
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def _open_today(origin, browser):
    request = Request(origin + "/", headers={
        "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none",
    })
    with browser.open(request, timeout=3) as response:
        assert response.status == 200
        page = response.read().decode("utf-8")
    assert 'data-active-view="today"' in page
    token = re.search(r'const token=("[^"\n]+");', page)
    assert token, "Не выдан токен браузерной сессии владельца"
    return json.loads(token.group(1))


def _request_json(origin, browser, token, path, payload=None):
    headers = {"X-Jarvis-Token": token, "Sec-Fetch-Site": "same-origin"}
    body = None
    if payload is not None:
        headers.update({"Content-Type": "application/json", "Origin": origin})
        body = json.dumps(payload).encode("utf-8")
    with browser.open(Request(origin + path, headers=headers, data=body), timeout=6) as response:
        assert response.status == 200
        return json.load(response)


def test_пустой_профиль_без_модели_открывает_сегодня_и_хранит_задачу_после_перезапуска(tmp_path):
    snapshot = tmp_path / "project"
    acceptance._snapshot_project(PROJECT, snapshot)
    acceptance._quarantine_snapshot_runtime_data(snapshot, tmp_path)
    env, _ = acceptance._build_process_env(tmp_path, snapshot, sys.executable)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        env["PORT"] = str(probe.getsockname()[1])
    db_file = Path(env["JARVIS_DB_FILE"])
    assert not db_file.exists()

    text = "Проверить задачу после чистого запуска"
    with _isolated_server(snapshot, env, tmp_path / "first.log") as (origin, browser):
        token = _open_today(origin, browser)
        health = _request_json(origin, browser, token, "/api/health")
        assert health["ok"]
        models = _request_json(origin, browser, token, "/api/local-models")
        assert models["status"] == "unavailable" and models["options"] == []
        assert _request_json(origin, browser, token, "/api/tasks")["tasks"] == []
        created = _request_json(origin, browser, token, "/api/tasks", {"text": text})
        assert created["ok"]
        task_id = created["entry"]["id"]

    assert db_file.is_file()
    with _isolated_server(snapshot, env, tmp_path / "restart.log") as (origin, browser):
        new_token = _open_today(origin, browser)
        assert new_token != token
        tasks = _request_json(origin, browser, new_token, "/api/tasks")["tasks"]
        assert [(task["id"], task["text"]) for task in tasks] == [(task_id, text)]
        today = _request_json(origin, browser, new_token, "/api/day/overview")
        assert today["focus"]["id"] == task_id



def test_clean_distribution_starts_with_empty_owner_data(tmp_path):
    archive = tmp_path / "Джарвис.zip"
    subprocess.run(
        [sys.executable, str(PROJECT / "scripts/package_clean_app.py"), str(archive)],
        cwd=PROJECT, check=True, capture_output=True, text=True, timeout=60,
    )
    with ZipFile(archive) as bundle:
        bundle.extractall(tmp_path)
    snapshot = tmp_path / "Джарвис"
    home = tmp_path / "home"
    home.mkdir()
    env = build_owner_env(snapshot, {"HOME": str(home), "TMPDIR": str(tmp_path), "PATH": os.defpath})
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        env["PORT"] = str(probe.getsockname()[1])
    assert "JARVIS_DB_FILE" not in env and "JARVIS_OWNER_ACCEPTANCE" not in env
    assert not (snapshot / ".env").exists()
    db_file = snapshot / "data/local.nosync/jarvis.db"
    assert not db_file.exists()

    # Обычные пути owner runtime. Поверх них блокируем исходящую сеть до импорта приложения.
    guard = PROJECT / "scripts/acceptance_safety.py"
    entrypoint = (
        "import runpy\n"
        f"runpy.run_path({str(guard)!r})['install_network_guard']()\n"
        "runpy.run_path('app.py', run_name='__main__')"
    )
    with _isolated_server(snapshot, env, tmp_path / "owner.log", entrypoint=entrypoint) as (origin, browser):
        token = _open_today(origin, browser)
        for path, key in (
            ("/api/clients", "clients"), ("/api/tasks?include_done=1", "tasks"),
            ("/api/goals?status=", "goals"), ("/api/chat/history", "messages"),
            ("/api/objects", "objects"), ("/api/conversations", "transcripts"),
            ("/api/diary/list", "diary"), ("/api/diary/notes", "notes"),
            ("/api/finance", "recent"), ("/api/actions", "pending"),
        ):
            assert _request_json(origin, browser, token, path)[key] == [], path
        assert _request_json(origin, browser, token, "/api/memory/personal")["memory"] == ""
        graph = _request_json(origin, browser, token, "/api/knowledge-graph")["stats"]
        assert graph["nodes"] == graph["edges"] == 0
    assert db_file.is_file()
