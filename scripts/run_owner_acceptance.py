#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Isolated owner-acceptance preview for the local Jarvis interface.

The launcher deliberately never runs the application from the source checkout.
It inventories tracked and untracked/non-ignored files through Git, rejects
symlinks, excludes every ``.env*`` file, and copies the result to a new private
temporary root.  Runtime data in that copy is quarantined before a synthetic,
anonymous profile is created.

Public modes:

* ``--prepare-only`` prints one JSON safety manifest and does not start Flask;
* ``--serve`` prints the same manifest, then serves only the copied project on
  ``127.0.0.1:5050`` with an explicit, deny-by-default process environment.

Temporary roots are intentionally retained.  The launcher does not delete or
rewrite the source checkout and does not perform destructive cleanup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Iterable


MANIFEST_VERSION = 1
PREVIEW_HOST = "127.0.0.1"
PREVIEW_PORT = 5050

# Representative source stores are hashed before and after preparation.  They
# are commonly gitignored, so they are never needed in the copied code tree.
REPRESENTATIVE_SOURCE_STORES = (
    "pamyat.json",
    "dialog.json",
    "chat_history.json",
    "objekty.json",
    "klienty.json",
    "data/local.nosync/jarvis.db",
)

# Every path here is a runtime store, cache, export, credential location, or
# writable workspace used by the current application (plus aliases already
# used by the in-flight owner-interface branch).  Keeping aliases is harmless:
# modules that do not know one simply ignore it, while every module that does
# know it is forced below the acceptance root.
PERSISTENCE_ENV_RELATIVE: dict[str, str] = {
    "JARVIS_DB_FILE": "profile/data/local.nosync/jarvis.db",
    "JARVIS_DATA_DIR": "profile/data",
    "AGENT_DATA_DIR": "profile/data/agent",
    "AGENT_DIARY_DIR": "profile/data/diary",
    "AGENT_KNOWLEDGE_DIR": "profile/data/knowledge",
    "AGENT_LOG_DIR": "profile/logs/agent",
    "PAMYAT_FILE": "profile/pamyat.json",
    "DIALOG_FILE": "profile/dialog.json",
    "CHAT_FILE": "profile/chat_history.json",
    "CHAT_HISTORY_FILE": "profile/chat_history.json",
    "OBJECTS_FILE": "profile/objekty.json",
    "OBJ_FILE": "profile/objekty.json",
    "CLIENTS_FILE": "profile/klienty.json",
    "ERRORS_LOG_FILE": "profile/logs/errors.log",
    "BACKUPS_DIR": "profile/data/backups",
    "DIARY_NOTES_DIR": "profile/data/diary/notes",
    "PERSONAL_MEMORY_FILE": "profile/data/knowledge/personal-memory.md",
    "WHISPER_CACHE_DIR": "profile/data/whisper-cache",
    "BROWSER_PROFILE_DIR": "profile/data/browser-profile",
    "CONVERSATIONS_DIR": "profile/data/conversations",
    "SCREENSHOTS_DIR": "profile/data/screenshots",
    "PDF_DIR": "profile/data/pdf",
    "EXPORT_DIR": "profile/data/exports",
    "DIALOG_ARCHIVE_FILE": "profile/data/dialog-archive.jsonl",
    "CHAT_SUMMARY_FILE": "profile/data/chat-summary.json",
    "DAY_DISPATCHER_SETTINGS_FILE": "profile/data/day-dispatcher-settings.json",
    "DAY_DISPATCHER_STATE_FILE": "profile/data/day-dispatcher-state.json",
    "FIRST_TOUCH_STORE_FILE": "profile/data/first-touch.json",
    "FIRST_TOUCH_AUDIT_FILE": "profile/data/first-touch.audit.jsonl",
    "WHATSAPP_CLOUD_WEBHOOK_STATE_FILE": "profile/data/whatsapp-webhook-state.json",
    "WHATSAPP_WEBHOOK_STATE_FILE": "profile/data/whatsapp-webhook-state.json",
    "GOOGLE_CALENDAR_DIR": "profile/data/google-calendar",
    "GOOGLE_CALENDAR_CREDENTIALS_FILE": "profile/data/google-calendar/client-secret.json",
    "GOOGLE_CALENDAR_TOKEN_FILE": "profile/data/google-calendar/token.json",
    "MCP_CONFIG_FILE": "profile/data/mcp-servers.json",
    "PRICES_FILE": "profile/data/knowledge/prices.json",
    "PRICES_LINKS_FILE": "profile/data/knowledge/price-links.txt",
    "DEVELOPERS_FILE": "profile/data/knowledge/developers.json",
    "STYLE_EXAMPLES_DIR": "profile/data/style-examples",
    "PIPER_VOICES": "profile/data/voices",
    "SKILLS_DIR": "profile/skills",
    "CONTEXT_FILE": "profile/context/Context.md",
    "REPORTS_DIR": "profile/data/reports",
    "PROPOSALS_DIR": "profile/data/proposals",
    "SELF_CODE_BACKUP_DIR": "profile/data/backups/self-code",
    "IMPORT_HISTORY_FILE": "profile/data/import-history.jsonl",
    "TELEGRAM_VOICE_DIR": "profile/data/conversations",
}

