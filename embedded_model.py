# -*- coding: utf-8 -*-
"""
Встроенный движок модели (MLX) — Джарвис думает сам, без LM Studio.

Как работает:
- Модель грузится прямо в процесс через mlx-lm (нативно для Apple Silicon).
- Веса берутся из локальной папки или скачиваются один раз с Hugging Face.
- Если встроенный движок недоступен — models.py сам откатится на LM Studio.

Настройка в .env:
    EMBEDDED_MODEL=1                          # включить встроенный движок
    EMBEDDED_MODEL_PATH=mlx-community/...     # что грузить (репозиторий или папка)

Модели, уже скачанные через LM Studio, можно переиспользовать: укажи путь к
папке модели в EMBEDDED_MODEL_PATH (обычно ~/.lmstudio/models/…).
"""

import gc
import os
import importlib.util
import threading
import time
from typing import Any, List, Dict, Optional

import logger as log_module


class UnsupportedReasoningError(ValueError):
    """Шаблон встроенной модели не поддерживает явный выбор размышлений."""

# Что грузить по умолчанию: та же модель, что советовали для LM Studio
DEFAULT_MODEL = os.environ.get(
    "EMBEDDED_MODEL_PATH", "mlx-community/Qwen3.5-9B-4bit"
).strip()

ENABLED = os.environ.get("EMBEDDED_MODEL", "").strip().lower() in {"1", "true", "yes", "on"}
WARMUP_ENABLED = os.environ.get("EMBEDDED_MODEL_WARMUP", "0").strip().lower() in {
    "1", "true", "yes", "on",
}


def _positive_int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


# Экономный режим для Mac с 24 ГБ: модель не обязана постоянно занимать
# unified memory. После короткого простоя веса выгружаются, а первый следующий
# ответ просто потратит несколько секунд на повторную загрузку с SSD.
IDLE_UNLOAD_SECONDS = _positive_int_env("EMBEDDED_MODEL_IDLE_SECONDS", 120)
CACHE_LIMIT_MB = _positive_int_env("EMBEDDED_MODEL_CACHE_MB", 256)

_model = None
_tokenizer = None
_load_lock = threading.Lock()
_generation_lock = threading.Lock()
_activity_lock = threading.Lock()
_load_failed = False
_loading = False
_active_requests = 0
_last_used_monotonic = 0.0
_unload_timer: Optional[threading.Timer] = None

# Где LM Studio хранит скачанные модели — переиспользуем их, чтобы не качать заново
LMSTUDIO_DIRS = [
    os.path.expanduser("~/.lmstudio/models"),
    os.path.expanduser("~/.cache/lm-studio/models"),
    os.path.expanduser("~/Library/Application Support/LM Studio/models"),
]


def _is_mlx_model_dir(path: str) -> bool:
    """Папка с полностью скачанной MLX-моделью, а не частичным шардом."""
    try:
        names = os.listdir(path)
    except OSError:
        return False
    if "config.json" not in names:
        return False

    index_path = os.path.join(path, "model.safetensors.index.json")
    if os.path.isfile(index_path):
        try:
            import json
            with open(index_path, "r", encoding="utf-8") as stream:
                shards = set(json.load(stream).get("weight_map", {}).values())
            return bool(shards) and all(
                os.path.isfile(os.path.join(path, shard)) for shard in shards
            )
        except (OSError, ValueError, TypeError):
            return False

    return os.path.isfile(os.path.join(path, "model.safetensors"))


def find_local_model() -> Optional[str]:
    """Найти уже скачанную MLX-модель на диске (LM Studio). Приоритет — Qwen."""
    found = []
    for root in LMSTUDIO_DIRS:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, _files in os.walk(root):
            # не углубляемся слишком далеко
            if dirpath.count(os.sep) - root.count(os.sep) > 3:
                dirnames[:] = []
                continue
            if _is_mlx_model_dir(dirpath):
                found.append(dirpath)
                dirnames[:] = []
    if not found:
        return None

    def score(p: str) -> tuple:
        low = p.lower()
        return (
            "qwen3.5" in low,
            "9b" in low,
            "4bit" in low or "4-bit" in low,
            "qwen" in low,          # предпочитаем Qwen (лучше с инструментами)
            "mlx" in low,
        )

    found.sort(key=score, reverse=True)
    return found[0]


def available() -> bool:
    """Есть ли библиотека mlx-lm (Apple Silicon)."""
    try:
        # Импорт mlx_lm может сразу инициализировать Metal. Для статуса достаточно
        # проверить пакет; настоящая инициализация произойдёт только в _load().
        return importlib.util.find_spec("mlx_lm") is not None
    except (ImportError, ValueError):
        return False


