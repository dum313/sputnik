# -*- coding: utf-8 -*-
"""Лаунчер не должен перекрывать выбор движка из .env.

История: в Джарвис.command стояло жёсткое `export EMBEDDED_MODEL=1`.
Переменная окружения сильнее .env (load_dotenv не перезаписывает уже
заданные), поэтому правка .env не действовала — Джарвис всё равно думал
встроенной моделью и не обращался к LM Studio.
"""

import os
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


def test_no_hardcoded_embedded_model():
    """Жёсткого =1 быть не должно — иначе .env снова перестанет работать."""
    text = _launcher_text()
    hardcoded = re.search(r'(?m)^\s*export\s+EMBEDDED_MODEL=[01]\s*$', text)
    assert hardcoded is None, (
        "в лаунчере снова жёстко задан EMBEDDED_MODEL — "
        "он перекроет .env, и выбор движка сломается"
    )


def test_launcher_reads_env_file():
    text = _launcher_text()
    assert "ENV_EMBEDDED" in text, "лаунчер должен читать EMBEDDED_MODEL из .env"
    assert '"${ENV_EMBEDDED:-1}"' in text, "нужен запасной вариант, если в .env пусто"


def test_env_reading_logic(tmp_path):
    """Прогоняем ту же строку bash, что и в лаунчере, на разных .env."""
    snippet = (
        "ENV_EMBEDDED=$(grep -E '^EMBEDDED_MODEL=' .env 2>/dev/null "
        "| tail -1 | cut -d= -f2 | tr -d '[:space:]'); "
        'echo "${ENV_EMBEDDED:-1}"'
    )
    cases = [
        ("EMBEDDED_MODEL=0\n", "0"),
        ("EMBEDDED_MODEL=1\n", "1"),
        ("MODE=offline\n", "1"),            # ключа нет → старое поведение
        ("EMBEDDED_MODEL= 0 \n", "0"),      # пробелы не мешают
    ]
    for content, expected in cases:
        (tmp_path / ".env").write_text(content, encoding="utf-8")
        result = subprocess.run(["bash", "-c", snippet], cwd=tmp_path,
                                capture_output=True, text=True, timeout=15)
        assert result.stdout.strip() == expected, f"для .env={content!r}"


def test_launcher_syntax_valid():
    result = subprocess.run(["bash", "-n", LAUNCHER],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, f"ошибка синтаксиса: {result.stderr}"
