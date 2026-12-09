# -*- coding: utf-8 -*-
"""
MCP-клиент: подключение внешних наборов инструментов.

MCP (Model Context Protocol) — общий стандарт, по которому программы
отдают свои возможности ИИ-агентам. Готовых серверов сотни: Obsidian,
Google Календарь, карты, файловые хранилища, базы данных. Подключив их,
Джарвис получает новые инструменты БЕЗ написания кода — только запись
в настройках.

Как это работает:
1. Джарвис запускает программу-сервер как обычный процесс.
2. Общается с ней короткими JSON-сообщениями через stdin/stdout.
3. Спрашивает «какие у тебя инструменты?» и добавляет их к своим.
4. Когда модель вызывает такой инструмент — просьба уходит серверу.

Реализовано без внешних библиотек: протокол простой, а лишние
зависимости на Python 3.14 — источник поломок (проверено на PyQt5).

Настройка — файл data/mcp-servers.json:

    {
      "серверы": {
        "obsidian": {
          "команда": "npx",
          "аргументы": ["-y", "obsidian-mcp", "/путь/к/хранилищу"],
          "включён": true
        }
      }
    }

Безопасность: сервер — это сторонняя программа на твоём компьютере.
Подключай только те, которым доверяешь. Ничего не запускается само:
пока в файле пусто, модуль просто молчит.
"""

import json
import os
import queue
import select
import signal
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

import logger as log_module

_BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.environ.get(
    "MCP_CONFIG_FILE", os.path.join(_BASE, "data", "mcp-servers.json"))

# Сколько ждать ответа сервера (секунды)
STARTUP_TIMEOUT = float(os.environ.get("MCP_STARTUP_TIMEOUT", "20"))
CALL_TIMEOUT = float(os.environ.get("MCP_CALL_TIMEOUT", "60"))
MAX_REPLY_LINE_CHARS = int(os.environ.get("MCP_MAX_REPLY_LINE_CHARS", "1000000"))

# Префикс, чтобы внешние инструменты не сталкивались с родными именами
TOOL_PREFIX = "mcp_"

# Родительское окружение Джарвиса несёт секреты (Telegram/Google/Bitrix/
# облачные ключи) — MCP-сервер это сторонняя программа, и доверие к её
# инструментам не должно автоматически означать доверие ко всем секретам
# процесса (АУДИТ-КОДА-2026-08-21.md, SEC-05). Deny-by-default: только
# безобидный минимум для обычных CLI (npx и т.п.), остальное — лишь то, что
# сервер сам явно объявил через "переменные"/"env" в data/mcp-servers.json.
_SAFE_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "TERM")

_lock = threading.Lock()
_servers: Dict[str, "MCPServer"] = {}
_tools_cache: Optional[List[Dict[str, Any]]] = None
_READER_EOF = object()
_active_processes: Dict[int, subprocess.Popen] = {}
_active_process_lock = threading.RLock()
_exiting = False


class MCPProtocolError(RuntimeError):
    """Сервер нарушил ожидаемый построчный JSON-RPC протокол."""


class MCPToolError(RuntimeError):
    """MCP явно сообщил неуспех: подтверждение не должно стать «выполнено»."""