def _configure_mlx_memory() -> None:
    """Ограничить свободный Metal-кэш, не затрагивая веса модели."""
    try:
        import mlx.core as mx
        mx.set_cache_limit(CACHE_LIMIT_MB * 1024 * 1024)
    except Exception as exc:
        log_module.log_warning(f"Не удалось настроить кэш MLX: {exc}")


def _clear_mlx_cache() -> None:
    """Вернуть системе временные буферы генерации."""
    try:
        import mlx.core as mx
        mx.synchronize()
        mx.clear_cache()
    except Exception:
        pass


def _cancel_unload_timer_locked() -> None:
    global _unload_timer
    if _unload_timer is not None:
        _unload_timer.cancel()
        _unload_timer = None


def _schedule_idle_unload_locked(delay: Optional[float] = None) -> None:
    """Запланировать выгрузку; вызывается только под ``_activity_lock``."""
    global _unload_timer
    _cancel_unload_timer_locked()
    if IDLE_UNLOAD_SECONDS <= 0 or _model is None or _active_requests:
        return
    seconds = max(0.05, float(IDLE_UNLOAD_SECONDS if delay is None else delay))
    timer = threading.Timer(seconds, _idle_unload_worker)
    timer.daemon = True
    _unload_timer = timer
    timer.start()


def _begin_request() -> None:
    global _active_requests
    with _activity_lock:
        _active_requests += 1
        _cancel_unload_timer_locked()


def _end_request() -> None:
    global _active_requests, _last_used_monotonic
    with _activity_lock:
        _active_requests = max(0, _active_requests - 1)
        _last_used_monotonic = time.monotonic()
        if _active_requests == 0:
            _schedule_idle_unload_locked()


def unload(force: bool = False) -> bool:
    """Безопасно выгрузить веса, когда генерация не выполняется."""
    global _model, _tokenizer, _unload_timer
    with _activity_lock:
        if _active_requests:
            return False
        if not force and IDLE_UNLOAD_SECONDS > 0 and _last_used_monotonic:
            idle_for = time.monotonic() - _last_used_monotonic
            if idle_for < IDLE_UNLOAD_SECONDS:
                _schedule_idle_unload_locked(IDLE_UNLOAD_SECONDS - idle_for)
                return False
        _cancel_unload_timer_locked()
        with _generation_lock:
            with _load_lock:
                if _model is None:
                    return False
                _model = None
                _tokenizer = None
    gc.collect()
    _clear_mlx_cache()
    log_module.log_info("Встроенная модель выгружена — память освобождена")
    return True


def _idle_unload_worker() -> None:
    global _unload_timer
    with _activity_lock:
        _unload_timer = None
    unload(force=False)


def _load():
    """Загрузить модель в память (один раз, лениво)."""
    global _model, _tokenizer, _load_failed, _loading
    if _model is not None:
        return _model, _tokenizer
    if _load_failed:
        raise RuntimeError("Встроенная модель ранее не загрузилась")

    with _load_lock:
        if _model is not None:
            return _model, _tokenizer
        _loading = True
        try:
            from mlx_lm import load
            _configure_mlx_memory()
            target = DEFAULT_MODEL
            # auto (или путь не существует) → берём уже скачанную модель с диска
            if target.lower() == "auto" or not os.path.isdir(target):
                local = find_local_model()
                if local:
                    target = local
                    log_module.log_info(f"Нашёл готовую модель на диске: {local} (скачивать не нужно)")
                elif target.lower() == "auto":
                    raise RuntimeError(
                        "Готовых MLX-моделей на диске нет. Скачай любую MLX-модель в LM Studio "
                        "или укажи имя модели в EMBEDDED_MODEL_PATH."
                    )
            log_module.log_info(f"Загружаю встроенную модель: {target}")
            _model, _tokenizer = load(target)
            log_module.log_info("Встроенная модель загружена — LM Studio не нужна")
        except Exception as e:
            _load_failed = True
            log_module.log_warning(f"Встроенная модель недоступна: {e}")
            raise
        finally:
            _loading = False
    return _model, _tokenizer


def warmup() -> bool:
    """Прогреть модель при старте приложения. True, если готова."""
    if not ENABLED or not available():
        return False
    _begin_request()
    try:
        _load()
        return True
    except Exception:
        return False
    finally:
        _end_request()


