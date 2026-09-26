# -*- coding: utf-8 -*-
"""SQLite-фундамент: WAL, транзакции, constraints, миграции, межпроцессность.

АУДИТ-КОДА-2026-08-21.md, DATA-02: process-local threading.RLock в storage.py
не защищает от потери обновлений между процессами. Ключевой тест здесь —
test_concurrent_processes_do_not_lose_updates — воспроизводит ровно тот
сценарий из аудита (4 процесса × 100 инкрементов) на новом фундаменте.
"""

import multiprocessing
import os
import sqlite3
import threading

import pytest

import db


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test.db"))
    db.reset_connection()
    yield
    db.reset_connection()


def test_wal_and_foreign_keys_and_busy_timeout_are_active():
    conn = db.get_connection()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_migrations_create_expected_tables():
    conn = db.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "clients", "tasks", "task_activity",
        "finance_transactions", "finance_budgets", "shopping_items",
        "schema_migrations",
    } <= tables


def test_migration_comment_containing_semicolon_does_not_break_parsing(tmp_path, monkeypatch):
    """Регрессия: комментарий вида «-- ...last-known-good; неудачная...»
    (обычная пунктуация) разрывал statement пополам при split(";") без учёта
    комментариев — SQLite получал середину русского предложения как SQL и
    падал с "near ...: syntax error". Найдено на миграции 5 (price_observations)."""
    isolated_file = str(tmp_path / "semicolon-in-comment.db")
    monkeypatch.setattr(db, "DB_FILE", isolated_file)
    monkeypatch.setattr(db, "MIGRATIONS", [
        (1, """
            -- обычный комментарий; с точкой запятой посередине текста —
            -- ровно так, как в русской прозе, а не как разделитель SQL
            CREATE TABLE probe (id INTEGER PRIMARY KEY, note TEXT NOT NULL);
        """),
    ])
    db.reset_connection()
    conn = db.get_connection()
    conn.execute("INSERT INTO probe (note) VALUES ('ok')")
    assert conn.execute("SELECT note FROM probe").fetchone()[0] == "ok"
    db.reset_connection()


def test_migrations_are_idempotent_across_reconnects():
    db.get_connection()
    db.reset_connection()
    conn = db.get_connection()
    versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [v for v, _ in db.MIGRATIONS]


def test_unknown_future_migration_fails_closed():
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (999, datetime('now'))"
    )
    db.reset_connection()
    with pytest.raises(db.SchemaError, match="неизвестные миграции: 999"):
        db.get_connection()


def test_transaction_commits_on_success():
    with db.transaction() as c:
        c.execute(
            "INSERT INTO clients (name, phone, created_at, updated_at) "
            "VALUES ('Тест', '+7', datetime('now'), datetime('now'))"
        )
    assert db.get_connection().execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 1


def test_transaction_rolls_back_on_exception():
    with pytest.raises(ValueError):
        with db.transaction() as c:
            c.execute(
                "INSERT INTO clients (name, phone, created_at, updated_at) "
                "VALUES ('Тест', '+7', datetime('now'), datetime('now'))"
            )
            raise ValueError("синтетическая ошибка")
    assert db.get_connection().execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0


def test_finance_check_constraint_rejects_non_positive_amount():
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute(
                "INSERT INTO finance_transactions (date, amount_kopecks, kind, created_at) "
                "VALUES ('2026-08-21', -100, 'expense', datetime('now'))"
            )


def test_finance_check_constraint_rejects_unknown_kind():
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute(
                "INSERT INTO finance_transactions (date, amount_kopecks, kind, created_at) "
                "VALUES ('2026-08-21', 100, 'бонус', datetime('now'))"
            )


def test_tasks_done_completed_at_consistency_constraint():
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute(
                "INSERT INTO tasks (text, done, completed_at, created_at, updated_at) "
                "VALUES ('x', 1, NULL, datetime('now'), datetime('now'))"
            )


def _mp_worker(db_file: str, name: str, iterations: int) -> None:
    os.environ["JARVIS_DB_FILE"] = db_file
    import importlib
    import db as db_module
    importlib.reload(db_module)
    with db_module.transaction() as c:
        c.execute(
            "INSERT INTO clients (name, phone, created_at, updated_at) "
            "VALUES (?, '+7', datetime('now'), datetime('now'))",
            (name,),
        )
    for _ in range(iterations):
        with db_module.transaction() as c:
            row = c.execute("SELECT id FROM clients WHERE name=?", (name,)).fetchone()
            c.execute("UPDATE clients SET note = note || 'x' WHERE id=?", (row[0],))


