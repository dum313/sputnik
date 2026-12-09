# -*- coding: utf-8 -*-
"""API первого касания не отправляет без серверного подтверждения."""

import action_center
import app as app_module


def setup_function():
    action_center._center.clear()


def teardown_function():
    action_center._center.clear()


def test_list_and_candidates_use_module_contract_without_phone(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "_load_clients",
        lambda: [{"id": 7, "name": "Тестовый клиент", "phone": "+70000000000"}],
    )
    monkeypatch.setattr(
        app_module.первое_касание,
        "list_records",
        lambda status=None: [{"id": "draft-1", "status": status or "DRAFT"}],
    )

    def candidates(loader):
        assert loader()[0]["phone"] == "+70000000000"
        return [{"id": 7, "name": "Тестовый клиент", "has_phone": True}]

    monkeypatch.setattr(app_module.первое_касание, "list_candidates", candidates)
    client = app_module.app.test_client()

    records = client.get("/api/first-touch?status=DRAFT")
    people = client.get("/api/first-touch/candidates")

    assert records.status_code == 200
    assert records.get_json()["records"][0]["status"] == "DRAFT"
    assert records.headers["Cache-Control"] == "no-store"
    assert people.status_code == 200
    assert people.get_json()["candidates"] == [
        {"id": 7, "name": "Тестовый клиент", "has_phone": True}
    ]
    assert "+70000000000" not in str(people.get_json())


def test_create_drafts_uses_selected_clients_and_deduplicates_ids(monkeypatch):
    clients = [
        {"id": 1, "name": "Первый", "phone": "+70000000001"},
        {"id": 2, "name": "Второй", "phone": "+70000000002"},
    ]
    calls = []
    monkeypatch.setattr(app_module, "_load_clients", lambda: clients)

    def create(client, channel, instruction="", generator=None):
        calls.append((client["id"], channel, instruction))
        return {"id": f"draft-{client['id']}", "client_id": client["id"], "channel": channel}

    monkeypatch.setattr(app_module.первое_касание, "create_draft", create)
    response = app_module.app.test_client().post(
        "/api/first-touch/drafts",
        json={"client_ids": [1, "1", 2], "channel": "whatsapp", "instruction": "Коротко"},
    )

    assert response.status_code == 201
    assert calls == [(1, "whatsapp", "Коротко"), (2, "whatsapp", "Коротко")]
    assert [item["id"] for item in response.get_json()["drafts"]] == ["draft-1", "draft-2"]


def test_patch_and_consent_pass_only_allowed_fields(monkeypatch):
    updates = []
    consents = []
    monkeypatch.setattr(
        app_module.первое_касание,
        "update_draft",
        lambda draft_id, **kwargs: updates.append((draft_id, kwargs)) or {"id": draft_id, **kwargs},
    )
    monkeypatch.setattr(
        app_module.первое_касание,
        "set_consent",
        lambda draft_id, **kwargs: consents.append((draft_id, kwargs)) or {"id": draft_id, "consent": kwargs},
    )
    client = app_module.app.test_client()

    edited = client.patch(
        "/api/first-touch/draft-1",
        json={"message": "Новый текст", "client_id": 999, "phone": "+79999999999"},
    )
    consent = client.post(
        "/api/first-touch/draft-1/consent",
        json={
            "granted": True,
            "source": "форма",
            "granted_at": "2026-08-11T10:00:00+07:00",
            "business_name": "Тестовый бизнес",
            "consent_text_version": "2026-08-v1",
        },
    )

    assert edited.status_code == 200
    assert updates == [("draft-1", {"message": "Новый текст"})]
    assert consent.status_code == 200
    assert consents == [("draft-1", {
        "granted": True,
        "source": "форма",
        "granted_at": "2026-08-11T10:00:00+07:00",
        "business_name": "Тестовый бизнес",
        "consent_text_version": "2026-08-v1",
    })]


def test_approve_queues_private_action_and_confirmation_sends_once(monkeypatch):
    secret_message = "Приватный текст первого сообщения"
    secret_phone = "+70000000003"
    captured_action = {}
    calls = []
    real_create = action_center.create_action

    monkeypatch.setattr(
        app_module.первое_касание,
        "queue_draft",
        lambda draft_id: {"id": draft_id, "message": secret_message, "status": "AWAITING_APPROVAL"},
    )
    monkeypatch.setattr(
        app_module.первое_касание,
        "approve_draft",
        lambda draft_id: calls.append(("approve", draft_id)),
    )
    monkeypatch.setattr(
        app_module,
        "_load_clients",
        lambda: [{"id": 3, "name": "Получатель", "phone": secret_phone}],
    )

    # АУДИТ-КОДА-2026-08-21.md, REL-04: подтверждение теперь идёт через
    # enqueue_for_send() + outbox_worker.run_once(), а не execute_send()
    # напрямую (см. app._action_first_touch_send).
    def enqueue(draft_id):
        calls.append(("enqueue", draft_id))
        return {"already_sent": False, "outbox": {"id": 1, "state": "PENDING"}}

    monkeypatch.setattr(app_module.первое_касание, "enqueue_for_send", enqueue)

    def run_once(kind, clients_loader=None, *, target_id=None):
        assert kind == "whatsapp_first_touch"
        assert target_id == 1
        assert clients_loader()[0]["phone"] == secret_phone
        calls.append(("send", "draft-private"))
        return {"kind": kind, "claimed": 1, "processed": 1, "errors": []}

    import outbox_worker
    monkeypatch.setattr(outbox_worker, "run_once", run_once)
    monkeypatch.setattr(
        app_module.первое_касание, "get_record",
        lambda draft_id: {"id": draft_id, "status": "SENT"},
    )

    def capture_create(**kwargs):
        captured_action.update(kwargs)
        return real_create(**kwargs)

    monkeypatch.setattr(action_center, "create_action", capture_create)
    client = app_module.app.test_client()

    queued = client.post("/api/first-touch/draft-private/approve")
    assert queued.status_code == 202
    public = queued.get_json()["action"]
    assert captured_action["kind"] == "first_touch.send"
    assert captured_action["payload"] == {"draft_id": "draft-private"}
    assert secret_message not in str(public)
    assert secret_phone not in str(public)
    assert "payload" not in public

    confirmed = client.post(f"/api/actions/{public['id']}/confirm")
    duplicate = client.post(f"/api/actions/{public['id']}/confirm")

    assert confirmed.status_code == 200
    assert duplicate.status_code == 409
    assert calls == [
        ("approve", "draft-private"), ("enqueue", "draft-private"), ("send", "draft-private"),
    ]


def test_first_touch_errors_are_safe_and_cross_site_write_is_blocked(monkeypatch):
    monkeypatch.setattr(
        app_module.первое_касание,
        "update_draft",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            app_module.первое_касание.NotFoundError("Черновик не найден")
        ),
    )
    client = app_module.app.test_client()

    missing = client.patch("/api/first-touch/nope", json={"message": "текст"})
    blocked = client.post(
        "/api/first-touch/drafts",
        json={"client_ids": [1], "channel": "whatsapp"},
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
    )

    assert missing.status_code == 404
    assert missing.get_json() == {
        "error": "Черновик не найден",
        "code": "not_found",
    }
    assert blocked.status_code == 403
