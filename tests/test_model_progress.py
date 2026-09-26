# -*- coding: utf-8 -*-
"""Тесты понятного индикатора загрузки модели."""

import json
import os

from model_progress import format_progress, model_download_progress


def test_progress_uses_latest_partial_file_per_shard(tmp_path):
    (tmp_path / "model.safetensors.index.json").write_text(
        json.dumps({
            "metadata": {"total_size": 1000},
            "weight_map": {
                "a": "model-1.safetensors",
                "b": "model-2.safetensors",
            },
        }),
        encoding="utf-8",
    )
    cache = tmp_path / ".cache" / "huggingface" / "download"
    cache.mkdir(parents=True)
    old = cache / "first.hash.old.incomplete"
    new = cache / "first.hash.new.incomplete"
    second = cache / "second.hash.new.incomplete"
    old.write_bytes(b"x" * 400)
    new.write_bytes(b"x" * 250)
    second.write_bytes(b"x" * 300)
    os.utime(old, (1, 1))

    progress = model_download_progress(str(tmp_path))

    assert progress == {"downloaded": 550, "total": 1000, "percent": 55}
    assert format_progress(str(tmp_path)).endswith("(55%)")


def test_progress_without_index_uses_fallback_size(tmp_path):
    (tmp_path / "model-1.safetensors").write_bytes(b"x" * 180)
    (tmp_path / "model-2.safetensors").write_bytes(b"x" * 220)
    (tmp_path / ".cache" / "huggingface" / "download").mkdir(parents=True)

    (tmp_path / ".cache" / "huggingface" / "download" / "first.incomplete").write_bytes(
        b"x" * 90
    )

    progress = model_download_progress(str(tmp_path))

    assert progress["total"] == 0
    assert progress["downloaded"] == 490
    assert progress["percent"] == 0
    assert format_progress(str(tmp_path)).endswith("ожидаем размер модели")
