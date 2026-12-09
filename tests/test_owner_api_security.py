"""Behavioral owner-session, CSRF, upload and file-editor regressions."""
from io import BytesIO

from flask.testing import FlaskClient
import pytest

import app as server


def raw_client():
    return FlaskClient(server.app, server.app.response_class)


def navigate(client):
    return client.get("/", headers={
        "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none",
    })


def test_чтение_api_требует_capability_а_health_публично_минимален(monkeypatch):
    monkeypatch.setattr(server, "_load_clients", lambda: [{"name": "Synthetic owner"}])
    client = raw_client()
    assert client.get("/api/clients").status_code == 401
    response = client.get("/api/health")
    assert response.get_json() == {"service": "jarvis", "status": "running"}
    assert "Synthetic" not in response.get_data(as_text=True)
    assert client.get("/api/clients", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_только_верхнеуровневая_навигация_выдаёт_cookie_и_токен():
    client = raw_client()
    assert client.get("/").status_code == 403
    assert client.get("/", headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "cross-site"}).status_code == 403
    response = navigate(client)
    assert response.status_code == 200
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert response.headers["Cache-Control"] == "no-store"
    assert server.app.config["JARVIS_API_TOKEN"] in response.get_data(as_text=True)
    assert client.get("/api/clients").status_code == 401, "cookie alone is insufficient"
    assert client.get("/api/clients", headers={"X-Jarvis-Token": server.app.config["JARVIS_API_TOKEN"]}).status_code == 200


@pytest.mark.parametrize("origin", ["null", "http://127.0.0.1:5051", "http://localhost:5050", "https://127.0.0.1:5050", "http://127.0.0.1:5050/path"])
def test_иной_origin_отклоняется_даже_с_валидным_токеном(origin):
    client = server.app.test_client()
    assert client.post("/api/actions", json={"kind": "clear_chat"}, headers={"Origin": origin}).status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:5051", "127.0.0.1", "attacker.invalid:5050", "evil@127.0.0.1:5050", "127.0.0.1:5050/path"])
def test_чужой_host_и_порт_не_открывает_api(host):
    assert server.app.test_client().get("/api/clients", headers={"Host": host}).status_code == 400


def test_браузерная_запись_требует_подтверждённый_источник():
    client = raw_client()
    navigate(client)
    token = {"X-Jarvis-Token": server.app.config["JARVIS_API_TOKEN"]}
    assert client.post("/api/actions", json={"kind": "clear_chat"}, headers=token).status_code == 403
    valid = {**token, "Origin": "http://127.0.0.1:5050", "Sec-Fetch-Site": "same-origin"}
    assert client.post("/api/actions", json={"kind": "clear_chat"}, headers=valid).status_code == 201


