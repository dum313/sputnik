# -*- coding: utf-8 -*-
"""Быстрая самопроверка Джарвиса для лаунчера и панели состояния."""

import importlib.util
import os
import platform
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List

import backup
import config
import diary
import embedded_model
import google_calendar


def _latest_markdown(path: str) -> Dict[str, Any]:
    """Короткий статус папки Markdown без чтения содержимого заметок."""
    folder = Path(path).expanduser()
    if not folder.is_dir():
        return {
            "available": False,
            "count": 0,
            "latest_modified": "",
        }
    try:
        candidates = list(folder.iterdir())
    except OSError:
        return {
            "available": False,
            "count": 0,
            "latest_modified": "",
        }
    modified = []
    for item in candidates:
        if item.name.casefold() == "readme.md" or item.suffix.lower() != ".md":
            continue
        try:
            if item.is_file():
                modified.append(item.stat().st_mtime)
        except OSError:
            continue
    return {
        "available": True,
        "count": len(modified),
        "latest_modified": (
            datetime.fromtimestamp(max(modified)).isoformat(timespec="seconds")
            if modified else ""
        ),
    }


def _vault_name(*paths: str) -> str:
    """Не раскрывать абсолютный путь хранилища в API, вернуть только его имя."""
    for raw in paths:
        parts = Path(raw).expanduser().parts
        for part in parts:
            if part.casefold() == "хранилище":
                return part
    return "Локальное хранилище"


def obsidian_status() -> Dict[str, Any]:
    """Bounded-статус связи с Obsidian без содержимого личных заметок."""
    skills = _latest_markdown(config.SKILLS_DIR)
    diary_notes = _latest_markdown(config.DIARY_NOTES_DIR)
    context_path = Path(config.CONTEXT_FILE).expanduser()
    context_available = context_path.is_file()
    context_modified = ""
    if context_available:
        try:
            context_modified = datetime.fromtimestamp(
                context_path.stat().st_mtime
            ).isoformat(timespec="seconds")
        except OSError:
            context_available = False

    complete = bool(skills["available"] and diary_notes["available"] and context_available)
    connected = bool(skills["available"] or diary_notes["available"] or context_available)
    state = "ready" if complete else "partial" if connected else "missing"
    vault = _vault_name(config.SKILLS_DIR, config.DIARY_NOTES_DIR, config.CONTEXT_FILE)
    if complete:
        detail = f"{vault} · {skills['count']} навыков · {diary_notes['count']} заметок"
    elif connected:
        detail = (
            f"{vault} подключён частично · "
            f"{skills['count']} навыков · {diary_notes['count']} заметок"
        )
    else:
        detail = "Проверь папки навыков, дневника и Контекст.md"
    return {
        "connected": connected,
        "state": state,
        "vault_name": vault,
        "skills": skills,
        "diary": diary_notes,
        "context": {
            "available": context_available,
            "modified": context_modified,
        },
        "detail": detail,
    }


