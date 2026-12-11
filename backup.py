# -*- coding: utf-8 -*-
"""Атомарные резервные копии данных Джарвиса с тестовым восстановлением."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
import zlib
from datetime import datetime
from typing import Any, Iterable, List, Optional

import db
import durable_stores
import logger as log_module

_BASE = os.path.dirname(os.path.abspath(__file__))
BACKUPS_DIR = os.environ.get("BACKUPS_DIR", os.path.join(_BASE, "data", "backups"))
KEEP = int(os.environ.get("BACKUPS_KEEP", "14"))
FORMAT_VERSION = 2
MANIFEST_NAME = "_jarvis-backup-manifest.json"

# АУДИТ-КОДА-2026-08-21.md, DATA-03: раньше этот список был единственным
# местом, где перечислялось «что бэкапить» — вручную поддерживаемым и без
# метаданных. durable_stores.py — единый реестр (с required/contains_pii/
# restore_validator на каждое хранилище); этот список ИЗ него строится, а не
# наоборот, иначе новое хранилище снова можно забыть добавить сюда. Токены
# Google Calendar и .env намеренно не в реестре — не входят в архив.
_FILE_AND_DIR_STORES = durable_stores.file_and_directory_stores()
TARGETS = [store.path for store in _FILE_AND_DIR_STORES]
# path -> store, чтобы _iter_files/_target_missing могли спросить
# durable_stores.resolve_source_root() вместо наивного os.path.join(_BASE,
# target) — часть хранилищ (АУДИТ-КОДА-2026-08-23.md, BAK-02) реально живёт
# вне проекта (DIARY_NOTES_DIR из .env), а имя в архиве при этом остаётся
# внутрипроектным путём для предсказуемого restore.
_STORE_BY_PATH = {store.path: store for store in _FILE_AND_DIR_STORES}
_DENY_PREFIXES = durable_stores._DENY_PREFIXES
_DOCUMENT_INDEX_FILES = (
    "index.json", "documents.sqlite3", "documents.sqlite3-journal", "documents.sqlite3-wal", "documents.sqlite3-shm",
)

# SQLite копируется отдельно через _sqlite_snapshot() (см. make_backup) —
# не «сырым» файлом в _iter_files, иначе можно унести .db без содержимого
# -wal (недавние транзакции в WAL-режиме).
_SQLITE_TARGET = durable_stores.sqlite_stores()[0].path


def _safe_name(name: str) -> bool:
    normalized = str(name)
    return bool(normalized) and not normalized.startswith("/") and "\\" not in normalized \
        and "\x00" not in normalized and all(part not in ("", ".", "..") for part in normalized.split("/"))


def _sqlite_snapshot(dest_dir: str) -> Optional[str]:
    """Консистентный снимок SQLite через встроенный backup API — простое
    копирование data/jarvis.db небезопасно: часть недавних транзакций в
    WAL-режиме живёт в отдельном -wal файле и ещё не влита в основной.

    АУДИТ-КОДА-2026-08-23.md, SQL-01: путь читается из db.DB_FILE, а не
    строится от _BASE — с переносом реального файла в data/local.nosync/
    (вне iCloud-синхронизации) _BASE-путь и реальное расположение больше не
    совпадают напрямую. Имя в архиве (_SQLITE_TARGET = "data/jarvis.db")
    осознанно НЕ меняется — иначе старые бэкапы на диске стали бы
    структурно другими, а восстановление уже проверенных архивов сломалось
    бы. Тесты, задающие db.DB_FILE и backup._BASE согласованно (см.
    tests/test_backup.py), не затрагиваются.
    """
    source_path = db.DB_FILE
    if not os.path.exists(source_path):
        return None
    fd, snapshot_path = tempfile.mkstemp(
        prefix=".jarvis-db-snapshot-", suffix=".db", dir=dest_dir
    )
    os.close(fd)
    source_conn = sqlite3.connect(source_path)
    dest_conn = sqlite3.connect(snapshot_path)
    try:
        source_conn.backup(dest_conn)
    finally:
        dest_conn.close()
        source_conn.close()
    return snapshot_path


def _iter_files() -> Iterable[tuple[str, str]]:
    """Выдать пары (полный путь, безопасное имя в архиве).

    Полный путь чтения — durable_stores.resolve_source_root(store), а не
    просто os.path.join(_BASE, target): для хранилищ с external_root
    (АУДИТ-КОДА-2026-08-23.md, BAK-02) это реальный путь вне проекта, а
    `target`/`relative` остаётся внутрипроектным именем в архиве."""
    selected: dict[str, str] = {}
    knowledge_roots = {os.path.realpath(os.path.join(_BASE, "data", "knowledge")),
                       durable_stores.document_knowledge_dir(_BASE)}
    derived = {os.path.join(root, name) for root in knowledge_roots for name in _DOCUMENT_INDEX_FILES}
    for target in TARGETS:
        if target == _SQLITE_TARGET:
            continue
        full = durable_stores.resolve_source_root(_STORE_BY_PATH[target], _BASE)
        if os.path.isfile(full):
            relative = target.replace(os.sep, "/")
            if not relative.startswith(_DENY_PREFIXES):
                selected[relative] = full
        elif os.path.isdir(full):
            for root, dirs, files in os.walk(full):
                dirs[:] = [item for item in dirs if not item.startswith(".")]
                if any(os.path.islink(os.path.join(root, item)) for item in dirs):
                    raise ValueError("Вложенная ссылка-каталог требует явного включения в реестр backup")
                for filename in sorted(files):
                    if filename.startswith("."):
                        continue
                    path = os.path.join(root, filename)
                    # Корень хранилища может быть штатным симлинком
                    # Obsidian. Вложенные ссылки за его пределы могли бы
                    # незаметно включить .env или посторонний документ.
                    if os.path.islink(path) and os.path.commonpath([
                        os.path.realpath(full), os.path.realpath(path),
                    ]) != os.path.realpath(full):
                        raise ValueError("Ссылка из хранилища выходит за его пределы")
                    relative_in_store = os.path.relpath(path, full).replace(os.sep, "/")
                    relative = f"{target.rstrip('/')}/{relative_in_store}"
                    if relative == "data/knowledge/document-source.json":
                        # Эту настройку ниже читает отдельная запись активного профиля.
                        continue
                    if not relative.startswith(_DENY_PREFIXES):
                        selected[relative] = path
    # Точечный конфигурируемый store перекрывает одноимённый файл из
    # директории, но ZIP никогда не получает два одинаковых имени.
    for relative, source in sorted(selected.items()):
        if os.path.realpath(source) not in derived:
            yield source, relative


def _target_missing(names: set[str]) -> list[str]:
    """Какие существующие на диске цели не представлены в архиве."""
    return sorted(relative for _source, relative in _iter_files() if relative not in names)


def _safe_extract_all(
    archive: zipfile.ZipFile, names: Iterable[str], dest_dir: str,
    *, path_mapping: dict[str, str] | None = None,
) -> None:
    """Извлечь имена из archive в dest_dir с защитой от выхода за пределы
    (zip-slip) — общий код validate_backup(test_restore=True) и
    restore_backup(), чтобы проверка целостности и реальное восстановление
    не могли разойтись в том, что именно считается «безопасным путём»."""
    dest_abs = os.path.abspath(dest_dir)
    if os.path.islink(dest_abs):
        raise ValueError("Каталог восстановления не может быть символической ссылкой")
    entries = []
    for name in names:
        relative = (path_mapping or {}).get(name, name)
        if not _safe_name(relative):
            raise ValueError("небезопасный путь восстановления")
        parts = relative.split("/")
        destination = os.path.abspath(os.path.join(dest_dir, *parts))
        if os.path.commonpath([dest_abs, destination]) != dest_abs:
            raise ValueError("выход за пределы восстановления")
        probe = dest_abs
        for component in parts:
            probe = os.path.join(probe, component)
            if os.path.islink(probe):
                raise ValueError("Символическая ссылка в пути восстановления")
        entries.append((name, parts))
    for name, parts in entries:
        # dir_fd + O_NOFOLLOW защищают и от подмены ссылки ПОСЛЕ preflight.
        descriptor = os.open(dest_abs, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for component in parts[:-1]:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(
                    component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=descriptor,
                )
                os.close(descriptor)
                descriptor = child
            target_fd = os.open(
                parts[-1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                0o600, dir_fd=descriptor,
            )
            os.fchmod(target_fd, 0o600)
            with archive.open(name) as source, os.fdopen(target_fd, "wb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
        finally:
            os.close(descriptor)


def _parse_restored_data(root: str, names: Iterable[str]) -> None:
    """Строго прочитать восстановленные JSON/JSONL, не касаясь рабочих файлов."""
    for name in names:
        path = os.path.join(root, *name.split("/"))
        if name.endswith(".json"):
            with open(path, "r", encoding="utf-8") as stream:
                json.load(stream)
        elif name.endswith(".jsonl"):
            with open(path, "r", encoding="utf-8") as stream:
                for line in stream:
                    if line.strip():
                        json.loads(line)


def validate_backup(path: str, *, test_restore: bool = True) -> dict[str, Any]:
    """Проверить CRC, manifest, хэши и безопасное тестовое восстановление."""
    result: dict[str, Any] = {"ok": False, "path": path, "files": 0, "error": ""}
    try:
        with zipfile.ZipFile(path, "r") as archive:
            names = archive.namelist()
            if not names or len(names) != len(set(names)) or not all(_safe_name(n) for n in names):
                raise ValueError("небезопасные или повторяющиеся пути")
            if MANIFEST_NAME not in names:
                raise ValueError("нет manifest новой версии")
            manifest = json.loads(archive.read(MANIFEST_NAME))
            if not isinstance(manifest, dict):
                raise ValueError("неверный manifest")
            if manifest.get("format_version") != FORMAT_VERSION:
                raise ValueError("неподдерживаемая версия")
            declared = manifest.get("files")
            if not isinstance(declared, list):
                raise ValueError("неверный manifest")
            declared_names = [item.get("path") for item in declared if isinstance(item, dict)]
            actual = sorted(name for name in names if name != MANIFEST_NAME)
            if sorted(declared_names) != actual:
                raise ValueError("список файлов не совпадает")
            for item in declared:
                digest = hashlib.sha256()
                size = 0
                # Дочитывание ZipExtFile проверяет CRC. SHA-256 считаем на
                # том же проходе, в том числе для большой базы или аудиофайла.
                with archive.open(item["path"]) as member:
                    while chunk := member.read(256 * 1024):
                        size += len(chunk)
                        digest.update(chunk)
                if size != item.get("size"):
                    raise ValueError("размер файла не совпадает")
                if digest.hexdigest() != item.get("sha256"):
                    raise ValueError("контрольная сумма не совпадает")

            if test_restore:
                with tempfile.TemporaryDirectory(prefix="jarvis-restore-test-") as restore_root:
                    _safe_extract_all(archive, actual, restore_root)
                    _parse_restored_data(restore_root, actual)
                    # DATA-03: помимо общей структурной проверки JSON/JSONL,
                    # каждое хранилище реестра может знать своё собственное
                    # условие целостности — SQLite обязана открыться и её
                    # версия схемы должна быть понятна текущему коду
                    # (durable_stores._validate_sqlite), а STOP-лист/согласия
                    # first-touch не должны пережить восстановление без
                    # ключа, которым посчитаны их fingerprints
                    # (durable_stores._validate_first_touch_key_consistency,
                    # АУДИТ-КОДА-2026-08-21.md, DATA-01).
                    for store in durable_stores.REGISTRY:
                        if store.restore_validator is None:
                            continue
                        problem = store.restore_validator(restore_root)
                        if problem:
                            raise ValueError(f"{store.name}: {problem}")

            result.update({
                "ok": True,
                "files": len(actual),
                "created_at": str(manifest.get("created_at") or ""),
                "error": "",
            })
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, zlib.error, zipfile.BadZipFile) as exc:
        result["error"] = str(exc)[:180]
    return result


def make_backup() -> Optional[str]:
    """Собрать, проверить и только затем опубликовать ZIP одним os.replace()."""
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    try:
        os.chmod(BACKUPS_DIR, 0o700)
    except OSError:
        pass
    name = f"бэкап-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.zip"
    final_path = os.path.join(BACKUPS_DIR, name)
    fd, temporary = tempfile.mkstemp(
        prefix=".jarvis-backup-", suffix=".tmp", dir=BACKUPS_DIR
    )
    os.close(fd)

    files = []
    snapshot_path = None
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for source, relative in _iter_files():
                with open(source, "rb") as stream:
                    data = stream.read()
                archive.writestr(relative, data)
                files.append({
                    "path": relative,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                })
            snapshot_path = _sqlite_snapshot(BACKUPS_DIR)
            if snapshot_path:
                with open(snapshot_path, "rb") as stream:
                    data = stream.read()
                archive.writestr(_SQLITE_TARGET, data)
                files.append({
                    "path": _SQLITE_TARGET,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                })
            if not files:
                return None
            # Полнота сравнивается с источником при СОЗДАНИИ снимка.
            # Старый архив остаётся пригодным после появления новых данных:
            # его проверка не должна зависеть от сегодняшних рабочих файлов.
            if _target_missing({item["path"] for item in files}):
                raise RuntimeError("Архив неполный относительно источников снимка")
            manifest = {
                "format_version": FORMAT_VERSION,
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "targets": TARGETS,
                "files": files,
            }
            archive.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )

        checked = validate_backup(temporary, test_restore=True)
        if not checked["ok"]:
            raise RuntimeError(f"Проверка бэкапа не пройдена: {checked['error']}")
        os.chmod(temporary, 0o600)
        with open(temporary, "rb") as completed_archive:
            os.fsync(completed_archive.fileno())
        os.replace(temporary, final_path)
        try:
            directory_fd = os.open(BACKUPS_DIR, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
        _rotate()
        log_module.log_info(f"Backup created and restored in test: {name} ({len(files)} files)")
        return final_path
    finally:
        if snapshot_path:
            try:
                os.unlink(snapshot_path)
            except FileNotFoundError:
                pass
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


class RestoreError(RuntimeError):
    """Восстановление отклонено или прервано; рабочий профиль не переключается."""


_REPORT_TABLES = (
    ("clients", "clients"),
    ("tasks", "tasks"),
    ("finance", "finance_transactions"),
    ("goals", "goals"),
    ("outbox", "outbox"),
    ("personality", "personality_profile"),
    ("workflow", "workflow_runs"),
)


def _restore_report(root: str) -> dict[str, Any]:
    """Отчёт «сценарий Mac умер сегодня»: что реально нашлось после
    восстановления, по категориям — не просто «ok», а числа, которые
    владелец может свериться (АУДИТ Этап 6)."""
    categories: dict[str, Any] = {}
    db_path = os.path.join(root, "data", "local.nosync", "jarvis.db")
    if not os.path.exists(db_path):
        db_path = os.path.join(root, *_SQLITE_TARGET.split("/"))
    if os.path.exists(db_path):
        conn = sqlite3.connect(db_path)
        try:
            for label, table in _REPORT_TABLES:
                try:
                    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    categories[label] = {"found": True, "rows": count}
                except sqlite3.Error:
                    categories[label] = {"found": False, "rows": 0}
        finally:
            conn.close()
    else:
        for label, _table in _REPORT_TABLES:
            categories[label] = {"found": False, "rows": 0}

    stop_list_path = os.path.join(root, "data", "первое-касание.json")
    categories["stop_list"] = {"found": os.path.exists(stop_list_path)}
    return {"target_dir": root, "categories": categories}


def restore_backup(zip_path: str, target_dir: str, *, overwrite: bool = False) -> dict[str, Any]:
    """Восстановить бэкап в target_dir (сценарий «Mac умер сегодня»).

    НЕ восстанавливает поверх текущего рабочего профиля неявно: если
    target_dir существует и не пуст, требуется overwrite=True — иначе
    RestoreError, а не тихая перезапись живых данных. Возвращает отчёт по
    категориям (clients/tasks/finance/outbox/personality/workflow/
    goals/stop_list) — сколько строк реально нашлось, а не просто "ok".
    """
    checked = validate_backup(zip_path, test_restore=True)
    if not checked["ok"]:
        raise RestoreError(f"Бэкап не прошёл проверку: {checked['error']}")

    target_dir = os.path.abspath(target_dir)
    if os.path.isdir(target_dir) and os.listdir(target_dir) and not overwrite:
        raise RestoreError(
            f"{target_dir} не пуст — восстановление поверх существующих "
            f"данных требует overwrite=True явно"
        )
    # Даже overwrite=True не является протоколом остановки SQLite. Старый
    # -wal может переиграться поверх нового файла, а живое соединение всё
    # ещё держит прежний inode. Для БД всегда восстанавливаем в чистый путь.
    if any(os.path.lexists(os.path.join(target_dir, relative) + suffix)
           for relative in ("data/local.nosync/jarvis.db", _SQLITE_TARGET)
           for suffix in ("", "-wal", "-shm")):
        raise RestoreError("В каталоге уже есть SQLite или WAL/SHM; выберите новый пустой каталог восстановления")
    os.makedirs(target_dir, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as archive:
        names = sorted(n for n in archive.namelist() if n != MANIFEST_NAME)
        try:
            _safe_extract_all(
                archive, names, target_dir,
                path_mapping={_SQLITE_TARGET: "data/local.nosync/jarvis.db"},
            )
        except (OSError, ValueError) as exc:
            raise RestoreError(f"Не удалось безопасно восстановить архив: {exc}") from exc

    log_module.log_info(f"Backup restored into {target_dir} ({len(names)} files)")
    return _restore_report(target_dir)


def ensure_recent_backup(max_age_hours: float = 24) -> Optional[str]:
    """Создать catch-up копию, если нет свежей полностью проверенной."""
    now = time.time()
    for name in list_backups():
        path = os.path.join(BACKUPS_DIR, name)
        checked = validate_backup(path, test_restore=True)
        if checked["ok"] and now - os.path.getmtime(path) <= max_age_hours * 3600:
            return path
    return make_backup()


def _rotate() -> None:
    backups = sorted(
        name for name in os.listdir(BACKUPS_DIR)
        if name.startswith("бэкап-") and name.endswith(".zip")
    )
    for old in backups[:-KEEP]:
        try:
            os.remove(os.path.join(BACKUPS_DIR, old))
        except OSError:
            pass


def list_backups() -> List[str]:
    if not os.path.isdir(BACKUPS_DIR):
        return []
    return sorted(
        (name for name in os.listdir(BACKUPS_DIR)
         if name.startswith("бэкап-") and name.endswith(".zip")),
        reverse=True,
    )


if __name__ == "__main__":
    result = make_backup()
    print(f"✅ Бэкап проверен: {result}" if result else "Нечего бэкапить.")
    print(f"   Всего копий: {len(list_backups())} (храним {KEEP})")
