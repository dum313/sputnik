"""Установка локальной службы выделенного текста системными инструментами macOS."""

from __future__ import annotations

import ctypes
import fcntl
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
NAME = "Сохранить в Спутник"
IDENTIFIER = "local.sputnik.capture-service"
PORT_NAME = "SputnikQuickCapture"
REGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
PBS = "/System/Library/CoreServices/pbs"
CHORD = "^~@s"


def run(command):
    return subprocess.run(command, capture_output=True, check=True, timeout=45)


def install_shortcut():
    result = subprocess.run(["/usr/bin/defaults", "export", "pbs", "-"], capture_output=True, timeout=10)
    preferences = plistlib.loads(result.stdout) if result.returncode == 0 else {}
    services = preferences.get("NSServicesStatus", {})
    key = f"{IDENTIFIER} - {NAME} - capture"
    # Пользователь мог назначить сочетание вручную или выключить службу.
    if key in services or any(sorted(str(entry.get("key_equivalent", "")).lower()) == sorted(CHORD)
                              for entry in services.values() if isinstance(entry, dict)):
        return
    run(["/usr/bin/defaults", "write", "pbs", "NSServicesStatus", "-dict-add",
         key, '{ key_equivalent = "' + CHORD + '"; }'])


def install(project: Path, services: Path):
    source = project / "scripts/macos/capture-service.js"
    version = hashlib.sha256(source.read_bytes() + Path(__file__).read_bytes()).hexdigest()
    target = services / (NAME + ".app")
    services.mkdir(parents=True, exist_ok=True)
    lock = os.open(services / ".sputnik-capture-install.lock",
                   os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if target.is_symlink():
            raise ValueError("Имя службы уже занято.")
        if target.exists():
            previous = plistlib.loads((target / "Contents/Info.plist").read_bytes())
            if previous.get("CFBundleIdentifier") != IDENTIFIER or "SputnikCaptureVersion" not in previous:
                raise ValueError("Имя службы уже занято.")
            if previous["SputnikCaptureVersion"] == version and previous.get("SputnikProjectRoot") == str(project):
                return
        with tempfile.TemporaryDirectory(prefix=".sputnik-capture-", dir=services) as stage:
            built = Path(stage) / target.name
            run(["/usr/bin/osacompile", "-l", "JavaScript", "-s", "-o", str(built), str(source)])
            info_file = built / "Contents/Info.plist"
            info = plistlib.loads(info_file.read_bytes())
            info.update(CFBundleIdentifier=IDENTIFIER, CFBundleName=PORT_NAME, LSUIElement=True,
                        SputnikCaptureVersion=version, SputnikProjectRoot=str(project),
                        NSServices=[{"NSMenuItem": {"default": NAME}, "NSMessage": "capture",
                                     "NSPortName": PORT_NAME, "NSRequiredContext": {},
                                     "NSSendTypes": ["public.utf8-plain-text", "public.url", "public.rtf"]}])
            info_file.write_bytes(plistlib.dumps(info))
            run(["/usr/bin/codesign", "--force", "--sign", "-", str(built)])
            if target.exists():
                # Darwin RENAME_SWAP меняет две директории местами одной операцией.
                swap = ctypes.CDLL(None, use_errno=True).renamex_np
                if swap(os.fsencode(built), os.fsencode(target), 2) != 0:
                    raise OSError(ctypes.get_errno(), "Не удалось обновить службу")
            else:
                built.rename(target)
            try:
                run([REGISTER, "-f", str(target)])
                install_shortcut()
                run([PBS, "-update"])
            except (OSError, ValueError, subprocess.SubprocessError):
                if built.exists():
                    swap(os.fsencode(built), os.fsencode(target), 2)
                else:
                    target.rename(built)
                raise


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("Служба доступна в macOS.")
    try:
        install(PROJECT, Path.home() / "Library/Services")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit("Не удалось зарегистрировать службу «Сохранить в Спутник».")
