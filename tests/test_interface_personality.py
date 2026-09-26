# -*- coding: utf-8 -*-
"""Компактный раздел настроек «Характер» в браузерном интерфейсе
(АУДИТ-КОДА-2026-08-21.md, Personality/Этап 5) — без переделки дизайна:
секция вписана в существующую колонку Диспетчера дня тем же классом
day-panel, что и «Уведомления»."""

import shutil
import subprocess
from pathlib import Path

import pytest

INDEX = Path(__file__).resolve().parents[1] / "interface" / "index.html"

TRAITS = [
    "ambition", "first_principles", "systems_thinking", "initiative",
    "directness", "challenge_user", "discipline", "automation_bias",
    "humor", "irony", "risk_tolerance", "verbosity",
]

MODES = ["PERSONAL", "PLANNING", "FINANCE", "STRATEGY", "ENGINEERING", "SALES_CLIENT"]


def _source() -> str:
    return INDEX.read_text(encoding="utf-8")


def test_секция_характера_существует_и_компактна():
    source = _source()
    assert 'id="personality-title"' in source
    assert 'id="personality-mode"' in source
    assert 'id="personality-save"' in source
    assert 'id="personality-reset"' in source
    # Вписана в существующий класс панели — не новый дизайн-компонент.
    section_start = source.index('aria-labelledby="personality-title"')
    section_snippet = source[section_start - 40:section_start]
    assert "day-panel" in section_snippet


def test_все_12_черт_и_все_режимы_представлены():
    source = _source()
    for trait in TRAITS:
        assert f'data-trait="{trait}"' in source, f"нет ползунка для {trait}"
    for mode in MODES:
        assert f'value="{mode}"' in source, f"нет пункта режима {mode}"


def test_используется_rest_api_контракт():
    source = _source()
    assert 'requestJSON("/api/personality")' in source
    assert 'putJSON("/api/personality",payload)' in source
    assert 'postJSON("/api/personality/reset",{})' in source


def test_режимы_показаны_карточками_а_не_только_выпадающим_списком():
    """Этап 8 UX: "характер Джарвиса" — не набор ползунков, а понятные
    режимы. select остаётся источником данных для существующего кода
    сохранения/загрузки (requestJSON/putJSON), но визуально скрыт — режимы
    выбираются кликом по карточке."""
    source = _source()
    assert 'id="personality-mode-cards"' in source
    for mode in MODES:
        assert f'data-mode="{mode}"' in source, f"нет карточки режима {mode}"
    assert 'id="personality-mode" style="display:none"' in source
    assert "setPersonalityModeCard" in source


def test_слайдеры_черт_свёрнуты_в_расширенные_настройки():
    source = _source()
    assert 'id="personality-advanced-toggle"' in source
    assert 'id="personality-advanced-box" style="display:none"' in source
    # Ползунки лежат ВНУТРИ свёрнутого блока, а не рядом с карточками режимов.
    box_start = source.index('id="personality-advanced-box"')
    box_end = source.index("</div>\n              <button class=\"btn day-settings-save\" id=\"personality-save\"")
    box_snippet = source[box_start:box_end]
    for trait in TRAITS:
        assert f'data-trait="{trait}"' in box_snippet


def test_javascript_синтаксически_корректен():
    """Ошибка в JS ничего не сломает при импорте Python — интерфейс просто
    замолчит. Проверяем реальным движком, а не глазами."""
    import re

    node = shutil.which("node")
    if not node:
        pytest.skip("node не установлен — синтаксис JS не проверить в этой среде")

    source = _source()
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", source, flags=re.DOTALL)
    assert scripts, "не найдено ни одного <script> блока"
    combined = "\n".join(scripts)
    result = subprocess.run(
        [node, "--check", "/dev/stdin"],
        input=combined, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
