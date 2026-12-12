# -*- coding: utf-8 -*-
"""
Веб-интерфейс "Мозг" для мульти-агента (Claude + GPT).

Запуск:  python app.py   → открой http://127.0.0.1:5050
Без ключей интерфейс работает в ДЕМО-режиме.
"""

if __name__ == "__main__":
    from scripts.install_update_agent import guard_python_entry
    guard_python_entry(__file__)

import os
import hashlib
import hmac
import json
import logging
import re
import ssl
import subprocess
import sqlite3
import io
import secrets
import tempfile
import atexit
import signal
import sys
import time
import unicodedata
import threading
import traceback
from datetime import datetime
from functools import wraps
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from flask import Flask, Request, request, jsonify, send_from_directory, redirect, session
from werkzeug.exceptions import RequestEntityTooLarge

# Import refactored modules
import config
import identity
import logger as log_module
import agents
import memory
import skills as skills_module
import utils
import agent_core
import diary
import diary_pledges
import meeting_brief
import storage
import action_center
import google_calendar
import local_agenda
import первое_касание
import whatsapp_cloud
import repo_clients
import repo_outbox
import repo_tasks

app = Flask(__name__, static_folder="interface", static_url_path="")
BASE = os.path.dirname(os.path.abspath(__file__))
app.config.update(
    SECRET_KEY=secrets.token_bytes(32),
    SESSION_COOKIE_NAME=f"jarvis_owner_{int(os.environ.get('PORT', '5050'))}",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    JARVIS_API_TOKEN=secrets.token_urlsafe(32),
    SERVER_NAME=f"127.0.0.1:{int(os.environ.get('PORT', '5050'))}",
    MAX_CONTENT_LENGTH=max(1024 * 1024, config.DIARY_MAX_FILE_BYTES + 1024 * 1024),
    MAX_FORM_MEMORY_SIZE=1024 * 1024,
    MAX_FORM_PARTS=16,
)

CONVERSATION_UPLOAD_BYTES = 128 * 1024 * 1024
SCREENSHOT_UPLOAD_BYTES = 20 * 1024 * 1024


class BoundedRequest(Request):
    """Ограничение действует уже при разборе multipart, а не после записи."""
    max_form_memory_size = 1024 * 1024
    max_form_parts = 16

    @property
    def max_content_length(self):
        limits = {
            "/api/conversations/upload": CONVERSATION_UPLOAD_BYTES,
            "/api/screenshot/upload": SCREENSHOT_UPLOAD_BYTES,
            "/api/diary/upload": max(1, config.DIARY_MAX_FILE_BYTES),
        }
        return limits.get(self.path, 1024 * 1024) + 1024 * 1024


app.request_class = BoundedRequest
_scheduler = None
_shutdown_lock = threading.Lock()
_shutdown_done = threading.Event()


def _shutdown_runtime():
    """Bounded/idempotent cleanup before any process exit; no new integrations."""
    if _shutdown_done.is_set():
        return
    if not _shutdown_lock.acquire(blocking=False):
        _shutdown_done.wait(timeout=2.5)
        return
    try:
        mcp = sys.modules.get("mcp_client")
        if mcp is not None:
            try:
                mcp.stop_all_for_exit(timeout=1.0)
            except Exception as exc:
                log.warning("Остановка дочерних процессов: %s", type(exc).__name__)

        jobs = []
        telegram = sys.modules.get("telegram_bot")
        embedded = sys.modules.get("embedded_model")
        if telegram is not None:
            jobs.append(telegram.stop_bot)
        if mcp is not None:
            jobs.append(mcp.shutdown)
        if _scheduler is not None:
            jobs.append(lambda: _scheduler.shutdown(wait=False))
        if embedded is not None:
            jobs.append(lambda: embedded.unload(force=False))
        def safely(callback):
            try:
                callback()
            except Exception as exc:
                log.warning("Завершение компонента: %s", type(exc).__name__)
        workers = [threading.Thread(target=safely, args=(callback,), daemon=True) for callback in jobs]
        for worker in workers:
            worker.start()
        deadline = time.monotonic() + 1.0
        for worker in workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))
    finally:
        _shutdown_done.set()
        _shutdown_lock.release()


def _exit_runtime(code=0):
    try:
        _shutdown_runtime()
    finally:
        os._exit(code)


def _install_shutdown_handlers():
    atexit.register(_shutdown_runtime)
    def handle_signal(signum, _frame):
        _exit_runtime(128 + signum)
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

# Use centralized logger
log = log_module.get_logger()

# Путь к журналу ошибок (для вкладки «Журнал»)
LOG_FILE = os.path.join(BASE, config.ERRORS_LOG_FILE)

# Контрольная сумма Three.js r128 (проверка целостности локальной копии)
THREE_SHA256 = "9274bbcec8d96168626c732b5d31c775aa8cfb7eaa0599bec0c175908a2c1ce2"


_LOOPBACK_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}


def _hostname_from_host_header(host_header: str) -> str:
    """Достаём имя хоста из заголовка Host тем же способом, что и из Origin."""
    try:
        return (urlsplit(f"http://{host_header}").hostname or "").lower()
    except ValueError:
        return ""


def _local_authority(value: str) -> tuple[str, int] | None:
    """Строгая HTTP authority: без userinfo, путей и посторонних портов."""
    try:
        parsed = urlsplit(f"http://{value}")
        if parsed.username is not None or parsed.password is not None or parsed.path or parsed.query or parsed.fragment:
            return None
        hostname = (parsed.hostname or "").lower()
        port = parsed.port or 80
    except ValueError:
        return None
    expected = int(os.environ.get("PORT", "5050"))
    return (hostname, port) if hostname in _LOOPBACK_HOSTNAMES and port == expected else None


@app.before_request
def enforce_loopback_boundary():
    """DNS rebinding и подмена Host не должны открывать локальный API.

    До этой проверки чужой Host принимался на ЛЮБОМ методе, включая GET:
    страница атакующего в браузере могла через DNS rebinding обратиться к
    127.0.0.1 с заголовком Host: attacker.invalid и получить 200 с данными
    (`/api/clients` и другие read-эндпоинты). `reject_cross_site_mutations`
    ниже проверяет только Origin и только для мутирующих методов — этого
    достаточно для CSRF-подобных мутаций, но не для чтения по чужому Host.
    """
    if _local_authority(request.host or "") is None:
        return jsonify({"error": "Разрешён только локальный интерфейс"}), 400
    try:
        peer = ip_address(request.remote_addr or "")
    except ValueError:
        return jsonify({"error": "Разрешён только локальный интерфейс"}), 403
    if not peer.is_loopback:
        return jsonify({"error": "Разрешён только локальный интерфейс"}), 403
    return None


@app.after_request
def _no_store_for_api_responses(response):
    """Ответы API не должны оседать в кэше браузера/прокси — там ПДн и токены."""
    if request.path.startswith("/api/") or request.path in {"/", "/index.html"}:
        response.headers["Cache-Control"] = "no-store"
        response.vary.add("Cookie")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.before_request
def reject_cross_site_mutations():
    """Локальный интерфейс не принимает изменяющие запросы с чужих сайтов."""
    if request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site", "").lower() in {"cross-site", "same-site"}:
        return jsonify({"error": "Межсайтовый запрос отклонён"}), 403
    origin = request.headers.get("Origin", "").strip()
    if origin:
        try:
            parsed = urlsplit(origin)
            authority = _local_authority(parsed.netloc)
            if (parsed.scheme != request.scheme or authority is None
                    or authority != _local_authority(request.host)
                    or parsed.path or parsed.query or parsed.fragment):
                return jsonify({"error": "Origin не совпадает с локальным интерфейсом"}), 403
        except ValueError:
            return jsonify({"error": "Неверный Origin"}), 403
    return None


@app.before_request
def require_owner_session():
    """Loopback — адрес, не авторизация. API требует отдельную capability.

    Браузер получает HttpOnly-cookie и RAM-токен лишь при верхнеуровневом
    открытии кабинета. Токен в заголовке не уходит серверу другого localhost
    порта, куда браузер способен передать cookie. Владелец нативного процесса
    с тем же OS-аккаунтом остаётся за пределами этой браузерной границы.
    """
    if request.environ.get("sputnik.paired_device") is True:
        return None
    token = app.config["JARVIS_API_TOKEN"]
    authorization = request.headers.get("Authorization", "")
    bearer = authorization.startswith("Bearer ") and hmac.compare_digest(authorization[7:].encode(), token.encode())
    if request.path in {"/", "/index.html"}:
        if bearer:
            return None
        # OAuth callback несёт одноразовый state, который finish_oauth обязан
        # проверить до выдачи browser-session; сама cross-site навигация не
        # выдаёт cookie и не получает capability.
        if (request.method == "GET" and request.args.get("state") and (request.args.get("code") or request.args.get("error"))
                and request.headers.get("Sec-Fetch-Mode") == "navigate"
                and request.headers.get("Sec-Fetch-Dest") == "document"):
            return None
        if (request.method == "GET"
                and request.headers.get("Sec-Fetch-Mode") == "navigate"
                and request.headers.get("Sec-Fetch-Dest") == "document"
                and request.headers.get("Sec-Fetch-Site") in {"none", "same-origin"}):
            if not request.environ.get("sputnik.paired_device"):
                from scripts.mobile_owner_process import adopt_desktop
                adopt_desktop()
            session["owner"] = True
            return None
        return jsonify({"error": "Открой Джарвиса в отдельной вкладке браузера"}), 403
    if not request.path.startswith("/api/"):
        return None
    header = request.headers.get("X-Jarvis-Token", "")
    browser = session.get("owner") is True and hmac.compare_digest(header.encode(), token.encode())
    if bearer or browser:
        if (not bearer and request.method not in {"GET", "HEAD", "OPTIONS"}
                and not request.headers.get("Origin")
                and request.headers.get("Sec-Fetch-Site") != "same-origin"):
            return jsonify({"error": "Не подтверждён источник запроса"}), 403
        return None
    downloads = (request.path.startswith("/api/clients/export/file/")
                 or request.path.startswith("/api/pdf/file/")
                 or request.path == "/api/diary/get")
    if (downloads and request.method in {"GET", "HEAD"} and session.get("owner") is True
            and request.headers.get("Sec-Fetch-Site") == "same-origin"
            and request.headers.get("Sec-Fetch-Dest") in {"document", "video", "audio", "empty"}):
        return None
    if request.path == "/api/health" and request.method in {"GET", "HEAD"}:
        return jsonify({"service": "jarvis", "status": "running"})
    return jsonify({"error": "Требуется сессия владельца. Открой Джарвиса заново."}), 401


@app.errorhandler(RequestEntityTooLarge)
def upload_too_large(_error):
    return jsonify({"ok": False, "error": "Файл или запрос слишком большой."}), 413


def synchronized(lock):
    """Сериализовать обработчик Flask без изменения его имени и API."""
    def decorate(func):
        @wraps(func)
        def wrapped(*args, **kwargs):
            with lock:
                return func(*args, **kwargs)
        return wrapped
    return decorate


def diagnostika():
    """Log available providers and configuration at startup."""
    def modul(name):
        try:
            __import__(name); return "есть"
        except Exception:
            return "НЕ установлен"
    log.info("Старт. Режим=%s | openai=%s | anthropic=%s | локальная=%s",
             config.MODE, modul("openai"), modul("anthropic"), config.LOCAL_BASE_URL)


# Цвет узла зависит от провайдера — видно, где Claude, а где GPT.
PROVIDER_COLOR = {"anthropic": "claude", "openai": "gpt"}
# Нормализованные списки расширений дневника, чтобы быстро и безопасно валидировать имя
# файла в upload API независимо от формата записи ('.webm' и 'webm').
DIARY_ALLOWED_EXTENSIONS = {e.lower() for e in diary.AUDIO_EXTENSIONS}
DIARY_ALLOWED_EXTENSIONS_NO_DOT = {e.lower().lstrip(".") for e in diary.AUDIO_EXTENSIONS}
DIARY_MIME_MAP = {
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/ogg": ".ogg",
    "video/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "video/mp4": ".mp4",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/x-m4v": ".m4v",
    "audio/mpeg": ".mp3",
    "audio/mpg": ".mp3",
    "application/octet-stream": "",
}


def _format_bytes(size_bytes: int) -> str:
    """Читабельный формат размера для уведомлений интерфейса."""
    value = max(0, int(size_bytes or 0))
    if value < 1024:
        return f"{value} B"
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024:
            return f"{value:.1f} {unit}"
    return f"{value:.1f} PB"


def _is_allowed_ext(ext: str) -> bool:
    value = (ext or "").lower().strip()
    return value in DIARY_ALLOWED_EXTENSIONS or value.lstrip(".") in DIARY_ALLOWED_EXTENSIONS_NO_DOT

def podskazka(err):
    """Превращает техническую ошибку в понятную подсказку: на что смотреть."""
    return utils.describe_error(err)


def build_graph():
    agn = agents.get_active_agents()
    nodes = [{"id": "orkestrator", "label": "Оркестратор", "type": "agent", "provider": "—"}]
    for a in agn:
        nodes.append({"id": a["id"], "label": a["label"], "type": "agent",
                      "provider": a["provider"], "web_search": a.get("web_search", False)})
    nodes.append({"id": "pamyat", "label": "Общая память", "type": "memory", "provider": "—"})
    edges = [{"source": "orkestrator", "target": a["id"]} for a in agn]
    edges += [{"source": a["id"], "target": "pamyat"} for a in agn]
    return nodes, edges


def demo_rezhim():
    """Demo mode only in cloud without API keys."""
    if config.MODE == "offline":
        return False
    return not (utils.check_provider_available("anthropic") or utils.check_provider_available("openai"))


@app.route("/")
@app.route("/index.html")
def index():
    import agent_team

    oauth_connected = False
    if request.args.get("state") and (
        request.args.get("code") or request.args.get("error")
    ):
        if request.args.get("error"):
            # Внешняя страница не получает session/capability на ошибочном
            # callback. Следующий явный переход уже same-origin.
            return app.response_class(
                '<!doctype html><html lang="ru"><meta charset="utf-8"><title>Подключение отменено</title>'
                '<p>Подключение календаря отменено.</p><a href="/?panel=calendar&calendar=cancelled">Вернуться в Джарвиса</a></html>',
                mimetype="text/html",
            )
        try:
            google_calendar.finish_oauth(
                str(request.args.get("state") or ""),
                str(request.args.get("code") or ""),
            )
            session["owner"] = True
            oauth_connected = True
        except Exception as exc:
            return _calendar_error_response(exc)
    response = send_from_directory("interface", "index.html", conditional=False)
    response.direct_passthrough = False
    token = json.dumps("" if request.environ.get("sputnik.paired_device") else app.config["JARVIS_API_TOKEN"])
    team_enabled = json.dumps(agent_team.default_chat_enabled())
    clean_callback = "history.replaceState(null,'','/?panel=calendar&calendar=connected');\n" if oauth_connected else ""
    bootstrap = ("<script>\n(() => {\n'use strict';\n" + clean_callback +
                 f"const token={token};\n"
                 "window.SputnikDevice=token?'mac':'android';\n"
                 f"window.JarvisAgentTeamDefaultEnabled={team_enabled};\n"
                 "const original=window.fetch.bind(window);\n"
                 "window.fetch=(input, options={})=>{\n"
                 "options=options||{};\n"
                 "const url=new URL(input instanceof Request?input.url:String(input), location.href);\n"
                 "if(url.origin===location.origin && url.pathname.startsWith('/api/')){\n"
                 "const headers=new Headers(options.headers||(input instanceof Request?input.headers:undefined));\n"
                 "headers.set('X-Jarvis-Token',token);\n"
                 "return original(input,{...options,headers,credentials:'same-origin'});\n"
                 "}\nreturn original(input,options);\n};\n})();\n</script>")
    response.set_data(response.get_data().replace(b"<head>", b"<head>" + bootstrap.encode("utf-8"), 1))
    # Flask static-file validators must not cache another process's capability.
    response.headers.pop("ETag", None)
    response.headers.pop("Last-Modified", None)
    return response


@app.route("/api/graph")
def graph():
    nodes, edges = build_graph()
    return jsonify({"nodes": nodes, "edges": edges, "demo": demo_rezhim(), "mode": config.MODE})


@app.route("/api/health")
def health():
    """Состояние обязательных и дополнительных компонентов Джарвиса."""
    import system_health

    port = int(os.environ.get("PORT", "5050"))
    payload = system_health.collect(BASE, port=port)
    return jsonify(payload), 200 if payload["ok"] else 503


