"""Собрать ZIP кабинета из исходников, без файлов рабочего профиля."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


PROJECT = Path(__file__).resolve().parents[1]
FOLDER = "Джарвис"

# Новые файлы в проекте, профиле или каталоге интерфейса никогда не добавляются
# автоматически. Состав обновляется при появлении новой зависимости кабинета.
MODULES = (
    "action_center", "agent_core", "agent_team", "agents", "analytics", "app",
    "backup", "bitrix", "calc_tool", "call_list", "config", "conversations",
    "day_dispatcher", "db", "dialog_archive", "diary", "diary_pledges", "document_index", "durable_stores",
    "embedded_model", "export_clients", "finance", "google_calendar", "identity",
    "import_developers", "knowledge_graph", "local_agenda", "local_model_setup", "logger",
    "macos_notifications", "mcp_client", "meeting_brief", "memory", "model_progress", "models",
    "outbox_worker", "pdf_export", "personality", "podborka", "prices", "progress",
    "provider_adapter", "quick_capture", "repo_clients", "repo_finance", "repo_goals", "repo_outbox",
    "repo_prices", "repo_tasks", "repo_workflow", "screenshots", "self_code",
    "self_improve", "self_learning", "self_test", "skills", "storage",
    "system_health", "tasks_planner", "telegram_bot", "tool_hints", "utils",
    "web_policy", "web_tools", "whatsapp_cloud", "whatsapp_webhook_relay",
    "whisper_worker", "озвучка", "отчёт", "первое_касание", "сжатие",
)

FILES = (
    "LICENSE",
    "requirements_core.txt", "requirements_runtime.txt", "requirements_voice.txt",
    "requirements_calendar.txt",
    "scripts/launcher_lifecycle.py", "scripts/run_local_owner.py",
    "scripts/install_capture_service.py", "scripts/macos/capture-service.js", "scripts/owner_price_reads.py", "scripts/owner_runtime_hook/sitecustomize.py",
    "interface/index.html", "interface/assets/agent-team.js", "interface/assets/document-passage.js",
    "interface/assets/jarvis-brain-neural-core-v1.png", "interface/assets/local-agenda.js",
    "interface/assets/meeting-brief.js",
    "interface/assets/neural-command-center.css", "interface/assets/neural-command-center.js",
    "interface/assets/productivity-shell.css", "interface/assets/productivity-shell.js",
    "interface/vendor/three.min.js",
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


def build_archive(project: Path, destination: Path) -> None:
    project = project.resolve()
    if destination.suffix.lower() != ".zip":
        raise ValueError("Укажи файл с расширением .zip")
    destination.parent.mkdir(parents=True, exist_ok=True)
    members = [*(f"{module}.py" for module in MODULES), *FILES, *EXECUTABLES]
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        with ZipFile(temporary, "w") as archive:
            for name in members:
                source = project / name
                if source.resolve(strict=True) != source or not source.is_file():
                    raise ValueError(f"Ожидался обычный файл проекта: {name}")
                item = ZipInfo(f"{FOLDER}/{name}")
                item.create_system = 3  # Unix-права, в том числе для запуска .app из Finder.
                mode = 0o755 if name in EXECUTABLES else 0o644
                item.external_attr = (stat.S_IFREG | mode) << 16
                archive.writestr(item, source.read_bytes(), compress_type=ZIP_DEFLATED)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path, help="Куда сохранить ZIP новой программы")
    args = parser.parse_args()
    build_archive(PROJECT, args.zip)
    print(args.zip.absolute())


if __name__ == "__main__":
    main()