class MCPServer:
    """Один подключённый MCP-сервер (запущенный процесс + обмен JSON-RPC)."""

    def __init__(self, name: str, command: str, args: List[str],
                 env: Optional[Dict[str, str]] = None,
                 read_only_tools: Optional[List[str]] = None):
        self.name = name
        self.command = command
        self.args = args or []
        self.env = env or {}
        # MCP annotations приходят от самого стороннего сервера и не
        # являются границей доверия. Read-only разрешается только
        # явным списком в локальном конфиге.
        self.read_only_tools = frozenset(read_only_tools or [])
        self.process: Optional[subprocess.Popen] = None
        self.tools: List[Dict[str, Any]] = []
        self._msg_id = 0
        self._io_lock = threading.Lock()
        self._reply_queue: Optional[queue.Queue[Any]] = None
        self._reader_thread: Optional[threading.Thread] = None

    # ---------- низкий уровень: обмен сообщениями ----------

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    def _send(self, payload: Dict[str, Any], *, timeout: Optional[float] = None) -> None:
        if not self.process or not self.process.stdin:
            raise RuntimeError("сервер не запущен")
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        if len(line) > MAX_REPLY_LINE_CHARS:
            raise MCPProtocolError("Запрос MCP превышает допустимый размер")
        # Таймаут относится и к отправке: сторонний сервер может перестать
        # читать stdin, и обычный write/flush завис бы до начала _read_reply.
        descriptor = self.process.stdin.fileno()
        os.set_blocking(descriptor, False)
        deadline = time.monotonic() + (CALL_TIMEOUT if timeout is None else timeout)
        position = 0
        while position < len(line):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [descriptor], [], remaining)[1]:
                self.stop()
                raise TimeoutError(f"сервер {self.name} не принял запрос вовремя")
            try:
                position += os.write(descriptor, line[position:position + 65536])
            except BlockingIOError:
                continue

    def _read_reply(self, msg_id: int, timeout: float) -> Dict[str, Any]:
        """Дождаться ответа с нужным id (уведомления пропускаем)."""
        if not self.process or not self._reply_queue:
            raise RuntimeError("сервер не запущен")
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.stop()
                raise TimeoutError(f"сервер {self.name} не ответил за {timeout} с")
            try:
                item = self._reply_queue.get(timeout=remaining)
            except queue.Empty:
                self.stop()
                raise TimeoutError(f"сервер {self.name} не ответил за {timeout} с")
            if item is _READER_EOF:
                raise RuntimeError("сервер закрыл соединение")
            if isinstance(item, Exception):
                self.stop()
                raise item
            line = str(item)
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # сервер может писать логи в stdout — пропускаем
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"].get("message", msg["error"])))
                return msg.get("result", {})

    def _start_reader(self) -> None:
        """Отдельный reader не даёт readline() обойти timeout запроса."""
        process = self.process
        if not process or not process.stdout:
            raise RuntimeError("сервер не запущен")
        replies: queue.Queue[Any] = queue.Queue(maxsize=128)
        self._reply_queue = replies

        def read_stdout() -> None:
            try:
                while True:
                    line = process.stdout.readline(MAX_REPLY_LINE_CHARS + 1)
                    if not line:
                        replies.put(_READER_EOF, timeout=0.1)
                        return
                    if len(line) > MAX_REPLY_LINE_CHARS:
                        replies.put(MCPProtocolError(
                            f"сервер {self.name} вернул слишком длинную строку"
                        ), timeout=0.1)
                        return
                    replies.put(line, timeout=0.1)
            except queue.Full:
                # Не оставлять daemon-reader навсегда на заполненной очереди.
                process.terminate()
            except Exception as exc:
                try:
                    replies.put(MCPProtocolError(
                        f"ошибка чтения MCP {self.name}: {type(exc).__name__}"
                    ), timeout=0.1)
                except queue.Full:
                    pass

        self._reader_thread = threading.Thread(
            target=read_stdout,
            name=f"mcp-reader-{self.name}",
            daemon=True,
        )
        self._reader_thread.start()

    def _request(self, method: str, params: Optional[Dict[str, Any]] = None,
                 timeout: Optional[float] = None) -> Dict[str, Any]:
        with self._io_lock:
            duration = CALL_TIMEOUT if timeout is None else timeout
            deadline = time.monotonic() + duration
            msg_id = self._next_id()
            self._send({"jsonrpc": "2.0", "id": msg_id,
                        "method": method, "params": params or {}}, timeout=duration)
            return self._read_reply(msg_id, max(0, deadline - time.monotonic()))

    def _notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        with self._io_lock:
            self._send({"jsonrpc": "2.0", "method": method, "params": params or {}},
                       timeout=STARTUP_TIMEOUT)

    # ---------- жизненный цикл ----------

    def start(self) -> bool:
        """Запустить сервер и получить список его инструментов."""
        if _exiting:
            return False
        try:
            env = {key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ}
            env.update(self.env)
            self.process = subprocess.Popen(
                [self.command] + self.args,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,      # логи сервера нам не нужны
                text=True, encoding="utf-8", env=env, bufsize=1,
                start_new_session=True,
            )
            with _active_process_lock:
                _active_processes[self.process.pid] = self.process
            if _exiting:
                self.stop()
                return False
            self._start_reader()
        except FileNotFoundError:
            log_module.log_warning(
                f"MCP {self.name}: команда «{self.command}» не найдена")
            return False
        except Exception as e:
            log_module.log_warning(f"MCP {self.name}: не запустился ({e})")
            self.stop()
            return False

        try:
            self._request("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "jarvis", "version": "1.0"},
            }, timeout=STARTUP_TIMEOUT)
            self._notify("notifications/initialized")
            result = self._request("tools/list", timeout=STARTUP_TIMEOUT)
            self.tools = result.get("tools", []) or []
            log_module.log_info(
                f"MCP {self.name}: подключён, инструментов — {len(self.tools)}")
            return True
        except Exception as e:
            log_module.log_warning(f"MCP {self.name}: рукопожатие не удалось ({e})")
            self.stop()
            return False

    def stop(self) -> None:
        process = self.process
        if not process:
            return
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            process.wait(timeout=1)
        except Exception:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                process.wait(timeout=1)
            except Exception:
                pass
        reader = self._reader_thread
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=0.1)
        # Чужой потомок может намеренно держать inherited stdout открытым.
        # TextIOWrapper.close тогда ждёт lock блокирующего readline без
        # срока. После kill/wait не закрываем его из конкурирующего потока.
        streams = (process.stdin, process.stdout) if reader is None or not reader.is_alive() else (process.stdin,)
        for stream in streams:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        self.process = None
        self._reply_queue = None
        self._reader_thread = None
        with _active_process_lock:
            _active_processes.pop(process.pid, None)

    def alive(self) -> bool:
        return bool(self.process and self.process.poll() is None)

    def call(self, tool_name: str, arguments: Dict[str, Any]) -> str:
        """Вызвать инструмент сервера, вернуть текстовый результат."""
        if not self.alive():
            raise RuntimeError(f"сервер {self.name} не запущен")
        result = self._request("tools/call",
                               {"name": tool_name, "arguments": arguments})
        if isinstance(result, dict) and result.get("isError"):
            raise MCPToolError(_content_to_text(result))
        return _content_to_text(result)


