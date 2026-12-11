# -*- coding: utf-8 -*-
"""
Служебный модуль: рабочие папки, ежедневное обновление знаний, сохранение видеодневника.
"""
import os
from datetime import datetime
import json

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
        import storage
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
    import hashlib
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
    import storage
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


def index_workspace(root, exts=None, max_files=1000):
    """Простейший индексатор: проходит по `root` и собирает metadata для
    текстовых файлов. Возвращает список записей и сохраняет индекс в KNOW_DIR/index.json"""
    ensure_workspace()
    if exts is None:
        exts = {'.md', '.txt', '.py', '.json'}
    out = []
    count = 0
    root = os.path.realpath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        # Удаляем служебные ветки до обхода: прежняя проверка ``/venv`` не
        # замечала ``/.venv`` и индекс разрастался на сотни файлов пакетов.
        dirnames[:] = [
            name for name in dirnames
            if not name.startswith(".") and name not in INDEX_SKIP_DIRS
        ]
        for fn in filenames:
            if count >= max_files:
                break
            if fn.startswith(".") or fn in INDEX_SKIP_FILES:
                continue
            _, e = os.path.splitext(fn.lower())
            if e in exts:
                path = os.path.join(dirpath, fn)
                if os.path.islink(path) and os.path.commonpath([os.path.realpath(path), root]) != root:
                    continue
                try:
                    stat = os.stat(path)
                    snippet = ''
                    try:
                        with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                            snippet = f.read(1000).strip().replace('\n', ' ')[:800]
                    except Exception:
                        snippet = ''
                    out.append({
                        'path': os.path.relpath(path, root),
                        'name': fn,
                        'size': stat.st_size,
                        'mtime': stat.st_mtime,
                        'snippet': snippet,
                    })
                    count += 1
                except OSError:
                    continue
    # Сохраняем индекс
    idx_file = os.path.join(KNOW_DIR, 'index.json')
    with open(idx_file, 'w', encoding='utf-8') as f:
        json.dump({'generated': datetime.now().isoformat(timespec='seconds'), 'files': out}, f, ensure_ascii=False, indent=2)
    return out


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
