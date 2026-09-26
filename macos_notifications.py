# -*- coding: utf-8 -*-
"""Безопасные системные уведомления macOS без сторонних библиотек."""

from __future__ import annotations

import platform
import shutil
import subprocess
from typing import Optional


_TIMEOUT_SECONDS = 5

# Пользовательские строки передаются osascript отдельными argv, а не
# подставляются в исходник AppleScript. Кавычки, обратные слеши, переносы строк
# и Unicode поэтому не могут превратиться в исполняемый AppleScript.
_NOTIFICATION_SCRIPT = """
on run argv
    set notificationTitle to item 1 of argv
    set notificationMessage to item 2 of argv
    set notificationSubtitle to item 3 of argv
    set notificationSound to item 4 of argv

    if notificationSubtitle is "" then
        if notificationSound is "" then
            display notification notificationMessage with title notificationTitle
        else
            display notification notificationMessage with title notificationTitle sound name notificationSound
        end if
    else
        if notificationSound is "" then
            display notification notificationMessage with title notificationTitle subtitle notificationSubtitle
        else
            display notification notificationMessage with title notificationTitle subtitle notificationSubtitle sound name notificationSound
        end if
    end if
end run
""".strip()


def _osascript_path() -> Optional[str]:
    """Вернуть абсолютный путь к osascript только на macOS."""
    if platform.system() != "Darwin":
        return None
    return shutil.which("osascript")


def is_available() -> bool:
    """Проверить, можно ли попытаться показать системное уведомление."""
    try:
        return _osascript_path() is not None
    except (OSError, ValueError):
        return False


def notify(
    title: str,
    message: str,
    subtitle: str = "",
    sound: str = "Glass",
) -> bool:
    """Показать уведомление macOS и вернуть, удалось ли это сделать.

    Функция никогда не запускает shell и не выбрасывает наружу ошибки
    ``osascript``. Пустой ``sound`` показывает уведомление без звука.
    """
    try:
        osascript = _osascript_path()
        if osascript is None:
            return False

        command = [
            osascript,
            "-e",
            _NOTIFICATION_SCRIPT,
            str(title),
            str(message),
            str(subtitle),
            str(sound),
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=_TIMEOUT_SECONDS,
        )
        return completed.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