def _module_ready(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _последний_отказ_поиска() -> Dict[str, Any]:
    """Причина последнего сбоя поиска — из памяти web_tools, без запросов."""
    try:
        import web_tools
        return dict(getattr(web_tools, "последний_отказ", {}) or {})
    except ImportError:
        return {}


def _состояние_поиска() -> str:
    """Пакет установлен — ещё не значит, что поиск работает.

    До 10.08.2026 здесь стояло `ready if _module_ready("ddgs")`, и панель
    показывала зелёный поиск, пока прокси рубил все три канала и цены
    не собирались по 55 ЖК из 75. Установленный пакет — не признак здоровья.
    """
    if not _module_ready("ddgs"):
        return "missing"
    отказ = _последний_отказ_поиска()
    if отказ.get("причина"):
        return "setup"       # починимо руками: сертификат, прокси, сеть
    return "ready"


def _подробности_поиска() -> str:
    отказ = _последний_отказ_поиска()
    причина = отказ.get("причина")
    if not причина:
        return "ddgs"
    канал = отказ.get("канал", "поиск")
    return f"{канал}: {причина}"


def _backup_status() -> Dict[str, Any]:
    items = backup.list_backups()
    if not items:
        return {"state": "missing", "name": "", "valid": False}
    name = items[0]
    path = os.path.join(backup.BACKUPS_DIR, name)
    checked = backup.validate_backup(path, test_restore=False)
    valid = bool(checked.get("ok"))
    return {
        "state": "ready" if valid else "error",
        "name": name,
        "valid": valid,
        "modified": datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds")
        if os.path.exists(path) else "",
    }


def _diary_backup_coverage(base: str) -> Dict[str, Any]:
    """backup.py/durable_stores.py бэкапят только пути ВНУТРИ проекта
    (относительно _BASE) — если DIARY_NOTES_DIR в .env указывает наружу
    (Obsidian-хранилище вне проекта), дневник реально не входит ни в один
    zip-бэкап, хотя записи там могут быть годами. Этап 6: раньше это было
    известно только по комментарию в durable_stores.py, но нигде не
    предупреждало владельца на экране здоровья."""
    configured = str(config.DIARY_NOTES_DIR or "").strip()
    if not configured:
        return {"external": False, "path": ""}
    base_abs = os.path.abspath(base)
    target_abs = os.path.abspath(os.path.expanduser(configured))
    try:
        is_inside = os.path.commonpath([base_abs, target_abs]) == base_abs
    except ValueError:
        is_inside = False  # разные диски (Windows) — точно не внутри
    return {"external": not is_inside, "path": target_abs}


def lmstudio_status(timeout: float = 3.0) -> Dict[str, Any]:
    """Состояние LM Studio: отвечает ли сервер и что загружено.

    Быстрая проверка без загрузки моделей — только список /v1/models.
    """
    base_url = (config.LOCAL_BASE_URL or "").rstrip("/")
    if not base_url:
        return {"state": "error", "detail": "адрес LM Studio не задан"}
    try:
        import json as _json
        import urllib.request
        with urllib.request.urlopen(f"{base_url}/models", timeout=timeout) as r:
            data = _json.loads(r.read().decode("utf-8"))
        models = [str(m.get("id", "")) for m in data.get("data", []) if m.get("id")]
    except Exception as e:
        return {"state": "error",
                "detail": f"LM Studio не отвечает ({type(e).__name__}). "
                          f"Запусти её: Developer → Start Server"}
    if not models:
        return {"state": "installed",
                "detail": "LM Studio готова · модель загрузится при вопросе"}
    return {"state": "ready", "detail": f"LM Studio · {models[0]}"}


def collect(base: str, port: int = 5050) -> Dict[str, Any]:
    """Собрать bounded-снимок состояния без загрузки моделей в память."""
    model = embedded_model.status()

    # Движок выбирается в .env. Если встроенная модель выключена — думает
    # LM Studio, и проверять надо её, иначе «disabled» навсегда роняет health
    # в 503 и лаунчер не дожидается запуска.
    if not model.get("enabled"):
        lms = lmstudio_status()
        model = dict(model)
        model["state"] = lms["state"]
        model["_detail_override"] = lms["detail"]
    whisper = diary.whisper_status()
    whisper_cache = diary.whisper_cache_status()
    data_dir = os.path.join(base, "data")
    data_ok = os.path.isdir(data_dir) and os.access(data_dir, os.R_OK | os.W_OK)
    backups = _backup_status()
    diary_backup = _diary_backup_coverage(base)
    calendar = google_calendar.status()
    obsidian = obsidian_status()
    model_component_state = (
        "ready" if model["state"] in {"ready", "installed"} else model["state"]
    )
    model_detail = model.get("_detail_override") or os.path.basename(
        model.get("path") or model["model"])
    if model["state"] == "installed" and not model.get("_detail_override"):
        model_detail += " · загрузится при вопросе"

    components: List[Dict[str, Any]] = [
        {
            "id": "server",
            "label": "Сервер",
            "state": "ready",
            "detail": f"127.0.0.1:{port}",
            "required": True,
        },
        {
            "id": "model",
            "label": "Основная модель",
            "state": model_component_state,
            "detail": model_detail,
            "required": True,
        },
        {
            "id": "memory",
            "label": "Память и данные",
            "state": "ready" if data_ok else "error",
            "detail": "доступны" if data_ok else "нет доступа к папке data",
            "required": True,
        },
        {
            "id": "whisper",
            "label": "Голосовой дневник",
            "state": whisper["state"],
            "detail": (
                f"Whisper {whisper['model']} · "
                f"cache {whisper_cache.get('size_human', '0 B')}"
            ),
            "required": False,
        },
        {
            "id": "pdf",
            "label": "PDF",
            "state": "ready" if _module_ready("reportlab") else "missing",
            "detail": "reportlab",
            "required": False,
        },
        {
            "id": "excel",
            "label": "Excel",
            "state": "ready" if _module_ready("openpyxl") else "missing",
            "detail": "openpyxl",
            "required": False,
        },
        {
            "id": "search",
            "label": "Веб-поиск",
            "state": _состояние_поиска(),
            "detail": _подробности_поиска(),
            "required": False,
            # Причина отказа записана без срока годности: сбой недельной
            # давности не должен держать всю панель в «degraded». Диагноз
            # виден в detail рядом с «Веб-поиском» — туда и смотрят.
            "affects_overall": False,
        },
        {
            "id": "backup",
            "label": "Резервная копия",
            "state": backups["state"],
            "detail": backups["name"] or "ещё не создана",
            "required": False,
        },
        {
            "id": "backup_diary_external",
            "label": "Дневник в бэкапе",
            "state": "warn" if diary_backup["external"] else "ready",
            "detail": (
                f"Дневник вне проекта не входит в бэкап: {diary_backup['path']}"
                if diary_backup["external"]
                else "Дневник внутри проекта — покрыт бэкапом"
            ),
            "required": False,
            # Предупреждение, не деградация всего экрана — это осознанный
            # выбор владельца (Obsidian-хранилище), а не поломка.
            "affects_overall": False,
        },
        {
            "id": "calendar",
            "label": "Google Calendar",
            "state": (
                "ready" if calendar["connected"]
                else "missing" if not calendar["available"]
                else "setup"
            ),
            "detail": calendar["detail"],
            "required": False,
            "affects_overall": False,
        },
        {
            "id": "obsidian",
            "label": "Obsidian",
            "state": obsidian["state"],
            "detail": obsidian["detail"],
            "required": False,
            "affects_overall": False,
        },
    ]

    critical_error = any(
        item["required"] and item["state"] in {"error", "missing", "disabled"}
        for item in components
    )
    starting = any(
        item["required"] and item["state"] == "loading"
        for item in components
    )
    optional_problem = any(
        not item["required"]
        and item.get("affects_overall", True)
        and item["state"] != "ready"
        for item in components
    )
    overall = (
        "error" if critical_error
        else "starting" if starting
        else "degraded" if optional_problem
        else "ready"
    )
    summary = {
        "ready": "Все компоненты готовы.",
        "starting": "Сервер готов, модель загружается.",
        "degraded": "Основные функции готовы, есть необязательные компоненты для настройки.",
        "error": "Нужна проверка обязательных компонентов.",
    }[overall]

    return {
        "ok": not critical_error,
        "overall": overall,
        "summary": summary,
        "identity": "Универсальный личный агент",
        "time": datetime.now().isoformat(timespec="seconds"),
        "platform": {
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "model": model,
        "whisper": whisper,
        "backup": backups,
        "obsidian": obsidian,
        "components": components,
    }
