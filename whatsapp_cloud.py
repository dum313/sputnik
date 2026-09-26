# -*- coding: utf-8 -*-
"""Минимальный официальный адаптер WhatsApp Cloud API для первого касания."""

from __future__ import annotations

import json
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import requests

import config
import storage


_PUBLIC_WEBHOOK_SESSION = requests.Session()
WEBHOOK_STATE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "data",
    "whatsapp-webhook-state.json",
)
WEBHOOK_VERIFICATION_MAX_AGE = timedelta(days=30)


class WhatsAppError(RuntimeError):
    """Безопасная ошибка канала без токена и содержимого ответа Meta."""


class WhatsAppConfigError(WhatsAppError):
    pass


class WhatsAppPolicyError(WhatsAppError):
    pass


class WhatsAppRejectedError(WhatsAppError):
    pass


class AmbiguousDeliveryError(WhatsAppError):
    """Запрос мог быть принят провайдером, поэтому повторять его нельзя."""


def approved_templates() -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for raw in config.WHATSAPP_CLOUD_APPROVED_TEMPLATES.split(","):
        item = raw.strip()
        if not item:
            continue
        name, separator, language = item.partition(":")
        if separator and name.strip() and language.strip():
            result.add((name.strip(), language.strip()))
    return result


def template_bodies() -> dict[tuple[str, str], str]:
    try:
        raw = json.loads(config.WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key, body in raw.items():
        name, separator, language = str(key).partition(":")
        clean_body = str(body or "").strip()
        if separator and name.strip() and language.strip() and clean_body:
            result[(name.strip(), language.strip())] = clean_body[:4000]
    return result


def render_approved_template(
    template_name: str, language: str, parameters: list[str] | None = None,
) -> str:
    key = (str(template_name).strip(), str(language).strip())
    if key not in approved_templates():
        raise WhatsAppPolicyError("Шаблон не отмечен как одобренный Meta")
    body = template_bodies().get(key)
    if not body:
        raise WhatsAppConfigError("Не сохранён точный текст одобренного шаблона")
    values = [str(value).strip()[:500] for value in (parameters or [])]
    indexes = [int(value) for value in re.findall(r"{{\s*(\d+)\s*}}", body)]
    expected = max(indexes, default=0)
    if expected != len(values) or set(indexes) != set(range(1, expected + 1)):
        raise WhatsAppPolicyError("Число параметров не совпадает с телом шаблона")
    rendered = body
    for index, value in enumerate(values, start=1):
        rendered = re.sub(r"{{\s*" + str(index) + r"\s*}}", value, rendered)
    if re.search(r"{{\s*\d+\s*}}", rendered):
        raise WhatsAppPolicyError("В шаблоне остались незаполненные параметры")
    return rendered


def _valid_public_webhook_url(value: str) -> bool:
    try:
        parsed = urlsplit(str(value or "").strip())
        return (
            parsed.scheme == "https"
            and bool(parsed.netloc)
            and not parsed.username
            and not parsed.password
            and parsed.path.rstrip("/") == "/webhooks/whatsapp"
            and (parsed.hostname or "").lower() not in {"localhost", "127.0.0.1", "::1"}
        )
    except ValueError:
        return False


def channel_status() -> dict[str, Any]:
    missing = []
    if not config.WHATSAPP_CLOUD_ACCESS_TOKEN:
        missing.append("токен Meta")
    if not config.WHATSAPP_CLOUD_PHONE_NUMBER_ID:
        missing.append("Phone Number ID")
    if not config.WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID:
        missing.append("WhatsApp Business Account ID")
    if not re.fullmatch(r"v\d+\.\d+", config.WHATSAPP_CLOUD_API_VERSION or ""):
        missing.append("версия Graph API")
    templates = approved_templates()
    if not templates:
        missing.append("одобренный шаблон")
    elif any(template not in template_bodies() for template in templates):
        missing.append("точный текст шаблона")
    if not config.WHATSAPP_CLOUD_APP_SECRET:
        missing.append("App Secret для webhook")
    if not config.WHATSAPP_CLOUD_VERIFY_TOKEN:
        missing.append("Verify Token для webhook")
    if not _valid_public_webhook_url(config.WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL):
        missing.append("публичный HTTPS webhook с путём /webhooks/whatsapp")
    if not webhook_relay_ready():
        missing.append("безопасный локальный webhook relay")
    if not meta_webhook_verification_fresh():
        missing.append("свежее подтверждение webhook от Meta")
    return {
        "channel": "whatsapp",
        "configured": not missing,
        "missing": missing,
        "templates": [
            {"name": name, "language": language}
            for name, language in sorted(approved_templates())
        ],
    }


def webhook_relay_ready() -> bool:
    try:
        import whatsapp_webhook_relay
        return whatsapp_webhook_relay.is_ready()
    except Exception:
        return False


def record_meta_webhook_verification() -> None:
    storage.save_json(
        WEBHOOK_STATE_FILE,
        {
            "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "config_fingerprint": _webhook_config_fingerprint(),
        },
    )
    storage.harden_private_file(WEBHOOK_STATE_FILE)


def _webhook_config_fingerprint() -> str:
    if not config.WHATSAPP_CLOUD_APP_SECRET:
        return ""
    payload = json.dumps(
        {
            "public_url": str(config.WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL or "").strip(),
            "waba_id": str(config.WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID or "").strip(),
            "phone_number_id": str(config.WHATSAPP_CLOUD_PHONE_NUMBER_ID or "").strip(),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hmac.new(
        config.WHATSAPP_CLOUD_APP_SECRET.encode("utf-8"),
        f"webhook-config|{payload}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def meta_webhook_verification_fresh() -> bool:
    state = storage.load_json(WEBHOOK_STATE_FILE, {})
    try:
        saved_fingerprint = str(state.get("config_fingerprint") or "")
        current_fingerprint = _webhook_config_fingerprint()
        if (
            not saved_fingerprint
            or not current_fingerprint
            or not hmac.compare_digest(saved_fingerprint, current_fingerprint)
        ):
            return False
        verified_at = datetime.fromisoformat(str(state.get("verified_at") or ""))
        if verified_at.tzinfo is None:
            return False
        age = datetime.now(timezone.utc) - verified_at.astimezone(timezone.utc)
        return timedelta(0) <= age <= WEBHOOK_VERIFICATION_MAX_AGE
    except (TypeError, ValueError, OverflowError):
        return False


def verify_public_webhook() -> None:
    """Перед каждой отправкой доказать путь HTTPS → узкий локальный relay."""
    url = str(config.WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL or "").strip()
    if (
        not _valid_public_webhook_url(url)
        or not config.WHATSAPP_CLOUD_APP_SECRET
        or not meta_webhook_verification_fresh()
    ):
        raise WhatsAppConfigError("Безопасный публичный webhook WhatsApp не настроен")
    nonce = secrets.token_urlsafe(24)
    signature = hmac.new(
        config.WHATSAPP_CLOUD_APP_SECRET.encode("utf-8"),
        f"jarvis-relay|{nonce}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    try:
        response = _PUBLIC_WEBHOOK_SESSION.get(
            url,
            params={"jarvis_probe": nonce},
            headers={"X-Jarvis-Relay-Probe": signature},
            timeout=min(10.0, config.WHATSAPP_CLOUD_TIMEOUT_SECONDS),
            verify=config.EXTRA_CA_BUNDLE or True,
        )
    except requests.RequestException as exc:
        raise WhatsAppConfigError(
            "Публичный webhook WhatsApp недоступен; отправка закрыта"
        ) from exc
    answer = str(getattr(response, "text", "") or "").strip()
    expected_answer = hmac.new(
        config.WHATSAPP_CLOUD_APP_SECRET.encode("utf-8"),
        f"jarvis-relay-response|{nonce}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not response.ok or not hmac.compare_digest(answer, expected_answer):
        raise WhatsAppConfigError(
            "Публичный webhook не подтверждает безопасный relay; отправка закрыта"
        )


def normalize_recipient(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if not 10 <= len(digits) <= 15:
        raise WhatsAppPolicyError("У клиента нет корректного номера WhatsApp")
    return digits


def verify_remote_template(
    template_name: str, language: str, parameters: list[str] | None = None,
) -> str:
    """Перед отправкой сверить APPROVED и точное BODY с Meta."""
    verify_public_webhook()
    local_rendered = render_approved_template(template_name, language, parameters)
    url = (
        f"https://graph.facebook.com/{config.WHATSAPP_CLOUD_API_VERSION}/"
        f"{config.WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID}/message_templates"
    )
    try:
        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {config.WHATSAPP_CLOUD_ACCESS_TOKEN}"},
            params={
                "name": template_name,
                "fields": "name,status,category,language,components",
            },
            timeout=config.WHATSAPP_CLOUD_TIMEOUT_SECONDS,
            verify=config.EXTRA_CA_BUNDLE or True,
        )
    except requests.RequestException as exc:
        raise WhatsAppConfigError("Не удалось сверить шаблон с Meta; отправка закрыта") from exc
    if not response.ok:
        raise WhatsAppConfigError(
            f"Meta не подтвердила шаблон перед отправкой (HTTP {response.status_code})"
        )
    try:
        items = response.json().get("data") or []
    except (TypeError, ValueError):
        items = []
    match = next((
        item for item in items
        if str(item.get("name") or "") == str(template_name)
        and str(item.get("language") or "") == str(language)
    ), None)
    if not match or str(match.get("status") or "").upper() != "APPROVED":
        raise WhatsAppPolicyError("Meta не подтверждает статус APPROVED для шаблона")
    if str(match.get("category") or "").upper() != "MARKETING":
        raise WhatsAppPolicyError("Первое касание разрешено только шаблоном MARKETING")
    components = match.get("components") or []
    unsupported = [
        str(item.get("type") or "").upper()
        for item in components
        if str(item.get("type") or "").upper() != "BODY"
    ]
    if unsupported:
        raise WhatsAppPolicyError(
            "Для точного предпросмотра MVP разрешён шаблон только с компонентом BODY"
        )
    body = next((
        str(item.get("text") or "").strip()
        for item in components
        if str(item.get("type") or "").upper() == "BODY"
    ), "")
    local_body = template_bodies().get((str(template_name), str(language)), "").strip()
    if not body or not hmac.compare_digest(body.encode("utf-8"), local_body.encode("utf-8")):
        raise WhatsAppPolicyError("Текст шаблона в Meta отличается от предпросмотра")
    proof_payload = json.dumps({
        "name": str(template_name),
        "language": str(language),
        "body": local_body,
        "parameters": [str(value) for value in (parameters or [])],
        "rendered": local_rendered,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(proof_payload.encode("utf-8")).hexdigest()


def _expected_preflight_token(
    template_name: str, language: str, parameters: list[str] | None,
) -> str:
    local_body = template_bodies().get((str(template_name), str(language)), "").strip()
    rendered = render_approved_template(template_name, language, parameters)
    payload = json.dumps({
        "name": str(template_name),
        "language": str(language),
        "body": local_body,
        "parameters": [str(value) for value in (parameters or [])],
        "rendered": rendered,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    if not config.WHATSAPP_CLOUD_APP_SECRET or not signature.startswith("sha256="):
        return False
    expected = hmac.new(
        config.WHATSAPP_CLOUD_APP_SECRET.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature[7:], expected)


def inbound_text_events(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Только события от настроенного WABA/Phone Number ID."""
    events = []
    for entry in payload.get("entry") or []:
        if str(entry.get("id") or "") != config.WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID:
            continue
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            metadata = value.get("metadata") or {}
            if str(metadata.get("phone_number_id") or "") != config.WHATSAPP_CLOUD_PHONE_NUMBER_ID:
                continue
            for message in value.get("messages") or []:
                text = str((message.get("text") or {}).get("body") or "").strip()
                sender = normalize_recipient(str(message.get("from") or "")) if message.get("from") else ""
                if sender and text:
                    events.append({
                        "from": sender,
                        "text": text[:2000],
                        "message_id": str(message.get("id") or "")[:300],
                    })
    return events


def is_opt_out(text: str) -> bool:
    value = re.sub(r"\s+", " ", str(text or "").strip().casefold())
    patterns = (
        r"^(?:стоп|stop)[\s.!]*$",
        r"\bне\s+(?:пишите|связывайтесь|беспокойте)\b",
        r"\b(?:отписаться|отпишите|unsubscribe|remove me)\b",
    )
    return any(re.search(pattern, value) for pattern in patterns)


def send_approved_template(
    *,
    to: str,
    template_name: str,
    language: str,
    parameters: list[str] | None = None,
    idempotency_key: str | None = None,
    preflight_token: str | None = None,
) -> dict[str, Any]:
    """Отправить только шаблон, заранее перечисленный как одобренный Meta."""
    status = channel_status()
    if not status["configured"]:
        raise WhatsAppConfigError(
            "WhatsApp ещё не подключён: " + ", ".join(status["missing"])
        )
    template_key = (str(template_name).strip(), str(language).strip())
    # Cloud API не обещает idempotency header для этого endpoint. Ключ нужен
    # локальному outbox и намеренно не отправляется провайдеру.
    if idempotency_key is not None and not str(idempotency_key).strip():
        raise WhatsAppPolicyError("Пустой ключ отправки")
    if template_key not in approved_templates():
        raise WhatsAppPolicyError("Шаблон не отмечен как одобренный Meta")
    if preflight_token is None:
        preflight_token = verify_remote_template(
            template_key[0], template_key[1], parameters
        )
    expected_preflight = _expected_preflight_token(
        template_key[0], template_key[1], parameters
    )
    if not hmac.compare_digest(str(preflight_token), expected_preflight):
        raise WhatsAppPolicyError("Шаблон изменился после проверки Meta")

    components = []
    clean_parameters = [str(value).strip()[:500] for value in (parameters or [])]
    if clean_parameters:
        components.append({
            "type": "body",
            "parameters": [
                {"type": "text", "text": value} for value in clean_parameters
            ],
        })
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": normalize_recipient(to),
        "type": "template",
        "template": {
            "name": template_key[0],
            "language": {"code": template_key[1]},
            "components": components,
        },
    }
    url = (
        f"https://graph.facebook.com/{config.WHATSAPP_CLOUD_API_VERSION}/"
        f"{config.WHATSAPP_CLOUD_PHONE_NUMBER_ID}/messages"
    )
    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {config.WHATSAPP_CLOUD_ACCESS_TOKEN}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=config.WHATSAPP_CLOUD_TIMEOUT_SECONDS,
            verify=config.EXTRA_CA_BUNDLE or True,
        )
    except requests.RequestException as exc:
        raise AmbiguousDeliveryError(
            "Ответ WhatsApp не получен; повтор отключён, нужна ручная проверка"
        ) from exc

    if response.status_code >= 500 or response.status_code in {408, 409, 425, 429}:
        raise AmbiguousDeliveryError(
            "WhatsApp вернул временную ошибку; автоматический повтор отключён"
        )
    if not response.ok:
        raise WhatsAppRejectedError(
            f"WhatsApp отклонил шаблон (HTTP {response.status_code})"
        )
    try:
        body = response.json()
        message_id = str((body.get("messages") or [{}])[0].get("id") or "").strip()
    except (TypeError, ValueError, IndexError):
        message_id = ""
    if not message_id:
        raise AmbiguousDeliveryError(
            "WhatsApp не вернул идентификатор сообщения; повтор отключён"
        )
    return {"ok": True, "provider_message_id": message_id}


send_approved_template.official_template_only = True
send_approved_template.preflight = verify_remote_template
