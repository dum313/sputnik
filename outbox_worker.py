# -*- coding: utf-8 -*-
"""
Воркер транзакционного outbox (АУДИТ-КОДА-2026-08-21.md, REL-04).

Не привязан к Flask/scheduler — тестируется и запускается отдельно (см.
`if __name__ == "__main__"` внизу для ручного CLI-прогона на временном
профиле). Двойной запуск безопасен за счёт лизов в repo_outbox.py, а не
за счёт единственности процесса — можно временно повесить на существующий
APScheduler (см. журнал), но сам воркер этого не предполагает и не требует.

Не устанавливает зависимости и не запускает себя при импорте — весь код
здесь чистые функции, ничего не происходит, пока их явно не вызвали.
"""

from __future__ import annotations

import socket
import time
import uuid
from datetime import datetime
from typing import Any, Callable

import repo_outbox

DEFAULT_BATCH_LIMIT = 10
DEFAULT_LEASE_SECONDS = 120

# Живой статус — только в памяти процесса, как progress.py/web_tools.
# последний_отказ: не персистентный источник истины, а диагностика,
# которая честно обнуляется при перезапуске (heartbeat теряет смысл, если
# "последний старт" пережил рестарт процесса).
_status: dict[str, Any] = {
    "last_started_at": None,
    "last_success_at": None,
    "last_error_code": "",
    "last_error_summary": "",
    "worker_identity": f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}",
    "last_heartbeat_at": None,
}


def worker_identity() -> str:
    return _status["worker_identity"]


def heartbeat() -> dict[str, Any]:
    """Отметить, что воркер жив прямо сейчас. Возвращает текущий статус —
    используется и внутри run_once()/reconcile_once(), и отдельно для
    read-only /api-эндпоинтов операционной видимости (§15 отчёта)."""
    _status["last_heartbeat_at"] = datetime.now().isoformat(timespec="seconds")
    return dict(_status)


def status() -> dict[str, Any]:
    now = datetime.now()
    heartbeat_age = None
    if _status["last_heartbeat_at"]:
        heartbeat_age = (now - datetime.fromisoformat(_status["last_heartbeat_at"])).total_seconds()
    return {**_status, "heartbeat_age_seconds": heartbeat_age}


def _default_clients_loader() -> list[dict[str, Any]]:
    import repo_clients
    return repo_clients.list_clients()


def _handle_whatsapp_first_touch(
    row: dict[str, Any],
    adapter: Any,
    clients_loader: Callable[[], list[dict[str, Any]]],
) -> None:
    import первое_касание

    draft_id = str(row["payload"].get("draft_id") or "")
    try:
        первое_касание.reserve_and_send_via_outbox(draft_id, clients_loader, adapter, row["id"])
    except (первое_касание.PolicyBlocked, первое_касание.ConflictError) as exc:
        # STOP/consent найден прямо перед отправкой (проверка №2, §6 отчёта)
        # либо структурное рассогласование состояния — оба варианта
        # гарантированно происходят ДО adapter.send_message() внутри
        # reserve_and_send_via_outbox(), поэтому cancel_pre_send() безопасен:
        # доказуемо ничего не могло уйти в сеть.
        repo_outbox.cancel_pre_send(row["id"], reason=str(exc)[:300])


_HANDLERS: dict[str, Callable[..., None]] = {
    "whatsapp_first_touch": _handle_whatsapp_first_touch,
}

_ADAPTERS: dict[str, Callable[[], Any]] = {}


def register_adapter(kind: str, factory: Callable[[], Any]) -> None:
    """Подменяется в тестах (FakeProviderAdapter) — воркер никогда не
    импортирует whatsapp_cloud напрямую, только через это."""
    _ADAPTERS[kind] = factory


def _default_adapter_factory(kind: str) -> Any:
    if kind == "whatsapp_first_touch":
        import provider_adapter
        return provider_adapter.WhatsAppFirstTouchAdapter()
    raise ValueError(f"Нет адаптера по умолчанию для kind={kind!r}")


def _adapter_for(kind: str) -> Any:
    factory = _ADAPTERS.get(kind)
    if factory is not None:
        return factory()
    return _default_adapter_factory(kind)


def reconcile_once(kind: str | None = None) -> dict[str, int]:
    """Разобрать истёкшие лизы ДО claim'а новой партии — см.
    repo_outbox.release_expired_leases() за инвариант unknown-outcome."""
    return repo_outbox.release_expired_leases()


def run_once(
    kind: str,
    *,
    lease_owner: str | None = None,
    limit: int = DEFAULT_BATCH_LIMIT,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    clients_loader: Callable[[], list[dict[str, Any]]] | None = None,
    target_id: int | None = None,
) -> dict[str, Any]:
    """Один цикл: reconcile -> claim -> обработать батч. Безопасно вызывать
    из любого места (CLI, cron, HTTP-эндпоинт) — вся конкурентная защита
    внутри repo_outbox (лизы), не здесь. target_id ограничивает ручное
    подтверждение одной записью, не забирая остальную PENDING-очередь."""
    _status["last_started_at"] = datetime.now().isoformat(timespec="seconds")
    heartbeat()

    handler = _HANDLERS.get(kind)
    if handler is None:
        raise ValueError(f"Нет обработчика outbox для kind={kind!r}")

    reconciled = reconcile_once(kind)
    owner = lease_owner or worker_identity()
    loader = clients_loader or _default_clients_loader
    adapter = _adapter_for(kind)

    claimed = repo_outbox.claim_batch(
        kind, limit, owner, lease_seconds=lease_seconds, target_id=target_id,
    )
    processed = 0
    errors: list[str] = []
    for row in claimed:
        try:
            handler(row, adapter, loader)
            processed += 1
            _status["last_success_at"] = datetime.now().isoformat(timespec="seconds")
        except Exception as exc:  # noqa: BLE001 — воркер не должен падать на одной записи
            _status["last_error_code"] = type(exc).__name__
            _status["last_error_summary"] = str(exc)[:200]
            errors.append(f"outbox #{row['id']}: {exc}")

    return {
        "kind": kind,
        "reconciled": reconciled,
        "claimed": len(claimed),
        "processed": processed,
        "errors": errors,
    }


def run_batch(
    kinds: list[str] | None = None,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """run_once() для нескольких kind подряд — по умолчанию все
    зарегистрированные обработчики."""
    target_kinds = kinds if kinds is not None else list(_HANDLERS)
    return [run_once(kind, **kwargs) for kind in target_kinds]


if __name__ == "__main__":
    import os
    import sys

    if not os.environ.get("JARVIS_DB_FILE"):
        print(
            "Откажись: JARVIS_DB_FILE не задан — этот CLI не должен трогать "
            "рабочую data/jarvis.db без явного temp-профиля."
        )
        sys.exit(1)
    print(run_batch())
