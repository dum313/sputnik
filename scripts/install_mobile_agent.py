"""Подключение одного профиля Спутника к Android через частный интерфейс Mac."""

from __future__ import annotations

import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(PROJECT))
from scripts import install_update_agent as lifecycle

LABEL = "local.sputnik.android"
PORT = 5058
PROFILE_PATHS = ("JARVIS_DB_FILE", "DIARY_NOTES_DIR")
PRIVATE = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
TAILNET = ipaddress.ip_network("100.64.0.0/10")


class MobileAgentError(RuntimeError):
    pass


def _plist():
    return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def interface_choices():
    if sys.platform != "darwin":
        return []
    result = subprocess.run(["/sbin/ifconfig", "-a"], capture_output=True, text=True, timeout=5, check=True)
    choices = {}
    iface = ""
    for line in result.stdout.splitlines():
        if line and not line[0].isspace():
            match = re.match(r"(\w+): flags=\d+<([^>]+)>", line)
            iface = match[1] if match and "UP" in match[2].split(",") else ""
        match = re.match(r"\s+inet (\S+)\s", line)
        if not iface or not match:
            continue
        try:
            ip = ipaddress.IPv4Address(match[1])
        except ValueError:
            continue
        if re.fullmatch(r"(?:en|bridge)\d+", iface) and any(ip in net for net in PRIVATE):
            label = "Локальная сеть"
        elif re.fullmatch(r"(?:utun|tailscale)\d+", iface) and ip in TAILNET:
            label = "VPN / Tailscale"
        else:
            continue
        choices[str(ip)] = {"host": str(ip), "label": label}
    return sorted(choices.values(), key=lambda item: (item["label"] != "Локальная сеть", item["host"]))


def _definition(project, host, paths):
    return {
        "Label": LABEL,
        "ProgramArguments": [str(project / ".venv/bin/python3"), "-I", "-B",
                             str(project / "scripts/install_mobile_agent.py"), "serve", "--host", host],
        "WorkingDirectory": str(project),
        "EnvironmentVariables": {"PYTHON_DOTENV_DISABLED": "1", **paths},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Background",
    }


def _binding(project):
    saved = lifecycle._read(_plist())
    if saved is None:
        return None, False
    args = saved.get("ProgramArguments") if isinstance(saved, dict) else None
    env = saved.get("EnvironmentVariables") if isinstance(saved, dict) else None
    if isinstance(args, list) and args and isinstance(env, dict):
        paths = {key: env[key] for key in PROFILE_PATHS if isinstance(env.get(key), str)}
        if isinstance(args[-1], str) and saved == _definition(project, args[-1], paths):
            return args[-1], False
    return None, True


def _loaded():
    service = f"gui/{os.getuid()}/{LABEL}"
    return subprocess.run(["/bin/launchctl", "print", service], capture_output=True, text=True, timeout=5)


def _listening(host, listing):
    pid = re.search(r"^\s*pid = (\d+)\s*$", listing.stdout, flags=re.MULTILINE)
    if listing.returncode or not pid:
        return False
    result = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", pid[1], "-iTCP:" + str(PORT),
                             "-sTCP:LISTEN", "-Fn"], capture_output=True, text=True, timeout=5)
    return result.returncode == 0 and f"n{host}:{PORT}" in result.stdout.splitlines()


def status(project=PROJECT):
    import mobile_companion
    project = Path(project).resolve()
    host, elsewhere = _binding(project)
    choices = interface_choices()
    return {"ok": True, "enabled": bool(host), "host": host, "bound_elsewhere": elsewhere,
            "listening": bool(host and _listening(host, _loaded())), "interfaces": choices,
            "device_count": mobile_companion.device_count(project)}


