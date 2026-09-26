# -*- coding: utf-8 -*-
"""Автоочистка дневника: тяжёлые исходники удаляются, тексты остаются."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import diary  # noqa: E402


def _make_recording(directory, name, age_days):
    path = os.path.join(directory, name)
    with open(path, "wb") as f:
        f.write(b"0" * 1024)
    old = time.time() - age_days * 86400
    os.utime(path, (old, old))
    return path


def test_cleanup_removes_only_old_processed(tmp_path, monkeypatch):
    d = tmp_path / "diary"
    d.mkdir()
    old_done = _make_recording(str(d), "20260101-000000-diary.webm", 90)
    fresh_done = _make_recording(str(d), "20260720-000000-diary.webm", 2)
    old_unprocessed = _make_recording(str(d), "20260102-000000-diary.webm", 90)

    # индекс: расшифрованы только две записи, третья ещё не обработана
    monkeypatch.setattr(diary, "_load_processed", lambda: {
        "processed": ["20260101-000000-diary.webm", "20260720-000000-diary.webm"],
        "empty": [],
    })

    result = diary.cleanup_recordings(str(d), retain_days=30)

    assert result["ok"] is True
    assert result["removed"] == 1
    assert not os.path.exists(old_done), "старая расшифрованная — должна удалиться"
    assert os.path.exists(fresh_done), "свежая — должна остаться"
    assert os.path.exists(old_unprocessed), "нерасшифрованная — трогать нельзя"


def test_cleanup_dry_run_keeps_files(tmp_path, monkeypatch):
    d = tmp_path / "diary"
    d.mkdir()
    path = _make_recording(str(d), "20260101-000000-diary.webm", 90)
    monkeypatch.setattr(diary, "_load_processed", lambda: {
        "processed": ["20260101-000000-diary.webm"], "empty": []})

    result = diary.cleanup_recordings(str(d), retain_days=30, dry_run=True)

    assert result["dry_run"] is True
    assert result["removed"] == 1
    assert os.path.exists(path), "dry_run не должен удалять"


def test_scheduler_job_respects_zero_retention(monkeypatch):
    """DIARY_RETAIN_DAYS=0 — автоочистка выключена, файлы не трогаются."""
    import app

    called = []
    monkeypatch.setattr(app.diary, "cleanup_recordings",
                        lambda **kw: called.append(kw) or {"removed": 0})

    monkeypatch.setenv("DIARY_RETAIN_DAYS", "0")
    app._cleanup_diary_safe()
    assert called == [], "при 0 очистка не должна запускаться"

    monkeypatch.setenv("DIARY_RETAIN_DAYS", "45")
    app._cleanup_diary_safe()
    assert called and called[0]["retain_days"] == 45
