"""Ранняя защита изолированной приёмки; не импортирует приложение."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import socket
import sys


def install_network_guard(*, allow_loopback: bool = False) -> None:
    """Запрещает исходящие Python-сокеты/DNS ещё до импорта приложения.

    Это дополнительный барьер процесса, а не ОС-песочница для произвольных
    исполняемых файлов. Приёмка не загружает MCP, ключи и рабочие навыки.
    """
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo

    def allowed(address):
        if not isinstance(address, tuple):
            return True  # Unix socket не отправляет данные в интернет.
        if not allow_loopback:
            return False
        host = str(address[0]).strip("[]").lower()
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def guarded_connect(sock, address):
        if not allowed(address):
            raise OSError("Исходящая сеть отключена в изолированной проверке")
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        if not allowed(address):
            raise OSError("Исходящая сеть отключена в изолированной проверке")
        return original_connect_ex(sock, address)

    def guarded_dns(host, *args, **kwargs):
        if host is not None and not allowed((host, 0)):
            raise socket.gaierror("DNS отключён в изолированной проверке")
        return original_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    socket.getaddrinfo = guarded_dns


def enter_acceptance(snapshot: Path, persistence_keys) -> None:
    """Внутренние режимы launcher допустимы только внутри готовой копии."""
    required = ("JARVIS_OWNER_ACCEPTANCE_ROOT", "JARVIS_OWNER_ACCEPTANCE_SNAPSHOT")
    if os.environ.get("JARVIS_OWNER_ACCEPTANCE") != "1" or any(not os.environ.get(k) for k in required):
        raise RuntimeError("Внутренний режим требует изолированный профиль приёмки")
    root = Path(os.environ[required[0]]).resolve(strict=True)
    expected = Path(os.environ[required[1]]).resolve(strict=True)
    if snapshot.resolve() != expected or not expected.is_relative_to(root):
        raise RuntimeError("Приложение приёмки находится вне временного корня")
    if os.environ.get("PYTHON_DOTENV_DISABLED") != "1" or os.environ.get("EMBEDDED_MODEL") != "0":
        raise RuntimeError("Рабочее окружение или модель не отключены")
    for key in persistence_keys:
        if not os.environ.get(key) or not Path(os.environ[key]).resolve().is_relative_to(root):
            raise RuntimeError("Хранилище приёмки выходит за временный корень")
    install_network_guard()

    def audit(event, args):
        paths = []
        if event == "open":
            path, _mode, flags = args
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                paths = [path]
        elif event in {"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.rename", "os.symlink", "os.link", "os.truncate"}:
            paths = args[:2]
        for path in paths:
            if isinstance(path, (str, bytes, os.PathLike)):
                target = Path(os.fsdecode(path)).resolve()
                if target != Path(os.devnull) and not target.is_relative_to(root):
                    raise PermissionError("Запись за пределы временного профиля запрещена")

    sys.addaudithook(audit)
