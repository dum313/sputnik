# -*- coding: utf-8 -*-
"""Надёжное файловое хранилище для небольших JSON-данных проекта."""

from __future__ import annotations

import copy
import fcntl
import json
import os
import shutil
import tempfile
import threading
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any, TypeVar

import logger as log_module

T = TypeVar("T")
R = TypeVar("R")

_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_held_file_locks = threading.local()


def _path_lock(path: str | os.PathLike[str]) -> threading.RLock:
    """Один re-entrant lock на каждый абсолютный путь в текущем процессе."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _locks_guard:
        return _locks.setdefault(normalized, threading.RLock())


@contextmanager
def _exclusive_path_lock(path: str):
    """Один writer для JSON/JSONL во всех процессах Mac.

    Лок живёт в отдельном постоянном файле: блокировка самого JSON
    потерялась бы после os.replace(). Файл лока нельзя удалять после unlock:
    ожидающий процесс уже держит его inode. RLock и счётчик захвата сохраняют
    повторный вход внутри mutator без второго flock на отдельном descriptor.
    """
    canonical = os.path.realpath(path)
    with _path_lock(canonical):
        held = getattr(_held_file_locks, "paths", None)
        if held is None:
            held = _held_file_locks.paths = set()
        if canonical in held:
            yield
            return
        directory = os.path.dirname(canonical) or "."
        os.makedirs(directory, exist_ok=True)
        lock_path = os.path.join(directory, f".{os.path.basename(canonical)}.lock")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(lock_path, flags, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            held.add(canonical)
            try:
                yield
            finally:
                held.remove(canonical)
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _fresh(default: T) -> T:
    return copy.deepcopy(default)


def _fsync_directory(directory: str) -> None:
    """По возможности зафиксировать замену имени файла в каталоге."""
    try:
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        # Некоторые iCloud/FUSE-каталоги не поддерживают fsync директории.
        pass


def _load_unlocked(path: str, default: T, *, strict: bool) -> T:
    if not os.path.exists(path):
        return _fresh(default)
    try:
        with open(path, "r", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, json.JSONDecodeError) as exc:
        log_module.log_error(f"JSON load failed ({path}): {exc}")
        if strict:
            raise
        return _fresh(default)


def _save_unlocked(path: str, data: Any) -> None:
    """
    Записать JSON атомарно: сначала во временный файл рядом, затем os.replace.

    Читатель увидит либо старую, либо новую целую версию файла — никогда
    наполовину записанный JSON.
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _fsync_directory(directory)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _save_text_unlocked(path: str, text: str) -> None:
    """Атомарно заменить небольшой текстовый файл."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _fsync_directory(directory)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def load_json(path: str | os.PathLike[str], default: T) -> T:
    """Прочитать JSON под локом; при отсутствии/ошибке вернуть свежий default."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _path_lock(normalized):
        return _load_unlocked(normalized, default, strict=False)


def load_json_strict(path: str | os.PathLike[str]) -> Any:
    """
    Прочитать существующий JSON без маскировки ошибок.

    Обычный ``load_json`` удобен рабочим экранам: при проблеме он возвращает
    безопасное пустое значение. Самодиагностике, напротив, важно отличить
    пустую базу от отсутствующего или повреждённого файла. Чтение использует
    тот же лок, но никогда не исправляет и не перезаписывает исходник.
    """
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _path_lock(normalized):
        if not os.path.exists(normalized):
            raise FileNotFoundError(normalized)
        return _load_unlocked(normalized, None, strict=True)


def save_json(path: str | os.PathLike[str], data: Any) -> None:
    """Атомарно сохранить JSON под локом."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        _save_unlocked(normalized, data)


def save_text(path: str | os.PathLike[str], text: str) -> None:
    """Атомарно сохранить UTF-8 текст под тем же локом, что и JSON."""
    if not isinstance(text, str):
        raise TypeError("text должен быть строкой")
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        _save_text_unlocked(normalized, text)


def load_text(path: str | os.PathLike[str], default: str = "") -> str:
    """Прочитать UTF-8 текст под тем же локом, что атомарная запись."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _path_lock(normalized):
        try:
            with open(normalized, "r", encoding="utf-8") as stream:
                return stream.read()
        except OSError:
            return default


