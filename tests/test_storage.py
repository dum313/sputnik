# -*- coding: utf-8 -*-
"""Проверки атомарного JSON-хранилища."""

import json
import multiprocessing
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from storage import (
    append_jsonl,
    append_text_once,
    load_json,
    load_jsonl,
    mutate_json,
    mutate_jsonl,
    save_json,
)


def test_save_json_leaves_complete_file_and_no_temporary_files(tmp_path):
    path = tmp_path / "data.json"
    save_json(path, {"items": [{"id": 1, "text": "готово"}]})

    assert json.loads(path.read_text(encoding="utf-8"))["items"][0]["text"] == "готово"
    assert list(tmp_path.glob(".data.json.*.tmp")) == []


def test_concurrent_read_modify_write_does_not_lose_updates(tmp_path):
    path = tmp_path / "counter.json"

    def increment(_index):
        def update(data):
            data["value"] += 1

        mutate_json(path, {"value": 0}, update)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(increment, range(100)))

    assert load_json(path, {"value": -1}) == {"value": 100}


def test_запись_через_символическую_ссылку_сохраняет_единое_хранилище(tmp_path):
    path = tmp_path / "real.json"
    alias = tmp_path / "alias.json"
    save_json(path, {"value": 0})
    alias.symlink_to(path)
    for target in (alias, path, alias):
        mutate_json(target, {}, lambda data: data.update(value=data["value"] + 1))
    assert alias.is_symlink()
    assert load_json(path, {}) == {"value": 3}
    assert load_json(alias, {}) == {"value": 3}


def test_mutation_does_not_overwrite_corrupted_json(tmp_path):
    path = tmp_path / "important.json"
    original = '{"unfinished":'
    path.write_text(original, encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        mutate_json(path, {}, lambda data: data.update({"new": True}))

    assert path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("original", [b'{"id":1}\n{"broken":', b'{"text":"\xff"}\n'])
def test_jsonl_mutation_сохраняет_повреждённый_оригинал(tmp_path, original):
    path = tmp_path / "journal.jsonl"
    path.write_bytes(original)
    with pytest.raises((json.JSONDecodeError, UnicodeDecodeError)):
        mutate_jsonl(path, lambda entries: entries.append({"id": 2}))
    assert path.read_bytes() == original


def _increment_in_process(path, iterations):
    def increment(data):
        previous = data["value"]
        time.sleep(0.001)  # расширяет настоящее межпроцессное окно RMW
        data["value"] = previous + 1
    for _ in range(iterations):
        mutate_json(path, {"value": 0}, increment)


def test_json_rmw_не_теряет_обновления_между_процессами(tmp_path):
    path = tmp_path / "counter.json"
    processes = [multiprocessing.get_context("spawn").Process(
        target=_increment_in_process, args=(str(path), 20),
    ) for _ in range(4)]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
    assert load_json(path, {})["value"] == 80


def test_concurrent_jsonl_appends_do_not_lose_records(tmp_path):
    path = tmp_path / "events.jsonl"

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda index: append_jsonl(path, {"id": index}), range(100)))

    assert {item["id"] for item in load_jsonl(path)} == set(range(100))


def test_jsonl_mutation_and_append_share_one_lock(tmp_path):
    path = tmp_path / "experience.jsonl"
    append_jsonl(path, {"id": 1})

    def mark_last():
        def update(items):
            items[-1]["marked"] = True
        mutate_jsonl(path, update)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda fn: fn(), [mark_last, lambda: append_jsonl(path, {"id": 2})]))

    items = load_jsonl(path)
    assert len(items) == 2
    assert {item["id"] for item in items} == {1, 2}
    assert any(item.get("marked") for item in items)


def test_append_text_once_под_гонкой_дописывает_ровно_один_раз(tmp_path):
    """АУДИТ-КОДА-2026-08-23.md, DIA-04: раньше проверка "маркер уже есть?"
    и сама запись были раздельными вызовами без единого лока — 20
    одновременных вызовов с одним и тем же marker все видели его
    отсутствующим и все дописывали, дублируя текст. append_text_once()
    делает проверку и запись под одним и тем же захватом лока."""
    path = tmp_path / "личная-память.md"
    marker = "<!-- diary-run:одна-и-та-же-запись -->"

    def attempt(_index):
        return append_text_once(path, marker, f"- факт\n{marker}\n")

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))

    assert sum(1 for r in results if r) == 1, "marker должен дать ровно одну успешную запись"
    content = path.read_text(encoding="utf-8")
    assert content.count(marker) == 1, f"marker продублирован: {content.count(marker)} раз"
    assert content.count("- факт") == 1
