# -*- coding: utf-8 -*-
"""Локальный режим запрещает облачный вызов до SDK и сохранённого клиента."""

import builtins
import sys
from types import SimpleNamespace

import pytest

import config
import models


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_offline_query_rejects_cloud_before_dispatch_even_with_keys(monkeypatch, provider):
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic-key")
    monkeypatch.setattr(models, "_query_openai", lambda *a, **k: pytest.fail("cloud dispatched"))
    monkeypatch.setattr(models, "_query_anthropic", lambda *a, **k: pytest.fail("cloud dispatched"))
    monkeypatch.setattr(models, "_query_local", lambda *a, **k: pytest.fail("provider silently changed"))

    with pytest.raises(PermissionError, match="Облачные модели запрещены в локальном режиме"):
        models.query_agent(provider, "synthetic-model", "role", "synthetic request")


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("cached", [False, True])
def test_offline_factory_rejects_cloud_before_import_or_cached_client(monkeypatch, provider, cached):
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic-key")
    monkeypatch.setattr(models, f"_{provider}_client", object() if cached else None)
    original_import = builtins.__import__

    def importing(name, *args, **kwargs):
        if name in {"openai", "anthropic"}:
            pytest.fail("cloud SDK imported")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", importing)
    with pytest.raises(PermissionError, match="Облачные модели запрещены в локальном режиме"):
        getattr(models, f"get_{provider}_client")()


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_cloud_mode_keeps_requested_provider_and_model(monkeypatch, provider):
    monkeypatch.setattr(config, "MODE", "cloud")
    calls = []

    def request(model, role, task, web_search):
        calls.append((model, task, web_search))
        return "synthetic answer"

    monkeypatch.setattr(models, f"_query_{provider}", request)
    assert models.query_agent(provider, "chosen-model", "role", "synthetic request") == "synthetic answer"
    assert calls == [("chosen-model", "synthetic request", False)]


@pytest.mark.parametrize("provider,class_name", [("openai", "OpenAI"), ("anthropic", "Anthropic")])
def test_cloud_mode_factory_still_initializes_and_reuses_client(monkeypatch, provider, class_name):
    monkeypatch.setattr(config, "MODE", "cloud")
    monkeypatch.setattr(models, f"_{provider}_client", None)
    constructed = []
    client = object()

    def constructor():
        constructed.append(True)
        return client

    monkeypatch.setitem(sys.modules, provider, SimpleNamespace(**{class_name: constructor}))
    factory = getattr(models, f"get_{provider}_client")
    assert factory() is client
    assert factory() is client
    assert constructed == [True]


def test_offline_local_query_remains_valid_without_provider_switch(monkeypatch):
    monkeypatch.setattr(config, "MODE", "offline")
    calls = []

    def local(model, role, task, web_search):
        calls.append((model, task, web_search))
        return "local answer"

    monkeypatch.setattr(models, "_query_local", local)
    assert models.query_agent("local", "local-model", "role", "synthetic request") == "local answer"
    assert calls == [("local-model", "synthetic request", False)]


def test_offline_local_client_can_use_openai_compatible_sdk(monkeypatch):
    """Запрещены облачные клиенты, а SDK OpenAI по loopback остаётся доступен."""
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setattr(config, "LOCAL_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(models, "_local_client", None)
    monkeypatch.setattr(models, "_local_http_client", lambda: None)
    calls = []
    client = object()

    def constructor(**kwargs):
        calls.append(kwargs)
        return client

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=constructor))
    assert models.get_local_client() is client
    assert calls[0]["base_url"] == "http://127.0.0.1:9/v1"
    assert calls[0]["api_key"] == "lm-studio"
