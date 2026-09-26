# -*- coding: utf-8 -*-
"""Регрессия: один запуск Джарвиса не должен открывать два браузера."""

from pathlib import Path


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


def test_inner_launcher_cleans_icloud_conflict_copies_of_stale_lock():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "remove_lock_files()" in launcher
    assert '"$LOCK_DIR"/pid\\ *' in launcher
    assert launcher.count("remove_lock_files") >= 3


def test_day_dispatcher_keeps_running_after_browser_tab_closes():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "export AGENTS_AUTOSTOP=0" in launcher
    assert "Браузер можно закрыть" in launcher


def test_launcher_uses_existing_qwen_9b_4bit_in_memory_saver_mode():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "Qwen3.5-9B-4bit" in launcher
    assert "Qwen3.5-9B-MLX-4bit" in launcher
    assert "Qwen3.5-9B-8bit" not in launcher
    assert "export EMBEDDED_MODEL_WARMUP=0" in launcher
    assert "export EMBEDDED_MODEL_IDLE_SECONDS=120" in launcher
    assert "export EMBEDDED_MODEL_CACHE_MB=256" in launcher
    assert "exec 1>&- 2>&-" in launcher


def test_launcher_compacts_long_lived_logs_before_opening_them():
    launcher = LAUNCHER.read_text(encoding="utf-8")

    assert "compact_log()" in launcher
    assert 'compact_log "$LOG"' in launcher
    assert 'compact_log "$SERVER_LOG"' in launcher
    assert "/usr/bin/tail -n" in launcher
