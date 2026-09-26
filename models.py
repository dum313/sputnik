# -*- coding: utf-8 -*-
"""
LLM models module: client initialization, querying, error handling with retries.
Supports Claude (Anthropic), GPT (OpenAI), and local models (LM Studio).
"""

import time
from typing import Optional, Any, Callable, Dict, List, Tuple
from functools import wraps

import config
import logger as log_module


# ===== Lazy-loaded client instances =====
_anthropic_client: Optional[Any] = None
_openai_client: Optional[Any] = None
_local_client: Optional[Any] = None
_local_model_id: Optional[str] = None


def get_anthropic_client() -> Any:
    """Get or create Anthropic client."""
    global _anthropic_client
    if _anthropic_client is None:
        try:
            from anthropic import Anthropic
            _anthropic_client = Anthropic()
            log_module.log_info("Anthropic client initialized")
        except ImportError:
            log_module.log_error("anthropic library not installed. Run: pip install anthropic")
            raise
        except Exception as e:
            log_module.log_error(f"Failed to initialize Anthropic client: {e}")
            raise
    return _anthropic_client


def get_openai_client() -> Any:
    """Get or create OpenAI client."""
    global _openai_client
    if _openai_client is None:
        try:
            from openai import OpenAI
            _openai_client = OpenAI()
            log_module.log_info("OpenAI client initialized")
        except ImportError:
            log_module.log_error("openai library not installed. Run: pip install openai")
            raise
        except Exception as e:
            log_module.log_error(f"Failed to initialize OpenAI client: {e}")
            raise
    return _openai_client


def _local_http_client() -> Optional[Any]:
    """HTTP-клиент для локального сервера — заведомо мимо любого прокси.

    По умолчанию httpx читает окружение (`trust_env=True`) и, если там задан
    ALL_PROXY/HTTPS_PROXY, гонит через прокси даже запрос на 127.0.0.1.
    С SOCKS-прокси без пакета `socksio` это падает ImportError'ом ещё до
    отправки — в журнале это выглядело как «модель недоступна» 504 раза
    за 7–8 августа. Локальный адрес через прокси не ходит никогда,
    поэтому окружение здесь просто не читаем.

    Если httpx недоступен, возвращаем None: тогда openai создаст клиент сам,
    и поведение будет прежним, а не сломанным.
    """
    try:
        import httpx
    except ImportError:
        log_module.log_warning(
            "httpx не установлен — локальный клиент может пойти через прокси")
        return None
    return httpx.Client(trust_env=False)


def get_local_client() -> Any:
    """Get or create local model client (LM Studio via OpenAI-compatible API)."""
    global _local_client
    if _local_client is None:
        try:
            from openai import OpenAI
            параметры: Dict[str, Any] = {
                "base_url": config.LOCAL_BASE_URL,
                "api_key": "lm-studio",
                "timeout": config.LOCAL_TIMEOUT,
                "max_retries": 0,   # we handle retries ourselves
            }
            http_client = _local_http_client()
            if http_client is not None:
                параметры["http_client"] = http_client
            _local_client = OpenAI(**параметры)
            log_module.log_info(f"Local client initialized ({config.LOCAL_BASE_URL})")
        except ImportError:
            log_module.log_error("openai library not installed. Run: pip install openai")
            raise
        except Exception as e:
            log_module.log_error(f"Failed to initialize local client: {e}")
            raise
    return _local_client


def _normalise_model_id(model_id: str) -> str:
    """Привести id модели к виду, удобному для поиска по части имени."""
    return model_id.lower().replace("_", "-").replace("/", "-")


_local_model_cache: dict = {}


