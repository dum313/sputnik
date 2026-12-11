# -*- coding: utf-8 -*-
"""Проверки API самодиагностики без загрузки настоящих моделей."""

import json

import system_health


def test_health_ready_with_optional_whisper_missing(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(
        system_health.embedded_model,
        "status",
        lambda: {
            "enabled": True,
            "library": True,
            "loaded": True,
            "model": "Qwen3.5-9B-8bit",
            "path": "/models/Qwen3.5-9B-8bit",
            "installed": True,
            "state": "ready",
            "failed": False,
        },
    )
    monkeypatch.setattr(
        system_health.diary,
        "whisper_status",
        lambda: {
            "available": False,
            "state": "missing",
            "model": "small",
            "backend": "изолированное окружение",
            "python": "/tmp/whisper/python",
        },
    )
    monkeypatch.setattr(system_health, "_backup_status", lambda: {
        "state": "ready", "name": "бэкап.zip", "valid": True, "modified": "",
    })
    monkeypatch.setattr(system_health, "_module_ready", lambda _name: True)

    result = system_health.collect(str(tmp_path))

    assert result["ok"] is True
    assert result["overall"] == "degraded"
    assert result["identity"] == "Универсальный личный агент"


def test_health_keeps_workspace_ready_when_model_is_missing(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(
        system_health.embedded_model,
        "status",
        lambda: {
            "enabled": True,
            "library": True,
            "loaded": False,
            "model": "Qwen3.5-9B-8bit",
            "path": "",
            "installed": False,
            "state": "missing",
            "failed": False,
        },
    )
    monkeypatch.setattr(
        system_health.diary,
        "whisper_status",
        lambda: {
            "available": True,
            "state": "ready",
            "model": "small",
            "backend": "изолированное окружение",
            "python": "/tmp/whisper/python",
        },
    )
    monkeypatch.setattr(system_health, "_backup_status", lambda: {
        "state": "missing", "name": "", "valid": False,
    })
    monkeypatch.setattr(system_health, "_module_ready", lambda _name: True)

    result = system_health.collect(str(tmp_path))

    assert result["ok"] is True
    assert result["overall"] == "degraded"
    model = next(item for item in result["components"] if item["id"] == "model")
    assert model["state"] == "missing"
    assert model["required"] is False


def test_health_treats_lazy_installed_model_as_ready(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(
        system_health.embedded_model,
        "status",
        lambda: {
            "enabled": True,
            "library": True,
            "loaded": False,
            "model": "Qwen3.5-9B-4bit",
            "path": "/models/Qwen3.5-9B-4bit",
            "installed": True,
            "state": "installed",
            "failed": False,
        },
    )
    monkeypatch.setattr(
        system_health.diary,
        "whisper_status",
        lambda: {
            "available": True,
            "state": "ready",
            "model": "small",
            "backend": "изолированное окружение",
            "python": "/tmp/whisper/python",
        },
    )
    monkeypatch.setattr(system_health, "_backup_status", lambda: {
        "state": "ready", "name": "бэкап.zip", "valid": True, "modified": "",
    })
    monkeypatch.setattr(system_health, "_module_ready", lambda _name: True)

    result = system_health.collect(str(tmp_path))
    model = next(item for item in result["components"] if item["id"] == "model")

    assert result["ok"] is True
    assert result["overall"] == "ready"
    assert model["state"] == "ready"
    assert "загрузится при вопросе" in model["detail"]


def test_health_route_uses_http_status(monkeypatch):
    import app

    monkeypatch.setattr(
        system_health,
        "collect",
        lambda _base, port: {
            "ok": True,
            "overall": "ready",
            "summary": "готово",
            "components": [],
        },
    )
    response = app.app.test_client().get("/api/health")

    assert response.status_code == 200
    assert response.get_json()["overall"] == "ready"


def test_obsidian_status_reports_counts_without_absolute_paths(tmp_path, monkeypatch):
    vault = tmp_path / "Хранилище"
    skills = vault / "00-Система" / "Навыки"
    notes = vault / "03-Дневник"
    skills.mkdir(parents=True)
    notes.mkdir(parents=True)
    (skills / "план-дня.md").write_text("# План", encoding="utf-8")
    (skills / "помощник.md").write_text("# Помощник", encoding="utf-8")
    (notes / "2026-07-29.md").write_text("# День", encoding="utf-8")
    context = vault / "00-Система" / "Контекст.md"
    context.write_text("# Контекст", encoding="utf-8")

    monkeypatch.setattr(system_health.config, "SKILLS_DIR", str(skills))
    monkeypatch.setattr(system_health.config, "DIARY_NOTES_DIR", str(notes))
    monkeypatch.setattr(system_health.config, "CONTEXT_FILE", str(context))

    result = system_health.obsidian_status()

    assert result["connected"] is True
    assert result["state"] == "ready"
    assert result["vault_name"] == "Хранилище"
    assert result["skills"]["count"] == 2
    assert result["diary"]["count"] == 1
    assert str(tmp_path) not in result["detail"]
    assert str(tmp_path) not in json.dumps(result, ensure_ascii=False)
    assert "latest_name" not in result["skills"]
    assert "latest_name" not in result["diary"]


def test_obsidian_status_reports_partial_connection(tmp_path, monkeypatch):
    vault = tmp_path / "Хранилище"
    skills = vault / "00-Система" / "Навыки"
    skills.mkdir(parents=True)
    (skills / "план-дня.md").write_text("# План", encoding="utf-8")

    monkeypatch.setattr(system_health.config, "SKILLS_DIR", str(skills))
    monkeypatch.setattr(system_health.config, "DIARY_NOTES_DIR", str(vault / "03-Дневник"))
    monkeypatch.setattr(system_health.config, "CONTEXT_FILE", str(vault / "00-Система" / "Контекст.md"))

    result = system_health.obsidian_status()

    assert result["connected"] is True
    assert result["state"] == "partial"
    assert "частично" in result["detail"]


def test_latest_markdown_marks_unreadable_directory_unavailable(tmp_path, monkeypatch):
    folder = tmp_path / "Навыки"
    folder.mkdir()

    def fail_iterdir(_self):
        raise OSError("iCloud placeholder is temporarily unavailable")

    monkeypatch.setattr(system_health.Path, "iterdir", fail_iterdir)

    result = system_health._latest_markdown(str(folder))

    assert result == {
        "available": False,
        "count": 0,
        "latest_modified": "",
    }


# ---------- Этап 6: предупреждение, если дневник вне зоны бэкапа ----------

def test_health_предупреждает_если_diary_dir_вне_backup(tmp_path, monkeypatch):
    """backup.py бэкапит только пути внутри проекта — если DIARY_NOTES_DIR
    в .env указывает на Obsidian-хранилище снаружи, дневник реально не
    входит ни в один zip-бэкап (см. durable_stores.py, комментарий у
    записи "Дневник"). Раньше это было известно только по комментарию в
    коде, нигде не предупреждало на экране здоровья."""
    external = tmp_path.parent / "где-то-снаружи" / "дневник"
    monkeypatch.setattr(system_health.config, "DIARY_NOTES_DIR", str(external))

    coverage = system_health._diary_backup_coverage(str(tmp_path))
    assert coverage["external"] is True


def test_health_не_предупреждает_если_diary_dir_внутри_проекта(tmp_path, monkeypatch):
    inside = tmp_path / "data" / "diary" / "notes"
    monkeypatch.setattr(system_health.config, "DIARY_NOTES_DIR", str(inside))

    coverage = system_health._diary_backup_coverage(str(tmp_path))
    assert coverage["external"] is False


def test_obsidian_status_route_is_no_store(monkeypatch):
    import app

    monkeypatch.setattr(
        system_health,
        "obsidian_status",
        lambda: {
            "connected": True,
            "vault_name": "Хранилище",
            "skills": {"available": True, "count": 11},
            "diary": {"available": True, "count": 3},
            "context": {"available": True},
            "detail": "Obsidian подключён",
        },
    )
    response = app.app.test_client().get("/api/obsidian/status")

    assert response.status_code == 200
    assert response.get_json()["connected"] is True
    assert response.headers["Cache-Control"] == "no-store"


def test_backup_health_revalidates_after_expiry_and_replacement(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    name = "бэкап-test.zip"
    path = tmp_path / name
    path.write_bytes(b"good")
    clock = [1000.0]
    checks = []

    def validate(path, *, test_restore):
        assert not test_restore
        checks.append(path)
        return {"ok": Path(path).read_bytes() == b"good"}

    monkeypatch.setattr(system_health.backup, "BACKUPS_DIR", str(tmp_path))
    monkeypatch.setattr(system_health.backup, "validate_backup", validate)
    monkeypatch.setattr(system_health.time, "monotonic", lambda: clock[0])
    assert system_health._backup_status()["valid"]
    assert system_health._backup_status()["valid"] and len(checks) == 1
    clock[0] += 61
    assert system_health._backup_status()["valid"] and len(checks) == 2
    replacement = tmp_path / "new"
    replacement.write_bytes(b"oops")
    os.utime(replacement, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
    replacement.replace(path)
    assert not system_health._backup_status()["valid"] and len(checks) == 3
    path.unlink()
    assert system_health._backup_status()["state"] == "missing"
