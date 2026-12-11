"""Жизненный цикл локального кабинета, открытого с привязанного телефона."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import threading
import time

from scripts import launcher_lifecycle as lifecycle

LIFETIME_FD = "SPUTNIK_MOBILE_OWNER_FD"
START_TIMEOUT = 12
_GATE = threading.Lock()
_CHILDREN = {}
_OWNER_LOCK = threading.Lock()
_owner_channel = None
_desktop_adopted = False


class OwnerUnavailable(RuntimeError):
    pass


@dataclass
class _Child:
    process: subprocess.Popen
    channel: socket.socket


def _discard(project):
    child = _CHILDREN.pop(project, None)
    if child:
        child.channel.close()
    return child


def _spawn(project):
    python = project / ".venv/bin/python3"
    if not python.is_file():
        raise OwnerUnavailable("Сначала откройте Спутник на Mac для настройки кабинета.")
    parent, child = socket.socketpair()
    try:
        process = subprocess.Popen(
            [str(python), "-I", str(project / "scripts/run_local_owner.py"), "--mobile-fd", str(child.fileno())],
            cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            pass_fds=(child.fileno(),), start_new_session=True,
        )
        return _Child(process, parent)
    except BaseException:
        parent.close()
        raise
    finally:
        child.close()


def _try_connect(open_socket):
    try:
        return open_socket()
    except (FileNotFoundError, ConnectionRefusedError):
        return None
    except OSError as exc:
        raise OwnerUnavailable("Локальный канал кабинета на Mac недоступен.") from exc


def desktop_starting(project):
    try:
        pid = int((project / "logs/.jarvis-launch.lock/pid").read_text())
        if pid > 1:
            os.kill(pid, 0)
            return True
    except (FileNotFoundError, ProcessLookupError, ValueError):
        pass
    return False


def connect_owner(project, open_socket):
    project = Path(project).resolve()
    conn = _try_connect(open_socket)
    if conn is not None:
        return conn
    with _GATE:
        conn = _try_connect(open_socket)
        if conn is not None:
            return conn
        child = _CHILDREN.get(project)
        if child and child.process.poll() is not None:
            _discard(project)
            child = None
        if not child:
            try:
                existing = lifecycle.confirmed_server(5050, project)
            except (lifecycle.LifecycleError, OSError, subprocess.SubprocessError) as exc:
                raise OwnerUnavailable("На Mac порт кабинета занят или его владелец не подтверждён.") from exc
            if existing:
                raise OwnerUnavailable("Завершите открытый кабинет на Mac и откройте обновлённый Спутник.")
            if not desktop_starting(project):
                try:
                    child = _CHILDREN[project] = _spawn(project)
                except (OSError, subprocess.SubprocessError) as exc:
                    raise OwnerUnavailable("Не удалось запустить кабинет на Mac.") from exc
    until = time.monotonic() + START_TIMEOUT
    while time.monotonic() < until:
        conn = _try_connect(open_socket)
        if conn is not None:
            return conn
        if child and child.process.poll() not in (None, 0):
            raise OwnerUnavailable("Кабинет не запустился. Проверьте запуск Спутника на Mac.")
        time.sleep(0.15)
    raise OwnerUnavailable("Кабинет запускается на Mac. Повторите подключение через несколько секунд.")


def owns_background(project):
    """Настоящий незавершённый Popen без передачи управления кабинету на Mac."""
    with _GATE:
        child = _CHILDREN.get(Path(project).resolve())
        if not child or child.process.poll() is not None:
            return False
        try:
            return not select.select([child.channel], [], [], 0)[0]
        except OSError:
            return False


def release_owner(project):
    # EOF — сигнал только запущенному нами процессу. PID из файлов не используются.
    with _GATE:
        child = _discard(Path(project).resolve())
    if child and child.process.poll() is None:
        try:
            child.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass  # Переданный пользователю кабинет продолжает работу самостоятельно.


def monitor_parent():
    """Вызывается в app.py только у дочернего процесса с унаследованным AF_UNIX fd."""
    global _owner_channel
    value = os.environ.pop(LIFETIME_FD, "")
    if not value:
        return
    fd = int(value)
    os.set_inheritable(fd, False)
    channel = socket.socket(fileno=fd)
    if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
        channel.close()
        raise RuntimeError("Неверный канал запуска кабинета.")
    _owner_channel = channel

    def watch():
        try:
            while channel.recv(16):
                pass
        except OSError:
            pass
        with _OWNER_LOCK:
            if not _desktop_adopted:
                os.kill(os.getpid(), signal.SIGTERM)
            channel.close()

    threading.Thread(target=watch, name="sputnik-mobile-owner", daemon=True).start()


def adopt_desktop():
    """Верхнеуровневая навигация на Mac передаёт headless кабинет владельцу."""
    global _desktop_adopted
    with _OWNER_LOCK:
        if _owner_channel is not None and not _desktop_adopted:
            _desktop_adopted = True
            try:
                _owner_channel.sendall(b"A")
            except OSError:
                pass
