#!/usr/bin/env python3
"""Проверка принадлежности локального сервера и безопасная остановка.

Только стандартная библиотека; импорт не читает .env и не запускает приложение.
Порт и HTTP 200 сами по себе не подтверждают принадлежность процесса.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import time
from urllib import error, request


class LifecycleError(RuntimeError):
    pass


def _capture(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, timeout=3, check=False)


def listeners(port: int) -> list[int]:
    result = _capture(["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"])
    if result.returncode not in (0, 1):
        raise LifecycleError("Не удалось проверить порт; процессы и блокировки не изменены")
    return sorted({int(line) for line in result.stdout.splitlines() if line.strip().isdigit()})


def _trusted_python_executables(project: Path) -> tuple[set[str], set[str]]:
    """Только Python этого venv и его настоящий macOS Framework executable.

    Framework Python после запуска через bin/python3 может показать в ps
    Resources/Python.app/.../Python. Кандидат выводится из разрешённого venv,
    а не принимается по имени Python или произвольному *.framework пути.
    """
    venv_paths = {str(project / ".venv" / name) for name in ("bin/python3", "bin/python")}
    derived = set()
    for value in venv_paths:
        path = Path(value)
        if not path.is_file():
            continue
        resolved = path.resolve()
        derived.add(str(resolved))
        version = resolved.parent.parent
        if (resolved.parent.name == "bin" and version.parent.name == "Versions"
                and version.parent.parent.name == "Python.framework"):
            application = version / "Resources/Python.app/Contents/MacOS/Python"
            if application.is_file() and application.resolve().is_relative_to(version.resolve()):
                derived.add(str(application.resolve()))
    return venv_paths, derived


def _mapped_python_matches(pid: int, trusted: set[str]) -> bool:
    mapped = _capture(["/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "txt", "-Fn"])
    if mapped.returncode:
        return False
    return any(str(Path(line[1:]).resolve()) in trusted
               for line in mapped.stdout.splitlines() if line.startswith("n"))


def process_identity(pid: int, project: Path) -> str:
    cwd = _capture(["/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
    paths = [line[1:] for line in cwd.stdout.splitlines() if line.startswith("n")]
    if cwd.returncode or len(paths) != 1 or Path(paths[0]).resolve() != project.resolve():
        raise LifecycleError("Процесс не принадлежит этой папке Джарвиса; остановка запрещена")
    command = _capture(["/bin/ps", "-p", str(pid), "-o", "args="])
    started = _capture(["/bin/ps", "-p", str(pid), "-o", "lstart="])
    raw_command = command.stdout.strip()
    # ps не сохраняет shell quoting. В пути проекта есть пробелы, поэтому
    # shlex.split(ps args) ошибочно разрезал бы имя самого Python.
    venv_paths, derived = _trusted_python_executables(project)
    executables = venv_paths | derived | {"python3", "python"}
    executable = next((candidate for candidate in sorted(executables, key=len, reverse=True)
                       if raw_command.startswith(candidate + " ")), "")
    script_arg = raw_command[len(executable) + 1:].strip() if executable else ""
    if (command.returncode or started.returncode or not started.stdout.strip() or not script_arg):
        raise LifecycleError("Не удалось подтвердить Python-процесс Джарвиса")
    if script_arg not in ("app.py", "jarvis_ui.py", str(project / "app.py"), str(project / "jarvis_ui.py")):
        raise LifecycleError("Порт занимает другая программа; остановка запрещена")
    if executable not in venv_paths and not _mapped_python_matches(pid, derived):
        raise LifecycleError("Бинарный файл Python не принадлежит окружению проекта; остановка запрещена")
    return started.stdout.strip()


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def health_is_jarvis(port: int) -> bool:
    # Без proxy из shell и без redirect на внешний адрес.
    opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())
    try:
        response = opener.open(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
    except error.HTTPError as exc:
        response = exc  # старый Джарвис может честно вернуть degraded 503
    except (OSError, error.URLError):
        return False
    try:
        with response:
            if response.status not in (200, 503):
                return False
            payload = response.read(65537)
        if len(payload) > 65536:
            return False
        data = json.loads(payload)
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("service") == "jarvis" and data.get("status") == "running":
        return True
    # Совместимость с уже работающим процессом до owner-auth. Признак
    # принимается только вместе с независимой cwd/command/starttime проверкой.
    components = data.get("components")
    return bool(data.get("identity") == "Универсальный личный агент"
                and isinstance(data.get("ok"), bool)
                and data.get("overall") in {"ready", "starting", "degraded", "error"}
                and isinstance(components, list)
                and any(isinstance(item, dict) and item.get("id") == "server"
                        and item.get("detail") == f"127.0.0.1:{port}" for item in components))


def confirmed_server(port: int, project: Path, expected_pid: int | None = None):
    pids = listeners(port)
    if not pids:
        return None
    if len(pids) != 1 or (expected_pid is not None and pids[0] != expected_pid):
        raise LifecycleError("Порт занят неподтверждённым процессом; ничего не остановлено")
    pid = pids[0]
    identity = process_identity(pid, project)
    if not health_is_jarvis(port):
        raise LifecycleError("Ответ /api/health не подтверждает Джарвиса; ничего не остановлено")
    if listeners(port) != [pid] or process_identity(pid, project) != identity:
        raise LifecycleError("Процесс изменился во время проверки; ничего не остановлено")
    return pid, identity


def stop_server(port: int, project: Path) -> bool:
    server = confirmed_server(port, project)
    if server is None:
        return False
    pid, identity = server
    os.kill(pid, signal.SIGTERM)
    for _ in range(40):
        time.sleep(0.25)
        current = listeners(port)
        if not current:
            return True
        if current != [pid]:
            raise LifecycleError("Порт занял другой процесс; он не будет остановлен")
    if process_identity(pid, project) != identity or listeners(port) != [pid]:
        raise LifecycleError("Принадлежность процесса изменилась; принудительная остановка запрещена")
    os.kill(pid, signal.SIGKILL)
    for _ in range(8):
        time.sleep(0.25)
        if not listeners(port):
            return True
    raise LifecycleError("Порт остаётся занят; завершение не подтверждено")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "stop"))
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--port", type=int, default=5050)
    parser.add_argument("--expected-pid", type=int)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Неверный порт")
    try:
        if args.action == "status":
            return 0 if confirmed_server(args.port, args.project, args.expected_pid) else 3
        stopped = stop_server(args.port, args.project)
        print("✓ Сервер Джарвиса остановлен: порт свободен." if stopped
              else "· Порт свободен. Запуск в Terminal и его блокировки не изменены.")
        return 0
    except (LifecycleError, OSError, subprocess.SubprocessError) as exc:
        # Сырые args/cwd/HTTP payload не печатаются: в них могут быть секреты.
        print(str(exc) if isinstance(exc, LifecycleError) else "Не удалось подтвердить состояние процесса; ничего не очищено")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
