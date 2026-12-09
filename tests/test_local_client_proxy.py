# -*- coding: utf-8 -*-
"""Локальная модель не должна ходить через прокси.

Предыстория. 7–8 августа 2026 в `errors.log` набралось 504 записи
«Using SOCKS proxy, but the 'socksio' package is not installed»: httpx
по умолчанию читает окружение и отправлял запрос на 127.0.0.1 через
SOCKS-прокси из ALL_PROXY. Запрос падал ImportError'ом ещё до отправки,
а снаружи это выглядело как «модель недоступна».
"""

import sys
from types import SimpleNamespace

import config
import models


class _ПоддельныйHttpx:
    """Минимальный httpx: помнит, с какими параметрами создали Client."""

    def __init__(self):
        self.создан_с = None

    def Client(self, **kwargs):  # noqa: N802 — имя как в httpx
        self.создан_с = kwargs
        return SimpleNamespace(**kwargs)


def _подставить_httpx(monkeypatch, поддельный):
    monkeypatch.setitem(sys.modules, "httpx", поддельный)


def test_локальный_клиент_не_читает_прокси_из_окружения(monkeypatch):
    """Запрос на localhost идёт напрямую, даже если задан ALL_PROXY."""
    monkeypatch.setenv("ALL_PROXY", "socks5h://localhost:1080")
    поддельный = _ПоддельныйHttpx()
    _подставить_httpx(monkeypatch, поддельный)

    клиент = models._local_http_client()

    assert поддельный.создан_с == {"trust_env": False}
    assert клиент.trust_env is False


def test_локальный_клиент_передаётся_в_openai(monkeypatch):
    """http_client с trust_env=False доходит до конструктора OpenAI."""
    поддельный = _ПоддельныйHttpx()
    _подставить_httpx(monkeypatch, поддельный)
    захвачено = {}

    class _ПоддельныйOpenAI:
        def __init__(self, **kwargs):
            захвачено.update(kwargs)

    monkeypatch.setitem(
        sys.modules, "openai", SimpleNamespace(OpenAI=_ПоддельныйOpenAI))
    monkeypatch.setattr(models, "_local_client", None)

    models.get_local_client()

    assert захвачено["http_client"].trust_env is False
    assert захвачено["max_retries"] == 0


def test_без_httpx_клиент_всё_равно_создаётся(monkeypatch):
    """Отсутствие httpx не должно ломать запуск — только предупреждение."""
    monkeypatch.setitem(sys.modules, "httpx", None)
    предупреждения = []
    monkeypatch.setattr(
        models.log_module, "log_warning",
        lambda msg, *a, **k: предупреждения.append(msg))

    assert models._local_http_client() is None
    assert предупреждения, "молчаливый откат к прокси недопустим"


def test_облачным_клиентам_прокси_не_запрещён(monkeypatch):
    """Правка касается только localhost: OpenAI и Anthropic в интернете,
    и прокси им может быть нужен. Проверяем, что их не тронули."""
    monkeypatch.setattr(config, "MODE", "cloud")
    захвачено = {}

    class _ПоддельныйOpenAI:
        def __init__(self, **kwargs):
            захвачено.update(kwargs)

    monkeypatch.setitem(
        sys.modules, "openai", SimpleNamespace(OpenAI=_ПоддельныйOpenAI))
    monkeypatch.setattr(models, "_openai_client", None)

    models.get_openai_client()

    assert "http_client" not in захвачено