def resolve_local_model(requested_name: Optional[str] = None) -> str:
    """Найти id модели, который понимает запущенный сервер LM Studio.

    В `.env` хранится короткое стабильное имя (например, `gpt-oss-20b`),
    а LM Studio может возвращать полное имя репозитория, квантизации и ревизии.
    Поддерживает несколько моделей (умная + быстрая): кэш по имени.
    Запрос к `/v1/models` идёт только на localhost и не включает интернет.
    """
    global _local_model_id
    requested = (requested_name or config.MODEL_LOCAL).strip()
    if requested in _local_model_cache:
        return _local_model_cache[requested]
    if requested_name is None and _local_model_id:
        return _local_model_id
    client = get_local_client()
    try:
        response = client.models.list()
        available = [
            str(item.id)
            for item in response.data
            if getattr(item, "id", None)
        ]
    except Exception as exc:
        # Пусть chat-запрос выдаст окончательную ошибку подключения. Такой
        # fallback также совместим со старыми версиями LM Studio.
        log_module.log_warning(
            f"Could not inspect local models at {config.LOCAL_BASE_URL}: {exc}. "
            f"Using configured id {requested!r}."
        )
        return requested

    if not available:
        log_module.log_warning(
            "LM Studio returned no loaded models. "
            f"Using configured id {requested!r}."
        )
        return requested

    def _remember(resolved):
        global _local_model_id
        _local_model_cache[requested] = resolved
        if requested_name is None:
            _local_model_id = resolved
        return resolved

    exact = next((item for item in available if item.lower() == requested.lower()), None)
    if exact:
        return _remember(exact)

    # Например, gpt-oss-20b совпадёт с openai/gpt-oss-20b-GGUF.
    requested_normalised = _normalise_model_id(requested)
    matching = [
        item for item in available
        if requested_normalised in _normalise_model_id(item)
    ]
    if matching:
        log_module.log_info(
            f"LM Studio model resolved: {requested!r} -> {matching[0]!r}"
        )
        return _remember(matching[0])

    # Значения auto/local-model оставлены для совместимости: если загружена
    # ровно одна модель, используем её. Модель не подменяем тихо.
    if requested.lower() in {"auto", "local-model"} and len(available) == 1:
        log_module.log_info(f"LM Studio model auto-selected: {available[0]!r}")
        return _remember(available[0])

    log_module.log_warning(
        f"Configured local model {requested!r} was not found. "
        f"Loaded models: {', '.join(available)}"
    )
    # Запрошенная модель (например, быстрая) не загружена в LM Studio —
    # мягко откатываемся на основную, чтобы работа не остановилась.
    if requested_name is not None and requested != config.MODEL_LOCAL.strip():
        return resolve_local_model(None)
    return requested


# ===== Retry decorator with exponential backoff =====

