# -*- coding: utf-8 -*-
"""Панель self-code не вставляет журнал и задачи как сырой HTML."""

from pathlib import Path


HTML = (Path(__file__).resolve().parents[1] / "interface" / "index.html").read_text(
    encoding="utf-8"
)


def test_self_code_problem_text_is_escaped():
    assert "${esc(p.описание)}" in HTML
    assert "${p.описание}" not in HTML


def test_self_code_proposal_fields_and_ids_are_escaped():
    for field in ("файл", "статус", "задача", "когда", "id"):
        assert f"${{esc(p.{field}" in HTML
    assert 'value="${esc(f)}"' in HTML
