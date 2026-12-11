# -*- coding: utf-8 -*-
"""Tests for backup module."""

import os
import shutil
import sqlite3
import stat
import zipfile

import pytest

import backup
import config
import db
import durable_stores
import repo_clients
import repo_goals
import первое_касание as touch


@pytest.fixture(autouse=True)
def backup_env(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "_BASE", str(tmp_path))
    monkeypatch.setattr(backup, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(backup, "KEEP", 3)
    # backup читает те же настроенные источники, что и приложение.
    # Фикстура должна переключать оба контракта, а не только backup._BASE.
    for env_name, relative in (
        ("FIRST_TOUCH_STORE_FILE", "data/первое-касание.json"),
        ("DIALOG_ARCHIVE_FILE", "data/архив-разговоров.jsonl"),
        ("CONVERSATIONS_DIR", "data/разговоры"),
        ("DAY_DISPATCHER_SETTINGS_FILE", "data/day_dispatcher_settings.json"),
        ("DAY_DISPATCHER_STATE_FILE", "data/day_dispatcher_state.json"),
        ("STYLE_EXAMPLES_DIR", "data/мои-сообщения"),
        ("CLIENTS_FILE", "klienty.json"),
        ("PRICES_FILE", "data/knowledge/цены.json"),
        ("PRICES_LINKS_FILE", "data/knowledge/ссылки-жк.txt"),
        ("CHAT_SUMMARY_FILE", "data/сжатая-история.json"),
        ("CHAT_FILE", "chat_history.json"),
        ("OBJ_FILE", "objekty.json"),
    ):
        monkeypatch.setenv(env_name, str(tmp_path / relative))
    monkeypatch.delenv("FIRST_TOUCH_AUDIT_FILE", raising=False)
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(tmp_path / "data/knowledge/личная-память.md"))
    monkeypatch.setattr(config, "PAMYAT_FILE", str(tmp_path / "pamyat.json"))
    monkeypatch.setattr(config, "DIALOG_FILE", str(tmp_path / "dialog.json"))
    monkeypatch.setattr(config, "SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setattr(config, "CONTEXT_FILE", str(tmp_path / "Контекст.md"))
    (tmp_path / "klienty.json").write_text("[]", encoding="utf-8")
    knowledge = tmp_path / "data" / "knowledge"
    knowledge.mkdir(parents=True)
    (knowledge / "граф.json").write_text('{"nodes":[],"edges":[]}', encoding="utf-8")


class TestBackup:
    @pytest.mark.parametrize("custom_profile", [False, True])
    def test_restore_preserves_folder_choice_but_rebuilds_full_text_index(self, tmp_path, monkeypatch, custom_profile):
        import json
        import agent_core

        default = tmp_path / "data" / "knowledge"
        # Профиль может сам лежать внутри другого архивируемого каталога.
        active = tmp_path / "skills" / "local-profile" if custom_profile else default
        active.mkdir(parents=True, exist_ok=True)
        docs = tmp_path / "source"
        docs.mkdir()
        (docs / "тема.txt").write_text("Учебный фрагмент для поиска", encoding="utf-8")
        monkeypatch.setenv("AGENT_KNOWLEDGE_DIR", str(active))
        (active / "document-source.json").write_text(json.dumps(str(docs)))
        for root in {active, default}:
            for name in ("index.json", "documents.sqlite3", "documents.sqlite3-journal",
                         "documents.sqlite3-wal", "documents.sqlite3-shm"):
                (root / name).write_bytes(b"derived")
        nested = default / "исходные материалы"
        nested.mkdir()
        (nested / "index.json").write_text('{"topic": "demo"}')
        archive = backup.make_backup()
        target = tmp_path / "restored"
        backup.restore_backup(archive, str(target))
        restored = target / "data" / "knowledge"
        assert (restored / "исходные материалы" / "index.json").read_text() == '{"topic": "demo"}'
        assert not list(target.rglob("documents.sqlite3*"))
        assert list(target.rglob("index.json")) == [restored / "исходные материалы" / "index.json"]
        monkeypatch.setattr(agent_core, "KNOW_DIR", str(restored))
        assert agent_core.selected_document_root() == str(docs)
        agent_core.index_workspace(agent_core.selected_document_root())
        assert agent_core.search_index("фрагмент")[0]["path"] == "тема.txt"

    def test_creates_zip_with_data(self):
        path = backup.make_backup()
        assert path and os.path.exists(path)
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
        # ключевые данные проекта попали в архив
        assert any("klienty.json" in n for n in names)
        assert any("knowledge" in n for n in names)
        assert backup.MANIFEST_NAME in names
        assert backup.validate_backup(path)["ok"] is True
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def test_sqlite_database_is_included_as_consistent_snapshot(self, tmp_path, monkeypatch):
        """АУДИТ-КОДА-2026-08-21.md, DATA-03: клиенты/задачи/финансы теперь
        в SQLite (Этап 1-3) — backup обязан их захватывать, а не только
        оставшиеся JSON-файлы."""
        monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis.db"))
        db.reset_connection()
        repo_clients.add_client(name="Тестовый Клиент", phone="+79990001122")

        path = backup.make_backup()
        assert path is not None
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            assert "data/jarvis.db" in names
            snapshot_bytes = zf.read("data/jarvis.db")

        restored = tmp_path / "restored.db"
        restored.write_bytes(snapshot_bytes)
        import sqlite3
        conn = sqlite3.connect(str(restored))
        try:
            row = conn.execute("SELECT name FROM clients").fetchone()
        finally:
            conn.close()
        assert row == ("Тестовый Клиент",)
        db.reset_connection()

    def test_backup_without_sqlite_db_still_works(self, tmp_path, monkeypatch):
        """Свежая установка без единого клиента/задачи — jarvis.db ещё не
        создан (db.py создаёт файл лениво), backup не должен на этом падать."""
        monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis-unused.db"))
        path = backup.make_backup()
        assert path is not None
        with zipfile.ZipFile(path) as zf:
            assert "data/jarvis.db" not in zf.namelist()

    def test_rotation_keeps_last(self, monkeypatch):
        # создаём 5 бэкапов с разными именами
        import backup as b
        from datetime import datetime, timedelta
        base = datetime(2026, 7, 17, 3, 30)
        for i in range(5):
            fake = base + timedelta(minutes=i)

            class _FakeDT:
                @staticmethod
                def now():
                    return fake
            monkeypatch.setattr(b, "datetime", _FakeDT)
            b.make_backup()
        assert len(b.list_backups()) == 3  # KEEP=3

    def test_list_empty(self):
        assert backup.list_backups() == []


class TestRestoreBackup:
    """Сценарий «Mac умер сегодня» (Этап 6): не только validate_backup()
    (проверяет и отбрасывает), а реальное восстановление в чистый профиль,
    с отчётом по категориям."""

    def test_restore_backup_в_пустой_target_восстанавливает_clients_tasks_outbox(
        self, tmp_path, monkeypatch,
    ):
        monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis.db"))
        db.reset_connection()
        repo_clients.add_client(name="Тестовый Клиент", phone="+79990001122")
        import repo_tasks
        repo_tasks.add_task("Позвонить клиенту")
        repo_goals.add_goal("Накопить на ПВ", 500000, unit="₽")
        import repo_outbox
        repo_outbox.enqueue("whatsapp_first_touch", "draft", "d1", "key-1", {"to": "x"})

        path = backup.make_backup()
        assert path is not None
        db.reset_connection()

        target = tmp_path / "чистый-профиль"
        report = backup.restore_backup(path, str(target))

        assert report["categories"]["clients"] == {"found": True, "rows": 1}
        assert report["categories"]["tasks"] == {"found": True, "rows": 1}
        assert report["categories"]["goals"] == {"found": True, "rows": 1}
        assert report["categories"]["outbox"] == {"found": True, "rows": 1}
        # backup_env-фикстура не создаёт data/первое-касание.json — в этом
        # тестовом профиле его действительно нет, отчёт обязан это честно
        # показать, а не притвориться, что нашёл.
        assert report["categories"]["stop_list"]["found"] is False
        assert os.path.exists(os.path.join(str(target), "data", "local.nosync", "jarvis.db"))
        # Обычный репозиторий после перезапуска читает восстановленную БД,
        # вместо создания новой пустой базы по текущему default-пути.
        monkeypatch.setattr(db, "DB_FILE", str(target / "data/local.nosync/jarvis.db"))
        assert repo_clients.list_clients()[0]["name"] == "Тестовый Клиент"
        assert repo_goals.list_goals()[0]["title"] == "Накопить на ПВ"
        db.reset_connection()

    def test_restore_отказывает_перезаписать_непустой_target_без_overwrite(self, tmp_path):
        path = backup.make_backup()
        assert path is not None

        target = tmp_path / "занятая-папка"
        target.mkdir()
        (target / "уже-что-то-есть.txt").write_text("живые данные", encoding="utf-8")

        with pytest.raises(backup.RestoreError):
            backup.restore_backup(path, str(target))

        # с overwrite=True — восстанавливается поверх существующей папки
        report = backup.restore_backup(path, str(target), overwrite=True)
        assert report["target_dir"] == str(target)

    def test_restore_находит_stop_list_если_он_был_в_бэкапе(self, tmp_path):
        (tmp_path / "data" / "первое-касание.json").write_text(
            '{"queue": [], "suppressed": []}', encoding="utf-8",
        )
        path = backup.make_backup()
        assert path is not None

        report = backup.restore_backup(path, str(tmp_path / "target"))
        assert report["categories"]["stop_list"]["found"] is True

    def test_restore_отклоняет_повреждённый_архив_ничего_не_создавая(self, tmp_path):
        broken = tmp_path / "битый.zip"
        broken.write_bytes(b"not a zip")
        target = tmp_path / "target"

        with pytest.raises(backup.RestoreError):
            backup.restore_backup(str(broken), str(target))
        assert not target.exists()

    def test_legacy_or_traversal_archive_is_rejected(self, tmp_path):
        path = tmp_path / "legacy.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("../escape.json", "{}")
        assert backup.validate_backup(str(path))["ok"] is False

    @pytest.mark.parametrize("link_kind", ["directory", "file", "root"])
    def test_restore_не_следует_ссылкам_за_пределы_target(self, tmp_path, link_kind):
        path = backup.make_backup()
        outside = tmp_path / "outside"
        outside.mkdir()
        sentinel = outside / "private.txt"
        sentinel.write_text("preserve", encoding="utf-8")
        target = tmp_path / "target"
        if link_kind == "root":
            target.symlink_to(outside, target_is_directory=True)
        else:
            target.mkdir()
            if link_kind == "directory":
                (target / "data").symlink_to(outside, target_is_directory=True)
            else:
                (target / "klienty.json").symlink_to(sentinel)
        with pytest.raises(backup.RestoreError, match="ссылк"):
            backup.restore_backup(path, str(target), overwrite=True)
        assert sentinel.read_text(encoding="utf-8") == "preserve"
        assert sorted(item.name for item in outside.iterdir()) == ["private.txt"]

    def test_старый_backup_валиден_после_появления_нового_store(self, tmp_path):
        path = backup.make_backup()
        (tmp_path / "data/первое-касание.json").write_text("{}", encoding="utf-8")
        assert backup.validate_backup(path)["ok"] is True
        report = backup.restore_backup(path, str(tmp_path / "restored-old"))
        assert report["categories"]["stop_list"]["found"] is False

    @pytest.mark.parametrize("suffix", ["", "-wal", "-shm"])
    def test_restore_не_перезаписывает_существующую_бд_или_wal(self, tmp_path, suffix):
        path = backup.make_backup()
        target = tmp_path / "existing"
        existing = target / ("data/local.nosync/jarvis.db" + suffix)
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"preserve existing database state")
        with pytest.raises(backup.RestoreError, match="SQLite"):
            backup.restore_backup(path, str(target), overwrite=True)
        assert existing.read_bytes() == b"preserve existing database state"
        assert not (target / "klienty.json").exists()

    def test_backup_собирает_настроенные_внешние_хранилища_без_соседних_документов(
        self, tmp_path, monkeypatch,
    ):
        external = tmp_path / "external"
        external.mkdir()
        skill_root = external / "skills"
        skill_root.mkdir()
        (skill_root / "мой-навык.md").write_text("проверенный навык", encoding="utf-8")
        # Штатная ссылка на корень навыков поддерживается.
        skill_link = tmp_path / "skills-link"
        skill_link.symlink_to(skill_root, target_is_directory=True)
        monkeypatch.setattr(config, "SKILLS_DIR", str(skill_link))
        context = external / "context.md"
        context.write_text("контекст владельца", encoding="utf-8")
        monkeypatch.setattr(config, "CONTEXT_FILE", str(context))
        memory = external / "custom-memory.md"
        memory.write_text("личная память", encoding="utf-8")
        monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(memory))
        (external / "граф.json").write_text('{"triples": []}', encoding="utf-8")
        (external / "опыт.jsonl").write_text('{"success":true}\n', encoding="utf-8")
        (external / ".env").write_text("SYNTHETIC_SECRET=private", encoding="utf-8")
        (external / "unrelated.txt").write_text("посторонний документ", encoding="utf-8")
        path = backup.make_backup()
        with zipfile.ZipFile(path) as archive:
            assert len(archive.namelist()) == len(set(archive.namelist()))
            assert archive.read("skills/мой-навык.md").decode() == "проверенный навык"
            assert archive.read("Контекст.md").decode() == "контекст владельца"
            assert archive.read("data/knowledge/личная-память.md").decode() == "личная память"
            assert archive.read("data/knowledge/граф.json").decode() == '{"triples": []}'
            assert not any("unrelated" in name or ".env" in name for name in archive.namelist())
        target = tmp_path / "restored"
        backup.restore_backup(path, str(target))
        assert (target / "skills/мой-навык.md").read_text() == "проверенный навык"
        assert (target / "data/knowledge/личная-память.md").read_text() == "личная память"

    def test_backup_отклоняет_вложенную_ссылку_на_посторонний_файл(self, tmp_path):
        external = tmp_path / "outside.env"
        external.write_text("SYNTHETIC_SECRET=private", encoding="utf-8")
        (tmp_path / "data/knowledge/innocent.txt").symlink_to(external)
        with pytest.raises(ValueError, match="пределы"):
            backup.make_backup()
        assert backup.list_backups() == []

    def test_restores_active_profile_histories_and_model_choice(self, tmp_path, monkeypatch):
        from local_model_setup import ModelChoice, load_preference, save_preference

        active = tmp_path / "separate-profile"
        active.mkdir()
        database = active / "personal.sqlite"
        monkeypatch.setattr(db, "DB_FILE", str(database))
        db.reset_connection()
        db.get_connection()
        choice = ModelChoice("lmstudio", "demo/selected-model")
        save_preference(str(database), choice)

        files = {
            "OBJ_FILE": "objekty.json", "CHAT_FILE": "chat_history.json",
            "PAMYAT_FILE": "pamyat.json", "DIALOG_FILE": "dialog.json",
        }
        for key, name in files.items():
            source = active / name
            source.write_text('["active-fixture"]', encoding="utf-8")
            (tmp_path / name).write_text('["other-profile"]', encoding="utf-8")
            monkeypatch.setenv(key, str(source))
            if key in {"PAMYAT_FILE", "DIALOG_FILE"}:
                monkeypatch.setattr(config, key, str(source))
        path = backup.make_backup()
        db.reset_connection()
        target = tmp_path / "restored-profile"
        backup.restore_backup(path, str(target))
        for name in files.values():
            assert (target / name).read_text() == '["active-fixture"]'
        assert load_preference(str(target / "data/local.nosync/jarvis.db")) == choice

    def test_catchup_reuses_recent_valid_backup(self, monkeypatch):
        path = backup.make_backup()
        monkeypatch.setattr(
            backup,
            "make_backup",
            lambda: (_ for _ in ()).throw(
                AssertionError("свежую копию нельзя дублировать")
            ),
        )
        assert backup.ensure_recent_backup(max_age_hours=24) == path

    def test_first_touch_stop_list_survives_backup_and_restore(self, tmp_path, monkeypatch):
        """АУДИТ-КОДА-2026-08-21.md, DATA-01/DATA-03: бэкап раньше не включал
        store/key first-touch — «успешный» restore тихо снимал STOP, потому что
        и данные, и ключ пропадали вместе и не с чем было сравнивать."""
        store = tmp_path / "data" / "первое-касание.json"
        monkeypatch.setattr(touch, "STORE_FILE", str(store))

        touch.suppress_address("+70000000099")
        assert touch._has_existing_policy_data()
        assert os.path.exists(touch._secret_path())

        path = backup.make_backup()
        assert backup.validate_backup(path)["ok"] is True
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
        assert any(n.endswith("первое-касание.json") for n in names)
        assert any(n.endswith("первое-касание.json.key") for n in names)
        assert any(n.endswith("первое-касание-аудит.jsonl") for n in names)

        # Рабочий каталог полностью потерян — восстанавливаем только из архива
        # в пустой каталог, как при переезде на другую машину.
        shutil.rmtree(tmp_path / "data")
        assert not store.exists()
        assert not os.path.exists(touch._secret_path())

        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name == backup.MANIFEST_NAME:
                    continue
                destination = tmp_path / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, open(destination, "wb") as target:
                    target.write(source.read())

        assert store.exists()
        assert os.path.exists(touch._secret_path())

        # Тот же телефон под новым client_id — те же fingerprints, тот же STOP.
        replacement = {"id": 999, "name": "Другое Имя", "phone": "+70000000099"}
        record = touch.create_draft(
            replacement, channel="whatsapp", generator=lambda *_: "черновик"
        )
        assert record["suppressed"] is True

    def test_targets_построены_из_реестра_а_не_дублируют_его(self):
        """АУДИТ-КОДА-2026-08-21.md, DATA-03: единственный источник истины —
        durable_stores.REGISTRY, backup.TARGETS — производная от него."""
        assert backup.TARGETS == [s.path for s in durable_stores.file_and_directory_stores()]
        assert backup._SQLITE_TARGET == durable_stores.sqlite_stores()[0].path

    def test_ранее_отсутствовавшие_хранилища_реально_попадают_в_архив(self, tmp_path):
        """До реестра data/архив-разговоров.jsonl, data/diary и
        data/whatsapp-webhook-state.json не бэкапились вовсе."""
        (tmp_path / "data" / "архив-разговоров.jsonl").write_text(
            '{"role":"user","text":"привет"}\n', encoding="utf-8")
        (tmp_path / "data" / "whatsapp-webhook-state.json").write_text(
            '{"verified_at":"2026-08-22"}', encoding="utf-8")
        diary_dir = tmp_path / "data" / "diary" / "notes"
        diary_dir.mkdir(parents=True)
        (diary_dir / "2026-08-22.md").write_text("заметка дня", encoding="utf-8")

        path = backup.make_backup()
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
        assert "data/архив-разговоров.jsonl" in names
        assert "data/whatsapp-webhook-state.json" in names
        assert any(n.startswith("data/diary/") for n in names)

    def test_повреждённая_после_копирования_бд_проваливает_валидацию(self, tmp_path, monkeypatch):
        """Сквозная проверка DATA-03: не только unit-тест валидатора, но и то,
        что make_backup()/validate_backup() реально его вызывают и отказывают
        публиковать архив с нечитаемым восстановленным jarvis.db."""
        monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis.db"))
        db.reset_connection()
        repo_clients.add_client(name="Кто-то", phone="+79990001122")
        db.reset_connection()

        good_path = backup.make_backup()
        assert good_path is not None
        db.reset_connection()

        import hashlib
        import json as json_module

        with zipfile.ZipFile(good_path, "r") as src:
            names = src.namelist()
            payload = {n: src.read(n) for n in names}
        garbage = b"garbage, not a real sqlite database file"
        payload["data/jarvis.db"] = garbage
        # Манифест тоже подделываем размером/хэшем — иначе тест ловит более
        # ранний, уже существующий контроль целостности («размер файла не
        # совпадает»), а не именно новый restore_validator реестра, который
        # здесь и проверяется.
        manifest = json_module.loads(payload[backup.MANIFEST_NAME])
        for item in manifest["files"]:
            if item["path"] == "data/jarvis.db":
                item["size"] = len(garbage)
                item["sha256"] = hashlib.sha256(garbage).hexdigest()
        payload[backup.MANIFEST_NAME] = json_module.dumps(manifest, ensure_ascii=False).encode("utf-8")

        broken_path = str(tmp_path / "backups" / "broken.zip")
        with zipfile.ZipFile(broken_path, "w") as dst:
            for n, data in payload.items():
                dst.writestr(n, data)

        checked = backup.validate_backup(broken_path, test_restore=True)
        assert checked["ok"] is False
        assert "повреждена" in checked["error"] or "jarvis.db" in checked["error"]

    def test_чистый_профиль_восстанавливает_бд_и_first_touch_вместе(self, tmp_path, monkeypatch):
        """DATA-03: «чистый профиль» — восстановление в директорию, где до
        этого не было НИЧЕГО (переезд на другую машину), а не поверх старых
        файлов. И SQLite, и first-touch должны пройти restore-валидацию
        реестра в одном общем архиве, не только по отдельности."""
        monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "data" / "jarvis.db"))
        db.reset_connection()
        repo_clients.add_client(name="Постоянный Клиент", phone="+79995554433")
        db.reset_connection()

        monkeypatch.setattr(touch, "STORE_FILE", str(tmp_path / "data" / "первое-касание.json"))
        touch.suppress_address("+70000000088")

        path = backup.make_backup()
        assert backup.validate_backup(path, test_restore=True)["ok"] is True

        clean_profile = tmp_path / "новый-профиль"
        clean_profile.mkdir()
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name == backup.MANIFEST_NAME:
                    continue
                destination = clean_profile / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, open(destination, "wb") as target:
                    target.write(source.read())

        assert durable_stores._validate_sqlite(str(clean_profile)) is None
        assert durable_stores._validate_first_touch_key_consistency(str(clean_profile)) is None

        restored_db = clean_profile / "data" / "jarvis.db"
        conn = sqlite3.connect(str(restored_db))
        try:
            row = conn.execute("SELECT name FROM clients").fetchone()
        finally:
            conn.close()
        assert row == ("Постоянный Клиент",)
        db.reset_connection()


def test_invalid_manifest_shape_returns_health_error(tmp_path):
    path = tmp_path / "invalid.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(backup.MANIFEST_NAME, "[]")
    result = backup.validate_backup(str(path), test_restore=False)
    assert result["ok"] is False
    assert "manifest" in result["error"]
