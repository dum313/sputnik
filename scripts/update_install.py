"""Транзакционная замена проверенного кода. Вызов install/recover/rollback требует остановленного приложения."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import unicodedata
import uuid
from zipfile import BadZipFile, ZipFile

_CONTROL = ".sputnik-update"
_MANIFEST = "SPUTNIK_MANIFEST.json"
_VERSION = "SPUTNIK_VERSION"
_MAX_FILE = 64 * 1024 * 1024
_MAX_TOTAL = 192 * 1024 * 1024


class UpdateError(RuntimeError):
    """Обновление не применено или требует восстановления кода."""


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", value):
        raise UpdateError("Некорректная версия обновления.")
    return tuple(map(int, value.split(".")))


def _check_names(names):
    # Второй барьер помимо списка доверенного выпуска. Профили, настройки и логи
    # никогда не были компонентами приложения, даже при повреждённом журнале.
    canonical = set()
    for name in names:
        if not isinstance(name, str) or not name or len(name) > 500:
            raise UpdateError("Некорректное имя компонента.")
        parts = name.split("/")
        if (any(not p or p.startswith(".") for p in parts) or "\\" in name or ":" in name
                or any(ord(c) < 32 for c in name)):
            raise UpdateError("Недопустимый путь компонента.")
        key = unicodedata.normalize("NFC", name).casefold()
        if key in canonical:
            raise UpdateError("Повторяющийся путь компонента.")
        canonical.add(key)
        if len(parts) == 1:
            eligible = (name.endswith((".py", ".command")) or name in {"LICENSE", _MANIFEST, _VERSION}
                        or re.fullmatch(r"requirements(?:_[a-z0-9]+)?\.txt", name))
        else:
            eligible = ((parts[0] == "scripts" and name.endswith((".py", ".js")))
                        or (parts[0] == "skills" and len(parts) == 2 and name.endswith(".md"))
                        or (parts[0] == "interface" and name.endswith((".html", ".css", ".js", ".png", ".svg", ".woff2")))
                        or (parts[:2] == ["Джарвис.app", "Contents"] and
                            (name.endswith((".plist", ".command")) or parts[2:3] == ["MacOS"])))
        if not eligible:
            raise UpdateError("Файл за пределами программного пакета.")


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, data, mode=0o600, *, staging=None):
    with tempfile.NamedTemporaryFile(dir=staging or path.parent, prefix=".replace-", delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            os.replace(tmp, path)
            _fsync_dir(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def _json(path, value):
    _write(path, json.dumps(value, ensure_ascii=False).encode())


def _regular(path):
    """Отсутствие отличается от ссылки, устройства и недоступного файла."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UpdateError("Компонент недоступен или заменён ссылкой.") from exc
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE:
            raise UpdateError("Компонент должен быть обычным файлом допустимого размера.")
        data = src.read(_MAX_FILE + 1)
        if len(data) > _MAX_FILE or len(data) != info.st_size:
            raise UpdateError("Файл изменился во время чтения.")
        return data, stat.S_IMODE(info.st_mode)


def _load(path, default=None):
    item = _regular(path)
    if item is None:
        return default
    try:
        return json.loads(item[0])
    except (ValueError, UnicodeError) as exc:
        raise UpdateError("Повреждены метаданные обновления.") from exc


