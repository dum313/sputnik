"""Логи содержат служебный статус, а не приватное содержимое записей."""
import db
import tasks_planner
import self_learning


def test_task_content_never_enters_log(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "privacy.db"))
    db.reset_connection()
    messages = []
    monkeypatch.setattr(tasks_planner.log_module, "log_info", lambda fmt, *args: messages.append(fmt % args if args else fmt))
    tasks_planner.add_task("PRIVATE_TASK_CANARY")
    db.reset_connection()
    assert messages and all("PRIVATE_TASK_CANARY" not in message for message in messages)


def test_feedback_comment_never_enters_log(tmp_path, monkeypatch):
    (tmp_path / "experience.jsonl").write_text('{"task":"synthetic"}\n', encoding="utf-8")
    monkeypatch.setattr(self_learning, "_experience_path", lambda: str(tmp_path / "experience.jsonl"))
    messages = []
    monkeypatch.setattr(self_learning.log_module, "log_info", lambda fmt, *args: messages.append(fmt % args if args else fmt))
    self_learning.log_feedback("up", "PRIVATE_FEEDBACK_CANARY")
    assert messages and all("PRIVATE_FEEDBACK_CANARY" not in message for message in messages)
