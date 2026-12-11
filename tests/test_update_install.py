"""Обновление и аварийное восстановление только на синтетическом профиле."""

import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import stat
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile, ZipInfo

import pytest

from scripts import update_install as installer


def _package(tmp, version, code):
    data = {name: text.encode() for name, text in code.items()}
    data["SPUTNIK_VERSION"] = (version + "\n").encode()
    modes = dict.fromkeys(data, 0o644)
    declared = {name: {"sha256": hashlib.sha256(value).hexdigest(), "mode": modes[name]}
                for name, value in data.items()}
    data["SPUTNIK_MANIFEST.json"] = json.dumps({
        "format": 1, "version": version, "files": declared,
    }).encode()
    modes["SPUTNIK_MANIFEST.json"] = 0o644
    path = tmp / (version + ".zip")
    with ZipFile(path, "w") as archive:
        for name, value in data.items():
            _add(archive, name, value, stat.S_IFREG | modes[name])
    return path, data, modes


def _add(archive, name, value, mode):
    info = ZipInfo("Джарвис/" + name)
    info.external_attr = mode << 16
    archive.writestr(info, value)


@pytest.fixture
def release(tmp_path):
    project = tmp_path / "app"
    project.mkdir()
    _, old, old_modes = _package(tmp_path, "1.0.0", {"app.py": "# старая", "obsolete.py": "# удаляемый модуль"})
    for name, data in old.items():
        (project / name).write_bytes(data)
    (project / "data").mkdir()
    (project / "data/user.txt").write_text("условная запись")
    (project / ".env").write_text("условная настройка")
    archive, new, modes = _package(tmp_path, "1.0.1", {"app.py": "# новая", "scripts/new/module.py": "# новый модуль"})
    kwargs = dict(allowed=old_modes | modes, baseline={name: hashlib.sha256(value).hexdigest() for name, value in old.items()},
                  release="1.0.1", previous_release="1.0.0")
    return project, archive, old, new, kwargs


def test_install_and_explicit_rollback_keep_profile_and_reject_replay(release):
    project, archive, old, new, kwargs = release
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: installer.install(project, archive, **kwargs), range(2)))
    assert sorted(results) == [False, True]
    assert not (project / "obsolete.py").exists()
    assert {n: (project / n).read_bytes() for n in new} == new
    assert installer.installed_state(project)["rollback_available"]
    assert (project / ".env").read_text() == "условная настройка"
    assert (project / "data/user.txt").read_text() == "условная запись"
    assert installer.rollback(project)
    assert {n: (project / n).read_bytes() for n in old} == old
    assert not (project / "scripts").exists()
    assert not installer.rollback(project)
    state = installer.installed_state(project)
    assert state["release"] == "1.0.0" and state["highest_release"] == "1.0.1"
    with pytest.raises(installer.UpdateError):
        installer.install(project, archive, **kwargs)


def test_local_changes_and_untracked_target_never_get_overwritten(release):
    project, archive, old, _, kwargs = release
    (project / "app.py").write_text("# локальная правка")
    with pytest.raises(installer.UpdateError):
        installer.install(project, archive, **kwargs)
    assert (project / "app.py").read_text() == "# локальная правка"
    (project / "app.py").write_bytes(old["app.py"])
    new = project / "scripts/new/module.py"
    new.parent.mkdir(parents=True)
    new.write_text("пользовательский файл")
    with pytest.raises(installer.UpdateError):
        installer.install(project, archive, **kwargs)
    assert new.read_text() == "пользовательский файл"
    assert installer.installed_state(project) == {}


@pytest.mark.parametrize("path", ["data/user.txt", "../app.py", ".env", "scripts/../test.py", "/app.py"])
def test_reject_extra_entries_and_traversal_even_if_in_bad_manifest(release, path):
    project, archive, old, _, kwargs = release
    with ZipFile(archive, "a") as zipped:
        _add(zipped, path, b"unexpected", stat.S_IFREG | 0o644)
    with pytest.raises(installer.UpdateError):
        installer.install(project, archive, **kwargs)
    kwargs["allowed"][path] = 0o644
    with pytest.raises(installer.UpdateError):
        installer.install(project, archive, **kwargs)
    assert (project / "app.py").read_bytes() == old["app.py"]


def test_reject_symlink_in_destination(release, tmp_path):
    project, archive, _, _, kwargs = release
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "scripts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(installer.UpdateError):
        installer.install(project, archive, **kwargs)
    assert not list(outside.iterdir())


def _die_after_first_file(project, archive, kwargs):
    writer = installer._write
    def interrupt(path, *args, **kw):
        writer(path, *args, **kw)
        if path.parent == project:
            os._exit(18)
    installer._write = interrupt
    installer.install(project, archive, **kwargs)


def test_crash_recovery_is_offline_and_next_install_can_retry(release):
    project, archive, old, _, kwargs = release
    process = multiprocessing.get_context("spawn").Process(target=_die_after_first_file, args=(project, archive, kwargs))
    process.start()
    process.join(timeout=20)
    assert process.exitcode == 18
    with pytest.raises(installer.UpdateError):
        installer.installed_state(project)
    assert installer.recover(project)
    assert not installer.recover(project)
    assert {n: (project / n).read_bytes() for n in old} == old
    assert installer.install(project, archive, **kwargs)


def test_changed_source_before_rollback_is_preserved(release):
    project, archive, _, _, kwargs = release
    installer.install(project, archive, **kwargs)
    (project / "app.py").write_text("# локально после обновления")
    with pytest.raises(installer.UpdateError):
        installer.rollback(project)
    assert (project / "app.py").read_text() == "# локально после обновления"


def test_invalid_manifest_and_archive_symlinks_do_not_replace_program(release):
    project, archive, old, _, kwargs = release
    with ZipFile(archive) as original:
        records = [(entry.filename.partition("/")[2], original.read(entry), entry.external_attr >> 16)
                   for entry in original.infolist()]
    for bad_mode, bad_text in [(stat.S_IFREG | 0o644, b"modified content"), (stat.S_IFLNK | 0o644, b"target")]:
        with ZipFile(archive, "w") as modified:
            for name, value, mode in records:
                _add(modified, name, bad_text if name == "app.py" else value, bad_mode if name == "app.py" else mode)
        with pytest.raises(installer.UpdateError):
            installer.install(project, archive, **kwargs)
        assert (project / "app.py").read_bytes() == old["app.py"]


def test_rollback_preserves_new_user_content_in_introduced_directory(release):
    project, archive, _, _, kwargs = release
    assert installer.install(project, archive, **kwargs)
    user_note = project / "scripts/new/note.txt"
    user_note.write_text("тестовая заметка")
    assert installer.rollback(project)
    assert user_note.read_text() == "тестовая заметка"
    assert not (user_note.parent / "module.py").exists()


def test_does_not_overwrite_executable_bit_edited_after_install(release):
    project, archive, _, _, kwargs = release
    assert installer.install(project, archive, **kwargs)
    (project / "app.py").chmod(0o755)
    with pytest.raises(installer.UpdateError):
        installer.rollback(project)
    assert stat.S_IMODE((project / "app.py").stat().st_mode) == 0o755