@contextmanager
def _lock(project, *, create=True):
    control = project / _CONTROL
    if create:
        control.mkdir(mode=0o700, exist_ok=True)
    try:
        info = control.lstat()
    except FileNotFoundError:
        yield None
        return
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise UpdateError("Некорректный приватный каталог обновлений.")
    _fsync_dir(project)
    fd = os.open(control / "lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UpdateError("Некорректный замок обновления.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield control
    finally:
        os.close(fd)


def _path(root, name, *, create=False):
    parent = root
    for segment in name.split("/")[:-1]:
        child = parent / segment
        if create:
            try:
                child.mkdir()
                _fsync_dir(parent)
            except FileExistsError:
                pass
        try:
            info = child.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISDIR(info.st_mode):
                raise UpdateError("Родительский каталог компонента изменён.")
        parent = child
    return root / name


def _snapshot(project, expected, modes=None):
    _check_names(expected)
    result = {}
    for name, digest in expected.items():
        item = _regular(_path(project, name))
        if (not item or _hash(item[0]) != digest or item[1] & ~0o777
                or modes is not None and item[1] != modes[name]):
            raise UpdateError(f"Локальный компонент изменён: {name}")
        result[name] = item
    return result


def _metadata(release, items):
    return {"release": release, "hashes": {n: _hash(d) for n, (d, _) in items.items()},
            "modes": {n: m for n, (_, m) in items.items()}}


def _archive(path, allowed, release):
    items = {}
    try:
        with ZipFile(path) as reader:
            listing = reader.infolist()
            if sum(i.file_size for i in listing) > _MAX_TOTAL or len(listing) > len(allowed):
                raise UpdateError("Размер или состав пакета не соответствует разрешённому.")
            for entry in listing:
                folder, sep, name = entry.filename.partition("/")
                expected = allowed.get(name)
                if (folder != "Джарвис" or not sep or expected not in (0o644, 0o755) or name in items
                        or entry.file_size > _MAX_FILE or entry.flag_bits & 1
                        or entry.external_attr >> 16 != stat.S_IFREG | expected):
                    raise UpdateError("Недопустимый файл или права в пакете обновления.")
                items[name] = reader.read(entry), expected
        manifest = json.loads(items[_MANIFEST][0])
        files = {n: {"sha256": _hash(data), "mode": mode}
                 for n, (data, mode) in items.items() if n != _MANIFEST}
        if (items[_VERSION][0] != (release + "\n").encode() or manifest.get("format") != 1
                or manifest.get("version") != release or manifest.get("files") != files):
            raise UpdateError("Состав или версия не совпадают с манифестом выпуска.")
    except (BadZipFile, KeyError, ValueError, AttributeError, NotImplementedError) as exc:
        raise UpdateError("Некорректный архив выпуска.") from exc
    return items


def _tx_path(control, txid):
    if not isinstance(txid, str) or not re.fullmatch(r"tx-[0-9a-f]{32}", txid):
        raise UpdateError("Некорректная транзакция установки.")
    path = control / txid
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise UpdateError("Недоступна сохранённая копия программных файлов.")
    return path


def _put_snapshot(tx, name, items):
    # Плоские имена по хешу позволяют переиспользовать одинаковые данные.
    blobs = tx / name
    blobs.mkdir(mode=0o700)
    for data, _ in items.values():
        dest = blobs / _hash(data)
        if not dest.exists():
            _write(dest, data)
    _fsync_dir(tx)


def _get_snapshot(tx, name, meta):
    blobs = tx / name
    if not stat.S_ISDIR(blobs.lstat().st_mode):
        raise UpdateError("Снимок программных файлов недоступен.")
    hashes, modes = meta["hashes"], meta["modes"]
    _check_names(hashes)
    if hashes.keys() != modes.keys():
        raise UpdateError("Повреждён список компонентов.")
    items = {}
    for key, digest in hashes.items():
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(modes[key]) is not int or not 0 <= modes[key] <= 0o777):
            raise UpdateError("Повреждён снимок компонентов.")
        item = _regular(blobs / digest)
        if item is None or _hash(item[0]) != digest:
            raise UpdateError("Контрольная сумма сохранённой копии не совпала.")
        items[key] = item[0], modes[key]
    return items


def _apply(project, before, after):
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        dest = _path(project, name)
        actual = _regular(dest)
        if actual == new:
            continue
        if actual != old:
            raise UpdateError(f"Компонент изменён во время установки: {name}")
        if new is None:
            dest.unlink()
            _fsync_dir(dest.parent)
        else:
            dest = _path(project, name, create=True)
            _write(dest, *new, staging=project / _CONTROL)


def _missing_dirs(project, names):
    return sorted({str(parent) for name in names for parent in Path(name).parents
                   if parent != Path(".") and not (project / parent).exists()})


def _clean_dirs(project, directories, names):
    parents = {str(p) for name in names for p in Path(name).parents if p != Path(".")}
    if not set(directories) <= parents:
        raise UpdateError("Повреждён список каталогов транзакции.")
    for directory in sorted(directories, key=lambda p: p.count("/"), reverse=True):
        dest = _path(project, directory)
        try:
            dest.rmdir()
            _fsync_dir(dest.parent)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY:
                raise


def _prune(control, retained):
    for child in control.iterdir():
        if child.name.startswith(".replace-") and not child.is_dir():
            child.unlink(missing_ok=True)
        if re.fullmatch(r"tx-[0-9a-f]{32}", child.name) and child.name not in retained:
            if not child.is_symlink() and child.is_dir():
                shutil.rmtree(child)


