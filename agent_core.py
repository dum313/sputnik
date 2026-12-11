# -*- coding: utf-8 -*-
"""
Служебный модуль: рабочие папки, ежедневное обновление знаний, сохранение видеодневника.
"""
import hashlib
import json
import os
import re
import stat
import sqlite3
from datetime import datetime
from functools import lru_cache

import storage
import document_index

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("AGENT_DATA_DIR", os.path.join(BASE, "data"))
DIARY_DIR = os.environ.get("AGENT_DIARY_DIR", os.path.join(DATA_DIR, "diary"))
KNOW_DIR = os.environ.get("AGENT_KNOWLEDGE_DIR", os.path.join(DATA_DIR, "knowledge"))
LOG_DIR = os.environ.get("AGENT_LOG_DIR", os.path.join(BASE, "logs"))

# Источник ночного индекса задаёт владелец. Пустой профиль никого не сканирует.
INDEX_SOURCE_DIR = os.path.expanduser(os.environ.get("AGENT_INDEX_DIR", "").strip())

def selected_document_root():
    """Папка этого профиля, которую владелец выбрал в Finder или настройках."""
    chosen = storage.load_json(os.path.join(KNOW_DIR, "document-source.json"), "")
    return chosen if isinstance(chosen, str) and os.path.isabs(chosen) else INDEX_SOURCE_DIR


# Исключения для явно выбранной рабочей папки.
INDEX_SKIP_DIRS = {
    "data",
    "logs",
    "graphify-out",
    "node_modules",
    "vendor",
    "build",
    "dist",
    "__pycache__",
}
INDEX_SKIP_FILES = {
    "klienty.json",
    "objekty.json",
    "dialog.json",
    "chat_history.json",
    "pamyat.json",
}