def test_редактор_не_меняет_код_зависимости_и_память(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BASE", str(tmp_path))
    for name in ("main.py", "requirements.txt", "pamyat.json"):
        target = tmp_path / name
        target.write_text("ORIGINAL")
        response = server.app.test_client().post("/api/file", json={"name": name, "content": "REPLACED"})
        assert response.status_code == 403
        assert target.read_text() == "ORIGINAL"


def test_разговоры_сохраняют_одноимённый_оригинал_и_не_дублируют_повтор(tmp_path, monkeypatch):
    monkeypatch.setattr(server.conversations, "CONVERSATIONS_DIR", str(tmp_path))
    class Thread:
        def __init__(self, **kwargs): pass
        def start(self): pass
    monkeypatch.setattr(server.threading, "Thread", Thread)
    client = server.app.test_client()
    def upload(content):
        return client.post("/api/conversations/upload", data={"file": (BytesIO(content), "same.txt")}).get_json()
    first, second, repeated = upload(b"first"), upload(b"second"), upload(b"first")
    assert first["name"] != second["name"]
    assert (tmp_path / first["name"]).read_bytes() == b"first"
    assert (tmp_path / second["name"]).read_bytes() == b"second"
    assert repeated["duplicate"] is True and repeated["processing"] is False
    assert len(list(tmp_path.iterdir())) == 2
    response = client.post("/api/conversations/upload", data={"file": (BytesIO(b"long-name"), "Скриншот" * 50 + ".txt")})
    assert response.status_code == 200
    assert len(response.get_json()["name"].encode("utf-8")) <= 255


def test_загрузка_ограничена_до_записи_и_изображение_проверяется(tmp_path, monkeypatch):
    monkeypatch.setattr(server.conversations, "CONVERSATIONS_DIR", str(tmp_path))
    monkeypatch.setattr(server, "CONVERSATION_UPLOAD_BYTES", 5)
    client = server.app.test_client()
    assert client.post("/api/conversations/upload", data={"file": (BytesIO(b"123456"), "large.txt")}).status_code == 413
    assert list(tmp_path.iterdir()) == []
    assert client.post("/api/conversations/upload", data={"file": (BytesIO(b"{}"), ".обработано.json")}).status_code == 415
    import screenshots
    monkeypatch.setattr(screenshots, "SCREENSHOTS_DIR", str(tmp_path))
    assert client.post("/api/screenshot/upload", data={"file": (BytesIO(b"not an image"), "image.png")}).status_code == 415
    assert list(tmp_path.iterdir()) == []


def test_oauth_отмена_не_выдаёт_сессию_и_не_блокирует_возврат():
    client = raw_client()
    response = client.get("/?state=synthetic&error=access_denied", headers={
        "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "cross-site",
    })
    assert response.status_code == 200
    assert "Подключение календаря отменено" in response.get_data(as_text=True)
    assert "Set-Cookie" not in response.headers
    assert server.app.config["JARVIS_API_TOKEN"] not in response.get_data(as_text=True)


def test_выгрузка_только_same_origin_и_не_через_symlink(tmp_path, monkeypatch):
    import export_clients
    root = tmp_path / "exports"
    root.mkdir()
    (root / "safe.xlsx").write_bytes(b"synthetic")
    secret = tmp_path / "outside.xlsx"
    secret.write_bytes(b"outside")
    (root / "escape.xlsx").symlink_to(secret)
    monkeypatch.setattr(export_clients, "EXPORT_DIR", str(root))
    client = raw_client()
    navigate(client)
    assert client.get("/api/clients/export/file/safe.xlsx").status_code == 401
    metadata = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "document"}
    assert client.get("/api/clients/export/file/safe.xlsx", headers=metadata).data == b"synthetic"
    assert client.get("/api/clients/export/file/escape.xlsx", headers=metadata).status_code == 403
    assert client.get("/api/clients/export/file/safe.xlsx", headers={**metadata, "Sec-Fetch-Dest": "iframe"}).status_code == 401


def test_остановка_компонентов_предшествует_выходу_и_идемпотентна(monkeypatch):
    import sys
    import threading
    from types import SimpleNamespace
    events = []
    monkeypatch.setattr(server, "_shutdown_lock", threading.Lock())
    monkeypatch.setattr(server, "_shutdown_done", threading.Event())
    monkeypatch.setitem(sys.modules, "mcp_client", SimpleNamespace(
        stop_all_for_exit=lambda timeout: events.append("kill_children"),
        shutdown=lambda: events.append("mcp_cleanup"),
    ))
    monkeypatch.setitem(sys.modules, "telegram_bot", SimpleNamespace(stop_bot=lambda: events.append("telegram")))
    monkeypatch.setitem(sys.modules, "embedded_model", SimpleNamespace(unload=lambda force: events.append("unload")))
    monkeypatch.setattr(server.os, "_exit", lambda code: events.append("exit"))
    server._exit_runtime()
    server._shutdown_runtime()
    assert events[0] == "kill_children"
    assert events[-1] == "exit"
    assert events.count("kill_children") == events.count("mcp_cleanup") == 1
