# -*- coding: utf-8 -*-
"""Интерфейс: панель "Требуют решения" (Этап 8) — outbox HELD + workflow HELD.

Как и tests/test_interface_day_dispatcher.py — источник проверяется
напрямую (без запуска браузера), плюс node --check на извлечённый JS."""

import re
import subprocess
import shutil
from pathlib import Path

import pytest

INDEX = Path(__file__).resolve().parents[1] / "interface" / "index.html"
SHELL_SCRIPT = INDEX.parent / "assets" / "productivity-shell.js"


def _source() -> str:
    return INDEX.read_text(encoding="utf-8")


def test_панель_решений_подключена_к_нужным_api():
    source = _source()
    shell = SHELL_SCRIPT.read_text(encoding="utf-8")
    assert 'data-panel="decisions"' in source
    assert "decisions(){" in source
    assert "const DecisionCenter" in source
    assert '"/api/outbox"' in source
    assert '"/api/workflow/status"' in source
    assert "outbox.resolve_held" in source
    assert 'new CustomEvent("jarvis:decisions-changed"' in source
    assert 'addEventListener("jarvis:decisions-changed"' in shell


def test_owner_shell_имеет_отдельный_доступный_счётчик_решений():
    source = _source()
    script = SHELL_SCRIPT.read_text(encoding="utf-8")
    match = re.search(r'<span[^>]*id="pf-decision-count"[^>]*>', source)
    assert match, "не нашли #pf-decision-count в разметке"
    tag = match.group(0)
    assert 'class="pf-nav-count"' in tag
    assert 'aria-label="Ожидающих решений: 0"' in tag
    assert 'decisionCount: document.getElementById("pf-decision-count")' in script
    assert "updateCounts(undefined, state.decisions.length)" in script


def test_owner_decision_rows_explain_reason_choices_and_consequence_without_raw_codes():
    script = SHELL_SCRIPT.read_text(encoding="utf-8")
    start = script.index("function collectDecisions")
    end = script.index("function renderList", start)
    decisions = script[start:end]

    assert "why:" in decisions
    assert "choices:" in decisions
    assert "consequence:" in decisions
    assert "isDangerousDecision(item)" in decisions
    assert "Последствие: " in script
    assert '["Доступные варианты", item.choices' in script
    assert '["Последствия", item.consequence' in script
    assert "last_error_summary" in script
    assert "last_error_code" not in script


def test_панель_решений_не_повторяет_отправку_автоматически():
    """Ручное подтверждение/отмена идут через ActionCenter.queue() (то есть
    требуют отдельного подтверждения человеком), а не напрямую дёргают
    какой-то auto-confirm/auto-retry эндпоинт."""
    source = _source()
    start = source.index("const DecisionCenter=")
    end = source.index("\n})();", start)
    block = source[start:end]
    assert "ActionCenter.queue(\"outbox.resolve_held\"" in block
    assert "auto" not in block.lower()


@pytest.mark.skipif(shutil.which("node") is None, reason="node недоступен в этом окружении")
def test_inline_javascript_синтаксически_корректен():
    source = _source()
    blocks = re.findall(r"<script(?:(?!src=)[^>]*)>(.*?)</script>", source, re.S)
    assert blocks, "не нашли inline <script> блоков"
    joined = "\n;\n".join(blocks)
    result = subprocess.run(
        ["node", "--check", "/dev/stdin"], input=joined,
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
