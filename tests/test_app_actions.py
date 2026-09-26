import app as app_module


def test_action_api_hides_payload_and_executes_once(monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "_save_chat", lambda messages: calls.append(messages))
    client = app_module.app.test_client()

    created = client.post(
        "/api/actions",
        json={
            "kind": "clear_chat",
            "title": "поддельный заголовок",
            "description": "поддельное описание",
            "payload": {"private": "not-public"},
        },
    )
    assert created.status_code == 201
    action = created.get_json()["action"]
    assert action["title"] == "Очистить историю чата"
    assert "payload" not in action
    assert "private" not in str(action)

    confirmed = client.post(f"/api/actions/{action['id']}/confirm")
    assert confirmed.status_code == 200
    assert calls == [[]]

    duplicate = client.post(f"/api/actions/{action['id']}/confirm")
    assert duplicate.status_code == 409
    assert calls == [[]]


def test_cross_site_mutation_is_rejected_but_local_origin_is_allowed():
    client = app_module.app.test_client()

    blocked = client.post(
        "/api/actions",
        json={"kind": "clear_chat", "payload": {}},
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert blocked.status_code == 403

    allowed = client.post(
        "/api/actions",
        json={"kind": "clear_chat", "payload": {}},
        headers={"Origin": "http://127.0.0.1:5050", "Sec-Fetch-Site": "same-origin"},
    )
    assert allowed.status_code == 201
    action_id = allowed.get_json()["action"]["id"]
    assert client.post(f"/api/actions/{action_id}/cancel").status_code == 200


def test_foreign_host_cannot_read_api_even_on_get():
    """SEC-03: DNS rebinding даёт браузеру любой Host на 127.0.0.1 — GET должен
    проверять Host так же строго, как мутации проверяют Origin."""
    client = app_module.app.test_client()

    blocked = client.get("/api/clients", headers={"Host": "attacker.invalid"})
    assert blocked.status_code == 400
    assert b"phone" not in blocked.data

    blocked_log = client.get("/api/log", headers={"Host": "attacker.invalid"})
    assert blocked_log.status_code == 400

    allowed = client.get("/api/clients", headers={"Host": "127.0.0.1:5050"})
    assert allowed.status_code == 200


def test_non_loopback_peer_is_rejected_even_with_correct_host():
    client = app_module.app.test_client()
    blocked = client.get(
        "/api/clients",
        headers={"Host": "127.0.0.1:5050"},
        environ_overrides={"REMOTE_ADDR": "8.8.8.8"},
    )
    assert blocked.status_code == 403


def test_api_responses_are_not_cached():
    client = app_module.app.test_client()
    r = client.get("/api/clients", headers={"Host": "127.0.0.1:5050"})
    assert r.headers.get("Cache-Control") == "no-store"


def test_api_log_redacts_secret_shaped_lines(tmp_path, monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, SEC-02: /api/log отдавал журнал напрямую,
    без редакции — это был прямой путь наружу для утёкшего Telegram token."""
    log_path = tmp_path / "errors.log"
    token = "123456789:AAExampleTokenValueForTestingOnly1234"
    log_path.write_text(
        f"2026-08-21 [ERROR] Telegram send failed: url .../bot{token}/sendMessage\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "LOG_FILE", str(log_path))

    client = app_module.app.test_client()
    r = client.get("/api/log", headers={"Host": "127.0.0.1:5050"})

    body = r.get_json()["log"]
    assert token not in body
    assert "«токен вырезан»" in body


def test_legacy_delete_route_now_requires_confirmation_and_names_target(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "_load_clients",
        lambda: [{"id": 7, "name": "Тестовый клиент", "phone": "+7 secret"}],
    )
    client = app_module.app.test_client()

    response = client.post("/api/clients/delete", json={"id": 7})

    assert response.status_code == 202
    data = response.get_json()
    assert data["requires_confirmation"] is True
    action = data["action"]
    assert "Тестовый клиент" in action["description"]
    assert "payload" not in action
    assert "+7 secret" not in str(action)
    assert client.post(f"/api/actions/{action['id']}/cancel").status_code == 200


def test_clear_personal_memory_action_hides_payload_and_executes(monkeypatch):
    called = {"ok": False}

    def fake_clear():
        called["ok"] = True

    monkeypatch.setattr(app_module.diary, "clear_personal_memory", fake_clear)
    client = app_module.app.test_client()

    created = client.post(
        "/api/actions",
        json={
            "kind": "clear_personal_memory",
            "title": "некорректный заголовок",
            "description": "некорректное описание",
            "payload": {"secret": "value"},
        },
    )
    assert created.status_code == 201
    action = created.get_json()["action"]
    assert action["kind"] == "clear_personal_memory"
    assert action["title"] == "Очистить личную память"
    assert "secret" not in str(action)

    confirmed = client.post(f"/api/actions/{action['id']}/confirm")
    assert confirmed.status_code == 200
    assert called["ok"] is True


def test_team_mode_can_persist_in_shared_chat_history(monkeypatch):
    saved = []
    monkeypatch.setattr(app_module, "demo_rezhim", lambda: True)
    monkeypatch.setattr(app_module, "_load_chat", lambda: [])
    monkeypatch.setattr(app_module, "_save_chat", lambda messages: saved.extend(messages))
    client = app_module.app.test_client()

    response = client.post(
        "/api/run",
        json={
            "zadacha": "Собери план",
            "run_id": "browser-run-123",
            "persist_chat": True,
        },
    )

    assert response.status_code == 200
    assert response.get_json()["run_id"] == "browser-run-123"
    assert saved[0] == {"role": "user", "text": "Собери план"}
    assert saved[1]["role"] == "assistant"