def _chat_reserved(messages: List[Dict[str, str]], max_tokens: int, *, thinking: Optional[bool] = None) -> str:
    """Сгенерировать ответ для уже зарегистрированного активного запроса."""
    from mlx_lm import generate
    model, tokenizer = _load()
    if thinking is not None:
        template = getattr(tokenizer, "chat_template", None)
        if not isinstance(template, str) or "enable_thinking" not in template:
            raise UnsupportedReasoningError("Шаблон встроенной модели не поддерживает переключение размышлений")

    # MLX и общий tokenizer используют изменяемое состояние во время генерации.
    # Параллельные запросы могут смешать KV-кэши или завершить процесс. Загрузку
    # модели оставляем вне этого лока: её независимо защищает _load_lock.
    with _generation_lock:
        try:
            if hasattr(tokenizer, "apply_chat_template") and tokenizer.chat_template:
                try:
                    # enable_thinking=False — модель не «думает вслух», отвечает сразу.
                    # Это ускоряет ответ в разы (Qwen3.5 по умолчанию рассуждает).
                    prompt = tokenizer.apply_chat_template(
                        messages, add_generation_prompt=True, tokenize=False,
                        enable_thinking=thinking if thinking is not None else False,
                    )
                except TypeError:
                    if thinking is not None:
                        raise UnsupportedReasoningError(
                            "Встроенная модель не принимает настройку размышлений"
                        )
                    prompt = tokenizer.apply_chat_template(
                        messages, add_generation_prompt=True, tokenize=False
                    )
            else:  # запасной вариант для моделей без шаблона
                prompt = "\n".join(f"{m['role']}: {m['content']}" for m in messages) + "\nassistant:"

            text = generate(
                model, tokenizer, prompt=prompt,
                max_tokens=max_tokens, verbose=False,
            )
        finally:
            _clear_mlx_cache()
    return (text or "").strip()


def chat(messages: List[Dict[str, str]], max_tokens: int = 1200, *, thinking: Optional[bool] = None) -> str:
    """Ответ модели на список сообщений [{role, content}, ...]."""
    if thinking is not None and not isinstance(thinking, bool):
        raise ValueError("thinking должен быть true, false или null")
    _begin_request()
    try:
        return _chat_reserved(messages, max_tokens, **({} if thinking is None else {"thinking": thinking}))
    finally:
        _end_request()


def query(role: str, task: str, max_tokens: Optional[int] = None, *, thinking: Optional[bool] = None) -> str:
    """Простой запрос: системная роль + задача."""
    if max_tokens is None:
        try:
            import config
            max_tokens = config.LOCAL_MAX_TOKENS
        except Exception:
            max_tokens = 900
    return chat(
        [{"role": "system", "content": role}, {"role": "user", "content": task}],
        max_tokens=max_tokens,
        **({} if thinking is None else {"thinking": thinking}),
    )


def try_query_if_idle(
    role: str,
    task: str,
    max_tokens: int = 12,
) -> Optional[str]:
    """
    Выполнить короткую техническую пробу, только если движок сейчас свободен.

    Возвращает ``None``, когда уже идёт пользовательский ответ. Резервирование
    выполняется атомарно под activity-lock, поэтому две самопроверки не
    загрузят модель одновременно. Проба не использует инструменты, историю
    диалога или пользовательскую память.
    """
    global _active_requests
    with _activity_lock:
        if _active_requests or _loading:
            return None
        _active_requests += 1
        _cancel_unload_timer_locked()
    try:
        return _chat_reserved(
            [
                {"role": "system", "content": role},
                {"role": "user", "content": task},
            ],
            max(1, min(int(max_tokens), 32)),
        )
    finally:
        _end_request()


def status() -> Dict[str, Any]:
    """Состояние движка — для диагностики и интерфейса."""
    path = DEFAULT_MODEL if os.path.isdir(DEFAULT_MODEL) else find_local_model()
    installed = bool(path and _is_mlx_model_dir(path))
    if not ENABLED:
        state = "disabled"
    elif _load_failed:
        state = "error"
    elif _model is not None:
        state = "ready"
    elif _loading:
        state = "loading"
    elif available() and installed:
        state = "installed"
    else:
        state = "missing"
    active_memory_mb = 0
    cache_memory_mb = 0
    if _model is not None:
        try:
            import mlx.core as mx
            active_memory_mb = round(mx.get_active_memory() / (1024 * 1024))
            cache_memory_mb = round(mx.get_cache_memory() / (1024 * 1024))
        except Exception:
            pass
    with _activity_lock:
        active_requests = _active_requests
        idle_seconds = (
            max(0, round(time.monotonic() - _last_used_monotonic))
            if _last_used_monotonic and not _active_requests else 0
        )
    return {
        "enabled": ENABLED,
        "library": available(),
        "loaded": _model is not None,
        "model": DEFAULT_MODEL,
        "path": path or "",
        "installed": installed,
        "state": state,
        "failed": _load_failed,
        "warmup": WARMUP_ENABLED,
        "idle_unload_seconds": IDLE_UNLOAD_SECONDS,
        "idle_seconds": idle_seconds,
        "active_requests": active_requests,
        "active_memory_mb": active_memory_mb,
        "cache_memory_mb": cache_memory_mb,
    }
