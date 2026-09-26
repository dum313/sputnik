# -*- coding: utf-8 -*-
"""personality.py — постоянный профиль характера, отдельный слой промпта
(АУДИТ-КОДА-2026-08-21.md, Personality/Этап 5).

Здесь НЕ проверяется, «получился ли ответ модели похож на характер» — это
не тестируется программно и не нужно: тесты проверяют архитектурные
гарантии — хранение/валидацию, порядок слоёв, границу возможностей модели
(нет инструмента для смены профиля) и то, что клиентский режим реально
подавляет иронию/юмор в собранном тексте, а не только называет это в docstring.
"""

import pytest

import app as app_module
import db
import models
import personality


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


# ---------- хранение: get/set/reset ----------

def test_первое_обращение_создаёт_дефолтный_профиль():
    profile = personality.get_profile()
    assert profile.mode == personality.DEFAULT_MODE
    for trait in personality.TRAIT_NAMES:
        assert getattr(profile, trait) == personality.DEFAULTS[trait]


def test_повторное_чтение_не_плодит_строки():
    personality.get_profile()
    personality.get_profile()
    count = db.get_connection().execute(
        "SELECT COUNT(*) FROM personality_profile"
    ).fetchone()[0]
    assert count == 1


def test_частичное_обновление_меняет_только_переданные_поля():
    before = personality.get_profile()
    updated = personality.set_profile(humor=0.9)
    assert updated.humor == 0.9
    assert updated.irony == before.irony
    assert updated.ambition == before.ambition


def test_обновление_режима_нормализует_регистр():
    updated = personality.set_profile(mode="planning")
    assert updated.mode == "PLANNING"


@pytest.mark.parametrize("bad", [-0.1, 1.1, 2, -5, float("nan")])
def test_значение_вне_0_1_отклоняется(bad):
    with pytest.raises(personality.PersonalityError):
        personality.set_profile(humor=bad)


def test_нечисловое_значение_отклоняется():
    with pytest.raises(personality.PersonalityError):
        personality.set_profile(humor="очень весело")


def test_неизвестный_режим_отклоняется():
    with pytest.raises(personality.PersonalityError):
        personality.set_profile(mode="ЮМОРИСТ")


def test_неизвестное_поле_отклоняется():
    with pytest.raises(personality.PersonalityError):
        personality.set_profile(харизма=0.9)


def test_невалидное_значение_не_меняет_сохранённый_профиль():
    """Наполовину применённое некорректное обновление хуже отказа целиком."""
    personality.set_profile(humor=0.7)
    with pytest.raises(personality.PersonalityError):
        personality.set_profile(humor=0.7, irony=5.0)
    assert personality.get_profile().humor == 0.7


def test_reset_возвращает_дефолты_после_изменений():
    personality.set_profile(humor=0.9, irony=0.9, mode="ENGINEERING")
    restored = personality.reset_profile()
    assert restored.mode == personality.DEFAULT_MODE
    for trait in personality.TRAIT_NAMES:
        assert getattr(restored, trait) == personality.DEFAULTS[trait]


# ---------- сборка текста характера ----------

def test_build_fragment_не_трогает_профиль_в_бд():
    before = personality.get_profile()
    personality.build_fragment(mode="STRATEGY")
    after = personality.get_profile()
    assert before == after


def test_sales_client_гасит_юмор_и_иронию_независимо_от_профиля():
    """Ключевая гарантия: даже с юмором/иронией на максимум в личном
    профиле, клиентский текст их не получает — это подавление в самом
    собранном тексте, а не пожелание в комментарии."""
    personality.set_profile(humor=1.0, irony=1.0)
    fragment = personality.build_fragment(mode="SALES_CLIENT")
    # Прямая проверка: ни одна из юмор/иронийных фраз-подсказок не попала в текст.
    humor_phrases = personality._TRAIT_PHRASES["humor"]
    irony_phrases = personality._TRAIT_PHRASES["irony"]
    for phrase in humor_phrases + irony_phrases:
        assert phrase not in fragment


