# -*- coding: utf-8 -*-
"""
Служебный модуль: рабочие папки, ежедневное обновление знаний, сохранение видеодневника.
"""
import hashlib
import json
import os
import re
import stat
import unicodedata
from datetime import datetime
from functools import lru_cache

import storage

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("AGENT_DATA_DIR", os.path.join(BASE, "data"))
DIARY_DIR = os.environ.get("AGENT_DIARY_DIR", os.path.join(DATA_DIR, "diary"))
KNOW_DIR = os.environ.get("AGENT_KNOWLEDGE_DIR", os.path.join(DATA_DIR, "knowledge"))
LOG_DIR = os.environ.get("AGENT_LOG_DIR", os.path.join(BASE, "logs"))

# Источник ночного индекса задаёт владелец. Пустой профиль никого не сканирует.
INDEX_SOURCE_DIR = os.path.expanduser(os.environ.get("AGENT_INDEX_DIR", "").strip())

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
    if not INDEX_SOURCE_DIR:
        return {"index_count": 0}
    if not os.path.isdir(INDEX_SOURCE_DIR):
        raise FileNotFoundError("Выбранная папка для индексации недоступна.")
    ensure_workspace()
    # Сохраняем мета-файл с отметкой времени
    meta = {"updated": datetime.now().isoformat(timespec="seconds")}
    meta_file = os.path.join(KNOW_DIR, f"update-{_now_tag()}.json")
    with open(meta_file, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    # Запуск индексирования и простого тренировочного шага
    try:
        idx = index_workspace(INDEX_SOURCE_DIR)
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
    value["search_rows"] = []
    for row in value["files"]:
        if not isinstance(row, dict):
            continue
        relative, snippet = row.get("path"), row.get("snippet")
        if (not isinstance(relative, str) or not isinstance(snippet, str)
                or not _permitted_relative_path(relative)):
            continue
        path_text = _search_text(relative)
        title = os.path.splitext(os.path.basename(path_text))[0]
        value["search_rows"].append((row, path_text, title, _search_text(snippet)))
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


def index_workspace(root, exts=None, max_files=1000):
    """Собрать имена и начало файлов в выбранной папке, используя неизменённые записи индекса."""
    ensure_workspace()
    if exts is None:
        exts = {'.md', '.txt', '.py', '.json'}
    index_path = os.path.join(KNOW_DIR, "index.json")
    # Ночное и ручное обновления читают предыдущую версию и публикуют следующую
    # под тем же межпроцессным локом, что и атомарная запись storage.save_json.
    with storage._exclusive_path_lock(index_path):
        return _rebuild_index(os.path.realpath(root), exts, max_files, index_path)


def _rebuild_index(root, exts, max_files, index_path):
    source_id = _source_id(root)
    if os.path.islink(index_path):
        raise ValueError("Файл индекса должен принадлежать текущему профилю.")
    index_target = os.path.realpath(index_path)
    snapshot = _index_snapshot()
    old_rows = snapshot.get("files", []) if snapshot.get("source_id") == source_id else []
    previous = {row["path"]: row for row in old_rows
                if isinstance(row, dict) and isinstance(row.get("path"), str)}
    entries = []
    for directory, dirnames, names in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames
                             if not name.startswith(".") and name.casefold() not in INDEX_SKIP_DIRS)
        for name in sorted(names):
            if len(entries) >= max_files:
                break
            if (name.startswith(".") or name.casefold() in INDEX_SKIP_FILES
                    or os.path.splitext(name.lower())[1] not in exts):
                continue
            path = os.path.join(directory, name)
            relative = os.path.relpath(path, root)
            target = os.path.realpath(path) if os.path.islink(path) else path
            if target == index_target or os.path.splitext(target.lower())[1] not in exts:
                continue
            if not _permitted_relative_path(os.path.relpath(target, root)):
                continue
            try:
                info = os.stat(target, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    continue
                version = list(_file_version(info))
                cached = previous.get(relative)
                if cached and cached.get("version") == version:
                    entries.append(cached)
                    continue
                with open(target, encoding="utf-8", errors="ignore") as stream:
                    snippet = stream.read(1000).strip().replace("\n", " ")[:800]
                    if _file_version(os.fstat(stream.fileno())) != tuple(version):
                        continue
                entries.append({"path": relative, "name": name, "size": info.st_size,
                                "mtime": info.st_mtime, "snippet": snippet, "version": version})
            except OSError:
                continue
        if len(entries) >= max_files:
            break

    if _source_id(root) != source_id:
        raise OSError("Выбранная папка сменилась во время индексации.")
    if snapshot.get("source_id") != source_id or old_rows != entries:
        storage.save_json(index_path, {
            "generated": datetime.now().isoformat(timespec="seconds"),
            "source_id": source_id,
            "files": entries,
        })
    return entries


def _search_text(value):
    return unicodedata.normalize("NFC", value).casefold().replace("ё", "е")


def search_index(query, limit=5):
    """Найти совпадения в готовом индексе без обхода или чтения самих документов."""
    terms = tuple(dict.fromkeys(re.findall(r"[^\W_]+", _search_text(query))))
    if not INDEX_SOURCE_DIR or not terms or limit <= 0:
        return []
    root = os.path.realpath(INDEX_SOURCE_DIR)
    try:
        source_id = _source_id(root)
    except OSError:
        return []
    snapshot = _index_snapshot()
    if snapshot.get("source_id") != source_id:
        return []

    phrase = " ".join(terms)
    matches = []
    for row, path_text, title, body in snapshot["search_rows"]:
        if not all(term in path_text or term in body for term in terms):
            continue
        score = (phrase in title, sum(term in path_text for term in terms), phrase in body)
        matches.append((score, row, body))

    # При равенстве баллов сохраняем порядок индекса. Сверяем состояние файлов
    # по мере выдачи, пока не набрано нужное число актуальных совпадений.
    matches.sort(key=lambda match: match[0], reverse=True)
    results = []
    for _, row, body in matches:
        relative = row["path"]
        path = os.path.realpath(os.path.join(root, relative))
        if not _permitted_relative_path(os.path.relpath(path, root)):
            continue
        try:
            if list(_file_version(os.stat(path))) != row.get("version"):
                continue
        except OSError:
            continue
        snippet = unicodedata.normalize("NFC", row["snippet"])
        anchor = next((body.index(term) for term in terms if term in body), 0)
        start = max(0, min(anchor - 50, len(snippet) - 200))
        end = start + 200
        excerpt = ("…" if start else "") + snippet[start:end] + ("…" if end < len(snippet) else "")
        results.append({"path": relative, "snippet": excerpt})
        if len(results) >= limit:
            break
    return results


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
