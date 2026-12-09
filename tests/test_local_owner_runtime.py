"""Постоянный owner launcher не меняет профиль и не открывает платные каналы."""

import builtins
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import socket
import stat
from types import SimpleNamespace

import pytest

from scripts import run_local_owner as owner
from scripts import owner_price_reads as price_gate_module
from scripts.owner_runtime_hook import sitecustomize as hook
from scripts.run_owner_acceptance import SECRET_ENV_KEYS


def test_build_env_чистый_не_читает_файлы_и_не_меняет_профиль(tmp_path, monkeypatch):
    current = {
        "HOME": "/synthetic/home", "PATH": "/synthetic/bin", "LANG": "ru_RU.UTF-8",
        "PYTHONPATH": "/untrusted/imports", "MODE": "cloud", "PYTHON_DOTENV_DISABLED": "1",
        "JARVIS_DB_FILE": "/old-acceptance/profile.db", "SKILLS_DIR": "/old-acceptance/skills",
        "EMBEDDED_MODEL": "0", "WHISPER_PYTHON": "/synthetic/whisper/bin/python",
        "HF_HOME": "/synthetic/model-cache", "UNRECOGNIZED_SECRET": "synthetic-secret",
        **{key: "synthetic-secret" for key in SECRET_ENV_KEYS},
    }
    original = dict(current)
    monkeypatch.setattr(builtins, "open", lambda *_a, **_k: pytest.fail("build_env read a file"))
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: pytest.fail("build_env read .env"))
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_k: pytest.fail("build_env changed profile"))
    env = owner.build_owner_env(tmp_path, current)

    assert current == original
    assert env["MODE"] == "offline" and env["EMBEDDED_MODEL"] == "0"
    assert env["WHISPER_PYTHON"] == current["WHISPER_PYTHON"]
    assert env["HF_HOME"] == current["HF_HOME"]
    assert "PYTHON_DOTENV_DISABLED" not in env
    assert "JARVIS_DB_FILE" not in env and "SKILLS_DIR" not in env
    assert "UNRECOGNIZED_SECRET" not in env
    assert all(env[key] == "" for key in SECRET_ENV_KEYS)
    assert env["DIARY_RETAIN_DAYS"] == env["BACKUPS_KEEP"] == "0"
    assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1"
    assert env["JARVIS_TEST_NO_NETWORK"] == "1"
    assert env["JARVIS_OWNER_PROJECT"] == str(tmp_path)
    assert env["PYTHONPATH"] == str(tmp_path / "scripts/owner_runtime_hook")
    assert env["MCP_CONFIG_FILE"] == ""
    for key in ("GOOGLE_CALENDAR_CREDENTIALS_FILE", "GOOGLE_CALENDAR_TOKEN_FILE"):
        assert Path(env[key]).is_relative_to(tmp_path / "data/local.nosync/disabled")
    assert all(env[key] == "" for key in ("HTTP_PROXY", "https_proxy", "ALL_PROXY", "no_proxy"))


