# -*- coding: utf-8 -*-
"""smoke_first_run.py — отдельным процессом: скрипт мутирует глобальное
состояние (db.DB_FILE, backup._BASE) без отката, поэтому в текущем pytest-
процессе его звать нельзя — это испортило бы изоляцию всех тестов после."""

import os
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / "smoke_first_run.py"


def test_smoke_script_passes_and_does_not_touch_real_db():
    real_db = PROJECT / "data" / "jarvis.db"
    existed_before = real_db.exists()

    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(PROJECT),
        capture_output=True,
        text=True,
        env={**os.environ, "EMBEDDED_MODEL": "0"},
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Итог: 20/20 проверок пройдено." in result.stdout
    assert real_db.exists() == existed_before, "smoke-скрипт не должен создавать реальный data/jarvis.db"