DIRECTORY_ENV_KEYS = frozenset(
    {
        "JARVIS_DATA_DIR",
        "AGENT_DATA_DIR",
        "AGENT_DIARY_DIR",
        "AGENT_KNOWLEDGE_DIR",
        "AGENT_LOG_DIR",
        "BACKUPS_DIR",
        "DIARY_NOTES_DIR",
        "WHISPER_CACHE_DIR",
        "BROWSER_PROFILE_DIR",
        "CONVERSATIONS_DIR",
        "SCREENSHOTS_DIR",
        "PDF_DIR",
        "EXPORT_DIR",
        "GOOGLE_CALENDAR_DIR",
        "STYLE_EXAMPLES_DIR",
        "PIPER_VOICES",
        "SKILLS_DIR",
        "REPORTS_DIR",
        "PROPOSALS_DIR",
        "SELF_CODE_BACKUP_DIR",
        "TELEGRAM_VOICE_DIR",
    }
)

SECRET_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "BITRIX_WEBHOOK_URL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "WHATSAPP_CLOUD_ACCESS_TOKEN",
    "WHATSAPP_CLOUD_PHONE_NUMBER_ID",
    "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID",
    "WHATSAPP_CLOUD_API_VERSION",
    "WHATSAPP_CLOUD_APPROVED_TEMPLATES",
    "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
    "WHATSAPP_CLOUD_APP_SECRET",
    "WHATSAPP_CLOUD_VERIFY_TOKEN",
    "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL",
    "EXTRA_CA_BUNDLE",
)


