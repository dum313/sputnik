"""Поведение раннего барьера, без живой сети и рабочего профиля."""
import json
import os
from pathlib import Path
import subprocess
import sys


def _child(code, tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def test_barrier_rejects_dns_and_direct_ip_before_any_fixture(tmp_path):
    result = _child('''
import socket,json
from scripts.acceptance_safety import install_network_guard
install_network_guard()
blocked=[]
for operation in [lambda:socket.getaddrinfo("external.invalid",443), lambda:socket.socket().connect(("198.51.100.9",443)), lambda:socket.socket().connect(("127.0.0.1",1234))]:
    try:operation()
    except OSError:blocked.append(True)
print(json.dumps(blocked))
''', tmp_path)
    assert result == [True, True, True]


def test_internal_preview_modes_fail_without_isolation_environment(tmp_path):
    result = _child('''
import os,json
from pathlib import Path
from scripts.acceptance_safety import enter_acceptance
os.environ.pop("JARVIS_OWNER_ACCEPTANCE",None)
try:enter_acceptance(Path.cwd(), ())
except RuntimeError:print(json.dumps({"blocked":True}))
else:print(json.dumps({"blocked":False}))
''', tmp_path)
    assert result == {"blocked": True}


def test_config_store_paths_are_isolated_before_collection(isolated_session_root):
    import config
    import agent_core
    for path in (config.PAMYAT_FILE, config.DIALOG_FILE, agent_core.DATA_DIR,
                 agent_core.DIARY_DIR, agent_core.KNOW_DIR, agent_core.LOG_DIR):
        assert Path(path).resolve().is_relative_to(isolated_session_root)


def test_disabled_dotenv_is_not_called_even_with_older_library(monkeypatch):
    import importlib
    import config
    import dotenv
    called = []
    monkeypatch.setattr(dotenv, "load_dotenv", lambda **kwargs: called.append(kwargs))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    importlib.reload(config)
    assert called == []
