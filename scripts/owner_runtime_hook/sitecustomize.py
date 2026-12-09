"""Ранний ограниченный owner runtime, включаемый только run_local_owner.py.

До установки socket gate не импортируются app/config/SDK. Публичная сеть
доступна только защищённому сбору цен. Это не системная sandbox для native
процессов; сторонние MCP и native DDGS в owner-окружении выключены.
"""

from __future__ import annotations

from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from typing import Any, Callable


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _model_name(config: Any) -> str:
    name = str(getattr(config, "LOCAL_MODEL", getattr(config, "MODEL_LOCAL", "local")))
    if name.startswith(("/", "\\")):
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
    return name[:120]


class RuntimeState:
    """Только технические поля: никакие args/results/имена клиентов не пишутся."""

    def __init__(self, project: Path) -> None:
        self.path = project / "logs" / "owner-runtime-state.json"
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {
            "version": 1, "pid": os.getpid(), "updated_at": _now(),
            "mode": "offline", "model": "starting", "guard_active": True,
            "public_prices_enabled": True, "automatic_media_deletion": False,
            "backup_rotation_deletion": False, "scheduler_state": 0,
            "job_count": 0, "price_next_run_at": None,
            "minute_jobs": {
                name: {"success_count": 0, "error_count": 0, "last_at": None,
                       "last_exception_class": None}
                for name in ("day-dispatcher", "outbox-reconciler")
            },
        }

    def write(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".owner-runtime-", dir=self.path.parent)
            try:
                os.fchmod(fd, 0o600)
                handle = os.fdopen(fd, "w", encoding="utf-8")
                fd = -1  # handle теперь единственный владелец дескриптора.
                with handle:
                    json.dump(self.data, handle, ensure_ascii=False, indent=2)
                    handle.flush(); os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            except BaseException:
                if fd != -1:
                    os.close(fd)
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                raise

    def update_scheduler(self, scheduler: Any, config: Any) -> None:
        with self.lock:
            jobs = scheduler.get_jobs()
            price = next((job for job in jobs
                          if getattr(job.func, "__name__", "") == "_обновить_цены_safe"), None)
            next_time = getattr(price, "next_run_time", None)
            self.data.update({
                "updated_at": _now(), "model": _model_name(config),
                "scheduler_state": scheduler.state, "job_count": len(jobs),
                "price_next_run_at": next_time.isoformat() if next_time else None,
            })
            self.write()

    def record_job(self, event: Any, executed_code: int) -> None:
        with self.lock:
            stats = self.data["minute_jobs"].get(event.job_id)
            if stats is None:
                return
            success = event.code == executed_code
            stats["success_count" if success else "error_count"] += 1
            stats["last_at"] = _now()
            exception = getattr(event, "exception", None)
            stats["last_exception_class"] = type(exception).__name__ if exception else None
            self.data["updated_at"] = _now()
            self.write()


def install_owner_runtime(
    project: Path,
    *,
    socket_module: Any = socket,
    scheduler_class: Any = None,
    loader: Callable[[str], Any] = importlib.import_module,
) -> RuntimeState:
    """Установить gate сейчас, а policy/collector — после штатного импорта config."""
    root = Path(project).resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from scripts.owner_price_reads import PublicPriceReadGate

    gate = PublicPriceReadGate(
        socket_module.socket.connect, socket_module.socket.connect_ex,
        socket_module.getaddrinfo, socket_module.socket.sendto,
    )
    socket_module.socket.connect = lambda sock, address: gate.connect(sock, address)
    socket_module.socket.connect_ex = lambda sock, address: gate.connect_ex(sock, address)
    socket_module.getaddrinfo = gate.getaddrinfo
    socket_module.socket.sendto = lambda sock, *args: gate.sendto(sock, *args)
    # Всё стороннее импортируется уже за ранним socket-барьером.
    if scheduler_class is None:
        scheduler_class = loader("apscheduler.schedulers.background").BackgroundScheduler
    events = loader("apscheduler.events")
    original_start = scheduler_class.start
    state = RuntimeState(root)
    state.write()

    def start(scheduler: Any, *args: Any, **kwargs: Any):
        config = loader("config")
        if (config.MODE != "offline" or os.environ.get("DIARY_RETAIN_DAYS") != "0"
                or os.environ.get("BACKUPS_KEEP") != "0"):
            raise RuntimeError("Owner runtime требует локальную модель и выключенное автоудаление")
        if any(os.environ.get(key) for key in (
            "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID", "WHATSAPP_CLOUD_ACCESS_TOKEN", "BITRIX_WEBHOOK_URL",
        )):
            raise RuntimeError("Внешние ключи недоступны локальному owner runtime")
        policy = loader("web_policy")
        prices = loader("prices")
        gate.install_web_policy(policy)
        if getattr(prices.собрать, "_owner_price_gate", None) is not gate:
            collector = gate.wrap_collector(prices.собрать)
            collector._owner_price_gate = gate
            prices.собрать = collector
        if not getattr(scheduler, "_owner_runtime_listener", False):
            scheduler.add_listener(
                lambda event: state.record_job(event, events.EVENT_JOB_EXECUTED),
                events.EVENT_JOB_EXECUTED | events.EVENT_JOB_ERROR,
            )
            scheduler._owner_runtime_listener = True
        kwargs["paused"] = False
        result = original_start(scheduler, *args, **kwargs)
        state.update_scheduler(scheduler, config)
        return result

    scheduler_class.start = start
    return state


def _activate_from_environment() -> None:
    if os.environ.get("JARVIS_OWNER_RUNTIME") != "1":
        return
    try:
        project = os.environ["JARVIS_OWNER_PROJECT"]
        install_owner_runtime(Path(project))
    except BaseException:
        # Python иначе печатает ошибку sitecustomize и продолжает app без hook.
        os.write(2, "Безопасное окружение Джарвиса не установлено; запуск остановлен.\n".encode())
        os._exit(78)


if __name__ == "sitecustomize":
    _activate_from_environment()
