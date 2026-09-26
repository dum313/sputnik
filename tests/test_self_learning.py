# -*- coding: utf-8 -*-
"""Tests for self-learning (LLM замокан)."""

import os
import json
from pathlib import Path
import pytest

import config
import action_center
import self_learning as sl


@pytest.fixture(autouse=True)
def learn_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(tmp_path / "k" / "память.md"))
    monkeypatch.setattr(config, "SKILLS_DIR", str(tmp_path / "skills"))
    action_center._center.clear()
    sl._pending_draft_actions.clear()
    yield tmp_path
    action_center._center.clear()
    sl._pending_draft_actions.clear()


class TestExperienceLog:
    def test_log_and_read(self):
        sl.log_experience("Подборка двушек", "Подборка новостроек", True, "готово")
        sl.log_experience("Ответ Ивану", None, False)
        exp = sl.recent_experience()
        assert len(exp) == 2
        assert exp[0]["skill"] == "Подборка новостроек"
        assert exp[1]["success"] is False

    def test_empty(self):
        assert sl.recent_experience() == []


class TestCreateSkill:
    def test_creates_draft_file(self):
        path = sl.create_skill_file("Прогрев базы", ["прогрев", "кому написать"],
                                    "## Шаги\n1. Проверить клиентов.")
        assert path and os.path.exists(path)
        content = open(path, encoding="utf-8").read()
        assert "авто-черновик" in content
        assert "триггеры: прогрев, кому написать" in content
        assert os.path.basename(os.path.dirname(path)) == sl.DRAFTS_SUBDIR
        import skills as skills_module
        assert skills_module.get_skill("Прогрев базы") is None

    def test_skips_existing(self):
        sl.create_skill_file("Прогрев базы", ["прогрев"], "тело")
        assert sl.create_skill_file("Прогрев базы", ["прогрев"], "тело") is None

    def test_slugify(self):
        assert sl._slugify("Ответ клиенту / Avito!") == "ответ-клиенту--avito"


class TestAppendToSkill:
    def test_creates_inert_update_draft(self):
        active = os.path.join(config.SKILLS_DIR, "тестовый.md")
        os.makedirs(config.SKILLS_DIR, exist_ok=True)
        original = "---\nназвание: Тестовый\nтриггеры: тест\n---\n\n## Шаги\n1. х\n"
        with open(active, "w", encoding="utf-8") as stream:
            stream.write(original)
        assert sl.append_to_skill("тестовый", "всегда указывать срок сдачи")
        assert open(active, encoding="utf-8").read() == original
        drafts = list((Path(config.SKILLS_DIR) / sl.DRAFTS_SUBDIR).glob("*.md"))
        assert len(drafts) == 1
        content = drafts[0].read_text(encoding="utf-8")
        assert "авто-черновик" in content and "срок сдачи" in content

    def test_missing_skill(self):
        assert sl.append_to_skill("нет-такого", "х") is False


class TestDraftApproval:
    def test_new_skill_activates_only_after_action_confirmation(self):
        path = sl.create_skill_file("Ипотека", ["ипотека"], "## Шаги\n1. Считать.")
        assert path
        filename = os.path.basename(path)

        queued = sl.request_approve_draft(filename)

        import skills as skills_module
        assert skills_module.get_skill("Ипотека") is None
        action_center.confirm_action(queued["action"]["id"])
        skill = skills_module.get_skill("Ипотека")
        assert skill is not None and skill["status"] == "active"
        assert not os.path.exists(path)

    def test_update_draft_checks_source_version_and_needs_confirmation(self):
        os.makedirs(config.SKILLS_DIR, exist_ok=True)
        active = os.path.join(config.SKILLS_DIR, "ответ.md")
        original = "---\nназвание: Ответ\nтриггеры: ответ\n---\n\nБаза\n"
        Path(active).write_text(original, encoding="utf-8")
        assert sl.append_to_skill("ответ", "предлагать два слота")
        draft = sl.list_skill_drafts()[0]

        queued = sl.request_approve_draft(draft["id"])
        assert Path(active).read_text(encoding="utf-8") == original
        action_center.confirm_action(queued["action"]["id"])

        updated = Path(active).read_text(encoding="utf-8")
        assert "предлагать два слота" in updated
        assert "одобрено" in updated

    def test_changed_draft_is_rejected_after_queue(self):
        path = sl.create_skill_file("Черновик", ["тест"], "исходный текст")
        queued = sl.request_approve_draft(os.path.basename(path))
        Path(path).write_text("подмена", encoding="utf-8")

        with pytest.raises(action_center.ActionExecutionError):
            action_center.confirm_action(queued["action"]["id"])

        import skills as skills_module
        assert skills_module.get_skill("Черновик") is None