@app.route("/api/local-models", methods=["GET", "POST"])
def local_models():
    """Проверить установленные модели или выбрать одну для следующего запуска."""
    import db
    import local_model_setup

    if request.method == "GET":
        result, _ = local_model_setup.inspect_models()
        return jsonify(result), 200, {"Cache-Control": "no-store"}

    data = request.get_json(silent=True)
    choice_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(choice_id, str) or len(choice_id) != 64:
        return jsonify({"ok": False, "error": "Укажи установленную локальную модель."}), 400
    result, choices = local_model_setup.inspect_models()
    choice = choices.get(choice_id)
    if choice is None:
        if result.get("lmstudio_error"):
            return jsonify({"ok": False, "error": "Не удалось проверить список LM Studio. Повтори выбор."}), 503
        return jsonify({"ok": False, "error": "Модель больше недоступна. Обнови список."}), 409
    try:
        local_model_setup.save_preference(db.DB_FILE, choice)
    except OSError:
        log.warning("Не удалось сохранить настройку локальной модели")
        return jsonify({"ok": False, "error": "Не удалось сохранить выбор модели."}), 500
    return jsonify({"ok": True, "restart_required": choice_id != result["current_id"]})


@app.route("/api/selfcode/scan")
def selfcode_scan():
    """Что Джарвис заметил: ошибки и недовольства, которые стоит починить."""
    import self_code
    return jsonify({"проблемы": self_code.scan(), "файлы": self_code.editable_files()})


@app.route("/api/selfcode/list")
def selfcode_list():
    import self_code
    return jsonify({"предложения": self_code.list_proposals()})


@app.route("/api/selfcode/propose", methods=["POST"])
def selfcode_propose():
    """Сгенерировать правку файла. Ничего не применяет."""
    import self_code
    d = request.json or {}
    return jsonify(self_code.propose(d.get("файл", ""), d.get("задача", "")))


@app.route("/api/selfcode/diff")
def selfcode_diff():
    import self_code
    return jsonify({"diff": self_code.get_diff(request.args.get("id", ""))})


@app.route("/api/selfcode/apply", methods=["POST"])
def selfcode_apply():
    """Передать правку в Action Center; без него код не меняется."""
    import self_code
    d = request.json or {}
    return jsonify(self_code.request_apply(d.get("id", "")))


@app.route("/api/selfcode/rollback", methods=["POST"])
def selfcode_rollback():
    import self_code
    return jsonify(self_code.request_rollback((request.json or {}).get("id", "")))


