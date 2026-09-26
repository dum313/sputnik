# -*- coding: utf-8 -*-
"""Проверки безопасного слоя системных уведомлений macOS."""

from types import SimpleNamespace

import pytest

import macos_notifications as notifications


def _darwin_with_osascript(monkeypatch):
    monkeypatch.setattr(notifications.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        notifications.shutil,
        "which",
        lambda name: "/usr/bin/osascript" if name == "osascript" else None,
    )


def test_is_available_only_on_macos_with_osascript(monkeypatch):
    _darwin_with_osascript(monkeypatch)
    assert notifications.is_available() is True

    monkeypatch.setattr(notifications.platform, "system", lambda: "Linux")
    assert notifications.is_available() is False

    monkeypatch.setattr(notifications.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(notifications.shutil, "which", lambda _name: None)
    assert notifications.is_available() is False


def test_notify_passes_untrusted_unicode_as_separate_arguments(monkeypatch):
    _darwin_with_osascript(monkeypatch)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(notifications.subprocess, "run", fake_run)
    title = 'День "А"'
    message = 'Позвонить\nклиенту"; do shell script "touch /tmp/nope'
    subtitle = "Диспетчер \\ дня"

    assert notifications.notify(title, message, subtitle, "Glass") is True

    command = captured["command"]
    assert command[:2] == ["/usr/bin/osascript", "-e"]
    assert command[3:] == [title, message, subtitle, "Glass"]
    assert title not in command[2]
    assert message not in command[2]
    assert captured["kwargs"] == {
        "capture_output": True,
        "check": False,
        "stdin": notifications.subprocess.DEVNULL,
        "timeout": 5,
    }


def test_notify_supports_empty_subtitle_and_silent_mode(monkeypatch):
    _darwin_with_osascript(monkeypatch)
    commands = []

    def fake_run(command, **_kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(notifications.subprocess, "run", fake_run)

    assert notifications.notify("Джарвис", "Пора сделать паузу", sound="") is True
    assert commands[0][-2:] == ["", ""]


def test_notify_returns_false_when_osascript_is_missing(monkeypatch):
    monkeypatch.setattr(notifications.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(notifications.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        notifications.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("subprocess.run не должен вызываться"),
    )

    assert notifications.notify("Заголовок", "Текст") is False


@pytest.mark.parametrize(
    "failure",
    [
        OSError("osascript недоступен"),
        notifications.subprocess.TimeoutExpired(
            cmd=["osascript"],
            timeout=5,
        ),
    ],
)
def test_notify_swallows_process_errors(monkeypatch, failure):
    _darwin_with_osascript(monkeypatch)

    def fake_run(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(notifications.subprocess, "run", fake_run)

    assert notifications.notify("Заголовок", "Текст") is False


def test_notify_returns_false_for_nonzero_exit(monkeypatch):
    _darwin_with_osascript(monkeypatch)
    monkeypatch.setattr(
        notifications.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1),
    )

    assert notifications.notify("Заголовок", "Текст") is False