def retry_with_backoff(
    max_attempts: int = config.MAX_RETRIES,
    backoff_base: float = 2.0,
    should_retry: Optional[Callable[[Exception], bool]] = None,
) -> Callable:
    """
    Decorator: retry function with exponential backoff.
    Waits 1s, 2s, 4s, ... between attempts.

    ``should_retry`` позволяет вызывающему коду отличать временный сбой
    транспорта от детерминированной ошибки входных данных. По умолчанию
    сохраняется прежнее поведение — повторять любое исключение.
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            last_error = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    last_error = e
                    retryable = should_retry(e) if should_retry is not None else True
                    if attempt < max_attempts and retryable:
                        wait_time = backoff_base ** (attempt - 1)
                        log_module.log_warning(
                            f"{func.__name__} attempt {attempt}/{max_attempts} failed: {type(e).__name__}. "
                            f"Retrying in {wait_time}s..."
                        )
                        time.sleep(wait_time)
                    elif retryable:
                        log_module.log_error(f"{func.__name__} failed after {max_attempts} attempts")
                    else:
                        raise
            
            raise last_error
        return wrapper
    return decorator


_NON_RETRYABLE_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    AssertionError,
    ImportError,
    NotImplementedError,
    PermissionError,
    FileNotFoundError,
    IsADirectoryError,
)

_RETRYABLE_ERROR_NAMES = (
    "apiconnection",
    "apitimeout",
    "connecterror",
    "connectionerror",
    "connectionreset",
    "internalserver",
    "overloaded",
    "ratelimit",
    "readtimeout",
    "serviceunavailable",
    "temporarilyunavailable",
    "timeout",
)

class _UnsafeToReplayError(RuntimeError):
    """Повтор полного агентного цикла может повторить уже выполненное действие."""


def _provider_status_code(error: Exception) -> Optional[int]:
    """Получить HTTP-код ошибки без жёсткой зависимости от SDK провайдера."""
    for source in (error, getattr(error, "response", None)):
        if source is None:
            continue
        for attr in ("status_code", "status"):
            value = getattr(source, attr, None)
            if isinstance(value, int):
                return value
    return None


def _is_retryable_provider_error(error: Exception) -> bool:
    """Повторять только сбои, которые могут исчезнуть при следующей попытке."""
    if isinstance(error, _NON_RETRYABLE_ERRORS):
        return False

    status_code = _provider_status_code(error)
    if status_code is not None:
        return status_code in {408, 409, 425, 429} or status_code >= 500

    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    if isinstance(error, OSError):
        return True

    error_name = type(error).__name__.lower()
    return any(marker in error_name for marker in _RETRYABLE_ERROR_NAMES)


def _provider_call(operation: Callable[[], Any]) -> Any:
    """Выполнить один безопасный запрос к модели с ограниченными повторами.

    Повторяется только сам запрос к провайдеру. Локальные инструменты и их
    изменяющие данные побочные эффекты выполняются уже после успешного ответа,
    поэтому повтор запроса не запускает их второй раз.
    """
    wrapped = retry_with_backoff(
        max_attempts=config.MAX_RETRIES,
        should_retry=_is_retryable_provider_error,
    )(operation)
    return wrapped()


def strip_thinking(text: str) -> str:
    """Убрать внутренние рассуждения модели из ответа.

    Reasoning-модели (Qwen3.5 и подобные) любят выводить «Thinking Process», блоки
    <think>…</think> и пошаговый разбор. Пользователю нужен только готовый ответ.
    """
    import re as _re
    if not text:
        return text
    s = text

    # 1) Явные блоки рассуждений в тегах
    s = _re.sub(r"(?is)<(think|thinking|reasoning|scratchpad)>.*?</\1>", "", s)
    s = _re.sub(r"(?is)<(think|thinking|reasoning)>.*", "", s)  # незакрытый блок

    # 2) Заголовок «Thinking Process:» и всё до финального ответа
    m = _re.search(
        r"(?is)\b(thinking process|chain of thought|let me think|analysis)\b\s*:?",
        s,
    )
    if m:
        tail = s[m.end():]
        # ищем начало настоящего ответа после рассуждений
        fin = _re.search(
            r"(?is)\n\s*(итог|ответ|final answer|вывод|результат)\s*:?\s*\n",
            tail,
        )
        s = tail[fin.end():] if fin else ""

    # 2b) Внутренний разбор критика: оставляем только финальный ответ
    m2 = _re.search(
        r"(?is)\*{0,2}(итоговый(?:\s+улучшенный)?\s+ответ|финальный\s+ответ)\*{0,2}\s*:?\s*",
        s,
    )
    if m2:
        s = s[m2.end():].lstrip("*: \n")
    else:
        # если разбор есть, а метки итога нет — убираем сам разбор
        m3 = _re.search(r"(?is)\*{0,2}критика\s+ответа[^\n]*\n", s)
        if m3:
            s = s[m3.end():]

    # 2c) Хвост с «отчётными» блоками — в живом ответе он не нужен
    m4 = _re.search(
        r"(?im)^\s*\*{0,2}(риск|что добавить|приоритет|упущено|рекомендаци\w*)\*{0,2}\s*:",
        s,
    )
    if m4 and m4.start() > 40:      # если до него есть нормальный ответ
        s = s[:m4.start()].rstrip()

    # 3) Служебные строки пошагового разбора
    lines = [
        ln for ln in s.splitlines()
        if not _re.match(
            r"(?i)^\s*\d*\.?\s*\*{0,2}(constraint check|evaluate|formulate|analyze the"
            r"|check constraints|system prompt|iron rules|forbidden|required|fallback)\b",
            ln,
        )
    ]
    s = "\n".join(lines).strip()

    # Если после чистки пусто — вернём исходный текст (лучше что-то, чем ничего)
    return s or text.strip()


def query_agent(
    provider: str,
    model: str,
    role: str,
    task: str,
    web_search: bool = False,
    mode: Optional[str] = None,
) -> str:
    """
    Query an agent using specified provider and model.
    Includes automatic retry with exponential backoff.

    Args:
        provider: "anthropic", "openai", or "local"
        model: model name (e.g., "claude-sonnet-5", "gpt-4o")
        role: system prompt / agent role description
        task: user task with memory context
        web_search: enable web search (Anthropic only)
        mode: режим постоянного характера (personality.py) — PERSONAL,
            PLANNING, FINANCE, STRATEGY, ENGINEERING, SALES_CLIENT. None (по
            умолчанию) — слой характера НЕ добавляется: для служебных вызовов
            (разбор дневника, извлечение в граф знаний, сжатие истории и
            т.п.) личный тон не нужен и только мешал бы структурированному
            ответу. Единая точка входа для ВСЕХ вызывающих (agents.py,
            diary.py, knowledge_graph.py, первое_касание.py, ...) — слой
            характера подключается здесь один раз, а не в каждом месте
            отдельно (АУДИТ-КОДА-2026-08-21.md, Personality/Этап 5).

    Returns:
        Agent's text response

    Raises:
        Exception: if all retries fail
    """
    log_module.log_debug(f"Querying {provider}/{model} with web_search={web_search}")

    # Русский язык и короткие размышления.
    #
    # Раньше здесь был длинный запрет («не пиши Thinking, Analysis,
    # Constraint Check…»). Он давал обратный эффект: модель начинала
    # обдумывать сам запрет — по-английски, на тысячу токенов, — и до ответа
    # дело не доходило. Короткая положительная формулировка работает лучше.
    role = role.rstrip() + (
        "\n\nЯзык: думай и отвечай по-русски. "
        "Размышляй коротко — не больше двух-трёх предложений про себя, "
        "потом сразу пиши готовый ответ."
    )

    # Характер — самый нижний слой промпта, добавляется последним и только
    # по явному запросу вызывающего (см. Args: mode выше).
    if mode is not None:
        import personality
        role = personality.apply_layer(role, mode=mode)

    try:
        if provider == "anthropic":
            result = _query_anthropic(model, role, task, web_search)
        elif provider == "openai":
            result = _query_openai(model, role, task, web_search)
        elif provider == "local":
            result = _query_local(model, role, task, web_search)
        else:
            raise ValueError(f"Unknown provider: {provider}")
        return strip_thinking(result)

    except Exception as e:
        log_module.log_error(f"Query failed ({provider}/{model}): {type(e).__name__}: {e}")
        raise


def _query_anthropic(model: str, role: str, task: str, web_search: bool = False) -> str:
    """Query Claude via Anthropic API."""
    kwargs = {
        "model": model,
        "max_tokens": 1500,
        "system": role,
        "messages": [{"role": "user", "content": task}]
    }
    
    if web_search:
        kwargs["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
    
    try:
        response = _provider_call(
            lambda: get_anthropic_client().messages.create(**kwargs)
        )
        
        # Extract text from response (may have multiple content blocks)
        text_parts = [
            block.text for block in response.content
            if hasattr(block, "type") and block.type == "text" and hasattr(block, "text")
        ]
        result = "".join(text_parts).strip()
        
        log_module.log_info(f"Anthropic response: {len(result)} chars")
        return result
    
    except Exception as e:
        log_module.log_error(f"Anthropic query failed: {e}")
        raise


# Как часто сообщать о ходе работы, секунд. Чаще — рябит в глазах,
# реже — кажется, что всё зависло.
ПАУЗА_ПРОГРЕССА = 3.0


class _Вызов:
    """Вызов инструмента, собранный из потока по кусочкам."""

    def __init__(self, id: str, name: str, arguments: str):
        self.id = id or ""
        self.function = type("f", (), {"name": name, "arguments": arguments})()


def _сообщить_о_ходе(секунд: int, размышлений: int, написано: int) -> None:
    """Показать, на каком именно уровне работы находимся сейчас."""
    try:
        import progress
    except Exception:
        return
    if написано:
        progress.emit(
            f"✍️ Пишу ответ — {написано} символов ({секунд} с)", phase="responding"
        )
    elif размышлений:
        progress.emit(
            f"💭 Думаю — {размышлений} символов размышлений ({секунд} с)",
            phase="analyzing",
        )
    else:
        progress.emit(f"⏳ Читаю запрос — {секунд} с", phase="working")


_THINKING_OFF_SUPPORTED = True


def local_tuning() -> Dict[str, Any]:
    """Настройки запроса для локальной модели: потолок длины и отключённые
    размышления.

    Reasoning-модели (Qwen3.5 и подобные) по умолчанию «думают вслух». Через
    LM Studio эти токены генерируются полностью — то есть оплачиваются
    временем ожидания, — а затем вырезаются strip_thinking. На практике Критик
    так потратил 4 минуты 39 секунд, чтобы выдать 106 символов.

    Через API это выключается chat_template_kwargs.enable_thinking=false —
    ровно тот же ключ, что embedded_model передаёт в apply_chat_template.
    Если сервер такого поля не понимает, флаг гасится один раз на весь
    процесс (см. disable_thinking_switch) и дальше работаем без него.
    """
    tuning: Dict[str, Any] = {"max_tokens": config.LOCAL_MAX_TOKENS}
    if config.LOCAL_DISABLE_THINKING and _THINKING_OFF_SUPPORTED:
        tuning["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
    return tuning


def disable_thinking_switch(reason: str) -> None:
    """Сервер не понял enable_thinking — больше не пытаемся его слать."""
    global _THINKING_OFF_SUPPORTED
    if _THINKING_OFF_SUPPORTED:
        _THINKING_OFF_SUPPORTED = False
        log_module.log_warning(
            f"Сервер не принял отключение размышлений ({reason}); "
            "продолжаю без него"
        )


def _stream_chat(
    client: Any,
    model: str,
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
    tuning: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[Any], Optional[Exception]]:
    """Запрос к модели с потоковой выдачей.

    Зачем поток. Во-первых, видно, что работа идёт: «читаю запрос» →
    «думаю» → «пишу ответ». Во-вторых, написанное сохраняется по мере
    поступления. Если связь оборвётся на середине — у нас останется всё,
    что модель успела сказать, а не пустота.

    Возвращает: (текст, вызовы инструментов, сбой если был).
    Сбой не выбрасывается наверх: решение о том, хватает ли собранного,
    принимает вызывающий код.
    """
    kwargs: Dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    if tools:
        kwargs["tools"] = tools
    if tuning:
        kwargs.update(tuning)

    части: List[str] = []
    размышлений = 0
    заготовки: Dict[int, Dict[str, str]] = {}
    сбой: Optional[Exception] = None
    начало = time.time()
    последний_сигнал = 0.0

    try:
        поток = _provider_call(lambda: client.chat.completions.create(**kwargs))
        for кадр in поток:
            выбор = (getattr(кадр, "choices", None) or [None])[0]
            delta = getattr(выбор, "delta", None) if выбор is not None else None
            if delta is None:
                continue

            думы = (getattr(delta, "reasoning_content", None)
                    or getattr(delta, "reasoning", None))
            if думы:
                размышлений += len(str(думы))

            кусок = getattr(delta, "content", None)
            if кусок:
                части.append(str(кусок))

            for вызов in (getattr(delta, "tool_calls", None) or []):
                место = заготовки.setdefault(
                    int(getattr(вызов, "index", 0) or 0),
                    {"id": "", "name": "", "arguments": ""},
                )
                if getattr(вызов, "id", None):
                    место["id"] = str(вызов.id)
                функция = getattr(вызов, "function", None)
                if функция is not None:
                    if getattr(функция, "name", None):
                        место["name"] = str(функция.name)
                    if getattr(функция, "arguments", None):
                        место["arguments"] += str(функция.arguments)

            сейчас = time.time()
            if сейчас - последний_сигнал >= ПАУЗА_ПРОГРЕССА:
                последний_сигнал = сейчас
                _сообщить_о_ходе(
                    int(сейчас - начало), размышлений, sum(len(ч) for ч in части)
                )
    except Exception as exc:
        сбой = exc
        log_module.log_warning(
            f"Поток прервался: {type(exc).__name__}: {exc}. "
            f"Успели собрать {sum(len(ч) for ч in части)} символов."
        )

    вызовы = [
        _Вызов(з["id"] or f"call_{i}", з["name"], з["arguments"])
        for i, з in sorted(заготовки.items())
        if з["name"]
    ]
    return "".join(части).strip(), вызовы, сбой


def _answer_text(message: Any) -> str:
    """Текст ответа для человека.

    У «думающих» моделей (Qwen3.5 и подобные) ответ иногда приходит пустым:
    весь лимит токенов уходит в служебный канал размышлений. Пустую строку
    показывать пользователю нельзя — это выглядит как молчание.
    """
    return (getattr(message, "content", None) or "").strip()


ОТВЕТ_НЕ_НАПИСАН = (
    "Модель задумалась и не написала ответ — весь лимит ушёл на размышления. "
    "Спроси короче или разбей вопрос на части."
)


def _retry_for_answer(
    client: Any,
    model: str,
    messages: List[Dict[str, Any]],
    tuning: Optional[Dict[str, Any]] = None,
) -> str:
    """Повторить запрос, когда модель ничего не написала.

    Одна попытка с прямой просьбой: только ответ, без размышлений. Если и она
    пустая — честно об этом говорим, а не отдаём в чат пустоту.
    """
    log_module.log_warning("Пустой ответ модели — повторяю запрос без размышлений")
    try:
        import progress
        progress.emit("💭 Модель ушла в размышления — прошу сразу ответ")
    except Exception:
        pass

    follow = list(messages) + [{
        "role": "user",
        "content": (
            "Ты не написал ответ — весь текст ушёл в размышления. "
            "Напиши ТОЛЬКО готовый ответ по-русски, коротко и по делу. "
            "Без плана, без разбора, без размышлений."
        ),
    }]
    try:
        response = _provider_call(
            lambda: client.chat.completions.create(
                model=model, messages=follow, **(tuning or {})
            )
        )
        text = _answer_text(response.choices[0].message)
    except Exception as exc:
        log_module.log_error(f"Повтор после пустого ответа не удался: {exc}")
        text = ""
    return text or ОТВЕТ_НЕ_НАПИСАН


def _chat_with_tools(
    client: Any,
    model: str,
    role: str,
    task: str,
    tuning: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Агентный цикл с инструментами (OpenAI-совместимый API: GPT и LM Studio).
    Модель сама решает, вызывать ли web_search / fetch_page / browser_page /
    crm_clients; результаты возвращаются ей, пока она не даст финальный ответ.
    """
    import web_tools
    import web_policy
    import json as _json

    # SEC-04: новая цепочка вызовов — сбросить «видели недоверенный
    # контент» с прошлого, не связанного с этим, сообщения пользователя.
    web_policy.begin_tool_sequence()

    messages = [
        {"role": "system", "content": role},
        {"role": "user", "content": task},
    ]

    for round_num in range(config.MAX_TOOL_ROUNDS):
        текст, tool_calls, сбой = _stream_chat(
            client, model, messages,
            tools=web_tools.all_tool_definitions(), tuning=tuning
        )

        if сбой is not None and not текст and not tool_calls:
            # Связь оборвалась, и спасать нечего — пусть решает вызывающий
            raise сбой

        if not tool_calls:
            result = текст
            if сбой is not None and result:
                # Оборвались на середине, но написанное сохранили
                result += (
                    "\n\n_(Связь с моделью прервалась — это всё, "
                    "что она успела написать.)_"
                )
            if not result:
                result = _retry_for_answer(client, model, messages, tuning)
            log_module.log_info(
                f"Tools chat done: {len(result)} chars, rounds={round_num}"
            )
            return result

        # Добавляем ответ модели с вызовами инструментов
        messages.append({
            "role": "assistant",
            "content": текст,
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in tool_calls
            ],
        })

        # Выполняем каждый инструмент и возвращаем результат модели
        for tc in tool_calls:
            try:
                args = _json.loads(tc.function.arguments or "{}")
            except _json.JSONDecodeError:
                args = {}
            try:
                import progress
                progress.emit_tool(tc.function.name, args)
            except Exception:
                pass
            output = web_tools.run_agent_tool(tc.function.name, args)
            try:
                import progress
                progress.emit(f"   ↳ получено {len(output)} символов")
            except Exception:
                pass
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": output,
            })

    # Лимит раундов исчерпан — просим финальный ответ без инструментов
    messages.append({
        "role": "user",
        "content": "Заверши: дай финальный ответ на основе собранной информации.",
    })
    текст, _, сбой = _stream_chat(client, model, messages, tuning=tuning)
    if текст:
        if сбой is not None:
            текст += ("\n\n_(Связь с моделью прервалась — это всё, "
                      "что она успела написать.)_")
        return текст
    if сбой is not None:
        raise сбой
    return _retry_for_answer(client, model, messages)


