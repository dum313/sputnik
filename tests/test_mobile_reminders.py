from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

import pytest

import config
import db
import diary
import diary_pledges
import mobile_companion as mobile
import mobile_reminders as reminders
import repo_tasks
import utils


@pytest.fixture
def clock(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "tasks.db"))
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(tmp_path / "notes"))
    local = datetime(2026, 1, 15, 12, 0, tzinfo=timezone(timedelta(hours=7)))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: local)
    yield local
    db.reset_connection()


def action(item, operation="done", **fields):
    return {"id": item["id"], "version": item["version"], "action": operation,
            "request_id": str(uuid.uuid4()), **fields}


def test_pages_include_planned_pledges_once_use_profile_timezone(clock, monkeypatch):
    for due in ("2026-01-07", "2026-02-15", "", "2026-01-15-invalid"):
        repo_tasks.add_task("Вне диапазона", due)
    repo_tasks.add_task("Задача на день", "2026-01-16")
    diary.save_diary_note("Редактор: Я пришлю макет завтра.", when=clock)
    card, = diary_pledges.list_page()["items"]
    tracking = diary_pledges.change_tracking(card["note"], card["anchor"], "watch", card["revision"],
                                             due="2026-01-16 12:30")
    monkeypatch.setattr(reminders, "PAGE_SIZE", 1)
    cursor, items = 0, []
    while True:
        page = reminders.snapshot(cursor)
        items.extend(page["items"])
        cursor = page["next_after"]
        if not cursor:
            break
    assert [item["kind"] for item in items] == ["task", "pledge"]
    assert items[0]["due_at"] == int((clock + timedelta(hours=21)).timestamp())
    assert items[1]["id"] == f"task:{tracking['task_id']}"
    assert items[1]["due_at"] == int((clock + timedelta(days=1, minutes=30)).timestamp())
    assert len({item["id"] for item in items}) == len(items)


def test_actions_atomic_optimistic_idempotent_and_visible_on_mac(clock, monkeypatch):
    diary.save_diary_note("Редактор: Я пришлю макет завтра.", when=clock)
    card, = diary_pledges.list_page()["items"]
    diary_pledges.change_tracking(card["note"], card["anchor"], "watch", card["revision"], due="2026-01-15 12:30")
    item, = reminders.snapshot()["items"]
    until = int((clock + timedelta(hours=1)).timestamp())
    cmd = action(item, "snooze", snooze_until=until)
    with monkeypatch.context() as local:
        def failed_write(*args, **kwargs):
            raise RuntimeError("test interrupted before commit")
        local.setattr(repo_tasks, "record_activity", failed_write)
        with pytest.raises(RuntimeError):
            reminders.apply_action(cmd)
    assert reminders.snapshot()["items"] == [item]

    with ThreadPoolExecutor(max_workers=3) as pool:
        first, second, third = pool.map(reminders.apply_action, [cmd] * 3)
    assert first == second == third
    assert first["due_at"] == until and first["version"] != item["version"]
    assert diary_pledges.list_page()["items"][0]["check_due"] == "2026-01-15 13:00"
    with pytest.raises(mobile.MobileError) as stale:
        reminders.apply_action(action(item))
    assert stale.value.status == 409
    with pytest.raises(mobile.MobileError) as changed:
        reminders.apply_action({**cmd, "snooze_until": until + 3600})
    assert changed.value.status == 409

    fresh, = reminders.snapshot()["items"]
    assert fresh["version"] == first["version"]
    done = action(fresh)
    result = reminders.apply_action(done)
    assert result["ok"] and result["due_at"] is None
    assert reminders.apply_action(done) == result
    assert reminders.snapshot()["items"] == []
    assert diary_pledges.list_page()["items"][0]["status"] == "checked"
    history = repo_tasks.list_activity()
    assert [event["kind"] for event in history] == ["task_completed", "task_snoozed"]
    # После удаления квитанция о ранее совершённом действии всё ещё валидна.
    repo_tasks.remove_task(int(done["id"].split(":")[1]))
    assert reminders.apply_action(done) == result
    with pytest.raises(mobile.MobileError) as missing:
        reminders.apply_action(action(fresh))
    assert missing.value.status == 404


def test_stale_button_cannot_overwrite_mac_change(clock):
    planned = repo_tasks.add_task("Проверить образец", "2026-01-16 10:00")
    item, = reminders.snapshot()["items"]
    repo_tasks.set_due(planned["id"], "2026-01-19 12:00")
    with pytest.raises(mobile.MobileError) as stale:
        reminders.apply_action(action(item))
    assert stale.value.status == 409
    assert repo_tasks.get_task(planned["id"])["due"] == "2026-01-19 12:00"
