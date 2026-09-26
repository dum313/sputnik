# -*- coding: utf-8 -*-
"""Контроль актуальности базы застройщиков и акций."""

import json
from datetime import date

import import_developers


def test_source_date_is_read_from_filename():
    assert (
        import_developers._source_date_from_name("07.07.2026 Застройщики.xlsx")
        == "2026-07-07"
    )


def test_old_source_gets_strict_warning(monkeypatch):
    monkeypatch.setattr(import_developers.config, "DEVELOPERS_MAX_AGE_DAYS", 7)
    notice = import_developers.freshness_notice(
        {"источник": "07.07.2026 Застройщики.xlsx"},
        today=date(2026, 7, 26),
    )
    assert "ТРЕБУЕТ ПРОВЕРКИ" in notice
    assert "Не отправляй клиенту" in notice


def test_expired_promo_is_separated_from_active(tmp_path, monkeypatch):
    path = tmp_path / "застройщики.json"
    path.write_text(json.dumps({
        "обновлено": date.today().isoformat(),
        "дата_источника": date.today().isoformat(),
        "источник": "свежая база.xlsx",
        "novostroyki": [],
        "izhs": [],
        "акции": [{
            "жк": "Тестовый",
            "механика": "Скидка",
            "действует_до": "2020-01-01",
        }],
        "ипотека": [],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(import_developers, "DEVELOPERS_FILE", str(path))

    result = import_developers.developers_info("Тестовый")
    assert "Истёкшие акции" in result
    assert "НЕ ПРЕДЛАГАТЬ" in result
