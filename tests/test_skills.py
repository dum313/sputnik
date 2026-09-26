# -*- coding: utf-8 -*-
"""Tests for the skills system."""

import os
import pytest

import skills


SAMPLE_SKILL = """---
название: Тестовый навык
триггеры: подборка, квартира
расписание: daily 09:00
---

# Навык: Тестовый

## Шаги
1. Сделать дело.
"""

SKILL_NO_META = """# Навык без метаданных

Просто текст.
"""


@pytest.fixture
def skills_dir(tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    (d / "тестовый.md").write_text(SAMPLE_SKILL, encoding="utf-8")
    (d / "простой.md").write_text(SKILL_NO_META, encoding="utf-8")
    (d / "README.md").write_text("# readme", encoding="utf-8")
    (d / "не-навык.txt").write_text("txt", encoding="utf-8")
    return str(d)


class TestLoadSkills:
    def test_loads_md_files_only(self, skills_dir):
        loaded = skills.load_skills(skills_dir)
        ids = {s["id"] for s in loaded}
        assert ids == {"тестовый", "простой"}  # README и .txt пропущены

    def test_parses_frontmatter(self, skills_dir):
        skill = skills.get_skill("тестовый", skills_dir)
        assert skill["name"] == "Тестовый навык"
        assert skill["triggers"] == ["подборка", "квартира"]
        assert skill["schedule_raw"] == "daily 09:00"
        assert skill["schedule"] == {"trigger": "cron", "hour": 9, "minute": 0}

    def test_body_has_no_frontmatter(self, skills_dir):
        skill = skills.get_skill("тестовый", skills_dir)
        assert "---" not in skill["body"].split("\n")[0]
        assert "Сделать дело" in skill["body"]

    def test_skill_without_meta(self, skills_dir):
        skill = skills.get_skill("простой", skills_dir)
        assert skill["name"] == "простой"
        assert skill["triggers"] == []
        assert skill["schedule"] is None

    def test_missing_dir_returns_empty(self, tmp_path):
        assert skills.load_skills(str(tmp_path / "nope")) == []

    def test_auto_draft_is_inert_until_explicit_activation(self, skills_dir):
        draft = os.path.join(skills_dir, "черновик.md")
        with open(draft, "w", encoding="utf-8") as stream:
            stream.write(
                "---\nназвание: Опасный черновик\nтриггеры: всегда\n"
                "статус: авто-черновик\n---\n\nНе выполнять.\n"
            )

        assert skills.get_skill("черновик", skills_dir) is None
        assert skills.find_skill_for_task("всегда", skills_dir) is None
        all_items = skills.load_skills(skills_dir, include_drafts=True)
        assert any(item["id"] == "черновик" for item in all_items)


class TestGetSkill:
    def test_by_id(self, skills_dir):
        assert skills.get_skill("тестовый", skills_dir) is not None

    def test_by_name(self, skills_dir):
        assert skills.get_skill("Тестовый навык", skills_dir) is not None

    def test_not_found(self, skills_dir):
        assert skills.get_skill("нет-такого", skills_dir) is None


class TestFindSkillForTask:
    def test_matches_by_trigger(self, skills_dir):
        skill = skills.find_skill_for_task("Сделай подборку для клиента", skills_dir)
        assert skill is not None
        assert skill["id"] == "тестовый"

    def test_no_match(self, skills_dir):
        assert skills.find_skill_for_task("Совсем другая задача", skills_dir) is None

    def test_case_insensitive(self, skills_dir):
        skill = skills.find_skill_for_task("ПОДБОРКА срочно", skills_dir)
        assert skill is not None


class TestSchedule:
    def test_daily(self):
        assert skills._parse_schedule("daily 09:30") == {
            "trigger": "cron", "hour": 9, "minute": 30
        }

    def test_weekly(self):
        assert skills._parse_schedule("weekly mon 10:00") == {
            "trigger": "cron", "day_of_week": "mon", "hour": 10, "minute": 0
        }

    def test_hourly(self):
        assert skills._parse_schedule("hourly") == {"trigger": "cron", "minute": 0}

    def test_invalid(self):
        assert skills._parse_schedule("каждый вторник") is None
        assert skills._parse_schedule("weekly xyz 10:00") is None

    def test_get_scheduled_skills(self, skills_dir):
        scheduled = skills.get_scheduled_skills(skills_dir)
        assert len(scheduled) == 1
        assert scheduled[0]["id"] == "тестовый"


class TestFormatContext:
    def test_format(self, skills_dir):
        skill = skills.get_skill("тестовый", skills_dir)
        ctx = skills.format_skill_context(skill)
        assert "НАВЫК: Тестовый навык" in ctx
        assert "Сделать дело" in ctx