def ensure_workspace():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(DIARY_DIR, exist_ok=True)
    os.makedirs(KNOW_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    # Персональные данные и журналы доступны только текущему пользователю Mac.
    try:
        private = [
            ".env", "klienty.json", "objekty.json", "dialog.json",
            "pamyat.json", "chat_history.json",
            "data/finance.json", "data/задачи.json",
            "data/история-действий.jsonl",
            # SQLite (Этап 1/2/3) хранит клиентов/задачи/финансы теперь здесь —
            # WAL/SHM тоже содержат недавно записанные строки, не только .db.
            # АУДИТ-КОДА-2026-08-23.md, SQL-01: файл переехал в
            # data/local.nosync/ (вне iCloud-синхронизации); старый путь
            # оставлен — harden_private_file() молча пропускает
            # несуществующий файл, а на машине, где перенос ещё не
            # произошёл, старое расположение защитить не помешает.
            "data/jarvis.db", "data/jarvis.db-wal", "data/jarvis.db-shm",
            "data/local.nosync/jarvis.db",
            "data/local.nosync/jarvis.db-wal",
            "data/local.nosync/jarvis.db-shm",
        ]
        # Временный профиль не должен даже менять права рабочих файлов.
        if not os.environ.get("JARVIS_OWNER_ACCEPTANCE") and os.environ.get("JARVIS_TEST_NO_NETWORK") != "1":
            for relative in private:
                storage.harden_private_file(os.path.join(BASE, relative))
        for filename in os.listdir(LOG_DIR):
            storage.harden_private_file(os.path.join(LOG_DIR, filename))
    except OSError:
        pass


def _now_tag():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def save_diary_file(file_storage):
    """Сохранить файл видеодневника (werkzeug FileStorage).
    Возвращает путь, либо None если такой файл (по содержимому) уже загружен."""
    ensure_workspace()
    filename = file_storage.filename or f"diary-{_now_tag()}.webm"
    safe = filename.replace("..", "_")
    dest = os.path.join(DIARY_DIR, f"{_now_tag()}-{safe}")
    storage.save_stream(dest, file_storage.stream)

    # Дедуп по содержимому: если идентичный файл уже есть — удаляем новый.
    try:
        new_h = _file_md5(dest)
        for fn in os.listdir(DIARY_DIR):
            fp = os.path.join(DIARY_DIR, fn)
            if fp == dest or not os.path.isfile(fp):
                continue
            try:
                if _file_md5(fp) == new_h:
                    os.remove(dest)
                    return None  # дубликат — уже загружали
            except OSError:
                continue
    except OSError:
        pass
    return dest


def list_diary():
    ensure_workspace()
    files = []
    for fn in sorted(os.listdir(DIARY_DIR), reverse=True):
        path = os.path.join(DIARY_DIR, fn)
        if os.path.isfile(path):
            stat = os.stat(path)
            files.append({"name": fn, "path": path, "size": stat.st_size, "mtime": stat.st_mtime})
    return files


def daily_update():
    """Обновить служебный индекс только для выбранного владельцем каталога."""
    source = selected_document_root()
    if not source:
        return {"index_count": 0}
    if not os.path.isdir(source):
        raise FileNotFoundError("Выбранная папка для индексации недоступна.")
    ensure_workspace()
    # Сохраняем мета-файл с отметкой времени
    meta = {"updated": datetime.now().isoformat(timespec="seconds")}
    meta_file = os.path.join(KNOW_DIR, f"update-{_now_tag()}.json")
    with open(meta_file, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    # Запуск индексирования и простого тренировочного шага
    try:
        idx = index_workspace(source)
        tlog = train_cycle(idx)
        return {"meta": meta_file, "index_count": len(idx), "train_log": tlog}
    except Exception:
        return {"meta": meta_file}


def _file_version(info):
    # Замена файла, прав или содержимого с восстановленным mtime меняет версию.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _source_id(root):
    info = os.stat(root)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(root)
    # Связываем снимок с выбранной папкой и профилем, не сохраняя личные пути.
    profile = os.path.realpath(KNOW_DIR)
    identity = b"\0".join((os.fsencode(root), os.fsencode(profile),
                           f"{info.st_dev}:{info.st_ino}".encode("ascii")))
    return hashlib.sha256(identity).hexdigest()


@lru_cache(maxsize=1)
def _read_index(path, version):
    with open(path, encoding="utf-8") as stream:
        if _file_version(os.fstat(stream.fileno())) != version:
            return {}
        value = json.load(stream)
    if not isinstance(value, dict) or not isinstance(value.get("files"), list):
        return {}
    value["by_token"] = {
        row["token"]: row for row in value["files"]
        if isinstance(row, dict) and isinstance(row.get("token"), str)
        and isinstance(row.get("path"), str) and _permitted_relative_path(row["path"])
    }
    return value


def _index_snapshot():
    path = os.path.abspath(os.path.join(KNOW_DIR, "index.json"))
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return {}
        return _read_index(path, _file_version(info))
    except (OSError, ValueError):
        return {}


def _permitted_relative_path(relative):
    parts = relative.casefold().split(os.sep)
    return ("\0" not in relative
            and all(part and not part.startswith(".") for part in parts)
            and not INDEX_SKIP_DIRS.intersection(parts[:-1])
            and parts[-1] not in INDEX_SKIP_FILES)


def index_workspace(root, exts=None, max_files=None):
    """Обновить локальный индекс документов в выбранной папке."""
    ensure_workspace()
    exts = document_index.FORMATS if exts is None else set(exts)
    index_path = os.path.join(KNOW_DIR, "index.json")
    with storage._exclusive_path_lock(index_path):
        return _rebuild_index(os.path.realpath(root), exts, max_files, index_path)


def _source_files(root, exts):
    profile = os.path.realpath(KNOW_DIR)
    # Выбранный родительский каталог может содержать весь локальный профиль.
    nested_profile = os.path.commonpath((root, profile)) == root
    if root == profile:
        return
    for directory, dirnames, names in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames
                             if not name.startswith(".") and name.casefold() not in INDEX_SKIP_DIRS
                             and os.path.realpath(os.path.join(directory, name)) != profile)
        for name in sorted(names):
            if (name.startswith(".") or name.casefold() in INDEX_SKIP_FILES
                    or os.path.splitext(name.lower())[1] not in exts):
                continue
            path = os.path.join(directory, name)
            target = os.path.realpath(path)
            extension = os.path.splitext(target.lower())[1]
            if (extension in exts and not (nested_profile and os.path.commonpath((profile, target)) == profile)
                    and _permitted_relative_path(os.path.relpath(target, root))):
                yield os.path.relpath(path, root), target, extension


def _document_token(source_id, relative, version):
    value = json.dumps([source_id, relative, version], ensure_ascii=True).encode("ascii")
    return hashlib.sha256(value).hexdigest()


def _read_document(db, token, relative, target, extension, version):
    # Откатить все фрагменты одного нечитабельного или изменившегося документа.
    db.execute("SAVEPOINT document")
    try:
        with open(target, "rb") as stream:
            if _file_version(os.fstat(stream.fileno())) != version:
                raise OSError("Документ изменился")
            snippet = document_index.put_document(db, token, relative, stream, extension)
            if _file_version(os.fstat(stream.fileno())) != version:
                raise OSError("Документ изменился")
    except Exception as exc:
        db.execute("ROLLBACK TO document")
        # Ошибки самого индекса и отсутствующая зависимость должны быть видны вызывающему.
        if isinstance(exc, (sqlite3.Error, ImportError, MemoryError)):
            raise
        return None
    finally:
        db.execute("RELEASE document")
    return snippet


def _rebuild_index(root, exts, max_files, index_path):
    source_id = _source_id(root)
    if os.path.islink(index_path):
        raise ValueError("Файл индекса должен принадлежать текущему профилю.")
    snapshot = _index_snapshot()
    entries = []
    retained = set()
    with document_index.connection(os.path.join(KNOW_DIR, "documents.sqlite3"), writable=True) as db:
        for relative, target, extension in _source_files(root, exts):
            if max_files is not None and len(entries) >= max_files:
                break
            try:
                info = os.stat(target, follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            version = _file_version(info)
            token = _document_token(source_id, relative, version)
            cached = db.execute("SELECT snippet FROM documents WHERE token=?", (token,)).fetchone()
            snippet = cached[0] if cached else _read_document(db, token, relative, target, extension, version)
            if snippet is None:
                continue
            retained.add(token)
            entries.append({"path": relative, "name": os.path.basename(relative), "size": info.st_size,
                            "mtime": info.st_mtime, "snippet": snippet, "version": list(version), "token": token})
        if _source_id(root) != source_id:
            raise OSError("Выбранная папка сменилась во время индексации.")
        document_index.remove_missing(db, retained)
    if snapshot.get("source_id") != source_id or snapshot.get("files") != entries or not snapshot.get("full_text"):
        storage.save_json(index_path, {"generated": datetime.now().isoformat(timespec="seconds"),
                                      "source_id": source_id, "full_text": 1, "files": entries})
    return entries


def _active_index(*, migrate=False):
    selected = selected_document_root()
    if not selected:
        return None
    root = os.path.realpath(selected)
    source_id = _source_id(root)
    snapshot = _index_snapshot()
    if snapshot.get("source_id") != source_id:
        return None
    if migrate and (not snapshot.get("full_text") or not os.path.lexists(os.path.join(KNOW_DIR, "documents.sqlite3"))):
        # Обновить старый индекс или восстановить отсутствующую производную базу.
        index_workspace(root)
        snapshot = _index_snapshot()
    if snapshot.get("source_id") != source_id or not snapshot.get("full_text"):
        return None
    return root, source_id, snapshot["by_token"]


def _is_current(index, token):
    root, source_id, manifest = index
    row = manifest.get(token)
    if not row:
        return False
    relative = row["path"]
    path = os.path.realpath(os.path.join(root, relative))
    profile = os.path.realpath(KNOW_DIR)
    if (not _permitted_relative_path(os.path.relpath(path, root))
            or (os.path.commonpath((root, profile)) == root and os.path.commonpath((profile, path)) == profile)):
        return False
    try:
        version = _file_version(os.stat(path))
        return (list(version) == row.get("version") and _document_token(source_id, relative, version) == token
                and os.path.realpath(selected_document_root()) == root and _source_id(root) == source_id)
    except OSError:
        return False


def document_projects():
    """Папки проектов из активного индекса, пригодные для привязки встречи."""
    try:
        index = _active_index(migrate=True)
        if not index:
            return "", []
        projects = set()
        for token, row in index[2].items():
            folder, separator, _ = row["path"].partition(os.sep)
            if separator and folder not in projects and _is_current(index, token):
                projects.add(folder)
        return index[1], sorted(projects)
    except (OSError, ValueError, sqlite3.Error):
        return "", []


def recent_project_documents(project, limit=5):
    """Открываемые первые фрагменты файлов проекта по времени изменения."""
    try:
        index = _active_index()
        if not index:
            return []
        rows = sorted((row for row in index[2].values() if row["path"].startswith(project + os.sep)),
                      key=lambda row: row.get("mtime", 0), reverse=True)
        hits = []
        for row in rows:
            passage = document_passage(row["token"], 1)
            if passage:
                hits.append({"path": row["path"], "label": passage["label"], "position": 1,
                             "source_id": row["token"], "snippet": passage["text"][:200], "highlights": []})
            if len(hits) == limit:
                break
        return hits
    except (OSError, ValueError, sqlite3.Error):
        return []


def search_index(query, limit=5, *, locations=False, project=None):
    """Выдать лучшие актуальные документы с отрывком в месте совпадения."""
    groups = document_index.query_groups(query)
    if not groups or limit <= 0:
        return []
    try:
        index = _active_index(migrate=True)
        if not index:
            return []
        with document_index.connection(os.path.join(KNOW_DIR, "documents.sqlite3")) as db:
            rows, prefixes = document_index.search_rows(db, groups)
            seen = set()
            results = []
            for row in rows:
                token = row["token"]
                if project is not None and not row["path"].startswith(project + os.sep):
                    continue
                if token in seen:
                    continue
                seen.add(token)
                if not _is_current(index, token):
                    continue
                highlights = document_index.highlight_ranges(row["original"], prefixes)
                item = {"path": row["path"], "snippet": document_index.excerpt(row["original"], highlights)}
                if locations:
                    item.update(source_id=token, position=row["position"], label=row["label"], highlights=highlights)
                results.append(item)
                if len(results) >= limit:
                    break
            return results
    except (OSError, ValueError, sqlite3.Error):
        return []


def document_passage(source_id, position):
    """Открыть точное место только в актуальной версии разрешённого документа."""
    if (not isinstance(source_id, str) or not re.fullmatch("[0-9a-f]{64}", source_id)
            or type(position) is not int or not 1 <= position <= 2**31-1):
        return None
    try:
        index = _active_index()
        if not index:
            return None
        with document_index.connection(os.path.join(KNOW_DIR, "documents.sqlite3")) as db:
            passage = document_index.get_passage(db, source_id, position)
            if passage and _is_current(index, source_id):
                return passage
    except (OSError, ValueError, sqlite3.Error):
        pass
    return None


def train_cycle(index_entries, epochs=1):
    """Простейший тренировочный шаг: логируем запуск и количество проиндексированных файлов.
    Это заглушка — место для интеграции реальной тренировки локальной модели."""
    ensure_workspace()
    logf = os.path.join(LOG_DIR, 'train.log')
    entry = {'time': datetime.now().isoformat(timespec='seconds'), 'indexed_files': len(index_entries), 'epochs': epochs}
    with open(logf, 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    return entry


def read_train_log(lines=200):
    ensure_workspace()
    logf = os.path.join(LOG_DIR, 'train.log')
    if not os.path.exists(logf):
        return []
    out = []
    with open(logf, 'r', encoding='utf-8', errors='ignore') as f:
        for l in f:
            try:
                out.append(json.loads(l.strip()))
            except Exception:
                continue
    return out[-lines:]
