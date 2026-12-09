"""Lifecycle regression с заглушками процессов/HTTP; production не запускается."""
from pathlib import Path
import json
import os
import re
import signal
import subprocess
import sys

import pytest

from scripts import launcher_lifecycle as lifecycle


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project with spaces"
    folder.mkdir()
    return folder


def test_process_identity_поддерживает_путь_с_пробелами(project, monkeypatch):
    def capture(args):
        output = (f"p5777\nfcwd\nn{project}\n" if args[0].endswith("lsof")
                  else "Thu Oct 15 09:00:00 2026" if args[-1] == "lstart="
                  else f"{project}/.venv/bin/python3 app.py")
        return subprocess.CompletedProcess(args, 0, output)
    monkeypatch.setattr(lifecycle, "_capture", capture)
    assert lifecycle.process_identity(5777, project) == "Thu Oct 15 09:00:00 2026"


def _framework_venv(project):
    version = project.parent / "Python.framework/Versions/3.14"
    binary = version / "bin/python3.14"
    application = version / "Resources/Python.app/Contents/MacOS/Python"
    for path in (binary, application):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic executable identity fixture")
    venv_python = project / ".venv/bin/python3"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(binary)
    return binary, application


def test_framework_Python_app_принимается_только_из_venv_и_lsof_txt(project, monkeypatch):
    _binary, application = _framework_venv(project)
    def capture(args):
        output = (f"p5777\nfcwd\nn{project}\n" if "cwd" in args
                  else f"p5777\nftxt\nn{application}\n" if "txt" in args
                  else "started" if args[-1] == "lstart="
                  else f"{application} {project}/app.py")
        return subprocess.CompletedProcess(args, 0, output)
    monkeypatch.setattr(lifecycle, "_capture", capture)
    assert lifecycle.process_identity(5777, project) == "started"


def test_framework_argv_без_подтверждения_бинарника_не_разрешает_остановку(project, monkeypatch):
    _binary, application = _framework_venv(project)
    def capture(args):
        output = (f"p5777\nfcwd\nn{project}\n" if "cwd" in args
                  else "p5777\nftxt\nn/foreign/Python\n" if "txt" in args
                  else "started" if args[-1] == "lstart="
                  else f"{application} app.py")
        return subprocess.CompletedProcess(args, 0, output)
    monkeypatch.setattr(lifecycle, "_capture", capture)
    with pytest.raises(lifecycle.LifecycleError, match="Бинарный файл Python"):
        lifecycle.process_identity(5777, project)


def test_чужой_framework_с_тем_же_basename_не_добавляется_в_доверенные(project, monkeypatch):
    _framework_venv(project)
    foreign = project.parent / "foreign/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python"
    def capture(args):
        output = (f"p5777\nfcwd\nn{project}\n" if "cwd" in args
                  else "started" if args[-1] == "lstart=" else f"{foreign} app.py")
        return subprocess.CompletedProcess(args, 0, output)
    monkeypatch.setattr(lifecycle, "_capture", capture)
    with pytest.raises(lifecycle.LifecycleError, match="Python-процесс"):
        lifecycle.process_identity(5777, project)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Framework Python lifecycle")