@app.route("/api/obsidian/status")
def obsidian_status():
    """Связь с Obsidian без абсолютных путей и содержимого заметок."""
    import system_health

    response = jsonify(system_health.obsidian_status())
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/self-test", methods=["POST"])
def self_test_start():
    """Запустить полную безопасную самопроверку в отдельном потоке."""
    import self_test

    port = int(os.environ.get("PORT", "5050"))
    payload, already_running = self_test.start(BASE, port=port)
    response = jsonify(
        {
            "run_id": payload["run_id"],
            "status": payload["status"],
            "already_running": already_running,
        }
    )
    response.status_code = 202
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/self-test/<run_id>")
def self_test_status(run_id):
    """Состояние конкретной полной самопроверки без приватных данных."""
    import self_test

    try:
        payload = self_test.snapshot(run_id)
    except KeyError:
        return jsonify({"error": "Проверка не найдена"}), 404
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/run", methods=["POST"])
def run():
    data = request.json or {}
    zadacha = data.get("zadacha", "").strip()
    if not zadacha:
        return jsonify({"error": "Пустая задача"}), 400

    shagi = []
    requested_run_id = _requested_run_id(data)
    persist_chat = bool(data.get("persist_chat"))

    if demo_rezhim():
        for a in agents.get_active_agents():
            w = " · 🔎 веб-поиск" if a.get("web_search") else ""
            shagi.append({"node": a["id"], "provider": a["provider"], "web_search": a.get("web_search", False),
                          "text": f"(демо · {a['provider']}{w}) {a['label']} сделал свою часть работы."})
        if persist_chat:
            answer = "\n\n".join(step["text"] for step in shagi)
            with _chat_lock:
                history = _load_chat()
                history.extend(({"role": "user", "text": zadacha}, {"role": "assistant", "text": answer}))
                _save_chat(history)
        return jsonify({"demo": True, "shagi": shagi, "run_id": requested_run_id})

    # Real mode: run orchestration with new modular system
    skill_id = data.get("skill") or None
    import progress
    try:
        run_id = progress.start(task=zadacha, mode="team", run_id=requested_run_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    try:
        result = agents.orchestrate_command(zadacha, skill_id=skill_id)
    except progress.RunCancelled:
        progress.finish(cancelled=True, run_id=run_id)
        return jsonify({"error": "Запрос остановлен", "cancelled": True, "run_id": run_id}), 409
    except Exception as exc:
        progress.finish(error=exc, run_id=run_id)
        raise
    else:
        if progress.is_cancel_requested(run_id):
            progress.finish(cancelled=True, run_id=run_id)
            return jsonify({"error": "Запрос остановлен", "cancelled": True, "run_id": run_id}), 409
        progress.finish(run_id=run_id)
    for step in result.get("steps", []):
        shagi.append({
            "node": step.get("agent_id"),
            "provider": step.get("provider"),
            "web_search": step.get("web_search", False),
            "text": step.get("output") or step.get("error_msg", "Unknown error"),
            "status": step.get("status"),
        })

    if persist_chat:
        answer = "\n\n".join(step["text"] for step in shagi if step.get("text"))
        if not answer:
            answer = "Команда завершила задачу без текстового ответа."
        with _chat_lock:
            history = _load_chat()
            history.extend(({"role": "user", "text": zadacha}, {"role": "assistant", "text": answer}))
            _save_chat(history)

    return jsonify({"demo": False, "shagi": shagi, "skill": result.get("skill"), "run_id": run_id})


@app.route("/api/progress")
def api_progress():
    """Живой прогресс текущего прогона агентов (для опроса из интерфейса)."""
    import progress
    return jsonify(progress.snapshot(request.args.get("run_id") or None))


@app.route("/api/progress/<run_id>/cancel", methods=["POST"])
def api_progress_cancel(run_id):
    """Мягко попросить текущий запуск завершиться при ближайшей безопасной точке."""
    import progress
    accepted = progress.request_cancel(run_id)
    if not accepted:
        return jsonify({"error": "Запуск не найден или уже завершён"}), 404
    return jsonify({"ok": True, "run_id": run_id, "cancel_requested": True})


# ----- Чат с ИИ (быстрый, одна модель + инструменты + история) -----
CHAT_FILE = os.environ.get("CHAT_FILE", os.path.join(BASE, "chat_history.json"))
_chat_lock = threading.RLock()
CHAT_ROLE = (
    identity.UNIVERSAL_AGENT_ROLE
    + " "
    "Отвечай по-русски, дружелюбно и по делу, помни контекст беседы. "
    "ГЛАВНОЕ ПРАВИЛО: у тебя есть инструменты, и вопросы о делах пользователя "
    "решаются ТОЛЬКО через них, а не по памяти. Клиенты — crm_clients. "
    "ЖК, застройщики, комиссии — developers_info. Любые числа и расчёты — "
    "calculate. Задачи и напоминания — task_add / task_list. Деньги — "
    "finance_add / finance_report. «Что я говорил раньше» — past_talks. "
    "Свежее из интернета — web_search. Встречи — calendar_upcoming. "
    "Ответ общими словами там, где можно взять точные данные, считается ошибкой. "
    "Сначала вызови инструмент, потом отвечай. "
    "Не выдумывай факты о ЖК: если не уверен — проверь через инструменты. "
    "Дату и время бери только из блока SYSTEM DATE AND TIME в запросе."
)


def _load_chat():
    return storage.load_json(CHAT_FILE, [])


def _save_chat(msgs):
    storage.save_json(CHAT_FILE, msgs[-200:])


def _chat_provider_model():
    if config.MODE == "offline":
        return "local", config.MODEL_LOCAL
    if config.has_provider_access("anthropic"):
        return "anthropic", config.MODEL_CLAUDE_SMART
    return "openai", config.MODEL_GPT


def _requested_run_id(data):
    """Принять безопасный клиентский id, чтобы UI сразу мог следить за своим запуском."""
    value = str((data or {}).get("run_id") or "").strip()
    if not value:
        return None
    if len(value) > 80 or not all(char.isalnum() or char in "-_" for char in value):
        raise ValueError("Неверный run_id")
    return value


@app.route("/api/chat/history")
def chat_history():
    return jsonify({"messages": _load_chat()})


@app.route("/api/chat/clear", methods=["POST"])
def chat_clear():
    return _pending_action_response("clear_chat", {})


@app.route("/api/agent-team")
def agent_team_info():
    """Роли локальной команды; настройки передаются с конкретным запросом."""
    import agent_team
    return jsonify({
        "defaults": {**agent_team.default_settings(), "enabled": agent_team.default_chat_enabled()},
        "local_only": True,
        "agents": [
            {"id": "assistant", "label": "Исполнитель", "description": "Собирает данные и использует инструменты"},
            {"id": "analyst", "label": "Аналитик", "description": "Проверяет факты, расчёты и пропуски"},
            {"id": "editor", "label": "Редактор", "description": "Готовит один итоговый ответ"},
        ],
    })


@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.json or {}
    if not isinstance(data, dict) or not isinstance(data.get("message", ""), str):
        return jsonify({"error": "Сообщение должно быть строкой"}), 400
    msg = data.get("message", "").strip()
    if not msg:
        return jsonify({"error": "Пустое сообщение"}), 400
    import agent_team
    try:
        team_settings = agent_team.validate_settings(data["team"]) if "team" in data else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    use_team = bool(team_settings and team_settings["enabled"])

    # Запуск существует уже во время ожидания общей истории и подготовки
    # контекста. Иначе ранний Stop получал 404, а команда начинала работу
    # после того, как браузер уже прекратил ожидание ответа.
    import progress
    try:
        run_id = progress.start(
            task=msg,
            mode="team" if use_team else ("thorough" if bool(data.get("thorough")) else "chat"),
            run_id=_requested_run_id(data),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    try:
        return _run_chat_locked(data, msg, team_settings, run_id)
    except progress.RunCancelled:
        progress.finish(cancelled=True, run_id=run_id)
        return jsonify({"error": "Запрос остановлен", "cancelled": True, "run_id": run_id}), 409
    except Exception:
        # Ошибки подготовки/сохранения также завершают progress, не публикуя
        # содержимое файлов, запрос или исключение внешней библиотеки.
        progress.finish(error=RuntimeError("Чат не завершил запрос"), run_id=run_id)
        return jsonify({"error": "Не удалось завершить запрос. Проверь состояние локального Джарвиса.",
                        "run_id": run_id}), 500


def _task_list_answer(message):
    """Короткие запросы списка задач читают тот же план, что и экран «Сегодня»."""
    question = " ".join(message.casefold().strip(" .!?…").split())
    today = {"задачи на сегодня", "мои задачи на сегодня", "покажи задачи на сегодня",
             "какие задачи на сегодня", "какие у меня задачи на сегодня"}
    overdue = {"просроченные задачи", "мои просроченные задачи", "покажи просроченные задачи",
               "какие задачи просрочены", "что у меня просрочено"}
    if question not in today and question not in overdue:
        return day_dispatcher.schedule_chat_answer(question)
    overview = day_dispatcher.get_overview()
    groups = [("overdue", "Просроченные задачи")]
    if question in today:
        groups.append(("today", "Задачи на сегодня"))
    sections = []
    for bucket, title in groups:
        tasks = [task for task in overview["timeline"] if task["bucket"] == bucket and not task["done"]]
        if not tasks:
            continue
        lines = [f"{title} ({len(tasks)})"]
        for task in tasks[:5]:
            due = str(task.get("due") or "").replace("T", " ")
            when = due[:16] if bucket == "overdue" else task.get("time")
            prefix = f"{when} — " if when else ""
            lines.append(f"• {prefix}{task['text']}")
        if len(tasks) > 5:
            lines.append(f"Ещё {len(tasks) - 5} в разделе «Задачи».")
        sections.append("\n".join(lines))
    if sections:
        return "\n\n".join(sections)
    return "Просроченных задач нет." if question in overdue else "На сегодня задач нет. Просроченных тоже нет."


@synchronized(_chat_lock)
def _run_chat_locked(data, msg, team_settings, run_id):
    """Выполнить уже зарегистрированный запрос под блокировкой истории."""
    import agent_team
    import progress
    use_team = bool(team_settings and team_settings["enabled"])
    progress.raise_if_cancelled()

    history = _load_chat()
    progress.raise_if_cancelled()
    previous_user = next(
        (item.get("text", "") for item in reversed(history)
         if item.get("role") == "user"),
        "",
    )

    # Текущая дата и время — системные факты, их нельзя поручать модели:
    # локальные веса могут уверенно назвать дату из обучающих данных.
    document_request = re.fullmatch(
        r"(?:найди\s+в\s+документах|найди\s+точное\s+место)\s*[:,—-]?\s+(.+)",
        msg.strip(), flags=re.I | re.S,
    )
    extras = {}
    if document_request:
        query = document_request[1].strip().strip("«»")
        hits = agent_core.search_index(query, limit=8, locations=True)
        # Ссылке нужны только координаты. Не дублируем текст документа в истории чата.
        links = [{key: hit[key] for key in ("source_id", "position", "path", "label", "highlights")} for hit in hits]
        extras = {"documents": links}
        if hits:
            direct_answer = "Документы найдены. Выберите результат, чтобы открыть нужное место."
        else:
            direct_answer = "Совпадений в индексе нет. Выбрать папку или обновить индекс можно в разделе «Память»."
    elif meeting_brief.requested(msg):
        direct_answer = "Открываю подготовку к ближайшей встрече."
        extras = {"meeting_brief": True}
    elif pledge_group := diary_pledges.chat_group(msg):
        direct_answer = diary_pledges.chat_answer(pledge_group)
        extras = {"pledge_group": pledge_group}
    else:
        direct_answer = utils.system_fact_answer(msg, previous_user=previous_user) or _task_list_answer(msg)
    if direct_answer:
        progress.raise_if_cancelled()
        history.append({"role": "user", "text": msg})
        history.append({"role": "assistant", "text": direct_answer, **extras})
        _save_chat(history)
        progress.finish(run_id=run_id)
        return jsonify({"answer": direct_answer, "run_id": run_id, **extras})

    # Контекст модели: последние реплики дословно + справка о том, что было
    # раньше. До этого сюда шли только шесть последних сообщений — всё, что
    # обсуждали до них, для Джарвиса переставало существовать.
    try:
        import сжатие
        ctx = сжатие.контекст(history)
    except progress.RunCancelled:
        raise
    except Exception as e:
        log.warning("Сжатие истории не сработало: %s", e)
        ctx = "\n".join(
            ("Пользователь: " if m["role"] == "user" else "Ассистент: ") + m["text"]
            for m in history[-8:]
        )
    progress.raise_if_cancelled()
    user_context = utils.load_user_context()
    progress.raise_if_cancelled()
    personal_memory = diary.get_personal_memory()
    progress.raise_if_cancelled()
    task = (
        utils.current_datetime_context()
        + "\n\n"
        + (
            f"ПОСТОЯННАЯ ПАМЯТЬ О ПОЛЬЗОВАТЕЛЕ:\n{user_context}\n\n"
            if user_context else ""
        )
        + (
            f"ЛИЧНАЯ ПАМЯТЬ:\n{personal_memory}\n\n"
            if personal_memory else ""
        )
        + (f"История беседы:\n{ctx}\n\n" if ctx else "")
        + f"Пользователь: {msg}"
    )

    # Маленькая модель часто забывает про инструменты. Смотрим на текст
    # обычными правилами и подсказываем, что здесь явно нужен инструмент.
    try:
        import tool_hints
        hint = tool_hints.hint_for(msg)
        if hint:
            task += "\n\n" + hint
    except progress.RunCancelled:
        raise
    except Exception as e:
        log.debug("Подсказка по инструментам пропущена: %s", e)
    progress.raise_if_cancelled()

    # «Тщательно» — после ответа подключается второй агент-критик
    thorough = bool(data.get("thorough"))

    provider, model = _chat_provider_model()
    team_result = None
    try:
        import models
        progress.set_phase("analyzing", "🧠 Джарвис думает")
        if use_team:
            team_result = agent_team.invoke_team_chat(task, CHAT_ROLE, reasoning=team_settings["reasoning"])
            answer = team_result["answer"]
        else:
            answer = models.query_agent(
                provider=provider, model=model, role=CHAT_ROLE, task=task, web_search=True,
                mode="PERSONAL",
            )
        if not use_team and thorough and answer and not progress.is_cancel_requested(run_id):
            progress.set_phase("analyzing", "🔍 Проверяю ответ (тщательный режим)")
            critic_role = (
                identity.UNIVERSAL_AGENT_ROLE
                + " Тебе показали черновик ответа. "
                "Про себя проверь: нет ли выдуманных фактов, что упущено, что важнее для дела. "
                "Затем напиши финальный ответ пользователю — живым человеческим языком, на «ты». "
                "НИКОГДА не пиши «Критика», «Риск», «Упущено», «Приоритет», не разбирай "
                "работу по пунктам — человеку нужен только сам ответ. Только по-русски."
            )
            improved = models.query_agent(
                provider=provider, model=model, role=critic_role,
                task=f"Вопрос пользователя:\n{msg}\n\nЧерновик ответа:\n{answer}",
                web_search=False,
                mode="PERSONAL",
            )
            if improved:
                answer = improved
    except progress.RunCancelled:
        progress.finish(cancelled=True, run_id=run_id)
        return jsonify({"error": "Запрос остановлен", "cancelled": True, "run_id": run_id}), 409
    except models.UnsupportedReasoningError as exc:
        progress.finish(error=exc, run_id=run_id)
        return jsonify({"error": str(exc), "error_code": "agent_team_reasoning_unsupported",
                        "run_id": run_id}), 422
    except agent_team.TeamRunError as exc:
        progress.finish(error=exc, run_id=run_id)
        return jsonify({"error": str(exc), "error_code": exc.error_code,
                        "team_steps": exc.steps, "run_id": run_id}), 502
    except Exception as e:
        if use_team:
            # Черновик и ошибка не превращаются в успешный финал в истории.
            progress.finish(error=RuntimeError("Команда не завершила запрос"), run_id=run_id)
            return jsonify({"error": "Команда не завершила запрос. Проверь доступность локальной модели.",
                            "error_code": "agent_team_failed", "run_id": run_id}), 502
        log.error("Чат упал: %s\n%s", e, traceback.format_exc())
        answer = "⚠ " + podskazka(e)
        progress.finish(error=e, run_id=run_id)
    else:
        if progress.is_cancel_requested(run_id):
            progress.finish(cancelled=True, run_id=run_id)
            return jsonify({"error": "Запрос остановлен", "cancelled": True, "run_id": run_id}), 409

    progress.raise_if_cancelled()
    history.append({"role": "user", "text": msg})
    history.append({"role": "assistant", "text": answer})
    _save_chat(history)
    progress.finish(run_id=run_id)
    result = {"answer": answer, "run_id": run_id}
    if team_result is not None:
        result["team_steps"] = team_result["steps"]
    return jsonify(result)


# ----- Навыки (Skills) -----

@app.route("/api/skills")
def skills_list():
    """Список всех навыков (без тела — только метаданные)."""
    items = []
    for s in skills_module.load_skills():
        items.append({
            "id": s["id"],
            "name": s["name"],
            "triggers": s["triggers"],
            "schedule": s["schedule_raw"],
        })
    return jsonify({"skills": items, "dir": config.SKILLS_DIR})


@app.route("/api/skill")
def skill_get():
    """Полный текст навыка по id."""
    skill_id = request.args.get("id", "").strip()
    skill = skills_module.get_skill(skill_id) if skill_id else None
    if not skill:
        return jsonify({"error": "Навык не найден"}), 404
    return jsonify({
        "id": skill["id"],
        "name": skill["name"],
        "triggers": skill["triggers"],
        "schedule": skill["schedule_raw"],
        "body": skill["body"],
    })


@app.route("/api/skills/drafts")
def skill_drafts_list():
    """Неактивные черновики, созданные самообучением."""
    import self_learning
    return jsonify({"drafts": self_learning.list_skill_drafts()})


@app.route("/api/skills/draft")
def skill_draft_get():
    import self_learning
    content = self_learning.read_skill_draft(request.args.get("id", ""))
    if content is None:
        return jsonify({"error": "Черновик не найден"}), 404
    return jsonify({"content": content})


@app.route("/api/skills/draft/approve", methods=["POST"])
def skill_draft_approve():
    """Передать активацию черновика в Action Center."""
    import self_learning
    return jsonify(self_learning.request_approve_draft((request.json or {}).get("id", "")))


@app.route("/api/skills/run", methods=["POST"])
def skill_run():
    """Запустить навык вручную: {"id": "...", "zadacha": "..."} ."""
    data = request.json or {}
    skill_id = (data.get("id") or "").strip()
    skill = skills_module.get_skill(skill_id) if skill_id else None
    if not skill:
        return jsonify({"error": "Навык не найден"}), 404

    zadacha = (data.get("zadacha") or "").strip() or f"Выполни навык: {skill['name']}"
    result = agents.orchestrate_command(zadacha, skill_id=skill["id"])
    return jsonify({
        "skill": skill["name"],
        "shagi": [
            {
                "node": s.get("agent_id"),
                "provider": s.get("provider"),
                "text": s.get("output") or s.get("error_msg", ""),
                "status": s.get("status"),
            }
            for s in result.get("steps", [])
        ],
    })


def run_scheduled_skill(skill_id: str):
    """Задача планировщика: выполнить навык автоматически."""
    skill = skills_module.get_skill(skill_id)
    if not skill:
        log.warning("Навык по расписанию не найден: %s", skill_id)
        return
    log.info("Автозапуск навыка по расписанию: %s", skill["name"])
    try:
        agents.orchestrate_command(
            f"Автоматический запуск по расписанию. Выполни навык: {skill['name']}",
            skill_id=skill["id"],
        )
    except Exception as e:
        log.error("Ошибка автозапуска навыка %s: %s", skill_id, e)


@app.route("/api/log")
def get_log():
    """Последние строки журнала ошибок — для вкладки «Журнал».

    Новые строки уже проходят через RedactingFilter при записи, но этот
    эндпоинт читает файл напрямую — редакция здесь второй, независимый слой
    на случай старых строк или будущего кода, который пишет в LOG_FILE в
    обход logger.py (АУДИТ-КОДА-2026-08-21.md, SEC-02: `/api/log` отдавал
    сырые строки, и это был прямой путь наружу для утёкшего Telegram token).
    """
    if not os.path.exists(LOG_FILE):
        return jsonify({"log": "Пока ошибок нет — журнал пуст."})
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-60:]
        return jsonify({"log": log_module._redact_secrets("".join(lines)) or "Журнал пуст."})
    except Exception as e:
        return jsonify({"log": f"Не удалось прочитать журнал: {e}"})


# ----- Просмотр и правка файлов из интерфейса -----
RAZRESHENO = {"main.py", "README.md", "requirements.txt", ".env.example", "pamyat.json"}


@app.route("/api/files")
def files():
    return jsonify({"files": sorted(f for f in RAZRESHENO if os.path.exists(os.path.join(BASE, f)))})


@app.route("/api/file")
def read_file():
    name = request.args.get("name", "")
    if name not in RAZRESHENO:
        return jsonify({"error": "Файл недоступен"}), 400
    path = os.path.join(BASE, name)
    if not os.path.exists(path):
        return jsonify({"content": ""})
    with open(path, "r", encoding="utf-8") as f:
        return jsonify({"content": f.read()})


@app.route("/api/file", methods=["POST"])
def save_file():
    data = request.json or {}
    name = data.get("name", "")
    if name not in RAZRESHENO:
        return jsonify({"error": "Файл недоступен"}), 400
    if name in {"main.py", "requirements.txt", "pamyat.json"}:
        return jsonify({"error": "Этот файл доступен только для чтения. Код изменяется через Самодоработку, память — через её инструменты."}), 403
    content = data.get("content", "")
    if not isinstance(content, str):
        return jsonify({"error": "Содержимое должно быть текстом"}), 400
    path = os.path.join(BASE, name)
    if os.path.islink(path):
        return jsonify({"error": "Символическая ссылка недоступна для записи"}), 403
    storage.save_text(path, content)
    return jsonify({"ok": True})


# ----- База объектов (каталог ЖК) — хранится в objekty.json -----
OBJ_FILE = os.environ.get("OBJ_FILE", os.path.join(BASE, "objekty.json"))


def _load_objects():
    return storage.load_json(OBJ_FILE, [])


def _save_objects(items):
    storage.save_json(OBJ_FILE, items)


@app.route("/api/objects")
def objects_list():
    return jsonify({"objects": _load_objects()})


@app.route("/api/diary/list")
def diary_list():
    try:
        files = diary.list_recording_statuses(agent_core.list_diary())
        # не возвращаем абсолютные пути клиенту
        for f in files:
            f.pop("path", None)
        return jsonify({"diary": files})
    except Exception as e:
        log.error("Ошибка чтения дневника: %s", e)
        return jsonify({"error": str(e)}), 500


def _stream_size_and_rewind(file_storage, max_bytes: int) -> tuple[int | None, bool]:
    """Определить размер загружаемого файла и вернуть к началу потока.

    Возвращает (size, truncated), где truncated=True, если для проверки размера
    чтение остановилось на max_bytes+1 и файл не был полностью прочитан.
    """
    content_length = file_storage.content_length
    if content_length is not None and content_length > 0:
        try:
            return max(int(content_length), 0), False
        except (TypeError, ValueError):
            pass

    if max_bytes <= 0:
        return None, False

    stream = file_storage.stream
    if hasattr(stream, "seek") and hasattr(stream, "tell"):
        try:
            pos = stream.tell()
            stream.seek(0, os.SEEK_END)
            size = int(stream.tell())
            stream.seek(pos)
            return size, False
        except (OSError, ValueError):
            try:
                stream.seek(0)
            except Exception:
                pass

    # На некоторых оболочках поток может быть не seekable (например, edge-кейсы
    # интеграционных тестов). Читаем максимум max_bytes+1, чтобы не перегружать RAM
    # и безрисково определить превышение лимита.
    try:
        head = stream.read(max_bytes + 1)
    except Exception:
        return None, False

    if head is None:
        return 0, False
    if not isinstance(head, (bytes, bytearray)):
        head = bytes(head)

    truncated = len(head) > max_bytes
    if not truncated:
        try:
            rest = stream.read()
            if rest:
                head = bytes(head) + rest
        except Exception:
            pass

    file_storage.stream = io.BytesIO(head)
    return len(head), bool(truncated)


def _save_unique_upload(directory, uploaded, allowed_extensions, max_bytes, *, image=False):
    """Сохранить ограниченный поток, не заменяя одноимённый оригинал.

    Content hash даёт повторному запросу тот же путь; atomic link исключает
    overwrite и гонку между параллельными загрузками без рабочего JSON-индекса.
    """
    original = unicodedata.normalize("NFC", utils.sanitize_filename(uploaded.filename or "загрузка.txt"))
    original = "".join(character for character in original if ord(character) >= 32 and ord(character) != 127)
    stem, ext = os.path.splitext(original)
    ext = ext.lower()
    if ext not in allowed_extensions:
        raise ValueError("Неподдерживаемый формат файла")
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".upload-", dir=directory)
    digest = hashlib.sha256()
    size, head = 0, b""
    try:
        with os.fdopen(fd, "wb") as target:
            while True:
                chunk = uploaded.stream.read(min(1024 * 1024, max_bytes - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise RequestEntityTooLarge()
                if len(head) < 16:
                    head += chunk[:16 - len(head)]
                digest.update(chunk)
                target.write(chunk)
            if not size:
                raise ValueError("Файл пуст")
            signatures = {
                ".png": head.startswith(b"\x89PNG\r\n\x1a\n"),
                ".jpg": head.startswith(b"\xff\xd8\xff"),
                ".jpeg": head.startswith(b"\xff\xd8\xff"),
                ".webp": head.startswith(b"RIFF") and head[8:12] == b"WEBP",
            }
            if image and not signatures.get(ext):
                raise ValueError("Содержимое не соответствует формату изображения")
            target.flush()
            os.fsync(target.fileno())
        safe_stem = stem.lstrip(". ") or "загрузка"
        while len(safe_stem.encode("utf-8")) > 150:
            safe_stem = safe_stem[:-1]
        name = f"{safe_stem}-{digest.hexdigest()}{ext}"
        path = os.path.join(directory, name)
        try:
            os.link(temporary, path)
            created = True
        except FileExistsError:
            created = False
        return path, created
    finally:
        os.unlink(temporary)


def _send_private_file(directory, name, extensions):
    """send_from_directory сам по себе не блокирует symlink за пределы root."""
    if (not name or os.path.basename(name) != name or name.startswith(".")
            or os.path.splitext(name)[1].lower() not in extensions):
        return jsonify({"error": "Неверное имя файла"}), 400
    root = os.path.realpath(directory)
    target = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(target) != root:
        return jsonify({"error": "Файл находится вне разрешённого каталога"}), 403
    return send_from_directory(root, name)


def _normalize_audio_ext(filename: str) -> str:
    """Нормализовать расширение загружаемого файла для аудиодневника."""
    raw_ext = os.path.splitext((filename or "").strip())[1].lower()
    if raw_ext:
        return raw_ext
    return f".{(filename.split('.')[-1] if '.' in filename else '').lower()}" if filename else ""


def _guess_audio_ext(file_storage) -> str:
    """Вывести допустимое расширение для загрузки даже без расширения имени."""
    ext = _normalize_audio_ext(getattr(file_storage, "filename", "") or "")
    if _is_allowed_ext(ext):
        return ext

    mime = (getattr(file_storage, "mimetype", "") or "").strip().lower()
    mime = mime.split(";")[0].strip()
    if not mime:
        return ""
    return DIARY_MIME_MAP.get(mime, "")


@app.route("/api/diary/status")
def diary_status():
    """Локальный статус Whisper: без сети и без загрузки модели в память."""
    response = jsonify(diary.whisper_status())
    response.headers["Cache-Control"] = "no-store"
    return response


def _calendar_error_response(exc):
    if isinstance(exc, google_calendar.CalendarNotReady):
        return jsonify({"error": str(exc)}), 409
    if isinstance(exc, (TypeError, ValueError)):
        return jsonify({"error": str(exc)}), 400
    if isinstance(exc, google_calendar.CalendarError):
        return jsonify({"error": str(exc)}), 502
    log.error("Google Calendar: внутренняя ошибка без публикации деталей")
    return jsonify({"error": "Не удалось выполнить действие Google Calendar."}), 500


@app.route("/api/meeting-brief", methods=["GET", "POST"])
def prepare_meeting():
    try:
        choice = request.get_json(silent=True) if request.method == "POST" else None
        event_id = request.args.get("event", "")
        if request.method == "POST" and (not isinstance(choice, dict) or not event_id):
            raise ValueError("Для привязки нужен выбранный проект и конкретная встреча.")
        return jsonify(meeting_brief.prepare(event_id, request.args.get("source", ""), choice))
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/google-calendar/status")
def google_calendar_status():
    response = jsonify(google_calendar.status())
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/google-calendar/credentials", methods=["POST"])
def google_calendar_credentials():
    uploaded = request.files.get("file")
    if uploaded is None:
        return jsonify({"error": "Выбери JSON-файл Google OAuth."}), 400
    try:
        response = jsonify(google_calendar.save_client_secret(
            uploaded.stream.read(google_calendar.MAX_SECRET_BYTES + 1)
        ))
        response.headers["Cache-Control"] = "no-store"
        return response
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/google-calendar/connect", methods=["POST"])
def google_calendar_connect():
    try:
        return jsonify({"authorization_url": google_calendar.begin_oauth()})
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/google-calendar/callback")
def google_calendar_callback():
    if request.args.get("error"):
        return redirect("/?panel=calendar&calendar=cancelled")
    try:
        google_calendar.finish_oauth(
            str(request.args.get("state") or ""),
            str(request.args.get("code") or ""),
        )
        return redirect("/?panel=calendar&calendar=connected")
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/google-calendar/events")
def google_calendar_events():
    try:
        days = int(request.args.get("days", "7"))
        response = jsonify({
            "events": google_calendar.list_upcoming(days),
            "timezone": google_calendar.DEFAULT_TIMEZONE,
        })
        response.headers["Cache-Control"] = "no-store"
        return response
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/google-calendar/events", methods=["POST"])
def google_calendar_event_create():
    try:
        action = google_calendar.queue_create_action(request.json or {})
        return jsonify({"requires_confirmation": True, "action": action}), 202
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/google-calendar/disconnect", methods=["POST"])
def google_calendar_disconnect():
    try:
        action = action_center.create_action(
            title="Отключить Google Calendar",
            description="Локальный токен будет удалён. События в Google не изменятся.",
            kind="calendar.disconnect",
            payload={},
            handler=lambda _payload: google_calendar.disconnect(),
        )
        return jsonify({"requires_confirmation": True, "action": action}), 202
    except Exception as exc:
        return _calendar_error_response(exc)


@app.route("/api/diary/upload", methods=["POST"])
def diary_upload():
    if "file" not in request.files:
        return jsonify({"error": "Нет файла"}), 400
    f = request.files["file"]
    raw_name = (f.filename or "").strip()
    file_ext = _guess_audio_ext(f)
    if not _is_allowed_ext(file_ext):
        return jsonify({
            "error": "Неподдерживаемый формат файла для дневника."
            if raw_name
            else "Укажите аудио/видео файл (mp3, m4a, wav, webm, mp4 и т.п.)."
        }), 415 if raw_name else 400

    if _is_allowed_ext(file_ext):
        ext = file_ext if file_ext.startswith(".") else f".{file_ext}"
    else:
        ext = _normalize_audio_ext(raw_name)

    max_file_bytes = int(getattr(config, "DIARY_MAX_FILE_BYTES", 0) or 0)
    actual_size, truncated = _stream_size_and_rewind(f, max_file_bytes)
    if max_file_bytes > 0 and actual_size is not None and actual_size > max_file_bytes:
        limit_mb = round(max_file_bytes / (1024 * 1024), 1)
        actual_mb = round(actual_size / (1024 * 1024), 1)
        return jsonify({
            "ok": False,
            "error": f"Файл слишком большой: {actual_mb:.1f} MB (лимит {limit_mb:.1f} MB).",
            "max_size_mb": limit_mb,
        }), 413

    if actual_size is None and max_file_bytes > 0 and truncated:
        return jsonify({
            "ok": False,
            "error": f"Файл слишком большой (лимит {round(max_file_bytes / (1024 * 1024), 1):.1f} MB).",
            "max_size_mb": round(max_file_bytes / (1024 * 1024), 1),
        }), 413

    if actual_size is None:
        log.info("Не удалось определить размер загружаемого файла; пробуем сохранить и обработать далее")

    try:
        p = agent_core.save_diary_file(f)
        if p is None:
            return jsonify({
                "ok": True,
                "duplicate": True,
                "message": "Эта запись уже была загружена — дубль пропущен.",
                "ext": ext,
                "transcribing": False,
            })
        # Расшифровка в фоне: заметка в дневник + пополнение личной памяти
        threading.Thread(target=_process_diary_safe, daemon=True).start()
        return jsonify({
            "ok": True,
            "duplicate": False,
            "message": "Файл загружен. Расшифровка запущена в фоне.",
            "path": os.path.relpath(p, BASE),
            "ext": ext,
            "size": actual_size,
            "size_human": _format_bytes(actual_size or 0),
            "transcribing": True,
        })
    except Exception as e:
        log.error("Ошибка сохранения дневника: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/whisper/cache")
def whisper_cache():
    """Размер и состояние HF-кэша Whisper, чтобы показывать прозрачную диагностику."""
    try:
        response = jsonify(diary.whisper_cache_status())
        response.headers["Cache-Control"] = "no-store"
        return response
    except Exception as e:
        log.error("Ошибка чтения статуса кэша Whisper: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/whisper/cache/clear", methods=["POST"])
def whisper_cache_clear():
    """Очистить локальный кэш Whisper (опционально dry_run)."""
    if diary.whisper_status().get("busy"):
        return jsonify({"error": "busy: очистка кэша во время работы Whisper невозможна."}), 409

    payload = request.get_json(silent=True) or {}
    dry_run = bool(payload.get("dry_run"))
    try:
        status = diary.clear_whisper_cache(dry_run=dry_run)
        status["ok"] = True if not status.get("error") else False
        status["busy"] = False
        return jsonify(status)
    except Exception as e:
        log.error("Ошибка очистки кэша Whisper: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/diary/stats")
def api_diary_stats():
    """Сводка по аудио/видео дневника и индексу обработки."""
    try:
        response = jsonify(diary.diary_stats())
        response.headers["Cache-Control"] = "no-store"
        return response
    except Exception as e:
        log.error("Ошибка чтения метрик дневника: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/diary/cleanup", methods=["POST"])
def api_diary_cleanup():
    """Удалить старые обработанные записи дневника по TTL (с dry_run для проверки)."""
    payload = request.get_json(silent=True) or {}
    try:
        retain_days = int(payload.get("retain_days", 30))
    except (TypeError, ValueError):
        return jsonify({"error": "retain_days должен быть числом"}), 400

    dry_run = bool(payload.get("dry_run", False))
    try:
        response = diary.cleanup_recordings(
            retain_days=retain_days,
            dry_run=dry_run,
        )
        response["ok"] = True
        response["mode"] = "dry_run" if dry_run else "cleanup"
        response = jsonify(response)
        response.headers["Cache-Control"] = "no-store"
        return response
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        log.error("Ошибка очистки записей дневника: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


def _process_diary_safe():
    """Фоновая обработка новых записей дневника (не роняет сервер)."""
    try:
        results = diary.process_new_recordings()
        if results:
            log.info("Дневник: обработано записей — %d", len(results))
    except Exception as e:
        log.error("Ошибка обработки дневника: %s", e)


def _cleanup_diary_safe():
    """Автоочистка дневника: удалить старые УЖЕ РАСШИФРОВАННЫЕ видео/аудио.

    Текст расшифровок и заметки остаются навсегда — удаляются только тяжёлые
    исходники (≈4 МБ на запись), которые уже отработаны и лежат в индексе.
    Срок хранения — .env: DIARY_RETAIN_DAYS (по умолчанию 30 дней; 0 = не чистить).
    """
    try:
        retain = int(os.environ.get("DIARY_RETAIN_DAYS", "30"))
    except (TypeError, ValueError):
        retain = 30
    if retain <= 0:
        return  # автоочистка отключена пользователем
    try:
        result = diary.cleanup_recordings(retain_days=retain)
        if result.get("removed"):
            log.info("Дневник: автоочистка удалила %d записей (%s), храним %d дн.",
                     result["removed"], result.get("size_human", "?"), retain)
    except Exception as e:
        log.error("Ошибка автоочистки дневника: %s", e)


@app.route("/api/diary/process", methods=["POST"])
def diary_process():
    """Расшифровать все новые записи сейчас (вручную)."""
    if diary.whisper_status().get("busy"):
        skipped_count = 0
        return jsonify({
            "ok": True,
            "busy": True,
            "processed": [],
            "skipped": [],
            "errors": [],
            "summary": {
                "processed": 0,
                "skipped": skipped_count,
                "errors": 0,
            },
            "message": "Расшифровка уже идёт в фоне.",
        }), 202
    try:
        payload = request.get_json(silent=True) or {}
        target_file = payload.get("file")
        force = bool(payload.get("force", False))
        include_skipped = bool(payload.get("include_skipped", True))

        if target_file:
            target_file = str(target_file).strip()

        results = diary.process_new_recordings(
            file=target_file or None,
            force=force,
            include_skipped=include_skipped,
        )
        processed = (results.get("processed") if isinstance(results, dict) else results)
        skipped = results.get("skipped") if isinstance(results, dict) else []
        errors = results.get("errors") if isinstance(results, dict) else []
        summary = results.get("summary", {}) if isinstance(results, dict) else {}

        payload = {
            "ok": True,
            "busy": False,
            "processed": [
                {
                    "file": r.get("file"),
                    "chars": len(r.get("text", "")),
                    "text": (r.get("text") or "")[:600],
                    "facts": r.get("facts", []),
                    "graph_links": r.get("graph_links", 0),
                    "duration_ms": int(r.get("duration_ms", 0) or 0),
                }
                for r in (processed if isinstance(processed, list) else [])
            ],
            "skipped": skipped if isinstance(skipped, list) else [],
            "errors": errors if isinstance(errors, list) else [],
            "summary": {
                "processed": int(summary.get("processed", 0)) if isinstance(summary, dict) else len(processed or []),
                "skipped": int(summary.get("skipped", 0)) if isinstance(summary, dict) else len(skipped or []),
                "errors": int(summary.get("errors", 0)) if isinstance(summary, dict) else len(errors or []),
                "reason_counts": summary.get("reason_counts", {}),
                "duration_ms": int(summary.get("duration_ms", 0)) if isinstance(summary, dict) else 0,
            },
        }
        return jsonify(payload)
    except RuntimeError as e:
        # например, не установлен faster-whisper
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        log.error("Ошибка расшифровки: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/google-calendar/conflicts", methods=["POST"])
def google_calendar_conflicts():
    try:
        payload = request.get_json(silent=True) or {}
        conflicts = google_calendar.find_conflicts(payload)
        return jsonify({
            "ok": True,
            "count": len(conflicts),
            "conflicts": conflicts,
        })
    except Exception as exc:
        return _calendar_error_response(exc)


@app.get("/api/diary/pledges")
def diary_pledge_list():
    try:
        data = diary_pledges.list_page(request.args.get("before", ""))
    except ValueError:
        return jsonify({"error": "Некорректная страница"}), 400
    except OSError:
        return jsonify({"error": "Не удалось прочитать дневник"}), 503
    response = jsonify(data)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/diary/pledge-action")
def diary_pledge_action():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Нужна карточка обещания."}), 400
    try:
        result = diary_pledges.change_tracking(
            payload.get("note"), payload.get("anchor"), payload.get("action"),
            payload.get("revision"), payload.get("due"), payload.get("task_id"))
    except diary_pledges.PledgeConflict as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        return jsonify({"error": "Реплика изменилась или недоступна. Обновите список."}), 404
    return jsonify(result)


@app.get("/api/diary/pledge-source")
def diary_pledge_source():
    try:
        data = diary_pledges.source(request.args.get("note", ""), request.args.get("anchor", ""),
                                   question=request.args.get("kind") == "question")
    except ValueError:
        return jsonify({"error": "Некорректная ссылка"}), 400
    except OSError:
        return jsonify({"error": "Реплика изменилась или была удалена. Обновите список."}), 404
    response = jsonify(data)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/diary/notes")
def diary_notes():
    """Список дневниковых заметок (расшифрованных)."""
    notes_dir = config.DIARY_NOTES_DIR
    if not os.path.isdir(notes_dir):
        return jsonify({"notes": []})
    notes = sorted(
        (n for n in os.listdir(notes_dir) if n.endswith(".md")), reverse=True
    )
    return jsonify({"notes": notes, "dir": notes_dir})


@app.route("/api/diary/note")
def diary_note():
    """Текст дневниковой заметки по имени файла."""
    name = request.args.get("name", "").strip()
    if not name or ".." in name or "/" in name or not name.endswith(".md"):
        return jsonify({"error": "Неверное имя"}), 400
    path = os.path.join(config.DIARY_NOTES_DIR, name)
    if not os.path.exists(path):
        return jsonify({"error": "Заметка не найдена"}), 404
    with open(path, "r", encoding="utf-8") as f:
        return jsonify({"name": name, "content": f.read()})


@app.route("/api/memory/personal")
def personal_memory():
    """Личная память (важное из дневника)."""
    return jsonify({"memory": diary.get_personal_memory(max_chars=100000)})


@app.route("/api/memory/personal/search")
def personal_memory_search():
    """Поиск по личной памяти: /api/memory/personal/search?q=тема&limit=10."""
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"error": "Пустой запрос"}), 400

    try:
        limit = int(request.args.get("limit", "20"))
    except (TypeError, ValueError):
        return jsonify({"error": "limit должен быть числом"}), 400
    limit = min(max(limit, 1), 100)

    try:
        max_chars = int(request.args.get("max_chars", "6000"))
    except (TypeError, ValueError):
        return jsonify({"error": "max_chars должен быть числом"}), 400

    try:
        context_chars = int(request.args.get("context_chars", "160"))
    except (TypeError, ValueError):
        return jsonify({"error": "context_chars должен быть числом"}), 400

    results = diary.search_personal_memory(
        q,
        max_results=limit,
        max_chars=max_chars,
        context_chars=context_chars,
    )
    return jsonify({"query": q, "results": results, "total": len(results)})


@app.route("/api/memory/personal/clear", methods=["POST"])
def personal_memory_clear():
    """Очистить личную память (через центр подтверждений)."""
    return _pending_action_response("clear_personal_memory", {})


@app.route("/api/memory/search")
def memory_search():
    """Поиск по общей памяти агентов: /api/memory/search?q=тема&limit=10."""
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"error": "Пустой запрос"}), 400

    try:
        limit = int(request.args.get("limit", "20"))
    except (TypeError, ValueError):
        return jsonify({"error": "limit должен быть числом"}), 400
    limit = min(max(limit, 1), 100)

    try:
        max_chars = int(request.args.get("max_chars", "6000"))
    except (TypeError, ValueError):
        return jsonify({"error": "max_chars должен быть числом"}), 400

    results = memory.search_memory(q, limit=limit, max_chars=max_chars)
    return jsonify({"query": q, "results": results, "total": len(results)})


