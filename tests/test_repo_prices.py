# -*- coding: utf-8 -*-
"""repo_prices.py — LKG-цена, разделённая по room_type (Этап 1/2, BIZ-01/02)."""

import pytest

import db
import repo_prices as prices


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


# ---------- canonical_project_id ----------

@pytest.mark.parametrize("raw,expected", [
    ("ЖК Портовый", "портовый"),
    ("Портовый", "портовый"),
    ("жк портовый", "портовый"),
    ("Портовый (через домклик)", "портовый"),
    ("ЖК  Сибирский   Двор", "сибирский двор"),
])
def test_canonical_project_id_normalizes_consistently(raw, expected):
    assert prices.canonical_project_id(raw) == expected


def test_canonical_project_id_matches_with_and_without_жк_prefix():
    assert prices.canonical_project_id("ЖК Сказочный") == prices.canonical_project_id("Сказочный")


# ---------- last-known-good: успех/неудача ----------

def test_record_price_success_stores_amount_and_marks_ok():
    prices.record_price_success("портовый", "СтройГрад", "two_room", 6_100_000, "сайт застройщика")
    obs = prices.get_price("портовый", "two_room")
    assert obs["amount"] == 6_100_000.0
    assert obs["refresh_status"] == "ok"
    assert obs["observed_at"] is not None


def test_record_price_failure_does_not_touch_last_known_good():
    """АУДИТ-КОДА-2026-08-21.md, BIZ-01: временный сбой не должен уничтожать
    последнюю успешно подтверждённую цену."""
    prices.record_price_success("портовый", "СтройГрад", "two_room", 6_100_000, "сайт")
    first_observed_at = prices.get_price("портовый", "two_room")["observed_at"]

    prices.record_price_failure("портовый", "СтройГрад", "two_room", "unavailable", "timeout")

    obs = prices.get_price("портовый", "two_room")
    assert obs["amount"] == 6_100_000.0, "LKG-цена не должна исчезать из-за временного сбоя"
    assert obs["observed_at"] == first_observed_at, "LKG-дата наблюдения не должна двигаться при неудаче"
    assert obs["refresh_status"] == "unavailable"
    assert obs["error_code"] == "timeout"


def test_record_price_failure_before_any_success_leaves_amount_null():
    prices.record_price_failure("новый-жк", "Застройщик", "any", "parse_error", "нет чисел на странице")
    obs = prices.get_price("новый-жк", "any")
    assert obs["amount"] is None
    assert obs["refresh_status"] == "parse_error"


def test_record_price_success_after_failure_recovers():
    prices.record_price_failure("портовый", "СтройГрад", "studio", "unavailable")
    prices.record_price_success("портовый", "СтройГрад", "studio", 3_200_000, "сайт")
    obs = prices.get_price("портовый", "studio")
    assert obs["amount"] == 3_200_000.0
    assert obs["refresh_status"] == "ok"


@pytest.mark.parametrize("bad_amount", [0, -100, float("nan"), float("inf")])
def test_record_price_success_rejects_invalid_amounts(bad_amount):
    with pytest.raises(ValueError):
        prices.record_price_success("портовый", "", "studio", bad_amount, "сайт")


def test_unknown_room_type_rejected():
    with pytest.raises(ValueError):
        prices.record_price_success("портовый", "", "четырёхкомнатная-пентхаус", 1, "сайт")


# ---------- project_attempt_failed: вся страница не открылась ----------

def test_project_attempt_failed_marks_all_known_room_types_without_touching_amounts():
    prices.record_price_success("портовый", "СтройГрад", "studio", 3_200_000, "сайт")
    prices.record_price_success("портовый", "СтройГрад", "two_room", 6_100_000, "сайт")

    prices.record_project_attempt_failed("портовый", "СтройГрад", "unavailable", "сайт не открылся")

    studio = prices.get_price("портовый", "studio")
    two_room = prices.get_price("портовый", "two_room")
    assert studio["amount"] == 3_200_000.0 and studio["refresh_status"] == "unavailable"
    assert two_room["amount"] == 6_100_000.0 and two_room["refresh_status"] == "unavailable"