def _configure(project, enable, host):
    path = _plist()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    service = domain + "/" + LABEL
    with lifecycle._lockfile(path.with_suffix(".lock")) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing, elsewhere = _binding(project)
        loaded = _loaded().returncode == 0
        if elsewhere or (loaded and not existing):
            raise MobileAgentError("Служба связи уже принадлежит другой копии Спутника.")
        if enable:
            choices = interface_choices()
            host = host or existing or (choices[0]["host"] if choices else None)
            if host not in {item["host"] for item in choices}:
                raise MobileAgentError("Выберите доступную локальную сеть Mac или подключите Tailscale.")
            if existing and existing != host:
                raise MobileAgentError("Отключите связь перед выбором другой сети.")
            if not (project / ".venv/bin/python3").is_file():
                raise MobileAgentError("Сначала откройте кабинет Спутника на Mac.")
            if not existing:
                paths = {key: str(Path(os.environ[key]).absolute()) for key in PROFILE_PATHS if os.environ.get(key)}
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
                    new_path = Path(out.name)
                    try:
                        plistlib.dump(_definition(project, host, paths), out)
                        out.flush()
                        os.fsync(out.fileno())
                        os.replace(new_path, path)
                    finally:
                        new_path.unlink(missing_ok=True)
            if not loaded and (lifecycle._launchctl("enable", service)
                               or lifecycle._launchctl("bootstrap", domain, str(path))):
                if not existing:
                    path.unlink(missing_ok=True)
                raise MobileAgentError("macOS не запустила службу связи с Android.")
        elif existing:
            if loaded and lifecycle._launchctl("bootout", service):
                raise MobileAgentError("macOS не смогла остановить службу связи.")
            path.unlink()


def configure(project, enable, host=None):
    if sys.platform != "darwin":
        raise MobileAgentError("Подключение Android доступно на Mac.")
    project = Path(project).resolve()
    _configure(project, enable, host)
    return status(project)


def pairing(project=PROJECT):
    import mobile_companion
    project = Path(project).resolve()
    path = _plist()
    if not path.exists():
        raise MobileAgentError("Сначала включите связь с Android.")
    with lifecycle._lockfile(path.with_suffix(".lock")) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        host, elsewhere = _binding(project)
        if elsewhere or not host or host not in {choice["host"] for choice in interface_choices()}:
            raise MobileAgentError("Выбранная сеть Mac недоступна. Проверьте настройки связи.")
        if not _listening(host, _loaded()):
            raise MobileAgentError("Служба ещё не готова. Повторите через несколько секунд.")
        return {"ok": True, "uri": mobile_companion.create_pairing(project, host), "expires_in": 300}


def revoke(project=PROJECT):
    import mobile_companion
    mobile_companion.revoke_all(Path(project).resolve())
    return {"ok": True}


def _update_check(project):
    from scripts.mobile_owner_process import desktop_starting, owns_background
    pending = project / ".sputnik-release/pending.json"
    # Если выпуск уже пробовали применить при входе в lease (напр. локальная
    # правка), повторяем позже. Новая подготовленная версия проверяется сразу.
    next_check = time.monotonic() + (300 if pending.exists() else 2)

    def should_stop():
        nonlocal next_check
        now = time.monotonic()
        if now < next_check:
            return False
        next_check = now + 5
        if not pending.is_file() or desktop_starting(project):
            return False
        return owns_background(project) or not lifecycle._legacy_active(project)

    return should_stop


def serve(project, host):
    # Сначала восстановление/установка, затем exec уже целого выпуска. Держим
    # shared lease до конца TLS-запросов, освобождаем при подготовленном выпуске.
    os.umask(0o077)
    lifecycle.guard_python_entry(project / "mobile_companion.py")
    if _binding(project) != (host, False) or host not in {i["host"] for i in interface_choices()}:
        raise MobileAgentError("Выбранная сеть Mac недоступна.")
    import mobile_companion
    from scripts.mobile_owner_process import release_owner
    stopping = False
    def stop(_sig, _frame):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    check_update = _update_check(project)
    try:
        mobile_companion.serve(project, host, port=PORT, should_stop=lambda: stopping or check_update())
    finally:
        release_owner(project)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["status", "enable", "disable", "serve"])
    parser.add_argument("--host")
    args = parser.parse_args()
    try:
        if args.action == "serve":
            serve(PROJECT, args.host)
            return 0
        result = status() if args.action == "status" else configure(PROJECT, args.action == "enable", args.host)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error):
        result = {"ok": False, "message": "Служба связи с Android недоступна."}
    print(json.dumps(result, ensure_ascii=False))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
