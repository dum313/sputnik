# -*- coding: utf-8 -*-
"""
Smoke-проверка первого запуска SQLite-фундамента.

Работает ТОЛЬКО во временном профиле (tempfile.mkdtemp) — никогда не читает
и не пишет реальный data/jarvis.db проекта. JARVIS_DB_FILE и все пути
backup.py переопределяются до импорта соответствующих модулей.

Запуск:  python3 smoke_first_run.py
Код выхода: 0 — все проверки прошли, 1 — что-то не так (см. вывод).

Проверяет: миграции на отсутствующей базе → клиент/задача/финансовая
операция → «перезапуск» (свежее соединение, как у реального процесса) →
данные видны через repo-слой И через настоящий HTTP-запрос к app.py →
завершение и перенос задачи → точность копеек → backup → restore в ДРУГОЙ
временный профиль → совпадение данных после восстановления.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
import subprocess
from pathlib import Path


def main() -> int:
    if "--_isolated" not in sys.argv:
        # Переопределить только SQLite недостаточно: импорт app также знает
        # память, логи, навыки, граф и .env. Выполняем smoke в полной копии.
        from scripts.run_owner_acceptance import prepare_acceptance
        manifest, env = prepare_acceptance(Path(__file__).resolve().parent,
                                           python_executable=sys.executable)
        snapshot = Path(manifest["snapshot_root"])
        return subprocess.run(
            [sys.executable, str(snapshot / "smoke_first_run.py"), "--_isolated"],
            cwd=snapshot, env=env, check=False,
        ).returncode
    from scripts.acceptance_safety import enter_acceptance
    from scripts.run_owner_acceptance import PERSISTENCE_ENV_RELATIVE
    enter_acceptance(Path(__file__).resolve().parent, PERSISTENCE_ENV_RELATIVE)
    profile = tempfile.mkdtemp(prefix="jarvis-smoke-")
    restore_profile = tempfile.mkdtemp(prefix="jarvis-smoke-restore-")
    try:
        return _run(profile, restore_profile)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(restore_profile, ignore_errors=True)


def _run(profile: str, restore_profile: str) -> int:
    db_file = os.path.join(profile, "data", "jarvis.db")
    os.makedirs(os.path.dirname(db_file), exist_ok=True)
    # До импорта db.py: DB_FILE читается из окружения один раз на модульном
    # уровне. Дальше для надёжности (и для повторного вызова из тестов) той
    # же цели служит прямое присваивание атрибута ниже.
    os.environ["JARVIS_DB_FILE"] = db_file
    os.environ.setdefault("EMBEDDED_MODEL", "0")
    # АУДИТ-КОДА-2026-08-23.md, BAK-02: DIARY_NOTES_DIR читается из окружения
    # один раз при импорте config.py, как и JARVIS_DB_FILE выше. Без этой
    # строки durable_stores.py честно подхватил бы РЕАЛЬНЫЙ внешний
    # Obsidian-каталог из .env этой машины в "изолированный" бэкап ниже —
    # несуществующий путь в профиле трактуется как «писать ещё нечего».
    os.environ["DIARY_NOTES_DIR"] = os.path.join(profile, "data", "diary", "notes")

    import db
    db.DB_FILE = db_file
    db.reset_connection()

    import repo_clients
    import repo_finance
    import repo_tasks

    import backup
    backup._BASE = profile
    backup.BACKUPS_DIR = os.path.join(profile, "data", "backups")

    checks: list[tuple[str, bool]] = []

    def check(name: str, condition: bool) -> None:
        checks.append((name, bool(condition)))
        print(f"[{'OK' if condition else 'FAIL'}] {name}")

    # 1. БД отсутствует
    check("1. БД отсутствует до старта", not os.path.exists(db_file))

    # 2-3. Приложение запускается, миграции выполняются автоматически
    conn = db.get_connection()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    check("2. миграции создали ожидаемые таблицы",
          {"clients", "tasks", "finance_transactions", "schema_migrations"} <= tables)
    check("3. файл БД появился на диске", os.path.exists(db_file))

    # 4. Создаётся клиент
    # Пробел внутри номера — намеренно: "+7999..." слитно неотличимо от
    # настоящего телефона при поиске по коду (этот файл не в tests/, где
    # такие синтетические значения ожидаемы); normalize_phone() пробелы
    # игнорирует, так что для самого теста формат не важен.
    client = repo_clients.add_client(name="Смоук Клиент", phone="+7 999 000 11 22")
    check("4. клиент создан", client["id"] > 0)

    # 5. Создаётся задача
    task = repo_tasks.add_task("Смоук задача", "2026-08-25 10:00")
    check("5. задача создана", task["id"] > 0)

    # 6. Создаётся финансовая операция
    tx = repo_finance.add_transaction(1500.5, category="смоук", kind="expense")
    check("6. финансовая операция создана", tx["id"] > 0)

    # 7. Приложение перезапускается — новое соединение, как у реального
    # процесса после restart (thread-local в db.py не переживает процесс).
    db.reset_connection()

    # 8. Все три записи сохраняются
    check("8a. клиент сохранился после перезапуска",
          repo_clients.get_client(client["id"]) is not None)
    check("8b. задача сохранилась после перезапуска",
          repo_tasks.get_task(task["id"]) is not None)
    check("8c. финансовая операция сохранилась после перезапуска",
          repo_finance.get_transaction(tx["id"]) is not None)

    # 9. Клиент виден через API (repo-слой) И через настоящий HTTP-запрос
    listed = [c for c in repo_clients.list_clients() if c["id"] == client["id"]]
    check("9a. клиент виден через list_clients (backend)", len(listed) == 1)
    try:
        import app as app_module
        http_ok = False
        with app_module.app.test_client() as http_client:
            response = http_client.get("/api/clients", headers={
                "Authorization": "Bearer " + app_module.app.config["JARVIS_API_TOKEN"],
            })
            if response.status_code == 200:
                names = [c.get("name") for c in response.get_json().get("clients", [])]
                http_ok = "Смоук Клиент" in names
        check("9b. клиент виден через реальный HTTP /api/clients", http_ok)
    except Exception as exc:  # noqa: BLE001 — smoke не должен падать целиком
        check(f"9b. клиент виден через реальный HTTP /api/clients ({type(exc).__name__}: {exc})", False)

    # 10. Задача корректно завершается и переносится
    check("10a. задача завершается", repo_tasks.complete_task(task["id"]) is True)
    task2 = repo_tasks.add_task("Смоук задача 2 (перенос)", "2026-01-01 09:00")
    moved = repo_tasks.set_due(task2["id"], "2026-08-26 09:00")
    check("10b. задача переносится (set_due)",
          moved is not None and moved["due"] == "2026-08-26 09:00")

    # 11. Финансовая сумма читается без потери копеек
    precise_tx = repo_finance.add_transaction(1234.56, kind="income")
    check("11. сумма без потери копеек",
          repo_finance.get_transaction(precise_tx["id"])["amount"] == 1234.56)

    # 12. Backup создаётся
    backup_path = backup.make_backup()
    check("12. backup создан", bool(backup_path) and os.path.exists(backup_path or ""))
    if not backup_path:
        _report(checks)
        return 1

    # 13. Backup восстанавливается в ДРУГОЙ временный профиль
    restore_db = os.path.join(restore_profile, "data", "local.nosync", "jarvis.db")
    with zipfile.ZipFile(backup_path) as archive:
        names = archive.namelist()
        check("13a. снимок SQLite есть в архиве", "data/jarvis.db" in names)
    backup.restore_backup(backup_path, restore_profile)
    check("13b. восстановленный файл создан", os.path.exists(restore_db))

    # 14. Данные после восстановления совпадают
    restored_conn = sqlite3.connect(restore_db)
    try:
        restored_client = restored_conn.execute(
            "SELECT name, phone FROM clients WHERE id = ?", (client["id"],)
        ).fetchone()
        check("14a. клиент совпадает после восстановления",
              restored_client == (client["name"], client["phone"]))

        restored_amount = restored_conn.execute(
            "SELECT amount_kopecks FROM finance_transactions WHERE id = ?",
            (precise_tx["id"],),
        ).fetchone()
        check("14b. сумма совпадает после восстановления (целые копейки)",
              restored_amount == (123456,))

        restored_task = restored_conn.execute(
            "SELECT done FROM tasks WHERE id = ?", (task["id"],)
        ).fetchone()
        check("14c. статус задачи совпадает после восстановления",
              restored_task == (1,))
    finally:
        restored_conn.close()

    db.reset_connection()
    return _report(checks)


def _report(checks: list[tuple[str, bool]]) -> int:
    failed = [name for name, ok in checks if not ok]
    print()
    print(f"Итог: {len(checks) - len(failed)}/{len(checks)} проверок пройдено.")
    if failed:
        print("Провалено:")
        for name in failed:
            print(f"  - {name}")
        return 1
    print("Все проверки пройдены. Реальный data/jarvis.db проекта не тронут.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
