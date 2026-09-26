# -*- coding: utf-8 -*-
"""Tests for LM Studio model discovery."""

import json
from types import SimpleNamespace

import config
import models


def test_embedded_model_requires_every_weight_shard(tmp_path):
    """Частичная загрузка 8-bit не должна вытеснить готовую 4-bit модель."""
    import embedded_model

    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "model.safetensors.index.json").write_text(
        json.dumps({
            "weight_map": {
                "layer.0": "model-00001-of-00002.safetensors",
                "layer.1": "model-00002-of-00002.safetensors",
            }
        }),
        encoding="utf-8",
    )
    (tmp_path / "model-00001-of-00002.safetensors").write_bytes(b"first")

    assert embedded_model._is_mlx_model_dir(str(tmp_path)) is False

    (tmp_path / "model-00002-of-00002.safetensors").write_bytes(b"second")
    assert embedded_model._is_mlx_model_dir(str(tmp_path)) is True


def test_resolve_gpt_oss_short_name_to_lm_studio_id(monkeypatch):
    """A short GPT-OSS name resolves to the full id returned by LM Studio."""
    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: SimpleNamespace(
                data=[SimpleNamespace(id="openai/gpt-oss-20b-GGUF")]
            )
        )
    )
    monkeypatch.setattr(models, "_local_client", fake_client)
    monkeypatch.setattr(models, "_local_model_id", None)
    monkeypatch.setattr(config, "MODEL_LOCAL", "gpt-oss-20b")

    assert models.resolve_local_model() == "openai/gpt-oss-20b-GGUF"


def test_resolve_legacy_local_model_when_one_model_is_loaded(monkeypatch):
    """The old local-model value remains compatible with one loaded model."""
    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: SimpleNamespace(
                data=[SimpleNamespace(id="some-loaded-model")]
            )
        )
    )
    monkeypatch.setattr(models, "_local_client", fake_client)
    monkeypatch.setattr(models, "_local_model_id", None)
    monkeypatch.setattr(config, "MODEL_LOCAL", "local-model")

    assert models.resolve_local_model() == "some-loaded-model"


def test_local_query_uses_resolved_model_id(monkeypatch):
    """Chat Completions receives the actual LM Studio model id."""
    import embedded_model
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]
        )

    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: SimpleNamespace(
                data=[SimpleNamespace(id="openai/gpt-oss-20b-GGUF")]
            )
        ),
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
    )
    monkeypatch.setattr(models, "_local_client", fake_client)
    monkeypatch.setattr(models, "_local_model_id", None)
    monkeypatch.setattr(config, "MODEL_LOCAL", "gpt-oss-20b")
    monkeypatch.setattr(embedded_model, "ENABLED", False)

    assert models._query_local("ignored-by-resolution", "role", "task") == "ok"
    assert captured["model"] == "openai/gpt-oss-20b-GGUF"