def test_concurrent_processes_do_not_lose_updates(tmp_path):
    """АУДИТ-КОДА-2026-08-21.md, DATA-02: 4 процесса по 100 инкрементов на
    JSON+RLock давали 114 вместо 400. На SQLite WAL — ровно ожидаемое число."""
    db_file = str(tmp_path / "concurrent.db")
    os.environ["JARVIS_DB_FILE"] = db_file
    db.reset_connection()
    monkey_db_file = db.DB_FILE
    try:
        db.DB_FILE = db_file
        db.get_connection()  # прогнать миграции один раз до старта процессов

        iterations = 99
        names = [f"proc{i}" for i in range(4)]
        procs = [
            multiprocessing.Process(target=_mp_worker, args=(db_file, name, iterations))
            for name in names
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=60)
            assert p.exitcode == 0

        conn = db.get_connection()
        for name in names:
            row = conn.execute("SELECT note FROM clients WHERE name=?", (name,)).fetchone()
            assert len(row[0]) == iterations, f"{name}: потеряны обновления — {len(row[0])} вместо {iterations}"
    finally:
        db.DB_FILE = monkey_db_file
        os.environ.pop("JARVIS_DB_FILE", None)
        db.reset_connection()


def _mp_shared_counter_worker(db_file: str, iterations: int) -> None:
    os.environ["JARVIS_DB_FILE"] = db_file
    import importlib
    import db as db_module
    importlib.reload(db_module)
    for _ in range(iterations):
        with db_module.transaction() as c:
            c.execute("UPDATE test_shared_counter SET value = value + 1 WHERE id = 1")


def test_concurrent_processes_increment_one_shared_row_to_exact_total(tmp_path):
    """Проверка Этап 0.4: предыдущий тест доказывал, что 4 процесса не теряют
    обновления в СВОИХ независимых строках — это не доказывает конкуренцию
    за ОДИН общий ресурс (общий счётчик, общий баланс, общий STOP-лист).
    Здесь все 4 процесса по 100 раз инкрементируют ОДНУ и ту же строку —
    итог обязан быть ровно 400, а не «около 400»."""
    db_file = str(tmp_path / "shared_counter.db")
    os.environ["JARVIS_DB_FILE"] = db_file
    db.reset_connection()
    monkey_db_file = db.DB_FILE
    try:
        db.DB_FILE = db_file
        conn = db.get_connection()
        conn.execute(
            "CREATE TABLE test_shared_counter (id INTEGER PRIMARY KEY, value INTEGER NOT NULL)"
        )
        conn.execute("INSERT INTO test_shared_counter (id, value) VALUES (1, 0)")

        iterations = 100
        n_procs = 4
        procs = [
            multiprocessing.Process(target=_mp_shared_counter_worker, args=(db_file, iterations))
            for _ in range(n_procs)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=60)
            assert p.exitcode == 0

        final = db.get_connection().execute(
            "SELECT value FROM test_shared_counter WHERE id = 1"
        ).fetchone()[0]
        assert final == iterations * n_procs, f"ожидалось {iterations * n_procs}, получено {final}"
    finally:
        db.DB_FILE = monkey_db_file
        os.environ.pop("JARVIS_DB_FILE", None)
        db.reset_connection()


def _mp_conflict_worker(db_file: str, client_id: int, expected_version: int, worker_id: int) -> None:
    os.environ["JARVIS_DB_FILE"] = db_file
    import importlib
    import db as db_module
    importlib.reload(db_module)
    import repo_clients as repo_clients_module

    outcome = "unknown"
    try:
        repo_clients_module.update_client(
            client_id, expected_version=expected_version, note=f"writer-{worker_id}"
        )
        outcome = "success"
    except repo_clients_module.ConflictError:
        outcome = "conflict"
    except Exception as exc:  # noqa: BLE001 — репортим любую неожиданность в результат, не роняем воркер молча
        outcome = f"error:{type(exc).__name__}"
    with db_module.transaction() as c:
        c.execute(
            "INSERT INTO test_conflict_results (worker_id, outcome) VALUES (?, ?)",
            (worker_id, outcome),
        )


