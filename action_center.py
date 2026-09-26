# -*- coding: utf-8 -*-
"""
Одноразовые подтверждения потенциально важных действий.

Центр намеренно хранит всё только в памяти текущего процесса. Полезная
нагрузка и функции-исполнители никогда не попадают в публичные снимки и не
записываются на диск. После подтверждения, отмены, ошибки или истечения срока
действие становится терминальным и повторно выполнено быть не может.
"""

from __future__ import annotations

import copy
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any


ActionHandler = Callable[[dict[str, Any]], Any]

DEFAULT_TTL_SECONDS = 5 * 60
MAX_TTL_SECONDS = 24 * 60 * 60
DEFAULT_HISTORY_LIMIT = 100

_KIND_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,80}$")
_TERMINAL_STATUSES = frozenset({"confirmed", "cancelled", "expired", "failed"})


class ActionCenterError(RuntimeError):
    """Базовая ошибка центра подтверждений."""


class ActionNotFound(ActionCenterError):
    """Действие с таким идентификатором отсутствует."""


class ActionConflict(ActionCenterError):
    """Действие уже обрабатывается или завершено."""


class ActionExpired(ActionConflict):
    """Срок подтверждения действия истёк."""


class ActionHandlerNotRegistered(ActionCenterError):
    """Для типа действия нет безопасного исполнителя."""


class ActionExecutionError(ActionCenterError):
    """Исполнитель завершился ошибкой; исходное исключение доступно через cause."""


