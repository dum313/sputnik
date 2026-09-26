# -*- coding: utf-8 -*-
"""Безопасная очередь первых сообщений для личного Джарвиса."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import uuid
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

import config
import storage


BASE = os.path.dirname(os.path.abspath(__file__))
STORE_FILE = os.environ.get(
    "FIRST_TOUCH_STORE_FILE", os.path.join(BASE, "data", "первое-касание.json")
)
TIMEZONE = ZoneInfo("Asia/Krasnoyarsk")
DAILY_LIMIT = 30
EDITABLE_STATUSES = {"DRAFT", "POLICY_BLOCKED", "AWAITING_APPROVAL"}
_policy_lock = threading.RLock()
_secret_lock = threading.Lock()
_contact_locks_guard = threading.Lock()
_contact_locks: dict[str, threading.RLock] = {}


class FirstTouchError(RuntimeError):
    code = "first_touch_error"


class ValidationError(FirstTouchError):
    code = "validation_error"


class NotFoundError(FirstTouchError):
    code = "not_found"


class ConflictError(FirstTouchError):
    code = "conflict"


class PolicyBlocked(FirstTouchError):
    code = "policy_blocked"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class OutboundDisabledError(FirstTouchError):
    """Ключ подписи fingerprints потерян или подменён — исходящие остановлены."""

    code = "outbound_disabled"


def _now() -> datetime:
    return datetime.now(TIMEZONE)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec="seconds")


def _empty_store() -> dict[str, Any]:
    return {
        "version": 4,
        "records": [],
        "consents": {},
        "suppressions": {},
        "address_suppressions": {},
        "processed_inbound": {},
    }


def _audit_path() -> str:
    configured = os.environ.get("FIRST_TOUCH_AUDIT_FILE", "").strip()
    if configured:
        return configured
    stem = STORE_FILE[:-5] if STORE_FILE.endswith(".json") else STORE_FILE
    return stem + "-аудит.jsonl"


def _secret_path() -> str:
    return STORE_FILE + ".key"


def _secret_check_path() -> str:
    return STORE_FILE + ".key.check"


_KEY_CHECK_MATERIAL = b"first-touch-key-check-v1"


def _key_check_value(secret_hex: str) -> str:
    return hmac.new(secret_hex.encode("utf-8"), _KEY_CHECK_MATERIAL, hashlib.sha256).hexdigest()


def _has_existing_policy_data() -> bool:
    """Есть ли уже STOP-лист/согласия/входящие, посчитанные под текущий ключ.

    Если да, а ключ потерян/подменён — молча выдать новый ключ нельзя: старые
    fingerprints перестанут совпадать, и STOP снимется незаметно для человека,
    который попросил не связываться (АУДИТ-КОДА-2026-08-21.md, DATA-01).
    """
    data = storage.load_json(STORE_FILE, _empty_store())
    if (data.get("suppressions") or data.get("address_suppressions")
            or data.get("consents") or data.get("processed_inbound")):
        return True
    return any(
        isinstance(item, dict) and item.get("recipient_fingerprint")
        for item in data.get("records", [])
    )


def _fingerprint_secret() -> bytes:
    path = _secret_path()
    check_path = _secret_check_path()
    with _secret_lock:
        try:
            with open(path, "r", encoding="utf-8") as stream:
                value = stream.read().strip()
        except OSError:
            value = ""

        if not value:
            if _has_existing_policy_data():
                raise OutboundDisabledError(
                    "Ключ подписи first-touch отсутствует "
                    "(data/первое-касание.json.key), а STOP-лист/согласия уже "
                    "есть. Исходящие первые касания остановлены — восстанови "
                    "ключ из бэкапа. Выпускать новый ключ поверх существующих "
                    "данных нельзя: старые STOP-fingerprints перестанут "
                    "совпадать."
                )
            value = secrets.token_hex(32)
            storage.save_text(path, value + "\n")
            storage.harden_private_file(path)
            storage.save_text(check_path, _key_check_value(value) + "\n")
            storage.harden_private_file(check_path)
            return value.encode("utf-8")

        try:
            with open(check_path, "r", encoding="utf-8") as stream:
                expected_check = stream.read().strip()
        except OSError:
            expected_check = ""

        if expected_check:
            if _key_check_value(value) != expected_check:
                raise OutboundDisabledError(
                    "Ключ подписи first-touch не совпадает с тем, под которым "
                    "считались прежние STOP-fingerprints (data/первое-"
                    "касание.json.key.check). Похоже на восстановление не "
                    "того ключа из бэкапа. Исходящие первые касания "
                    "остановлены."
                )
        else:
            # Ключ существует, но контрольного файла ещё нет (сохранён до
            # этой правки) — фиксируем текущий отпечаток как точку отсчёта,
            # не блокируя работу задним числом.
            storage.save_text(check_path, _key_check_value(value) + "\n")
            storage.harden_private_file(check_path)
    return value.encode("utf-8")


def normalize_phone(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if not 10 <= len(digits) <= 15:
        return ""
    return digits


def recipient_fingerprint(client: dict[str, Any]) -> str:
    phone = normalize_phone(client.get("phone"))
    name = re.sub(r"\s+", " ", str(client.get("name") or "").strip().casefold())
    if not phone:
        return ""
    material = f"{phone}|{name}".encode("utf-8")
    return hmac.new(_fingerprint_secret(), material, hashlib.sha256).hexdigest()


def address_fingerprint(phone: Any) -> str:
    normalized = normalize_phone(phone)
    if not normalized:
        return ""
    return hmac.new(
        _fingerprint_secret(), f"address|{normalized}".encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _contact_lock(fingerprint: str) -> threading.RLock:
    with _contact_locks_guard:
        return _contact_locks.setdefault(fingerprint, threading.RLock())


def _audit(event: str, record: dict[str, Any] | None = None, **extra: Any) -> None:
    item = {
        "at": _iso(),
        "event": str(event)[:80],
        "draft_id": str((record or {}).get("id") or "")[:80],
        "client_id": (record or {}).get("client_id"),
        "recipient_ref": str((record or {}).get("recipient_fingerprint") or "")[:16],
        "channel": str((record or {}).get("channel") or "")[:30],
        "status": str((record or {}).get("status") or "")[:40],
        "approval_hash": str((record or {}).get("approval_hash") or "")[:64],
    }
    item.update({
        key: str(value)[:80]
        for key, value in extra.items()
        if key in {"result", "reason_code"}
    })
    storage.append_jsonl(_audit_path(), item)


def _records(data: dict[str, Any]) -> list[dict[str, Any]]:
    records = data.setdefault("records", [])
    if not isinstance(records, list):
        raise FirstTouchError("Хранилище первых касаний повреждено")
    return records


def _consent_key(recipient_ref: str, channel: str) -> str:
    return f"{recipient_ref}:{channel}"


def _consents(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    value = data.setdefault("consents", {})
    if not isinstance(value, dict):
        raise FirstTouchError("Хранилище согласий повреждено")
    return value


def _suppressions(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    value = data.setdefault("suppressions", {})
    if not isinstance(value, dict):
        raise FirstTouchError("Стоп-лист поврежден")
    return value


def _address_suppressions(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    value = data.setdefault("address_suppressions", {})
    if not isinstance(value, dict):
        raise FirstTouchError("Адресный стоп-лист поврежден")
    return value


def _processed_inbound(data: dict[str, Any]) -> dict[str, str]:
    value = data.setdefault("processed_inbound", {})
    if not isinstance(value, dict):
        raise FirstTouchError("Журнал входящих WhatsApp поврежден")
    return value


def _inbound_event_fingerprint(message_id: Any) -> str:
    clean = str(message_id or "").strip()
    if not clean:
        return ""
    return hmac.new(
        _fingerprint_secret(), f"inbound|{clean}".encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _find(records: list[dict[str, Any]], draft_id: str) -> dict[str, Any]:
    record = next((item for item in records if item.get("id") == draft_id), None)
    if record is None:
        raise NotFoundError("Черновик не найден")
    return record


def _public(record: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(record)
    result.pop("provider_error", None)
    return result


def get_record(draft_id: str) -> dict[str, Any]:
    data = storage.load_json(STORE_FILE, _empty_store())
    return _public(_find(_records(data), str(draft_id).strip()))


def list_records(status: str | None = None) -> list[dict[str, Any]]:
    data = storage.load_json(STORE_FILE, _empty_store())
    wanted = str(status or "").strip().upper()
    items = [item for item in _records(data) if not wanted or item.get("status") == wanted]
    return [_public(item) for item in reversed(items)]


def list_candidates(clients_loader: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    state = storage.load_json(STORE_FILE, _empty_store())
    suppressed_refs = set(_suppressions(state))
    suppressed_addresses = set(_address_suppressions(state))
    result = []
    for client in clients_loader():
        if not isinstance(client, dict) or client.get("id") is None:
            continue
        has_phone = bool(str(client.get("phone") or "").strip())
        recipient_ref = recipient_fingerprint(client) if has_phone else ""
        address_ref = address_fingerprint(client.get("phone")) if has_phone else ""
        stage = str(client.get("stage") or "").strip()
        do_not_contact = (
            stage.lower() in {"отказ", "не связываться", "не беспокоить"}
            or recipient_ref in suppressed_refs
            or address_ref in suppressed_addresses
        )
        blockers = []
        if not has_phone:
            blockers.append("В карточке нет телефона для WhatsApp")
        if do_not_contact:
            blockers.append("Клиент отмечен как «Не связываться»")
        result.append({
            "id": client.get("id"),
            "name": str(client.get("name") or "Без имени")[:120],
            "wants": str(client.get("wants") or "")[:240],
            "stage": stage[:80],
            "has_phone": has_phone,
            "channels": ["whatsapp"] if has_phone else [],
            "eligible": not blockers,
            "blockers": blockers,
        })
    return result


def _unsafe_commercial_claim(text: str) -> bool:
    patterns = (
        r"\b\d[\d\s]*(?:₽|руб(?:лей|ля|\.)?|%|процент)",
        r"(?i)\b(?:цена|ставка|скидка|плат[её]ж|взнос)\s*(?:—|-|:|составит|будет)",
        r"(?i)\b(?:гарантир|точно есть|в наличии|одобрим ипотеку|бесплатн\w* достав)",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def _fallback_message(client: dict[str, Any]) -> str:
    first_name = str(client.get("name") or "").strip().split()[0][:60]
    greeting = f"Здравствуйте, {first_name}!" if first_name else "Здравствуйте!"
    return (
        f"{greeting} Подскажите, актуален ли для вас подбор квартиры в "
        "новостройке? Если да, задам несколько коротких вопросов и подготовлю варианты."
    )


def _redact_for_model(value: Any, limit: int) -> str:
    text = str(value or "")[:limit]
    text = re.sub(r"(?<!\d)(?:\+?7|8)[\s()\-]*\d(?:[\s()\-]*\d){9}(?!\d)", "[телефон скрыт]", text)
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-zА-Яа-я]{2,}", "[почта скрыта]", text)
    return text


def _generate_message(client: dict[str, Any], instruction: str) -> str:
    fallback = _fallback_message(client)
    try:
        import models
        facts = {
            "имя": str(client.get("name") or "")[:120],
            "интерес": str(client.get("wants") or "")[:300],
            "дополнительная_инструкция": instruction[:500],
        }
        role = (
            "Ты готовишь ОДНО короткое первое сообщение покупателю новостройки. "
            "Используй только переданные факты. Не называй цены, ставки, скидки, "
            "наличие, гарантии, застройщика или ЖК, если этого нет в фактах. "
            "Не дави и не притворяйся, что человек уже давал согласие. "
            "Верни только готовый текст без кавычек и markdown."
        )
        answer = models.query_agent(
            provider="local",
            model=config.local_routine_model(),
            role=role,
            task=json.dumps(facts, ensure_ascii=False),
            web_search=False,
            # Текст уходит клиенту, а не владельцу — личный тон (юмор,
            # ирония, неформальность) здесь неуместен вне зависимости от
            # того, что настроено в личном профиле (personality.py, Этап 5).
            mode="SALES_CLIENT",
        )
        clean = re.sub(r"^\s*[\"«]|[\"»]\s*$", "", str(answer or "").strip())[:1200]
        if not clean or _unsafe_commercial_claim(clean):
            return fallback
        return clean
    except Exception:
        return fallback


def _default_template() -> tuple[str, str]:
    pairs = []
    for raw in config.WHATSAPP_CLOUD_APPROVED_TEMPLATES.split(","):
        name, separator, language = raw.strip().partition(":")
        if separator and name.strip() and language.strip():
            pairs.append((name.strip(), language.strip()))
    return sorted(pairs)[0] if pairs else ("", "ru")


def create_draft(
    client: dict[str, Any], *, channel: str, instruction: str = "",
    generator: Callable[[dict[str, Any], str], str] | None = None,
) -> dict[str, Any]:
    if not isinstance(client, dict) or client.get("id") is None:
        raise ValidationError("Нужна карточка клиента")
    normalized_channel = str(channel or "").strip().lower()
    if normalized_channel not in {"whatsapp", "telegram"}:
        raise ValidationError("Канал должен быть WhatsApp или Telegram")
    template_name, language = _default_template()
    recipient_ref = recipient_fingerprint(client)
    address_ref = address_fingerprint(client.get("phone"))
    if normalized_channel == "whatsapp" and not recipient_ref:
        raise ValidationError("В карточке клиента нет корректного телефона")
    safe_client = {
        "id": client.get("id"),
        "name": _redact_for_model(client.get("name"), 120),
        "wants": _redact_for_model(client.get("wants"), 300),
        "note": _redact_for_model(client.get("note"), 300),
    }
    template_parameters = [safe_client["name"]]
    try:
        message = (generator or _generate_message)(
            safe_client, str(instruction or "").strip()
        )
    except Exception:
        message = ""
    message = str(message or "").strip()[:1200]
    if not message or _unsafe_commercial_claim(message):
        message = _fallback_message(safe_client)
    template_error = ""
    if normalized_channel == "whatsapp":
        try:
            import whatsapp_cloud
            message = whatsapp_cloud.render_approved_template(
                template_name, language, template_parameters
            )
        except Exception as exc:
            message = "Точный текст появится после подключения одобренного шаблона Meta."
            template_error = str(exc)[:300]
    now = _iso()
    record = {
        "id": uuid.uuid4().hex,
        "client_id": client.get("id"),
        "client_name": str(client.get("name") or "Без имени")[:120],
        "recipient_fingerprint": recipient_ref,
        "address_fingerprint": address_ref,
        "channel": normalized_channel,
        "message": message,
        "editable_message": normalized_channel == "telegram",
        "instruction": str(instruction or "").strip()[:500],
        "template_name": template_name,
        "template_language": language,
        "template_parameters": template_parameters,
        "consent": {
            "granted": False,
            "source": "",
            "granted_at": None,
            "business_name": "",
            "consent_text_version": "",
        },
        "suppressed": False,
        "status": "DRAFT",
        "blocker": "",
        "blockers": [template_error] if template_error else [],
        "can_approve": not template_error,
        "created_at": now,
        "updated_at": now,
        "sent_at": None,
        "provider_message_id": None,
        "approval_hash": None,
        "attempts": 0,
    }

    def add(data):
        records = _records(data)
        existing = next((
            item for item in records
            if str(item.get("client_id")) == str(record["client_id"])
            and item.get("channel") == record["channel"]
            and item.get("recipient_fingerprint") == record["recipient_fingerprint"]
            and item.get("status") not in {"CANCELLED", "FAILED"}
        ), None)
        if existing is not None:
            if existing.get("channel") == "whatsapp" and existing.get("status") in EDITABLE_STATUSES:
                try:
                    import whatsapp_cloud
                    rendered = whatsapp_cloud.render_approved_template(
                        existing.get("template_name", ""),
                        existing.get("template_language", ""),
                        existing.get("template_parameters") or [],
                    )
                    existing["message"] = rendered
                    existing["blockers"] = []
                    existing["can_approve"] = True
                    existing["updated_at"] = _iso()
                except Exception as exc:
                    existing["blockers"] = [str(exc)[:300]]
                    existing["can_approve"] = False
            return _public(existing)
        key = _consent_key(record["recipient_fingerprint"], record["channel"])
        record["consent"] = copy.deepcopy(_consents(data).get(
            key, {
                "granted": False,
                "source": "",
                "granted_at": None,
                "business_name": "",
                "consent_text_version": "",
            }
        ))
        record["suppressed"] = (
            record["recipient_fingerprint"] in _suppressions(data)
            or record["address_fingerprint"] in _address_suppressions(data)
        )
        records.append(record)
        _audit("draft_created", record)
        return _public(record)

    return storage.mutate_json(STORE_FILE, _empty_store(), add)


def update_draft(draft_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {"message", "instruction", "template_name", "template_language", "template_parameters"}
    if not fields or any(key not in allowed for key in fields):
        raise ValidationError("Нельзя изменить это поле черновика")

    def update(data):
        record = _find(_records(data), draft_id)
        if record.get("status") not in EDITABLE_STATUSES:
            raise ConflictError("Отправленный или выполняемый черновик нельзя менять")
        requested_message = fields.get("message") if "message" in fields else None
        for key, value in fields.items():
            if key == "template_parameters":
                if not isinstance(value, list) or len(value) > 10:
                    raise ValidationError("Параметры шаблона должны быть списком до 10 строк")
                record[key] = [str(item).strip()[:500] for item in value]
            else:
                clean = str(value or "").strip()
                limit = 1200 if key == "message" else 500
                if key in {"message", "template_name", "template_language"} and not clean:
                    raise ValidationError("Обязательное поле не может быть пустым")
                record[key] = clean[:limit]
        if record.get("channel") == "whatsapp":
            try:
                import whatsapp_cloud
                rendered = whatsapp_cloud.render_approved_template(
                    record.get("template_name", ""),
                    record.get("template_language", ""),
                    record.get("template_parameters") or [],
                )
            except Exception as exc:
                raise ValidationError(str(exc)) from exc
            if requested_message is not None and str(requested_message).strip() != rendered:
                raise ValidationError(
                    "Текст WhatsApp задаётся одобренным шаблоном Meta и не редактируется"
                )
            record["message"] = rendered
            record["editable_message"] = False
            record["blockers"] = []
            record["can_approve"] = True
        record["status"] = "DRAFT"
        record["approval_hash"] = None
        record["blocker"] = ""
        record["updated_at"] = _iso()
        return _public(record)

    return storage.mutate_json(STORE_FILE, _empty_store(), update)


def set_consent(
    draft_id: str,
    *,
    granted: bool,
    source: str = "",
    granted_at: str | None = None,
    business_name: str = "",
    consent_text_version: str = "",
) -> dict[str, Any]:
    clean_source = str(source or "").strip()[:300]
    clean_date = str(granted_at or "").strip() or None
    clean_business = str(business_name or "").strip()[:200]
    clean_version = str(consent_text_version or "").strip()[:80]
    if granted and (not clean_source or not clean_date or not clean_business or not clean_version):
        raise ValidationError(
            "Для согласия укажи источник, дату, название бизнеса и версию текста"
        )
    if clean_date:
        try:
            datetime.fromisoformat(clean_date.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError("Дата согласия должна быть в формате ISO") from exc

    initial = get_record(draft_id)
    recipient_ref = str(initial.get("recipient_fingerprint") or "")
    address_ref = str(initial.get("address_fingerprint") or "")
    if not recipient_ref:
        raise ValidationError("Черновик не привязан к конкретному получателю")

    def update(data):
        record = _find(_records(data), draft_id)
        if record.get("recipient_fingerprint") != recipient_ref:
            raise ConflictError("Получатель черновика изменился")
        value = {
            "granted": bool(granted),
            "source": clean_source if granted else "",
            "granted_at": clean_date if granted else None,
            "business_name": clean_business if granted else "",
            "consent_text_version": clean_version if granted else "",
        }
        key = _consent_key(recipient_ref, record.get("channel"))
        _consents(data)[key] = copy.deepcopy(value)
        for item in _records(data):
            if (_consent_key(item.get("recipient_fingerprint", ""), item.get("channel")) == key):
                item["consent"] = copy.deepcopy(value)
                if item.get("status") in {"DRAFT", "POLICY_BLOCKED", "AWAITING_APPROVAL", "APPROVED"}:
                    item["status"] = "DRAFT"
                    item["approval_hash"] = None
                item["updated_at"] = _iso()
        updated = _public(record)
        _audit("consent_granted" if granted else "consent_revoked", record)
        return updated

    lock_values = sorted({value for value in (recipient_ref, address_ref) if value})
    locks = [_contact_lock(value) for value in lock_values]
    for lock in locks:
        lock.acquire()
    try:
        with _policy_lock:
            return storage.mutate_json(STORE_FILE, _empty_store(), update)
    finally:
        for lock in reversed(locks):
            lock.release()


def set_suppressed(client_id: Any, suppressed: bool = True, reason: str = "") -> None:
    """Глобально запретить/разрешить новые касания конкретному клиенту."""
    wanted = str(client_id)
    snapshot = storage.load_json(STORE_FILE, _empty_store())
    refs = sorted({
        str(item.get("recipient_fingerprint") or "")
        for item in _records(snapshot)
        if str(item.get("client_id")) == wanted and item.get("recipient_fingerprint")
    })
    address_refs = sorted({
        str(item.get("address_fingerprint") or "")
        for item in _records(snapshot)
        if str(item.get("client_id")) == wanted and item.get("address_fingerprint")
    })
    if not refs:
        raise NotFoundError("Для клиента ещё нет привязанного первого касания")

    def update(data):
        entries = _suppressions(data)
        for recipient_ref in refs:
            if suppressed:
                entries[recipient_ref] = {"reason": str(reason or "Не связываться")[:300], "at": _iso()}
            else:
                entries.pop(recipient_ref, None)
        address_entries = _address_suppressions(data)
        for address_ref in address_refs:
            if suppressed:
                address_entries[address_ref] = {
                    "reason": str(reason or "Не связываться")[:300], "at": _iso()
                }
            else:
                address_entries.pop(address_ref, None)
        for item in _records(data):
            if item.get("recipient_fingerprint") not in refs:
                continue
            item["suppressed"] = bool(suppressed)
            if suppressed and item.get("status") in {
                "DRAFT", "POLICY_BLOCKED", "AWAITING_APPROVAL", "APPROVED",
            }:
                item["status"] = "POLICY_BLOCKED"
                item["approval_hash"] = None
                item["blocker"] = "Контакт находится в стоп-листе"
            item["updated_at"] = _iso()
        sample = next((item for item in _records(data) if item.get("recipient_fingerprint") in refs), None)
        _audit(
            "suppressed" if suppressed else "suppression_removed",
            sample,
            reason_code="manual",
        )

    locks = [_contact_lock(value) for value in sorted(set(refs + address_refs))]
    for lock in locks:
        lock.acquire()
    try:
        with _policy_lock:
            storage.mutate_json(STORE_FILE, _empty_store(), update)
    finally:
        for lock in reversed(locks):
            lock.release()


def suppress_client(client: dict[str, Any], reason: str = "Не связываться") -> None:
    """Поставить в стоп-лист по фактической личности получателя, включая до draft."""
    recipient_ref = recipient_fingerprint(client)
    address_ref = address_fingerprint(client.get("phone"))
    if not recipient_ref:
        raise ValidationError("У клиента нет корректного телефона")

    def update(data):
        _suppressions(data)[recipient_ref] = {"reason": str(reason)[:300], "at": _iso()}
        _address_suppressions(data)[address_ref] = {
            "reason": str(reason)[:300], "at": _iso()
        }
        sample = None
        for item in _records(data):
            if item.get("recipient_fingerprint") != recipient_ref:
                continue
            sample = item
            item["suppressed"] = True
            if item.get("status") in {
                "DRAFT", "POLICY_BLOCKED", "AWAITING_APPROVAL", "APPROVED",
            }:
                item["status"] = "POLICY_BLOCKED"
                item["approval_hash"] = None
                item["blocker"] = "Контакт находится в стоп-листе"
            item["updated_at"] = _iso()
        _audit("suppressed", sample or {
            "client_id": client.get("id"),
            "recipient_fingerprint": recipient_ref,
            "address_fingerprint": address_ref,
            "channel": "whatsapp",
            "status": "POLICY_BLOCKED",
        }, reason_code="whatsapp_opt_out")

    locks = [_contact_lock(value) for value in sorted({recipient_ref, address_ref})]
    for lock in locks:
        lock.acquire()
    try:
        with _policy_lock:
            storage.mutate_json(STORE_FILE, _empty_store(), update)
    finally:
        for lock in reversed(locks):
            lock.release()


def suppress_address(
    phone: Any,
    reason: str = "Стоп-команда в WhatsApp",
    *,
    message_id: Any = None,
) -> bool:
    """Стоп по номеру сохраняется даже без карточки клиента в CRM."""
    address_ref = address_fingerprint(phone)
    if not address_ref:
        raise ValidationError("Неверный номер отправителя стоп-команды")
    event_ref = _inbound_event_fingerprint(message_id)

    def update(data):
        if event_ref:
            processed = _processed_inbound(data)
            if event_ref in processed:
                return False
            processed[event_ref] = _iso()
            if len(processed) > 2000:
                overflow = len(processed) - 2000
                for old_ref, _timestamp in sorted(
                    processed.items(), key=lambda item: str(item[1])
                )[:overflow]:
                    processed.pop(old_ref, None)
        _address_suppressions(data)[address_ref] = {
            "reason": str(reason)[:300], "at": _iso()
        }
        sample = None
        for item in _records(data):
            if item.get("address_fingerprint") != address_ref:
                continue
            sample = item
            item["suppressed"] = True
            if item.get("status") in {
                "DRAFT", "POLICY_BLOCKED", "AWAITING_APPROVAL", "APPROVED",
            }:
                item["status"] = "POLICY_BLOCKED"
                item["approval_hash"] = None
                item["blocker"] = "Контакт находится в стоп-листе"
            item["updated_at"] = _iso()
        _audit("suppressed", sample or {
            "address_fingerprint": address_ref,
            "channel": "whatsapp",
            "status": "POLICY_BLOCKED",
        }, reason_code="whatsapp_opt_out")
        return True

    with _contact_lock(address_ref):
        with _policy_lock:
            return bool(storage.mutate_json(STORE_FILE, _empty_store(), update))


def _snapshot_hash(record: dict[str, Any]) -> str:
    keys = (
        "client_id", "recipient_fingerprint", "address_fingerprint", "channel",
        "message", "template_name", "template_language",
        "template_parameters", "consent", "suppressed",
    )
    payload = {key: record.get(key) for key in keys}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _basic_gate(
    record: dict[str, Any], data: dict[str, Any], *, allow_manual_telegram: bool = False,
) -> None:
    recipient_ref = str(record.get("recipient_fingerprint") or "")
    address_ref = str(record.get("address_fingerprint") or "")
    if not recipient_ref:
        raise PolicyBlocked("Черновик не привязан к получателю", code="recipient_unbound")
    if (
        record.get("suppressed")
        or recipient_ref in _suppressions(data)
        or (address_ref and address_ref in _address_suppressions(data))
    ):
        raise PolicyBlocked("Контакт находится в стоп-листе", code="suppressed")
    if record.get("channel") == "telegram":
        if allow_manual_telegram:
            return
        raise PolicyBlocked(
            "Telegram-бот не может первым написать человеку; доступен только ручной текст",
            code="telegram_manual_only",
        )
    consent = _consents(data).get(
        _consent_key(recipient_ref, record.get("channel")),
        record.get("consent") or {},
    )
    if (
        not consent.get("granted")
        or not consent.get("source")
        or not consent.get("granted_at")
        or not consent.get("business_name")
        or not consent.get("consent_text_version")
    ):
        raise PolicyBlocked("Нет зафиксированного согласия на WhatsApp", code="no_consent")
    if not record.get("template_name") or not record.get("template_language"):
        raise PolicyBlocked("Не выбран одобренный шаблон WhatsApp", code="no_template")
    try:
        import whatsapp_cloud
        rendered = whatsapp_cloud.render_approved_template(
            record.get("template_name", ""),
            record.get("template_language", ""),
            record.get("template_parameters") or [],
        )
    except Exception as exc:
        raise PolicyBlocked(str(exc), code="template_mismatch") from exc
    if record.get("message") != rendered:
        raise PolicyBlocked(
            "Предпросмотр не совпадает с одобренным шаблоном Meta",
            code="template_preview_mismatch",
        )


def queue_draft(draft_id: str) -> dict[str, Any]:
    def queue(data):
        record = _find(_records(data), draft_id)
        if record.get("status") in {"AWAITING_APPROVAL", "APPROVED"}:
            _basic_gate(record, data, allow_manual_telegram=True)
            if record.get("approval_hash") != _snapshot_hash(record):
                raise ConflictError("Черновик изменился после постановки на подтверждение")
            record["status"] = "AWAITING_APPROVAL"
            record["updated_at"] = _iso()
            return _public(record)
        if record.get("status") not in EDITABLE_STATUSES:
            raise ConflictError("Черновик уже отправляется или завершён")
        _basic_gate(record, data, allow_manual_telegram=True)
        record["approval_hash"] = _snapshot_hash(record)
        record["status"] = "AWAITING_APPROVAL"
        record["updated_at"] = _iso()
        _audit("queued_for_approval", record)
        return _public(record)

    return storage.mutate_json(STORE_FILE, _empty_store(), queue)


def approve_draft(draft_id: str) -> dict[str, Any]:
    def approve(data):
        record = _find(_records(data), draft_id)
        if record.get("status") == "APPROVED":
            if record.get("approval_hash") != _snapshot_hash(record):
                raise ConflictError("Черновик изменился после подтверждения")
            return _public(record)
        if record.get("status") != "AWAITING_APPROVAL":
            raise ConflictError("Черновик больше не ждёт подтверждения")
        if record.get("approval_hash") != _snapshot_hash(record):
            raise ConflictError("Черновик изменился после постановки на подтверждение")
        record["status"] = "APPROVED"
        record["updated_at"] = _iso()
        _audit("approved", record)
        return _public(record)

    return storage.mutate_json(STORE_FILE, _empty_store(), approve)


def _client_by_id(
    loader: Callable[[], list[dict[str, Any]]], client_id: Any, expected_ref: str,
) -> dict[str, Any]:
    wanted = str(client_id)
    client = next(
        (item for item in loader() if isinstance(item, dict) and str(item.get("id")) == wanted),
        None,
    )
    if client is None:
        raise PolicyBlocked("Карточка клиента удалена", code="client_missing")
    actual_ref = recipient_fingerprint(client)
    if not actual_ref or not hmac.compare_digest(actual_ref, expected_ref):
        raise PolicyBlocked(
            "Телефон или личность получателя изменились; нужно новое согласие",
            code="recipient_changed",
        )
    if str(client.get("stage") or "").strip().lower() in {
        "отказ", "не связываться", "не беспокоить",
    }:
        raise PolicyBlocked("Клиент отмечен как «Не связываться»", code="suppressed")
    return client


def _final_gate(record: dict[str, Any], data: dict[str, Any], now: datetime) -> None:
    _basic_gate(record, data)
    if record.get("approval_hash") != _snapshot_hash(record):
        raise ConflictError("Данные изменились после подтверждения")
    if now.weekday() >= 5 or not 9 <= now.hour < 18:
        raise PolicyBlocked(
            "Первое сообщение можно отправлять только в будни с 09:00 до 18:00",
            code="outside_working_hours",
        )
    sent_today = 0
    for item in _records(data):
        if item.get("status") not in {"SENT", "SENDING", "HELD"}:
            continue
        timestamp = item.get("sent_at") or item.get("updated_at")
        if not timestamp:
            continue
        try:
            sent_date = datetime.fromisoformat(timestamp).astimezone(TIMEZONE).date()
        except (TypeError, ValueError):
            continue
        if sent_date == now.date():
            sent_today += 1
    if sent_today >= DAILY_LIMIT:
        raise PolicyBlocked("Достигнут дневной лимит первых сообщений", code="daily_limit")
    duplicate = next((
        item for item in _records(data)
        if item.get("id") != record.get("id")
        and item.get("address_fingerprint")
        and item.get("address_fingerprint") == record.get("address_fingerprint")
        and item.get("channel") == record.get("channel")
        and item.get("status") in {"SENDING", "SENT", "HELD"}
    ), None)
    if duplicate:
        raise PolicyBlocked(
            "На этот номер первое сообщение уже отправлялось или требует ручной проверки",
            code="duplicate",
        )


def _finish(draft_id: str, status: str, **fields: Any) -> dict[str, Any]:
    def finish(data):
        record = _find(_records(data), draft_id)
        if record.get("status") != "SENDING":
            raise ConflictError("Состояние отправки уже изменилось")
        record["status"] = status
        record["updated_at"] = _iso()
        record.update(fields)
        _audit("send_result", record, result=status)
        return _public(record)

    return storage.mutate_json(STORE_FILE, _empty_store(), finish)


def _perform_reserve(
    draft_id: str,
    clients_loader: Callable[[], list[dict[str, Any]]],
    now: datetime,
) -> dict[str, Any]:
    """STOP/consent/лимиты gate (_basic_gate/_final_gate) + атомарный
    перевод APPROVED->SENDING внутри storage.mutate_json. Возвращает
    command-словарь для провайдера (to/template_name/language/parameters).

    Общий код между execute_send() (старый прямой путь) и
    reserve_and_send_via_outbox() (АУДИТ REL-04) — единственное место, где
    решается «можно ли в принципе отправлять», чтобы у двух путей не было
    двух независимо расходящихся копий этой проверки.
    """
    selected: dict[str, Any] = {}

    def reserve(data):
        record = _find(_records(data), draft_id)
        _basic_gate(record, data)
        if record.get("status") != "APPROVED":
            raise ConflictError("Черновик не подтверждён")
        _final_gate(record, data, now)
        client = _client_by_id(
            clients_loader,
            record.get("client_id"),
            str(record.get("recipient_fingerprint") or ""),
        )
        phone = str(client.get("phone") or "").strip()
        if not phone:
            raise PolicyBlocked("В карточке клиента нет телефона", code="no_phone")
        selected.update({
            "to": phone,
            "template_name": record.get("template_name"),
            "language": record.get("template_language"),
            "parameters": list(record.get("template_parameters") or []),
        })
        record["status"] = "SENDING"
        record["attempts"] = int(record.get("attempts") or 0) + 1
        record["updated_at"] = _iso(now)
        _audit("send_reserved", record)
        return None

    storage.mutate_json(STORE_FILE, _empty_store(), reserve)
    return selected


def execute_send(
    draft_id: str,
    clients_loader: Callable[[], list[dict[str, Any]]],
    sender: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    if not getattr(sender, "official_template_only", False):
        raise PolicyBlocked(
            "Автоматическая отправка разрешена только официальным шаблоном WhatsApp",
            code="unofficial_sender",
        )
    existing = get_record(draft_id)
    if existing.get("status") == "SENT":
        return existing
    recipient_ref = str(existing.get("recipient_fingerprint") or "")
    if not recipient_ref:
        raise PolicyBlocked("Черновик не привязан к получателю", code="recipient_unbound")
    address_ref = str(existing.get("address_fingerprint") or "")
    if not address_ref:
        raise PolicyBlocked("Черновик не привязан к адресу канала", code="address_unbound")
    preflight_token = None
    preflight = getattr(sender, "preflight", None)
    if callable(preflight):
        try:
            preflight_token = preflight(
                existing.get("template_name", ""),
                existing.get("template_language", ""),
                existing.get("template_parameters") or [],
            )
        except Exception as exc:
            try:
                import whatsapp_cloud
                if isinstance(exc, whatsapp_cloud.WhatsAppError):
                    raise PolicyBlocked(str(exc), code="template_preflight") from exc
            except ImportError:
                pass
            raise
    now = _now()

    with _contact_lock(address_ref):
        with _policy_lock:
            selected = _perform_reserve(draft_id, clients_loader, now)
        selected["idempotency_key"] = draft_id
        if preflight_token is not None:
            selected["preflight_token"] = preflight_token
        try:
            result = sender(**selected)
        except Exception as exc:
            try:
                import whatsapp_cloud
                if isinstance(exc, (whatsapp_cloud.WhatsAppConfigError,
                                    whatsapp_cloud.WhatsAppPolicyError,
                                    whatsapp_cloud.WhatsAppRejectedError)):
                    return _finish(draft_id, "POLICY_BLOCKED", blocker=str(exc)[:300])
            except Exception:
                pass
            return _finish(
                draft_id,
                "HELD",
                blocker=(
                    "Результат отправки неоднозначен. Автоповтор отключён; "
                    "проверь WhatsApp вручную."
                ),
            )
        message_id = str((result or {}).get("provider_message_id") or "").strip()
        if not (result or {}).get("ok") or not message_id:
            return _finish(
                draft_id,
                "HELD",
                blocker="Провайдер не подтвердил отправку; автоповтор отключён.",
            )
        return _finish(
            draft_id,
            "SENT",
            sent_at=_iso(),
            provider_message_id=message_id[:300],
            blocker="",
        )


# ===== Outbox-путь (АУДИТ-КОДА-2026-08-21.md, REL-04) =====
#
# execute_send() выше остаётся нетронутым (синхронный путь, ~15 существующих
# тестов). Ниже — путь через транзакционный outbox: enqueue_for_send()
# ставит команду в очередь (STOP-проверка №1, "перед созданием outbox-
# команды"), reserve_and_send_via_outbox() вызывается воркером
# (outbox_worker.py) после claim_batch() и делает STOP-проверку №2
# ("непосредственно перед provider call") через тот же _perform_reserve(),
# что и execute_send — тот же gate, не копия.

def enqueue_for_send(draft_id: str) -> dict[str, Any]:
    """Поставить подтверждённый черновик в outbox. STOP-проверка №1: если
    человек попал в STOP-лист МЕЖДУ созданием черновика и подтверждением,
    в очередь он не попадёт вовсе — PolicyBlocked до commit outbox-строки.

    Идемпотентно по draft_id (idempotency_key = draft_id): повторный вызов
    для уже поставленной в очередь записи возвращает существующую
    outbox-строку, а не создаёт вторую (repo_outbox.enqueue уже это гарантирует).
    """
    import repo_outbox

    record = get_record(draft_id)
    if record.get("status") == "SENT":
        return {"already_sent": True, "record": record}
    if record.get("status") not in ("APPROVED", "SENDING", "HELD"):
        raise ConflictError(
            "Черновик должен быть подтверждён (APPROVED) перед постановкой в очередь"
        )

    data_snapshot = storage.load_json(STORE_FILE, _empty_store())
    try:
        _basic_gate(record, data_snapshot)
    except (PolicyBlocked, ValidationError) as exc:
        raise PolicyBlocked(
            f"Отправка остановлена до постановки в очередь: {exc}",
            code="stop_before_enqueue",
        ) from exc

    outbox_row = repo_outbox.enqueue(
        kind="whatsapp_first_touch",
        aggregate_type="first_touch_draft",
        aggregate_id=draft_id,
        idempotency_key=draft_id,
        payload={"draft_id": draft_id},
    )
    return {"already_sent": False, "outbox": outbox_row}


def reserve_and_send_via_outbox(
    draft_id: str,
    clients_loader: Callable[[], list[dict[str, Any]]],
    adapter: Any,
    outbox_id: int,
) -> dict[str, Any]:
    """Вызывается outbox_worker.py после claim_batch(). `adapter` — объект с
    `.send_message(command) -> ProviderResult` (provider_adapter.py), не
    голая функция — воркер решает бизнес-политику ретраев по типу результата,
    а не адаптер.

    STOP-проверка №2 — внутри _perform_reserve() (тот же gate, что у
    execute_send). Если она блокирует (STOP появился ПОСЛЕ enqueue) —
    исключение уходит вызывающему (воркеру), который обязан отменить
    outbox-строку (repo_outbox.cancel), а не проглотить и повторить.
    """
    import provider_adapter as provider_adapter_module
    import repo_outbox

    existing = get_record(draft_id)
    if existing.get("status") == "SENT":
        return existing
    recipient_ref = str(existing.get("recipient_fingerprint") or "")
    if not recipient_ref:
        raise PolicyBlocked("Черновик не привязан к получателю", code="recipient_unbound")
    address_ref = str(existing.get("address_fingerprint") or "")
    if not address_ref:
        raise PolicyBlocked("Черновик не привязан к адресу канала", code="address_unbound")

    now = _now()
    with _contact_lock(address_ref):
        with _policy_lock:
            selected = _perform_reserve(draft_id, clients_loader, now)
        selected["idempotency_key"] = draft_id

        outbox_row = repo_outbox.get_by_id(outbox_id)
        attempt_no = outbox_row["attempts"] if outbox_row else 1
        attempt_id = repo_outbox.record_attempt_started(outbox_id, attempt_no)
        result = adapter.send_message(selected)
        repo_outbox.record_attempt_finished(
            attempt_id,
            result.status,
            provider_id=result.provider_id,
            error_code=result.error_code,
            safe_error_summary=result.safe_error_summary,
        )

    # Черновик (JSON) и outbox-строка (SQLite) переводятся вместе. Здесь —
    # единственное место, где они могут разойтись, если процесс упадёт
    # точно между двумя записями; каждый переход по отдельности атомарен
    # и переживает restart независимо (JSON — storage.mutate_json,
    # SQLite — db.transaction), поэтому разошедшаяся пара — временное,
    # не разрушительное расхождение (оба честно сохранены, не потеряны).
    if result.status == provider_adapter_module.CONFIRMED_SENT:
        draft = _finish(
            draft_id, "SENT", sent_at=_iso(),
            provider_message_id=result.provider_id[:300], blocker="",
        )
        repo_outbox.mark_sent(outbox_id, result.provider_id)
        return draft
    if result.status == provider_adapter_module.PERMANENT_FAILURE:
        draft = _finish(draft_id, "POLICY_BLOCKED", blocker=result.safe_error_summary[:300])
        repo_outbox.mark_permanent_failure(outbox_id, result.error_code, result.safe_error_summary)
        return draft
    if result.status == provider_adapter_module.RETRYABLE_FAILURE:
        # Доказуемо ничего не ушло наружу (сбой ДО фактической отправки) —
        # безопасно вернуть черновик в APPROVED для следующей попытки.
        draft = _finish(draft_id, "APPROVED", blocker="")
        repo_outbox.mark_retryable_failure(outbox_id, result.error_code, result.safe_error_summary)
        return draft
    # UNKNOWN — таймаут/5xx/нет подтверждения: могло уйти наружу.
    draft = _finish(
        draft_id, "HELD",
        blocker="Результат отправки неоднозначен. Автоповтор отключён; проверь WhatsApp вручную.",
    )
    repo_outbox.mark_held(outbox_id, result.error_code or "unknown", result.safe_error_summary)
    return draft
