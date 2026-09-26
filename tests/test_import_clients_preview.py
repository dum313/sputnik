# -*- coding: utf-8 -*-
"""Тесты импорта клиентов из preview.md."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import import_clients_preview  # noqa: E402


def _sample_preview(path, with_duplicate: bool = False) -> str:
    body = """## Клиенты
\n### 1. Наталья — #69045881
\n- **Телефон:** +7 (000) 000-01-01
- **Статус:** Согласование видеовстречи
- **Приоритет:** Высокий
- **Источник:** Старый лид
- **Город:** Красноярск
- **Бюджет:** До 4 млн ₽
\n#### Запрос
\nПолноценная 1-к, район Матросова\n---\n### 2. Ольга — #70923133
\n- **Телефон:** +7 (000) 000-01-02
- **Статус:** Прогрев
\n#### Запрос
\n2-3-к, MAX\n"""
    if with_duplicate:
        body += """---\n### 3. Наталья Дубль — #69045881\n- **Телефон:** +7 (000) 000-01-01\n- **Статус:** Показы\n#### Запрос\nПолноценная 1-к, район Матросова\n"""

    path.write_text(body, encoding="utf-8")
    return str(path)


def _sample_preview_for_validate(path) -> str:
    body = """## Клиенты
\n### 1. Наталья — #69045881
\n- **Телефон:** +7 (000) 000-01-01
- **CRM ID:** 69045881
- **Статус:** Согласование видеовстречи
\n#### Запрос
\nПолноценная 1-к, район Матросова\n---\n### 2. Без_телефона — #22233344
\n- **Статус:** Прогрев\n\n### 3. Повтор CRM ID — #69045881
\n- **Телефон:** +7 (923) 999-99-99
- **CRM ID:** #69045881
- **Статус:** Перезвон\n#### Запрос\nИщет альтернативу\n"""
    path.write_text(body, encoding="utf-8")
    return str(path)