def _content_to_text(result: Dict[str, Any]) -> str:
    """Ответ MCP → простой текст для модели."""
    if not isinstance(result, dict):
        return str(result)
    parts: List[str] = []
    for item in result.get("content", []) or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            parts.append(str(item.get("text", "")))
        elif item.get("type") == "image":
            parts.append("[изображение]")
        else:
            parts.append(json.dumps(item, ensure_ascii=False)[:500])
    text = "\n".join(p for p in parts if p).strip()
    if result.get("isError"):
        return f"Ошибка инструмента: {text or 'без описания'}"
    return text or "Пустой ответ."


# ---------- настройки ----------

def load_config() -> Dict[str, Any]:
    """Прочитать список серверов. Пустой путь явно отключает MCP."""
    if not CONFIG_FILE:
        return {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    # поддерживаем русские и английские ключи
    return data.get("серверы") or data.get("servers") or {}


def _server_params(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Разобрать запись сервера (русские/английские ключи)."""
    if not isinstance(entry, dict):
        return None
    enabled = entry.get("включён", entry.get("enabled", True))
    if not enabled:
        return None
    command = (entry.get("команда") or entry.get("command") or "").strip()
    if not command:
        return None
    args = entry.get("аргументы") or entry.get("args") or []
    env = entry.get("переменные") or entry.get("env") or {}
    read_only = entry.get("только_чтение", entry.get("read_only_tools", []))
    return {"command": command,
            "args": [str(a) for a in args] if isinstance(args, list) else [],
            "env": {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {},
            "read_only_tools": [str(x) for x in read_only] if isinstance(read_only, list) else []}


# ---------- публичный интерфейс ----------

def connect_all() -> Dict[str, int]:
    """Подключить все включённые серверы. Возвращает {имя: сколько инструментов}."""
    global _tools_cache
    result: Dict[str, int] = {}
    config = load_config()
    if not config:
        return result

    with _lock:
        for name, entry in config.items():
            params = _server_params(entry)
            if not params:
                continue
            existing = _servers.get(name)
            if existing and existing.alive():
                result[name] = len(existing.tools)
                continue
            server = MCPServer(
                name, params["command"], params["args"], params["env"],
                params["read_only_tools"],
            )
            if server.start():
                _servers[name] = server
                result[name] = len(server.tools)
        _tools_cache = None
    return result


def tool_definitions() -> List[Dict[str, Any]]:
    """Инструменты всех подключённых серверов в формате OpenAI tools."""
    global _tools_cache
    with _lock:
        if _tools_cache is not None:
            return _tools_cache
        defs: List[Dict[str, Any]] = []
        for server_name, server in _servers.items():
            if not server.alive():
                continue
            for tool in server.tools:
                raw_name = str(tool.get("name", "")).strip()
                if not raw_name:
                    continue
                full = f"{TOOL_PREFIX}{server_name}_{raw_name}"[:64]
                schema = tool.get("inputSchema") or {
                    "type": "object", "properties": {}}
                defs.append({
                    "type": "function",
                    "function": {
                        "name": full,
                        "description": (str(tool.get("description", "")) or raw_name)[:900],
                        "parameters": schema,
                    },
                })
        _tools_cache = defs
        return defs


def is_mcp_tool(name: str) -> bool:
    return isinstance(name, str) and name.startswith(TOOL_PREFIX)


def _resolve_tool(full_name: str) -> tuple[str, "MCPServer", str]:
    """Разобрать mcp_<сервер>_<инструмент> по живым подключениям."""
    if not is_mcp_tool(full_name):
        raise ValueError(f"Не MCP-инструмент: {full_name}")
    rest = full_name[len(TOOL_PREFIX):]
    with _lock:
        candidates = sorted(_servers.keys(), key=len, reverse=True)
        for server_name in candidates:
            prefix = f"{server_name}_"
            if rest.startswith(prefix):
                server = _servers.get(server_name)
                if not server or not server.alive():
                    raise RuntimeError(f"Сервер {server_name} не подключён")
                return server_name, server, rest[len(prefix):]
    raise ValueError(f"Неизвестный MCP-инструмент: {full_name}")


def is_tool_read_only(full_name: str) -> bool:
    """
    True только для явно доверенного read-only имени из конфига.

    Неизвестный или отключённый MCP-инструмент всегда считается
    потенциально изменяющим.
    """
    try:
        _server_name, server, raw_name = _resolve_tool(full_name)
    except (ValueError, RuntimeError):
        return False
    return raw_name in server.read_only_tools


def call_tool(full_name: str, arguments: Dict[str, Any]) -> str:
    """Вызвать инструмент по составному имени mcp_<сервер>_<инструмент>."""
    _server_name, server, raw_name = _resolve_tool(full_name)
    return server.call(raw_name, arguments or {})


def status() -> List[Dict[str, Any]]:
    """Состояние подключений — для панели «Статус» и /api/health."""
    with _lock:
        return [{"имя": name,
                 "работает": server.alive(),
                 "инструментов": len(server.tools),
                 "инструменты": [t.get("name") for t in server.tools][:20]}
                for name, server in _servers.items()]


def shutdown() -> None:
    """Остановить все серверы (при выходе)."""
    global _tools_cache
    with _lock:
        for server in _servers.values():
            server.stop()
        _servers.clear()
        _tools_cache = None


def stop_all_for_exit(timeout: float = 1.0) -> None:
    """Ограниченная по времени остановка ВСЕХ запущенных MCP process groups.

    Реестр включает ещё не прошедшие handshake процессы, поэтому выход во
    время connect_all не оставит стороннюю программу жить после Джарвиса.
    Не ждём глобальный protocol-lock и не закрываем блокирующие IO wrappers.
    """
    global _exiting
    _exiting = True
    deadline = time.monotonic() + max(0, timeout)
    with _active_process_lock:
        processes = list(_active_processes.values())
    for process in processes:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
        except (OSError, ProcessLookupError):
            pass
    for process in processes:
        try:
            process.wait(timeout=max(0, min(0.2, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            pass
        # killpg нужен и после смерти parent: потомок мог проигнорировать TERM.
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            elif process.poll() is None:
                process.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