def test_project_attempt_failed_on_brand_new_project_creates_any_placeholder():
    prices.record_project_attempt_failed("совсем-новый", "Застройщик", "unavailable", "нет сайта")
    obs = prices.get_price("совсем-новый", "any")
    assert obs is not None
    assert obs["amount"] is None
    assert obs["refresh_status"] == "unavailable"


# ---------- чтение по проекту ----------

def test_get_prices_for_project_returns_all_room_types():
    prices.record_price_success("портовый", "СтройГрад", "studio", 3_200_000, "сайт")
    prices.record_price_success("портовый", "СтройГрад", "two_room", 6_100_000, "сайт")
    prices.record_price_success("портовый", "СтройГрад", "per_meter", 112_000, "сайт")

    by_room = prices.get_prices_for_project("портовый")
    assert set(by_room) == {"studio", "two_room", "per_meter"}
    assert by_room["two_room"]["amount"] == 6_100_000.0


def test_no_cross_room_fallback_missing_room_type_returns_none():
    """Прямая проверка BIZ-02: нет цены на конкретную комнатность — None,
    а не соседняя студия/другая категория."""
    prices.record_price_success("портовый", "СтройГрад", "studio", 3_200_000, "сайт")
    assert prices.get_price("портовый", "two_room") is None


def test_all_projects_summary_groups_by_project_and_room_type():
    prices.record_price_success("портовый", "", "studio", 3_200_000, "сайт")
    prices.record_price_success("сказочный", "", "two_room", 7_000_000, "сайт")

    summary = prices.all_projects_summary()
    assert set(summary) == {"портовый", "сказочный"}
    assert summary["портовый"]["studio"]["amount"] == 3_200_000.0
    assert summary["сказочный"]["two_room"]["amount"] == 7_000_000.0


# ---------- staleness ----------

def test_is_stale_true_when_never_observed():
    assert prices.is_stale(None, max_age_days=7) is True


def test_is_stale_true_when_only_failed_attempts_recorded():
    prices.record_price_failure("портовый", "", "studio", "unavailable")
    obs = prices.get_price("портовый", "studio")
    assert prices.is_stale(obs, max_age_days=7) is True


def test_is_stale_false_for_recent_success():
    prices.record_price_success("портовый", "", "studio", 3_200_000, "сайт")
    obs = prices.get_price("портовый", "studio")
    assert prices.is_stale(obs, max_age_days=7) is False


def test_is_stale_true_for_old_observed_at():
    from datetime import datetime, timedelta
    old = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    prices.record_price_success("портовый", "", "studio", 3_200_000, "сайт", at=old)
    obs = prices.get_price("портовый", "studio")
    assert prices.is_stale(obs, max_age_days=7) is True


def test_room_type_from_room_count_matches_legacy_числа():
    assert prices.room_type_from_room_count(0) == "studio"
    assert prices.room_type_from_room_count(2) == "two_room"
    assert prices.room_type_from_room_count(99) is None


@pytest.mark.parametrize("room_type", prices.ROOM_TYPES)
def test_all_canonical_room_types_round_trip(room_type):
    """Схема (db.py, миграция 5) и repo_prices.ROOM_TYPES не должны
    расходиться — включая euro_two/euro_three, которые парсер цен пока не
    заполняет сам, но которые уже должны корректно храниться и читаться."""
    prices.record_price_success("портовый", "СтройГрад", room_type, 5_000_000, "сайт")
    obs = prices.get_price("портовый", room_type)
    assert obs["amount"] == 5_000_000.0
    assert obs["room_type"] == room_type


def test_euro_room_types_do_not_collide_with_legacy_two_three_room():
    """euro_two/euro_three — отдельные строки, а не синонимы two_room/three_room."""
    prices.record_price_success("портовый", "", "two_room", 6_100_000, "сайт")
    prices.record_price_success("портовый", "", "euro_two", 5_400_000, "сайт")
    assert prices.get_price("портовый", "two_room")["amount"] == 6_100_000.0
    assert prices.get_price("портовый", "euro_two")["amount"] == 5_400_000.0
