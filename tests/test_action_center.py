# -*- coding: utf-8 -*-
"""Проверки одноразового центра подтверждений."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from action_center import (
    ActionCenter,
    ActionConflict,
    ActionExecutionError,
    ActionExpired,
    ActionHandlerNotRegistered,
)


def test_action_requires_real_handler_and_hides_private_payload():
    center = ActionCenter()

    with pytest.raises(ActionHandlerNotRegistered):
        center.create(
            title="Удалить запись",
            description="Клиент Иван",
            kind="client.delete",
            payload={"client_id": 42},
        )

    received = []
    center.register_handler("client.delete", received.append)
    action = center.create(
        title="Удалить запись",
        description="Клиент Иван",
        kind="client.delete",
        payload={"client_id": 42, "api_token": "не показывать"},
    )

    assert action["status"] == "pending"
    assert action["can_confirm"] is True
    assert "payload" not in action
    assert "handler" not in action
    assert "не показывать" not in repr(action)

    confirmed = center.confirm(action["id"])
    assert confirmed["status"] == "confirmed"
    assert confirmed["terminal"] is True
    assert received == [{"client_id": 42, "api_token": "не показывать"}]


def test_confirmation_is_exactly_once_under_concurrency():
    center = ActionCenter()
    calls = []
    center.register_handler("finance.add", lambda payload: calls.append(payload["id"]))
    action = center.create(
        title="Записать расход",
        description="1 500 ₽, транспорт",
        kind="finance.add",
        payload={"id": 7},
    )

    def confirm(_index):
        try:
            return center.confirm(action["id"])["status"]
        except ActionConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(confirm, range(20)))

    assert results.count("confirmed") == 1
    assert results.count("conflict") == 19
    assert calls == [7]
    assert center.list_pending() == []
    assert center.history()[0]["status"] == "confirmed"


def test_cancel_never_calls_handler_and_cannot_be_reversed():
    center = ActionCenter()
    calls = []
    action = center.create(
        title="Отправить сообщение",
        description="Сообщение клиенту",
        kind="message.send",
        payload={"text": "Здравствуйте"},
        handler=lambda payload: calls.append(payload),
    )

    cancelled = center.cancel(action["id"])

    assert cancelled["status"] == "cancelled"
    assert calls == []
    with pytest.raises(ActionConflict):
        center.confirm(action["id"])


def test_expiry_moves_action_to_history_without_execution():
    now = [1_000.0]
    calls = []
    center = ActionCenter(default_ttl_seconds=10, clock=lambda: now[0])
    action = center.create(
        title="Опубликовать",
        description="Черновик объявления",
        kind="listing.publish",
        handler=lambda payload: calls.append(payload),
    )

    now[0] += 11

    assert center.expire() == 1
    assert center.list_pending() == []
    assert center.get(action["id"])["status"] == "expired"
    assert calls == []
    with pytest.raises(ActionExpired):
        center.confirm(action["id"])


def test_handler_is_frozen_when_action_is_created():
    center = ActionCenter()
    calls = []
    center.register_handler("task.done", lambda payload: calls.append("first"))
    action = center.create(
        title="Закрыть задачу",
        description="Позвонить клиенту",
        kind="task.done",
    )
    center.register_handler(
        "task.done",
        lambda payload: calls.append("second"),
        replace=True,
    )

    center.confirm(action["id"])

    assert calls == ["first"]


def test_failed_handler_is_terminal_and_does_not_store_exception_secret():
    center = ActionCenter()

    def fail(_payload):
        raise RuntimeError("секретный токен ABC-123")

    action = center.create(
        title="Удалить файл",
        description="Важный документ",
        kind="file.delete",
        handler=fail,
    )

    with pytest.raises(ActionExecutionError) as error:
        center.confirm(action["id"])

    public = center.get(action["id"])
    assert public["status"] == "failed"
    assert public["error_code"] == "execution_failed"
    assert "ABC-123" not in str(error.value)
    assert "ABC-123" not in repr(public)
    with pytest.raises(ActionConflict):
        center.confirm(action["id"])


def test_history_limit_and_public_snapshot_shape():
    center = ActionCenter(history_limit=2)

    for index in range(3):
        action = center.create(
            title=f"Действие {index}",
            description="Тест",
            kind="test.run",
            handler=lambda payload: None,
        )
        center.cancel(action["id"])

    snapshot = center.list_all()

    assert snapshot["pending"] == []
    assert len(snapshot["history"]) == 2
    assert [item["title"] for item in snapshot["history"]] == [
        "Действие 2",
        "Действие 1",
    ]
