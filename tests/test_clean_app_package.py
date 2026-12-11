import ast
from pathlib import Path, PurePosixPath
import plistlib
import shutil
import stat
import unicodedata
from zipfile import ZipFile

import pytest

from scripts import package_clean_app as package


def test_zip_uses_only_runtime_files_and_preserves_relative_launcher(tmp_path):
    project = tmp_path / "source"
    for member in [*(f"{name}.py" for name in package.MODULES), *package.FILES, *package.EXECUTABLES]:
        target = project / member
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(package.PROJECT / member, target)
    # Лишние файлы включают локальные изменения внутри допустимых каталогов.
    extras = [
        ".env", ".git/config", "data/jarvis.db", "pamyat.json", "logs/session.log",
        "tests/fixture.py", "scripts/run_owner_acceptance.py", "docs/cabinet.jpg",
        "skills/моя-заметка.md", "interface/assets/private.png", "new_module.py",
        "Джарвис.app/Contents/Resources/profile.json",
    ]
    for name in extras:
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"private-test-sentinel")

    archive = tmp_path / "clean.zip"
    package.build_archive(project, archive)
    with ZipFile(archive) as zipped:
        files = {PurePosixPath(item.filename).relative_to(package.FOLDER): item for item in zipped.infolist()}
        assert all(not path.is_absolute() and ".." not in path.parts for path in files)
        assert set(map(PurePosixPath, extras)).isdisjoint(files)
        assert {path.parts[0] for path in files if len(path.parts) > 1} == {
            "Джарвис.app", "interface", "scripts", "skills",
        }
        for name in ("app.py", "local_model_setup.py", "requirements_core.txt", "requirements_runtime.txt",
                     "scripts/run_local_owner.py", "scripts/launcher_lifecycle.py", "interface/index.html"):
            assert PurePosixPath(name) in files
        contents = PurePosixPath("Джарвис.app/Contents")
        info = plistlib.loads(zipped.read(files[contents / "Info.plist"]))
        bundle = contents / "MacOS" / info["CFBundleExecutable"]
        launcher = contents / "Resources" / "Джарвис.command"
        assert "../Resources/Джарвис.command" in zipped.read(files[bundle]).decode()
        assert 'SCRIPT_DIR/../../..' in zipped.read(files[launcher]).decode()
        stop = PurePosixPath("Стоп-Джарвис.command")
        for path in (bundle, launcher, contents / "Resources" / "Прогресс.command", stop):
            assert stat.S_IMODE(files[path].external_attr >> 16) == 0o755
        assert zipped.testzip() is None

    previous = archive.read_bytes()
    runtime = project / "app.py"
    original = runtime.read_bytes()
    runtime.write_bytes(original + b"\n# local change\n")
    with pytest.raises(ValueError, match="манифест"):
        package.build_archive(project, archive)
    assert archive.read_bytes() == previous
    runtime.write_bytes(original)

    # Исходная директория может содержать symlink с разрешённым именем.
    logo = project / "interface/assets/jarvis-brain-neural-core-v1.png"
    logo.unlink()
    logo.symlink_to(project / "interface/assets/private.png")
    with pytest.raises(ValueError):
        package.build_archive(project, archive)
    assert archive.read_bytes() == previous


def test_runtime_local_python_imports_are_all_in_the_package():
    local = {unicodedata.normalize("NFC", p.stem) for p in package.PROJECT.glob("*.py")}
    installed = set(package.MODULES)
    for name in package.MODULES:
        tree = ast.parse((package.PROJECT / f"{name}.py").read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = {alias.name.partition(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                modules = {(node.module or "").partition(".")[0]}
            else:
                continue
            assert (modules & local) <= installed, (name, modules - installed)
