# -*- coding: utf-8 -*-
"""
Граница между outbox-воркером и конкретным транспортом провайдера
(АУДИТ-КОДА-2026-08-21.md, REL-04).

`ProviderResult` — единственное, что воркер (outbox_worker.py) знает о
результате отправки: типизированный статус, а не сырое исключение с
возможным секретным URL внутри текста. `send_message()` НИКОГДА не должна
бросать наружу — любая непредвиденная ошибка обязана превратиться в
`ProviderResult(status=UNKNOWN, ...)`, потому что воркер не может отличить
«упало до сети» от «упало после отправки» для исключения, которое сам
адаптер не классифицировал.

Правильная классификация — обязанность адаптера, а не воркера:
- CONFIRMED_SENT — провайдер точно подтвердил приём (2xx + message id).
- PERMANENT_FAILURE — провайдер точно отказал (сам запрос не будет принят
  повторно с тем же содержимым); ретраить бессмысленно.
- RETRYABLE_FAILURE — сбой ДО фактической отправки (например, не удалось
  сверить шаблон с Meta) — доказуемо ничего не ушло, можно повторить.
- UNKNOWN — сбой во время/после реальной попытки отправки, либо
  неопознанное исключение; НИКОГДА не трактуется как «не отправлено».
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import logger as log_module

CONFIRMED_SENT = "CONFIRMED_SENT"
RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
PERMANENT_FAILURE = "PERMANENT_FAILURE"
UNKNOWN = "UNKNOWN"

RESULT_STATUSES = (CONFIRMED_SENT, RETRYABLE_FAILURE, PERMANENT_FAILURE, UNKNOWN)


@dataclass(frozen=True)
class ProviderResult:
    status: str
    provider_id: str = ""
    error_code: str = ""
    safe_error_summary: str = ""

    def __post_init__(self) -> None:
        if self.status not in RESULT_STATUSES:
            raise ValueError(f"Неизвестный статус ProviderResult: {self.status!r}")


class ProviderAdapter(Protocol):
    """Контракт, который подменяют тесты (FakeProviderAdapter и т.п.) —
    воркер зависит только от этого протокола, никогда от requests/HTTP
    напрямую (см. репорт §7)."""

    def send_message(self, command: dict[str, Any]) -> ProviderResult: ...


class WhatsAppFirstTouchAdapter:
    """Реальный адаптер: оборачивает whatsapp_cloud.send_approved_template,
    классифицируя её типизированные исключения (whatsapp_cloud.py) в
    ProviderResult. Бизнес-политику (STOP/consent/лимиты) НЕ решает —
    это первое_касание.py, вызываемое воркером ДО send_message (двойная
    проверка STOP из §6 отчёта)."""

    def send_message(self, command: dict[str, Any]) -> ProviderResult:
        import whatsapp_cloud

        try:
            result = whatsapp_cloud.send_approved_template(
                to=command["to"],
                template_name=command["template_name"],
                language=command["language"],
                parameters=command.get("parameters") or [],
                idempotency_key=command.get("idempotency_key"),
                preflight_token=command.get("preflight_token"),
            )
        except whatsapp_cloud.WhatsAppConfigError as exc:
            # Сеть/данные Meta не сверились ДО отправки (channel_status()
            # или preflight-GET) — сама отправка точно не была вызвана.
            # АУДИТ-КОДА-2026-08-23.md, OUT-01: redact_secrets ДО среза
            # [:200] (иначе секрет мог обрезаться посередине и остаться
            # нераспознанным) — last_error_summary уходит в SQLite и отдаётся
            # клиенту /api/outbox как есть.
            return ProviderResult(
                status=RETRYABLE_FAILURE, error_code="config_error",
                safe_error_summary=log_module.redact_secrets(str(exc))[:200],
            )
        except whatsapp_cloud.WhatsAppPolicyError as exc:
            # Шаблон не одобрен/не тот/изменился — тот же payload повторно
            # не пройдёт, дело не в сети.
            return ProviderResult(
                status=PERMANENT_FAILURE, error_code="policy_error",
                safe_error_summary=log_module.redact_secrets(str(exc))[:200],
            )
        except whatsapp_cloud.WhatsAppRejectedError as exc:
            # Meta приняла запрос и явно отклонила (чистый 4xx, не одна из
            # неоднозначных ошибок) — запрос точно НЕ будет отправлен.
            return ProviderResult(
                status=PERMANENT_FAILURE, error_code="rejected",
                safe_error_summary=log_module.redact_secrets(str(exc))[:200],
            )
        except whatsapp_cloud.AmbiguousDeliveryError as exc:
            # Таймаут/5xx/нет message_id — запрос МОГ дойти до Meta.
            return ProviderResult(
                status=UNKNOWN, error_code="ambiguous",
                safe_error_summary=log_module.redact_secrets(str(exc))[:200],
            )
        except Exception as exc:  # noqa: BLE001 — намеренно: любое
            # неопознанное исключение не имеет права стать "не отправлено".
            return ProviderResult(
                status=UNKNOWN, error_code="unexpected_exception",
                safe_error_summary=f"{type(exc).__name__}"[:200],
            )

        message_id = str(result.get("provider_message_id") or "").strip()
        if not result.get("ok") or not message_id:
            return ProviderResult(
                status=UNKNOWN, error_code="missing_confirmation",
                safe_error_summary="Провайдер не подтвердил отправку",
            )
        return ProviderResult(status=CONFIRMED_SENT, provider_id=message_id[:300])
