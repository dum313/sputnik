# -*- coding: utf-8 -*-
"""Регрессии безопасного ядра первого касания (без сети и реальных данных)."""

from datetime import datetime
import threading
from zoneinfo import ZoneInfo

import pytest

import config
import storage
import первое_касание as touch


WORK_TIME = datetime(2026, 8, 11, 10, 0, tzinfo=ZoneInfo("Asia/Krasnoyarsk"))


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(touch, "STORE_FILE", str(tmp_path / "first-touch.json"))
    monkeypatch.setattr(touch, "_now", lambda: WORK_TIME)
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_APPROVED_TEMPLATES",
        "newbuild_first_touch:ru",
    )
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
        '{"newbuild_first_touch:ru":"Здравствуйте, {{1}}! Актуален подбор новостройки?"}',
    )
    monkeypatch.setattr(
        config,
        "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
        '{"newbuild_first_touch:ru":"Здравствуйте, {{1}}! Актуален подбор новостройки?"}',
    )


def _client(client_id=1):
    return {
        "id": client_id,
        "name": "Тестовый Клиент",
        "phone": "+70000000000",
        "wants": "двухкомнатную квартиру",
        "note": "предпочитает переписку",
        "stage": "Новый",
    }


def _approved(client=None):
    client = client or _client()
    record = touch.create_draft(
        client,
        channel="whatsapp",
        generator=lambda _safe, _instruction: "Здравствуйте! Актуален подбор новостройки?",
    )
    touch.set_consent(
        record["id"],
        granted=True,
        source="форма на сайте",
        granted_at="2026-08-10T12:00:00+07:00",
        business_name="Тестовый бизнес",
        consent_text_version="2026-08-v1",
    )
    touch.queue_draft(record["id"])
    touch.approve_draft(record["id"])
    return touch.get_record(record["id"])


