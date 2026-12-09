# -*- coding: utf-8 -*-
"""repo_clients.py — SQLite source of truth для клиентов (Этап 2)."""

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

import db
import repo_clients as clients


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_add_and_list_client():
    created = clients.add_client(name="Иван", phone="+7 391 200-11-11", wants="2-комн")
    assert created["id"] > 0
    assert created["name"] == "Иван"
    assert clients.list_clients() == [created]


def test_одновременный_импорт_номера_создаёт_одну_карточку():
    db.get_connection()  # схема создана до конкурентного импорта
    for iteration in range(4):
        start = threading.Barrier(8)
        phone = f"+7 900 000 00 {iteration:02d}"
        def import_one(index):
            try:
                start.wait(timeout=10)
                return clients.upsert_by_phone(phone, name="Обезличенный клиент", note=f"Импорт {index}")
            finally:
                db.reset_connection()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(import_one, range(8)))
        assert len({item["id"] for item in results}) == 1
    assert len(clients.list_clients()) == 4


def test_phone_normalization_handles_8_prefix():
    clients.add_client(name="Пётр", phone="89000000000")
    conn = db.get_connection()
    row = conn.execute("SELECT phone_norm FROM clients").fetchone()
    assert row[0] == "79000000000"


def test_update_client_changes_only_given_fields():
    created = clients.add_client(name="Ольга", phone="+79990000000", note="старая")
    updated = clients.update_client(created["id"], stage="Показ", note="новая")
    assert updated["stage"] == "Показ"
    assert updated["note"] == "новая"
    assert updated["name"] == "Ольга"  # не тронуто


def test_update_client_refreshes_phone_norm():
    created = clients.add_client(name="Ольга", phone="+79990000000")
    clients.update_client(created["id"], phone="89998887766")
    conn = db.get_connection()
    row = conn.execute("SELECT phone_norm FROM clients WHERE id=?", (created["id"],)).fetchone()
    assert row[0] == "79998887766"


def test_update_unknown_client_returns_none():
    assert clients.update_client(999999, note="x") is None


def test_delete_client_is_soft_and_hides_from_list():
    created = clients.add_client(name="Удаляемый", phone="+79991112233")
    assert clients.delete_client(created["id"]) is True
    assert clients.list_clients() == []
    # но запись физически осталась в базе — soft delete
    conn = db.get_connection()
    row = conn.execute("SELECT deleted_at FROM clients WHERE id=?", (created["id"],)).fetchone()
    assert row[0] is not None


def test_delete_unknown_client_returns_false():
    assert clients.delete_client(999999) is False


def test_get_client_returns_none_after_delete():
    created = clients.add_client(name="X", phone="+7")
    clients.delete_client(created["id"])
    assert clients.get_client(created["id"]) is None


def test_import_from_json_merges_by_phone_and_skips_duplicates():
    old_data = [
        {"id": 1, "name": "Уже был", "phone": "+79990001122", "stage": "Новый"},
        {"id": 2, "name": "Другой", "phone": "+79990003344", "stage": "Показ"},
    ]
    imported = clients.import_from_json(old_data)
    assert imported == 2
    assert len(clients.list_clients()) == 2

    # повторный импорт того же списка не создаёт дублей по телефону
    imported_again = clients.import_from_json(old_data)
    assert imported_again == 0
    assert len(clients.list_clients()) == 2


def test_import_from_json_дедуплицирует_запись_без_телефона_по_note_токену():
    """Баг: раньше при пустом phone_norm проверка дублей пропускалась
    целиком, и повторный запуск дублировал такие записи (klienty.json,
    записи "Не уточнено"/"Не указан" реально этому подвержены)."""
    item = {
        "name": "Без телефона",
        "phone": "Не уточнено",
        "note": "#68645769 · какой-то текст",
        "stage": "Новый",
    }
    imported = clients.import_from_json([item])
    assert imported == 1
    assert len(clients.list_clients()) == 1

    imported_again = clients.import_from_json([item])
    assert imported_again == 0
    assert len(clients.list_clients()) == 1