def test_concurrent_client_updates_surface_explicit_conflict_not_silent_loss(tmp_path):
    """Проверка Этап 0.4: несколько процессов одновременно правят ОДНОГО
    клиента с одинаковой (устаревшей уже после первого победителя)
    expected_version. БД остаётся валидной, запись не исчезает, уникальность
    id соблюдена, ровно один писатель побеждает — остальные получают явный
    ConflictError, а не молчаливую потерю своей или чужой правки."""
    db_file = str(tmp_path / "conflict.db")
    os.environ["JARVIS_DB_FILE"] = db_file
    db.reset_connection()
    monkey_db_file = db.DB_FILE
    try:
        db.DB_FILE = db_file
        conn = db.get_connection()
        conn.execute(
            "CREATE TABLE test_conflict_results (worker_id INTEGER PRIMARY KEY, outcome TEXT NOT NULL)"
        )

        import repo_clients as repo_clients_module
        created = repo_clients_module.add_client(name="Общий Клиент", phone="+79990000000")
        version = repo_clients_module.get_client_version(created["id"])

        n_procs = 5
        procs = [
            multiprocessing.Process(
                target=_mp_conflict_worker,
                args=(db_file, created["id"], version, i),
            )
            for i in range(n_procs)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=60)
            assert p.exitcode == 0

        outcomes = [
            row[0] for row in db.get_connection().execute(
                "SELECT outcome FROM test_conflict_results ORDER BY worker_id"
            )
        ]
        assert outcomes.count("success") == 1, f"ожидался ровно один победитель: {outcomes}"
        assert outcomes.count("conflict") == n_procs - 1, f"остальные должны получить явный конфликт: {outcomes}"
        assert all(o in ("success", "conflict") for o in outcomes), f"неожиданный исход: {outcomes}"

        remaining = repo_clients_module.list_clients()
        assert len(remaining) == 1, "запись не должна исчезать или дублироваться"
        assert remaining[0]["id"] == created["id"]
        assert remaining[0]["note"].startswith("writer-"), "победившая правка должна реально примениться"
    finally:
        db.DB_FILE = monkey_db_file
        os.environ.pop("JARVIS_DB_FILE", None)
        db.reset_connection()


class TestConcurrentMigrationRace:
    """Обнаружено вживую 24.08.2026: два потока, каждый со своим соединением
    (connect()), могут ОБА увидеть одну и ту же версию как неприменённую
    ДО захвата лока. BEGIN IMMEDIATE честно сериализует их, но без
    повторной проверки после захвата лока проигравший поток повторно
    выполняет CREATE TABLE поверх уже созданной первым потоком таблицы.
    Не гипотеза — воспроизведено реальным вторым потоком (планировщик)
    ровно через минуту после старта сервера на новой миграции (goals,
    version 11). Тест бьёт по той же гонке напрямую: два потока, один
    barrier, обе стартуют _ensure_schema почти одновременно на СВЕЖЕЙ базе
    с ещё не применённой тестовой миграцией."""

    def test_две_свежих_коннекции_не_падают_на_одной_и_той_же_миграции(self, tmp_path):
        db_file = str(tmp_path / "race.db")
        extra_version = max(v for v, _ in db.MIGRATIONS) + 1
        original_migrations = db.MIGRATIONS
        db.MIGRATIONS = original_migrations + [
            (extra_version, "CREATE TABLE race_probe (id INTEGER PRIMARY KEY);"),
        ]
        try:
            barrier = threading.Barrier(2)
            errors: list[BaseException] = []

            def worker():
                barrier.wait(timeout=5)
                conn = sqlite3.connect(db_file, timeout=5.0, isolation_level=None)
                try:
                    db._configure(conn)
                    db._ensure_schema(conn)
                except BaseException as exc:  # noqa: BLE001 — ловим для проверки в потоке-родителе
                    errors.append(exc)
                finally:
                    conn.close()

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)

            assert not errors, f"миграция упала под гонкой: {errors!r}"

            conn = sqlite3.connect(db_file)
            versions = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            probe_count = conn.execute("SELECT COUNT(*) FROM race_probe").fetchone()[0]
            conn.close()
            assert extra_version in versions
            assert probe_count == 0  # таблица создана ровно один раз, строк нет
        finally:
            db.MIGRATIONS = original_migrations


class TestNoDuplicateMigrationVersions:
    """АУДИТ-КОДА-2026-08-23.md, SQL-03: copy-paste двух миграций с одним и
    тем же version молча делал вторую no-op (applied — множество версий,
    "version in applied" совпадает уже после первой). Проверяем и настоящий
    MIGRATIONS-список, и что сама проверка реально ловит дубликат."""

    def test_реальный_migrations_без_дубликатов(self):
        db._assert_no_duplicate_migration_versions(db.MIGRATIONS)

    def test_дубликат_version_ловится(self):
        with pytest.raises(AssertionError, match="повторяющиеся version"):
            db._assert_no_duplicate_migration_versions([
                (1, "CREATE TABLE a(x)"),
                (2, "CREATE TABLE b(x)"),
                (2, "CREATE TABLE c(x)"),
            ])
