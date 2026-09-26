# -*- coding: utf-8 -*-
"""
Utility functions: error descriptions, validation, helpers.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None

import config
import logger as log_module


_RU_MONTHS = (
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_RU_WEEKDAYS = (
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
)


def krasnoyarsk_now() -> datetime:
    """Текущее системное время в часовом поясе Красноярска."""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("Asia/Krasnoyarsk"))
        except Exception:
            pass
    return datetime.now(timezone(timedelta(hours=7)))


def _human_date(now: datetime) -> str:
    return (
        f"{_RU_WEEKDAYS[now.weekday()]}, {now.day} "
        f"{_RU_MONTHS[now.month]} {now.year} года"
    )


def current_datetime_context(now: Optional[datetime] = None) -> str:
    """Доверенный контекст даты для каждого запроса к модели."""
    current = now or krasnoyarsk_now()
    return (
        "SYSTEM DATE AND TIME (trusted; never guess or contradict):\n"
        f"Сейчас {_human_date(current)}, {current.strftime('%H:%M')} "
        "по Красноярску (UTC+7).\n"
        "Если пользователь спрашивает дату, день недели или время, используй "
        "только эту системную строку."
    )


def _asks_current_date_or_time(text: str) -> tuple[bool, bool]:
    normalized = re.sub(r"[^\wё]+", " ", (text or "").lower()).strip()
    asks_date = any(phrase in normalized for phrase in (
        "какой сегодня день",
        "какой день сегодня",
        "какая сегодня дата",
        "какая дата сегодня",
        "какое сегодня число",
        "какое число сегодня",
        "сегодняшняя дата",
        "какой сегодня день недели",
        "какой день недели",
    ))
    asks_time = any(phrase in normalized for phrase in (
        "который час",
        "сколько сейчас времени",
        "какое сейчас время",
        "сколько времени",
    ))
    return asks_date, asks_time


def system_fact_answer(
    message: str,
    previous_user: str = "",
    now: Optional[datetime] = None,
) -> Optional[str]:
    """Ответить на текущую дату/время без участия языковой модели.

    Повторное «уверен?» тоже обрабатывается детерминированно, если предыдущий
    вопрос пользователя был о дате или времени.
    """
    asks_date, asks_time = _asks_current_date_or_time(message)
    normalized = re.sub(r"[^\wё]+", " ", (message or "").lower()).strip()
    confirmation = normalized in {
        "уверен", "ты уверен", "точно", "это точно", "уверен ли ты",
    }
    if confirmation and previous_user:
        asks_date, asks_time = _asks_current_date_or_time(previous_user)
    if not asks_date and not asks_time:
        return None

    current = now or krasnoyarsk_now()
    if asks_time:
        return (
            f"Сейчас {current.strftime('%H:%M')} по Красноярску (UTC+7). "
            f"Сегодня {_human_date(current)}."
        )
    return f"Сегодня {_human_date(current)}."


def describe_error(error: Exception) -> str:
    """
    Convert technical error to user-friendly message.
    Returns a short hint about what to check.
    """
    error_str = str(error)
    error_lower = error_str.lower()
    
    # Module not found
    if isinstance(error, ModuleNotFoundError) or "no module named" in error_lower:
        module_name = getattr(error, "name", None) or (
            error_str.split("'")[1] if "'" in error_str else "модуль"
        )
        return f"Модуль не установлен: {module_name}. Выполни: pip3 install -r requirements.txt"
    
    # Connection errors (local model down, network issues)
    if "connection" in error_lower or "refused" in error_lower or "connect" in error_lower:
        return (
            "Модель недоступна. Два способа исправить:\n"
            "1) Встроенный движок (без LM Studio): закрой окно Джарвиса и запусти "
            "Джарвис.app заново — он сам доустановит движок и загрузит модель.\n"
            "2) Или открой LM Studio → Developer → выбери модель → Start Server."
        )
    
    # Authentication errors
    if "api_key" in error_lower or "401" in error_str or "authentication" in error_lower or "unauthorized" in error_lower:
        return (
            "Ошибка аутентификации API. Проверь ключ в .env файле "
            "(ANTHROPIC_API_KEY или OPENAI_API_KEY). "
            "Если нет ключа, используй MODE=offline."
        )
    
    # Rate limiting
    if "rate limit" in error_lower or "429" in error_str:
        return "API перегружен (rate limit). Подожди немного и попробуй снова."
    
    # Timeout
    if "timeout" in error_lower or "timed out" in error_lower:
        модель = getattr(config, "MODEL_LOCAL", "модель") or "модель"
        сек = int(getattr(config, "LOCAL_TIMEOUT", 0) or 0)
        return (
            f"Модель не успела ответить за {сек} с. Это нормально для длинных "
            f"задач: «думающая» модель тратит много времени на размышления.\n"
            f"Что сделать: увеличь LOCAL_TIMEOUT в .env (например, до 900) "
            f"или задай вопрос поменьше. "
            f"Заодно проверь, что в LM Studio загружена модель «{модель}»."
        )
    
    # Default: return original error message
    return error_str


def validate_api_key(provider: str) -> Optional[str]:
    """
    Validate and return API key for provider.
    Returns key if valid, None otherwise.
    Logs validation results.
    """
    key = config.get_api_key(provider)
    
    if not key:
        log_module.log_warning(f"No valid API key for {provider}")
        return None
    
    log_module.log_debug(f"API key validated for {provider}")
    return key


def check_provider_available(provider: str) -> bool:
    """Check if provider is available (has valid key or is local)."""
    available = config.has_provider_access(provider)
    
    if not available:
        log_module.log_warning(f"Provider {provider} not available (missing key)")
    else:
        log_module.log_debug(f"Provider {provider} available")
    
    return available


_FRONTMATTER_RE = re.compile(r"^\s*---\s*\n(.*?)\n---\s*\n?", re.DOTALL)

def load_user_context() -> str:
    """Загрузить глобальный контекст пользователя (Контекст.md) из Obsidian."""
    path = config.CONTEXT_FILE
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            # Убираем YAML frontmatter для чистоты промпта
            return _FRONTMATTER_RE.sub("", content, count=1).strip()
        except Exception as e:
            log_module.log_warning(f"Не удалось прочитать файл контекста {path}: {e}")
    return ""


def format_task_for_agent(task: str, memory_context: str) -> str:
    """
    Format task with memory context for agent prompt.
    
    Args:
        task: Main task description
        memory_context: Previous agents' outputs from shared memory
    
    Returns:
        Formatted prompt for agent
    """
    user_context = load_user_context()
    context_block = f"USER PROFILE & BUSINESS CONTEXT (who you work for):\n{user_context}\n\n" if user_context else ""
    date_block = current_datetime_context() + "\n\n"

    # Личная память из аудио-дневника (договорённости, клиенты, планы)
    try:
        import diary
        personal = diary.get_personal_memory()
    except Exception:
        personal = ""
    personal_block = (
        f"PERSONAL MEMORY (важное из дневника пользователя):\n{personal}\n\n"
        if personal else ""
    )

    # Стиль пользователя («учись у меня») — как писать клиентские тексты
    try:
        import self_learning
        style = self_learning.get_style()
    except Exception:
        style = ""
    style_block = (
        f"СТИЛЬ ПОЛЬЗОВАТЕЛЯ (клиентские тексты пиши строго в этом стиле):\n{style}\n\n"
        if style else ""
    )

    # Граф знаний: только связи, относящиеся к текущей задаче
    try:
        import knowledge_graph
        subgraph = knowledge_graph.query(task)
    except Exception:
        subgraph = ""
    graph_block = (
        f"KNOWLEDGE GRAPH (факты, относящиеся к задаче):\n{subgraph}\n\n"
        if subgraph else ""
    )

    return (
        f"{date_block}"
        f"{context_block}"
        f"{personal_block}"
        f"{style_block}"
        f"{graph_block}"
        f"TASK:\n{task}\n\n"
        f"TEAM SHARED MEMORY (context from other agents):\n{memory_context}\n\n"
        f"Do your part of the work and return your findings."
    )


def sanitize_filename(filename: str) -> str:
    """Remove dangerous characters from filename."""
    return filename.replace("..", "_").replace("/", "_").replace("\\", "_")
