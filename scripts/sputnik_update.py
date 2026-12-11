"""Публичные релизы Спутника: проверка, подготовка ZIP и локальная установка."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import ssl
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

if __package__:
    from . import update_install
else:
    # Штатные launcher и LaunchAgent вызывают Python в isolated mode (-I).
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import update_install


PROJECT = Path(__file__).resolve().parents[1]
API = "https://api.github.com/repos/dum313/sputnik/releases"
ASSET = "sputnik-mac.zip"
TAG = "sputnik-v"
PREFIX = "Джарвис/"
VERSION = "SPUTNIK_VERSION"
MANIFEST = "SPUTNIK_MANIFEST.json"
MAX_METADATA = 2 * 1024 * 1024
MAX_ASSET = 128 * 1024 * 1024
CHUNK = 128 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")
RELEASE = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


class ReleaseError(ValueError):
    """Данные релиза не соответствуют протоколу обновлений."""


class NetworkError(RuntimeError):
    """GitHub недоступен."""


class MissingRelease(NetworkError):
    """GitHub не опубликовал запрошенный релиз."""


def version_tuple(value):
    if not isinstance(value, str) or not RELEASE.fullmatch(value):
        raise ReleaseError("Некорректный номер версии Спутника.")
    return tuple(int(part) for part in value.split("."))


def _marker(raw):
    try:
        value = raw.decode("ascii").removesuffix("\n")
    except UnicodeError as exc:
        raise ReleaseError("Повреждён номер версии Спутника.") from exc
    version_tuple(value)
    if raw != (value + "\n").encode("ascii"):
        raise ReleaseError("Повреждён номер версии Спутника.")
    return value


def _small_file(path, limit=MAX_METADATA):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ReleaseError("Ожидался обычный файл.")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ReleaseError("Превышен допустимый размер метаданных.")
    return raw


class _GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        hosts = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
        if (req.get_header("Accept") != "application/octet-stream" or parts.scheme != "https"
                or parts.netloc not in hosts or parts.fragment):
            raise ReleaseError("GitHub вернул неожиданный адрес пакета.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextlib.contextmanager
def _response(url, accept):
    # Отправляем только публичный запрос, независимо от окружения владельца.
    ctx = ssl.create_default_context()
    if sys.platform == "darwin" and Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ctx), _GitHubRedirect())
    req = Request(url, headers={"Accept": accept, "User-Agent": "Sputnik-Mac-Updater",
                                "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with opener.open(req, timeout=10) as stream:
            if stream.status != 200:
                raise NetworkError("GitHub вернул неполный ответ.")
            yield stream
    except HTTPError as exc:
        if exc.code == 404:
            raise MissingRelease("Публичный выпуск не найден.") from exc
        if exc.code in (403, 429):
            raise NetworkError("GitHub временно ограничил запросы. Повторите позднее.") from exc
        raise NetworkError("GitHub временно недоступен.") from exc
    except (TimeoutError, URLError, ConnectionError, HTTPException) as exc:
        raise NetworkError("Не удалось связаться с GitHub. Проверьте подключение.") from exc


@dataclass(frozen=True)
class Release:
    version: str
    asset_id: int
    size: int
    digest: str


def find_release(version=None):
    suffix = "/latest"
    if version is not None:
        version_tuple(version)
        suffix = "/tags/" + TAG + version
    with _response(API + suffix, "application/vnd.github+json") as stream:
        raw = stream.read(MAX_METADATA + 1)
    if len(raw) > MAX_METADATA:
        raise ReleaseError("Слишком большой ответ каталога релизов.")
    try:
        data = json.loads(raw)
        tag = data["tag_name"]
        if not isinstance(tag, str) or not tag.startswith(TAG):
            raise ValueError
        number = tag[len(TAG):]
        version_tuple(number)
        if (version is not None and number != version) or data["draft"] is not False or data["prerelease"] is not False:
            raise ValueError
        matches = [entry for entry in data["assets"] if entry["name"] == ASSET]
        entry, = matches
        asset_id, size = entry["id"], entry["size"]
        if (entry["state"] != "uploaded" or type(asset_id) is not int or asset_id <= 0
                or type(size) is not int or not 0 < size <= MAX_ASSET):
            raise ValueError
        digest = entry["digest"]
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError
        return Release(number, asset_id, size, digest[7:])
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise ReleaseError("Релиз GitHub не содержит проверяемого стабильного пакета Спутника.") from exc


def download(release, file):
    received = 0
    digest = hashlib.sha256()
    deadline = time.monotonic() + 120
    with _response(f"{API}/assets/{release.asset_id}", "application/octet-stream") as stream:
        while chunk := stream.read(CHUNK):
            received += len(chunk)
            if received > release.size:
                raise ReleaseError("Размер ZIP не совпадает с опубликованным.")
            if time.monotonic() > deadline:
                raise NetworkError("Загрузка ZIP превысила время ожидания.")
            file.write(chunk)
            digest.update(chunk)
    if received != release.size or digest.hexdigest() != release.digest:
        raise ReleaseError("Контрольная сумма или размер ZIP не совпали с данными GitHub.")
    file.flush()
    os.fsync(file.fileno())


def _inventory(raw, version):
    try:
        data = json.loads(raw)
        files = data["files"]
        if type(data["format"]) is not int or data["format"] != 1 or data["version"] != version or not isinstance(files, dict):
            raise ValueError
        if not 1 <= len(files) <= 10000 or VERSION not in files or MANIFEST in files:
            raise ValueError
        digests, modes = {}, {}
        for path, item in files.items():
            parts = PurePosixPath(path).parts
            if (not parts or path != "/".join(parts) or any(p.startswith(".") or p == ".." for p in parts)
                    or "\\" in path or ":" in path or PurePosixPath(path).is_absolute()):
                raise ValueError
            checksum, mode = item["sha256"], item["mode"]
            if not isinstance(checksum, str) or not DIGEST.fullmatch(checksum) or mode not in (0o644, 0o755):
                raise ValueError
            modes[path], digests[path] = mode, checksum
        if digests[VERSION] != hashlib.sha256((version + "\n").encode("ascii")).hexdigest():
            raise ValueError
        modes[MANIFEST], digests[MANIFEST] = 0o644, hashlib.sha256(raw).hexdigest()
        return digests, modes
    except (TypeError, ValueError, KeyError, UnicodeError) as exc:
        raise ReleaseError("Повреждён перечень файлов выпуска.") from exc


def _zip_inventory(path, version):
    try:
        with ZipFile(path) as archive:
            marker = archive.getinfo(PREFIX + VERSION)
            manifest = archive.getinfo(PREFIX + MANIFEST)
            if marker.file_size > 40 or manifest.file_size > MAX_METADATA:
                raise ValueError
            if _marker(archive.read(marker)) != version:
                raise ValueError
            digests, modes = _inventory(archive.read(manifest), version)
            names = archive.namelist()
            if len(names) != len(digests) or set(names) != {PREFIX + name for name in digests}:
                raise ValueError
            return digests, modes
    except (BadZipFile, KeyError, ValueError, RuntimeError) as exc:
        raise ReleaseError("ZIP не соответствует версии и перечню файлов выпуска.") from exc


def _stage_dir(project):
    folder = project / ".sputnik-release"
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ReleaseError("Папка подготовки обновлений должна принадлежать владельцу Mac и быть закрытой.")
    return folder


@contextlib.contextmanager
def _locked(folder):
    fd = os.open(folder / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _read_json(path):
    try:
        value = json.loads(_small_file(path))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except FileNotFoundError:
        return {}
    except (ValueError, UnicodeError) as exc:
        raise ReleaseError("Повреждено состояние подготовки обновления.") from exc


def _write_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            f.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def _pending(folder):
    metadata = _read_json(folder / "pending.json")
    if metadata:
        for key in ("current", "version"):
            version_tuple(metadata.get(key))
        if any(not isinstance(metadata.get(k), str) or not DIGEST.fullmatch(metadata[k])
               for k in ("digest", "baseline")):
            raise ReleaseError("Повреждены метаданные подготовленного пакета.")
    return metadata


def _clear_pending(folder, metadata):
    (folder / "pending.json").unlink(missing_ok=True)
    if metadata:
        (folder / (metadata["digest"] + ".zip")).unlink(missing_ok=True)


def _describe(project, folder):
    current = _marker(_small_file(project / VERSION, 40))
    installed = update_install.installed_state(project)
    pending = _pending(folder)
    last = _read_json(folder / "checked.json")
    latest = last.get("latest")
    highest = installed.get("highest_release") or current
    state, message = "current", "Установленная версия " + current + "."
    if pending:
        state, message = "pending", "Обновление подготовлено для установки."
    elif latest and version_tuple(latest) > version_tuple(highest):
        state, message = "available", "Доступна новая версия."
    elif version_tuple(highest) > version_tuple(current):
        state, message = "rollback_held", "После отката автоматическая установка ждёт следующего выпуска."
    return dict(ok=True, changed=False, state=state, message=message, current=current, latest=latest,
                pending=pending.get("version"), rollback_available=bool(installed.get("rollback_available")))


def _check_version(current, highest, latest):
    number = version_tuple(latest)
    if number < version_tuple(current):
        raise ReleaseError("Опубликованный выпуск старее установленного. Установка отклонена.")
    if number > version_tuple(current) and number <= version_tuple(highest):
        return "held"
    return "current" if number == version_tuple(current) else "upgrade"


def _archive_hash(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as archive:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_ASSET:
            raise ReleaseError("Подготовленный ZIP недоступен.")
        actual = hashlib.sha256()
        while chunk := archive.read(CHUNK):
            actual.update(chunk)
        return actual.hexdigest()


def online(project, folder, *, stage):
    current = _marker(_small_file(project / VERSION, 40))
    installed = update_install.installed_state(project)
    try:
        release = find_release()
    except MissingRelease:
        result = _describe(project, folder)
        result.update(state="no_release", message="В GitHub пока нет стабильного выпуска.")
        return result
    verdict = _check_version(current, installed.get("highest_release") or current, release.version)
    with _locked(folder):
        _write_json(folder / "checked.json", {"latest": release.version})
        if verdict != "upgrade" or not stage:
            return _describe(project, folder)
        try:
            ready = _pending(folder)
            if (ready.get("version") == release.version and ready.get("current") == current
                    and ready["digest"] == release.digest
                    and _archive_hash(folder / (release.digest + ".zip")) == release.digest):
                return _describe(project, folder)
        except (FileNotFoundError, ReleaseError):
            # Повторная загрузка исправляет незавершённую запись или повреждённый ZIP.
            pass

    base = _small_file(project / MANIFEST)
    baseline, _ = _inventory(base, current)
    if installed:
        if installed["release"] != current or installed["hashes"] != baseline:
            raise ReleaseError("Локальный перечень файлов расходится с установленным выпуском.")
    else:
        # Первая установка в распакованную копию: подтвердить исходный перечень
        # независимо от файлов на диске. Пользовательские правки сохраняются.
        initial = find_release(current)
        with tempfile.NamedTemporaryFile(dir=folder) as source:
            download(initial, source)
            published_hashes, _ = _zip_inventory(source.name, current)
        if published_hashes != baseline:
            raise ReleaseError("Локальная копия отличается от опубликованного исходного выпуска.")

    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        path = Path(stream.name)
        try:
            download(release, stream)
            _zip_inventory(path, release.version)
            with _locked(folder):
                state = update_install.installed_state(project)
                active = _marker(_small_file(project / VERSION, 40))
                if active != current or _check_version(active, state.get("highest_release") or active, release.version) != "upgrade":
                    raise ReleaseError("Версия уже изменилась. Повторите проверку.")
                try:
                    old = _pending(folder)
                except ReleaseError:
                    old = {}
                if old and (version_tuple(old["version"]) > version_tuple(release.version)
                            or old["version"] == release.version and old["digest"] != release.digest):
                    raise ReleaseError("Подготовлен более новый или другой пакет этого выпуска.")
                os.replace(path, folder / (release.digest + ".zip"))
                _write_json(folder / "pending.json", {"version": release.version, "digest": release.digest,
                            "current": current, "baseline": baseline[MANIFEST]})
                if old and old["digest"] != release.digest:
                    (folder / (old["digest"] + ".zip")).unlink(missing_ok=True)
                return _describe(project, folder)
        finally:
            path.unlink(missing_ok=True)


def _apply(project, folder, pending):
    version = pending["version"]
    state = update_install.installed_state(project)
    current = _marker(_small_file(project / VERSION, 40))
    if current == version and state.get("release") == current:
        return False  # Прерывание после фиксации движком, до удаления указателя.
    if pending["current"] != current or _check_version(current, state.get("highest_release") or current, version) != "upgrade":
        raise ReleaseError("Подготовленный пакет устарел.")
    digest = pending["digest"]
    path = folder / (digest + ".zip")
    if _archive_hash(path) != digest:
        raise ReleaseError("Контрольная сумма подготовленного ZIP изменилась.")
    base = _small_file(project / MANIFEST)
    if hashlib.sha256(base).hexdigest() != pending["baseline"]:
        raise ReleaseError("Исходный перечень файлов изменился после загрузки.")
    baseline, modes = _inventory(base, current)
    _, target_modes = _zip_inventory(path, version)
    return update_install.install(project, path, allowed={**modes, **target_modes}, baseline=baseline,
                                  release=version, previous_release=current)


def execute(action, project):
    folder = _stage_dir(project)
    if action in ("sync", "check"):
        return online(project, folder, stage=action == "sync")
    with _locked(folder):
        if action == "status":
            return _describe(project, folder)
        changed = update_install.recover(project)
        if action == "activate":
            pending = _pending(folder)
            if pending:
                changed = _apply(project, folder, pending) or changed
                _clear_pending(folder, pending)
        elif action == "rollback":
            changed = update_install.rollback(project) or changed
            if changed:
                _clear_pending(folder, _pending(folder))
        elif action != "recover":
            raise ValueError("Неизвестное действие.")
        try:
            result = _describe(project, folder)
        except (ReleaseError, OSError):
            if action != "recover":
                raise
            # Производный кэш загрузок не должен блокировать запуск целого приложения.
            result = {"ok": True, "state": "recovered", "message": "Повторите подготовку обновления.",
                      "current": _marker(_small_file(project / VERSION, 40)), "latest": None,
                      "pending": None, "rollback_available": False}
        if changed:
            states = {"activate": ("installed", "Обновление установлено."),
                      "recover": ("recovered", "Восстановлена согласованная версия программы."),
                      "rollback": ("rolled_back", "Восстановлена предыдущая версия.")}
            result["state"], result["message"] = states[action]
        result["changed"] = changed
        return result


def _require_idle_lease(project):
    # Передан родителем, который уже проверил отсутствие работающего кабинета.
    value = os.environ.get("SPUTNIK_UPDATE_LOCK_FD", "")
    if value.isascii() and value.isdecimal() and len(value) <= 9:
        fd = int(value)
        try:
            lease = (project / "logs/.sputnik-runtime.lock").lstat()
            if stat.S_ISREG(lease.st_mode) and os.path.samestat(lease, os.fstat(fd)):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
        except OSError:
            pass
    raise update_install.UpdateError("Для установки или отката запустите штатный механизм обновления Спутника.")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "check", "sync", "activate", "recover", "rollback"))
    action = parser.parse_args(argv).action
    try:
        if action in ("activate", "recover", "rollback"):
            _require_idle_lease(PROJECT)
        result = execute(action, PROJECT)
    except NetworkError as exc:
        result = {"ok": False, "state": "network_error", "message": str(exc)}
    except ReleaseError as exc:
        result = {"ok": False, "state": "invalid_release", "message": str(exc)}
    except update_install.UpdateError as exc:
        result = {"ok": False, "state": "install_error", "message": str(exc)}
    except (OSError, BadZipFile) as exc:
        result = {"ok": False, "state": "io_error", "message": "Не удалось прочитать или записать файлы обновления."}
    result.setdefault("changed", False)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