class TestFeedback:
    def test_feedback_attaches_to_last(self):
        sl.log_experience("задача 1", None, True)
        sl.log_experience("задача 2", None, True)
        assert sl.log_feedback("down", "выдумал метро")
        exp = sl.recent_experience()
        assert exp[-1]["оценка"] == "👎" and exp[-1]["комментарий"] == "выдумал метро"
        assert "оценка" not in exp[-2]

    def test_feedback_empty_log(self):
        assert sl.log_feedback("up") is False


class TestStyleLearning:
    @pytest.fixture(autouse=True)
    def style_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("STYLE_EXAMPLES_DIR", str(tmp_path / "примеры"))

    def test_no_examples(self):
        result = sl.learn_style()
        assert result["ok"] is False and "Нет примеров" in result["error"]

    def test_learn_and_get(self, monkeypatch):
        import os as _os, models
        d = sl._style_examples_dir()
        _os.makedirs(d, exist_ok=True)
        with open(_os.path.join(d, "пример1.txt"), "w", encoding="utf-8") as f:
            f.write("Иван, добрый день! Это Примеров. Подобрал варианты, гляньте 🙂")
        monkeypatch.setattr(models, "query_agent",
                            lambda **kw: "- здоровается: «добрый день»\n- эмодзи 🙂")
        result = sl.learn_style()
        assert result["ok"] and result["files"] == 1
        style = sl.get_style()
        assert "добрый день" in style and "Мой стиль" in style

    def test_get_style_empty(self):
        assert sl.get_style() == ""


class TestLearnCycle:
    def _fill_experience(self, n=6):
        for i in range(n):
            sl.log_experience(f"посчитай ипотеку клиенту {i}", None, True)

    def test_skips_when_little_experience(self):
        sl.log_experience("задача", None, True)
        result = sl.learn_cycle()
        assert result["skipped"] and "мало" in result["skipped"]

    def test_creates_skill_from_proposal(self, monkeypatch):
        import models
        self._fill_experience()
        monkeypatch.setattr(models, "query_agent", lambda **kw: json.dumps([{
            "действие": "создать", "название": "Расчёт ипотеки",
            "триггеры": ["ипотека", "посчитай ипотеку"],
            "тело": "## Шаги\n1. Узнать сумму.\n2. Посчитать платёж.",
        }], ensure_ascii=False))
        result = sl.learn_cycle()
        assert result["created"] == ["Расчёт ипотеки"]
        import skills as skills_module
        skill = skills_module.get_skill("Расчёт ипотеки")
        assert skill is None
        draft = os.path.join(config.SKILLS_DIR, sl.DRAFTS_SUBDIR, "расчёт-ипотеки.md")
        assert os.path.exists(draft)

    def test_update_proposal(self, monkeypatch):
        import models
        os.makedirs(config.SKILLS_DIR, exist_ok=True)
        active = os.path.join(config.SKILLS_DIR, "ответ-клиенту.md")
        original = "---\nназвание: Ответ клиенту\nтриггеры: ответ\n---\n\n## Шаги\n1. х\n"
        with open(active, "w", encoding="utf-8") as stream:
            stream.write(original)
        self._fill_experience()
        monkeypatch.setattr(models, "query_agent", lambda **kw: json.dumps([{
            "действие": "дополнить", "навык": "ответ-клиенту",
            "дополнение": "всегда предлагать 2 слота времени",
        }], ensure_ascii=False))
        result = sl.learn_cycle()
        assert result["updated"] == ["ответ-клиенту"]
        assert open(active, encoding="utf-8").read() == original
        drafts_dir = Path(config.SKILLS_DIR) / sl.DRAFTS_SUBDIR
        assert any("всегда предлагать 2 слота" in p.read_text(encoding="utf-8")
                   for p in drafts_dir.glob("*.md"))

    def test_llm_garbage_is_safe(self, monkeypatch):
        import models
        self._fill_experience()
        monkeypatch.setattr(models, "query_agent", lambda **kw: "никакого json тут нет")
        result = sl.learn_cycle()
        assert result["created"] == [] and result["updated"] == []

    def test_second_cycle_needs_new_experience(self, monkeypatch):
        import models
        self._fill_experience()
        monkeypatch.setattr(models, "query_agent", lambda **kw: "[]")
        sl.learn_cycle()
        result = sl.learn_cycle()  # без нового опыта
        assert result["skipped"] and "мало" in result["skipped"]

    def test_max_new_skills_limit(self, monkeypatch):
        import models
        self._fill_experience()
        proposals = [
            {"действие": "создать", "название": f"Навык {i}",
             "триггеры": [f"т{i}"], "тело": "## Шаги\n1."} for i in range(3)
        ]
        monkeypatch.setattr(models, "query_agent",
                            lambda **kw: json.dumps(proposals, ensure_ascii=False))
        result = sl.learn_cycle()
        assert len(result["created"]) == sl.MAX_NEW_SKILLS
