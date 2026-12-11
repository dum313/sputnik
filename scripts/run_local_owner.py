#!/usr/bin/env python3
"""Постоянный запуск владельца: локальная модель и подтверждаемые отправки.

До exec используются только stdlib. Рабочий .env не читается этим модулем:
app.py прочитает его штатно, но не сможет заменить защитные значения env.
Пути личного профиля не переназначаются на тестовый или новый профиль.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import sys
from typing import Mapping


_BASE_ENV = frozenset({
    "HOME", "USER", "LOGNAME", "TMPDIR", "PATH", "LANG", "LC_ALL", "LC_CTYPE",
    "SHELL", "__CF_USER_TEXT_ENCODING",
})
_LOCAL_RUNTIME_ENV = frozenset({
    "EMBEDDED_MODEL", "EMBEDDED_MODEL_PATH", "EMBEDDED_MODEL_IDLE_SECONDS",
    "EMBEDDED_MODEL_CACHE_MB", "WHISPER_PYTHON", "HF_HOME", "HF_HUB_CACHE",
    "HF_HUB_DISABLE_XET",
})
_DISABLED_SECRET_ENV = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "BITRIX_WEBHOOK_URL",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "WHATSAPP_CLOUD_ACCESS_TOKEN",
    "WHATSAPP_CLOUD_PHONE_NUMBER_ID", "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID",
    "WHATSAPP_CLOUD_API_VERSION", "WHATSAPP_CLOUD_APPROVED_TEMPLATES",
    "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON", "WHATSAPP_CLOUD_APP_SECRET",
    "WHATSAPP_CLOUD_VERIFY_TOKEN", "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL",
    "EXTRA_CA_BUNDLE",
)


def build_owner_env(project: Path, current_env: Mapping[str, str]) -> dict[str, str]:
    """Построить явное окружение без чтения файлов и изменения os.environ."""
    root = Path(os.path.abspath(os.fspath(project)))
    hook = root / "scripts" / "owner_runtime_hook"
    disabled = root / "data" / "local.nosync" / "disabled"
    allowed = _BASE_ENV | _LOCAL_RUNTIME_ENV
    env = {key: value for key, value in current_env.items() if key in allowed}
    env.update({
        "MODE": "offline",
        "HOST": "127.0.0.1", "PORT": "5050", "FLASK_DEBUG": "0",
        "AGENTS_AUTOSTOP": "0", "EMBEDDED_MODEL_WARMUP": "0",
        "DIARY_RETAIN_DAYS": "0", "BACKUPS_KEEP": "0",
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "JARVIS_TEST_NO_NETWORK": "1",
        "JARVIS_OWNER_RUNTIME": "1", "JARVIS_OWNER_PROJECT": str(root),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(hook),
        "MCP_CONFIG_FILE": "",
        "GOOGLE_CALENDAR_CREDENTIALS_FILE": str(disabled / "owner-google-client.json"),
        "GOOGLE_CALENDAR_TOKEN_FILE": str(disabled / "owner-google-token.json"),
    })
    env.update({key: "" for key in _DISABLED_SECRET_ENV})
    env.update({key: "" for key in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    )})
    return env


def _confirmed_server(project: Path):
    path = project / "scripts" / "launcher_lifecycle.py"
    spec = importlib.util.spec_from_file_location("owner_launcher_lifecycle", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Не найден проверяющий модуль локального запуска")
    lifecycle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lifecycle)
    return lifecycle.confirmed_server(5050, project)


def _local_process_started(value: str) -> datetime:
    """ps lstart не содержит timezone; он использует локальное время хоста."""
    months = {name: month for month, name in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1,
    )}
    parts = value.split()
    if len(parts) != 5 or parts[1] not in months:
        raise ValueError("Нераспознанное время процесса")
    hour, minute, second = (int(item) for item in parts[3].split(":"))
    local = datetime(int(parts[4]), months[parts[1]], int(parts[2]), hour, minute, second)
    # В повторившийся час при DST выбираем позднюю границу: лучше отказать
    # в reuse, чем принять marker, созданный до фактического старта процесса.
    return max(local.replace(fold=fold).astimezone(timezone.utc) for fold in (0, 1))


def _existing_owner_is_safe(project: Path, pid: int, identity: str) -> bool:
    """PID/cwd/argv уже проверены helper-ом; marker связывает с ним политику."""
    path = project / "logs" / "owner-runtime-state.json"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_size > 65536
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid()):
                return False
            raw = handle.read(65537)
        if len(raw) > 65536:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict) or type(data.get("pid")) is not int or data["pid"] != pid:
            return False
        required = {
            "guard_active": True, "mode": "offline", "automatic_media_deletion": False,
            "public_prices_enabled": True, "backup_rotation_deletion": False,
        }
        if any(type(data.get(key)) is not type(value) or data[key] != value
               for key, value in required.items()):
            return False
        if type(data.get("scheduler_state")) is not int or data["scheduler_state"] != 1:
            return False
        updated = datetime.fromisoformat(str(data["updated_at"]).replace("Z", "+00:00"))
        if updated.tzinfo is None:
            return False
        started = _local_process_started(identity)
        now = datetime.now(timezone.utc)
        return (started <= updated <= now + timedelta(seconds=5)
                and info.st_mtime >= started.timestamp())
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return False


def run_owner(project: Path, current_env: Mapping[str, str], *, reuse_only: bool = False, mobile_fd: int | None = None) -> int:
    """Переиспользовать подтверждённый сервер или заменить себя app.py."""
    root = Path(project).resolve()
    existing = _confirmed_server(root)
    if existing is not None:
        if not _existing_owner_is_safe(root, existing[0], existing[1]):
            raise RuntimeError(
                "Уже запущенный Джарвис: безопасный профиль не подтверждён; "
                "штатно остановите и перезапустите приложение."
            )
        print(json.dumps({"reused": True, "pid": existing[0], "port": 5050}))
        return 0
    if reuse_only:
        return 3
    env = build_owner_env(root, current_env)
    # Эти пути намеренно не должны содержать реальных OAuth-данных.
    if any(Path(env[key]).exists() for key in (
        "GOOGLE_CALENDAR_CREDENTIALS_FILE", "GOOGLE_CALENDAR_TOKEN_FILE",
    )):
        raise RuntimeError("В отключённом каталоге интеграций обнаружены файлы")
    python = root / ".venv" / "bin" / "python3"
    if not python.is_file() or not (root / "app.py").is_file():
        raise RuntimeError("Не найдены приложение или Python окружения проекта")
    # Один владелец начинает инициализацию даже при одновременном нажатии на Mac и Android.
    # Существующий готовый кабинет уже был проверен до этой блокировки.
    logs = root / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    if logs.is_symlink():
        raise RuntimeError("Недоступна локальная папка запуска кабинета")
    gate = os.open(logs / ".sputnik-owner-start.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Кабинет уже запускается. Повторите открытие через несколько секунд.") from None
        if mobile_fd is not None:
            os.set_inheritable(mobile_fd, True)
            env["SPUTNIK_MOBILE_OWNER_FD"] = str(mobile_fd)
        os.set_inheritable(gate, True)
        os.chdir(root)
        # Сохраняет PID и обычный app.py argv для независимой lifecycle-проверки.
        os.execve(str(python), [str(python), "app.py"], env)
    finally:
        os.close(gate)
    return 0  # Только для тестового fake execve; настоящий exec не возвращается.


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse-only", action="store_true", help="проверить уже запущенный сервер без запуска нового")
    parser.add_argument("--mobile-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        return run_owner(Path(__file__).resolve().parents[1], os.environ, reuse_only=args.reuse_only, mobile_fd=args.mobile_fd)
    except RuntimeError as exc:
        # Собственные и lifecycle-ошибки содержат только служебные объяснения.
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Безопасный локальный запуск не подтверждён; проверьте окружение проекта.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
