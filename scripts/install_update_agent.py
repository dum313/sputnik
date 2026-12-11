"""Периодические обновления для одного локального профиля Спутника на Mac."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
LABEL = "local.sputnik.updates"
INTERVAL = 3600
LAUNCHER = "Джарвис.app/Contents/Resources/Джарвис.command"
LEASE_ENV = "SPUTNIK_START_LEASE"


class AgentError(RuntimeError):
    pass


def _definition(project):
    return {
        "Label": LABEL,
        "ProgramArguments": [str(project / ".venv/bin/python3"), "-I",
                             str(project / "scripts/install_update_agent.py"), "tick"],
        "RunAtLoad": True,
        "StartInterval": INTERVAL,
        "ProcessType": "Background",
    }


def _plist():
    return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def _read(path):
    if path.is_symlink():
        raise AgentError("Имя агента обновлений занято ссылкой.")
    try:
        with path.open("rb") as stream:
            return plistlib.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, plistlib.InvalidFileException) as exc:
        raise AgentError("Параметры агента обновлений недоступны.") from exc


def status(project=PROJECT):
    saved = _read(_plist())
    enabled = saved == _definition(Path(project).resolve())
    return {"enabled": enabled, "bound_elsewhere": saved is not None and not enabled,
            "interval_seconds": INTERVAL}


@contextmanager
def _lockfile(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise AgentError("Файл блокировки недоступен.")
        yield fd
    finally:
        os.close(fd)


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, timeout=25).returncode


def configure(project, enable):
    if sys.platform != "darwin":
        raise AgentError("Фоновая установка доступна на Mac.")
    project = Path(project).resolve()
    path = _plist()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    service = domain + "/" + LABEL
    with _lockfile(path.with_suffix(".lock")) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = status(project)
        if current["bound_elsewhere"]:
            raise AgentError("Сначала отключите обновления в другой установленной копии Спутника.")
        loaded = _launchctl("print", service) == 0
        if loaded and not current["enabled"]:
            raise AgentError("Имя агента уже используется другим процессом.")
        if enable:
            if not (project / ".venv/bin/python3").is_file():
                raise AgentError("Сначала откройте Спутник для подготовки Python.")
            new = not current["enabled"]
            if new:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                    temp_path = Path(temp.name)
                    try:
                        plistlib.dump(_definition(project), temp)
                        temp.flush()
                        os.fsync(temp.fileno())
                        os.replace(temp_path, path)
                    finally:
                        temp_path.unlink(missing_ok=True)
            if not loaded and (_launchctl("enable", service) or _launchctl("bootstrap", domain, str(path))):
                if new:
                    path.unlink(missing_ok=True)
                raise AgentError("macOS не зарегистрировала фоновую проверку обновлений.")
        elif current["enabled"]:
            if loaded and _launchctl("bootout", service):
                raise AgentError("Не удалось отключить фоновую проверку.")
            path.unlink()
        return status(project)


def _updater(project, action, runtime=None):
    # Этот интерпретатор прошёл проверку при первом старте; -I исключает PYTHONPATH.
    inherited, environment = (), os.environ.copy()
    environment.pop("SPUTNIK_UPDATE_LOCK_FD", None)
    if runtime is not None:
        inherited = (runtime,)
        environment["SPUTNIK_UPDATE_LOCK_FD"] = str(runtime)
    result = subprocess.run([sys.executable, "-I", str(project / "scripts/sputnik_update.py"), action],
                            capture_output=True, timeout=600, env=environment, pass_fds=inherited)
    try:
        data = json.loads(result.stdout)
    except (UnicodeError, ValueError):
        data = {}
    if result.returncode or data.get("ok") is not True:
        raise AgentError(data.get("message") or "Не удалось проверить или применить обновление.")
    return data


def _legacy_active(project):
    # У уже запущенной старой версии ещё нет разделяемой блокировки.
    marker = project / "logs/.jarvis-launch.lock/pid"
    try:
        pid = int(marker.read_text())
        if pid > 0:
            os.kill(pid, 0)
            return True
    except (FileNotFoundError, ProcessLookupError, ValueError):
        pass
    if sys.platform != "darwin":
        return False
    result = subprocess.run(["/usr/sbin/lsof", "-nP", "-iTCP:5050", "-sTCP:LISTEN", "-t"],
                            capture_output=True, timeout=5)
    if result.returncode not in (0, 1):
        raise AgentError("Не удалось проверить, закрыт ли Спутник.")
    return bool(result.stdout.strip())


@contextmanager
def _session(project, *, idle=False, rollback=False):
    """Код меняется исключительно до старта читателей или после их завершения."""
    folder = project / "logs"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise AgentError("Папка блокировки обновлений должна быть локальным каталогом.")
    with _lockfile(folder / ".sputnik-runtime.lock") as runtime:
        with _lockfile(folder / ".sputnik-start.lock") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            exclusive = True
            try:
                fcntl.flock(runtime, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    fcntl.flock(runtime, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    exclusive = False
                except BlockingIOError:
                    # Процесс с журналом пережил своего родителя. Дождаться конца
                    # замены и проверить восстановление перед новым читателем.
                    fcntl.flock(runtime, fcntl.LOCK_EX)
            available = exclusive and not _legacy_active(project)
            if available:
                # Незавершённая транзакция всегда восстанавливается офлайн.
                _updater(project, "recover", runtime)
                try:
                    result = _updater(project, "rollback" if rollback else "activate", runtime)
                except AgentError as exc:
                    _updater(project, "recover", runtime)
                    if idle or rollback:
                        raise
                    print("Обновление отложено. " + str(exc), file=sys.stderr)
                    result = {"changed": False}
            else:
                if rollback:
                    raise AgentError("Закройте Спутник перед откатом.")
                result = {"ok": True, "state": "in_use", "changed": False}
            if not idle:
                fcntl.flock(runtime, fcntl.LOCK_SH)
        yield runtime, result


def _handoff(project, arguments, executable):
    with _session(project) as (runtime, _):
        os.set_inheritable(runtime, True)
        marker = f"{os.getpid()}:{runtime}"
        os.execve(executable, arguments, {**os.environ, LEASE_ENV: marker})


def guard_python_entry(script):
    """Удерживает текущую версию также при прямом запуске API и службы выделения."""
    project = Path(script).resolve().parent
    marker = os.environ.pop(LEASE_ENV, "").split(":")
    if len(marker) == 2 and marker[0] == str(os.getpid()) and marker[1].isdigit():
        fd = int(marker[1])
        try:
            inherited = os.path.samestat(os.fstat(fd), (project / "logs/.sputnik-runtime.lock").stat())
        except (OSError, OverflowError):
            inherited = False
        if inherited:
            os.set_inheritable(fd, False)
            return
    _handoff(project, [sys.executable, *sys.orig_argv[1:]], sys.executable)


def tick(project):
    if not status(project)["enabled"]:
        raise AgentError("Фоновая установка для этой копии выключена.")
    # Загрузка идёт независимо от работы программы; открытая вкладка не блокирует сеть.
    try:
        staged = _updater(project, "sync")
    except AgentError:
        # Уже проверенный пакет можно установить и без сети.
        with _session(project, idle=True) as (_, result):
            if result.get("changed"):
                return result
        raise
    with _session(project, idle=True) as (_, result):
        return result if result.get("changed") else staged


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("enable", "disable", "status", "tick", "launch", "rollback"))
    action = parser.parse_args(argv).action
    try:
        if action == "launch":
            _handoff(PROJECT, ["/bin/bash", str(PROJECT / LAUNCHER)], "/bin/bash")
        elif action == "tick":
            data = tick(PROJECT)
        elif action == "rollback":
            with _session(PROJECT, idle=True, rollback=True) as (_, data):
                pass
        elif action == "status":
            data = status(PROJECT)
        else:
            data = configure(PROJECT, action == "enable")
        print(json.dumps({"ok": True, **data}, ensure_ascii=False))
        return 0
    except (OSError, subprocess.SubprocessError, AgentError) as exc:
        message = str(exc) if isinstance(exc, AgentError) else "Служба обновлений macOS недоступна."
        print(json.dumps({"ok": False, "message": message}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
