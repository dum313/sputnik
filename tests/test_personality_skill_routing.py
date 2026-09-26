# -*- coding: utf-8 -*-
"""Навык может потребовать режим характера, отличный от PERSONAL по умолчанию.

История (АУДИТ-КОДА-2026-08-23.md, PERS-01): personality_mode выбирался
только по agent_id ("PERSONAL" для copywriter/assistant/critic), поэтому
клиентский текст из навыка «Ответ клиенту» уходил в PERSONAL, а не в
SALES_CLIENT — в обход MODE_CONSTRAINTS["SALES_CLIENT"] (запрет иронии,
запрет упоминания комиссии в тексте клиенту). Навык теперь может явно
задать `режим_характера: SALES_CLIENT` во frontmatter (skills.py читает
поле в skill["personality_mode"]), и agents.orchestrate_command обязан
передать этот режим в models.query_agent(mode=...) для ролей, у которых
и так был бы личный тон.

Навыки берутся из изолированной tmp_path-папки (monkeypatch config.SKILLS_DIR),
а не из реального SKILLS_DIR — тесты не должны зависеть от содержимого
личного хранилища Obsidian вне репозитория.
"""

import config
import agents
import models


SKILL_CLIENT_REPLY = """---
название: Ответ клиенту
триггеры: ответь клиенту, напиши клиенту
режим_характера: SALES_CLIENT
---

# Навык: Ответ клиенту
"""

SKILL_NO_MODE = """---
название: План дня
триггеры: план дня
---

# Навык: План дня
"""


def _isolated_skills_dir(tmp_path, monkeypatch):
    d = tmp_path / "skills"
    d.mkdir()
    (d / "ответ-клиенту.md").write_text(SKILL_CLIENT_REPLY, encoding="utf-8")
    (d / "план-дня.md").write_text(SKILL_NO_MODE, encoding="utf-8")
    monkeypatch.setattr(config, "SKILLS_DIR", str(d))
    return str(d)


def _capture_modes(monkeypatch):
    calls = []

    def mock_query(*args, **kwargs):
        calls.append({"role": kwargs.get("role", ""), "mode": kwargs.get("mode")})
        return "ответ клиенту: приглашаю на показ в субботу в 12:00"

    monkeypatch.setattr(models, "query_agent", mock_query)
    return calls


def test_навык_ответ_клиенту_переопределяет_режим_на_sales_client(clean_memory, monkeypatch, tmp_path):
    _isolated_skills_dir(tmp_path, monkeypatch)
    calls = _capture_modes(monkeypatch)

    agents.orchestrate_command(
        "напиши клиенту ответ про показ в субботу", skill_id="ответ-клиенту"
    )

    личный_тон_вызовы = [c for c in calls if c["mode"] is not None]
    assert личный_тон_вызовы, "хотя бы одна роль с личным тоном должна была отработать"
    for call in личный_тон_вызовы:
        assert call["mode"] == "SALES_CLIENT", (
            f"навык «Ответ клиенту» задаёт SALES_CLIENT, а роль получила {call['mode']!r} — "
            "клиентский текст уходит в обход запрета на упоминание комиссии"
        )


def test_без_режима_в_навыке_остаётся_personal_по_умолчанию(clean_memory, monkeypatch, tmp_path):
    """Регресс-защита: навык без явного режима не должен неожиданно менять
    тон — только явное поле в frontmatter переключает режим."""
    _isolated_skills_dir(tmp_path, monkeypatch)
    calls = _capture_modes(monkeypatch)

    agents.orchestrate_command("составь план дня на понедельник", skill_id="план-дня")

    личный_тон_вызовы = [c for c in calls if c["mode"] is not None]
    assert личный_тон_вызовы, "хотя бы одна роль с личным тоном должна была отработать"
    for call in личный_тон_вызовы:
        assert call["mode"] == "PERSONAL"


def test_без_навыка_вообще_режим_personal_по_умолчанию(clean_memory, monkeypatch, tmp_path):
    _isolated_skills_dir(tmp_path, monkeypatch)
    calls = _capture_modes(monkeypatch)

    agents.orchestrate_command("просто личный вопрос без триггеров навыка")

    личный_тон_вызовы = [c for c in calls if c["mode"] is not None]
    assert личный_тон_вызовы, "хотя бы одна роль с личным тоном должна была отработать"
    for call in личный_тон_вызовы:
        assert call["mode"] == "PERSONAL"