def _recover(project, control, allowed=None):
    pending = _load(control / "pending.json")
    state = _load(control / "state.json", {})
    if pending is None:
        _prune(control, {state.get("backup")})
        return False
    tx = _tx_path(control, pending)
    record = _load(tx / "record.json")
    if state.get("txid") != pending:
        before = _get_snapshot(tx, "before", record["before"])
        after = _get_snapshot(tx, "after", record["after"])
        if allowed is not None and not (before.keys() | after.keys()) <= allowed.keys():
            raise UpdateError("Восстановление требует состава исходного выпуска.")
        _apply(project, after, before)
        _clean_dirs(project, record["created_dirs"], after.keys())
    else:
        _check_names(record["before"]["hashes"])
        _clean_dirs(project, record["cleanup_after"], record["before"]["hashes"])
    (control / "pending.json").unlink()
    _fsync_dir(control)
    _prune(control, {state.get("backup")})
    return True


def recover(project, *, allowed=None):
    """Восстановить завершённое состояние до запуска приложения, без сети."""
    project = Path(project).resolve(strict=True)
    with _lock(project, create=False) as control:
        return _recover(project, control, allowed) if control else False


def installed_state(project):
    """Прочитать установленную версию без замены кода работающего приложения."""
    project = Path(project).resolve(strict=True)
    with _lock(project, create=False) as control:
        if not control:
            return {}
        if _load(control / "pending.json") is not None:
            raise UpdateError("Установка прервана. Требуется восстановление при остановленном Спутнике.")
        state = _load(control / "state.json", {})
        if not state:
            return {}
        return {key: state[key] for key in ("release", "highest_release", "hashes", "modes")} | {
            "rollback_available": bool(state.get("backup"))}


def _commit(project, control, before_meta, before, after_meta, after, highest, *, keep_backup, cleanup_after=()):
    txid = "tx-" + uuid.uuid4().hex
    tx = control / txid
    tx.mkdir(mode=0o700)
    _put_snapshot(tx, "before", before)
    _put_snapshot(tx, "after", after)
    _json(tx / "record.json", {"before": before_meta, "after": after_meta,
                                 "created_dirs": _missing_dirs(project, after), "cleanup_after": cleanup_after})
    _json(control / "pending.json", txid)
    try:
        _apply(project, before, after)
        _json(control / "state.json", {**after_meta, "highest_release": highest,
                                      "txid": txid, "backup": txid if keep_backup else None})
    except Exception:
        # Повторный запуск recover() также безопасен при обрыве самого восстановления.
        _recover(project, control)
        raise
    _recover(project, control)


def install(project, archive, *, allowed, baseline, release, previous_release=""):
    """Установить выпуск. allowed задаёт объединение доверенных путей и целевые права."""
    project = Path(project).resolve(strict=True)
    _version(release)
    _version(previous_release)
    _check_names(allowed)
    if not baseline.keys() <= allowed.keys():
        raise UpdateError("Базовый список содержит посторонние пути.")
    with _lock(project) as control:
        _recover(project, control)
        state = _load(control / "state.json", {})
        if state.get("release") == release:
            _snapshot(project, state["hashes"], state["modes"])
            return False
        if state and (state["release"] != previous_release or state["hashes"] != baseline):
            raise UpdateError("Установленная версия изменилась. Проверьте обновления ещё раз.")
        highest = state.get("highest_release", previous_release)
        if _version(release) <= _version(highest):
            raise UpdateError("Этот выпуск уже установлен или ранее был отменён.")
        before = _snapshot(project, baseline, state.get("modes"))
        if before.get(_VERSION, (None,))[0] != (previous_release + "\n").encode():
            raise UpdateError("Исходная версия изменилась.")
        after = _archive(archive, allowed, release)
        for name in after.keys() - before.keys():
            if _regular(_path(project, name)) is not None:
                raise UpdateError(f"На месте нового компонента уже существует файл: {name}")
        _commit(project, control, _metadata(previous_release, before), before,
                _metadata(release, after), after, release, keep_backup=True)
        return True


def rollback(project, *, allowed=None):
    """Вернуть предыдущий выпуск, сохранив верхнюю границу принятых версий."""
    project = Path(project).resolve(strict=True)
    with _lock(project, create=False) as control:
        if not control:
            return False
        _recover(project, control)
        state = _load(control / "state.json", {})
        if not state.get("backup"):
            return False
        tx = _tx_path(control, state["backup"])
        record = _load(tx / "record.json")
        old_meta = record["before"]
        before = _snapshot(project, state["hashes"], state["modes"])
        after = _get_snapshot(tx, "before", old_meta)
        if allowed is not None and not (before.keys() | after.keys()) <= allowed.keys():
            raise UpdateError("Откат требует состава предыдущего выпуска.")
        for name in after.keys() - before.keys():
            if _regular(_path(project, name)) is not None:
                raise UpdateError(f"Нельзя заменить существующий файл при откате: {name}")
        _commit(project, control, _metadata(state["release"], before), before,
                old_meta, after, state["highest_release"], keep_backup=False, cleanup_after=record["created_dirs"])
        return True