def save_stream(path: str | os.PathLike[str], source: Any) -> None:
    """Атомарно сохранить бинарный поток, не загружая весь файл в память."""
    if not hasattr(source, "read"):
        raise TypeError("source должен быть читаемым потоком")
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    directory = os.path.dirname(normalized) or "."
    with _exclusive_path_lock(normalized):
        os.makedirs(directory, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=f".{os.path.basename(normalized)}.",
            suffix=".tmp",
            dir=directory,
        )
        try:
            with os.fdopen(fd, "wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, normalized)
            _fsync_directory(directory)
        except Exception:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise


def append_jsonl(path: str | os.PathLike[str], item: Any) -> None:
    """Надёжно дописать одну JSON-строку и сразу сбросить её на диск."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        os.makedirs(os.path.dirname(normalized) or ".", exist_ok=True)
        with open(normalized, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(normalized, 0o600)
        except OSError:
            pass


def _load_jsonl_unlocked(path: str, *, strict: bool = False) -> list[Any]:
    if not os.path.exists(path):
        return []
    items: list[Any] = []
    try:
        with open(path, "r", encoding="utf-8", errors="strict" if strict else "replace") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    items.append(json.loads(line))
                except json.JSONDecodeError:
                    if strict:
                        raise
                    continue
    except OSError as exc:
        log_module.log_error(f"JSONL load failed ({path}): {exc}")
        if strict:
            raise
        return []
    return items


def load_jsonl(
    path: str | os.PathLike[str], *, limit: int | None = None
) -> list[Any]:
    """Прочитать валидные JSONL-записи под тем же локом, что и запись."""
    if limit is not None and limit < 0:
        raise ValueError("limit не может быть отрицательным")
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _path_lock(normalized):
        items = _load_jsonl_unlocked(normalized)
        if limit is None:
            return items
        return items[-limit:] if limit else []


def _save_jsonl_unlocked(path: str, items: list[Any]) -> None:
    text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items)
    _save_text_unlocked(path, text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def mutate_jsonl(
    path: str | os.PathLike[str],
    mutator: Callable[[list[Any]], R],
) -> R:
    """Атомарный read-modify-write JSONL без потери параллельного append."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        items = _load_jsonl_unlocked(normalized, strict=True)
        result = mutator(items)
        _save_jsonl_unlocked(normalized, items)
        return result


def append_text(path: str | os.PathLike[str], text: str) -> None:
    """Дописать UTF-8 текст под локом и сбросить его на диск."""
    if not isinstance(text, str):
        raise TypeError("text должен быть строкой")
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        os.makedirs(os.path.dirname(normalized) or ".", exist_ok=True)
        with open(normalized, "a", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())


def append_text_once(path: str | os.PathLike[str], marker: str, text: str) -> bool:
    """Дописать text, только если marker ещё не встречается в файле —
    проверка и запись под ОДНИМ и тем же захватом лока, а не двумя
    отдельными (АУДИТ-КОДА-2026-08-23.md, DIA-04): раздельные
    "проверить, потом (может быть позже) дописать" оставляют окно между
    чтением и записью, где два потока оба видят marker отсутствующим и оба
    дописывают — маркер и данные дублируются. Возвращает True, если
    дописано, False — если marker уже был (дубликат отброшен)."""
    if not isinstance(text, str):
        raise TypeError("text должен быть строкой")
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        if marker and os.path.exists(normalized):
            try:
                with open(normalized, "r", encoding="utf-8") as stream:
                    if marker in stream.read():
                        return False
            except OSError:
                pass
        os.makedirs(os.path.dirname(normalized) or ".", exist_ok=True)
        with open(normalized, "a", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        return True


def harden_private_file(path: str | os.PathLike[str]) -> bool:
    """Ограничить существующий приватный файл правами текущего пользователя."""
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    if not os.path.isfile(normalized):
        return False
    try:
        os.chmod(normalized, 0o600)
        return True
    except OSError:
        return False


def mutate_json(
    path: str | os.PathLike[str],
    default: T,
    mutator: Callable[[T], R],
) -> R:
    """
    Атомарный цикл read-modify-write.

    Повреждённый существующий JSON намеренно не перезаписывается пустым:
    ошибка поднимается вызывающему коду, чтобы исходные данные можно было
    восстановить.
    """
    normalized = os.path.realpath(os.path.abspath(os.fspath(path)))
    with _exclusive_path_lock(normalized):
        data = _load_unlocked(normalized, default, strict=True)
        result = mutator(data)
        _save_unlocked(normalized, data)
        return result
