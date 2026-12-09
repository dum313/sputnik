# -*- coding: utf-8 -*-
"""Параллельные запросы к встроенной MLX-модели выполняются безопасно."""

import sys
import threading
import time
from types import ModuleType

import embedded_model


def test_chat_serializes_template_and_generation_but_not_model_load(monkeypatch):
    """Лок охватывает tokenizer+generate, но не ленивую загрузку модели."""
    load_barrier = threading.Barrier(2)
    state_lock = threading.Lock()
    active = 0
    max_active = 0

    def enter_shared_mlx_state():
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.02)
        with state_lock:
            active -= 1

    class FakeTokenizer:
        chat_template = "template"

        def apply_chat_template(self, messages, **_kwargs):
            enter_shared_mlx_state()
            return messages[-1]["content"]

    tokenizer = FakeTokenizer()

    def fake_load():
        # Если generation-lock ошибочно охватит _load(), второй поток сюда
        # не войдёт и barrier выявит взаимную блокировку.
        load_barrier.wait(timeout=1)
        return object(), tokenizer

    fake_mlx_lm = ModuleType("mlx_lm")

    def fake_generate(_model, _tokenizer, *, prompt, **_kwargs):
        enter_shared_mlx_state()
        return f" answer:{prompt} "

    fake_mlx_lm.generate = fake_generate
    monkeypatch.setitem(sys.modules, "mlx_lm", fake_mlx_lm)
    monkeypatch.setattr(embedded_model, "_load", fake_load)
    # Здесь проверяется сериализация поддельного tokenizer/generate;
    # настоящий Metal-кэш не нужен и недоступен в headless-песочнице.
    monkeypatch.setattr(embedded_model, "_clear_mlx_cache", lambda: None)

    start_barrier = threading.Barrier(3)
    results = []
    errors = []

    def worker(number):
        try:
            start_barrier.wait(timeout=1)
            results.append(
                embedded_model.chat(
                    [{"role": "user", "content": str(number)}],
                    max_tokens=5,
                )
            )
        except Exception as exc:  # pragma: no cover - сообщение полезно при сбое
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(number,))
        for number in (1, 2)
    ]
    for thread in threads:
        thread.start()
    start_barrier.wait(timeout=1)
    for thread in threads:
        thread.join(timeout=2)

    assert all(not thread.is_alive() for thread in threads)
    assert errors == []
    assert sorted(results) == ["answer:1", "answer:2"]
    assert max_active == 1