class ActionCenter:
    """
    Потокобезопасный реестр подтверждений.

    Обработчик фиксируется в момент создания действия. Это важно: последующая
    замена обработчика для того же ``kind`` не может изменить смысл уже
    показанного пользователю подтверждения.
    """

    def __init__(
        self,
        *,
        default_ttl_seconds: float = DEFAULT_TTL_SECONDS,
        history_limit: int = DEFAULT_HISTORY_LIMIT,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if default_ttl_seconds <= 0 or default_ttl_seconds > MAX_TTL_SECONDS:
            raise ValueError("default_ttl_seconds должен быть от 0 до 86400")
        if history_limit < 1:
            raise ValueError("history_limit должен быть положительным")

        self._default_ttl = float(default_ttl_seconds)
        self._clock = clock
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=history_limit)
        self._handlers: dict[str, ActionHandler] = {}

    def register_handler(
        self,
        kind: str,
        handler: ActionHandler,
        *,
        replace: bool = False,
    ) -> None:
        """Зарегистрировать локальный обработчик для будущих действий."""
        normalized_kind = self._validate_kind(kind)
        if not callable(handler):
            raise TypeError("handler должен быть вызываемым")
        with self._lock:
            if normalized_kind in self._handlers and not replace:
                raise ActionConflict(
                    f"Обработчик для {normalized_kind!r} уже зарегистрирован"
                )
            self._handlers[normalized_kind] = handler

    def unregister_handler(self, kind: str) -> bool:
        """
        Удалить обработчик для будущих действий.

        Уже созданные действия сохраняют зафиксированный обработчик.
        """
        normalized_kind = self._validate_kind(kind)
        with self._lock:
            return self._handlers.pop(normalized_kind, None) is not None

    def create(
        self,
        *,
        title: str,
        description: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
        ttl_seconds: float | None = None,
        handler: ActionHandler | None = None,
    ) -> dict[str, Any]:
        """
        Создать действие, которое можно исполнить только после подтверждения.

        ``payload`` и ``handler`` остаются приватными. Если обработчик передан
        напрямую, он относится только к этому действию; иначе используется
        зарегистрированный обработчик соответствующего ``kind``.
        """
        clean_title = self._validate_text("title", title, max_length=160)
        clean_description = self._validate_text(
            "description", description, max_length=1200
        )
        normalized_kind = self._validate_kind(kind)
        ttl = self._default_ttl if ttl_seconds is None else float(ttl_seconds)
        if ttl <= 0 or ttl > MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds должен быть от 0 до 86400")
        if handler is not None and not callable(handler):
            raise TypeError("handler должен быть вызываемым")
        if payload is not None and not isinstance(payload, Mapping):
            raise TypeError("payload должен быть словарём")

        with self._lock:
            self._expire_locked()
            selected_handler = handler or self._handlers.get(normalized_kind)
            if selected_handler is None:
                raise ActionHandlerNotRegistered(
                    f"Для действия {normalized_kind!r} не зарегистрирован обработчик"
                )

            now = self._clock()
            action_id = secrets.token_urlsafe(18)
            record = {
                "id": action_id,
                "title": clean_title,
                "description": clean_description,
                "kind": normalized_kind,
                "status": "pending",
                "created_at": now,
                "updated_at": now,
                "expires_at": now + ttl,
                "payload": copy.deepcopy(dict(payload or {})),
                "handler": selected_handler,
                "error_code": None,
            }
            self._pending[action_id] = record
            return self._public(record)

    def list_pending(self) -> list[dict[str, Any]]:
        """Вернуть ожидающие и уже зарезервированные на исполнение действия."""
        with self._lock:
            self._expire_locked()
            records = sorted(
                self._pending.values(),
                key=lambda item: item["created_at"],
                reverse=True,
            )
            return [self._public(record) for record in records]

    def history(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Вернуть завершённые действия, сначала самые свежие."""
        if limit is not None and limit < 0:
            raise ValueError("limit не может быть отрицательным")
        with self._lock:
            self._expire_locked()
            records = list(reversed(self._history))
            if limit is not None:
                records = records[:limit]
            return [self._public(record) for record in records]

    def list_all(self, *, include_history: bool = True) -> dict[str, list[dict[str, Any]]]:
        """Снимок для API: отдельно активные действия и история."""
        with self._lock:
            self._expire_locked()
            pending = sorted(
                self._pending.values(),
                key=lambda item: item["created_at"],
                reverse=True,
            )
            history = list(reversed(self._history)) if include_history else []
            return {
                "pending": [self._public(record) for record in pending],
                "history": [self._public(record) for record in history],
            }

    def get(self, action_id: str) -> dict[str, Any]:
        """Найти действие среди активных и недавней истории."""
        with self._lock:
            self._expire_locked()
            record = self._find_locked(action_id)
            return self._public(record)

    def confirm(self, action_id: str) -> dict[str, Any]:
        """
        Подтвердить и ровно один раз запустить зафиксированный обработчик.

        Резервирование выполняется под локом, сам пользовательский обработчик —
        вне лока. Поэтому медленное действие не блокирует просмотр центра, а
        два параллельных подтверждения не запускают его повторно.
        """
        with self._lock:
            self._expire_locked()
            record = self._find_locked(action_id)
            if record["status"] == "expired":
                raise ActionExpired(f"Срок действия {action_id!r} истёк")
            if record["status"] != "pending":
                raise ActionConflict(
                    f"Действие {action_id!r} уже имеет статус {record['status']!r}"
                )

            record["status"] = "executing"
            record["updated_at"] = self._clock()
            handler = record["handler"]
            payload = copy.deepcopy(record["payload"])

        try:
            handler(payload)
        except Exception as exc:
            with self._lock:
                record["status"] = "failed"
                record["updated_at"] = self._clock()
                record["error_code"] = "execution_failed"
                self._archive_locked(record)
            raise ActionExecutionError(
                f"Не удалось выполнить подтверждённое действие {action_id!r}"
            ) from exc

        with self._lock:
            record["status"] = "confirmed"
            record["updated_at"] = self._clock()
            self._archive_locked(record)
            return self._public(record)

    def cancel(self, action_id: str) -> dict[str, Any]:
        """Отменить ожидающее действие без вызова обработчика."""
        with self._lock:
            self._expire_locked()
            record = self._find_locked(action_id)
            if record["status"] == "expired":
                raise ActionExpired(f"Срок действия {action_id!r} истёк")
            if record["status"] != "pending":
                raise ActionConflict(
                    f"Действие {action_id!r} уже имеет статус {record['status']!r}"
                )
            record["status"] = "cancelled"
            record["updated_at"] = self._clock()
            self._archive_locked(record)
            return self._public(record)

    def expire(self) -> int:
        """Немедленно перенести просроченные действия в историю."""
        with self._lock:
            return self._expire_locked()

    def clear(self, *, clear_handlers: bool = False) -> None:
        """Очистить память центра; предназначено для тестов и остановки сервера."""
        with self._lock:
            self._pending.clear()
            self._history.clear()
            if clear_handlers:
                self._handlers.clear()

    @staticmethod
    def _validate_text(name: str, value: str, *, max_length: int) -> str:
        if not isinstance(value, str):
            raise TypeError(f"{name} должен быть строкой")
        clean = value.strip()
        if not clean:
            raise ValueError(f"{name} не может быть пустым")
        if len(clean) > max_length:
            raise ValueError(f"{name} длиннее {max_length} символов")
        return clean

    @staticmethod
    def _validate_kind(kind: str) -> str:
        if not isinstance(kind, str):
            raise TypeError("kind должен быть строкой")
        normalized = kind.strip()
        if not _KIND_RE.fullmatch(normalized):
            raise ValueError(
                "kind должен содержать только буквы, цифры и символы . _ : -"
            )
        return normalized

    def _find_locked(self, action_id: str) -> dict[str, Any]:
        if not isinstance(action_id, str) or not action_id:
            raise ActionNotFound("Пустой идентификатор действия")
        record = self._pending.get(action_id)
        if record is not None:
            return record
        for historical in self._history:
            if historical["id"] == action_id:
                return historical
        raise ActionNotFound(f"Действие {action_id!r} не найдено")

    def _expire_locked(self) -> int:
        now = self._clock()
        expired = [
            record
            for record in self._pending.values()
            if record["status"] == "pending" and record["expires_at"] <= now
        ]
        for record in expired:
            record["status"] = "expired"
            record["updated_at"] = now
            self._archive_locked(record)
        return len(expired)

    def _archive_locked(self, record: dict[str, Any]) -> None:
        self._pending.pop(record["id"], None)
        self._history.append(record)

    @staticmethod
    def _iso(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(
            timespec="seconds"
        ).replace("+00:00", "Z")

    def _public(self, record: dict[str, Any]) -> dict[str, Any]:
        status = record["status"]
        return {
            "id": record["id"],
            "title": record["title"],
            "description": record["description"],
            "kind": record["kind"],
            "status": status,
            "created_at": self._iso(record["created_at"]),
            "updated_at": self._iso(record["updated_at"]),
            "expires_at": self._iso(record["expires_at"]),
            "can_confirm": status == "pending",
            "terminal": status in _TERMINAL_STATUSES,
            "error_code": record["error_code"],
        }


_center = ActionCenter()


def register_handler(
    kind: str,
    handler: ActionHandler,
    *,
    replace: bool = False,
) -> None:
    """Зарегистрировать обработчик в общем центре приложения."""
    _center.register_handler(kind, handler, replace=replace)


def unregister_handler(kind: str) -> bool:
    """Удалить обработчик из общего центра приложения."""
    return _center.unregister_handler(kind)


def create_action(
    *,
    title: str,
    description: str,
    kind: str,
    payload: Mapping[str, Any] | None = None,
    ttl_seconds: float | None = None,
    handler: ActionHandler | None = None,
) -> dict[str, Any]:
    """Создать ожидающее подтверждения действие в общем центре."""
    return _center.create(
        title=title,
        description=description,
        kind=kind,
        payload=payload,
        ttl_seconds=ttl_seconds,
        handler=handler,
    )


def list_actions(*, include_history: bool = True) -> dict[str, list[dict[str, Any]]]:
    """Получить публичный снимок общего центра."""
    return _center.list_all(include_history=include_history)


def get_action(action_id: str) -> dict[str, Any]:
    """Получить одно действие из общего центра."""
    return _center.get(action_id)


def confirm_action(action_id: str) -> dict[str, Any]:
    """Подтвердить и однократно выполнить действие."""
    return _center.confirm(action_id)


def cancel_action(action_id: str) -> dict[str, Any]:
    """Отменить действие без выполнения."""
    return _center.cancel(action_id)


def expire_actions() -> int:
    """Перенести просроченные действия общего центра в историю."""
    return _center.expire()
