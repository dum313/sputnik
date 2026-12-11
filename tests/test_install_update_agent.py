import fcntl
from pathlib import Path
import plistlib
import select
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest

from scripts import install_update_agent as agent


def test_enable_binds_one_copy_and_disable_persists(tmp_path, monkeypatch):
    home = tmp_path / "home"
    path = home / "Library/LaunchAgents" / (agent.LABEL + ".plist")
    project = tmp_path / "profile"
    python = project / ".venv/bin/python3"
    python.parent.mkdir(parents=True)
    python.touch()
    another = tmp_path / "another"
    loaded = False

    def launchctl(action, *args):
        nonlocal loaded
        if action == "print":
            return 0 if loaded else 1
        if action == "bootstrap":
            assert Path(args[-1]) == path
            loaded = True
        if action == "bootout":
            loaded = False
        return 0

    monkeypatch.setattr(agent, "_plist", lambda: path)
    monkeypatch.setattr(agent, "_launchctl", launchctl)
    monkeypatch.setattr(agent.sys, "platform", "darwin")
    assert agent.configure(project, True)["enabled"]
    assert loaded and agent.configure(project, True)["enabled"]
    job = plistlib.loads(path.read_bytes())
    assert job["RunAtLoad"] and job["StartInterval"] == 3600
    assert job["ProgramArguments"] == [str(python), "-I", str(project / "scripts/install_update_agent.py"), "tick"]
    assert agent.status(another)["bound_elsewhere"]
    with pytest.raises(agent.AgentError):
        agent.configure(another, False)
    assert not agent.configure(project, False)["enabled"]
    assert not loaded and not path.exists()
    with pytest.raises(agent.AgentError):
        agent.tick(project)


def test_registration_failure_leaves_no_job(tmp_path, monkeypatch):
    path = tmp_path / "jobs/test.plist"
    python = tmp_path / ".venv/bin/python3"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(agent, "_plist", lambda: path)
    monkeypatch.setattr(agent, "_launchctl", lambda command, *_: int(command != "enable"))
    monkeypatch.setattr(agent.sys, "platform", "darwin")
    with pytest.raises(agent.AgentError):
        agent.configure(tmp_path, True)
    assert not path.exists()


def test_active_reader_allows_staging_only(tmp_path, monkeypatch):
    calls = []

    def update(project, operation, runtime=None):
        calls.append(operation)
        assert (runtime is None) == (operation == "sync")
        return {"state": operation, "changed": False}

    monkeypatch.setattr(agent, "_legacy_active", lambda project: False)
    monkeypatch.setattr(agent, "_updater", update)
    monkeypatch.setattr(agent, "status", lambda project: {"enabled": True})
    with agent._session(tmp_path):
        assert calls == ["recover", "activate"]
        assert agent.tick(tmp_path)["state"] == "sync"
        with pytest.raises(agent.AgentError):
            with agent._session(tmp_path, idle=True, rollback=True):
                pass
        assert calls == ["recover", "activate", "sync"]
    agent.tick(tmp_path)
    assert calls[-3:] == ["sync", "recover", "activate"]


def test_recovery_failure_blocks_launch(tmp_path, monkeypatch):
    error = agent.AgentError("Ошибка восстановления")
    updater = Mock(side_effect=error)
    monkeypatch.setattr(agent, "_legacy_active", lambda project: False)
    monkeypatch.setattr(agent, "_updater", updater)
    with pytest.raises(agent.AgentError):
        with agent._session(tmp_path):
            pytest.fail("Нельзя запускать кабинет при незавершённом восстановлении")
    assert [call.args[1] for call in updater.call_args_list] == ["recover"]


def test_activation_error_recovers_previous_release_before_start(tmp_path, monkeypatch):
    updater = Mock(side_effect=[{}, agent.AgentError("Отложено"), {}])
    monkeypatch.setattr(agent, "_legacy_active", lambda project: False)
    monkeypatch.setattr(agent, "_updater", updater)
    with agent._session(tmp_path) as (_, result):
        assert not result["changed"]
    assert [call.args[1] for call in updater.call_args_list] == ["recover", "activate", "recover"]


def test_cached_update_activates_offline(tmp_path, monkeypatch):
    updater = Mock(side_effect=[agent.AgentError("Без сети"), {}, {"changed": True, "state": "installed"}])
    monkeypatch.setattr(agent, "status", lambda project: {"enabled": True})
    monkeypatch.setattr(agent, "_legacy_active", lambda project: False)
    monkeypatch.setattr(agent, "_updater", updater)
    assert agent.tick(tmp_path)["state"] == "installed"


def test_direct_entry_reexec_holds_shared_lease_across_processes(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(agent.__file__, scripts / "install_update_agent.py")
    (scripts / "sputnik_update.py").write_text(
        "import fcntl, json, os, sys\n"
        "from pathlib import Path\n"
        "fd = int(os.environ['SPUTNIK_UPDATE_LOCK_FD'])\n"
        "p = Path(__file__).resolve().parents[1]\n"
        "assert os.path.samestat(os.fstat(fd), (p/'logs/.sputnik-runtime.lock').stat())\n"
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "with (p/'calls').open('a') as stream: print(sys.argv[1], file=stream)\n"
        "print(json.dumps({'ok': True}))\n"
    )
    script = tmp_path / "entry.py"
    script.write_text(
        "from scripts import install_update_agent as agent\n"
        "agent._legacy_active = lambda project: False\n"
        "agent.guard_python_entry(__file__)\n"
        "import os, sys\n"
        "print(os.getpid(), flush=True)\n"
        "sys.stdin.readline()\n"
    )
    process = subprocess.Popen([sys.executable, "-B", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([process.stdout], [], [], 10)[0], "Служба не запустилась"
        assert int(process.stdout.readline()) == process.pid
        with (tmp_path / "logs/.sputnik-runtime.lock").open("rb") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _, error = process.communicate(input="done\n", timeout=10)
        assert process.returncode == 0, error
        assert (tmp_path / "calls").read_text().splitlines() == ["recover", "activate"]
        with (tmp_path / "logs/.sputnik-runtime.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


@pytest.mark.skipif(sys.platform != "darwin", reason="Вход через .app требует macOS")
def test_native_launcher_reopens_under_shared_lease(tmp_path):
    project = tmp_path / "Спутник test"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(agent.__file__, scripts / "install_update_agent.py")
    (scripts / "sputnik_update.py").write_text("print('{\"ok\":true}')\n")
    launcher = project / agent.LAUNCHER
    launcher.parent.mkdir(parents=True)
    python = project / ".venv/bin/python3"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    header = (agent.PROJECT / agent.LAUNCHER).read_text().split("compact_log() {", 1)[0]
    launcher.write_text(header + '''
"$PROJECT_DIR/.venv/bin/python3" -I - <<'PYTHON'
import fcntl
with open("logs/.sputnik-runtime.lock", "rb") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("shared lease held")
    else:
        raise SystemExit("launcher lost its lease")
PYTHON
''')
    result = subprocess.run(["/bin/bash", str(launcher)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "shared lease held"
