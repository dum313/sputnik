from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

import pytest
from flask import Flask

import day_dispatcher
import day_offline
import db
from mobile_companion import MobileError
import mobile_reminders
import recurrence
import repo_tasks
import utils


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.reset_connection()
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "calendar.sqlite"))
    now = datetime(2028, 2, 7, 10, 30, tzinfo=timezone(timedelta(hours=7)))
    monkeypatch.setattr(utils, "krasnoyarsk_now", lambda: now)
    app = Flask(__name__)
    app.register_blueprint(recurrence.blueprint)
    yield app.test_client()
    db.reset_connection()


def definition(**changes):
    return dict({"title": "Осмотреть образец", "rule": "weekly", "due": "2028-01-31 09:35",
                 "steps": ["Осмотр", "Сверка"], "request_id": str(uuid.uuid4())}, **changes)


def command(current, action, **changes):
    return dict(id=current["id"], version=current["version"], action=action, request_id=str(uuid.uuid4()), **changes)


def detail(client, identity):
    response = client.get("/api/repeats/" + identity)
    assert response.status_code == 200
    return response.json


def test_delayed_delivery_retains_real_completion_date_and_merges_steps(client):
    body = definition(rule="months_after")
    series = client.post("/api/repeats", json=body).json
    assert client.post("/api/repeats", json=body).json == series
    assert client.post("/api/repeats", json=dict(body, title="Другая серия")).status_code == 409
    current = series["current"]
    phone_task, = day_offline.snapshot()["tasks"]
    assert phone_task["repeat"] == dict(series=series["id"], steps=body["steps"], checked=[])
    first = command(current, "repeat_checks", before=[], checked=[0])
    second = command(current, "repeat_checks", before=[], checked=[1])
    with ThreadPoolExecutor(3) as pool:
        assert all(v["ok"] for v in pool.map(day_offline.action, (first, second, first)))
    assert detail(client, series["id"])["current"]["checked"] == [0, 1]
    completion = command(current, "done", captured_at="2028-01-31T16:45:00+07:00")
    with ThreadPoolExecutor(3) as pool:
        receipts = list(pool.map(day_offline.action, (completion,) * 3))
    assert receipts[0] == receipts[1] == receipts[2]
    updated = detail(client, series["id"])
    assert updated["current"]["due"] == "2028-02-29 09:35"
    assert updated["current"]["checked"] == []
    past, = updated["history"]
    assert (past["state"], past["checked"], past["finished_at"]) == ("done", [0, 1], completion["captured_at"])
    assert client.get("/api/repeats/task/" + current["id"][5:]).json["series"] == series["id"]
    assert not repo_tasks.complete_task(int(current["id"][5:]))
    assert len(repo_tasks.list_tasks()) == 1


@pytest.mark.parametrize("rule,due,at,expected", [
    ("weekdays", "2028-02-04", "2028-02-04", "2028-02-07"),
    ("weekdays", "2028-02-04", "2028-02-06", "2028-02-07"),
    ("weekly", "2028-01-31", "2028-02-02", "2028-02-07"),
    ("weekly", "2028-01-31", "2028-01-28", "2028-02-07"),
    ("months_after", "2027-01-30", "2027-01-31", "2027-02-28"),
    ("months_after", "2027-12-31", "2027-12-31", "2028-01-31"),
])
def test_common_close_calendar_and_racing_clients(client, rule, due, at, expected):
    series = client.post("/api/repeats", json=definition(rule=rule, due=due)).json
    task_id = int(series["current"]["id"][5:])
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: repo_tasks.complete_task(task_id, activity_at=at), range(4)))
    assert results.count(True) == 1
    updated = detail(client, series["id"])
    assert updated["current"]["due"] == expected and len(updated["history"]) == 1


def test_bulk_complete_handles_each_existing_occurrence_once(client):
    body = definition(rule="weekdays", due="2028-02-04")
    series = client.post("/api/repeats", json=body).json
    task_id = int(series["current"]["id"][5:])
    assert day_dispatcher.complete_overdue(now=utils.krasnoyarsk_now())["completed"] == [task_id]
    assert not day_dispatcher.complete_overdue(now=utils.krasnoyarsk_now())["completed"]
    assert detail(client, series["id"])["current"]["due"] == "2028-02-08"