def _parse_embedded_tool_reply(text: str) -> Tuple[List[Dict[str, Any]], str]:
    """Разобрать текстовый протокол инструментов встроенной MLX-модели.

    Встроенный mlx-lm не поддерживает OpenAI ``tool_calls`` напрямую, поэтому
    модель отвечает компактным JSON:
      {"tool_calls": [{"name": "crm_clients", "arguments": {}}]}
    или
      {"final": "готовый ответ"}

    Возвращает (вызовы, финальный_ответ). Обычный текст считается финальным
    ответом — это сохраняет совместимость с моделями, которые проигнорировали
    JSON-протокол.
    """
    import json as _json

    raw = (text or "").strip()
    if not raw:
        return [], ""

    # Частый ответ локальных моделей — JSON внутри markdown-кода.
    if raw.startswith("```") and raw.endswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 3:
            raw = "\n".join(lines[1:-1]).strip()

    payload = None
    try:
        payload = _json.loads(raw)
    except (_json.JSONDecodeError, TypeError):
        # Модель иногда добавляет короткую фразу перед JSON. Ищем первый
        # корректный объект, не пытаясь жадным regexp захватить вложенные скобки.
        decoder = _json.JSONDecoder()
        for pos, char in enumerate(raw):
            if char != "{":
                continue
            try:
                payload, _ = decoder.raw_decode(raw[pos:])
                break
            except _json.JSONDecodeError:
                continue

    if not isinstance(payload, dict):
        return [], (text or "").strip()

    final = payload.get("final")
    if isinstance(final, str) and final.strip():
        return [], final.strip()

    calls = payload.get("tool_calls", [])
    if isinstance(calls, dict):
        calls = [calls]
    if not calls and isinstance(payload.get("name"), str):
        calls = [payload]

    clean_calls: List[Dict[str, Any]] = []
    if isinstance(calls, list):
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("name"), str):
                continue
            arguments = call.get("arguments", {})
            if not isinstance(arguments, dict):
                arguments = {}
            clean_calls.append({
                "name": call["name"].strip(),
                "arguments": arguments,
            })
    return clean_calls, ""


