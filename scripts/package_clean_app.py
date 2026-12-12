"""Собрать ZIP кабинета из исходников, без файлов рабочего профиля."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


PROJECT = Path(__file__).resolve().parents[1]
FOLDER = "Джарвис"

# Новые файлы в проекте, профиле или каталоге интерфейса никогда не добавляются
# автоматически. Состав обновляется при появлении новой зависимости кабинета.
MODULES = (
    "action_center", "agent_core", "agent_team", "agents", "analytics", "app", "attachments_inbox",
    "backup", "bitrix", "calc_tool", "call_list", "casebook", "config", "conversations",
    "day_dispatcher", "day_offline", "db", "dialog_archive", "diary", "diary_pledges", "document_index", "durable_stores",
    "embedded_model", "export_clients", "finance", "google_calendar", "handoff", "identity",
    "inbox", "intake_actions", "import_developers", "knowledge_graph", "local_agenda", "local_model_setup", "logger",
    "macos_notifications", "mcp_client", "meeting_brief", "memory", "mobile_cabinet", "mobile_companion", "mobile_reminders", "model_progress", "models",
    "outbox_worker", "pdf_export", "personality", "podborka", "prices", "progress",
    "provider_adapter", "quick_capture", "recurrence", "repo_clients", "repo_finance", "repo_goals", "repo_outbox",
    "repo_prices", "repo_tasks", "repo_workflow", "screenshots", "self_code",
    "self_improve", "self_learning", "self_test", "skills", "storage",
    "system_health", "tasks_planner", "telegram_bot", "tool_hints", "utils",
    "web_policy", "web_tools", "whatsapp_cloud", "whatsapp_webhook_relay",
    "voice_inbox", "widget_snapshot", "whisper_worker", "озвучка", "отчёт", "первое_касание", "сжатие",
)

FILES = (
    "LICENSE", "SPUTNIK_VERSION", "SPUTNIK_MANIFEST.json",
    "scripts/package_clean_app.py", "scripts/sputnik_update.py",
    "scripts/update_install.py", "scripts/install_update_agent.py", "scripts/install_mobile_agent.py",
    "scripts/mobile_owner_process.py",
    "requirements_core.txt", "requirements_runtime.txt", "requirements_voice.txt",
    "requirements_calendar.txt",
    "scripts/launcher_lifecycle.py", "scripts/run_local_owner.py",
    "scripts/install_capture_service.py", "scripts/macos/capture-service.js", "scripts/macos/attachment-ocr.js", "scripts/owner_price_reads.py", "scripts/owner_runtime_hook/sitecustomize.py",
    "interface/index.html", "interface/assets/agent-team.js", "interface/assets/inbox.js", "interface/assets/handoff.js", "interface/assets/widget-card.js", "interface/assets/document-passage.js",
    "interface/assets/jarvis-brain-neural-core-v1.png", "interface/assets/local-agenda.js",
    "interface/assets/casebook.js", "interface/assets/recurrence.js", "interface/assets/intake-actions.js",
    "interface/assets/meeting-brief.js", "interface/assets/mobile-pair-qr.js",
    "interface/assets/neural-command-center.css", "interface/assets/neural-command-center.js",
    "interface/assets/productivity-shell.css", "interface/assets/productivity-shell.js",
    "interface/vendor/three.min.js", "interface/vendor/qrcodegen.js",
    "skills/план-дня.md", "skills/личный-помощник.md", "skills/дневной-отчёт.md",
    "skills/недельный-отчёт.md", "skills/утренний-брифинг.md",
    "skills/ответ-клиенту.md", "skills/подборка-новостроек.md",
    "Джарвис.app/Contents/Info.plist",
)

EXECUTABLES = (
    "Стоп-Джарвис.command",
    "Джарвис.app/Contents/MacOS/jarvis",
    "Джарвис.app/Contents/Resources/Джарвис.command",
    "Джарвис.app/Contents/Resources/Прогресс.command",
)


MANIFEST = "SPUTNIK_MANIFEST.json"
VERSION = "SPUTNIK_VERSION"
SEMVER = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def _read_runtime(project: Path) -> dict[str, bytes]:
    contents = {}
    for name in [*(f"{module}.py" for module in MODULES), *FILES, *EXECUTABLES]:
        if name == MANIFEST:
            continue
        source = project / name
        if source.resolve(strict=True) != source or not source.is_file():
            raise ValueError(f"Ожидался обычный файл проекта: {name}")
        contents[name] = source.read_bytes()
    return contents


def _manifest(contents: dict[str, bytes]) -> bytes:
    raw = contents[VERSION].decode("ascii")
    version = raw.removesuffix("\n")
    if not SEMVER.fullmatch(version) or raw != version + "\n":
        raise ValueError("Версия выпуска должна иметь формат X.Y.Z.")
    files = {
        name: {"sha256": hashlib.sha256(data).hexdigest(),
               "mode": 0o755 if name in EXECUTABLES else 0o644}
        for name, data in contents.items()
    }
    value = {"format": 1, "version": version, "files": files}
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def refresh_manifest(project: Path) -> None:
    project = project.resolve()
    data = _manifest(_read_runtime(project))
    with tempfile.NamedTemporaryFile(dir=project, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        temporary.write_bytes(data)
        temporary.chmod(0o644)
        os.replace(temporary, project / MANIFEST)
    finally:
        temporary.unlink(missing_ok=True)


def build_archive(project: Path, destination: Path) -> None:
    project = project.resolve()
    if destination.suffix.lower() != ".zip":
        raise ValueError("Укажи файл с расширением .zip")
    contents = _read_runtime(project)
    manifest = project / MANIFEST
    expected = _manifest(contents)
    if manifest.is_symlink() or not manifest.is_file() or manifest.read_bytes() != expected:
        raise ValueError("Состав версии изменился. Обновите манифест через --refresh-manifest.")
    contents[MANIFEST] = expected
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        with ZipFile(temporary, "w") as archive:
            for name, data in contents.items():
                item = ZipInfo(f"{FOLDER}/{name}")
                item.create_system = 3  # Unix-права, в том числе для запуска .app из Finder.
                mode = 0o755 if name in EXECUTABLES else 0o644
                item.external_attr = (stat.S_IFREG | mode) << 16
                archive.writestr(item, data, compress_type=ZIP_DEFLATED)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path, nargs="?", help="Куда сохранить ZIP программы")
    parser.add_argument("--refresh-manifest", action="store_true",
                        help="Обновить контрольные суммы исходников при подготовке выпуска")
    args = parser.parse_args()
    if args.refresh_manifest:
        refresh_manifest(PROJECT)
    if args.zip:
        build_archive(PROJECT, args.zip)
        print(args.zip.absolute())
    elif not args.refresh_manifest:
        parser.error("Укажите ZIP или --refresh-manifest")


if __name__ == "__main__":
    main()