def test_реальный_интерпретатор_временного_app_распознаётся_без_импорта_приложения(project):
    venv = project / ".venv/bin/python3"
    venv.parent.mkdir(parents=True)
    venv.symlink_to(Path(sys.executable).resolve())
    (project / "app.py").write_text("import time\nprint('ready', flush=True)\ntime.sleep(30)\n")
    child = subprocess.Popen([str(venv), str(project / "app.py")], cwd=project,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        assert lifecycle.process_identity(child.pid, project)
        assert child.poll() is None  # identity не отправляет ни одного сигнала
    finally:
        child.terminate()
        child.communicate(timeout=5)


@pytest.mark.parametrize("command", ["python3 -c app.py", "python3 foreign.py", "sh app.py"])
def test_process_identity_отказывает_чужой_команде(project, monkeypatch, command):
    def capture(args):
        output = (f"p5777\nfcwd\nn{project}\n" if args[0].endswith("lsof")
                  else "started" if args[-1] == "lstart=" else command)
        return subprocess.CompletedProcess(args, 0, output)
    monkeypatch.setattr(lifecycle, "_capture", capture)
    with pytest.raises(lifecycle.LifecycleError):
        lifecycle.process_identity(5777, project)


@pytest.mark.parametrize("payload,status,expected", [
    ({"service": "jarvis", "status": "running"}, 200, True),
    ({"ok": True}, 200, False),
    ({"service": "foreign", "status": "running"}, 200, False),
    ({"service": "jarvis", "status": "running"}, 500, False),
    ({"identity": "Универсальный личный агент", "ok": False, "overall": "degraded",
      "components": [{"id": "server", "detail": "127.0.0.1:5050"}]}, 503, True),
])
def test_health_проверяет_структуру_вместо_одного_HTTP_200(monkeypatch, payload, status, expected):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return json.dumps(payload).encode()[:limit]
    response = Response()
    response.status = status
    class Opener:
        def open(self, url, timeout):
            assert url == "http://127.0.0.1:5050/api/health"
            return response
    monkeypatch.setattr(lifecycle.request, "build_opener", lambda *args: Opener())
    assert lifecycle.health_is_jarvis(5050) is expected


def test_поддельный_health_не_разрешает_убить_чужой_процесс(project, monkeypatch):
    monkeypatch.setattr(lifecycle, "listeners", lambda port: [5777])
    monkeypatch.setattr(lifecycle, "health_is_jarvis", lambda port: True)
    def foreign(*args): raise lifecycle.LifecycleError("Чужая папка")
    monkeypatch.setattr(lifecycle, "process_identity", foreign)
    signals = []
    monkeypatch.setattr(lifecycle.os, "kill", lambda *args: signals.append(args))
    with pytest.raises(lifecycle.LifecycleError):
        lifecycle.stop_server(5050, project)
    assert signals == []


def test_launcher_не_принимает_другой_PID_за_своего_ребёнка(project, monkeypatch):
    monkeypatch.setattr(lifecycle, "listeners", lambda port: [8888])
    with pytest.raises(lifecycle.LifecycleError):
        lifecycle.confirmed_server(5050, project, expected_pid=5777)


def test_stop_после_TERM_подтверждает_свободный_порт(project, monkeypatch):
    monkeypatch.setattr(lifecycle, "confirmed_server", lambda *args: (5777, "started"))
    monkeypatch.setattr(lifecycle, "listeners", lambda port: [])
    monkeypatch.setattr(lifecycle.time, "sleep", lambda seconds: None)
    signals = []
    monkeypatch.setattr(lifecycle.os, "kill", lambda *args: signals.append(args))
    assert lifecycle.stop_server(5050, project) is True
    assert signals == [(5777, signal.SIGTERM)]


def test_stop_не_убивает_нового_владельца_порта(project, monkeypatch):
    monkeypatch.setattr(lifecycle, "confirmed_server", lambda *args: (5777, "started"))
    monkeypatch.setattr(lifecycle, "listeners", lambda port: [8888])
    monkeypatch.setattr(lifecycle.time, "sleep", lambda seconds: None)
    signals = []
    monkeypatch.setattr(lifecycle.os, "kill", lambda *args: signals.append(args))
    with pytest.raises(lifecycle.LifecycleError, match="другой процесс"):
        lifecycle.stop_server(5050, project)
    assert signals == [(5777, signal.SIGTERM)]


def test_stop_не_пишет_успех_если_порт_остаётся_занят(project, monkeypatch):
    monkeypatch.setattr(lifecycle, "confirmed_server", lambda *args: (5777, "started"))
    monkeypatch.setattr(lifecycle, "listeners", lambda port: [5777])
    monkeypatch.setattr(lifecycle, "process_identity", lambda *args: "started")
    monkeypatch.setattr(lifecycle.time, "sleep", lambda seconds: None)
    signals = []
    monkeypatch.setattr(lifecycle.os, "kill", lambda *args: signals.append(args))
    with pytest.raises(lifecycle.LifecycleError, match="завершение не подтверждено"):
        lifecycle.stop_server(5050, project)
    assert signals == [(5777, signal.SIGTERM), (5777, signal.SIGKILL)]


def test_exec_сохраняет_PID_запущенного_ребёнка_без_запуска_app(tmp_path):
    source = (Path(__file__).resolve().parents[1] /
              "Джарвис.app/Contents/Resources/Джарвис.command").read_text()
    function = re.search(r"(?ms)^launch_server\(\) \{.*?^\}", source).group(0)
    stub = tmp_path / "python-stub"
    stub.write_text('#!/bin/sh\nprintf "%s" "$$" > "$PID_CAPTURE"\n')
    stub.chmod(0o700)
    env = dict(os.environ, PY=str(stub), PID_CAPTURE=str(tmp_path / "actual"),
               EXPECTED_PID=str(tmp_path / "expected"))
    result = subprocess.run(["bash", "-c", function +
        '\nlaunch_server & printf "%s" "$!" > "$EXPECTED_PID"; wait'],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "actual").read_text() == (tmp_path / "expected").read_text()
