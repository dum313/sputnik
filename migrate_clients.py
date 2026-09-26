# -*- coding: utf-8 -*-
"""
Одноразовая миграция клиентов: klienty.json -> repo_clients -> SQLite clients.

    klienty.json
        v
    repo_clients.import_from_json()
        v
    SQLite clients

Идемпотентна: повторный запуск не создаёт дублей — вся логика сопоставления
(по нормализованному телефону, а для записей без телефона — по резервному
"#..."-токену из note) уже живёт в repo_clients.import_from_json() и
покрыта тестами (tests/test_repo_clients.py). Этот файл — только тонкий
CLI-фасад: чтение источника, отчёт "до/после", необязательный бэкап и
dry-run.

Не пишет напрямую в SQLite и не трогает klienty.json (источник только
читается).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import backup
import repo_clients
import storage


def _dry_run_report(items: list[dict[str, Any]]) -> dict[str, int]:
    """Read-only симуляция того же сопоставления, что и import_from_json —
    без единой записи в базу (сам import_from_json коммитит в своей
    транзакции, откатить постфактум без прямого SQL нельзя)."""
    would_import = 0
    already_present = 0
    no_dedup_key = 0
    seen_phone_norms: set[str] = set()
    seen_note_keys: set[str] = set()

    existing_blank_phone_notes = [
        row["note"]
        for row in repo_clients.list_clients()
        if not repo_clients.normalize_phone(row.get("phone"))
    ]

    for item in items:
        if not isinstance(item, dict):
            continue
        phone_norm = repo_clients.normalize_phone(item.get("phone"))
        if phone_norm:
            if phone_norm in seen_phone_norms or repo_clients.find_by_phone(item.get("phone")):
                already_present += 1
            else:
                would_import += 1
                seen_phone_norms.add(phone_norm)
            continue

        fallback_key = repo_clients._note_fallback_key(item.get("note"))
        if not fallback_key:
            no_dedup_key += 1
            would_import += 1  # нечего сопоставлять — всегда новая вставка
            continue
        matched_existing = any(
            repo_clients._note_fallback_key(note) == fallback_key
            for note in existing_blank_phone_notes
        )
        if matched_existing or fallback_key in seen_note_keys:
            already_present += 1
        else:
            would_import += 1
            seen_note_keys.add(fallback_key)

    return {
        "would_import": would_import,
        "already_present": already_present,
        "no_dedup_key": no_dedup_key,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Одноразовый импорт klienty.json в SQLite (repo_clients)."
    )
    parser.add_argument(
        "--source", type=Path, default=Path("klienty.json"),
        help="путь к klienty.json (по умолчанию — в корне проекта)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="только отчёт, без записи в базу",
    )
    parser.add_argument(
        "--no-backup", action="store_true",
        help="не делать backup.make_backup() перед реальной записью",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    items = storage.load_json_strict(args.source)
    if not isinstance(items, list):
        print(f"Ошибка: {args.source} должен быть JSON-массивом клиентов", file=sys.stderr)
        return 1

    before = len(repo_clients.list_clients())

    if args.dry_run:
        report = _dry_run_report(items)
        print("DRY-RUN: запись в базу не производилась")
        print(f"clients до = {before}")
        print(f"было бы импортировано = {report['would_import']}")
        print(f"уже присутствуют (пропущены бы) = {report['already_present']}")
        if report["no_dedup_key"]:
            print(
                f"без ключа дедупликации (телефон и note-токен отсутствуют, "
                f"вставились бы как новые каждый раз) = {report['no_dedup_key']}"
            )
        return 0

    if not args.no_backup:
        backup_path = backup.make_backup()
        print(f"Backup: {backup_path or '(нечего было сохранять)'}")

    # АУДИТ-КОДА-2026-08-23.md, MIG-03: без ключа дедупликации (нет телефона
    # и нет note-токена) import_from_json не может отличить "уже есть" от
    # "новый" — повторный прогон вставит такие записи заново. Раньше это
    # предупреждение печаталось только в --dry-run; на реальном прогоне
    # (том самом, что действительно пишет в базу) риск был молчаливым.
    report = _dry_run_report(items)
    if report["no_dedup_key"]:
        print(
            f"⚠️  без ключа дедупликации (телефон и note-токен отсутствуют) = "
            f"{report['no_dedup_key']} — повторный запуск вставит их ещё раз"
        )

    imported = repo_clients.import_from_json(items)
    after = len(repo_clients.list_clients())

    print(f"clients до = {before}")
    print(f"clients после = {after}")
    print(f"импортировано = {imported}")
    print(f"пропущено (уже были) = {len(items) - imported}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