def _embedded_chat_with_tools(role: str, task: str) -> str:
    """Агентный цикл инструментов для встроенной MLX-модели.

    mlx-lm умеет обычный чат, но не нативный OpenAI tool-calling. Этот адаптер
    даёт модели строгий JSON-протокол, исполняет выбранные инструменты и
    возвращает результаты в следующий раунд.
    """
    import json as _json
    import embedded_model
    import web_tools
    import web_policy

    # SEC-04: новая цепочка вызовов — сбросить «видели недоверенный
    # контент» с прошлого, не связанного с этим, сообщения пользователя.
    web_policy.begin_tool_sequence()

    tool_specs = []
    for item in web_tools.all_tool_definitions():
        function = item.get("function", {})
        tool_specs.append({
            "name": function.get("name", ""),
            "description": function.get("description", ""),
            "parameters": function.get("parameters", {}),
        })

    protocol = (
        "\n\nИНСТРУМЕНТЫ ДОСТУПНЫ ЧЕРЕЗ JSON-ПРОТОКОЛ.\n"
        "Если для ответа нужны факты из CRM, базы ЖК, памяти, задач, финансов "
        "или интернета, ответь ТОЛЬКО JSON без markdown:\n"
        '{"tool_calls":[{"name":"имя","arguments":{}}]}\n'
        "Можно вызвать несколько инструментов за один раунд. После этого ты "
        "получишь их реальные результаты. Когда данных достаточно, ответь:\n"
        '{"final":"готовый ответ пользователю"}\n'
        "Для обычного разговора инструменты не нужны — сразу верни final. "
        "Изменяющие данные инструменты (client_update, task_add, task_done, "
        "finance_add, shopping_add, kg_add, calendar_create) вызывай только по "
        "явной просьбе пользователя или прямому требованию применённого навыка. "
        "Они лишь создают ожидающее подтверждения действие: не говори, что запись "
        "уже выполнена, пока пользователь её не подтвердил.\n"
        "Список инструментов:\n"
        + _json.dumps(tool_specs, ensure_ascii=False, separators=(",", ":"))
    )
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": role + protocol},
        {"role": "user", "content": task},
    ]
    mutating_tool_started = False

    for round_num in range(config.MAX_TOOL_ROUNDS):
        try:
            raw = _provider_call(
                lambda: embedded_model.chat(
                    messages,
                    max_tokens=config.LOCAL_MAX_TOKENS,
                )
            )
        except Exception as exc:
            if mutating_tool_started:
                raise _UnsafeToReplayError(
                    "Модель перестала отвечать после изменяющего данные инструмента; "
                    "полный цикл не повторён, чтобы не продублировать действие"
                ) from exc
            raise
        calls, final = _parse_embedded_tool_reply(raw)
        if final:
            log_module.log_info(
                f"Embedded tools chat done: {len(final)} chars, rounds={round_num}"
            )
            return final
        if not calls:
            # Совместимость: если модель вернула обычный ответ, показываем его.
            return (raw or "").strip()

        messages.append({"role": "assistant", "content": raw})
        results = []
        for call in calls:
            name, arguments = call["name"], call["arguments"]
            if web_tools.tool_requires_confirmation(name):
                # С этого момента повторять весь запрос с нуля небезопасно:
                # инструмент мог успеть записать данные до исключения.
                mutating_tool_started = True
            try:
                import progress
                progress.emit_tool(name, arguments)
            except Exception:
                pass
            try:
                output = web_tools.run_agent_tool(name, arguments)
            except Exception as exc:
                if mutating_tool_started:
                    raise _UnsafeToReplayError(
                        f"Инструмент {name} мог изменить данные; действие не повторено"
                    ) from exc
                raise
            results.append({"name": name, "result": output})
            try:
                import progress
                progress.emit(f"   ↳ получено {len(output)} символов")
            except Exception:
                pass

        messages.append({
            "role": "user",
            "content": (
                "Реальные результаты инструментов:\n"
                + _json.dumps(results, ensure_ascii=False)
                + "\nЕсли данных достаточно — верни JSON с final. "
                  "Если нет — вызови следующий инструмент."
            ),
        })

    messages.append({
        "role": "user",
        "content": (
            "Лимит инструментов исчерпан. Ничего больше не вызывай. "
            "Верни JSON вида {\"final\":\"ответ\"} только на основе полученных данных."
        ),
    })
    try:
        raw = _provider_call(
            lambda: embedded_model.chat(
                messages,
                max_tokens=config.LOCAL_MAX_TOKENS,
            )
        )
    except Exception as exc:
        if mutating_tool_started:
            raise _UnsafeToReplayError(
                "Финальный ответ модели не получен после изменения данных; "
                "полный цикл не повторён"
            ) from exc
        raise
    _calls, final = _parse_embedded_tool_reply(raw)
    return final or (raw or "").strip()