@app.route("/api/memory/search/all")
def memory_search_all():
    """Найти записи памяти, связи графа и документы выбранной владельцем папки."""
    import knowledge_graph

    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"error": "Пустой запрос"}), 400

    try:
        limit = int(request.args.get("limit", "20"))
    except (TypeError, ValueError):
        return jsonify({"error": "limit должен быть числом"}), 400
    limit = min(max(limit, 1), 100)

    try:
        max_chars = int(request.args.get("max_chars", "6000"))
    except (TypeError, ValueError):
        return jsonify({"error": "max_chars должен быть числом"}), 400
    max_chars = 6000 if max_chars <= 0 else max_chars

    shared = memory.search_memory(q, limit=limit, max_chars=max_chars)
    personal = diary.search_personal_memory(
        q,
        max_results=limit,
        max_chars=max_chars,
        context_chars=min(200, max_chars // 2),
    )
    graph = knowledge_graph.query(q, max_edges=max(20, limit))
    documents = agent_core.search_index(q, limit=limit, locations=True)
    attachments = attachments_inbox.search(q)[:limit]
    return jsonify({
        "query": q,
        "shared": shared,
        "personal": personal,
        "knowledge_graph": graph,
        "documents": documents,
        "attachments": attachments,
        "counts": {
            "shared": len(shared),
            "personal": len(personal),
            "graph_lines": len([line for line in (graph or "").splitlines() if line.strip()]),
            "documents": len(documents),
            "attachments": len(attachments),
            "total": len(shared) + len(personal) + len(documents) + len(attachments),
        },
    })


@app.get("/api/index/passage/<source_id>/<int:position>")
def open_document_passage(source_id, position):
    passage = agent_core.document_passage(source_id, position)
    if passage is None:
        return jsonify({"error": "Файл изменён или недоступен. Обновите индекс и повторите поиск."}), 404
    return jsonify(passage)


@app.route("/api/knowledge-graph")
def knowledge_graph_api():
    """Граф знаний целиком (для визуализации) + статистика."""
    import knowledge_graph
    return jsonify({"graph": knowledge_graph.load_graph(),
                    "stats": knowledge_graph.stats()})


@app.route("/api/knowledge-graph/trend")
def knowledge_graph_trend_api():
    """История размера графа знаний; не оценка его полезности."""
    import knowledge_graph
    days = request.args.get("days", type=int) or 30
    return jsonify(knowledge_graph.growth_trend(days=max(1, min(days, 365))))


# ----- Личный помощник: бюджет и покупки -----
import finance
import tasks_planner
import day_dispatcher
import macos_notifications
from handoff import blueprint as handoff_blueprint
import attachments_inbox
import intake_actions
from casebook import blueprint as casebook_blueprint
from recurrence import blueprint as recurrence_blueprint

app.register_blueprint(casebook_blueprint)
app.register_blueprint(recurrence_blueprint)
intake_actions.register(app)
app.register_blueprint(handoff_blueprint)
attachments_inbox.register(app)


def _inbox_item(item):
    if item["source"] == "voice":
        import voice_inbox
        item["voice"] = voice_inbox.details(item["id"])
    elif item["source"] == "attachment":
        item["attachment"] = attachments_inbox.details(item["id"])
    return item


@app.route("/api/inbox", methods=["GET", "POST"])
def inbox_collection():
    import inbox
    try:
        if request.method == "GET":
            import voice_inbox
            voice_inbox.resume()
            attachments_inbox.resume()
            page = inbox.list_page(request.args.get("state", "open"), request.args.get("before"))
            page["items"] = [_inbox_item(item) for item in page["items"]]
            return jsonify(page)
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError("Введите текст входящего.")
        item = inbox.add(body.get("request_id"), body.get("text"), source_url=body.get("source_url", ""),
                         source="cabinet" if request.environ.get("sputnik.paired_device") else "mac")
        return jsonify({"item": item})
    except inbox.Conflict as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/inbox/<uuid:identity>")
def inbox_entry(identity):
    import inbox
    try:
        return jsonify({"item": _inbox_item(inbox.get(str(identity)))})
    except KeyError:
        return jsonify({"error": "Входящее не найдено."}), 404


@app.post("/api/inbox/<uuid:identity>/review")
def inbox_review(identity):
    import inbox
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError("Выберите действие с входящим.")
        item = inbox.review(identity, body.get("action"), body.get("tasks", []))
        return jsonify({"item": _inbox_item(item)})
    except KeyError:
        return jsonify({"error": "Входящее не найдено."}), 404
    except inbox.Conflict as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/inbox/<uuid:identity>/tasks/<int:task_id>/receive")
def inbox_receive_pledge(identity, task_id):
    import inbox
    if task_id >= 2**63:
        return jsonify({"error": "Договорённость не найдена."}), 404
    try:
        return jsonify({"item": _inbox_item(inbox.receive(identity, task_id))})
    except KeyError:
        return jsonify({"error": "Договорённость не найдена."}), 404


@app.get("/api/inbox/<uuid:identity>/voice/audio")
def inbox_voice_audio(identity):
    import voice_inbox
    return voice_inbox.audio(str(identity))


@app.post("/api/inbox/<uuid:identity>/voice/retry")
def inbox_voice_retry(identity):
    import voice_inbox
    return jsonify(voice_inbox.retry(str(identity)))


@app.get("/api/tasks/<int:task_id>")
def task_details(task_id):
    task = repo_tasks.get_task(task_id)
    if task is None:
        return jsonify({"error": "Задача удалена. Обновите карточку встречи."}), 404
    return jsonify(task)


@app.route("/api/tasks")
def tasks_get():
    include_done = request.args.get("include_done") == "1"
    return jsonify({"tasks": tasks_planner.list_tasks(
                        request.args.get("day") or None,
                        include_done=include_done,
                    ),
                    "plan": tasks_planner.today_plan_text()})


@app.get("/api/tasks/<int:task_id>/capture")
def captured_task_source(task_id):
    import quick_capture
    source = quick_capture.task_capture(task_id)
    if source:
        evidence = intake_actions.evidence(task_id)
        if evidence:
            source["intake"] = evidence
    return jsonify({"capture": source})


@app.route("/api/tasks/preview", methods=["POST"])
def tasks_preview():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        return jsonify({"error": "Ожидается строка задачи"}), 400
    return jsonify(tasks_planner.preview_quick_task(payload["text"]))


@app.route("/api/tasks", methods=["POST"])
def tasks_post():
    d = request.json or {}
    if d.get("done") is not None:
        return jsonify({"ok": tasks_planner.complete_task(d["done"])})
    if d.get("remove") is not None:
        return _pending_action_response("delete_task", {"id": d["remove"]})
    text = (d.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Пустая задача"}), 400
    request_id = d.get("request_id")
    if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
        return jsonify({"error": "Неверный идентификатор запроса"}), 400
    try:
        entry = tasks_planner.add_task(text, d.get("due", ""), request_id=request_id)
    except repo_tasks.TaskCreationConflict as exc:
        return jsonify({"error": str(exc)}), 409
    return jsonify({"ok": True, "entry": entry})


@app.route("/api/day/overview")
def day_overview():
    """Единый план дня, настройки напоминаний и журнал действий."""
    payload = day_dispatcher.get_overview()
    payload["notification_available"] = macos_notifications.is_available()
    return jsonify(payload)


@app.route("/api/day/trend")
def day_trend():
    """Завершения через диспетчер дня; история не охватывает старый API задач."""
    import repo_tasks
    days = request.args.get("days", type=int) or 14
    return jsonify(repo_tasks.completion_trend(days=max(1, min(days, 90))))


@app.route("/api/day/schedule", methods=["POST"])
def day_schedule():
    try:
        return jsonify(day_dispatcher.preview_schedule(request.get_json(silent=True)))
    except (ValueError, google_calendar.CalendarError) as exc:
        return _calendar_error_response(exc)


@app.route("/api/day/action", methods=["POST"])
def day_action():
    """Завершить или перенести конкретную задачу из диспетчера."""
    data = request.json or {}
    action = str(data.get("action") or "").strip().lower()
    try:
        if action == "complete":
            result = day_dispatcher.complete(data.get("task_id"))
        elif action == "snooze":
            result = day_dispatcher.snooze(
                data.get("task_id"),
                data.get("minutes"),
            )
        elif action == "tomorrow":
            result = day_dispatcher.move_to_tomorrow(data.get("task_id"))
        elif action == "complete_overdue":
            result = day_dispatcher.complete_overdue()
        elif action == "calendar":
            payload = day_dispatcher.task_calendar_payload(
                data.get("task_id"),
                now=None,
                duration_minutes=data.get("duration_minutes", data.get("minutes", 60)),
            )
            payload["timezone"] = google_calendar.DEFAULT_TIMEZONE
            action_payload = google_calendar.queue_create_action(payload)
            return jsonify(
                {"requires_confirmation": True, "action": action_payload}
            ), 202
        else:
            return jsonify({"error": "Неизвестное действие диспетчера"}), 400
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    if not result.get("ok"):
        return jsonify({"error": "Не удалось выполнить действие", "result": result}), 404
    return jsonify({"ok": True, "result": result})


@app.route("/api/day/export", methods=["POST"])
def day_export():
    """
    Экспорт текущего дня в единый текстовый срез для копипасты.
    """
    payload = day_dispatcher.get_overview()
    summary = payload.get("summary") or {}
    timeline = payload.get("timeline") or []

    completed = [item for item in timeline if item.get("bucket") == "completed"]
    pending = [item for item in timeline if item.get("bucket") != "completed"]
    lines = [
        f"День: {payload.get('date', '')}",
        f"Панель: всего {summary.get('active', 0)} задач",
        f"Просрочено: {summary.get('overdue', 0)} · скоро: {summary.get('today', 0)}",
        "",
        "В работе:",
    ]
    for item in pending:
        status = str(item.get("status") or "")
        due = item.get("due") or "без срока"
        text = item.get("text") or "Задача"
        lines.append(f"- [{status}] {text} ({due})")
    lines.append("")
    lines.append(f"Выполнено: {summary.get('completed_today', 0)}")
    if completed:
        lines.append("Готово за день:")
        for item in completed:
            lines.append(f"- {item.get('text') or 'Задача'}")
    return jsonify(
        {
            "ok": True,
            "text": "\n".join(lines).strip(),
            "filename": f"day_{payload.get('date', 'today')}.txt",
            "summary": summary,
        }
    )


@app.route("/api/day/settings", methods=["POST"])
def day_settings():
    """Настройки утреннего обзора и опережающих уведомлений."""
    try:
        settings = day_dispatcher.update_settings(request.json or {})
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "settings": settings})


