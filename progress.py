# -*- coding: utf-8 -*-
"""
Структурированный живой прогресс выполнения.

Каждый запуск хранится отдельно в памяти и получает ``run_id``. Контекстный
идентификатор не даёт событиям параллельных HTTP-потоков смешиваться. Старый
интерфейс ``start/emit/emit_tool/finish/snapshot`` сохранён: вызовы без
аргументов продолжают работать, а ``snapshot()`` по-прежнему содержит верхние
ключи ``running`` и ``events``.

Запрос отмены здесь только фиксируется. Он не изображает жёсткое прерывание
модели: исполнитель должен сам проверить ``is_cancel_requested()`` и завершить
работу через ``finish(cancelled=True)``.
"""

from collections import OrderedDict
from contextvars import ContextVar
from datetime import datetime, timezone
import threading
import time
import uuid
from typing import Any, Dict, Optional


_lock = threading.RLock()
_runs: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_latest_run_id: Optional[str] = None
_current_run_id: ContextVar[Optional[str]] = ContextVar(
    "jarvis_progress_run_id", default=None
)


class RunCancelled(RuntimeError):
    """Исполнитель остановлен в безопасной точке по просьбе владельца."""


def raise_if_cancelled() -> None:
    """Проверить запуск этого контекста, без отмены чужой фоновой задачи."""
    run_id = _current_run_id.get()
    if run_id and is_cancel_requested(run_id):
        raise RunCancelled("Запрос остановлен")

MAX_EVENTS_PER_RUN = 300
MAX_RECENT_RUNS = 25
TERMINAL_PHASES = {"completed", "error", "cancelled"}
PHASES = {
    "queued",
    "working",
    "searching",
    "analyzing",
    "responding",
    *TERMINAL_PHASES,
}

# Понятные подписи для инструментов (техническое имя → что это по-русски)
TOOL_LABELS = {
    "web_search": "🔎 Ищу в интернете",
    "fetch_page": "📄 Читаю страницу",
    "browser_page": "🌐 Открываю сайт в браузере",
    "crm_clients": "👤 Смотрю клиентов (CRM)",
    "client_update": "✍️ Обновляю клиента",
    "developers_info": "🏢 Смотрю базу застройщиков",
    "prices_info": "💰 Смотрю цены по ЖК",
    "speak": "🔊 Читаю вслух",
    "health_report": "🩺 Проверяю, всё ли настроено",
    "client_selection": "🏘 Собираю подборку клиенту",
    "selection_internal": "🏘 Подборка с комиссиями",
    "prices_refresh": "🔄 Обновляю цены из интернета",
    "kg_search": "🧠 Вспоминаю из памяти",
    "kg_add": "🧠 Запоминаю факт",
    "task_add": "📅 Добавляю задачу",
    "task_list": "📅 Смотрю план дня",
    "task_done": "✅ Отмечаю задачу",
    "finance_add": "💰 Записываю в бюджет",
    "finance_report": "💰 Считаю бюджет",
    "shopping_add": "🛒 Список покупок",
    "shopping_list": "🛒 Список покупок",
}

