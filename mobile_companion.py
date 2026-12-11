"""Узкий HTTPS-интерфейс для привязанного Android. Состояние привязки остаётся на Mac."""
from __future__ import annotations

from contextlib import closing, contextmanager, suppress
from datetime import datetime
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import socket
from socketserver import ThreadingMixIn
import sqlite3
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlencode
import uuid

PORT = 5058
PAIR_SECONDS = 300
MAX_TEXT = 4000
MAX_BODY = 32768
_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                     "100.64.0.0/10", "127.0.0.0/8")))


class MobileError(ValueError):
    """Безопасное описание ошибки для интерфейса."""
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def allowed_host(host):
    try:
        address = IPv4Address(host)
        return any(address in network for network in _NETWORKS)
    except ValueError:
        return False


def _folder(project, *, create):
    folder = Path(project).resolve() / ".sputnik-mobile"
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise MobileError("Проверьте права папки привязки телефона.", 503)
    return folder


def _identity(folder):
    """Смены пары ключ/сертификат при перезапуске и гонке двух привязок исключены."""
    fd = os.open(folder / "identity.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        identity = folder / "identity"
        if not os.path.lexists(identity):
            tmp = Path(tempfile.mkdtemp(dir=folder))
            try:
                settings = tmp / "req.cnf"
                settings.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
                subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048",
                                "-nodes", "-sha256", "-days", "3650", "-subj", "/CN=Sputnik Companion",
                                "-config", str(settings), "-addext", "basicConstraints=critical,CA:FALSE",
                                "-addext", "keyUsage=critical,digitalSignature,keyEncipherment",
                                "-addext", "extendedKeyUsage=serverAuth", "-addext", "subjectKeyIdentifier=hash",
                                "-keyout", str(tmp / "key.pem"), "-out", str(tmp / "cert.pem")],
                               capture_output=True, timeout=25, check=True)
                settings.unlink()
                for name in ("key.pem", "cert.pem"):
                    (tmp / name).chmod(0o600)
                tmp.rename(identity)
            except subprocess.SubprocessError:
                raise MobileError("Не удалось создать локальный сертификат.", 503) from None
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        if identity.is_symlink() or not identity.is_dir():
            raise MobileError("Проверьте сертификат привязки телефона.", 503)
        for name in ("key.pem", "cert.pem"):
            info = (identity / name).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                raise MobileError("Проверьте права сертификата привязки.", 503)
        return identity


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@contextmanager
def _state(folder, *, init=False):
    path = folder / "devices.sqlite3"
    fd = os.open(path, os.O_NOFOLLOW | os.O_RDWR | (os.O_CREAT if init else 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise MobileError("Проверьте права базы привязки телефона.", 503)
    finally:
        os.close(fd)
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        if init:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS pairing (id INTEGER PRIMARY KEY CHECK (id=1), hash TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS devices (hash TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS captures (id TEXT PRIMARY KEY, hash TEXT NOT NULL, at TEXT NOT NULL,
                    title TEXT, due TEXT, done INTEGER DEFAULT 0);
            """)
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()


def create_pairing(project, host, port=PORT):
    if not allowed_host(host) or not 1 <= port <= 65535:
        raise MobileError("Выберите локальный адрес Mac или адрес Tailscale.")
    folder = _folder(project, create=True)
    cert = _identity(folder) / "cert.pem"
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text("ascii"))).hexdigest()
    code = secrets.token_urlsafe(24)
    with _state(folder, init=True) as conn:
        conn.execute("INSERT OR REPLACE INTO pairing VALUES (1,?,?)", (_digest(code), int(time.time()) + PAIR_SECONDS))
    return "sputnik://pair?" + urlencode(dict(host=host, port=port, pin=pin, code=code))


def device_count(project):
    folder = _folder(project, create=False)
    if folder is None or not (folder / "devices.sqlite3").exists():
        return 0
    with _state(folder) as conn:
        return conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]


def revoke_all(project):
    folder = _folder(project, create=False)
    if folder is not None and (folder / "devices.sqlite3").exists():
        with _state(folder) as conn:
            conn.execute("DELETE FROM pairing")
            conn.execute("DELETE FROM devices")


def _secret(value):
    if not isinstance(value, str) or not 20 <= len(value) <= 128 or not value.isascii():
        raise MobileError("Проверьте привязку телефона в Спутнике на Mac.", 401)
    return _digest(value)


def _pair(folder, body):
    hashed = _secret(body.get("code"))
    with _state(folder) as conn:
        row = conn.execute("SELECT hash,expires FROM pairing WHERE id=1").fetchone()
        if not row or row["expires"] <= time.time() or not hmac.compare_digest(row["hash"], hashed):
            raise MobileError("Ссылка истекла или уже использована. Получите новую на Mac.", 401)
        if conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] >= 8:
            raise MobileError("Достигнут лимит привязок. Отключите устройства на Mac.", 409)
        token = secrets.token_urlsafe(32)
        conn.execute("DELETE FROM pairing")
        conn.execute("INSERT INTO devices VALUES (?)", (_digest(token),))
    return {"token": token}


def _authorize(conn, token):
    if not conn.execute("SELECT 1 FROM devices WHERE hash=?", (_secret(token),)).fetchone():
        raise MobileError("Подключите телефон к Спутнику заново.", 401)


def _today():
    import db
    rows = db.get_connection().execute("""
        SELECT substr(text, 1, 500) title, substr(COALESCE(due,''), 1, 32) due
        FROM tasks WHERE done=0 ORDER BY COALESCE(NULLIF(due,''),'9999'), id LIMIT 50""")
    return {"items": [dict(row) for row in rows], "supports_inbox": True}


def _capture(folder, token, body):
    import repo_tasks
    import tasks_planner
    import utils
    kind, text, request = (body.get(k) for k in ("kind", "text", "request_id"))
    try:
        request = str(uuid.UUID(request))
    except (TypeError, ValueError, AttributeError):
        raise MobileError("Некорректный идентификатор записи.") from None
    if kind not in ("task", "note", "inbox") or not isinstance(text, str) or not 1 <= len(text.strip()) <= MAX_TEXT:
        raise MobileError("Введите задачу или заметку длиной до 4000 знаков.")
    text = text.strip()
    # Старые приложения не присылали время ввода. Сохраняем прежний ключ
    # повтора для уже доставленных ими запросов.
    captured = utils.krasnoyarsk_now()
    legacy_digest = _digest(kind + "\0" + text)
    if kind == "inbox":
        import inbox
        try:
            link = inbox.capture_link(body.get("source_url", ""), text)
        except ValueError as exc:
            raise MobileError(str(exc)) from None
        legacy_digest = _digest(kind + "\0" + text + "\0" + link)
    digest = legacy_digest
    if "captured_at" in body:
        raw_time = body["captured_at"]
        try:
            if not isinstance(raw_time, str) or not 16 <= len(raw_time) <= 45:
                raise ValueError
            stamp = datetime.fromisoformat(raw_time)
            if stamp.tzinfo is None:
                raise ValueError
            captured = stamp.astimezone(captured.tzinfo)
            if not 1970 <= captured.year <= 9998:
                raise ValueError
        except (ValueError, OverflowError):
            raise MobileError("Проверьте время создания записи на телефоне.") from None
        digest = (_digest(legacy_digest + "\0" + captured.isoformat()) if kind == "inbox" else
                  _digest(kind + "\0" + text + "\0" + captured.isoformat()))
    # Срок вычисляется один раз. Повтор после полуночи или обрыва ответа
    # восстанавливает именно исходную операцию, даже если запись уже была удалена.
    with _state(folder) as conn:
        _authorize(conn, token)
        receipt = conn.execute("SELECT * FROM captures WHERE id=?", (request,)).fetchone()
        if receipt:
            # Версия 1.1 сохраняла только отпечаток содержимого, даже если
            # Android уже передал captured_at. Потерянный ответ можно получить
            # после обновления Mac без повторного создания записи.
            if not (hmac.compare_digest(receipt["hash"], digest)
                    or (kind != "inbox" and hmac.compare_digest(receipt["hash"], legacy_digest))):
                raise MobileError("Этот запрос уже использован с другим текстом.", 409)
            if receipt["done"]:
                return
        else:
            title, due = None, None
            if kind == "task":
                draft = tasks_planner.preview_quick_task(text, now=captured)
                if draft["clarification"] or not draft["text"]:
                    raise MobileError(draft["clarification"] or "Введите название задачи.")
                title, due = draft["text"], draft["due"]
            conn.execute("INSERT INTO captures (id,hash,at,title,due) VALUES (?,?,?,?,?)",
                         (request, digest, captured.isoformat(), title, due))
    with _state(folder) as conn:
        _authorize(conn, token)
        receipt = conn.execute("SELECT * FROM captures WHERE id=?", (request,)).fetchone()
        if not receipt["done"]:
            if kind == "task":
                try:
                    repo_tasks.add_task(receipt["title"], receipt["due"], request_id="mobile-" + request)
                except repo_tasks.TaskCreationConflict:
                    raise MobileError("Эта задача уже была сохранена или изменена.", 409) from None
            elif kind == "inbox":
                try:
                    inbox.add(request, text, source="android", captured_at=receipt["at"], source_url=link)
                except inbox.Conflict as exc:
                    raise MobileError(str(exc), 409) from None
                except ValueError as exc:
                    raise MobileError(str(exc)) from None
            else:
                import diary
                diary.save_diary_note(text, when=datetime.fromisoformat(receipt["at"]), run_marker="mobile-" + request)
            conn.execute("UPDATE captures SET done=1, title=NULL, due=NULL WHERE id=?", (request,))


class _Handler(BaseHTTPRequestHandler):
    def _set_deadline(self, seconds):
        if self.deadline:
            self.deadline.cancel()

        def expire():
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)

        self.deadline = threading.Timer(seconds, expire)
        self.deadline.daemon = True
        self.deadline.start()

    def handle(self):
        self.deadline = None
        self.response_sent = False
        self._set_deadline(12)
        try:
            super().handle()
        finally:
            self.deadline.cancel()

    def end_headers(self):
        super().end_headers()
        self.response_sent = True

    def log_message(self, *args):
        pass  # В журнал не попадают URI, токены и тексты.

    def _json(self, status, data):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json"
                or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 5):
            raise MobileError("Ожидается короткий JSON-запрос.")
        size = int(lengths[0])
        if not 0 < size <= MAX_BODY:
            raise MobileError("Слишком большой запрос.", 413)
        raw = self.rfile.read(size)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise MobileError("Некорректный JSON.") from None
        if len(raw) != size or not isinstance(body, dict):
            raise MobileError("Ожидается JSON-объект.")
        return body

    def _dispatch(self):
        cabinet = self.path.startswith("/v1/cabinet/")
        if self.headers.get("Origin") is not None:
            raise MobileError("Доступ разрешён приложению Спутник.", 403)
        action = self.command, self.path
        folder = self.server.folder
        if action == ("POST", "/v1/pair"):
            return _pair(folder, self._body())
        reminders = self.command == "GET" and re.fullmatch(r"/v1/reminders(?:\?after=(\d{1,19}))?", self.path, re.ASCII)
        reminder_action = action == ("POST", "/v1/reminder-action")
        if not (cabinet or reminders or reminder_action) and action not in {
            ("GET", "/v1/today"), ("POST", "/v1/capture"), ("DELETE", "/v1/device"),
            ("GET", "/v1/widget-next"), ("POST", "/v1/voice"), ("POST", "/v1/attachment"),
            ("GET", "/v1/offline-day"), ("POST", "/v1/offline-day")
        }:
            raise MobileError("Маршрут не найден.", 404)
        auth = self.headers.get_all("Authorization", [])
        if len(auth) != 1 or not auth[0].startswith("Bearer "):
            raise MobileError("Требуется привязка телефона.", 401)
        token = auth[0][7:]
        with _state(folder) as conn:
            _authorize(conn, token)
            if action == ("GET", "/v1/today"):
                return _today()
            if action == ("DELETE", "/v1/device"):
                conn.execute("DELETE FROM devices WHERE hash=?", (_digest(token),))
                return {"ok": True}
        if action == ("GET", "/v1/widget-next"):
            import widget_snapshot
            return widget_snapshot.snapshot()
        if action == ("GET", "/v1/offline-day"):
            import day_offline
            return day_offline.snapshot()
        if action == ("POST", "/v1/offline-day"):
            import day_offline
            payload = self._body()
            if payload.get("action") in ("meetings", "search", "material", "attachments"):
                return day_offline.action(payload)
            with _state(folder) as conn:
                _authorize(conn, token)
                return day_offline.action(payload)
        if action == ("POST", "/v1/attachment"):
            self._set_deadline(300)
            self.connection.settimeout(30)
            import attachments_inbox
            return attachments_inbox.receive(self, folder, token)
        if action == ("POST", "/v1/voice"):
            self._set_deadline(300)
            self.connection.settimeout(30)
            import voice_inbox
            return voice_inbox.receive(self, folder, token)
        if reminders or reminder_action:
            import mobile_reminders
            if reminders:
                return mobile_reminders.snapshot(int(reminders[1] or 0))
            payload = self._body()
            with _state(folder) as conn:
                _authorize(conn, token)
                return mobile_reminders.apply_action(payload)
        if cabinet:
            self._set_deadline(300)
            self.connection.settimeout(30)
            import mobile_cabinet
            mobile_cabinet.handle(self, folder, token)
            return None  # Кабинет отправляет HTML, медиа или JSON со своим статусом.
        _capture(folder, token, self._body())
        return {"ok": True}

    def _request(self):
        try:
            data = self._dispatch()
            if data is not None:
                self._json(200, data)
        except MobileError as exc:
            if not self.response_sent:
                self._json(exc.status, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            if not self.response_sent:
                self._json(503, {"error": "Не удалось выполнить операцию на Mac."})

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = _request


class _Server(ThreadingMixIn, HTTPServer):
    daemon_threads = False
    allow_reuse_address = True
    request_queue_size = 12

    def __init__(self, address, folder, context):
        self.workers = threading.BoundedSemaphore(8)
        self.folder = folder
        self.context = context
        super().__init__(address, _Handler)

    def verify_request(self, request, client_address):
        return allowed_host(client_address[0])

    def process_request(self, request, client_address):
        if not self.workers.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(5)
            with self.context.wrap_socket(request, server_side=True) as secure:
                self.finish_request(secure, client_address)
                # Клиент может ещё дописывать отклонённый POST. Сначала
                # доставляем ответ и TLS close_notify, затем закрываем TCP.
                secure.settimeout(0.5)
                try:
                    secure.unwrap().close()
                except OSError:
                    with suppress(OSError):
                        secure.shutdown(socket.SHUT_WR)
        except (OSError, ValueError):
            pass
        finally:
            request.close()
            self.workers.release()

    def handle_error(self, request, client_address):
        pass


def serve(project, host, port=PORT, *, should_stop=None):
    if not allowed_host(host):
        raise MobileError("Для телефона нужен конкретный адрес частной сети или Tailscale.")
    folder = _folder(project, create=True)
    identity = _identity(folder)
    with _state(folder, init=True):
        pass
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(identity / "cert.pem", identity / "key.pem")
    with _Server((host, port), folder, context) as server:
        server.timeout = 0.25
        while not (should_stop and should_stop()):
            server.handle_request()
