"""Доставка интерфейса привязанному телефону через приватный сокет процесса кабинета."""
from __future__ import annotations

from contextlib import closing
import fcntl
import hashlib
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import socket
import stat
import threading
from urllib.parse import unquote

from mobile_companion import MobileError
from scripts.package_clean_app import FILES

PREFIX = "/v1/cabinet"
ASSETS = frozenset("/" + name.removeprefix("interface/") for name in FILES if name.startswith("interface/"))
BODY_LIMIT = 128 * 1024 * 1024
CHUNK = 64 * 1024


def _socket_path(project):
    # AF_UNIX на macOS ограничивает длину пути, в том числе для папок iCloud.
    identity = hashlib.sha256(os.fsencode(Path(project).resolve())).hexdigest()[:24]
    directory = Path("/tmp") / f"sputnik-cabinet-{os.getuid()}-{identity}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise MobileError("Проверьте права локального канала кабинета.", 503)
    return directory / "owner.sock"


def _allowed(target):
    if not target.startswith("/") or target.startswith("//") or "#" in target or len(target) > 16384:
        return False
    raw = target.partition("?")[0]
    path = unquote(raw)
    if ("\\" in path or "%" in path or "//" in path or any(ord(char) < 32 for char in path)
            or any(part in {".", ".."} for part in path.split("/"))):
        return False
    # Изменять список привязанных устройств можно в окне на самом Mac.
    if path == "/api/mobile" or path.startswith("/api/mobile/"):
        return False
    return path == "/" or path in ASSETS or path.startswith("/api/")


def _owner_app(app, project):
    from mobile_companion import _authorize, _folder, _state
    from werkzeug.wrappers import Response

    def application(environ, start_response):
        # Этот флаг WSGI устанавливается только на входе через AF_UNIX.
        target = environ.get("RAW_URI") or environ.get("PATH_INFO", "")
        if not _allowed(target):
            return Response(status=403)(environ, start_response)
        auth = environ.pop("HTTP_AUTHORIZATION", "")
        try:
            folder = _folder(project, create=False)
            if not folder or not auth.startswith("Bearer "):
                raise MobileError("Требуется привязка телефона.", 401)
            with _state(folder) as connection:
                _authorize(connection, auth[7:])
        except (OSError, ValueError):
            return Response(status=401)(environ, start_response)
        for key in ("HTTP_COOKIE", "HTTP_ORIGIN", "HTTP_X_JARVIS_TOKEN", "HTTP_FORWARDED"):
            environ.pop(key, None)
        port = os.environ.get("PORT", "5050")
        environ.update({"REMOTE_ADDR": "127.0.0.1", "HTTP_HOST": "127.0.0.1:" + port,
                        "SERVER_NAME": "127.0.0.1", "SERVER_PORT": port, "sputnik.paired_device": True})
        return app(environ, start_response)
    return application


class OwnerSocket:
    def __init__(self, server, path, lock_fd):
        self.server, self.path, self.lock_fd = server, path, lock_fd
        self.thread = threading.Thread(target=server.serve_forever, name="sputnik-mobile-cabinet", daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.path.unlink(missing_ok=True)
        os.close(self.lock_fd)


def start_owner_socket(app, project):
    from werkzeug.serving import make_server, WSGIRequestHandler

    class QuietHandler(WSGIRequestHandler):
        def log(self, *args, **kwargs):
            pass

    path = _socket_path(project)
    lock_fd = os.open(path.with_suffix(".lock"), os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(path) and not stat.S_ISSOCK(path.lstat().st_mode):
            raise MobileError("Локальный канал кабинета занят.", 503)
        # Привязываем сами: ошибка запуска дополнительного сокета не должна
        # завершать основной Flask-сервер через SystemExit из make_server.
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as bound:
            bound.bind(str(path))
            path.chmod(0o600)
            bound.listen(16)
            server = make_server("unix://" + str(path), 0, _owner_app(app, project), threaded=True,
                                 request_handler=QuietHandler, fd=bound.fileno())
        return OwnerSocket(server, path, lock_fd)
    except BaseException:
        os.close(lock_fd)
        raise


def _open(project):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(300)
        sock.connect(str(_socket_path(project)))
        return sock
    except BaseException:
        sock.close()
        raise


def _length(headers):
    lengths = headers.get_all("Content-Length", [])
    if headers.get("Transfer-Encoding") or len(lengths) > 1:
        raise MobileError("Неизвестная длина запроса.")
    if not lengths:
        return 0
    if not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 10:
        raise MobileError("Некорректная длина запроса.")
    size = int(lengths[0])
    if size > BODY_LIMIT:
        raise MobileError("Файл превышает лимит передачи с телефона.", 413)
    return size


def handle(handler, folder, token):
    from scripts.mobile_owner_process import connect_owner

    target = handler.path[len(PREFIX):]
    if not _allowed(target):
        raise MobileError("Эта операция доступна на самом Mac.", 403)
    size = _length(handler.headers)
    project = folder.parent
    headers = {"Authorization": "Bearer " + token, "Connection": "close", "Content-Length": str(size)}
    for key in ("Content-Type", "Accept", "Range", "If-Range"):
        if key in handler.headers:
            headers[key] = handler.headers[key]
    # HTTPConnection получает уже подключённый UNIX-сокет и не выбирает хост по URL.
    with closing(HTTPConnection("localhost", timeout=300)) as owner:
        owner.auto_open = False
        try:
            owner.sock = connect_owner(project, lambda: _open(project))
            owner.request(handler.command, target, headers=headers)
            left = size
            while left:
                data = handler.rfile.read(min(CHUNK, left))
                if not data:
                    raise MobileError("Передача файла прервана.")
                owner.send(data)
                left -= len(data)
            response = owner.getresponse()
        except MobileError:
            raise
        except (OSError, RuntimeError, HTTPException) as exc:
            raise MobileError("Кабинет недоступен. Откройте Спутник на Mac и повторите.", 503) from exc

        handler.send_response(response.status)
        for key in ("Content-Type", "Content-Length", "Content-Disposition", "Accept-Ranges", "Content-Range"):
            if value := response.getheader(key):
                handler.send_header(key, value)
        location = response.getheader("Location")
        if location and location.startswith("/") and _allowed(location):
            handler.send_header("Location", location)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command != "HEAD":
            try:
                while data := response.read(CHUNK):
                    handler.wfile.write(data)
            except (OSError, HTTPException):
                # Заголовки уже отправлены. Оборванное тело клиент распознает по длине.
                handler.close_connection = True
