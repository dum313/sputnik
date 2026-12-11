# -*- coding: utf-8 -*-
"""
Полная безопасная самопроверка Джарвиса.

В отличие от быстрого ``/api/health`` этот прогон по явной команде пользователя
проверяет реальное чтение данных, временную атомарную запись, выбранную модель и последний
бэкап. Пользовательские записи не изменяются: тестовая запись живёт только во
временной папке, модель вызывается напрямую без инструментов и истории.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import platform
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from typing import Any, Callable, Iterable, Mapping, Optional

import backup
import config
import diary
import embedded_model
import logger as log_module
import macos_notifications
import storage
import tasks_planner


CheckResult = Mapping[str, Any]
CheckCallable = Callable[[dict[str, Any]], CheckResult]

MAX_RECENT_RUNS = 8
MEMORY_SETTLE_SECONDS = 1.0
TERMINAL_STATUSES = frozenset({"completed", "error"})
CHECK_TERMINAL_STATUSES = frozenset({"passed", "warning", "failed", "skipped"})
_PUBLIC_METRIC_KEYS = frozenset(
    {
        "clients",
        "objects",
        "tasks",
        "shared_entries",
        "facts",
        "links",
        "model_seconds",
        "model_memory_mb",
        "cache_memory_mb",
        "process_memory_mb",
        "backup_age_days",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _safe_metrics(value: Any) -> dict[str, Any]:
    """Оставить только заранее разрешённые обезличенные числовые метрики."""
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, Any] = {}
    for key, item in value.items():
        clean_key = str(key)
        if clean_key not in _PUBLIC_METRIC_KEYS:
            continue
        if isinstance(item, bool):
            result[clean_key] = item
        elif isinstance(item, (int, float)):
            result[clean_key] = round(item, 2) if isinstance(item, float) else item
    return result


def _safe_detail(value: Any, fallback: str) -> str:
    text = " ".join(str(value or "").split())
    return text[:280] if text else fallback


@dataclass(frozen=True)
class CheckSpec:
    id: str
    label: str
    required: bool
    run: CheckCallable


class SelfTestManager:
    """Потокобезопасный single-flight менеджер самопроверки."""

    def __init__(
        self,
        checks: Optional[Iterable[CheckSpec]] = None,
        *,
        history_limit: int = MAX_RECENT_RUNS,
        thread_factory: Callable[..., threading.Thread] = threading.Thread,
    ) -> None:
        if history_limit < 1:
            raise ValueError("history_limit должен быть положительным")
        self._checks = tuple(checks or CHECKS)
        self._history_limit = int(history_limit)
        self._thread_factory = thread_factory
        self._lock = threading.RLock()
        self._runs: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self._active_run_id: Optional[str] = None

    def start(self, base: str, port: int = 5050) -> tuple[dict[str, Any], bool]:
        """
        Запустить проверку или вернуть уже идущую.

        Возвращает ``(снимок, already_running)``. Worker запускается после
        регистрации записи, поэтому даже двойной клик создаёт только один
        физический прогон.
        """
        with self._lock:
            active = self._runs.get(self._active_run_id or "")
            if active and active["status"] not in TERMINAL_STATUSES:
                return self._public_locked(active), True

            run_id = secrets.token_urlsafe(18)
            now = _utc_now()
            checks = [
                {
                    "id": spec.id,
                    "label": spec.label,
                    "required": spec.required,
                    "status": "pending",
                    "detail": "Ожидает проверки",
                    "duration_ms": None,
                    "metrics": {},
                }
                for spec in self._checks
            ]
            record = {
                "run_id": run_id,
                "status": "running",
                "overall": "running",
                "started_at": now,
                "finished_at": None,
                "duration_ms": None,
                "total": len(checks),
                "completed": 0,
                "current_check": None,
                "checks": checks,
                "summary": None,
                "_started_monotonic": time.monotonic(),
                "_context": {
                    "base": os.path.abspath(base),
                    "port": int(port),
                },
            }
            self._runs[run_id] = record
            self._active_run_id = run_id
            self._prune_locked()

            worker = self._thread_factory(
                target=self._worker,
                args=(run_id,),
                daemon=True,
                name=f"jarvis-self-test-{run_id[:6]}",
            )
            try:
                worker.start()
            except Exception:
                record["status"] = "error"
                record["overall"] = "error"
                record["finished_at"] = _utc_now()
                record["summary"] = {
                    "headline": "Не удалось запустить самопроверку.",
                    "passed": 0,
                    "warnings": 0,
                    "failed": 1,
                }
                self._active_run_id = None
                raise
            return self._public_locked(record), False

    def get(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._runs.get(str(run_id))
            if record is None:
                raise KeyError(run_id)
            return self._public_locked(record)

    def _worker(self, run_id: str) -> None:
        try:
            for index, spec in enumerate(self._checks):
                with self._lock:
                    record = self._runs[run_id]
                    record["current_check"] = spec.id
                    record["checks"][index]["status"] = "running"
                    record["checks"][index]["detail"] = "Проверяется…"
                    context = dict(record["_context"])

                started = time.monotonic()
                try:
                    raw = spec.run(context)
                    status = str(raw.get("status") or "").lower()
                    if status not in CHECK_TERMINAL_STATUSES:
                        raise ValueError("неизвестный статус проверки")
                    detail = _safe_detail(raw.get("detail"), "Проверка завершена.")
                    metrics = _safe_metrics(raw.get("metrics"))
                except Exception as exc:
                    log_module.log_error(
                        "Полная самопроверка, этап %s: %s",
                        spec.id,
                        exc,
                    )
                    status = "failed" if spec.required else "warning"
                    detail = (
                        "Проверка не прошла. Подробности сохранены в «Журнале»."
                        if spec.required
                        else "Компонент требует внимания. Подробности есть в «Журнале»."
                    )
                    metrics = {}

                duration_ms = max(0, round((time.monotonic() - started) * 1000))
                with self._lock:
                    record = self._runs[run_id]
                    item = record["checks"][index]
                    item.update(
                        status=status,
                        detail=detail,
                        duration_ms=duration_ms,
                        metrics=metrics,
                    )
                    record["completed"] = index + 1

            self._finish(run_id)
        except Exception as exc:  # защита реестра от неожиданной ошибки worker-а
            log_module.log_error("Полная самопроверка прервана: %s", exc)
            with self._lock:
                record = self._runs.get(run_id)
                if record is not None:
                    record["status"] = "error"
                    record["overall"] = "error"
                    record["current_check"] = None
                    record["finished_at"] = _utc_now()
                    record["duration_ms"] = max(
                        0,
                        round(
                            (time.monotonic() - record["_started_monotonic"]) * 1000
                        ),
                    )
                    record["summary"] = {
                        "headline": "Самопроверка неожиданно прервалась.",
                        "passed": 0,
                        "warnings": 0,
                        "failed": 1,
                    }
                if self._active_run_id == run_id:
                    self._active_run_id = None

    def _finish(self, run_id: str) -> None:
        with self._lock:
            record = self._runs[run_id]
            passed = sum(item["status"] == "passed" for item in record["checks"])
            warnings = sum(item["status"] == "warning" for item in record["checks"])
            failed = sum(item["status"] == "failed" for item in record["checks"])
            critical_failed = any(
                item["required"] and item["status"] == "failed"
                for item in record["checks"]
            )
            if critical_failed:
                overall = "error"
                headline = "Есть ошибка в обязательном компоненте."
            elif failed or warnings:
                overall = "warning"
                headline = "Джарвис работает, но есть пункты для внимания."
            else:
                overall = "ready"
                headline = "Все обязательные проверки пройдены."
            record["status"] = "completed"
            record["overall"] = overall
            record["current_check"] = None
            record["finished_at"] = _utc_now()
            record["duration_ms"] = max(
                0,
                round((time.monotonic() - record["_started_monotonic"]) * 1000),
            )
            record["summary"] = {
                "headline": headline,
                "passed": passed,
                "skipped": sum(item["status"] == "skipped" for item in record["checks"]),
                "warnings": warnings,
                "failed": failed,
            }
            if self._active_run_id == run_id:
                self._active_run_id = None
            self._prune_locked()

    def _public_locked(self, record: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(
            {
                "run_id": record["run_id"],
                "status": record["status"],
                "overall": record["overall"],
                "started_at": record["started_at"],
                "finished_at": record["finished_at"],
                "duration_ms": record["duration_ms"],
                "total": record["total"],
                "completed": record["completed"],
                "current_check": record["current_check"],
                "checks": record["checks"],
                "summary": record["summary"],
            }
        )

    def _prune_locked(self) -> None:
        if len(self._runs) <= self._history_limit:
            return
        for candidate in list(self._runs):
            if len(self._runs) <= self._history_limit:
                break
            if candidate != self._active_run_id:
                del self._runs[candidate]


def _check_server(context: dict[str, Any]) -> CheckResult:
    port = int(context["port"])
    machine = platform.machine()
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        health = json.loads(response.read(2048))
        if response.status != 200 or not isinstance(health, dict) or health.get("service") != "jarvis":
            raise ValueError("ответ другого сервиса")
    except (OSError, HTTPException, ValueError):
        return {"status": "failed", "detail": f"Сервер Джарвиса не подтвердил готовность на порту {port}."}
    finally:
        connection.close()

    lock_file = os.path.join(
        context["base"], "logs", ".jarvis-launch.lock", "pid"
    )
    lock_ready = False
    try:
        with open(lock_file, "r", encoding="utf-8") as stream:
            launcher_pid = int(stream.read().strip())
        if launcher_pid > 0:
            os.kill(launcher_pid, 0)
            lock_ready = True
    except (OSError, ValueError):
        lock_ready = False

    if not lock_ready:
        return {
            "status": "warning",
            "detail": f"Сервер на порту {port} готов. Отдельный процесс ярлыка не подтверждён.",
        }
    return {
        "status": "passed",
        "detail": f"127.0.0.1:{port} · {machine} · ярлык запущен.",
    }


def _check_storage(context: dict[str, Any]) -> CheckResult:
    data_dir = os.path.join(context["base"], "data")
    if not os.path.isdir(data_dir):
        return {"status": "failed", "detail": "Папка данных отсутствует."}
    with tempfile.TemporaryDirectory(prefix=".self-test-", dir=data_dir) as temp_dir:
        probe = os.path.join(temp_dir, "probe.json")
        storage.save_json(probe, {"sequence": [1]})

        def append(data: dict[str, Any]) -> None:
            data["sequence"].append(2)

        storage.mutate_json(probe, {"sequence": []}, append)
        result = storage.load_json_strict(probe)
        if result != {"sequence": [1, 2]}:
            raise RuntimeError("атомарный цикл вернул неверные данные")
    return {
        "status": "passed",
        "detail": "Чтение и атомарная запись работают; временный тест удалён.",
    }


def _optional_store(path: str, empty: Any) -> Any:
    # Первая запись создаёт файл. Ошибки чтения, симлинки без цели и неверный
    # JSON уже существующего хранилища должны оставаться видны диагностике.
    try:
        os.lstat(path)
    except FileNotFoundError:
        return empty
    return storage.load_json_strict(path)


def _list_json(path: str, label: str) -> list[dict[str, Any]]:
    value = _optional_store(path, [])
    if not isinstance(value, list):
        raise TypeError(f"{label}: ожидался список")
    if any(not isinstance(item, dict) for item in value):
        raise TypeError(f"{label}: найдена запись неверного формата")
    return value


def _duplicates(items: list[dict[str, Any]]) -> bool:
    identifiers = [item.get("id") for item in items if item.get("id") is not None]
    return len(identifiers) != len(set(map(str, identifiers)))


def _check_data(context: dict[str, Any]) -> CheckResult:
    base = context["base"]
    # Клиенты и задачи — SQLite (Этап 2/3 SQLite-фундамента): дубликаты id
    # там структурно невозможны (AUTOINCREMENT PRIMARY KEY), поэтому для них
    # проверяется не «нет дублей», а «база вообще открывается и отвечает».
    import repo_clients
    clients = repo_clients.list_clients()
    objects = _list_json(os.environ.get("OBJ_FILE", os.path.join(base, "objekty.json")), "объекты")
    tasks = tasks_planner.list_tasks(include_done=True)
    duplicate_ids = _duplicates(objects)
    return {
        "status": "warning" if duplicate_ids else "passed",
        "detail": (
            "Данные читаются, но найдены повторяющиеся ID."
            if duplicate_ids
            else f"Клиенты: {len(clients)} · объекты: {len(objects)} · задачи: {len(tasks)}."
        ),
        "metrics": {
            "clients": len(clients),
            "objects": len(objects),
            "tasks": len(tasks),
        },
    }


def _check_memory(context: dict[str, Any]) -> CheckResult:
    shared = _optional_store(config.PAMYAT_FILE, {"entries": []})
    entries = shared.get("entries") if isinstance(shared, dict) else None
    if not isinstance(entries, list):
        raise TypeError("неверный формат общей памяти")

    personal_path = config.PERSONAL_MEMORY_FILE
    graph_path = os.path.join(os.path.dirname(personal_path), "граф.json")
    graph = _optional_store(graph_path, {"nodes": [], "edges": []})
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    edges = graph.get("edges") if isinstance(graph, dict) else None
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise TypeError("неверный формат графа памяти")

    try:
        os.lstat(personal_path)
    except FileNotFoundError:
        personal_ready = False
    else:
        if not os.path.isfile(personal_path) or not os.access(personal_path, os.R_OK):
            raise OSError("Файл личной памяти недоступен")
        personal_ready = True
    return {
        "status": "passed",
        "detail": (f"Записей в общей памяти — {len(entries)}, фактов — {len(nodes)}, связей — {len(edges)}."
                   + ("" if personal_ready else " Личная память пока пуста.")),
        "metrics": {
            "shared_entries": len(entries),
            "facts": len(nodes),
            "links": len(edges),
        },
    }


def _check_reminders(_context: dict[str, Any]) -> CheckResult:
    tasks = tasks_planner.list_tasks()
    notifications = macos_notifications.is_available()
    return {
        "status": "passed" if notifications else "warning",
        "detail": (
            f"Планировщик читает {len(tasks)} задач · уведомления macOS готовы."
            if notifications
            else "Планировщик готов, но уведомления macOS недоступны."
        ),
        "metrics": {"tasks": len(tasks)},
    }


def _check_voice(_context: dict[str, Any]) -> CheckResult:
    status = diary.whisper_status()
    if not status.get("available"):
        return {
            "status": "warning",
            "detail": "Голосовой движок пока не готов; текстовый Джарвис работает.",
        }
    model = str(status.get("model") or config.WHISPER_MODEL)
    cached = diary.whisper_model_cached(model)
    return {
        "status": "passed" if cached else "warning",
        "detail": (
            f"Whisper {model} готов."
            if cached
            else f"Whisper {model}: движок готов, модель загрузится при первой записи."
        ),
    }


def _check_tools(_context: dict[str, Any]) -> CheckResult:
    modules = {
        "PDF": "reportlab",
        "Excel": "openpyxl",
        "веб-поиск": "ddgs",
    }
    missing = [
        label
        for label, module in modules.items()
        if importlib.util.find_spec(module) is None
    ]
    return {
        "status": "warning" if missing else "passed",
        "detail": (
            "Требуют настройки: " + ", ".join(missing) + "."
            if missing
            else "PDF, Excel и веб-поиск доступны."
        ),
    }


def _safe_zip_names(names: Iterable[str]) -> bool:
    for name in names:
        normalized = str(name).replace("\\", "/")
        if normalized.startswith("/") or ".." in normalized.split("/"):
            return False
    return True


def _check_backup(_context: dict[str, Any]) -> CheckResult:
    items = backup.list_backups()
    if not items:
        return {"status": "warning", "detail": "Резервная копия ещё не создана."}

    for name in items[:3]:
        path = os.path.join(backup.BACKUPS_DIR, name)
        try:
            checked = backup.validate_backup(path, test_restore=True)
            if not checked.get("ok"):
                continue
            age_days = max(0, int((time.time() - os.path.getmtime(path)) // 86400))
            return {
                "status": "passed" if age_days <= 2 else "warning",
                "detail": (
                    f"Копия целая и тестово восстановлена · {age_days} дн."
                    if age_days
                    else "Копия целая и тестово восстановлена · создана сегодня."
                ),
                "metrics": {
                    "backup_age_days": age_days,
                    "backup_files": int(checked.get("files", 0)),
                },
            }
        except OSError:
            continue
    return {
        "status": "warning",
        "detail": "Не удалось подтвердить целостность последних резервных копий.",
    }


def _check_model(_context: dict[str, Any]) -> CheckResult:
    before = embedded_model.status()
    if before.get("state") not in {"installed", "ready"}:
        import local_model_setup

        catalog, _ = local_model_setup.inspect_models()
        current = next((option for option in catalog["options"]
                        if option["id"] == catalog["current_id"] and option["ready"]), None)
        if current and current["backend"] == "lmstudio":
            return {"status": "passed", "detail": "LM Studio подтверждает выбранную модель " + current["label"] + "."}
        if before.get("state") == "error" or catalog["unavailable_saved_label"]:
            return {"status": "failed", "detail": "Выбранная модель недоступна. Проверь её в настройках."}
        if before.get("state") == "loading":
            return {"status": "warning", "detail": "Модель загружается. Повтори проверку после загрузки."}
        if catalog["lmstudio_error"]:
            return {"status": "warning", "detail": "Не удалось проверить список LM Studio."}
        return {"status": "skipped", "detail": "Модель для чата пока не подключена. Задачи доступны."}

    started = time.monotonic()
    release_after_probe = before.get("state") == "installed"
    try:
        answer = embedded_model.try_query_if_idle(
            "Ты выполняешь внутреннюю техническую проверку. Не используй инструменты.",
            "Верни только слово: ГОТОВ",
            max_tokens=12,
        )
        if answer is None:
            release_after_probe = False
            return {
                "status": "warning",
                "detail": "Модель уже отвечает на другую задачу; проба безопасно пропущена.",
            }
        elapsed = time.monotonic() - started
        if not answer.strip():
            return {
                "status": "failed",
                "detail": "Модель загрузилась, но не вернула ответ.",
            }
        after = embedded_model.status()
        memory_mb = int(after.get("active_memory_mb") or 0)
        cache_mb = int(after.get("cache_memory_mb") or 0)
        return {
            "status": "passed",
            "detail": f"Модель MLX ответила за {elapsed:.1f} сек.",
            "metrics": {
                "model_seconds": elapsed,
                "model_memory_mb": memory_mb,
                "cache_memory_mb": cache_mb,
            },
        }
    finally:
        if release_after_probe:
            embedded_model.unload(force=True)


def _current_process_memory_mb() -> int:
    try:
        result = subprocess.run(
            ["/usr/bin/footprint", str(os.getpid())],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        match = re.search(
            r"Footprint:\s*([\d.,]+)\s*(KB|MB|GB)",
            result.stdout or "",
            flags=re.IGNORECASE,
        )
        if result.returncode == 0 and match:
            amount = float(match.group(1).replace(",", ""))
            unit = match.group(2).upper()
            if unit == "KB":
                amount /= 1024
            elif unit == "GB":
                amount *= 1024
            return max(1, round(amount))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass

    # Запасной вариант для не-macOS и сред, где footprint недоступен. RSS
    # менее точно учитывает unified memory, поэтому используется только здесь.
    try:
        result = subprocess.run(
            ["/bin/ps", "-o", "rss=", "-p", str(os.getpid())],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        match = re.search(r"(\d+)", result.stdout or "")
        if result.returncode == 0 and match:
            return max(1, round(int(match.group(1)) / 1024))
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


def _check_resources(_context: dict[str, Any]) -> CheckResult:
    # После mx.clear_cache() macOS освобождает unified memory асинхронно.
    # Короткая пауза выполняется только в background-worker и даёт пользователю
    # устойчивый idle-footprint вместо переходного значения сразу после Qwen.
    time.sleep(MEMORY_SETTLE_SECONDS)
    memory_mb = _current_process_memory_mb()
    if memory_mb <= 0:
        return {
            "status": "warning",
            "detail": "Не удалось измерить текущую память процесса.",
        }
    return {
        "status": "passed",
        "detail": f"После проверки процесс занимает около {memory_mb} МБ.",
        "metrics": {"process_memory_mb": memory_mb},
    }


CHECKS = (
    CheckSpec("server", "Сервер и один запуск", True, _check_server),
    CheckSpec("storage", "Надёжность хранилища", True, _check_storage),
    CheckSpec("data", "Клиенты, объекты и задачи", True, _check_data),
    CheckSpec("memory", "Память и граф знаний", True, _check_memory),
    CheckSpec("reminders", "План дня и уведомления", False, _check_reminders),
    CheckSpec("voice", "Голосовой дневник", False, _check_voice),
    CheckSpec("tools", "PDF, Excel и поиск", False, _check_tools),
    CheckSpec("backup", "Бэкап и тест восстановления", False, _check_backup),
    CheckSpec("model", "Модель чата", False, _check_model),
    CheckSpec("resources", "Оперативная память", False, _check_resources),
)

_manager = SelfTestManager()


def start(base: str, port: int = 5050) -> tuple[dict[str, Any], bool]:
    """Запустить глобальную самопроверку приложения."""
    return _manager.start(base, port)


def snapshot(run_id: str) -> dict[str, Any]:
    """Вернуть публичный bounded-снимок конкретного прогона."""
    return _manager.get(run_id)
