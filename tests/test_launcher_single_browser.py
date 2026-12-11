# -*- coding: utf-8 -*-
"""Регрессия: один запуск Джарвиса не должен открывать два браузера."""

import os
from pathlib import Path
import re
import subprocess

import pytest


PROJECT = Path(__file__).resolve().parents[1]
LAUNCHER = PROJECT / "Джарвис.app" / "Contents" / "Resources" / "Джарвис.command"
APP_ENTRY = PROJECT / "Джарвис.app" / "Contents" / "MacOS" / "jarvis"


def test_launcher_reuses_chrome_tab_without_system_browser_fallback():
    text = LAUNCHER.read_text(encoding="utf-8")

    assert 'tell application "Google Chrome"' in text
    assert "starts with targetURL" in text
    assert "set URL of browserTab to targetURL" in text
    assert "if not foundTab then" in text
    assert 'open -na "Google Chrome"' not in text
    assert "--app=" not in text
    assert 'open "$JARVIS_URL"' not in text
    assert "open_jarvis_browser" in text


def test_outer_and_inner_launchers_have_single_instance_locks():
    launcher = LAUNCHER.read_text(encoding="utf-8")
    app_entry = APP_ENTRY.read_text(encoding="utf-8")

    assert ".jarvis-launch.lock" in launcher
    assert "local.sputnik.jarvis-app-start.lock" in app_entry


@pytest.mark.parametrize(("status", "opened", "exit_code"), [(0, True, 0), (3, False, 0), (2, False, 1)])
def test_second_launch_only_opens_a_confirmed_running_cabinet(tmp_path, status, opened, exit_code):
    script = tmp_path / LAUNCHER.relative_to(PROJECT)
    script.parent.mkdir(parents=True)
    # Exercise the actual launcher without activating the user's browser.
    source = re.sub(r"(?ms)^open_jarvis_browser\(\) \{.*?^\}",
                    'open_jarvis_browser() { echo "$1" > opened; }', LAUNCHER.read_text())
    script.write_text(source)
    lock = tmp_path / "logs/.jarvis-launch.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(str(os.getpid()))
    python = tmp_path / ".venv/bin/python3"
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > arguments\nexit ' + str(status) + '\n')
    python.chmod(0o755)
    result = subprocess.run(["bash", str(script)], input="", capture_output=True, text=True, timeout=15)
    assert result.returncode == exit_code
    assert (tmp_path / "arguments").read_text().splitlines()[-1] == "--reuse-only"
    assert (tmp_path / "opened").exists() == opened
    if opened:
        assert (tmp_path / "opened").read_text().strip() == "reuse"
    assert (lock / "pid").read_text() == str(os.getpid())


def test_inner_launcher_cleans_icloud_conflict_copies_of_stale_lock():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "remove_lock_files()" in launcher
    assert '"$LOCK_DIR"/pid\\ *' in launcher
    assert launcher.count("remove_lock_files") >= 3


def test_day_dispatcher_keeps_running_after_browser_tab_closes():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "export AGENTS_AUTOSTOP=0" in launcher
    assert "Браузер можно закрыть" in launcher


def test_launcher_starts_cabinet_without_installing_models_or_optional_integrations():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "requirements_core.txt" in launcher
    for optional in ("Qwen3.5", "model-download", "requirements_runtime.txt", "requirements_calendar.txt"):
        assert optional not in launcher
    assert launcher.rindex("\nopen_jarvis_browser\n") < launcher.index("requirements_voice.txt")
    assert "exec 1>&- 2>&-" in launcher


def test_launcher_compacts_long_lived_logs_before_opening_them():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "compact_log()" in launcher
    assert 'compact_log "$LOG"' in launcher
    assert 'compact_log "$SERVER_LOG"' in launcher
    assert "/usr/bin/tail -n" in launcher