def test_import_from_json_разные_note_токены_без_телефона_не_сливаются():
    a = {"name": "А", "phone": "Не уточнено", "note": "#68645769 · текст A"}
    b = {"name": "Б", "phone": "Не указан", "note": "#NAME-VERONIKA-20260727 · текст Б"}
    imported = clients.import_from_json([a, b])
    assert imported == 2
    assert len(clients.list_clients()) == 2

    # повторный прогон обоих не создаёт дублей и не сливает их друг с другом
    imported_again = clients.import_from_json([a, b])
    assert imported_again == 0
    assert len(clients.list_clients()) == 2


def test_import_from_json_с_телефоном_дедуплицирует_как_раньше_несмотря_на_fallback_код():
    item = {"name": "С телефоном", "phone": "+79990001122", "note": "#12345 · текст"}
    imported = clients.import_from_json([item])
    assert imported == 1
    imported_again = clients.import_from_json([item])
    assert imported_again == 0
    assert len(clients.list_clients()) == 1


def test_import_from_json_без_токена_в_note_не_сливается_с_другой_такой_же_записью():
    """Без телефона и без стабильного #-токена сопоставлять не с чем —
    функция не должна угадывать по имени/тексту note (могут совпасть у
    разных людей), поэтому такие записи просто вставляются каждый раз."""
    no_token_a = {"name": "Без токена", "phone": "", "note": "просто текст без id"}
    no_token_b = {"name": "Без токена", "phone": "", "note": "просто текст без id"}
    imported = clients.import_from_json([no_token_a, no_token_b])
    assert imported == 2
    assert len(clients.list_clients()) == 2


def test_note_fallback_key_извлекает_ведущий_токен_или_пустую_строку():
    assert clients._note_fallback_key("#68645769 · текст") == "#68645769"
    assert clients._note_fallback_key("  #abc-DEF · текст") == "#abc-DEF"
    assert clients._note_fallback_key("без решётки в начале") == ""
    assert clients._note_fallback_key("") == ""
    assert clients._note_fallback_key(None) == ""


def test_upsert_by_phone_creates_new_when_no_match():
    created = clients.upsert_by_phone("+79990001122", name="Новый", stage="Новый")
    assert created["name"] == "Новый"
    assert len(clients.list_clients()) == 1


def test_upsert_by_phone_merges_into_existing_by_normalized_phone():
    first = clients.add_client(name="Старое имя", phone="+7 999 000-11-22", note="старая")
    updated = clients.upsert_by_phone("89990001122", name="Новое имя", note="новая")
    assert updated["id"] == first["id"]
    assert updated["name"] == "Новое имя"
    assert updated["note"] == "новая"
    assert len(clients.list_clients()) == 1


def test_find_by_phone_returns_none_when_missing():
    assert clients.find_by_phone("+79990000000") is None


def test_update_client_with_matching_expected_version_succeeds():
    created = clients.add_client(name="X", phone="+7")
    version = clients.get_client_version(created["id"])
    updated = clients.update_client(created["id"], expected_version=version, stage="Показ")
    assert updated["stage"] == "Показ"


def test_update_client_with_stale_expected_version_raises_conflict_not_silent_overwrite():
    """Проверка Этап 0.4: конфликт не должен превращаться в молчаливую
    потерю данных — второй писатель обязан узнать, что версия устарела."""
    created = clients.add_client(name="X", phone="+7", stage="Новый")
    stale_version = clients.get_client_version(created["id"])

    # Кто-то другой уже изменил запись между чтением и записью.
    clients.update_client(created["id"], stage="Показ")

    with pytest.raises(clients.ConflictError):
        clients.update_client(created["id"], expected_version=stale_version, note="потерянное изменение")

    # Изменение первого писателя осталось нетронутым — не перезаписано молча.
    assert clients.get_client(created["id"])["stage"] == "Показ"
    assert clients.get_client(created["id"])["note"] == ""


def test_update_client_without_expected_version_keeps_last_write_wins():
    """Без expected_version поведение не изменилось — обратная совместимость
    со всеми существующими вызывающими, которые про версии не знают."""
    created = clients.add_client(name="X", phone="+7")
    clients.update_client(created["id"], note="первое")
    clients.update_client(created["id"], note="второе")
    assert clients.get_client(created["id"])["note"] == "второе"


def test_ids_are_stable_and_increasing():
    first = clients.add_client(name="A", phone="+7")
    second = clients.add_client(name="B", phone="+7")
    assert second["id"] > first["id"]
