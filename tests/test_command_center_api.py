# -*- coding: utf-8 -*-
"""HTTP-контракт нового API Командного центра (JARVIS DESIGN SYSTEM AND
COMMAND CENTER IMPLEMENTATION): /api/goals*, /api/finance/trend,
/api/day/trend, /api/knowledge-graph/trend — плюс удаление цели через
Центр действий (delete_goal должен требовать подтверждения, как и все
остальные delete_* действия)."""

import pytest

import db
import config
import app as app_module
import repo_goals


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    # /api/knowledge-graph/trend reads the history next to personal memory.
    # Keep the API contract test away from the user's real Obsidian history.
    monkeypatch.setattr(
        config,
        "PERSONAL_MEMORY_FILE",
        str(tmp_path / "memory" / "память.md"),
    )
    db.reset_connection()
    yield
    db.reset_connection()


def _client():
    return app_module.app.test_client()


class TestGoalsApi:
    def test_get_возвращает_пустой_список_без_целей(self):
        response = _client().get("/api/goals")
        assert response.status_code == 200
        assert response.get_json() == {"goals": []}

    def test_post_создаёт_цель(self):
        response = _client().post(
            "/api/goals",
            json={"title": "Накопить на ПВ", "target_value": 500000, "unit": "₽", "category": "финансы"},
        )
        assert response.status_code == 200
        body = response.get_json()
        assert body["ok"] is True
        assert body["goal"]["title"] == "Накопить на ПВ"
        assert body["goal"]["progress_pct"] == 0.0

    def test_post_пустое_название_даёт_400(self):
        response = _client().post("/api/goals", json={"title": "", "target_value": 10})
        assert response.status_code == 400

    @pytest.mark.parametrize("payload", [[{}], "строка", 42, True])
    def test_post_не_object_json_даёт_json_400(self, payload):
        response = _client().post("/api/goals", json=payload)
        assert response.status_code == 400
        assert response.is_json
        assert "error" in response.get_json()

    def test_progress_обновляет_и_считает_процент(self):
        created = _client().post("/api/goals", json={"title": "Цель", "target_value": 20}).get_json()["goal"]
        response = _client().post("/api/goals/progress", json={"id": created["id"], "current_value": 5})
        assert response.status_code == 200
        assert response.get_json()["goal"]["progress_pct"] == 25.0

    def test_progress_несуществующей_цели_даёт_404(self):
        response = _client().post("/api/goals/progress", json={"id": 999999, "current_value": 1})
        assert response.status_code == 404

    @pytest.mark.parametrize("bad_id", [1.9, 1.0, True, 0, -1, "01", "1.9"])
    def test_progress_отклоняет_нестрогий_id(self, bad_id):
        response = _client().post(
            "/api/goals/progress",
            json={"id": bad_id, "current_value": 1},
        )
        assert response.status_code == 400
        assert response.is_json

    def test_delete_требует_подтверждения_через_центр_действий(self):
        created = _client().post("/api/goals", json={"title": "Удали меня", "target_value": 10}).get_json()["goal"]

        response = _client().post("/api/goals/delete", json={"id": created["id"]})
        assert response.status_code == 202
        action = response.get_json()["action"]
        assert action["title"] == "Удалить цель"
        assert "Удали меня" in action["description"]
        # цель ещё жива — удаление не выполнилось без подтверждения
        assert repo_goals.get_goal(created["id"]) is not None

        confirmed = _client().post(f"/api/actions/{action['id']}/confirm")
        assert confirmed.status_code == 200
        assert repo_goals.get_goal(created["id"]) is None

    def test_status_active_фильтрует_завершённые(self):
        created = _client().post("/api/goals", json={"title": "Готова", "target_value": 5}).get_json()["goal"]
        _client().post("/api/goals/progress", json={"id": created["id"], "current_value": 5})
        active = _client().get("/api/goals").get_json()["goals"]
        assert active == []
        done = _client().get("/api/goals?status=done").get_json()["goals"]
        assert len(done) == 1

    def test_post_сразу_выполненная_цель_попадает_в_done(self):
        response = _client().post(
            "/api/goals",
            json={"title": "Готова сразу", "target_value": 5, "current_value": 5},
        )
        goal = response.get_json()["goal"]
        assert goal["status"] == "done"
        assert _client().get("/api/goals").get_json()["goals"] == []

    def test_два_delete_action_не_подтверждают_второй_noop(self):
        created = _client().post(
            "/api/goals", json={"title": "Одна цель", "target_value": 10}
        ).get_json()["goal"]
        first = _client().post("/api/goals/delete", json={"id": created["id"]}).get_json()["action"]
        second = _client().post("/api/goals/delete", json={"id": created["id"]}).get_json()["action"]

        assert _client().post(f"/api/actions/{first['id']}/confirm").status_code == 200
        stale = _client().post(f"/api/actions/{second['id']}/confirm")
        assert stale.status_code == 409
        assert stale.get_json()["error"] == "Цель уже удалена"


class TestTrendEndpoints:
    def test_finance_trend_возвращает_месяцы(self):
        response = _client().get("/api/finance/trend?months=3")
        assert response.status_code == 200
        assert len(response.get_json()["months"]) == 3

    def test_finance_trend_ограничивает_months_сверху(self):
        response = _client().get("/api/finance/trend?months=999")
        assert response.status_code == 200
        assert len(response.get_json()["months"]) == 24

    def test_day_trend_возвращает_дни(self):
        response = _client().get("/api/day/trend?days=5")
        assert response.status_code == 200
        assert len(response.get_json()["days"]) == 5

    def test_knowledge_graph_trend_без_снимков_пустой(self):
        response = _client().get("/api/knowledge-graph/trend")
        assert response.status_code == 200
        assert response.get_json() == {"days": []}
