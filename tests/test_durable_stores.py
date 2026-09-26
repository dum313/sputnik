# -*- coding: utf-8 -*-
"""durable_stores.py — единый реестр хранилищ и их restore-валидаторы
(АУДИТ-КОДА-2026-08-21.md, DATA-03)."""

import json
import os
import sqlite3

import pytest

import db
import durable_stores
import первое_касание as touch


# ---------- сам реестр ----------

def test_пути_в_реестре_уникальны():
    paths = [store.path for store in durable_stores.REGISTRY]
    assert len(paths) == len(set(paths))


def test_ровно_одно_sqlite_хранилище():
    assert len(durable_stores.sqlite_stores()) == 1
    assert durable_stores.sqlite_stores()[0].path == "data/jarvis.db"


def test_обязательные_хранилища_не_пусты():
    required = durable_stores.required_stores()
    assert required
    assert {s.path for s in required} >= {
        "data/jarvis.db",
        "data/первое-касание.json",
        "data/первое-касание.json.key",
    }


def test_ранее_отсутствовавшие_хранилища_теперь_в_реестре():
    """До этого реестра эти три пути не бэкапились вовсе — см. журнал."""
    paths = {store.path for store in durable_stores.REGISTRY}
    assert "data/архив-разговоров.jsonl" in paths
    assert "data/diary" in paths
    assert "data/whatsapp-webhook-state.json" in paths


def test_секретные_хранилища_не_помечены_как_пиновые_одновременно_неверно():
    """Просто sanity: у каждого хранилища kind — из известного набора."""
    for store in durable_stores.REGISTRY:
        assert store.kind in ("sqlite", "json", "jsonl", "directory", "text")


# ---------- _validate_sqlite ----------

@pytest.fixture
def restore_root_с_бд(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "src" / "data" / "jarvis.db"))
    db.reset_connection()
    db.get_connection()  # прогнать миграции, создать файл
    db.reset_connection()

    root = tmp_path / "restored"
    (root / "data").mkdir(parents=True)
    import shutil
    shutil.copy(str(tmp_path / "src" / "data" / "jarvis.db"), str(root / "data" / "jarvis.db"))
    return root


def test_валидная_восстановленная_бд_проходит(restore_root_с_бд):
    assert durable_stores._validate_sqlite(str(restore_root_с_бд)) is None


def test_отсутствующая_бд_не_ошибка_валидатора(tmp_path):
    """Отсутствие в архиве — забота _target_missing() в backup.py, не этого
    валидатора: он проверяет целостность того, что реально восстановилось."""
    root = tmp_path / "restored"
    root.mkdir()
    assert durable_stores._validate_sqlite(str(root)) is None


def test_повреждённая_бд_отклоняется(tmp_path):
    root = tmp_path / "restored"
    (root / "data").mkdir(parents=True)
    (root / "data" / "jarvis.db").write_bytes(b"not a real sqlite file, just garbage bytes here")
    problem = durable_stores._validate_sqlite(str(root))
    assert problem is not None and "повреждена" in problem


def test_бд_с_неизвестной_будущей_миграцией_отклоняется(restore_root_с_бд):
    """Бэкап от более новой версии кода — миграция, которую текущий db.py
    не знает. Восстанавливать его вслепую в старый код нечестно."""
    path = str(restore_root_с_бд / "data" / "jarvis.db")
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (999, datetime('now'))"
        )
        conn.commit()
    finally:
        conn.close()
    problem = durable_stores._validate_sqlite(str(restore_root_с_бд))
    assert problem is not None and "999" in problem


# ---------- _validate_first_touch_key_consistency ----------

def _записать_первое_касание(root, *, версия_данные, ключ, check):
    store_dir = root / "data"
    store_dir.mkdir(parents=True, exist_ok=True)
    store_path = store_dir / "первое-касание.json"
    store_path.write_text(json.dumps(версия_данные, ensure_ascii=False), encoding="utf-8")
    if ключ is not None:
        (store_dir / "первое-касание.json.key").write_text(ключ, encoding="utf-8")
    if check is not None:
        (store_dir / "первое-касание.json.key.check").write_text(check, encoding="utf-8")
    return store_path


def test_нет_политики_нет_проверки_даже_без_ключа(tmp_path):
    _записать_первое_касание(
        tmp_path, версия_данные={"version": 4, "records": [], "suppressions": {},
                                 "address_suppressions": {}, "consents": {},
                                 "processed_inbound": {}},
        ключ=None, check=None,
    )
    assert durable_stores._validate_first_touch_key_consistency(str(tmp_path)) is None


def test_есть_stop_но_ключ_отсутствует_отклоняется(tmp_path):
    """АУДИТ-КОДА-2026-08-21.md, DATA-01: STOP-лист без ключа — тихая потеря
    защиты «не связываться», а не безобидное отсутствие файла."""
    _записать_первое_касание(
        tmp_path,
        версия_данные={"version": 4, "records": [], "suppressions": {"x": {"at": "now"}},
                       "address_suppressions": {}, "consents": {}, "processed_inbound": {}},
        ключ=None, check=None,
    )
    problem = durable_stores._validate_first_touch_key_consistency(str(tmp_path))
    assert problem is not None and "ключ" in problem.lower()


def test_ключ_согласован_с_check_проходит(tmp_path):
    ключ = "a" * 64
    check = touch._key_check_value(ключ)
    _записать_первое_касание(
        tmp_path,
        версия_данные={"version": 4, "records": [], "suppressions": {"x": {"at": "now"}},
                       "address_suppressions": {}, "consents": {}, "processed_inbound": {}},
        ключ=ключ, check=check,
    )
    assert durable_stores._validate_first_touch_key_consistency(str(tmp_path)) is None


def test_ключ_не_совпадает_с_check_отклоняется(tmp_path):
    """Похоже на восстановление не того ключа из другого бэкапа."""
    _записать_первое_касание(
        tmp_path,
        версия_данные={"version": 4, "records": [], "suppressions": {"x": {"at": "now"}},
                       "address_suppressions": {}, "consents": {}, "processed_inbound": {}},
        ключ="a" * 64, check=touch._key_check_value("b" * 64),
    )
    problem = durable_stores._validate_first_touch_key_consistency(str(tmp_path))
    assert problem is not None and "не совпадает" in problem