def test_personal_режим_не_гасит_черты():
    personality.set_profile(humor=1.0)
    fragment = personality.build_fragment(mode="PERSONAL")
    _, _, high_humor_phrase = personality._TRAIT_PHRASES["humor"]
    assert high_humor_phrase in fragment


@pytest.mark.parametrize("mode", personality.MODES)
def test_каждый_режим_собирает_текст_без_ошибок(mode):
    fragment = personality.build_fragment(mode=mode)
    assert fragment
    assert "ХАРАКТЕР" in fragment


def test_фрагмент_явно_не_отменяет_честность_и_безопасность():
    """Текстовая, но обязательная гарантия: формулировка сама заявляет
    свой приоритет ниже security/policy — проверяем, что фраза реально
    в тексте, а не просто в комментарии модуля."""
    fragment = personality.build_fragment(mode="PERSONAL")
    assert "не отменяет" in fragment or "не смягчает" in fragment


# ---------- порядок слоёв: apply_layer ----------

def test_apply_layer_без_mode_не_меняет_роль():
    role = "БАЗОВАЯ РОЛЬ С HONESTY_RULES"
    assert personality.apply_layer(role, mode=None) == role


def test_apply_layer_дописывает_характер_в_конец():
    role = "БАЗОВАЯ РОЛЬ С HONESTY_RULES"
    result = personality.apply_layer(role, mode="PERSONAL")
    assert result.startswith(role)
    assert "ХАРАКТЕР" in result
    # Характер физически ПОСЛЕ роли — приоритет по порядку в промпте.
    assert result.index(role) < result.index("ХАРАКТЕР")


def test_query_agent_добавляет_характер_только_если_mode_передан(monkeypatch):
    captured = {}

    def fake_query_local(model, role, task, web_search=False):
        captured["role"] = role
        return "ответ"

    monkeypatch.setattr(models, "_query_local", fake_query_local)

    models.query_agent(provider="local", model="x", role="БАЗА", task="задача")
    assert "ХАРАКТЕР" not in captured["role"]

    models.query_agent(provider="local", model="x", role="БАЗА", task="задача", mode="PERSONAL")
    assert "ХАРАКТЕР" in captured["role"]


# ---------- модель не может сама сменить профиль ----------

def test_нет_инструмента_для_смены_характера():
    """Единственный путь изменить профиль — HTTP API, не агентный инструмент."""
    import web_tools
    for name in web_tools._TOOL_FUNCTIONS:
        assert "personality" not in name.lower(), (
            f"инструмент {name!r} не должен давать модели менять характер"
        )
    for definition in web_tools.TOOL_DEFINITIONS:
        function_name = definition.get("function", {}).get("name", "")
        assert "personality" not in function_name.lower()


# ---------- HTTP API ----------

class TestPersonalityApi:
    def test_get_возвращает_дефолтный_профиль(self):
        response = app_module.app.test_client().get("/api/personality")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["ok"] is True
        assert payload["profile"]["mode"] == personality.DEFAULT_MODE

    def test_put_обновляет_и_возвращает_профиль(self):
        client = app_module.app.test_client()
        response = client.put("/api/personality", json={"humor": 0.8, "mode": "FINANCE"})
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["profile"]["humor"] == 0.8
        assert payload["profile"]["mode"] == "FINANCE"

        again = client.get("/api/personality").get_json()
        assert again["profile"]["humor"] == 0.8

    def test_put_с_невалидным_значением_возвращает_400(self):
        response = app_module.app.test_client().put(
            "/api/personality", json={"humor": 5.0}
        )
        assert response.status_code == 400
        assert "error" in response.get_json()

    def test_reset_возвращает_дефолты(self):
        client = app_module.app.test_client()
        client.put("/api/personality", json={"humor": 0.9})
        response = client.post("/api/personality/reset")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["profile"]["humor"] == personality.DEFAULTS["humor"]

        again = client.get("/api/personality").get_json()
        assert again["profile"]["humor"] == personality.DEFAULTS["humor"]