def test_parse_preview_keeps_last_by_phone(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview(preview, with_duplicate=True)

    items, report = import_clients_preview.parse_preview(preview)

    assert len(items) == 2
    assert report.duplicates_in_source_by_phone == 1
    assert items[0]["name"] == "Наталья Дубль"
    assert items[0]["stage"] == "Показы"


def test_replace_import_adds_sequential_ids_and_backup(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text('[{"id": 10, "name": "Старый", "phone": "+799999"}]', encoding="utf-8")

    report = import_clients_preview.import_preview(
        preview_path=preview,
        clients_file=clients_file,
        mode="replace",
    )

    parsed = json.loads(clients_file.read_text(encoding="utf-8"))
    assert report.parsed == 2
    assert parsed[0]["id"] == 1
    assert parsed[1]["id"] == 2
    assert len(parsed) == 2
    assert report.backup_path is not None
    assert os.path.exists(report.backup_path)


def test_replace_backup_имеет_права_0600_а_не_умолчание_ос(tmp_path):
    """klienty.json несёт реальные телефоны/имена — бэкап той же
    чувствительности не должен получить умолчательные 0644 (читаемо
    группой/всеми), как это было раньше (несогласованность с backup.py/
    logger.py, которые уже используют 0600 для той же категории данных)."""
    import stat

    preview = tmp_path / "preview.md"
    _sample_preview(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text('[{"id": 10, "name": "Старый", "phone": "+799999"}]', encoding="utf-8")

    report = import_clients_preview.import_preview(
        preview_path=preview, clients_file=clients_file, mode="replace",
    )

    assert stat.S_IMODE(os.stat(report.backup_path).st_mode) == 0o600


def test_merge_updates_by_phone_and_keeps_next_id(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text(
        json.dumps(
            [
                {"id": "7", "name": "Наталья", "phone": "+7 (000) 000-01-01", "stage": "Старый"},
                {"id": "abc", "name": "Бывший", "phone": "+7 000 000-00-00"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = import_clients_preview.import_preview(
        preview_path=preview,
        clients_file=clients_file,
        mode="merge",
    )

    parsed = json.loads(clients_file.read_text(encoding="utf-8"))
    assert report.updated == 1
    assert report.inserted == 1
    assert len(parsed) == 3
    assert parsed[0]["name"] == "Наталья"
    assert parsed[0]["stage"] == "Согласование видеовстречи"
    assert parsed[0]["id"] == "7"


def test_append_with_invalid_clients_file_starts_from_one(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text("{повреждено", encoding="utf-8")

    report = import_clients_preview.import_preview(
        preview_path=preview,
        clients_file=clients_file,
        mode="append",
    )

    parsed = json.loads(clients_file.read_text(encoding="utf-8"))
    assert report.skipped_invalid_clients_file == 1
    assert parsed[0]["id"] == 1
    assert parsed[1]["id"] == 2


def test_merge_invalid_clients_file_fails_with_clear_error(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text("{повреждено", encoding="utf-8")

    with pytest.raises(RuntimeError):
        import_clients_preview.import_preview(
            preview_path=preview,
            clients_file=clients_file,
            mode="merge",
        )


def test_validate_preview_reports_structure_and_conflicts(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview_for_validate(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "name": "Старый",
                    "phone": "+7 (111) 111-11-11",
                    "note": "#69045881 · CRM #69045881 · старый клиент",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = import_clients_preview.validate_preview(
        preview_path=preview,
        clients_file=clients_file,
    )

    assert report.parsed == 1
    assert report.skipped_no_header == 0
    assert report.skipped_missing_phone == 1
    assert report.duplicates_in_source_by_phone == 0
    assert report.duplicates_in_source_by_crm == 1
    assert report.crm_conflicts_with_existing == 1
    assert any("Конфликт CRM ID" in issue for issue in report.issues)


def test_validation_payload_is_json_ready(tmp_path):
    preview = tmp_path / "preview.md"
    _sample_preview_for_validate(preview)
    clients_file = tmp_path / "klienty.json"
    clients_file.write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "name": "Старый",
                    "phone": "+7 (111) 111-11-11",
                    "note": "#69045881 · CRM #69045881 · старый клиент",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = import_clients_preview.validate_preview(
        preview_path=preview,
        clients_file=clients_file,
    )
    payload = import_clients_preview._build_validation_payload(report, clients_file)

    assert payload["ok"] is False
    assert payload["parsed"] == 1
    assert payload["issue_counts"]["missing_phone"] == 1
    assert payload["issue_counts"]["duplicate_crm"] == 1
    assert payload["issue_counts"]["crm_conflict"] == 1
    assert payload["issues"]["groups"]["missing_phone"]
    assert payload["issues"]["items"][0]["type"] in {"no_header", "missing_phone", "duplicate_phone", "duplicate_crm", "crm_conflict", "other"}
    assert payload["clients_file"] == str(clients_file)


def test_crm_conflict_prevents_merge_append(tmp_path):
    preview = tmp_path / "preview.md"
    preview.write_text(
        """## Клиенты
### 1. Ссылка — #99900001
- **Телефон:** +7 (900) 111-22-33
- **CRM ID:** 99900001
- **Статус:** Перезвон
#### Запрос
1-к\n""",
        encoding="utf-8",
    )

    clients_file = tmp_path / "klienty.json"
    clients_file.write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "name": "Старый",
                    "phone": "+7 (901) 555-66-77",
                    "note": "CRM 99900001 · старый клиент",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    merge_report = import_clients_preview.import_preview(
        preview_path=preview,
        clients_file=clients_file,
        mode="merge",
    )
    append_report = import_clients_preview.import_preview(
        preview_path=preview,
        clients_file=clients_file,
        mode="append",
    )

    parsed = json.loads(clients_file.read_text(encoding="utf-8"))

    assert merge_report.skipped_crm_conflicts == 1
    assert append_report.skipped_crm_conflicts == 1
    assert len(parsed) == 1
    assert parsed[0]["phone"] == "+7 (901) 555-66-77"