def _query_openai(model: str, role: str, task: str, web_search: bool = False) -> str:
    """Query GPT via OpenAI API."""
    try:
        if web_search:
            result = _chat_with_tools(get_openai_client(), model, role, task)
        else:
            response = _provider_call(
                lambda: get_openai_client().chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": role},
                        {"role": "user", "content": task}
                    ],
                )
            )
            result = response.choices[0].message.content
        log_module.log_info(f"OpenAI response: {len(result)} chars")
        return result

    except Exception as e:
        log_module.log_error(f"OpenAI query failed: {e}")
        raise


def _query_local(model: str, role: str, task: str, web_search: bool = False) -> str:
    """Локальная модель: сначала встроенный движок (MLX), затем LM Studio."""
    # 1) Встроенный движок — работает без LM Studio
    try:
        import embedded_model
    except Exception:
        embedded_model = None

    embedded_available = False
    if embedded_model is not None:
        try:
            embedded_available = (
                embedded_model.ENABLED and embedded_model.available()
            )
        except Exception:
            embedded_available = False

    if embedded_available:
        try:
            result = (
                _embedded_chat_with_tools(role, task)
                if web_search
                else _provider_call(
                    lambda: embedded_model.query(role, task)
                )
            )
            if result:
                log_module.log_info(f"Embedded model response: {len(result)} chars")
                return result
        except _UnsafeToReplayError as exc:
            log_module.log_error(str(exc))
            raise
        except Exception as e:
            log_module.log_warning(
                f"Встроенная модель не ответила ({e}); перехожу на LM Studio"
            )

    # 2) Запасной вариант — LM Studio
    def _run_lm_studio() -> str:
        resolved = resolve_local_model(model)
        tuning = local_tuning()
        if web_search:
            # Локальная модель в LM Studio поддерживает вызов инструментов
            out = _chat_with_tools(
                get_local_client(), resolved, role, task, tuning=tuning
            )
        else:
            # Потолок длины здесь раньше не ставился вообще: модель могла
            # генерировать сколько угодно. Именно так Критик уходил в
            # многоминутные размышления ради пары строк ответа.
            response = _provider_call(
                lambda: get_local_client().chat.completions.create(
                    model=resolved,
                    messages=[
                        {"role": "system", "content": role},
                        {"role": "user", "content": task}
                    ],
                    **tuning,
                )
            )
            out = response.choices[0].message.content
        log_module.log_info(
            f"Local model response: {len(out)} chars ({resolved})"
        )
        return out

    try:
        return _run_lm_studio()
    except Exception as e:
        # Старые сборки LM Studio могут не знать chat_template_kwargs.
        # Гасим отключение размышлений и пробуем ещё раз — один раз за процесс.
        if _THINKING_OFF_SUPPORTED and config.LOCAL_DISABLE_THINKING:
            disable_thinking_switch(str(e)[:120])
            try:
                return _run_lm_studio()
            except Exception as e2:
                log_module.log_error(f"Local model query failed: {e2}")
                raise
        log_module.log_error(f"Local model query failed: {e}")
        raise
