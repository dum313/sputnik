# -*- coding: utf-8 -*-
"""Человекочитаемый прогресс загрузки шардированной MLX-модели."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Dict


def model_download_progress(model_dir: str) -> Dict[str, float]:
    path = Path(model_dir)
    index_path = path / "model.safetensors.index.json"
    total = 0
    shards: set[str] = set()
    try:
        with index_path.open("r", encoding="utf-8") as stream:
            index = json.load(stream)
        total = int(index.get("metadata", {}).get("total_size", 0))
        shards = set(index.get("weight_map", {}).values())
    except FileNotFoundError:
        # Для первого захода после старта загрузки JSON-индекса ещё нет, но
        # уже есть локальные файлы шардов/инкрементов. Показываем это как
        # "скачано", но без оценочного total.
        shards = set()
    except (OSError, ValueError, TypeError):
        # Если индекс повреждён, лучше не падать, а показать максимально
        # безопасный статус: уже есть локальные байты + инкременты.
        shards = set()

    if shards:
        completed = sum(
            (path / shard).stat().st_size
            for shard in shards
            if (path / shard).is_file()
        )
    else:
        # Fallback для частично скачанного состояния до генерации index.json:
        # считаем все готовые файлы весов в директории модели.
        completed = sum(
            candidate.stat().st_size
            for candidate in path.glob("*.safetensors")
            if candidate.is_file()
        )

    # После прерванного hf download могут остаться несколько временных копий
    # одного шарда. Для прогресса берём только самую свежую на каждый cache key.
    latest: dict[str, Path] = {}
    cache = path / ".cache" / "huggingface" / "download"
    if cache.is_dir():
        for incomplete in cache.glob("*.incomplete"):
            key = incomplete.name.split(".", 1)[0]
            previous = latest.get(key)
            if previous is None or incomplete.stat().st_mtime > previous.stat().st_mtime:
                latest[key] = incomplete
    downloaded = completed + sum(item.stat().st_size for item in latest.values())
    if total:
        downloaded = min(downloaded, total)
        percent = int(downloaded * 100 / total)
    else:
        percent = 0

    return {
        "downloaded": downloaded,
        "total": total,
        "percent": percent,
    }


def format_progress(model_dir: str) -> str:
    progress = model_download_progress(model_dir)
    if not progress["total"]:
        return (
            f"Скачано: {progress['downloaded'] / 1e9:.1f} ГБ · "
            "ожидаем размер модели"
        )
    return (
        f"Скачано: {progress['downloaded'] / 1e9:.1f} / "
        f"{progress['total'] / 1e9:.1f} ГБ ({progress['percent']}%)"
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Использование: python model_progress.py ПАПКА_МОДЕЛИ")
    print(format_progress(os.path.abspath(sys.argv[1])))
