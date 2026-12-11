"""Транзакции карточек договорённостей и обычная очередь напоминаний."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

import pytest

import app
import config
import day_dispatcher
import db
import diary
import diary_pledges
import repo_tasks
import utils


@pytest.fixture
def cards(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "local.db"))
    monkeypatch.setattr(config, "DIARY_NOTES_DIR", str(tmp_path / "notes"))
    monkeypatch.setattr(day_dispatcher, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(day_dispatcher, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: datetime(2030, 1, 2, 8, 0))
    diary.save_diary_note("Я проверю образец в пятницу, а мастер пришлёт чертёж завтра.",
                         when=datetime(2030, 1, 2, 7, 15))
    try:
        yield {card["group"]: card for card in diary_pledges.list_page()["items"]}
    finally:
        db.reset_connection()


def change(card, action, revision=0, due=None):
    return app.app.test_client().post("/api/diary/pledge-action", json={
        "note": card["note"], "anchor": card["anchor"], "action": action,
        "revision": revision, "due": due,
    })


def test_atomic_plan_retry_across_connections_and_normal_completion(cards):
    mine = cards["mine"]
    gate = Barrier(2)
    def plan():
        try:
            gate.wait(timeout=5)
            return change(mine, "plan").json
        finally:
            db.reset_connection()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: plan(), range(2)))
    assert a == b and a["status"] == "planned"
    tasks = repo_tasks.list_tasks()
    assert len(tasks) == 1 and tasks[0]["text"] == mine["quote"]
    assert tasks[0]["due"] == "2030-01-04"
    day_dispatcher.complete(a["task_id"])
    db.reset_connection()
    updated = next(c for c in diary_pledges.list_page()["items"] if c["group"] == "mine")
    assert updated["closed"] and updated["status"] == "done"
    assert change(mine, "plan").json["status"] == "done"
    assert change(mine, "reopen", updated["revision"]).json["closed"] is False
    assert change(mine, "plan").status_code == 409
    assert repo_tasks.list_tasks() == []


def test_wait_check_fires_and_received_stops_further_notifications(cards):
    card = cards["waiting"]
    watch = change(card, "watch", due="2030-01-03T10:00").json
    assert change(card, "watch", due="2030-01-03T10:00").json == watch
    moved = change(card, "watch", watch["revision"], due="2030-01-03T11:00").json
    assert moved["task_id"] == watch["task_id"]
    assert change(card, "watch", due="2030-01-03T10:00").status_code == 409
    assert repo_tasks.get_task(moved["task_id"])["due"] == "2030-01-03 11:00"
    notice = day_dispatcher.poll(now=datetime(2030, 1, 3, 10, 45))["notifications"]
    assert len(notice) == 1 and notice[0]["task_id"] == moved["task_id"]
    received = change(card, "receive", moved["revision"]).json
    assert change(card, "receive", moved["revision"]).json == received
    assert received["closed"] and received["status"] == "received" and received["check_due"] is None
    assert day_dispatcher.poll(now=datetime(2030, 1, 3, 11, 0))["notifications"] == []
    assert change(card, "watch", moved["revision"], due="2030-01-04T09:00").status_code == 409
    assert len(repo_tasks.list_tasks(include_done=True)) == 1


def test_check_can_be_completed_separately_from_receipt(cards):
    card = cards["waiting"]
    first = change(card, "watch", due="2030-01-03T09:00").json
    repo_tasks.complete_task(first["task_id"])
    recorded = next(c for c in diary_pledges.list_page()["items"] if c["group"] == "waiting")
    assert recorded["status"] == "checked" and not recorded["closed"]
    next_check = change(card, "watch", first["revision"], due="2030-01-04T09:00").json
    assert len(repo_tasks.list_tasks()) == 1
    assert next_check["task_id"] != first["task_id"]
    repo_tasks.remove_task(next_check["task_id"])
    assert change(card, "receive", next_check["revision"]).json["closed"]


def test_invalid_or_stale_cards_do_not_write_tasks(cards):
    card = cards["waiting"]
    assert change(card, "watch", due="2030-01-02T07:00").status_code == 400
    assert change(card, "watch", due="2030-02-31T09:00").status_code == 400
    assert change(card, "plan").status_code == 400
    assert change(cards["mine"], "receive").status_code == 400
    assert change(dict(card, anchor="0"*64), "receive").status_code == 404
    assert change(card, "receive").json["status"] == "received"
    assert repo_tasks.list_tasks(include_done=True) == []


def test_shifted_unchanged_quote_keeps_tracking_and_old_link_expires(cards):
    from pathlib import Path

    mine = cards["mine"]
    planned = change(mine, "plan").json
    note = Path(config.DIARY_NOTES_DIR) / mine["note"]
    note.write_text("\n" + note.read_text())
    assert change(mine, "plan").status_code == 404
    moved = next(c for c in diary_pledges.list_page()["items"] if c["group"] == "mine")
    assert moved["anchor"] != mine["anchor"]
    assert moved["task_id"] == planned["task_id"] and moved["status"] == "planned"
    assert len(repo_tasks.list_tasks()) == 1


def test_manual_link_keeps_existing_task_and_source_independent(cards):
    mine = cards["mine"]
    active = repo_tasks.add_task("Проверить образец")
    another = repo_tasks.add_task("Проверить образец")
    client = app.app.test_client()
    payload = dict(note=mine["note"], anchor=mine["anchor"], revision=0,
                   action="link", task_id=another["id"])
    linked = client.post("/api/diary/pledge-action", json=payload)
    assert linked.json["task_id"] == another["id"]
    assert client.post("/api/diary/pledge-action", json=payload).json == linked.json
    assert change(mine, "plan").json["task_id"] == another["id"]
    repo_tasks.complete_task(active["id"])
    assert change(mine, "plan").json["closed"] is False

def test_upgrade_keeps_existing_tasks(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "upgrade.db"))
    with monkeypatch.context() as previous:
        previous.setattr(db, "MIGRATIONS", [(n, sql) for n, sql in db.MIGRATIONS if n <= 14])
        original = repo_tasks.add_task("Старая задача")
        db.reset_connection()
    conn = db.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM pledge_tracking").fetchone()[0] == 0
    assert repo_tasks.get_task(original["id"]) == original
    db.reset_connection()
