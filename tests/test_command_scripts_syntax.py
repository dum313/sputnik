# -*- coding: utf-8 -*-
"""Каждый .command-скрипт должен проходить `bash -n` под системным /bin/bash.

История (АУДИТ-КОДА-2026-08-23.md, BASE-01): Русский-в-Hermes.command не
запускался вовсе под Apple-овским /bin/bash 3.2.57 — в захардкоженном
Python-heredoc (`<<'PY' ... PY`) внутри `$(...)` регекс `["\']?` давал
нечётное число кавычек, и старый bash-парсер heredoc'ов терял границу
строки, доходя до EOF файла с ошибкой "unexpected EOF while looking for
matching". `python3 -m py_compile` и обычный `bash -n` на других скриптах
такое не ловят — нужна явная проверка каждого .command именно системным
/bin/bash (тем же бинарником, что запускает их двойной клик в Finder).
"""

import glob
import os
import subprocess
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _command_scripts():
    patterns = [
        os.path.join(_ROOT, "*.command"),
        os.path.join(_ROOT, "Джарвис.app", "Contents", "Resources", "*.command"),
    ]
    found = []
    for pattern in patterns:
        found.extend(glob.glob(pattern))
    return sorted(found)


_SCRIPTS = _command_scripts()


@pytest.mark.skipif(sys.platform != "darwin", reason="системный /bin/bash проверяется только на Mac")
@pytest.mark.skipif(not _SCRIPTS, reason="в репозитории нет .command-скриптов")
@pytest.mark.parametrize("path", _SCRIPTS, ids=[os.path.basename(p) for p in _SCRIPTS])
def test_command_script_syntax(path):
    result = subprocess.run(
        ["/bin/bash", "-n", path],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, (
        f"{os.path.basename(path)} не проходит `bash -n` под системным "
        f"/bin/bash (тем же, что запускает двойной клик в Finder):\n{result.stderr}"
    )