_SEARCH_TOOLS = {
    "web_search",
    "fetch_page",
    "browser_page",
    "crm_clients",
    "developers_info",
    "prices_info",
    "client_selection",
    "selection_internal",
    "kg_search",
    "task_list",
    "finance_report",
    "shopping_list",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _normalise_phase(phase: Optional[str], fallback: str = "working") -> str:
    value = str(phase or "").strip().lower()
    return value if value in PHASES else fallback


def _infer_phase(text: str, current: str) -> str:
    lowered = text.casefold()
    if any(mark in lowered for mark in ("🔎", "🌐", "📄", "ищу", "читаю страницу")):
        return "searching"
    if any(mark in lowered for mark in ("💭", "🧠", "проверяю", "анализ")):
        return "analyzing"
    if any(mark in lowered for mark in ("отвеч", "формирую ответ", "пишу ответ")):
        return "responding"
    if current in {"queued", "searching", "analyzing", "responding"}:
        return "working"
    return current if current in PHASES else "working"


def _resolve_run_id(run_id: Optional[str] = None) -> Optional[str]:
    """Найти запуск: явный id → контекст текущего потока → последний запуск."""
    if run_id:
        return str(run_id)
    contextual = _current_run_id.get()
    if contextual:
        return contextual
    return _latest_run_id


def _append_event_locked(
    run: Dict[str, Any],
    text: str,
    *,
    phase: str,
    kind: str = "status",
    data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    run["seq"] += 1
    now = _utc_now()
    event: Dict[str, Any] = {
        "seq": run["seq"],
        "t": time.strftime("%H:%M:%S"),
        "ts": now,
        "text": str(text),
        "phase": phase,
        "kind": str(kind or "status"),
    }
    if data:
        event["data"] = dict(data)
    run["events"].append(event)
    if len(run["events"]) > MAX_EVENTS_PER_RUN:
        del run["events"][: len(run["events"]) - MAX_EVENTS_PER_RUN]
    run["phase"] = phase
    run["updated_at"] = now
    return dict(event)


def _prune_locked() -> None:
    """Оставить ограниченную историю, никогда не удаляя активные запуски."""
    if len(_runs) <= MAX_RECENT_RUNS:
        return
    for candidate_id in list(_runs):
        if len(_runs) <= MAX_RECENT_RUNS:
            break
        if not _runs[candidate_id]["running"]:
            del _runs[candidate_id]


def _public_run_locked(run: Dict[str, Any], *, include_events: bool = True) -> Dict[str, Any]:
    public = {
        "run_id": run["run_id"],
        "task": run["task"],
        "mode": run["mode"],
        "phase": run["phase"],
        "running": run["running"],
        "cancel_requested": run["cancel_requested"],
        "started_at": run["started_at"],
        "updated_at": run["updated_at"],
        "finished_at": run["finished_at"],
        "error": run["error"],
        "event_count": len(run["events"]),
    }
    if include_events:
        public["events"] = [dict(event) for event in run["events"]]
    return public


def start(task: str = "", mode: str = "agent", run_id: Optional[str] = None) -> str:
    """
    Начать отдельный прогон и вернуть его ``run_id``.

    Параметры необязательны ради совместимости со старыми ``start()``.
    """
    global _latest_run_id

    new_run_id = str(run_id or uuid.uuid4().hex)
    now = _utc_now()
    run: Dict[str, Any] = {
        "run_id": new_run_id,
        "task": str(task or "")[:1000],
        "mode": str(mode or "agent")[:80],
        "phase": "queued",
        "running": True,
        "cancel_requested": False,
        "started_at": now,
        "updated_at": now,
        "finished_at": None,
        "error": None,
        "seq": 0,
        "events": [],
        # Какие инструменты вызывались за прогон. Нужно, чтобы измерять
        # качество работы: брал ли агент реальные данные или отвечал по памяти.
        "tools_used": [],
    }
    with _lock:
        # Явно переданный повторный id заменять нельзя: иначе старые ссылки на
        # историю внезапно начнут указывать на другой запуск.
        if new_run_id in _runs:
            raise ValueError(f"run_id уже существует: {new_run_id}")
        _runs[new_run_id] = run
        _latest_run_id = new_run_id
        _append_event_locked(
            run,
            "⚡ Оркестратор распределяет задачу",
            phase="queued",
            kind="lifecycle",
        )
        _prune_locked()
    _current_run_id.set(new_run_id)
    return new_run_id


def bind(run_id: str) -> str:
    """
    Привязать текущий поток/контекст к существующему запуску.

    Это нужно исполнителям, которые были созданы после ``start()`` в отдельном
    потоке. Возвращает id, чтобы удобно использовать его в обвязке worker-а.
    """
    resolved = str(run_id)
    with _lock:
        if resolved not in _runs:
            raise KeyError(f"Неизвестный run_id: {resolved}")
    _current_run_id.set(resolved)
    return resolved


def emit(
    text: str,
    phase: Optional[str] = None,
    *,
    run_id: Optional[str] = None,
    kind: str = "status",
    data: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Добавить структурированное событие прогресса."""
    resolved = _resolve_run_id(run_id)
    if not resolved:
        return None
    with _lock:
        run = _runs.get(resolved)
        if not run or run["phase"] in TERMINAL_PHASES:
            return None
        next_phase = (
            _normalise_phase(phase, fallback=run["phase"])
            if phase
            else _infer_phase(str(text), run["phase"])
        )
        return _append_event_locked(
            run,
            str(text),
            phase=next_phase,
            kind=kind,
            data=data,
        )


def emit_tool(
    name: str,
    arguments: dict,
    *,
    run_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Событие о вызове инструмента (в понятном виде и с типом ``tool``)."""
    label = TOOL_LABELS.get(name, f"🔧 {name}")
    arg = ""
    if isinstance(arguments, dict):
        val = (
            arguments.get("query")
            or arguments.get("url")
            or arguments.get("name")
            or ""
        )
        arg = str(val)[:60]
    phase = "searching" if name in _SEARCH_TOOLS else "working"

    # Запоминаем факт вызова — по нему потом считается доля ответов
    # с реальными данными (а не выдуманных по памяти).
    try:
        with _lock:
            run = _runs.get(_resolve_run_id(run_id) or "")
            if run is not None and name not in run.setdefault("tools_used", []):
                run["tools_used"].append(str(name)[:60])
    except Exception:
        pass

    return emit(
        f"{label}{': ' + arg if arg else ''}",
        phase=phase,
        run_id=run_id,
        kind="tool",
        data={"tool": str(name)},
    )


def set_phase(
    phase: str,
    text: Optional[str] = None,
    *,
    run_id: Optional[str] = None,
) -> bool:
    """Явно сменить фазу активного запуска."""
    resolved = _resolve_run_id(run_id)
    if not resolved:
        return False
    next_phase = _normalise_phase(phase)
    if next_phase in TERMINAL_PHASES:
        raise ValueError("Для конечной фазы используйте finish()")
    with _lock:
        run = _runs.get(resolved)
        if not run or not run["running"]:
            return False
        if text:
            _append_event_locked(
                run, text, phase=next_phase, kind="phase"
            )
        else:
            run["phase"] = next_phase
            run["updated_at"] = _utc_now()
        return True


def request_cancel(run_id: Optional[str] = None) -> bool:
    """
    Зафиксировать мягкий запрос остановки.

    ``running`` остаётся ``True`` до фактического ``finish(cancelled=True)``.
    """
    resolved = _resolve_run_id(run_id)
    if not resolved:
        return False
    with _lock:
        run = _runs.get(resolved)
        if not run or not run["running"]:
            return False
        if run["cancel_requested"]:
            return True
        run["cancel_requested"] = True
        _append_event_locked(
            run,
            "⏹ Запрошена остановка — завершаю безопасно",
            phase=run["phase"],
            kind="cancel_request",
        )
        return True


def is_cancel_requested(run_id: Optional[str] = None) -> bool:
    resolved = _resolve_run_id(run_id)
    if not resolved:
        return False
    with _lock:
        run = _runs.get(resolved)
        return bool(run and run["cancel_requested"])


def finish(
    error: Optional[Any] = None,
    *,
    cancelled: bool = False,
    run_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Завершить запуск успешно, с ошибкой или после подтверждённой отмены."""
    resolved = _resolve_run_id(run_id)
    if not resolved:
        return None
    with _lock:
        run = _runs.get(resolved)
        if not run:
            return None
        if run["phase"] in TERMINAL_PHASES:
            result = _public_run_locked(run)
            if _current_run_id.get() == resolved:
                _current_run_id.set(None)
            return result

        if cancelled:
            phase = "cancelled"
            message = "⏹ Остановлено"
        elif error is not None:
            phase = "error"
            message = "⚠ Выполнение завершилось с ошибкой"
            run["error"] = str(error)[:1000]
        else:
            phase = "completed"
            message = "🏁 Готово"

        _append_event_locked(run, message, phase=phase, kind="lifecycle")
        run["running"] = False
        run["finished_at"] = run["updated_at"]
        _prune_locked()
        result = _public_run_locked(run)
        if _current_run_id.get() == resolved:
            _current_run_id.set(None)
        return result


def snapshot(
    run_id: Optional[str] = None,
    *,
    include_history: bool = True,
) -> dict:
    """
    Вернуть снимок запуска.

    При отсутствии id берётся запуск текущего контекста, а для отдельного
    HTTP-запроса к ``/api/progress`` — самый новый. Ключи ``running`` и
    ``events`` сохранены на верхнем уровне для старого интерфейса.
    """
    resolved = _resolve_run_id(run_id)
    with _lock:
        run = _runs.get(resolved) if resolved else None
        if run:
            payload = _public_run_locked(run)
        else:
            payload = {
                "run_id": None,
                "task": "",
                "mode": "",
                "phase": "completed",
                "running": False,
                "cancel_requested": False,
                "started_at": None,
                "updated_at": None,
                "finished_at": None,
                "error": None,
                "event_count": 0,
                "events": [],
            }
        payload["фоновые"] = []      # заполняется ниже, вне блокировки
        if include_history:
            payload["recent_runs"] = [
                _public_run_locked(item, include_events=False)
                for item in reversed(_runs.values())
            ]
    # Отдельно от блокировки выше: фоновые задачи живут в своём реестре
    payload["фоновые"] = фоновые()
    return payload


def recent_runs(limit: int = 10) -> list:
    """Короткая история последних запусков без тяжёлого массива событий."""
    safe_limit = max(0, min(int(limit), MAX_RECENT_RUNS))
    with _lock:
        values = list(reversed(_runs.values()))[:safe_limit]
        return [_public_run_locked(item, include_events=False) for item in values]


def tools_used(run_id: Optional[str] = None) -> list:
    """Какие инструменты вызывались в прогоне (по умолчанию — в последнем).

    По этому списку измеряется, работал ли агент с реальными данными
    или отвечал по памяти.
    """
    with _lock:
        run = _runs.get(run_id or _latest_run_id or "")
        return list(run.get("tools_used", [])) if run else []


# ===== Фоновые процессы =====
#
# Всё выше описывает один разговор: спросил — Джарвис думает — ответил.
# Но часть работы идёт сама по себе: ночной сбор цен, резервная копия,
# импорт базы. Раньше этого не было видно совсем — окно молчало, и понять,
# занят Джарвис или завис, было нельзя.
#
# Поэтому фоновые задачи живут в отдельном реестре. Он не привязан к
# разговору: задача видна, даже когда чат пустой, и переживает перезагрузку
# страницы. Завершённые показываются ещё полминуты — иначе быстрая задача
# мигнула бы и пропала, и человек не понял бы, что вообще происходило.

_фон: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
ПОКАЗЫВАТЬ_ЗАВЕРШЁННЫЕ_СЕК = 30
МАКС_ФОНОВЫХ = 40


def фон_старт(имя: str, всего: int = 0, значок: str = "⚙️") -> str:
    """Заявить о начале фоновой работы. Возвращает id для последующих шагов.

    ``всего`` — сколько шагов предстоит, если это известно заранее.
    Тогда в интерфейсе рисуется полоса, а не просто «идёт работа».
    """
    ид = uuid.uuid4().hex
    with _lock:
        _фон[ид] = {
            "ид": ид,
            "имя": str(имя)[:120],
            "значок": str(значок)[:8],
            "шаг": "",
            "сделано": 0,
            "всего": max(0, int(всего or 0)),
            "идёт": True,
            "ошибка": None,
            "начато": time.time(),
            "изменено": time.time(),
            "завершено": None,
        }
        # Держим список коротким: старые завершённые больше не нужны
        while len(_фон) > МАКС_ФОНОВЫХ:
            for старый in list(_фон):
                if not _фон[старый]["идёт"]:
                    del _фон[старый]
                    break
            else:
                break
    return ид


def фон_шаг(ид: str, текст: str = "", сделано: Optional[int] = None,
            всего: Optional[int] = None) -> None:
    """Отметить продвижение. Вызывать не жалея — это дёшево."""
    with _lock:
        задача = _фон.get(ид)
        if not задача or not задача["идёт"]:
            return
        if текст:
            задача["шаг"] = str(текст)[:200]
        if сделано is not None:
            задача["сделано"] = max(0, int(сделано))
        if всего is not None:
            задача["всего"] = max(0, int(всего))
        задача["изменено"] = time.time()


def фон_готово(ид: str, итог: str = "", ошибка: Optional[Any] = None) -> None:
    with _lock:
        задача = _фон.get(ид)
        if not задача:
            return
        задача["идёт"] = False
        задача["завершено"] = time.time()
        задача["изменено"] = задача["завершено"]
        задача["ошибка"] = str(ошибка)[:300] if ошибка is not None else None
        задача["шаг"] = str(итог)[:200] if итог else (
            "не получилось" if ошибка is not None else "готово")


class фоновая_задача:
    """Обёртка, которая сама закрывает задачу — даже если внутри упало.

    Без неё любое исключение оставило бы в интерфейсе вечно крутящуюся
    строку «идёт работа», которая никогда не закончится.

        with progress.фоновая_задача("Сбор цен", всего=75) as з:
            for i, жк in enumerate(список, 1):
                з.шаг(f"{жк}", сделано=i)
    """

    def __init__(self, имя: str, всего: int = 0, значок: str = "⚙️"):
        self.имя, self._всего, self._значок = имя, всего, значок
        self.ид = ""

    def __enter__(self) -> "фоновая_задача":
        self.ид = фон_старт(self.имя, self._всего, self._значок)
        return self

    def шаг(self, текст: str = "", сделано: Optional[int] = None,
            всего: Optional[int] = None) -> None:
        фон_шаг(self.ид, текст, сделано, всего)

    def __exit__(self, тип, значение, след) -> bool:
        фон_готово(self.ид, ошибка=значение if значение is not None else None)
        return False        # исключение не проглатываем


def фоновые() -> list:
    """Что происходит прямо сейчас — для интерфейса.

    Отдаём и недавно завершённые: человеку нужно успеть увидеть, чем всё
    кончилось, а не только что «что-то было».
    """
    сейчас = time.time()
    итог = []
    with _lock:
        for задача in reversed(_фон.values()):
            if not задача["идёт"]:
                if сейчас - (задача["завершено"] or 0) > ПОКАЗЫВАТЬ_ЗАВЕРШЁННЫЕ_СЕК:
                    continue
            копия = dict(задача)
            копия["секунд"] = int(сейчас - задача["начато"])
            копия["процент"] = (
                min(100, int(100 * задача["сделано"] / задача["всего"]))
                if задача["всего"] else None
            )
            итог.append(копия)
    return итог


def _reset_for_tests() -> None:
    """Очистить память прогресса. Только для изолированных unit-тестов."""
    global _latest_run_id
    with _lock:
        _runs.clear()
        _фон.clear()
        _latest_run_id = None
    _current_run_id.set(None)
