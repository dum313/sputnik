# -*- coding: utf-8 -*-
"""Самопроверка при работе через LM Studio.

История: health проверял только встроенную MLX-модель и считал её
обязательной. После переключения на LM Studio (EMBEDDED_MODEL=0) встроенная
становилась «disabled», health навсегда отдавал 503, а лаунчер бесконечно
ждал зелёного статуса и не открывал Джарвиса.
"""

import http.server
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import system_health  # noqa: E402


# Что «загружено» в имитации LM Studio. Держим в изменяемом списке, а не
# в переменной класса: так состояние не протекает между тестами.
_LOADED: list = []


class _FakeLMStudio(http.server.BaseHTTPRequestHandler):

    def do_GET(self):
        if self.path.endswith("/models"):
            body = json.dumps({"data": list(_LOADED)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_lmstudio(monkeypatch):
    """Поднимаем имитацию LM Studio на свободном порту."""
    _LOADED.clear()
    server = http.server.HTTPServer(("127.0.0.1", 0), _FakeLMStudio)
    port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(system_health.config, "LOCAL_BASE_URL",
                        f"http://127.0.0.1:{port}/v1")
    yield server
    server.shutdown()
    server.server_close()
    _LOADED.clear()


def _model_component(base="."):
    data = system_health.collect(base)
    return [c for c in data["components"] if c["id"] == "model"][0], data


def test_lmstudio_ready_when_model_loaded(fake_lmstudio, monkeypatch):
    monkeypatch.setattr(system_health.embedded_model, "status",
                        lambda: {"enabled": False, "state": "disabled",
                                 "model": "mlx", "path": ""})
    _LOADED.append({"id": "qwen/qwen3.5-9b"})

    component, data = _model_component()
    assert component["state"] == "ready"
    assert "qwen/qwen3.5-9b" in component["detail"]
    assert data["ok"] is True, "health должен пропускать лаунчер"


def test_empty_lmstudio_does_not_block_workspace(fake_lmstudio, monkeypatch):
    """Пустой список моделей не мешает открыть кабинет и работать с задачами."""
    monkeypatch.setattr(system_health.embedded_model, "status",
                        lambda: {"enabled": False, "state": "disabled",
                                 "model": "mlx", "path": ""})
    _LOADED.clear()

    assert system_health.lmstudio_status()["state"] == "missing"

    component, data = _model_component()
    assert component["state"] == "missing"
    assert "список моделей пуст" in component["detail"]
    assert data["ok"] is True


def test_lmstudio_down_gives_clear_reason(monkeypatch):
    """LM Studio выключена — понятная причина вместо молчаливого 503."""
    monkeypatch.setattr(system_health.embedded_model, "status",
                        lambda: {"enabled": False, "state": "disabled",
                                 "model": "mlx", "path": ""})
    monkeypatch.setattr(system_health.config, "LOCAL_BASE_URL",
                        "http://127.0.0.1:59999/v1")   # никого нет

    component, data = _model_component()
    assert component["state"] == "error"
    assert "LM Studio не отвечает" in component["detail"]
    assert "Start Server" in component["detail"], "подсказка что делать"
    assert data["ok"] is True


def test_embedded_model_still_checked_when_enabled(monkeypatch):
    """Если встроенная включена — проверяем её, в LM Studio не лезем."""
    monkeypatch.setattr(system_health.embedded_model, "status",
                        lambda: {"enabled": True, "state": "ready",
                                 "model": "mlx-community/Qwen3.5-9B-4bit",
                                 "path": "/models/Qwen3.5-9B-4bit"})

    def _should_not_be_called(*a, **kw):
        raise AssertionError("при включённой встроенной LM Studio не опрашиваем")

    monkeypatch.setattr(system_health, "lmstudio_status", _should_not_be_called)

    component, _ = _model_component()
    assert component["state"] == "ready"
    assert "Qwen3.5-9B-4bit" in component["detail"]


def test_lmstudio_status_handles_bad_url(monkeypatch):
    monkeypatch.setattr(system_health.config, "LOCAL_BASE_URL", "")
    status = system_health.lmstudio_status()
    assert status["state"] == "error"
