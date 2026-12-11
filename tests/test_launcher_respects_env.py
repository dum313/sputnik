# -*- coding: utf-8 -*-
"""Холодный старт подготавливает кабинет, не выбирая модель за владельца."""

import os
import platform
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LAUNCHER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "Джарвис.app", "Contents", "Resources", "Джарвис.command",
)


def _launcher_text() -> str:
    with open(LAUNCHER, encoding="utf-8") as f:
        return f.read()


def test_launcher_exists():
    assert os.path.exists(LAUNCHER), "лаунчер на месте"


def test_launcher_leaves_model_configuration_to_app():
    assert re.search(r'(?m)^\s*(?:export\s+)?EMBEDDED_MODEL(?:_PATH)?=', _launcher_text()) is None


def _launcher_function(name):
    return re.search(rf"(?ms)^{name}\(\) \{{.*?^\}}", _launcher_text()).group(0)


def test_check_python_requires_native_architecture():
    bash = ["bash", "-c", 'native_python() { "$@"; }\n' + _launcher_function("check_python")
            + '\nNATIVE_ARCH=$1; check_python "$2"', "launcher-probe"]
    assert subprocess.run([*bash, platform.machine(), sys.executable], timeout=15).returncode == 0
    assert subprocess.run([*bash, "wrong-architecture", sys.executable], timeout=15).returncode != 0


def _prepare_environment(project):
    bootstrap = project / "bootstrap-python"
    bootstrap.write_text(
        '#!/bin/bash\n'
        '[[ "$1 $2 $3" = "-I -m venv" ]] || exit 11\n'
        'mkdir -p "$4/bin"\n'
        'printf "#!/bin/sh\\nexit 0\\n" > "$4/bin/python3"\n'
        'chmod +x "$4/bin/python3"\n'
        'touch "$PROJECT_DIR/venv-created"\n',
        encoding="utf-8",
    )
    bootstrap.chmod(0o700)
    snippet = (
        'fail() { printf "%s\\n" "$1" >&2; exit 1; }\n'
        'native_python() { "$@"; }\n'
        'check_python() { [ -x "$1" ]; }\n'
        'find_bootstrap_python() { printf "%s\\n" "$PROJECT_DIR/bootstrap-python"; }\n'
        + _launcher_function("prepare_python_environment") + '\nprepare_python_environment'
    )
    return subprocess.run(["bash", "-c", snippet], cwd=project, capture_output=True,
                          env=dict(os.environ, PROJECT_DIR=str(project), NATIVE_ARCH="arm64",
                                   PY=str(project / ".venv/bin/python3")),
                          text=True, timeout=15)


def test_first_launch_creates_venv_if_missing(tmp_path):
    result = _prepare_environment(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".venv/bin/python3").is_file()
    assert (tmp_path / "venv-created").is_file()


def test_first_launch_does_not_replace_existing_broken_venv(tmp_path):
    broken = tmp_path / ".venv"
    broken.mkdir()
    sentinel = broken / "keep-me"
    sentinel.touch()
    result = _prepare_environment(tmp_path)
    assert result.returncode != 0
    assert "Окружение .venv не запускается" in result.stderr
    assert sentinel.is_file()
    assert not (tmp_path / "venv-created").exists()


def test_launcher_syntax_valid():
    result = subprocess.run(["bash", "-n", LAUNCHER],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, f"ошибка синтаксиса: {result.stderr}"