@app.route("/api/personality")
def personality_get():
    """Текущий постоянный профиль характера (personality.py, Этап 5)."""
    import personality
    return jsonify({"ok": True, "profile": personality.get_profile().to_dict()})


@app.route("/api/personality", methods=["PUT"])
def personality_set():
    """Изменить профиль. Единственный путь его поменять — этот маршрут: у
    модели нет инструмента для этого (см. web_tools._TOOL_FUNCTIONS), только
    явное действие человека в браузере через тот же локальный API-периметр,
    что и остальной UI (127.0.0.1)."""
    import personality
    try:
        profile = personality.set_profile(**(request.json or {}))
    except personality.PersonalityError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "profile": profile.to_dict()})


@app.route("/api/personality/reset", methods=["POST"])
def personality_reset():
    """Вернуть черты и режим к значениям по умолчанию."""
    import personality
    profile = personality.reset_profile()
    return jsonify({"ok": True, "profile": profile.to_dict()})


def _deliver_day_notification(notification):
    """Передать безопасное событие диспетчера системному уведомлению macOS."""
    subtitle = notification.get("due") or notification.get("date") or ""
    return macos_notifications.notify(
        notification.get("title") or "Джарвис",
        notification.get("message") or "",
        subtitle=str(subtitle),
    )


def _poll_day_dispatcher_safe():
    """Фоновая минутная проверка без остановки APScheduler при ошибке данных."""
    try:
        result = day_dispatcher.poll(notifier=_deliver_day_notification)
        if result.get("failures"):
            log.warning(
                "Диспетчер дня: не доставлено уведомлений — %d",
                len(result["failures"]),
            )
        return result
    except Exception as exc:
        log.error("Ошибка диспетчера дня: %s", exc)
        return {"enabled": False, "notifications": [], "failures": [{"error": "poll_failed"}]}


def _reconcile_outbox_safe():
    """Фоновая минутная реконсиляция транзакционного outbox.

    Восстанавливает только известные результаты и истёкшие лизы. Не
    забирает PENDING и не вызывает провайдера: отправка разрешена лишь
    для конкретной записи после подтверждения владельца. HELD никогда
    не повторяется автоматически, только через Центр действий."""
    try:
        import outbox_worker
        return outbox_worker.reconcile_once()
    except Exception as exc:
        log.error("Ошибка реконсиляции outbox: %s", exc)
        return []


@app.route("/api/finance")
def finance_summary():
    month = request.args.get("month") or None
    return jsonify({"summary": finance.month_summary(month),
                    "recent": finance.recent_transactions()})


@app.route("/api/finance/trend")
def finance_trend_api():
    """Помесячный cashflow: доход, расход и баланс; не накопления."""
    months = request.args.get("months", type=int) or 6
    return jsonify(finance.trend(months=max(1, min(months, 24))))


@app.route("/api/finance", methods=["POST"])
def finance_add_api():
    d = request.json or {}
    try:
        entry = finance.add_transaction(
            float(d.get("amount", 0)), d.get("category", "прочее"),
            d.get("note", ""), d.get("kind", "expense"))
    except (TypeError, ValueError):
        return jsonify({"error": "Неверная сумма"}), 400
    return jsonify({"ok": True, "entry": entry})


@app.route("/api/finance/delete", methods=["POST"])
def finance_delete_api():
    return _pending_action_response("delete_finance", {"id": (request.json or {}).get("id")})


@app.route("/api/finance/budget", methods=["POST"])
def finance_budget_api():
    d = request.json or {}
    try:
        finance.set_budget(d.get("category", ""), float(d.get("limit", 0)))
    except (TypeError, ValueError):
        return jsonify({"error": "Неверный лимит"}), 400
    return jsonify({"ok": True})


@app.route("/api/shopping")
def shopping_get():
    return jsonify({"items": finance.shopping_list()})


@app.route("/api/shopping", methods=["POST"])
def shopping_post():
    d = request.json or {}
    if d.get("toggle") is not None:
        return jsonify({"ok": finance.shopping_toggle(d["toggle"])})
    if d.get("remove") is not None:
        return _pending_action_response("delete_shopping", {"id": d["remove"]})
    item = (d.get("item") or "").strip()
    if not item:
        return jsonify({"error": "Пустой пункт"}), 400
    return jsonify({"ok": True, "entry": finance.shopping_add(item)})


# ----- Личные цели (Командный центр, Phase 2 "Личное развитие" / Phase 3 -----
# ----- "Goal progress") -----
import repo_goals


def _json_object():
    """Вернуть JSON-object запроса или ``None`` для любого другого JSON.

    ``request.json or {}`` опасен для truthy list/string: следующий ``.get``
    превращает клиентскую ошибку в HTML 500. Новые endpoints целей держат
    один предсказуемый JSON-контракт и отвечают JSON 400.
    """
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


