# -*- coding: utf-8 -*-
"""Экономный режим MLX не держит веса в памяти без необходимости."""

import time

import embedded_model


def test_idle_unload_releases_model_and_mlx_cache(monkeypatch):
    cleared = []
    monkeypatch.setattr(embedded_model, "_model", object())
    monkeypatch.setattr(embedded_model, "_tokenizer", object())
    monkeypatch.setattr(embedded_model, "_active_requests", 0)
    monkeypatch.setattr(
        embedded_model, "_last_used_monotonic", time.monotonic() - 10,
    )
    monkeypatch.setattr(embedded_model, "IDLE_UNLOAD_SECONDS", 1)
    monkeypatch.setattr(embedded_model, "_unload_timer", None)
    monkeypatch.setattr(
        embedded_model, "_clear_mlx_cache", lambda: cleared.append(True),
    )

    assert embedded_model.unload() is True
    assert embedded_model._model is None
    assert embedded_model._tokenizer is None
    assert cleared == [True]


def test_model_is_never_unloaded_during_active_request(monkeypatch):
    model = object()
    monkeypatch.setattr(embedded_model, "_model", model)
    monkeypatch.setattr(embedded_model, "_tokenizer", object())
    monkeypatch.setattr(embedded_model, "_active_requests", 1)
    monkeypatch.setattr(embedded_model, "_unload_timer", None)

    assert embedded_model.unload(force=True) is False
    assert embedded_model._model is model


def test_default_memory_mode_is_lazy_and_bounded():
    assert embedded_model.WARMUP_ENABLED is False
    assert embedded_model.IDLE_UNLOAD_SECONDS >= 0
    assert embedded_model.CACHE_LIMIT_MB >= 0
    assert "4bit" in embedded_model.DEFAULT_MODEL.lower()
