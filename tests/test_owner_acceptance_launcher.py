# -*- coding: utf-8 -*-
"""Safety contract for scripts/run_owner_acceptance.py.

These tests prepare fixtures only.  They never invoke ``--serve`` or bind the
preview port.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_PATH = PROJECT_ROOT / "scripts/run_owner_acceptance.py"


def _load_launcher():
    spec = importlib.util.spec_from_file_location("owner_acceptance_launcher", LAUNCHER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)


@pytest.fixture(scope="module")
def prepared_manifest(tmp_path_factory):
    temp_parent = tmp_path_factory.mktemp("owner-acceptance-roots")
    manifest, env = launcher.prepare_acceptance(
        PROJECT_ROOT,
        temp_parent=temp_parent,
        python_executable=os.sys.executable,
    )
    return manifest, env


def test_prepare_only_seeds_realistic_anonymized_owner_profile(prepared_manifest):
    manifest, _env = prepared_manifest
    counts = manifest["seed"]["counts"]

    assert manifest["seed"]["anonymized"] is True
    assert counts["tasks"] >= 50
    assert counts["clients"] >= 100
    assert counts["decisions"] >= 10
    assert counts["goals"] >= 3
    assert counts["finance_transactions"] >= 6
    assert all(manifest["seed"]["coverage"].values())
    assert Path(manifest["profile_root"], "data/local.nosync/jarvis.db").is_file()


def test_preview_server_decorates_one_blocked_task_without_changing_schema():
    source = LAUNCHER_PATH.read_text(encoding="utf-8")

    assert "def preview_list_tasks" in source
    assert 'item["blocked"] = True' in source
    assert 'item["status"] = "blocked"' in source
    assert "app_module.tasks_planner.list_tasks = preview_list_tasks" in source


def test_every_configured_persistence_path_is_below_private_temp_root(prepared_manifest):
    manifest, _env = prepared_manifest
    root = Path(manifest["acceptance_root"]).resolve()

    assert manifest["all_persistence_paths_below_acceptance_root"] is True
    assert len(manifest["persistence_paths"]) == len(launcher.PERSISTENCE_ENV_RELATIVE)
    for item in manifest["persistence_paths"]:
        Path(item["path"]).resolve(strict=False).relative_to(root)


def test_process_environment_is_env_i_equivalent_and_providers_are_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("UNRELATED_PARENT_SECRET", "must-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-must-not-leak")
    root = tmp_path / "acceptance"
    snapshot = root / "project"
    snapshot.mkdir(parents=True)

    env, _paths = launcher._build_process_env(root, snapshot, os.sys.executable)

    assert "UNRELATED_PARENT_SECRET" not in env
    assert env["OPENAI_API_KEY"] == ""
    assert env["ANTHROPIC_API_KEY"] == ""
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    assert env["MODE"] == "offline"
    assert env["JARVIS_TEST_NO_NETWORK"] == "1"
    assert env["HOST"] == "127.0.0.1"
    assert env["PORT"] == "5050"


def test_virtualenv_interpreter_path_is_not_resolved_away(tmp_path):
    root = tmp_path / "acceptance"
    snapshot = root / "project"
    snapshot.mkdir(parents=True)
    base_python = tmp_path / "base-python"
    base_python.write_text("fixture\n", encoding="utf-8")
    venv_python = tmp_path / "venv" / "bin" / "python3"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(base_python)

    env, _paths = launcher._build_process_env(root, snapshot, str(venv_python))

    assert env["JARVIS_OWNER_ACCEPTANCE_PYTHON"] == str(venv_python.absolute())
    assert env["JARVIS_OWNER_ACCEPTANCE_PYTHON"] != str(venv_python.resolve())


def test_git_snapshot_includes_tracked_and_untracked_nonignored_but_no_dotenv(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _init_git_repo(source)
    (source / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (source / "tracked.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / ".env.example").write_text("SECRET=placeholder\n", encoding="utf-8")
    (source / "untracked.md").write_text("owner notes\n", encoding="utf-8")
    (source / "ignored.txt").write_text("ignored\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", ".gitignore", "tracked.py", ".env.example"],
        cwd=source,
        check=True,
    )

    destination = tmp_path / "snapshot"
    result = launcher._snapshot_project(source, destination)

    assert (destination / "tracked.py").is_file()
    assert (destination / "untracked.md").is_file()
    assert not (destination / "ignored.txt").exists()
    assert not (destination / ".env.example").exists()
    assert result["excluded_dotenv"] == [".env.example"]


def test_git_snapshot_rejects_symlinks_before_copying_any_file(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _init_git_repo(source)
    (source / "regular.txt").write_text("safe\n", encoding="utf-8")
    (source / "target.txt").write_text("target\n", encoding="utf-8")
    os.symlink("target.txt", source / "linked.txt")
    subprocess.run(["git", "add", "regular.txt", "linked.txt"], cwd=source, check=True)

    destination = tmp_path / "snapshot"
    with pytest.raises(launcher.AcceptanceSafetyError, match="Symlink rejected"):
        launcher._snapshot_project(source, destination)

    assert not destination.exists()


def test_snapshot_and_hash_audit_leave_representative_source_stores_unchanged(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _init_git_repo(source)
    (source / ".gitignore").write_text(
        "pamyat.json\ndialog.json\nchat_history.json\nobjekty.json\nklienty.json\ndata/local.nosync/\n",
        encoding="utf-8",
    )
    (source / "app.py").write_text("APP = 'fixture'\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "app.py"], cwd=source, check=True)

    representative = {
        "pamyat.json": b'{"entries":["source"]}\n',
        "dialog.json": b'{"turns":["source"]}\n',
        "chat_history.json": b'[{"source":true}]\n',
        "objekty.json": b'[{"id":1}]\n',
        "klienty.json": b'[{"id":2}]\n',
        "data/local.nosync/jarvis.db": b"representative-sqlite-bytes",
    }
    for relative, content in representative.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    before = {relative: _sha256(source / relative) for relative in representative}

    launcher._snapshot_project(source, tmp_path / "snapshot")
    audit_before = launcher._representative_hashes(source)
    audit_after = launcher._representative_hashes(source)
    after = {relative: _sha256(source / relative) for relative in representative}

    assert before == after
    assert audit_before == audit_after


def test_manifest_is_machine_readable_and_retains_safety_evidence(prepared_manifest):
    manifest, _env = prepared_manifest
    manifest_path = Path(manifest["safety_manifest"])
    persisted = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert persisted["manifest_version"] == launcher.MANIFEST_VERSION
    assert persisted["source_mutation_performed"] is False
    assert persisted["source_integrity"]["unchanged"] is True
    assert persisted["dotenv_loading_disabled"] is True
    assert persisted["network_mode"] == "offline-no-providers"
    assert persisted["process_environment"]["PYTHON_DOTENV_DISABLED"] == "1"
    assert persisted["process_environment"]["OPENAI_API_KEY"] == ""
    assert persisted["temporary_root_retained"] is True
    assert ".env.example" in persisted["snapshot"]["excluded_dotenv"]