def _safe_existing_marker(root, *, pid=1234, overrides=None):
    started = datetime.now().replace(microsecond=0) - timedelta(seconds=3)
    identity = started.strftime("%a %b %d %H:%M:%S %Y")
    marker = {
        "pid": pid, "guard_active": True, "mode": "offline",
        "automatic_media_deletion": False, "public_prices_enabled": True,
        "backup_rotation_deletion": False, "scheduler_state": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    marker.update(overrides or {})
    path = root / "logs/owner-runtime-state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker)); path.chmod(0o600)
    return identity, path, marker


@pytest.mark.parametrize("reuse_only", [False, True])
def test_запущенный_подтверждённый_сервер_переиспользуется_без_exec(tmp_path, monkeypatch, reuse_only):
    identity, _path, _marker = _safe_existing_marker(tmp_path)
    monkeypatch.setattr(owner, "_confirmed_server", lambda root: (1234, identity))
    monkeypatch.setattr(owner.os, "execve", lambda *_a: pytest.fail("second app process"))
    monkeypatch.setattr(owner.os, "chdir", lambda *_a: pytest.fail("reused process changes cwd"))
    assert owner.run_owner(tmp_path, {}, reuse_only=reuse_only) == 0
    assert not (tmp_path / "data").exists()


def test_проверка_переиспользования_не_запускает_сервер_на_свободном_порту(monkeypatch):
    monkeypatch.setattr(owner, "_confirmed_server", lambda _root: None)
    monkeypatch.setattr(owner.os, "execve", lambda *_args: pytest.fail("unexpected server launch"))
    assert owner.main(["--reuse-only"]) == 3


@pytest.mark.parametrize("bad_marker", [
    "missing", "different-pid", "guard-off", "cloud", "deletion", "public-off",
    "backup-deletion", "paused", "bool-scheduler", "string-guard", "old-time",
    "future-time", "naive-time", "invalid-json", "permissions", "oversized", "symlink",
])
def test_неподтверждённый_безопасный_профиль_не_переиспользуется(tmp_path, monkeypatch, bad_marker):
    identity, path, marker = _safe_existing_marker(tmp_path)
    if bad_marker == "different-pid": marker["pid"] = 9999
    if bad_marker == "guard-off": marker["guard_active"] = False
    if bad_marker == "cloud": marker["mode"] = "cloud"
    if bad_marker == "deletion": marker["automatic_media_deletion"] = True
    if bad_marker == "public-off": marker["public_prices_enabled"] = False
    if bad_marker == "backup-deletion": marker["backup_rotation_deletion"] = True
    if bad_marker == "paused": marker["scheduler_state"] = 2
    if bad_marker == "bool-scheduler": marker["scheduler_state"] = True
    if bad_marker == "string-guard": marker["guard_active"] = "true"
    if bad_marker == "old-time": marker["updated_at"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    if bad_marker == "future-time": marker["updated_at"] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    if bad_marker == "naive-time": marker["updated_at"] = datetime.now().isoformat()
    path.write_text(json.dumps(marker))
    if bad_marker == "missing": path.unlink()
    if bad_marker == "invalid-json": path.write_text("{invalid marker")
    if bad_marker == "permissions": path.chmod(0o644)
    if bad_marker == "oversized": path.write_text(" " * 65537)
    if bad_marker == "symlink":
        target = tmp_path / "synthetic-marker.json"
        path.rename(target); path.symlink_to(target)
    monkeypatch.setattr(owner, "_confirmed_server", lambda _root: (1234, identity))
    monkeypatch.setattr(owner.os, "execve", lambda *_a: pytest.fail("unsafe existing profile bypassed"))
    monkeypatch.setattr(owner.os, "kill", lambda *_a: pytest.fail("existing process must not be stopped"))
    with pytest.raises(RuntimeError, match="безопасный профиль не подтверждён.*штатно остановите"):
        owner.run_owner(tmp_path, {})


def test_marker_до_старта_того_же_pid_отклоняется_даже_при_новой_дате_файла(tmp_path):
    identity, path, marker = _safe_existing_marker(tmp_path)
    marker["updated_at"] = (owner._local_process_started(identity) - timedelta(seconds=1)).isoformat()
    path.write_text(json.dumps(marker))
    assert not owner._existing_owner_is_safe(tmp_path, 1234, identity)


def test_чужой_порт_не_ведёт_к_exec_или_остановке(tmp_path, monkeypatch):
    def rejected(_root):
        raise RuntimeError("unconfirmed listener")
    monkeypatch.setattr(owner, "_confirmed_server", rejected)
    monkeypatch.setattr(owner.os, "execve", lambda *_a: pytest.fail("foreign listener bypass"))
    with pytest.raises(RuntimeError, match="unconfirmed"):
        owner.run_owner(tmp_path, {})


def test_exec_сохраняет_обычный_app_argv_и_безопасный_env(tmp_path, monkeypatch):
    python = tmp_path / ".venv/bin/python3"
    python.parent.mkdir(parents=True); python.touch()
    (tmp_path / "app.py").write_text("# synthetic; never executed")
    monkeypatch.setattr(owner, "_confirmed_server", lambda _root: None)
    calls = []
    monkeypatch.setattr(owner.os, "chdir", lambda path: calls.append(("cwd", path)))
    monkeypatch.setattr(owner.os, "execve", lambda exe, argv, env: calls.append(("exec", exe, argv, env)))
    assert owner.run_owner(tmp_path, {"HOME": "/synthetic/home", "OPENAI_API_KEY": "synthetic"}) == 0
    assert calls[0] == ("cwd", tmp_path)
    assert calls[1][1:3] == (str(python), [str(python), "app.py"])
    env = calls[1][3]
    assert env["OPENAI_API_KEY"] == "" and env["MODE"] == "offline"
    assert env["JARVIS_OWNER_RUNTIME"] == "1"
    assert "PYTHON_DOTENV_DISABLED" not in env


def test_случайные_google_данные_в_disabled_не_читаются(tmp_path, monkeypatch):
    env = owner.build_owner_env(tmp_path, {})
    token = Path(env["GOOGLE_CALENDAR_TOKEN_FILE"])
    token.parent.mkdir(parents=True); token.write_text("synthetic; never read")
    monkeypatch.setattr(owner, "_confirmed_server", lambda _root: None)
    monkeypatch.setattr(owner.os, "execve", lambda *_a: pytest.fail("unexpected OAuth path accepted"))
    with pytest.raises(RuntimeError, match="обнаружены файлы"):
        owner.run_owner(tmp_path, {})


@pytest.fixture
def installed_runtime(tmp_path, monkeypatch):
    calls = []

    class FakeSocket:
        type = socket.SOCK_STREAM
        def connect(self, address):
            calls.append(("connect", address)); return 0
        def connect_ex(self, address):
            calls.append(("connect_ex", address)); return 0
        def sendto(self, *args):
            calls.append(("sendto", args[-1])); return len(args[0])

    def dns(host, port, *_args, **_kwargs):
        calls.append(("dns", host))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    fake_socket = SimpleNamespace(
        socket=FakeSocket, getaddrinfo=dns, AF_INET=socket.AF_INET,
        AF_INET6=socket.AF_INET6, SOCK_STREAM=socket.SOCK_STREAM,
        gaierror=socket.gaierror,
    )
    monkeypatch.setattr(price_gate_module, "socket", fake_socket)
    policy_path = Path(__file__).resolve().parents[1] / "web_policy.py"
    spec = importlib.util.spec_from_file_location("owner_hook_policy_copy", policy_path)
    policy = importlib.util.module_from_spec(spec); spec.loader.exec_module(policy)
    policy.socket = fake_socket
    config = SimpleNamespace(MODE="offline", LOCAL_MODEL="synthetic-local-model")
    collector_calls = []

    def collect():
        hostname, ips = policy.validate_url("https://developer.example/project")
        session = SimpleNamespace(headers={}, auth=None)
        session.get = lambda *_a, **_k: fake_socket.socket().connect((ips[0], 443))
        policy._guarded_single_get(session, "https://developer.example/project", hostname, ips)
        collector_calls.append(True)
        return {"ok": True}

    prices = SimpleNamespace(собрать=collect)
    modules = {"config": config, "prices": prices, "web_policy": policy,
               "apscheduler.events": SimpleNamespace(EVENT_JOB_EXECUTED=4096, EVENT_JOB_ERROR=8192)}
    imports = []

    def loader(name):
        # Даже до импорта APScheduler уже действует ранний запрет egress.
        with pytest.raises(OSError):
            fake_socket.socket().connect(("93.184.216.34", 443))
        imports.append(name)
        return modules[name]

    def _обновить_цены_safe():
        pass

    class Scheduler:
        state = 0
        def __init__(self):
            self.listeners = []; self.start_kwargs = None
        def get_jobs(self):
            return [SimpleNamespace(func=_обновить_цены_safe,
                                    next_run_time=datetime(2026, 10, 27, 5, tzinfo=timezone.utc)),
                    SimpleNamespace(func=lambda: None, id="private-client-title")]
        def add_listener(self, callback, mask):
            self.listeners.append((callback, mask))
        def start(self, *args, **kwargs):
            self.start_kwargs = kwargs; self.state = 1; return "running"

    monkeypatch.setenv("DIARY_RETAIN_DAYS", "0"); monkeypatch.setenv("BACKUPS_KEEP", "0")
    for key in owner._DISABLED_SECRET_ENV:
        monkeypatch.setenv(key, "")
    state = hook.install_owner_runtime(tmp_path, socket_module=fake_socket,
                                       scheduler_class=Scheduler, loader=loader)
    return SimpleNamespace(root=tmp_path, socket=fake_socket, state=state, Scheduler=Scheduler,
                           config=config, prices=prices, policy=policy, imports=imports,
                           calls=calls, collector_calls=collector_calls)


def test_hook_ставит_ранний_барьер_и_запускает_публичные_цены(installed_runtime):
    r = installed_runtime
    assert r.imports == ["apscheduler.events"]
    with pytest.raises(OSError):
        r.socket.socket().connect(("93.184.216.34", 443))
    scheduler = r.Scheduler()
    assert scheduler.start(paused=True) == "running"
    assert scheduler.start_kwargs == {"paused": False}
    assert r.prices.собрать() == {"ok": True}
    assert r.collector_calls == [True]
    with pytest.raises(OSError):
        r.socket.socket().connect(("93.184.216.34", 443))
    data = json.loads(r.state.path.read_text())
    assert data["guard_active"] and data["public_prices_enabled"]
    assert data["scheduler_state"] == 1 and data["job_count"] == 2
    assert data["model"] == "synthetic-local-model"
    assert data["price_next_run_at"] == "2026-10-27T05:00:00+00:00"
    assert data["automatic_media_deletion"] is False
    assert stat.S_IMODE(r.state.path.stat().st_mode) == 0o600
    assert list(r.state.path.parent.glob(".owner-runtime-*")) == []


def test_метаданные_minutejobs_не_содержат_args_или_ошибки_пользователя(installed_runtime):
    r = installed_runtime
    scheduler = r.Scheduler(); scheduler.start()
    callback, mask = scheduler.listeners[0]
    assert mask == 4096 | 8192
    callback(SimpleNamespace(job_id="day-dispatcher", code=4096, exception=None,
                             args=["private-client-title"], retval="private-client-title"))
    callback(SimpleNamespace(job_id="outbox-reconciler", code=8192,
                             exception=RuntimeError("private-client-title")))
    callback(SimpleNamespace(job_id="private-client-title", code=8192,
                             exception=RuntimeError("private-client-title")))
    text = r.state.path.read_text(); data = json.loads(text)
    assert "private-client-title" not in text
    assert data["minute_jobs"]["day-dispatcher"]["success_count"] == 1
    stats = data["minute_jobs"]["outbox-reconciler"]
    assert stats["error_count"] == 1 and stats["last_exception_class"] == "RuntimeError"
    assert stats["last_at"]


@pytest.mark.parametrize("unsafe", ["cloud", "delete", "backup-delete", "secret"])
def test_защитные_настройки_проверяются_до_старта_jobs(installed_runtime, monkeypatch, unsafe):
    r = installed_runtime
    if unsafe == "cloud": r.config.MODE = "cloud"
    if unsafe == "delete": monkeypatch.setenv("DIARY_RETAIN_DAYS", "30")
    if unsafe == "backup-delete": monkeypatch.setenv("BACKUPS_KEEP", "14")
    if unsafe == "secret": monkeypatch.setenv("OPENAI_API_KEY", "synthetic-never-used")
    scheduler = r.Scheduler()
    with pytest.raises(RuntimeError):
        scheduler.start()
    assert scheduler.state == 0 and scheduler.listeners == []


def test_ошибка_ранней_установки_останавливает_python_а_не_продолжает_app(monkeypatch):
    monkeypatch.setenv("JARVIS_OWNER_RUNTIME", "1")
    monkeypatch.setenv("JARVIS_OWNER_PROJECT", "/synthetic/project")
    def broken(_root):
        raise RuntimeError("synthetic secret should not be printed")
    monkeypatch.setattr(hook, "install_owner_runtime", broken)
    messages = []
    monkeypatch.setattr(hook.os, "write", lambda fd, text: messages.append((fd, text)))
    monkeypatch.setattr(hook.os, "_exit", lambda code: (_ for _ in ()).throw(SystemExit(code)))
    with pytest.raises(SystemExit) as exc:
        hook._activate_from_environment()
    assert exc.value.code == 78
    assert messages and b"synthetic secret" not in messages[0][1]


def test_обычный_import_hook_не_читает_config_и_не_запускает_app(monkeypatch):
    monkeypatch.delenv("JARVIS_OWNER_RUNTIME", raising=False)
    monkeypatch.setattr(hook, "install_owner_runtime", lambda *_a: pytest.fail("hook auto-installed"))
    hook._activate_from_environment()