def _positive_integer(value, *, label="идентификатор"):
    """Строго положительный integer без bool, float и неканоничных строк."""
    if isinstance(value, bool):
        raise ValueError(f"Неверный {label}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.isascii() and value.isdigit() and not value.startswith("0"):
        parsed = int(value)
    else:
        raise ValueError(f"Неверный {label}")
    if parsed <= 0:
        raise ValueError(f"Неверный {label}")
    return parsed


@app.route("/api/goals")
def goals_get():
    status = request.args.get("status", "active")
    return jsonify({"goals": repo_goals.list_goals(status or None)})


@app.route("/api/goals", methods=["POST"])
def goals_post():
    d = _json_object()
    if d is None:
        return jsonify({"error": "Ожидался JSON-объект"}), 400
    try:
        goal = repo_goals.add_goal(
            d.get("title", ""), d.get("target_value", 0),
            category=d.get("category", "личное"),
            current_value=d.get("current_value", 0),
            unit=d.get("unit", ""), deadline=d.get("deadline"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "goal": goal})


@app.route("/api/goals/progress", methods=["POST"])
def goals_progress():
    d = _json_object()
    if d is None:
        return jsonify({"error": "Ожидался JSON-объект"}), 400
    try:
        goal_id = _positive_integer(d.get("id"), label="идентификатор цели")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        goal = repo_goals.update_progress(goal_id, d.get("current_value", 0))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if goal is None:
        return jsonify({"error": "Цель не найдена"}), 404
    return jsonify({"ok": True, "goal": goal})


@app.route("/api/goals/delete", methods=["POST"])
def goals_delete():
    d = _json_object()
    if d is None:
        return jsonify({"error": "Ожидался JSON-объект"}), 400
    try:
        goal_id = _positive_integer(d.get("id"), label="идентификатор цели")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return _pending_action_response("delete_goal", {"id": goal_id})


# ----- Разговоры с клиентами -----
import conversations


@app.route("/api/conversations")
def conversations_list():
    return jsonify({"transcripts": conversations.list_transcripts(),
                    "dir": conversations.CONVERSATIONS_DIR})


@app.route("/api/conversations/upload", methods=["POST"])
def conversations_upload():
    if "file" not in request.files:
        return jsonify({"error": "Нет файла"}), 400
    f = request.files["file"]
    try:
        path, created = _save_unique_upload(
            conversations.CONVERSATIONS_DIR, f,
            diary.AUDIO_EXTENSIONS | conversations.TEXT_EXTENSIONS,
            CONVERSATION_UPLOAD_BYTES,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 415
    name = os.path.basename(path)
    if not created:
        return jsonify({"ok": True, "name": name, "duplicate": True, "processing": False})
    threading.Thread(target=_process_conversations_safe, daemon=True).start()
    return jsonify({"ok": True, "name": name, "processing": True})


@app.route("/api/conversations/paste", methods=["POST"])
def conversations_paste():
    """Вставить переписку текстом: {"text": "...", "name": "собеседник"}."""
    d = request.json or {}
    text = (d.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Пустой текст"}), 400
    conversations.ensure_dirs()
    name = utils.sanitize_filename(
        (d.get("name") or "переписка").strip() + "-"
        + __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S") + ".txt")
    storage.save_text(os.path.join(conversations.CONVERSATIONS_DIR, name), text)
    results = conversations.process_new_conversations()
    return jsonify({"ok": True, "results": results})


@app.route("/api/conversations/process", methods=["POST"])
def conversations_process():
    return jsonify({"results": conversations.process_new_conversations()})


@app.route("/api/screenshot/upload", methods=["POST"])
def screenshot_upload():
    """Скриншот переписки → vision-модель → разбор как разговор."""
    import screenshots
    if "file" not in request.files:
        return jsonify({"error": "Нет файла"}), 400
    f = request.files["file"]
    name = utils.sanitize_filename(
        f.filename or f"скрин-{int(__import__('time').time())}.png")
    ext = os.path.splitext(name)[1].lower()
    if ext not in screenshots.IMAGE_EXTENSIONS:
        return jsonify({"error": "Нужна картинка (png/jpg/webp)"}), 400
    try:
        path, created = _save_unique_upload(
            screenshots.SCREENSHOTS_DIR, f, screenshots.IMAGE_EXTENSIONS,
            SCREENSHOT_UPLOAD_BYTES, image=True,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 415
    if not created:
        return jsonify({"ok": True, "duplicate": True, "processing": False,
                        "name": os.path.basename(path)})
    result = screenshots.process_screenshot(path)
    return jsonify(result)


@app.route("/api/clients/export", methods=["POST"])
def clients_export():
    """Выгрузить клиентов в xlsx (формат рабочей таблицы)."""
    import export_clients
    try:
        path = export_clients.export_xlsx()
    except ImportError:
        return jsonify({"error": "Не установлен openpyxl. Выполни: "
                                 "python3 -m pip install --user openpyxl"}), 500
    except Exception as e:
        log.error("Ошибка экспорта: %s", e)
        return jsonify({"error": str(e)}), 500
    name = os.path.basename(path)
    return jsonify({"ok": True, "name": name,
                    "url": f"/api/clients/export/file/{name}"})


@app.route("/api/clients/export/file/<path:name>")
def clients_export_file(name):
    import export_clients
    return _send_private_file(export_clients.EXPORT_DIR, name, {".xlsx"})


def _напомнить(заголовок: str, текст: str, подзаголовок: str = "",
               в_телефон: str = "") -> None:
    """Показать локальное уведомление macOS без внешней отправки.

    Фоновые напоминания не получают разрешение писать в мессенджеры.
    Параметр в_телефон сохранён для совместимости и не используется.
    """
    на_маке = macos_notifications.notify(заголовок, текст, subtitle=подзаголовок)
    if not на_маке:
        log.warning("Напоминание «%s» не показано на Mac", заголовок)


def _evening_ping():
    """Вечерняя пятиминутка: напомнить рассказать, как прошёл день."""
    _напомнить(
        "Джарвис · вечерний итог",
        "Расскажи, как прошёл день — обновим клиентов и соберём план на завтра.",
        подзаголовок="Открой «Сегодня» → «Итог дня»",
    )


@app.route("/api/call-list")
def call_list_route():
    """
    Лист обзвона на сегодня для панели «Сегодня».

    Дату можно передать (?дата=ДД.ММ.ГГГГ) — нужно, чтобы посмотреть
    вчерашний лист или проверить работу правил, не переставляя часы.
    """
    import call_list as call_list_module

    запрошенная = (request.args.get("дата") or "").strip()
    на_дату = None
    if запрошенная:
        на_дату = call_list_module.разобрать_дату(запрошенная)
        if на_дату is None:
            return jsonify({"error": "Дата не разобрана, ожидаю ДД.ММ.ГГГГ"}), 400

    try:
        лист = call_list_module.лист_обзвона(на_дату)
    except Exception as exc:                      # noqa: BLE001 — маршрут не должен падать
        log.warning("Лист обзвона не собрался: %s", exc)
        return jsonify({"error": "Лист обзвона не собрался", "clients": []}), 500

    return jsonify({
        "clients": лист,
        "всего": len(лист),
        "текст": call_list_module.текстом(лист),
    })


def _morning_call_list_ping():
    """
    Утреннее уведомление в 08:00: сколько человек в листе и кто первый.

    В само уведомление помещается только вершина листа — остальное открывается
    в панели. Уведомление на семь имён не читают.
    """
    import call_list as call_list_module

    try:
        лист = call_list_module.лист_обзвона()
    except Exception as exc:                      # noqa: BLE001
        log.warning("Утренний лист обзвона не собрался: %s", exc)
        return

    if not лист:
        # Пустой лист — хорошая новость, но уведомлением по ней не будим:
        # уведомление «ничего не нужно» приучает не открывать уведомления.
        log.info("Утренний лист обзвона пуст — просроченных звонков нет")
        return

    первый = лист[0]
    просрочка = первый.get("просрочено_дней")
    хвост = (f", просрочка {просрочка} дн." if просрочка else "")

    _напомнить(
        f"Джарвис · обзвон: {len(лист)} чел.",
        f"Первый — {первый.get('имя') or 'без имени'}{хвост}",
        подзаголовок="Открой «Сегодня» → «Обзвон»",
    )


@app.route("/api/improve")
def improve_report():
    """Как я работаю: замер качества, идущие опыты, слабые места."""
    import self_improve
    return jsonify({"отчёт": self_improve.report(),
                    "неделя": self_improve.measure(
                        since=__import__("datetime").datetime.now()
                        - __import__("datetime").timedelta(days=7)),
                    "по_навыкам": self_improve.measure_by_skill(),
                    "опыт": self_improve.active_experiment()})


@app.route("/api/improve/check", methods=["POST"])
def improve_check():
    """Подвести итог идущего опыта (обычно делается само по расписанию)."""
    import self_improve
    force = bool((request.json or {}).get("force"))
    return jsonify(self_improve.check_experiment(force=force))


def видимая(имя, функция, значок="⚙️"):
    """Обернуть фоновую работу так, чтобы её было видно в интерфейсе.

    Раньше ночные задачи шли молча: окно пустое, а Джарвис в это время
    что-то делает. Понять, занят он или завис, было нельзя. Обёртка
    заводит запись в списке фоновых процессов и закрывает её в любом
    случае — даже если внутри всё упало.
    """
    def запуск(*args, **kwargs):
        import progress
        with progress.фоновая_задача(имя, значок=значок) as задача:
            задача.шаг("идёт…")
            return функция(*args, **kwargs)
    запуск.__name__ = getattr(функция, "__name__", "job")
    return запуск


def _обновить_цены_safe():
    """Ночное обновление цен по ЖК — понемногу, чтобы не долбить поисковики.

    До 25 устаревших проектов за проход. Недоступный источник не стирает
    последнюю известную цену; срок полного обхода зависит от доступности
    страниц и очереди повторных попыток.
    """
    try:
        import prices
        итог = prices.обновить_по_расписанию(максимум=25)
        if итог.get("ok") and итог.get("обошли"):
            log.info("Цены обновлены: %s из %s ЖК с ценой",
                     итог.get("с_ценой"), итог.get("обошли"))
    except Exception as e:
        log.warning("Ночное обновление цен не удалось: %s", e)


def _improve_check_safe():
    """Еженедельная проверка: помогло изменение или откатить."""
    try:
        import self_improve
        if self_improve.active_experiment():
            result = self_improve.check_experiment()
            if result.get("ok"):
                log.info("Самоулучшение: %s", result.get("итог"))
    except Exception as e:
        log.warning("Проверка самоулучшения не удалась: %s", e)


@app.route("/api/mcp")
def mcp_status():
    """Состояние подключённых MCP-серверов и их инструментов."""
    import mcp_client
    return jsonify({"серверы": mcp_client.status(),
                    "настройка": mcp_client.CONFIG_FILE})


@app.route("/api/mcp/connect", methods=["POST"])
def mcp_connect():
    """Переподключить MCP-серверы (после правки настроек)."""
    import mcp_client
    try:
        result = mcp_client.connect_all()
    except Exception as e:
        log.error("Ошибка подключения MCP: %s", e)
        return jsonify({"error": str(e)}), 500
    return jsonify({"ok": True, "подключено": result})


@app.route("/api/analytics")
def analytics_view():
    """Сводка для экрана аналитики (всё локально, без выдумок)."""
    import analytics
    return jsonify(analytics.summary())


@app.route("/api/conversations/note")
def conversations_note():
    name = request.args.get("name", "").strip()
    if not name or ".." in name or "/" in name or not name.endswith(".md"):
        return jsonify({"error": "Неверное имя"}), 400
    path = os.path.join(conversations.CONVERSATIONS_DIR,
                        conversations.TRANSCRIPTS_SUBDIR, name)
    if not os.path.exists(path):
        return jsonify({"error": "Не найдено"}), 404
    with open(path, "r", encoding="utf-8") as f:
        return jsonify({"name": name, "content": f.read()})


def _process_conversations_safe():
    try:
        results = conversations.process_new_conversations()
        if results:
            log.info("Разговоры: обработано %d", len(results))
    except Exception as e:
        log.error("Ошибка обработки разговоров: %s", e)


# ----- Жизненный цикл сервера (автозавершение при закрытии окна) -----
_heartbeat = {"last": 0.0, "seen": False}


@app.route("/api/heartbeat", methods=["GET", "POST"])
def heartbeat():
    """Интерфейс пингует нас, пока открыт. Пропали пинги — выключаемся."""
    import time as _time
    _heartbeat["last"] = _time.time()
    _heartbeat["seen"] = True
    return jsonify({"ok": True})


@app.route("/api/shutdown", methods=["POST"])
def shutdown():
    """Любое выключение сначала появляется в центре подтверждений."""
    return _pending_action_response("shutdown", {})


def _watchdog():
    """Автозавершение: окно закрыто (нет пингов 90 сек) → сервер гаснет.
    Работает только при запуске через Агенты.app (AGENTS_AUTOSTOP=1)."""
    import time as _time
    while True:
        _time.sleep(15)
        if _heartbeat["seen"] and _time.time() - _heartbeat["last"] > 90:
            log.info("Окно закрыто — автозавершение сервера")
            _exit_runtime(0)


@app.route("/api/dialog/clear", methods=["POST"])
def dialog_clear():
    """Начать новый диалог (агенты забудут историю разговора)."""
    memory.clear_dialog()
    return jsonify({"ok": True})


@app.route("/api/style/learn", methods=["POST"])
def style_learn():
    """«Учись у меня»: извлечь стиль из примеров сообщений."""
    import self_learning
    return jsonify(self_learning.learn_style())


@app.route("/api/style")
def style_get():
    import self_learning
    return jsonify({"style": self_learning.get_style(),
                    "dir": self_learning._style_examples_dir()})


@app.route("/api/style/example", methods=["POST"])
def style_example():
    """Добавить пример сообщения текстом: {"text": "..."}."""
    import self_learning
    d = request.json or {}
    text = (d.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Пустой текст"}), 400
    directory = self_learning._style_examples_dir()
    os.makedirs(directory, exist_ok=True)
    from datetime import datetime as _dt
    name = f"пример-{_dt.now().strftime('%Y%m%d-%H%M%S')}.txt"
    with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
        f.write(text)
    return jsonify({"ok": True, "name": name})


@app.route("/api/feedback", methods=["POST"])
def feedback():
    """Оценка последнего ответа агентов: {"vote": "up"|"down", "comment": "..."}."""
    import self_learning
    d = request.json or {}
    ok = self_learning.log_feedback(d.get("vote", "up"), d.get("comment", ""))
    return jsonify({"ok": ok})


@app.route("/api/pdf", methods=["POST"])
def pdf_make():
    """Собрать PDF-карточку из текста: {"text": "...", "title": "...", "client": "..."}."""
    import pdf_export
    d = request.json or {}
    text = (d.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Пустой текст"}), 400
    try:
        path = pdf_export.make_pdf(
            text,
            title=(d.get("title") or "Подборка новостроек").strip(),
            client=(d.get("client") or "").strip(),
            contact=(d.get("contact") or "").strip())
    except ImportError:
        return jsonify({"error": "Не установлен reportlab. Выполни: "
                                 "python3 -m pip install --user reportlab"}), 500
    except Exception as e:
        log.error("Ошибка PDF: %s", e)
        return jsonify({"error": str(e)}), 500
    name = os.path.basename(path)
    return jsonify({"ok": True, "name": name, "url": f"/api/pdf/file/{name}"})


@app.route("/api/pdf/file/<path:name>")
def pdf_file(name):
    """Отдать готовый PDF (только из папки подборок)."""
    import pdf_export
    return _send_private_file(pdf_export.PDF_DIR, name, {".pdf"})


@app.route("/api/learn/run", methods=["POST"])
def learn_run():
    """Запустить анализ опыта → неактивные черновики навыков."""
    import self_learning
    result = self_learning.learn_cycle(force=True)
    return jsonify(result)


@app.route("/api/learn/experience")
def learn_experience():
    """Журнал опыта (последние записи)."""
    import self_learning
    return jsonify({"experience": self_learning.recent_experience()})


def _learn_job():
    """Ежедневный цикл самообучения (планировщик)."""
    import self_learning
    try:
        result = self_learning.learn_cycle()
        if result.get("created") or result.get("updated"):
            log.info("Самообучение: черновики %s, черновики уточнений %s",
                     result["created"], result["updated"])
    except Exception as e:
        log.error("Ошибка цикла самообучения: %s", e)


def _snapshot_knowledge_graph_safe():
    """Ежедневный снимок числа узлов/связей графа знаний
    (knowledge_graph.growth_trend). Идемпотентно на
    день сама функция, try/except здесь — только чтобы сбой не уронил
    остальные задачи планировщика."""
    try:
        import knowledge_graph
        knowledge_graph.record_daily_snapshot()
    except Exception as e:
        log.warning("Снимок графа знаний не удался: %s", e)


@app.route("/api/knowledge-graph/search")
def knowledge_graph_search():
    """Поиск подграфа: /api/knowledge-graph/search?q=тема"""
    import knowledge_graph
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"error": "Пустой запрос"}), 400
    return jsonify({"result": knowledge_graph.query(q)})


@app.route("/api/diary/get")
def diary_get():
    """Возвращает файл видеодневника по имени (безопасно, только из папки diary)."""
    name = request.args.get("name", "").strip()
    return _send_private_file(agent_core.DIARY_DIR, name, DIARY_ALLOWED_EXTENSIONS)


@app.route("/api/diary/delete", methods=["POST"])
def diary_delete():
    data = request.json or {}
    name = (data.get("name") or "").strip()
    if not name or ".." in name or name.startswith("/"):
        return jsonify({"error": "Неверное имя файла"}), 400
    path = os.path.join(agent_core.DIARY_DIR, name)
    if not os.path.exists(path):
        return jsonify({"error": "Файл не найден"}), 404
    return _pending_action_response("delete_diary", {"name": name})


def _mac_selection(command):
    # command — константа вызывающего кода. Пользователь выбирает путь в системном окне.
    script = 'try\nreturn POSIX path of (' + command + ')\non error number -128\nreturn ""\nend try'
    result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True,
                            text=True, timeout=180, check=True)
    return result.stdout.removesuffix("\n")


def _update_command(script, action):
    """Запустить фиксированную операцию обновления, без ключей рабочего профиля."""
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL")
           if key in os.environ}
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    try:
        proc = subprocess.run([sys.executable, "-I", "-B", os.path.join(BASE, "scripts", script), action],
                              cwd=BASE, env=env, capture_output=True, text=True, timeout=150)
        result = json.loads(proc.stdout)
        if not isinstance(result, dict):
            raise ValueError("JSON")
        if proc.returncode and result.get("ok") is not False:
            raise ValueError("status")
        return result
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"ok": False, "message": "Служба обновлений недоступна. Повторите проверку."}


@app.get("/api/updates")
def updates_status():
    from scripts import install_update_agent
    result = _update_command("sputnik_update.py", "status")
    result["automatic"] = install_update_agent.status(Path(BASE))
    return jsonify(result)


@app.post("/api/updates/check")
def updates_check():
    # Скачивание и проверка разрешены при работающем сервере.
    return jsonify(_update_command("sputnik_update.py", "sync"))


@app.post("/api/updates/automatic")
def updates_configure():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or type(body.get("enabled")) is not bool:
        return jsonify({"error": "Укажите, включить ли автоматические обновления."}), 400
    action = "enable" if body["enabled"] else "disable"
    result = _update_command("install_update_agent.py", action)
    return jsonify(result)


def _mobile_operation(action, *args):
    import mobile_companion
    from scripts import install_mobile_agent as mobile
    try:
        return jsonify(getattr(mobile, action)(Path(BASE), *args))
    except (mobile.MobileAgentError, mobile_companion.MobileError) as exc:
        return jsonify({"error": str(exc)}), 409
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        return jsonify({"error": "Служба связи с Android временно недоступна."}), 503


@app.get("/api/mobile")
def mobile_status():
    return _mobile_operation("status")


@app.post("/api/mobile/connection")
def mobile_connection():
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or type(body.get("enabled")) is not bool
            or (body.get("host") is not None and not isinstance(body["host"], str))):
        return jsonify({"error": "Укажите состояние связи и выбранную сеть Mac."}), 400
    return _mobile_operation("configure", body["enabled"], body.get("host"))


@app.post("/api/mobile/pair")
def mobile_pair():
    return _mobile_operation("pairing")


@app.post("/api/mobile/revoke")
def mobile_revoke():
    return _mobile_operation("revoke")


@app.get("/api/meeting-calendar")
def local_calendar_info():
    return jsonify(local_agenda.status())


@app.post("/api/meeting-calendar/choose")
def choose_local_calendar():
    if sys.platform != "darwin":
        return jsonify({"error": "Выбор файла доступен на Mac."}), 400
    try:
        path = _mac_selection('choose file with prompt "Выберите календарь встреч (.ics)" of type {"ics"}')
        return jsonify(local_agenda.select(path)) if path else jsonify({"cancelled": True})
    except google_calendar.CalendarError as exc:
        return jsonify({"error": str(exc)}), 400
    except (OSError, subprocess.SubprocessError):
        return jsonify({"error": "Не удалось выбрать файл календаря."}), 503


@app.post("/api/meeting-calendar/disconnect")
def disconnect_local_calendar():
    return jsonify(local_agenda.disconnect())


@app.post("/api/index/choose-folder")
def choose_document_folder():
    if sys.platform != "darwin":
        return jsonify({"error": "Задайте папку поиска в AGENT_INDEX_DIR."}), 400
    try:
        folder = _mac_selection('choose folder with prompt "В какой папке Спутник будет искать документы?"')
    except (OSError, subprocess.SubprocessError):
        return jsonify({"error": "Окно выбора недоступно. Задайте папку поиска в AGENT_INDEX_DIR."}), 503
    if not folder:
        return jsonify({"cancelled": True})
    if not os.path.isabs(folder) or not os.path.isdir(folder):
        return jsonify({"error": "Выбранная папка недоступна."}), 400
    storage.save_json(os.path.join(agent_core.KNOW_DIR, "document-source.json"), os.path.realpath(folder))
    return jsonify({"folder": os.path.basename(os.path.normpath(folder)) or "/"})


@app.route("/api/index/run", methods=["POST"])
def index_run():
    source = agent_core.selected_document_root()
    if not source:
        return jsonify({"error": "Выберите папку для поиска или задайте AGENT_INDEX_DIR."}), 400
    if not os.path.isdir(source):
        return jsonify({"error": "Выбранная папка для индексации недоступна."}), 400
    try:
        res = agent_core.index_workspace(source)
        return jsonify({"ok": True, "count": len(res)})
    except Exception as e:
        log.error("Ошибка индексирования: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/index/log")
def index_log():
    try:
        logs = agent_core.read_train_log()
        return jsonify({"log": logs})
    except Exception as e:
        log.error("Ошибка чтения лога: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/objects", methods=["POST"])
def objects_add():
    data = request.json or {}
    def add(items):
        new_id = (max([o.get("id", 0) for o in items]) + 1) if items else 1
        items.append({
            "id": new_id,
            "name": data.get("name", "").strip(),
            "developer": data.get("developer", "").strip(),
            "district": data.get("district", "").strip(),
            "price": data.get("price", 0),
            "rooms": data.get("rooms", "").strip(),
            "deadline": data.get("deadline", "").strip(),
        })
        return list(items)
    items = storage.mutate_json(OBJ_FILE, [], add)
    return jsonify({"objects": items})


@app.route("/api/objects/delete", methods=["POST"])
def objects_delete():
    return _pending_action_response("delete_object", {"id": (request.json or {}).get("id")})


# ----- Мини-CRM клиентов — SQLite (repo_clients.py), не klienty.json -----
# klienty.json больше не источник правды (АУДИТ-КОДА-2026-08-21.md, DATA-02:
# process-local lock терял обновления между процессами) — см. миграцию
# migrate_clients_to_sqlite.py для одноразового переноса старых записей.


def _load_clients():
    return repo_clients.list_clients()


def _first_touch_response(payload, status=200):
    """Локальный ответ очереди касаний: персональные данные нельзя кэшировать."""
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def _first_touch_error_response(exc):
    """Показать безопасную причину отказа, не записывая текст/телефон в журнал."""
    if isinstance(exc, первое_касание.NotFoundError):
        status = 404
    elif isinstance(exc, первое_касание.OutboundDisabledError):
        status = 503
    elif isinstance(exc, первое_касание.ConflictError):
        status = 409
    elif isinstance(exc, первое_касание.PolicyBlocked):
        status = 422
    elif isinstance(exc, первое_касание.ValidationError):
        status = 400
    elif isinstance(exc, первое_касание.FirstTouchError):
        status = 400
    else:
        log.error("Ошибка API первого касания: %s", type(exc).__name__)
        return _first_touch_response({"error": "Не удалось обработать первое касание"}, 500)

    payload = {"error": str(exc)}
    code = getattr(exc, "code", "")
    if code:
        payload["code"] = code
    return _first_touch_response(payload, status)


def _first_touch_json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise первое_касание.ValidationError("Нужен JSON-объект")
    return data


@app.route("/api/first-touch")
def first_touch_list():
    try:
        status = str(request.args.get("status") or "").strip() or None
        records = первое_касание.list_records(status)
        today = datetime.now().astimezone().date().isoformat()
        sent_today = sum(
            1 for item in records
            if item.get("status") == "SENT"
            and str(item.get("sent_at") or "")[:10] == today
        )
        return _first_touch_response({
            "records": records,
            "sent_today": sent_today,
            "configuration": {
                "channels": {
                    "whatsapp": whatsapp_cloud.channel_status(),
                    "telegram": {
                        "configured": False,
                        "status": "только ручное первое сообщение",
                    },
                },
            },
        })
    except Exception as exc:
        return _first_touch_error_response(exc)


@app.route("/api/first-touch/candidates")
def first_touch_candidates():
    try:
        candidates = первое_касание.list_candidates(_load_clients)
        return _first_touch_response({"candidates": candidates})
    except Exception as exc:
        return _first_touch_error_response(exc)


@app.route("/api/first-touch/drafts", methods=["POST"])
def first_touch_create_drafts():
    try:
        data = _first_touch_json_body()
        client_ids = data.get("client_ids")
        if not isinstance(client_ids, list) or not client_ids:
            raise первое_касание.ValidationError("Выбери хотя бы одного клиента")
        if len(client_ids) > 50:
            raise первое_касание.ValidationError("За один раз можно подготовить не больше 50 черновиков")

        channel = str(data.get("channel") or "telegram").strip().lower()
        instruction = str(data.get("instruction") or "").strip()
        clients = _load_clients()
        by_id = {
            str(item.get("id")): item
            for item in clients
            if isinstance(item, dict) and item.get("id") is not None
        }

        selected = []
        seen = set()
        for raw_id in client_ids:
            client_id = str(raw_id).strip()
            if not client_id or client_id in seen:
                continue
            client = by_id.get(client_id)
            if client is None:
                raise первое_касание.NotFoundError("Клиент для первого касания не найден")
            seen.add(client_id)
            selected.append(client)
        if not selected:
            raise первое_касание.ValidationError("Не выбраны корректные клиенты")

        drafts = [
            первое_касание.create_draft(
                client,
                channel=channel,
                instruction=instruction,
            )
            for client in selected
        ]
        return _first_touch_response({"drafts": drafts}, 201)
    except Exception as exc:
        return _first_touch_error_response(exc)


@app.route("/api/first-touch/<draft_id>", methods=["PATCH"])
def first_touch_update(draft_id):
    try:
        data = _first_touch_json_body()
        allowed = {
            key: data[key]
            for key in (
                "message",
                "instruction",
                "template_name",
                "template_language",
                "template_parameters",
            )
            if key in data
        }
        if not allowed:
            raise первое_касание.ValidationError("Нет полей для изменения")
        record = первое_касание.update_draft(draft_id, **allowed)
        return _first_touch_response({"record": record})
    except Exception as exc:
        return _first_touch_error_response(exc)


@app.route("/api/first-touch/<draft_id>/consent", methods=["POST"])
def first_touch_consent(draft_id):
    try:
        data = _first_touch_json_body()
        granted = data.get("granted")
        if not isinstance(granted, bool):
            raise первое_касание.ValidationError("Поле granted должно быть true или false")
        record = первое_касание.set_consent(
            draft_id,
            granted=granted,
            source=str(data.get("source") or "").strip(),
            granted_at=data.get("granted_at"),
            business_name=str(data.get("business_name") or "").strip(),
            consent_text_version=str(data.get("consent_text_version") or "").strip(),
        )
        return _first_touch_response({"record": record})
    except Exception as exc:
        return _first_touch_error_response(exc)


@app.route("/api/first-touch/<draft_id>/approve", methods=["POST"])
def first_touch_approve(draft_id):
    try:
        record = первое_касание.queue_draft(draft_id)
        action = _create_pending_action("first_touch.send", {"draft_id": draft_id})
        return _first_touch_response({
            "requires_confirmation": True,
            "action": action,
            "record": record,
        }, 202)
    except Exception as exc:
        return _first_touch_error_response(exc)


@app.route("/webhooks/whatsapp", methods=["GET"])
def whatsapp_webhook_verify():
    mode = str(request.args.get("hub.mode") or "")
    token = str(request.args.get("hub.verify_token") or "")
    challenge = str(request.args.get("hub.challenge") or "")
    expected = config.WHATSAPP_CLOUD_VERIFY_TOKEN
    if mode == "subscribe" and expected and hmac.compare_digest(token, expected):
        whatsapp_cloud.record_meta_webhook_verification()
        return challenge, 200, {"Content-Type": "text/plain; charset=utf-8"}
    return jsonify({"error": "Проверка webhook не пройдена"}), 403


@app.route("/webhooks/whatsapp", methods=["POST"])
def whatsapp_webhook_receive():
    if request.content_length and request.content_length > 1024 * 1024:
        return jsonify({"error": "Событие слишком большое"}), 413
    raw = request.get_data(cache=True)
    if len(raw) > 1024 * 1024:
        return jsonify({"error": "Событие слишком большое"}), 413
    if not whatsapp_cloud.verify_webhook_signature(
        raw, str(request.headers.get("X-Hub-Signature-256") or "")
    ):
        return jsonify({"error": "Неверная подпись webhook"}), 401
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return jsonify({"error": "Неверный JSON"}), 400
    if not isinstance(payload, dict):
        return jsonify({"error": "Неверное событие"}), 400

    events = whatsapp_cloud.inbound_text_events(payload)
    if events:
        whatsapp_cloud.record_meta_webhook_verification()
    opt_out_events = [
        item for item in events if whatsapp_cloud.is_opt_out(item["text"])
    ]
    opt_out_senders = {item["from"] for item in opt_out_events}
    if not opt_out_senders:
        return jsonify({"ok": True, "opt_outs": 0})

    for item in sorted(
        opt_out_events,
        key=lambda event: (event.get("from", ""), event.get("message_id", "")),
    ):
        try:
            первое_касание.suppress_address(
                item["from"],
                message_id=item.get("message_id"),
            )
        except первое_касание.OutboundDisabledError as e:
            # Ключ first-touch потерян/подменён: fail-closed останавливает и
            # запись STOP тоже (см. первое_касание._fingerprint_secret), но
            # это не должно проходить незаметно — иначе оператор не узнает,
            # что реальная STOP-команда клиента не сохранилась.
            log.error("WhatsApp STOP не записан — first-touch отключён: %s", e)
            continue
        except первое_касание.FirstTouchError:
            # Подпись и account binding уже проверены. Невалидный номер
            # безопасно игнорируется, остальные STOP продолжают применяться.
            continue

    clients = _load_clients()
    matched_ids = set()
    for client in clients:
        try:
            client_phone = whatsapp_cloud.normalize_recipient(str(client.get("phone") or ""))
        except whatsapp_cloud.WhatsAppPolicyError:
            continue
        if client_phone not in opt_out_senders:
            continue
        matched_ids.add(str(client.get("id")))

    for client_id in matched_ids:
        try:
            repo_clients.update_client(int(client_id), stage="Не связываться")
        except (TypeError, ValueError):
            continue
    return jsonify({"ok": True, "opt_outs": len(opt_out_senders)})


@app.route("/api/clients")
def clients_list():
    return jsonify({"clients": _load_clients()})


@app.route("/api/clients", methods=["POST"])
def clients_add():
    d = request.json or {}
    created = repo_clients.add_client(
        name=d.get("name", ""),
        phone=d.get("phone", ""),
        wants=d.get("wants", ""),
        stage=d.get("stage", "Новый"),
        nextcall=d.get("nextcall", ""),
        note=d.get("note", ""),
    )
    return jsonify({"clients": _load_clients(), "client": created})


@app.route("/api/clients/update", methods=["POST"])
def clients_update():
    d = request.json or {}
    cid = d.get("id")
    updates = {key: d[key] for key in ("stage", "nextcall", "note") if key in d}
    if updates:
        repo_clients.update_client(cid, **updates)
    return jsonify({"clients": _load_clients()})


@app.route("/api/clients/delete", methods=["POST"])
def clients_delete():
    return _pending_action_response("delete_client", {"id": (request.json or {}).get("id")})


# ----- Центр подтверждений важных действий -----
ACTION_META = {
    "clear_chat": ("Очистить историю чата", "Все сохранённые реплики будут удалены."),
    "clear_personal_memory": ("Очистить личную память", "Личная память из дневника будет очищена."),
    "delete_task": ("Удалить задачу", "Задача будет удалена из плана."),
    "delete_object": ("Удалить объект", "Объект будет удалён из локальной базы."),
    "delete_client": ("Удалить клиента", "Карточка клиента будет удалена из локальной CRM."),
    "delete_finance": ("Удалить операцию", "Финансовая операция будет удалена."),
    "delete_shopping": ("Удалить покупку", "Пункт будет удалён из списка покупок."),
    "delete_goal": ("Удалить цель", "Личная цель будет удалена без возможности восстановления."),
    "delete_diary": ("Удалить запись дневника", "Файл дневника будет удалён безвозвратно."),
    "first_touch.send": (
        "Отправить первое сообщение",
        "После подтверждения сервер повторно проверит согласие и правила канала.",
    ),
    "outbox.resolve_held": (
        "Решение по зависшей отправке",
        "Запись outbox переведётся в подтверждённую или отменённую — автоматический повтор не произойдёт.",
    ),
    "shutdown": ("Выключить Джарвиса", "Локальный сервер и фоновые задачи будут остановлены."),
}


class ActionTargetMissing(ValueError):
    """Подтверждаемая сущность исчезла до исполнения действия."""


def _action_int(payload, key="id"):
    return _positive_integer(payload.get(key), label="идентификатор действия")


def _action_details(kind, payload):
    """Сервер сам формирует понятную цель, не раскрывая приватный payload."""
    title, description = ACTION_META[kind]
    target = ""
    if kind == "delete_task":
        item_id = _action_int(payload)
        item = next((x for x in tasks_planner.list_tasks(include_done=True)
                     if x.get("id") == item_id), None)
        target = (item or {}).get("text") or f"задача #{item_id}"
    elif kind == "delete_object":
        item_id = _action_int(payload)
        item = next((x for x in _load_objects() if x.get("id") == item_id), None)
        target = (item or {}).get("name") or f"объект #{item_id}"
    elif kind == "delete_client":
        item_id = _action_int(payload)
        item = next((x for x in _load_clients() if x.get("id") == item_id), None)
        target = (item or {}).get("name") or f"клиент #{item_id}"
    elif kind == "delete_finance":
        item_id = _action_int(payload)
        item = next((x for x in finance.recent_transactions(limit=1000)
                     if x.get("id") == item_id), None)
        if item:
            target = f"{item.get('amount', 0):g} ₽ · {item.get('category', 'операция')}"
        else:
            target = f"операция #{item_id}"
    elif kind == "delete_shopping":
        item_id = _action_int(payload)
        item = next((x for x in finance.shopping_list() if x.get("id") == item_id), None)
        target = (item or {}).get("item") or f"покупка #{item_id}"
    elif kind == "delete_goal":
        item_id = _action_int(payload)
        item = repo_goals.get_goal(item_id)
        if item is None:
            raise ActionTargetMissing("Цель не найдена")
        target = item.get("title") or f"цель #{item_id}"
    elif kind == "delete_diary":
        target = os.path.basename(str(payload.get("name") or "").strip())
        if not target:
            raise ValueError("Неверное имя файла")
    elif kind == "outbox.resolve_held":
        decision = "подтвердить отправленным" if payload.get("decision") == "confirm" else "отменить"
        target = f"outbox #{payload.get('outbox_id')} — {decision}"
    if target:
        description += f" Цель: «{str(target)[:140]}»."
    return title, description


def _create_pending_action(kind, payload):
    if kind not in ACTION_META:
        raise ValueError("Такое действие не разрешено")
    clean_payload = payload if isinstance(payload, dict) else {}
    if kind == "first_touch.send":
        # Даже внутренний payload не должен случайно получить телефон или текст:
        # исполнитель сам заново читает черновик и CRM по непрозрачному id.
        draft_id = str(clean_payload.get("draft_id") or "").strip()
        if not draft_id:
            raise первое_касание.ValidationError("Не указан черновик первого касания")
        clean_payload = {"draft_id": draft_id}
    elif kind == "outbox.resolve_held":
        # Валидация ЗДЕСЬ, до создания действия (владелец явно попросил:
        # "previously validated, stored payload") — не при confirm(), тот
        # остаётся общим и неизменным для всех kind'ов.
        try:
            outbox_id = int(clean_payload.get("outbox_id"))
        except (TypeError, ValueError):
            raise ValueError("Не указан или неверен outbox_id")
        row = repo_outbox.get_by_id(outbox_id)
        if row is None or row["state"] != "HELD":
            raise ValueError(f"outbox #{outbox_id}: доступно только для записей в состоянии HELD")
        decision = str(clean_payload.get("decision") or "").strip()
        if decision not in ("confirm", "cancel"):
            raise ValueError("decision должен быть 'confirm' или 'cancel'")
        provider_id = str(clean_payload.get("provider_id") or "").strip()[:200]
        note = str(clean_payload.get("note") or "").strip()[:500]
        clean_payload = {
            "outbox_id": outbox_id, "decision": decision,
            "provider_id": provider_id, "note": note,
        }
    title, description = _action_details(kind, clean_payload)
    return action_center.create_action(
        title=title,
        description=description,
        kind=kind,
        payload=clean_payload,
        ttl_seconds=24 * 60 * 60 if kind in ("first_touch.send", "outbox.resolve_held") else None,
    )


def _pending_action_response(kind, payload):
    try:
        action = _create_pending_action(kind, payload)
        return jsonify({"requires_confirmation": True, "action": action}), 202
    except Exception as exc:
        return _action_error_response(exc)


def _action_clear_chat(_payload):
    with _chat_lock:
        _save_chat([])
        try:
            import сжатие
            сжатие.забыть()      # иначе новый разговор начнётся с чужой памятью
        except Exception:
            pass


def _action_clear_personal_memory(_payload):
    diary.clear_personal_memory()


def _action_delete_task(payload):
    tasks_planner.remove_task(_action_int(payload))


def _action_delete_object(payload):
    item_id = _action_int(payload)
    def delete(items):
        items[:] = [item for item in items if item.get("id") != item_id]
    storage.mutate_json(OBJ_FILE, [], delete)


def _action_delete_client(payload):
    repo_clients.delete_client(_action_int(payload))


def _action_delete_finance(payload):
    finance.delete_transaction(_action_int(payload))


def _action_delete_shopping(payload):
    finance.shopping_remove(_action_int(payload))


def _action_delete_goal(payload):
    if not repo_goals.delete_goal(_action_int(payload)):
        raise ActionTargetMissing("Цель уже удалена")


def _action_delete_diary(payload):
    name = str(payload.get("name") or "").strip()
    if not name or os.path.basename(name) != name:
        raise ValueError("Неверное имя файла")
    directory = os.path.abspath(agent_core.DIARY_DIR)
    path = os.path.abspath(os.path.join(directory, name))
    if os.path.dirname(path) != directory:
        raise ValueError("Файл находится вне дневника")
    diary.remove_from_index(name)
    if os.path.isfile(path):
        os.remove(path)


def _action_first_touch_send(payload):
    """АУДИТ-КОДА-2026-08-21.md, REL-04: подтверждение человека ставит
    команду в транзакционный outbox (enqueue_for_send — коммит ДО отправки),
    затем сразу пытается её обработать в том же запросе — тот же UX
    (человек видит результат сразу), но крэш между постановкой в очередь и
    отправкой больше не теряет запись: она остаётся PENDING/SENDING в
    outbox. Фон восстанавливает состояния, а новое выполнение требует
    подтверждения владельца и затрагивает только выбранную запись.
    """
    draft_id = str(payload.get("draft_id") or "").strip()
    if not draft_id:
        raise первое_касание.ValidationError("Не указан черновик первого касания")
    первое_касание.approve_draft(draft_id)
    enqueued = первое_касание.enqueue_for_send(draft_id)
    if enqueued.get("already_sent"):
        return enqueued["record"]

    import outbox_worker
    outbox_worker.run_once(
        "whatsapp_first_touch", clients_loader=_load_clients,
        target_id=enqueued["outbox"]["id"],
    )

    result = первое_касание.get_record(draft_id)
    if result.get("status") not in ("SENT", "HELD"):
        # HELD — тоже "не ошибка" в смысле retry (см. AmbiguousDeliveryError),
        # но человеку в Action Center нужно явно увидеть отказ, если результат
        # не SENT и не "жду ручной сверки" — то есть остался в очереди или
        # был заблокирован политикой.
        raise первое_касание.FirstTouchError(
            str(result.get("blocker") or "WhatsApp не подтвердил отправку")
        )
    return result


def _action_shutdown(_payload):
    log.info("Выключение подтверждено в центре действий")
    threading.Timer(0.7, _exit_runtime).start()


def _action_outbox_resolve_held(payload):
    """Payload уже провалидирован в _create_pending_action() на этапе
    создания действия — здесь только исполнение. Никакого синтетического
    provider_id: либо то, что реально ввёл человек, либо NULL."""
    outbox_id = int(payload["outbox_id"])
    note = str(payload.get("note") or "")
    if payload.get("decision") == "confirm":
        provider_id = str(payload.get("provider_id") or "").strip() or None
        return repo_outbox.resolve_held_manually(outbox_id, provider_id=provider_id, note=note)
    return repo_outbox.cancel_held_manually(outbox_id, note=note)


for _kind, _handler in {
    "clear_chat": _action_clear_chat,
    "clear_personal_memory": _action_clear_personal_memory,
    "delete_task": _action_delete_task,
    "delete_object": _action_delete_object,
    "delete_client": _action_delete_client,
    "delete_finance": _action_delete_finance,
    "delete_shopping": _action_delete_shopping,
    "delete_goal": _action_delete_goal,
    "delete_diary": _action_delete_diary,
    "first_touch.send": _action_first_touch_send,
    "outbox.resolve_held": _action_outbox_resolve_held,
    "shutdown": _action_shutdown,
}.items():
    action_center.register_handler(_kind, _handler, replace=True)


def _action_error_response(exc):
    if isinstance(exc, action_center.ActionNotFound):
        return jsonify({"error": "Действие не найдено"}), 404
    if isinstance(exc, action_center.ActionExpired):
        return jsonify({"error": "Время подтверждения истекло"}), 410
    if isinstance(exc, action_center.ActionConflict):
        return jsonify({"error": "Действие уже завершено или выполняется"}), 409
    if isinstance(exc, action_center.ActionHandlerNotRegistered):
        return jsonify({"error": "Такое действие не разрешено"}), 400
    if isinstance(exc, action_center.ActionExecutionError):
        cause = exc.__cause__
        if isinstance(cause, ActionTargetMissing):
            return jsonify({"error": str(cause)}), 409
        if isinstance(cause, первое_касание.FirstTouchError):
            return _first_touch_error_response(cause)
        log.error(
            "Подтверждённое действие завершилось ошибкой (%s)",
            type(cause).__name__,
        )
        return jsonify({"error": "Не удалось выполнить подтверждённое действие"}), 500
    if isinstance(exc, (TypeError, ValueError)):
        return jsonify({"error": str(exc)}), 400
    raise exc


@app.route("/api/actions")
def actions_list():
    return jsonify(action_center.list_actions())


@app.route("/api/actions", methods=["POST"])
def actions_create():
    data = request.json or {}
    kind = str(data.get("kind") or "").strip()
    if kind not in ACTION_META:
        return jsonify({"error": "Такое действие не разрешено"}), 400
    try:
        action = _create_pending_action(kind, data.get("payload") or {})
        return jsonify({"action": action}), 201
    except Exception as exc:
        return _action_error_response(exc)


@app.route("/api/actions/<action_id>/confirm", methods=["POST"])
def actions_confirm(action_id):
    try:
        return jsonify({"action": action_center.confirm_action(action_id)})
    except Exception as exc:
        return _action_error_response(exc)


@app.route("/api/actions/<action_id>/cancel", methods=["POST"])
def actions_cancel(action_id):
    try:
        return jsonify({"action": action_center.cancel_action(action_id)})
    except Exception as exc:
        return _action_error_response(exc)


@app.route("/api/workflow/status")
def workflow_status():
    """Статус diary/conversation workflow для UI (Этап 8): "обрабатывается"/
    "нужно действие" — held-раны отдаются с минимумом полей, без output_ref
    (там может быть текст расшифровки/анализа — не для дашборда)."""
    import repo_workflow

    def _held(kind):
        return [
            {k: row[k] for k in (
                "id", "kind", "source_id", "state", "last_error_code",
                "last_error_summary", "created_at", "updated_at",
            )}
            for row in repo_workflow.list_held(kind)
        ]

    return jsonify({
        "diary": {"counts": repo_workflow.counts_by_state("diary"), "held": _held("diary")},
        "conversation": {
            "counts": repo_workflow.counts_by_state("conversation"),
            "held": _held("conversation"),
        },
    })


@app.route("/api/outbox")
def outbox_status():
    """Только чтение — платёжеспособный payload (draft_id/телефон) внутри
    outbox-записей намеренно не отдаётся наружу, как и у action_center._public()."""
    import outbox_worker
    held = [
        {k: row[k] for k in (
            "id", "kind", "aggregate_type", "aggregate_id", "state",
            "attempts", "last_error_code", "last_error_summary",
            "created_at", "updated_at",
        )}
        for row in repo_outbox.list_held()
    ]
    return jsonify({
        "counts": repo_outbox.counts_by_state(),
        "held": held,
        "oldest_pending_age_seconds": repo_outbox.oldest_pending_age_seconds(),
        "expired_lease_count": repo_outbox.expired_lease_count(),
        "worker": outbox_worker.status(),
    })


def ensure_three():
    """Один раз (при наличии интернета) сохраняем Three.js локально,
    чтобы 3D-ядро работало офлайн. Если файл уже есть — ничего не делаем."""
    vendor = os.path.join(BASE, "interface", "vendor")
    dest = os.path.join(vendor, "three.min.js")
    if os.path.exists(dest) and _sha256_file(dest) == THREE_SHA256:
        return
    if config.MODE == "offline":
        # Не пытаться выйти в интернет даже при повреждённой/отсутствующей
        # локальной копии. Приложение продолжит работать без 3D-визуализации.
        print("· Офлайн-режим: локальная копия Three.js не найдена, CDN пропущен.")
        return
    os.makedirs(vendor, exist_ok=True)
    tmp = dest + ".tmp"
    url = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"
    try:
        data = _download_three(url)
        if len(data) < 100000 or data.lstrip().startswith(b"<"):
            raise RuntimeError("CDN вернул не JavaScript-файл")
        if hashlib.sha256(data).hexdigest() != THREE_SHA256:
            raise RuntimeError("Контрольная сумма Three.js не совпала")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        print("✓ Three.js сохранён локально — 3D работает офлайн.")
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        print("· Three.js пока не сохранён локально (нужен интернет один раз):", e)


def _download_three(url):
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.read()
    except Exception as e:
        if "CERTIFICATE_VERIFY_FAILED" not in str(e):
            raise
        log.warning("Не удалось проверить TLS-сертификат CDN для Three.js: %s", e)
        try:
            import certifi
            context = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=20, context=context) as response:
                return response.read()
        except Exception as certifi_error:
            log.warning("Загрузка Three.js через certifi тоже не сработала: %s", certifi_error)
        context = ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=20, context=context) as response:
            return response.read()


