# -*- coding: utf-8 -*-
"""Самодоработка кода: граница путей, версионность, Action Center и fail-closed тесты."""

import os
import sys

import pytest

import action_center
import models
import self_code


@pytest.fixture
def code_env(tmp_path, monkeypatch):
    base = tmp_path / "project"
    base.mkdir()
    target = base / "worker.py"
    target.write_text("VALUE = 1\n", encoding="utf-8")
    proposals = base / "data" / "proposals"
    backups = base / "data" / "backups" / "self-code"

    monkeypatch.setattr(self_code, "_BASE", str(base))
    monkeypatch.setattr(self_code, "PROPOSALS_DIR", str(proposals))
    monkeypatch.setattr(self_code, "BACKUP_DIR", str(backups))
    monkeypatch.setattr(self_code, "INDEX_FILE", str(proposals / "index.json"))
    self_code._pending_action_ids.clear()
    action_center._center.clear()
    yield base, target
    self_code._pending_action_ids.clear()
    action_center._center.clear()


def _propose(monkeypatch, replacement="VALUE = 2\n"):
    monkeypatch.setattr(models, "query_agent", lambda **_kwargs: replacement)
    result = self_code.propose("worker.py", "поменять значение")
    assert result["ok"] is True
    return result["предложение"]["id"]


@pytest.mark.parametrize("filename", ["../outside.py", "/tmp/outside.py", "app.py", "self_code.py"])
def test_propose_rejects_every_path_outside_exact_allowlist(code_env, monkeypatch, filename):
    called = []
    monkeypatch.setattr(models, "query_agent", lambda **kwargs: called.append(kwargs) or "")

    result = self_code.propose(filename, "правка")

    assert result["ok"] is False
    assert called == [], "содержимое чужого файла не должно уходить модели"


def test_symlink_outside_project_is_not_editable(code_env, tmp_path):
    base, _target = code_env
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")
    (base / "link.py").symlink_to(outside)

    assert "link.py" in self_code._editable_files()
    assert self_code._resolve_editable("link.py") is None


def test_apply_waits_for_action_center_and_runs_mandatory_tests(code_env, monkeypatch):
    _base, target = code_env
    pid = _propose(monkeypatch)
    test_calls = []
    monkeypatch.setattr(self_code, "_run_tests", lambda: (test_calls.append(1) or True, "ok"))

    queued = self_code.request_apply(pid)

    assert queued["ok"] and queued["queued"]
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"
    pending = action_center.list_actions()["pending"]
    assert len(pending) == 1 and "payload" not in pending[0]

    action_center.confirm_action(pending[0]["id"])
    assert target.read_text(encoding="utf-8") == "VALUE = 2\n"
    assert test_calls == [1]


def test_stale_source_is_never_overwritten(code_env, monkeypatch):
    _base, target = code_env
    pid = _propose(monkeypatch)
    target.write_text("VALUE = 99\n", encoding="utf-8")
    queued = self_code.request_apply(pid)

    with pytest.raises(action_center.ActionExecutionError):
        action_center.confirm_action(queued["action"]["id"])

    assert target.read_text(encoding="utf-8") == "VALUE = 99\n"


def test_failed_tests_restore_original_file(code_env, monkeypatch):
    _base, target = code_env
    pid = _propose(monkeypatch)
    monkeypatch.setattr(self_code, "_run_tests", lambda: (False, "FAILED"))
    queued = self_code.request_apply(pid)

    with pytest.raises(action_center.ActionExecutionError):
        action_center.confirm_action(queued["action"]["id"])

    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"
    item = next(item for item in self_code.list_proposals() if item["id"] == pid)
    assert item["статус"] == "откачено (тесты)"


def test_test_runner_fails_closed_when_it_cannot_start(monkeypatch):
    monkeypatch.setattr(
        self_code.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("broken runner")),
    )

    passed, output = self_code._run_tests()

    assert passed is False
    assert "применение запрещено" in output


def test_test_runner_uses_current_interpreter(monkeypatch):
    captured = {}

    class Result:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return Result()

    monkeypatch.setattr(self_code.subprocess, "run", run)

    assert self_code._run_tests()[0] is True
    assert captured["command"][:3] == [sys.executable, "-m", "pytest"]
    assert captured["kwargs"]["env"]["EMBEDDED_MODEL"] == "0"


def test_tampered_proposal_is_rejected(code_env, monkeypatch):
    _base, target = code_env
    pid = _propose(monkeypatch)
    proposal_path = self_code._proposal_path(pid)
    assert proposal_path
    with open(proposal_path, "w", encoding="utf-8") as stream:
        stream.write("VALUE = 777\n")
    queued = self_code.request_apply(pid)

    with pytest.raises(action_center.ActionExecutionError):
        action_center.confirm_action(queued["action"]["id"])

    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"