def _official_sender(result=None, error=None, calls=None):
    def sender(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        if error is not None:
            raise error
        return result or {"ok": True, "provider_message_id": "wamid.synthetic"}

    sender.official_template_only = True
    return sender


def test_generator_gets_note_but_never_phone_or_raw_client():
    captured = {}
    client = _client()
    client["internal_secret"] = "не передавать модели"

    def generator(safe_client, instruction):
        captured.update(safe_client)
        captured["instruction"] = instruction
        return "Здравствуйте! Подскажите, актуален подбор квартиры?"

    record = touch.create_draft(
        client,
        channel="whatsapp",
        instruction="коротко",
        generator=generator,
    )

    assert captured["name"] == client["name"]
    assert captured["wants"] == client["wants"]
    assert captured["note"] == client["note"]
    assert captured["instruction"] == "коротко"
    assert "phone" not in captured
    assert "internal_secret" not in captured
    assert client["phone"] not in str(captured)
    assert client["phone"] not in str(record)


def test_empty_or_failed_generator_uses_deterministic_fallback():
    first = touch.create_draft(
        _client(1),
        channel="telegram",
        generator=lambda *_args: "",
    )

    def fail(*_args):
        raise RuntimeError("synthetic")

    second = touch.create_draft(_client(2), channel="telegram", generator=fail)

    assert first["message"]
    assert second["message"]
    assert first["message"] == second["message"]


def test_consent_revocation_after_approval_blocks_last_moment_send():
    record = _approved()
    revoked = touch.set_consent(record["id"], granted=False)
    assert revoked["consent"]["granted"] is False
    calls = []

    with pytest.raises((touch.PolicyBlocked, touch.ConflictError)):
        touch.execute_send(
            record["id"], lambda: [_client()], _official_sender(calls=calls)
        )

    assert calls == []
    assert touch.get_record(record["id"])["consent"]["granted"] is False


def test_global_suppression_after_approval_blocks_all_future_send():
    record = _approved()
    touch.set_suppressed(record["client_id"], suppressed=True, reason="не пишите")
    calls = []

    with pytest.raises((touch.PolicyBlocked, touch.ConflictError)):
        touch.execute_send(
            record["id"], lambda: [_client()], _official_sender(calls=calls)
        )

    assert calls == []
    assert touch.get_record(record["id"])["status"] == "POLICY_BLOCKED"


def test_telegram_draft_can_be_approved_manually_but_never_auto_sent():
    record = touch.create_draft(
        _client(),
        channel="telegram",
        generator=lambda *_args: "Здравствуйте! Актуален подбор квартиры?",
    )
    queued = touch.queue_draft(record["id"])
    assert queued["status"] == "AWAITING_APPROVAL"
    touch.approve_draft(record["id"])

    with pytest.raises(touch.PolicyBlocked) as error:
        touch.execute_send(record["id"], lambda: [_client()], _official_sender())

    assert error.value.code == "telegram_manual_only"
    assert touch.get_record(record["id"])["message"]


def test_official_sender_receives_stable_idempotency_key_and_second_call_is_noop():
    record = _approved()
    calls = []
    sender = _official_sender(calls=calls)

    sent = touch.execute_send(record["id"], lambda: [_client()], sender)
    duplicate = touch.execute_send(record["id"], lambda: [_client()], sender)

    assert sent["status"] == "SENT"
    assert duplicate["status"] == "SENT"
    assert len(calls) == 1
    assert calls[0]["idempotency_key"] == record["id"]


def test_ambiguous_provider_result_is_held_and_never_retried():
    record = _approved()
    calls = []
    sender = _official_sender(error=TimeoutError("synthetic"), calls=calls)

    held = touch.execute_send(record["id"], lambda: [_client()], sender)
    assert held["status"] == "HELD"

    with pytest.raises(touch.ConflictError):
        touch.execute_send(record["id"], lambda: [_client()], sender)
    assert len(calls) == 1


@pytest.mark.parametrize("first_result", ["SENT", "HELD"])
def test_same_whatsapp_address_cannot_be_retried_through_another_crm_row(first_result):
    first_client = _client(1)
    first = _approved(first_client)
    calls = []
    if first_result == "SENT":
        first_sender = _official_sender(calls=calls)
    else:
        first_sender = _official_sender(error=TimeoutError("synthetic"), calls=calls)
    assert touch.execute_send(first["id"], lambda: [first_client], first_sender)["status"] == first_result

    duplicate_client = _client(2)
    duplicate_client["name"] = "Другое Имя"
    second = _approved(duplicate_client)

    with pytest.raises(touch.PolicyBlocked) as error:
        touch.execute_send(
            second["id"],
            lambda: [duplicate_client],
            _official_sender(calls=calls),
        )

    assert error.value.code == "duplicate"
    assert len(calls) == 1


def test_daily_limit_counts_reserved_and_ambiguous_attempts(monkeypatch):
    record = _approved(_client(99))
    data = storage.load_json(touch.STORE_FILE, {"version": 1, "records": []})
    for index in range(touch.DAILY_LIMIT):
        data["records"].append({
            "id": f"reserved-{index}",
            "client_id": 1000 + index,
            "channel": "whatsapp",
            "status": "SENDING" if index % 2 else "HELD",
            "updated_at": WORK_TIME.isoformat(timespec="seconds"),
            "sent_at": None,
        })
    storage.save_json(touch.STORE_FILE, data)

    with pytest.raises(touch.PolicyBlocked) as error:
        touch.execute_send(record["id"], lambda: [_client(99)], _official_sender())

    assert error.value.code == "daily_limit"


def test_unofficial_sender_is_rejected_before_phone_is_resolved():
    record = _approved()
    loader_calls = []

    with pytest.raises(touch.PolicyBlocked) as error:
        touch.execute_send(
            record["id"],
            lambda: loader_calls.append(True) or [_client()],
            lambda **_kwargs: {"ok": True, "provider_message_id": "fake"},
        )

    assert error.value.code == "unofficial_sender"
    assert loader_calls == []


def test_changed_recipient_never_inherits_old_consent_or_approval():
    record = _approved()
    changed = _client()
    changed["phone"] = "+70000000001"
    calls = []

    with pytest.raises(touch.PolicyBlocked) as error:
        touch.execute_send(
            record["id"], lambda: [changed], _official_sender(calls=calls)
        )

    assert error.value.code == "recipient_changed"
    assert calls == []


def test_reused_client_id_with_new_recipient_gets_new_draft_without_consent():
    old = _client()
    first = touch.create_draft(old, channel="whatsapp", generator=lambda *_: "черновик")
    touch.set_consent(
        first["id"],
        granted=True,
        source="форма",
        granted_at="2026-08-10T12:00:00+07:00",
        business_name="Тестовый бизнес",
        consent_text_version="2026-08-v1",
    )
    replacement = _client()
    replacement["name"] = "Другой Получатель"
    replacement["phone"] = "+70000000002"

    second = touch.create_draft(
        replacement, channel="whatsapp", generator=lambda *_: "новый черновик"
    )

    assert second["id"] != first["id"]
    assert second["consent"]["granted"] is False
    with pytest.raises(touch.PolicyBlocked) as error:
        touch.queue_draft(second["id"])
    assert error.value.code == "no_consent"


def test_audit_is_append_only_and_contains_no_phone():
    record = touch.create_draft(_client(), channel="whatsapp", generator=lambda *_: "текст")
    touch.set_consent(
        record["id"],
        granted=True,
        source="форма",
        granted_at="2026-08-10T12:00:00+07:00",
        business_name="Тестовый бизнес",
        consent_text_version="2026-08-v1",
    )
    audit = open(touch._audit_path(), encoding="utf-8").read()

    assert "draft_created" in audit
    assert "consent_granted" in audit
    assert _client()["phone"] not in audit


def test_address_stop_survives_rename_and_reimport():
    touch.suppress_address(_client()["phone"])
    replacement = _client(999)
    replacement["name"] = "Полностью Другое Имя"

    record = touch.create_draft(
        replacement, channel="whatsapp", generator=lambda *_: "черновик"
    )

    assert record["suppressed"] is True
    with pytest.raises(touch.PolicyBlocked) as error:
        touch.queue_draft(record["id"])
    assert error.value.code == "suppressed"


def test_stop_during_remote_preflight_wins_before_provider_post():
    record = _approved()
    preflight_started = threading.Event()
    release_preflight = threading.Event()
    posts = []
    result = {}

    def sender(**kwargs):
        posts.append(kwargs)
        return {"ok": True, "provider_message_id": "should-not-send"}

    def preflight(*_args):
        preflight_started.set()
        assert release_preflight.wait(2)
        return "synthetic-proof"

    sender.official_template_only = True
    sender.preflight = preflight

    def run():
        try:
            result["value"] = touch.execute_send(record["id"], lambda: [_client()], sender)
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    assert preflight_started.wait(2)
    touch.suppress_address(_client()["phone"])
    release_preflight.set()
    thread.join(2)

    assert isinstance(result.get("error"), touch.PolicyBlocked)
    assert result["error"].code == "suppressed"
    assert posts == []


def test_fresh_store_bootstraps_key_silently():
    """Нет ни ключа, ни данных — это первый запуск, создать ключ можно молча."""
    assert not touch._has_existing_policy_data()
    touch.suppress_address(_client()["phone"])  # не должно упасть
    assert touch._has_existing_policy_data()


def test_missing_key_with_existing_policy_data_blocks_outbound():
    """АУДИТ-КОДА-2026-08-21.md, DATA-01: потеря ключа не должна снимать STOP."""
    touch.suppress_address("+70000000005")
    assert touch._has_existing_policy_data()

    import os
    os.remove(touch._secret_path())

    with pytest.raises(touch.OutboundDisabledError):
        touch.suppress_address("+70000000006")

    # STOP, поставленный под старым ключом, всё ещё виден — не «тихо потерян».
    with pytest.raises(touch.OutboundDisabledError):
        touch.create_draft(
            _client(), channel="whatsapp", generator=lambda *_: "черновик"
        )


def test_mismatched_restored_key_blocks_outbound():
    """Восстановлен «чужой» (не тот) ключ из бэкапа — тоже должно остановить."""
    touch.suppress_address("+70000000007")

    with open(touch._secret_path(), "w", encoding="utf-8") as f:
        f.write("0" * 64 + "\n")  # валидный по формату, но другой ключ

    with pytest.raises(touch.OutboundDisabledError):
        touch.suppress_address("+70000000008")


def test_legacy_key_without_check_file_is_backfilled_not_blocked():
    """Ключ создан до этой правки (без .key.check) — не блокируем задним числом."""
    touch.suppress_address("+70000000009")

    import os
    os.remove(touch._secret_check_path())
    assert not os.path.exists(touch._secret_check_path())

    touch.suppress_address("+70000000010")  # не должно упасть — бэкафилл

    assert os.path.exists(touch._secret_check_path())
    # А теперь, когда контроль уже записан, подмена ключа снова ловится.
    with open(touch._secret_path(), "w", encoding="utf-8") as f:
        f.write("1" * 64 + "\n")
    with pytest.raises(touch.OutboundDisabledError):
        touch.suppress_address("+70000000011")


def test_audit_reason_is_redacted_to_fixed_code():
    record = touch.create_draft(_client(), channel="whatsapp", generator=lambda *_: "текст")
    touch.set_suppressed(
        record["client_id"],
        reason="телефон +79991234567 email secret@example.test token=ABC",
    )
    audit = open(touch._audit_path(), encoding="utf-8").read()

    assert "+79991234567" not in audit
    assert "secret@example.test" not in audit
    assert "token=ABC" not in audit
    assert '"reason_code": "manual"' in audit