def _sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


if __name__ == "__main__":
    _install_shutdown_handlers()
    if "SPUTNIK_MOBILE_OWNER_FD" in os.environ:
        from scripts.mobile_owner_process import monitor_parent
        monitor_parent()
    ensure_three()
    # Создаём рабочие каталоги и запускаем планировщик фоновых задач
    agent_core.ensure_workspace()
    diagnostika()

    # Встроенный движок модели. В экономном режиме веса остаются на SSD до
    # первого вопроса и автоматически выгружаются после простоя.
    try:
        import embedded_model
        st = embedded_model.status()
        if st["enabled"] and st["library"]:
            if embedded_model.WARMUP_ENABLED:
                print(f"🧠 Встроенная модель: {st['model']} — загружаю в фоне…")
                threading.Thread(target=embedded_model.warmup, daemon=True).start()
            elif st["installed"]:
                print(
                    f"🧠 Встроенная модель: {st['model']} — экономный режим; "
                    f"загрузится при первом вопросе и выгрузится через "
                    f"{embedded_model.IDLE_UNLOAD_SECONDS} сек. простоя."
                )
            else:
                print(f"· Встроенная модель не найдена: {st['model']}")
        elif st["enabled"]:
            print("· Встроенный движок включён, но mlx-lm не установлен → работаю через LM Studio.")
            print("  Установить: pip3 install mlx-lm")
    except Exception as e:
        log.warning("Встроенный движок не проверен: %s", e)

    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler()
        _scheduler = sched
        sched.add_job(видимая('Обновление знаний', agent_core.daily_update, '📚'),
                      'cron', hour=3, minute=0)
        # раз в час: расшифровка новых записей аудио-дневника
        sched.add_job(видимая('Расшифровка дневника', _process_diary_safe, '🎙'),
                      'cron', minute=15)
        # раз в день в 21:30: цикл самообучения (автосоздание навыков)
        sched.add_job(видимая('Самообучение', _learn_job, '🎓'),
                      'cron', hour=21, minute=30)
        # раз в день в 03:15: снимок размера графа знаний для тренда
        # истории размера графа в Командном центре. Idempotent на день —
        # сама функция; безопасно и при ручном повторном запуске.
        sched.add_job(видимая('Снимок графа знаний', _snapshot_knowledge_graph_safe, '🌱'),
                      'cron', hour=3, minute=15)
        _snapshot_knowledge_graph_safe()
        # раз в минуту: утренний обзор + напоминания 60/15/0 с дедупликацией
        sched.add_job(
            _poll_day_dispatcher_safe,
            'interval',
            minutes=1,
            id="day-dispatcher",
            max_instances=1,
            coalesce=True,
        )
        # раз в минуту: реконсиляция транзакционного outbox (истёкшие лизы,
        # дозаписывание прерванных переходов), без отправки PENDING-очереди.
        # HELD никогда не трогается здесь — только вручную через /api/outbox.
        sched.add_job(
            _reconcile_outbox_safe,
            'interval',
            minutes=1,
            id="outbox-reconciler",
            max_instances=1,
            coalesce=True,
        )
        # раз в час: обработка новых разговоров с клиентами
        sched.add_job(видимая('Разбор разговоров с клиентами',
                              _process_conversations_safe, '💬'),
                      'cron', minute=45)
        # в 08:00: утренний лист обзвона — кому звонить сегодня.
        # Раньше вечера намеренно: список нужен до начала рабочего дня,
        # а не в его итоге.
        sched.add_job(_morning_call_list_ping, 'cron', hour=8, minute=0,
                      id="morning-call-list", max_instances=1, coalesce=True)
        # в 20:00: вечерняя пятиминутка — «как поработал?»
        sched.add_job(_evening_ping, 'cron', hour=20, minute=0)
        # раз в день в 03:30: резервная копия данных (клиенты, память, финансы)
        import backup as backup_module
        sched.add_job(видимая('Резервная копия', backup_module.make_backup, '💾'),
                      'cron', hour=3, minute=30)
        # по понедельникам в 09:30: подвести итог опыта по самоулучшению —
        # изменение помогло (оставляем) или нет (откатываем к копии).
        sched.add_job(видимая('Проверка самоулучшений', _improve_check_safe, '🔬'),
                      'cron', day_of_week='mon', hour=9, minute=30)
        # в 05:00: обновление цен по ЖК — по 25 штук за ночь, только
        # устаревшие. Доступность источников влияет на срок полного обхода.
        # Без обёртки: сбор цен сам заводит фоновую запись — и с подсчётом
        # «сколько из скольких», что полезнее общей строки «идёт работа».
        sched.add_job(_обновить_цены_safe, 'cron', hour=5, minute=0)
        # в 04:00: автоочистка дневника — удалить старые расшифрованные видео
        # (тексты остаются; срок — DIARY_RETAIN_DAYS в .env, 0 = не чистить)
        sched.add_job(видимая('Очистка дневника', _cleanup_diary_safe, '🧹'),
                      'cron', hour=4, minute=0)
        # автозапуск навыков с расписанием (frontmatter «расписание: daily 09:00»)
        scheduled = skills_module.get_scheduled_skills()
        for s in scheduled:
            params = dict(s["schedule"])
            trigger = params.pop("trigger")
            sched.add_job(run_scheduled_skill, trigger, args=[s["id"]],
                          id=f"skill-{s['id']}", replace_existing=True, **params)
            print(f"⏰ Навык по расписанию: {s['name']} ({s['schedule_raw']})")
        sched.start()
        threading.Thread(
            target=backup_module.ensure_recent_backup,
            kwargs={"max_age_hours": 24},
            daemon=True,
        ).start()
        print(f"Фоновый планировщик запущен (обновления + {len(scheduled)} навыков).")
    except Exception as e:
        log.warning("Планировщик не запущен: %s", e)
    # MCP-серверы (подключаются, если настроены в data/mcp-servers.json)
    try:
        import mcp_client
        connected = mcp_client.connect_all()
        if connected:
            total = sum(connected.values())
            print(f"🔌 MCP: подключено серверов — {len(connected)}, "
                  f"инструментов — {total}")
    except Exception as e:
        log.warning("MCP-серверы не подключены: %s", e)

    # Telegram-бот (включается сам, когда в .env есть TELEGRAM_BOT_TOKEN)
    try:
        import telegram_bot
        if telegram_bot.start_bot():
            print("📱 Telegram-бот запущен — Джарвис доступен с телефона.")
    except Exception as e:
        log.warning("Telegram-бот не запущен: %s", e)

    # Публичный HTTPS-туннель для Meta разрешено направлять только на этот
    # узкий relay (5051). Основной кабинет 5050 всегда остаётся локальным.
    if config.WHATSAPP_CLOUD_APP_SECRET and config.WHATSAPP_CLOUD_VERIFY_TOKEN:
        import whatsapp_webhook_relay

        def _run_whatsapp_relay(initial_server=None):
            server = initial_server
            while True:
                try:
                    server = server or whatsapp_webhook_relay.prepare_server()
                    whatsapp_webhook_relay.serve_forever(server)
                except (Exception, SystemExit) as e:
                    log.warning(
                        "Безопасный WhatsApp webhook relay перезапускается: %s",
                        type(e).__name__,
                    )
                    server = None
                    threading.Event().wait(5)

        try:
            prepared_relay = whatsapp_webhook_relay.prepare_server()
        except (Exception, SystemExit) as e:
            prepared_relay = None
            log.warning(
                "Безопасный WhatsApp webhook relay пока недоступен: %s",
                type(e).__name__,
            )
        threading.Thread(
            target=_run_whatsapp_relay,
            args=(prepared_relay,),
            daemon=True,
        ).start()
        if prepared_relay is not None:
            print(
                "📨 WhatsApp webhook: безопасный локальный вход на "
                f"127.0.0.1:{config.WHATSAPP_WEBHOOK_RELAY_PORT}."
            )

    # Автозавершение при закрытии окна (включается лаунчером Агенты.app)
    if os.environ.get("AGENTS_AUTOSTOP") == "1":
        threading.Thread(target=_watchdog, daemon=True).start()
        print("⏻ Автозавершение включено: сервер погаснет через ~1,5 мин после закрытия окна.")

    debug = os.environ.get("FLASK_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}
    requested_host = os.environ.get("HOST", "127.0.0.1").strip()
    if requested_host not in {"127.0.0.1", "localhost", "::1"}:
        log.warning("HOST=%s отклонён: Джарвис остаётся доступен только локально", requested_host)
    host = "127.0.0.1"
    port = int(os.environ.get("PORT", "5050"))
    # Браузер регулярно опрашивает локальные API. Стандартный access-log
    # Werkzeug записывал каждое успешное обращение и быстро раздувал журнал;
    # реальные предупреждения и ошибки по-прежнему остаются видимыми.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    print(f"Режим: {config.MODE} | Открой в браузере: http://{host}:{port}")
    # АУДИТ-КОДА-2026-08-23.md, EXT-01: без threaded=True один зависший запрос
    # (например, Google Calendar API без таймаута) держит единственный поток
    # Werkzeug-сервера — весь интерфейс перестаёт отвечать на любые другие
    # эндпоинты до тайм-аута на уровне ОС. db.py уже рассчитан на
    # многопоточность (threading.local-соединения), так что это безопасно.
    if sys.platform == "darwin" and os.environ.get("JARVIS_OWNER_RUNTIME") == "1":
        from mobile_cabinet import start_owner_socket
        try:
            mobile_owner_socket = start_owner_socket(app, Path(BASE))
            atexit.register(mobile_owner_socket.close)
        except (OSError, ValueError):
            log.warning("Канал Android занят или недоступен.")
    app.run(host=host, port=port, debug=debug, threaded=True)