class AcceptanceSafetyError(RuntimeError):
    """Preparation cannot continue without weakening the isolation contract."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _representative_hashes(source_root: Path) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for relative in REPRESENTATIVE_SOURCE_STORES:
        path = source_root / relative
        if path.is_file() and not path.is_symlink():
            result[relative] = {"sha256": _sha256(path), "size": path.stat().st_size}
        else:
            result[relative] = {"missing": True}
    return result


def _git_inventory(source_root: Path) -> list[str]:
    completed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=source_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        error = completed.stderr.decode("utf-8", errors="replace").strip()
        raise AcceptanceSafetyError(f"Git inventory failed: {error or completed.returncode}")
    return [os.fsdecode(raw) for raw in completed.stdout.split(b"\0") if raw]


def _is_dotenv_path(relative: str) -> bool:
    return any(part.startswith(".env") for part in PurePosixPath(relative).parts)


def _assert_safe_inventory_path(source_root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise AcceptanceSafetyError(f"Unsafe Git path: {relative!r}")

    current = source_root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise AcceptanceSafetyError(f"Symlink rejected from snapshot: {relative}")
    if not current.is_file():
        raise AcceptanceSafetyError(f"Git path is not a regular file: {relative}")
    return current


def _snapshot_project(source_root: Path, snapshot_root: Path) -> dict[str, Any]:
    inventory = _git_inventory(source_root)
    excluded_dotenv = sorted(path for path in inventory if _is_dotenv_path(path))
    selected = sorted(path for path in inventory if not _is_dotenv_path(path))

    # Validate the entire inventory before copying the first byte.  A symlink
    # aborts preparation instead of producing a partially trusted snapshot.
    validated = [(relative, _assert_safe_inventory_path(source_root, relative)) for relative in selected]

    snapshot_root.mkdir(parents=True, mode=0o700)
    combined = hashlib.sha256()
    file_hashes: dict[str, str] = {}
    for relative, source_path in validated:
        destination = snapshot_root.joinpath(*PurePosixPath(relative).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, destination, follow_symlinks=False)
        digest = _sha256(destination)
        file_hashes[relative] = digest
        combined.update(relative.encode("utf-8", errors="surrogateescape"))
        combined.update(b"\0")
        combined.update(digest.encode("ascii"))
        combined.update(b"\0")

    return {
        "inventory_policy": "git tracked plus untracked nonignored",
        "symlink_policy": "reject",
        "file_count": len(validated),
        "sha256": combined.hexdigest(),
        "excluded_dotenv": excluded_dotenv,
        "files": file_hashes,
    }


def _quarantine_snapshot_runtime_data(snapshot_root: Path, acceptance_root: Path) -> list[str]:
    quarantine_root = acceptance_root / "source-runtime-not-loaded"
    moved: list[str] = []
    candidates = ("data", "logs", *REPRESENTATIVE_SOURCE_STORES[:5])
    for relative in candidates:
        source = snapshot_root / relative
        if not source.exists():
            continue
        destination = quarantine_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, destination)
        moved.append(relative)
    (snapshot_root / "data").mkdir(parents=True, exist_ok=True)
    (snapshot_root / "logs").mkdir(parents=True, exist_ok=True)
    return moved


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _create_profile_scaffold(acceptance_root: Path, snapshot_root: Path) -> None:
    for key, relative in PERSISTENCE_ENV_RELATIVE.items():
        target = acceptance_root / relative
        if key in DIRECTORY_ENV_KEYS:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)

    profile = acceptance_root / "profile"
    _write_json(profile / "pamyat.json", {"entries": []})
    _write_json(profile / "dialog.json", {"turns": []})
    _write_json(profile / "chat_history.json", [])
    _write_json(profile / "objekty.json", [])
    _write_json(profile / "klienty.json", [])
    _write_json(
        profile / "data/day-dispatcher-settings.json",
        {"enabled": False, "morning_time": "08:00", "notify_minutes": [60, 15, 0]},
    )
    _write_json(
        profile / "data/day-dispatcher-state.json",
        {"version": 1, "last_poll": None, "sent": {}},
    )
    _write_json(profile / "data/mcp-servers.json", {"серверы": {}})
    _write_json(profile / "data/whatsapp-webhook-state.json", {})
    _write_json(
        profile / "data/chat-summary.json",
        {"пересказ": "", "покрыто": 0, "обновлено": None},
    )
    _write_json(
        profile / "data/first-touch.json",
        {
            "version": 4,
            "records": [],
            "consents": {},
            "suppressions": {},
            "address_suppressions": {},
            "processed_inbound": {},
        },
    )
    _write_json(profile / "data/knowledge/prices.json", {})
    (profile / "data/knowledge/price-links.txt").write_text("", encoding="utf-8")
    (profile / "data/knowledge/personal-memory.md").write_text(
        "# Owner acceptance preview\n\nOnly anonymous synthetic fixtures are loaded.\n",
        encoding="utf-8",
    )
    (profile / "context/Context.md").write_text(
        "# Owner preview context\n\nIsolated, offline, anonymous acceptance profile.\n",
        encoding="utf-8",
    )
    (profile / "skills/README.md").write_text(
        "# Preview skill directory\n\nNo production skills are loaded in this acceptance profile.\n",
        encoding="utf-8",
    )

    # Compatibility for modules whose path override is added by the owner UI
    # branch after this launcher: current hard-coded fallbacks still resolve to
    # the copied project, never the source checkout.
    _write_json(snapshot_root / "pamyat.json", {"entries": []})
    _write_json(snapshot_root / "dialog.json", {"turns": []})
    _write_json(
        snapshot_root / "chat_history.json",
        [
            {"role": "user", "content": "Покажи мой фокус на сегодня"},
            {"role": "assistant", "content": "Главное — разобрать просроченную задачу и одно решение."},
        ],
    )
    _write_json(
        snapshot_root / "objekty.json",
        [
            {"id": index, "name": f"Демо-объект {index:02d}", "status": "пример"}
            for index in range(1, 9)
        ],
    )
    _write_json(snapshot_root / "klienty.json", [])
    _write_json(snapshot_root / "data/mcp-servers.json", {"серверы": {}})
    _write_json(snapshot_root / "data/whatsapp-webhook-state.json", {})


def _is_below(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _build_process_env(
    acceptance_root: Path,
    snapshot_root: Path,
    python_executable: str,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    profile = acceptance_root / "profile"
    tmp_dir = acceptance_root / "tmp"
    home_dir = acceptance_root / "home"
    pycache_dir = acceptance_root / "pycache"
    for directory in (tmp_dir, home_dir, pycache_dir):
        directory.mkdir(parents=True, exist_ok=True)

    # Do not start from os.environ.copy(): this is the env -i boundary.
    env: dict[str, str] = {
        "PATH": os.defpath,
        "HOME": str(home_dir),
        "TMPDIR": str(tmp_dir),
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(pycache_dir),
        "PYTHON_DOTENV_DISABLED": "1",
        "MODE": "offline",
        "EMBEDDED_MODEL": "0",
        "JARVIS_TEST_NO_NETWORK": "1",
        "LOCAL_BASE_URL": "http://127.0.0.1:9/v1",
        "LOCAL_MODEL": "owner-acceptance-disabled",
        "LOCAL_MODEL_FAST": "",
        "HOST": PREVIEW_HOST,
        "PORT": str(PREVIEW_PORT),
        "FLASK_DEBUG": "0",
        "AGENTS_AUTOSTOP": "0",
        "JARVIS_OWNER_ACCEPTANCE": "1",
        "JARVIS_OWNER_ACCEPTANCE_ROOT": str(acceptance_root),
        "JARVIS_OWNER_ACCEPTANCE_PROFILE": str(profile),
        "JARVIS_OWNER_ACCEPTANCE_SNAPSHOT": str(snapshot_root),
        # Do not resolve this path: a virtualenv interpreter is commonly a
        # symlink to the base Python, and resolving it would silently drop the
        # virtualenv site-packages for the seed/server subprocesses.
        "JARVIS_OWNER_ACCEPTANCE_PYTHON": os.path.abspath(python_executable),
    }
    for key in SECRET_ENV_KEYS:
        env[key] = ""
    for key, relative in PERSISTENCE_ENV_RELATIVE.items():
        env[key] = str(acceptance_root / relative)

    persistence_paths = [
        {"env": key, "path": env[key]}
        for key in sorted(PERSISTENCE_ENV_RELATIVE)
    ]
    escaped = [item for item in persistence_paths if not _is_below(Path(item["path"]), acceptance_root)]
    if escaped:
        raise AcceptanceSafetyError(f"Persistence path escaped acceptance root: {escaped}")
    return env, persistence_paths


def _seed_in_subprocess(
    snapshot_root: Path,
    acceptance_root: Path,
    env: dict[str, str],
    python_executable: str,
) -> dict[str, Any]:
    launcher = snapshot_root / "scripts/run_owner_acceptance.py"
    completed = subprocess.run(
        [python_executable, str(launcher), "--_seed-profile"],
        cwd=snapshot_root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        safe_error = completed.stderr.strip().splitlines()[-1:] or completed.stdout.strip().splitlines()[-1:]
        raise AcceptanceSafetyError(
            "Anonymous seed failed inside isolated subprocess: " + (safe_error[0] if safe_error else str(completed.returncode))
        )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    try:
        seed = json.loads(lines[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise AcceptanceSafetyError("Seed subprocess did not return a JSON summary") from exc
    db_path = Path(env["JARVIS_DB_FILE"])
    if not db_path.is_file() or not _is_below(db_path, acceptance_root):
        raise AcceptanceSafetyError("Seed database is absent or outside acceptance root")
    return seed


def prepare_acceptance(
    source_root: Path,
    *,
    temp_parent: Path | None = None,
    python_executable: str = sys.executable,
    port: int = PREVIEW_PORT,
) -> tuple[dict[str, Any], dict[str, str]]:
    source_root = source_root.resolve(strict=True)
    if not (source_root / ".git").exists():
        raise AcceptanceSafetyError(f"Source is not a Git working tree: {source_root}")

    before = _representative_hashes(source_root)
    acceptance_root = Path(
        tempfile.mkdtemp(
            prefix="jarvis-owner-acceptance-",
            dir=str(temp_parent.resolve()) if temp_parent else None,
        )
    ).resolve()
    try:
        acceptance_root.chmod(0o700)
    except OSError:
        pass
    snapshot_root = acceptance_root / "project"
    profile_root = acceptance_root / "profile"

    snapshot = _snapshot_project(source_root, snapshot_root)
    quarantined = _quarantine_snapshot_runtime_data(snapshot_root, acceptance_root)
    _create_profile_scaffold(acceptance_root, snapshot_root)
    env, persistence_paths = _build_process_env(
        acceptance_root, snapshot_root, python_executable
    )
    if not 1024 <= port <= 65535:
        raise AcceptanceSafetyError("Preview port must be between 1024 and 65535")
    env["PORT"] = str(port)
    seed = _seed_in_subprocess(
        snapshot_root, acceptance_root, env, os.path.abspath(python_executable)
    )
    after = _representative_hashes(source_root)

    manifest: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "mode": "owner-acceptance-isolated",
        "url": f"http://{PREVIEW_HOST}:{port}/",
        "source_root": str(source_root),
        "acceptance_root": str(acceptance_root),
        "snapshot_root": str(snapshot_root),
        "profile_root": str(profile_root),
        "safety_manifest": str(acceptance_root / "safety-manifest.json"),
        "source_mutation_performed": False,
        "source_integrity": {
            "representative_before": before,
            "representative_after": after,
            "unchanged": before == after,
        },
        "snapshot": snapshot,
        "quarantined_snapshot_paths": quarantined,
        "dotenv_loading_disabled": env["PYTHON_DOTENV_DISABLED"] == "1",
        "network_mode": "offline-no-providers",
        "process_environment_policy": "explicit allowlist; parent environment not inherited",
        "process_environment": {key: env[key] for key in sorted(env)},
        "persistence_paths": persistence_paths,
        "all_persistence_paths_below_acceptance_root": all(
            _is_below(Path(item["path"]), acceptance_root) for item in persistence_paths
        ),
        "seed": seed,
        "temporary_root_retained": True,
    }
    if not manifest["source_integrity"]["unchanged"]:
        raise AcceptanceSafetyError(
            "A representative source store changed while preparing the preview; "
            f"temporary evidence retained at {acceptance_root}"
        )
    if not manifest["all_persistence_paths_below_acceptance_root"]:
        raise AcceptanceSafetyError("A configured persistence path is outside the acceptance root")

    _write_json(acceptance_root / "safety-manifest.json", manifest)
    return manifest, env


def _month_shift(day: date, offset: int) -> date:
    month_index = day.year * 12 + (day.month - 1) + offset
    year, month_zero = divmod(month_index, 12)
    return date(year, month_zero + 1, min(day.day, 20))


def _seed_profile() -> int:
    snapshot_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(snapshot_root))
    from scripts.acceptance_safety import enter_acceptance
    enter_acceptance(snapshot_root, PERSISTENCE_ENV_RELATIVE)
    profile_root = Path(os.environ["JARVIS_OWNER_ACCEPTANCE_PROFILE"]).resolve()
    db_path = Path(os.environ["JARVIS_DB_FILE"]).resolve()
    if not _is_below(db_path, profile_root):
        raise AcceptanceSafetyError("Seed DB escaped isolated profile")

    import db
    import repo_clients
    import repo_finance
    import repo_goals
    import repo_outbox
    import repo_tasks
    import repo_workflow

    db.connect().close()
    today = datetime.now().date()

    task_rows = []
    task_templates = (
        "Разобрать входящий запрос",
        "Проверить документы по задаче",
        "Подготовить один следующий шаг",
        "Сверить фактический статус",
        "Закрыть короткое обещание",
    )
    for index in range(64):
        if index < 10:
            due_day = today - timedelta(days=(index % 4) + 1)
            due = f"{due_day.isoformat()} {9 + index % 8:02d}:00"
        elif index < 24:
            due = f"{today.isoformat()} {8 + (index % 10):02d}:30"
        elif index < 48:
            due_day = today + timedelta(days=(index % 8) + 1)
            due = f"{due_day.isoformat()} {9 + index % 7:02d}:00"
        else:
            due = None
        task_text = f"{task_templates[index % len(task_templates)]} #{index + 1:02d}"
        if index == 2:
            task_text += " — проверить длинное описание, перенос строк и доступность действий без обрезки важного следующего шага"
        row = repo_tasks.add_task(task_text, due)
        task_rows.append(row)
    for row in task_rows[-8:]:
        repo_tasks.complete_task(
            row["id"],
            activity_at=datetime.now().isoformat(timespec="seconds"),
            activity_data={"fixture": "owner-acceptance"},
        )

    stages = ("Новый", "Квалификация", "Подбор", "Думает", "Следующий шаг")
    wants = ("однокомнатная", "двухкомнатная", "готовая отделка", "семейный вариант")
    for index in range(120):
        next_day = today + timedelta(days=(index % 12) - 3)
        client_name = f"Клиент {index + 1:03d}"
        if index == 0:
            client_name = "Клиент с намеренно очень длинным именем для проверки переноса текста в строке и контекстной панели"
        phone = "" if index == 1 else f"+7 900 555 {index // 100:02d} {index % 100:02d}"
        nextcall = "" if index < 6 else f"{next_day.isoformat()} {9 + index % 8:02d}:00"
        note = "Обезличенная тестовая карточка; внешняя отправка отключена."
        if index == 0:
            note += " Длинная заметка проверяет перенос нескольких смысловых частей без скрытия текста и горизонтальной прокрутки."
        repo_clients.add_client(
            name=client_name,
            phone=phone,
            wants=wants[index % len(wants)],
            stage=stages[index % len(stages)],
            nextcall=nextcall,
            note=note,
        )

    repo_goals.add_goal("Финансовая подушка", 500_000, current_value=215_000, unit="₽", deadline=(today + timedelta(days=120)).isoformat(), category="финансы")
    repo_goals.add_goal("Завершить ключевые задачи", 20, current_value=13, unit="задач", deadline=(today + timedelta(days=30)).isoformat(), category="работа")
    repo_goals.add_goal("Разобрать отложенные решения", 12, current_value=4, unit="решений", deadline=(today - timedelta(days=2)).isoformat(), category="фокус")
    repo_goals.add_goal("Стабильный ритм недели", 5, current_value=2, unit="дней", category="личное")
    repo_goals.add_goal("Подготовить owner preview", 1, current_value=1, unit="этап", deadline=today.isoformat(), category="система")
    repo_goals.add_goal("Разобрать архив", 40, current_value=18, unit="записей", deadline=(today + timedelta(days=75)).isoformat(), category="порядок")

    finance_rows = 0
    for month_offset in range(-5, 1):
        month_day = _month_shift(today, month_offset)
        prefix = month_day.strftime("%Y-%m")
        repo_finance.add_transaction(280_000 + (month_offset + 5) * 12_000, "доход", "Обезличенный доход", "income", f"{prefix}-05")
        finance_rows += 1
        for index, (amount, category) in enumerate(((42_000, "дом"), (27_500, "транспорт"), (19_800, "сервисы"), (34_000, "развитие")), start=10):
            repo_finance.add_transaction(amount + (month_offset + 5) * 350, category, "Обезличенный расход", "expense", f"{prefix}-{index:02d}")
            finance_rows += 1
    repo_finance.set_budget("дом", 60_000)
    repo_finance.set_budget("развитие", 45_000)

    outbox_decisions = 0
    for index in range(12):
        row = repo_outbox.enqueue(
            "owner_preview.review",
            "owner_preview",
            str(index + 1),
            f"owner-acceptance-decision-{index + 1}",
            {"fixture_id": index + 1, "external_delivery": False},
        )
        claimed = repo_outbox.claim_batch("owner_preview.review", 1, "owner-acceptance-seed")
        if not claimed or claimed[0]["id"] != row["id"]:
            raise AcceptanceSafetyError("Could not create deterministic HELD decision")
        repo_outbox.mark_held(
            row["id"],
            "owner_review_required",
            f"Нужно решение владельца по обезличенному черновику #{index + 1:02d}",
        )
        outbox_decisions += 1

    workflow_decisions = 0
    for index in range(4):
        kind = "diary" if index % 2 == 0 else "conversation"
        run = repo_workflow.start_or_get_run(kind, f"owner-preview-{index + 1}", f"synthetic-hash-{index + 1}")
        repo_workflow.mark_run_held(run["id"], "owner_review_required", "Проверка обезличенного примера")
        workflow_decisions += 1

    conn = db.get_connection()
    counts = {
        "tasks": conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
        "active_tasks": conn.execute("SELECT COUNT(*) FROM tasks WHERE done = 0").fetchone()[0],
        "clients": conn.execute("SELECT COUNT(*) FROM clients WHERE deleted_at IS NULL").fetchone()[0],
        "goals": conn.execute("SELECT COUNT(*) FROM goals").fetchone()[0],
        "finance_transactions": finance_rows,
        "outbox_decisions": outbox_decisions,
        "workflow_decisions": workflow_decisions,
        "decisions": outbox_decisions + workflow_decisions,
    }
    coverage = {
        "long_task_text": bool(conn.execute("SELECT 1 FROM tasks WHERE length(text) >= 100 LIMIT 1").fetchone()),
        "client_without_phone": bool(conn.execute("SELECT 1 FROM clients WHERE phone = '' LIMIT 1").fetchone()),
        "client_without_next_action": bool(conn.execute("SELECT 1 FROM clients WHERE nextcall = '' LIMIT 1").fetchone()),
        "long_client_name": bool(conn.execute("SELECT 1 FROM clients WHERE length(name) >= 80 LIMIT 1").fetchone()),
        "long_client_note": bool(conn.execute("SELECT 1 FROM clients WHERE length(note) >= 120 LIMIT 1").fetchone()),
    }
    minimums = {"tasks": 50, "clients": 100, "decisions": 10, "goals": 3, "finance_transactions": 6}
    if any(counts[key] < minimum for key, minimum in minimums.items()):
        raise AcceptanceSafetyError(f"Seed minimum not met: {counts}")
    print(json.dumps({"anonymized": True, "counts": counts, "minimums": minimums, "coverage": coverage}, ensure_ascii=False))
    return 0


def _serve_snapshot() -> int:
    snapshot_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(snapshot_root))
    from scripts.acceptance_safety import enter_acceptance
    enter_acceptance(snapshot_root, PERSISTENCE_ENV_RELATIVE)
    import action_center
    import app as app_module

    # The production task schema has no blocked columns yet.  Acceptance still
    # needs a real read-state to exercise the owner UI contract, so only this
    # isolated preview decorates one active task returned by the read endpoint.
    original_list_tasks = app_module.tasks_planner.list_tasks

    def preview_list_tasks(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        rows = original_list_tasks(*args, **kwargs)
        for item in rows:
            if not item.get("done"):
                item["blocked"] = True
                item["status"] = "blocked"
                item["blocked_reason"] = "Нужен явный выбор владельца; автоматического продолжения нет."
                break
        return rows

    app_module.tasks_planner.list_tasks = preview_list_tasks

    preview_actions = (
        ("Разобрать просроченную задачу", "Открыть контекст и выбрать один следующий шаг."),
        ("Проверить черновик", "Решить: оставить черновик или отменить. Внешней отправки нет."),
        ("Уточнить срок", "Без срока задача не попадёт в точный план дня."),
        ("Сверить финансовую запись", "Проверить категорию и сумму; изменений вне временного профиля нет."),
    )
    for index in range(12):
        title, description = preview_actions[index % len(preview_actions)]
        action_center.create_action(
            title=f"{title} #{index + 1:02d}",
            description=description,
            kind="owner_preview.review",
            payload={"fixture_id": index + 1},
            ttl_seconds=24 * 60 * 60,
            handler=lambda _payload: None,
        )

    app_module.logging.getLogger("werkzeug").setLevel(app_module.logging.WARNING)
    app_module.app.run(
        host=PREVIEW_HOST,
        port=int(os.environ["PORT"]),
        debug=False,
        threaded=True,
        use_reloader=False,
    )
    return 0


def _assert_port_available(port: int = PREVIEW_PORT) -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((PREVIEW_HOST, port))
    except OSError as exc:
        raise AcceptanceSafetyError(
            f"{PREVIEW_HOST}:{port} is already in use; no process was stopped"
        ) from exc
    finally:
        probe.close()


def _serve(manifest: dict[str, Any], env: dict[str, str], python_executable: str) -> int:
    _assert_port_available(int(env["PORT"]))
    snapshot_root = Path(manifest["snapshot_root"])
    launcher = snapshot_root / "scripts/run_owner_acceptance.py"
    command = [os.path.abspath(python_executable), str(launcher), "--_serve-snapshot"]
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True), flush=True)

    child = subprocess.Popen(command, cwd=snapshot_root, env=env)

    def forward(signum: int, _frame: Any) -> None:
        if child.poll() is None:
            child.send_signal(signum)

    previous = {
        signal.SIGINT: signal.signal(signal.SIGINT, forward),
        signal.SIGTERM: signal.signal(signal.SIGTERM, forward),
    }
    try:
        return child.wait()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare or serve an isolated Jarvis owner preview")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--prepare-only", action="store_true", help="prepare data and print JSON; do not start Flask")
    modes.add_argument("--serve", action="store_true", help="prepare and serve at http://127.0.0.1:5050/")
    modes.add_argument("--_seed-profile", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--_serve-snapshot", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--temp-parent", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=PREVIEW_PORT, help="isolated preview port (default: 5050)")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = _parser().parse_args(list(argv) if argv is not None else None)
    if args._seed_profile:
        return _seed_profile()
    if args._serve_snapshot:
        return _serve_snapshot()
    try:
        manifest, env = prepare_acceptance(
            args.source_root,
            temp_parent=args.temp_parent,
            python_executable=sys.executable,
            port=args.port,
        )
        if args.prepare_only:
            print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
            return 0
        return _serve(manifest, env, sys.executable)
    except AcceptanceSafetyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