def test_edit_convert_skip_stop_and_delete(client):
    task_id = repo_tasks.add_task("Осмотреть образец")["id"]
    original = client.get(f"/api/repeats/task/{task_id}").json["task"]
    body = definition(task_id=task_id, version=original["version"])
    repo_tasks.set_due(task_id, "2028-02-08")
    assert client.post("/api/repeats", json=body).status_code == 409
    body["version"] = client.get(f"/api/repeats/task/{task_id}").json["task"]["version"]
    series = client.post("/api/repeats", json=body).json
    path = "/api/repeats/" + series["id"]
    first = series["current"]
    assert first["id"] == f"task:{task_id}"
    assert client.post("/api/repeats", json=dict(body, request_id=str(uuid.uuid4()))).status_code == 409
    assert day_offline.action(command(first, "repeat_checks", before=[], checked=[0]))["ok"]
    payload = dict(body, steps=["Сверка", "Осмотр"], version=first["version"], revision=series["revision"])
    edited = client.post(path, json=payload).json
    assert edited["current"]["checked"] == [1]
    assert client.post(path, json=payload).status_code == 409
    with pytest.raises(MobileError) as stale:
        day_offline.action(command(first, "done"))
    assert stale.value.status == 409
    # Разовый перенос на вторник сохраняет привязку будущих выполнений к понедельнику.
    repo_tasks.set_due(task_id, "2028-02-08 08:15")
    current = detail(client, series["id"])["current"]
    skip = command(current, "repeat_skip")
    with ThreadPoolExecutor(2) as pool:
        assert all(r["ok"] for r in pool.map(day_offline.action, [skip, skip]))
    updated = detail(client, series["id"])
    assert updated["current"]["due"] == "2028-02-14 09:35"
    assert updated["history"][0]["due"] == "2028-02-08 08:15"
    assert updated["history"][0]["state"] == "skipped"
    assert repo_tasks.remove_task(task_id)
    assert detail(client, series["id"])["active"]
    assert repo_tasks.remove_task(int(updated["current"]["id"][5:]))
    stopped = detail(client, series["id"])
    assert not stopped["active"] and stopped["current"] is None
    assert [o["state"] for o in stopped["history"]] == ["removed", "skipped"]


def test_interrupted_advance_rolls_back_then_old_client_completion_is_repaired(client, monkeypatch):
    series = client.post("/api/repeats", json=definition(rule="months_after")).json
    task_id = int(series["current"]["id"][5:])
    with monkeypatch.context() as local:
        def interrupted(*args, **kwargs):
            raise RuntimeError("interrupted")
        local.setattr(recurrence, "_new_occurrence", interrupted)
        with pytest.raises(RuntimeError):
            mobile_reminders.apply_action(command(series["current"], "done"))
    assert not repo_tasks.get_task(task_id)["done"]
    assert detail(client, series["id"])["history"] == []
    with db.transaction() as conn:
        conn.execute("UPDATE tasks SET done=1,completed_at='2028-01-30 18:00:00' WHERE id=?", (task_id,))
    # Открытие Android или обычного списка задач после отката выполняет восстановление.
    day_offline.snapshot()
    assert repo_tasks.list_tasks()[0]["due"] == "2028-02-29 09:35"
    fresh = detail(client, series["id"])
    assert len(fresh["history"]) == 1
    assert fresh["history"][0]["finished_at"] == "2028-01-31T01:00:00+07:00"
    with db.transaction() as conn:
        conn.execute("DELETE FROM tasks WHERE id=?", (int(fresh["current"]["id"][5:]),))
    assert repo_tasks.list_tasks() == []
    assert not detail(client, series["id"])["active"]

def test_pause_resume_preserves_one_current_task_and_history(client):
    series = client.post("/api/repeats", json=definition()).json
    path = "/api/repeats/" + series["id"]
    first = series["current"]
    stop = dict(action="stop", version=first["version"], revision=series["revision"])
    stopped = client.post(path, json=stop).json
    assert not stopped["active"] and stopped["resumable"]["id"] == first["id"]
    restart = definition(action="resume", revision=stopped["revision"], version=stopped["resumable"]["version"])
    resumed = client.post(path, json=restart).json
    assert resumed["current"]["id"] == first["id"] and len(repo_tasks.list_tasks()) == 1
    assert client.post(path, json=restart).status_code == 409
    assert client.post(path, json=dict(action="stop", revision=resumed["revision"], version=resumed["current"]["version"])).status_code == 200
    assert repo_tasks.complete_task(int(first["id"][5:]))
    stopped = detail(client, series["id"])
    assert not repo_tasks.list_tasks() and stopped["resumable"] is None
    assert stopped["history"][0]["state"] == "stopped"
    resumed = client.post(path, json=definition(action="resume", revision=stopped["revision"], due="2028-03-10")).json
    assert resumed["current"]["id"] != first["id"]
    assert len(repo_tasks.list_tasks()) == 1
