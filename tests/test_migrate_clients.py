# -*- coding: utf-8 -*-
"""migrate_clients.py: klienty.json -> repo_clients.import_from_json -> SQLite.

Тонкий CLI-фасад над уже протестированной repo_clients.import_from_json —
здесь проверяется именно обвязка: dry-run, backup, отчёт до/после, реакция
на повреждённый источник. Все данные — временные фикстуры, не klienty.json."""

import json

import pytest

import backup
import db
import migrate_clients
import repo_clients


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def _write_source(tmp_path, items):
    path = tmp_path / "klienty.json"
    path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    return path


def test_пустая_база_импортирует_все_записи_из_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup, "make_backup", lambda: "/tmp/fake-backup.zip")
    source = _write_source(tmp_path, [
        {"name": "А", "phone": "+79990001111", "stage": "Новый"},
        {"name": "Б", "phone": "+79990002222", "stage": "Показ"},
    ])
    rc = migrate_clients.main(["--source", str(source)])
    assert rc == 0
    assert len(repo_clients.list_clients()) == 2
    out = capsys.readouterr().out
    assert "clients до = 0" in out
    assert "clients после = 2" in out
    assert "импортировано = 2" in out


def test_повторный_запуск_не_создаёт_дублей(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "make_backup", lambda: "/tmp/fake-backup.zip")
    source = _write_source(tmp_path, [
        {"name": "А", "phone": "+79990001111"},
        {"name": "Без телефона", "phone": "Не уточнено", "note": "#68645769 · текст"},
    ])
    rc1 = migrate_clients.main(["--source", str(source)])
    assert rc1 == 0
    assert len(repo_clients.list_clients()) == 2

    rc2 = migrate_clients.main(["--source", str(source)])
    assert rc2 == 0
    assert len(repo_clients.list_clients()) == 2


def test_dry_run_ничего_не_пишет_в_базу(tmp_path, monkeypatch, capsys):
    make_backup_calls = []
    monkeypatch.setattr(backup, "make_backup", lambda: make_backup_calls.append(1))
    source = _write_source(tmp_path, [
        {"name": "А", "phone": "+79990001111"},
        {"name": "Б", "phone": "+79990002222"},
    ])
    rc = migrate_clients.main(["--source", str(source), "--dry-run"])
    assert rc == 0
    assert len(repo_clients.list_clients()) == 0
    assert make_backup_calls == []  # dry-run не должен трогать backup вообще
    out = capsys.readouterr().out
    assert "DRY-RUN" in out
    assert "было бы импортировано = 2" in out


def test_dry_run_отражает_уже_присутствующие_записи(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup, "make_backup", lambda: "/tmp/fake-backup.zip")
    source = _write_source(tmp_path, [{"name": "А", "phone": "+79990001111"}])
    migrate_clients.main(["--source", str(source)])  # реальный первый импорт

    rc = migrate_clients.main(["--source", str(source), "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "было бы импортировано = 0" in out
    assert "уже присутствуют" in out


def test_реальный_запуск_предупреждает_о_записях_без_ключа_дедупликации(tmp_path, monkeypatch, capsys):
    """АУДИТ-КОДА-2026-08-23.md, MIG-03: без телефона и без note-токена
    import_from_json не может опознать повтор — раньше об этом предупреждал
    только --dry-run, а на реальном прогоне (том, что правда пишет в базу)
    риск был молчаливым."""
    monkeypatch.setattr(backup, "make_backup", lambda: "/tmp/fake-backup.zip")
    source = _write_source(tmp_path, [
        {"name": "А", "phone": "+79990001111"},
        {"name": "Без телефона и токена", "phone": "Не уточнено", "note": "просто текст"},
    ])
    rc = migrate_clients.main(["--source", str(source)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "без ключа дедупликации" in out
    assert "= 1" in out


def test_битый_json_source_прерывает_запуск_а_не_маскируется(tmp_path):
    source = tmp_path / "klienty.json"
    source.write_text("{не валидный json", encoding="utf-8")
    with pytest.raises(Exception):
        migrate_clients.main(["--source", str(source)])
    assert len(repo_clients.list_clients()) == 0


def test_source_не_json_массив_возвращает_ошибку_а_не_падает_молча(tmp_path, capsys):
    source = tmp_path / "klienty.json"
    source.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    rc = migrate_clients.main(["--source", str(source)])
    assert rc == 1
    assert len(repo_clients.list_clients()) == 0


def test_no_backup_флаг_пропускает_backup_make_backup(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(backup, "make_backup", lambda: calls.append(1))
    source = _write_source(tmp_path, [{"name": "А", "phone": "+79990001111"}])
    rc = migrate_clients.main(["--source", str(source), "--no-backup"])
    assert rc == 0
    assert calls == []
    assert len(repo_clients.list_clients()) == 1


def test_без_no_backup_флага_backup_вызывается(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(backup, "make_backup", lambda: calls.append(1) or "/tmp/x.zip")
    source = _write_source(tmp_path, [{"name": "А", "phone": "+79990001111"}])
    migrate_clients.main(["--source", str(source)])
    assert len(calls) == 1


def test_klienty_json_не_изменяется_миграцией(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "make_backup", lambda: "/tmp/x.zip")
    source = _write_source(tmp_path, [{"name": "А", "phone": "+79990001111"}])
    before_bytes = source.read_bytes()
    migrate_clients.main(["--source", str(source)])
    assert source.read_bytes() == before_bytes
