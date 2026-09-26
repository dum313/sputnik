# -*- coding: utf-8 -*-
"""
LEGACY-УТИЛИТА (один раз, вручную из терминала). Импорт карточек клиентов
из Markdown-дампа `preview.md` в klienty.json — старый JSON-файл, а НЕ в
рабочую SQLite-базу Джарвиса (data/jarvis.db, repo_clients.py). Приложение
этот модуль не вызывает и не импортирует ни при каком runtime-пути
(проверено 22.08.2026, PRICES/WEB-POLICY/PERSONALITY сессия, §0.3).

Если нужно занести результат этого импорта в актуальную базу — сначала
прогнать этот скрипт, затем импортировать получившийся klienty.json через
`repo_clients.import_from_json()` (см. repo_clients.py) отдельным шагом.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CLIENTS_FILE = Path(os.environ.get("CLIENTS_FILE", str(BASE_DIR / "klienty.json")))
UNKNOWN = "Не уточнено"


@dataclass
class ImportReport:
    parsed: int = 0
    imported: int = 0
    updated: int = 0
    inserted: int = 0
    skipped_missing_phone: int = 0
    skipped_duplicates_in_source: int = 0
    skipped_duplicates_in_source_by_crm: int = 0
    skipped_invalid_clients_file: int = 0
    skipped_crm_conflicts: int = 0
    backup_path: Optional[str] = None


@dataclass
class ValidationReport:
    parsed: int = 0
    skipped_no_header: int = 0
    skipped_missing_phone: int = 0
    duplicates_in_source_by_phone: int = 0
    duplicates_in_source_by_crm: int = 0
    crm_conflicts_with_existing: int = 0
    issues: List[str] = field(default_factory=list)


def _coerce_id(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _read_json(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise RuntimeError(f"Файл клиентов повреждён или недоступен: {path}")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        value = data.get("clients")
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _write_json(path: Path, items: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(path)


def _normalize_text(value: str) -> str:
    return " ".join((value or "").split())


def _phone_key(phone: str) -> str:
    return re.sub(r"\D", "", str(phone or ""))


def _normalize_crm_id(value: Any) -> str:
    return re.sub(r"\D", "", str(value or "")).strip()


def _extract_crm_id_from_note(value: str) -> str:
    text = str(value or "")
    match = re.search(r"\bCRM\s*#?\s*([0-9]+)\b", text, flags=re.I)
    if match:
        return _normalize_crm_id(match.group(1))

    # Резерв: встречается просто #id
    match = re.search(r"\b#([0-9]{4,})\b", text)
    if match:
        return _normalize_crm_id(match.group(1))

    return ""


def _extract_fields(section: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in section.splitlines():
        match = re.match(r"^-\s*\*\*(.+?):\*\*\s*(.*)$", line.strip())
        if match:
            out[_normalize_text(match.group(1))] = _normalize_text(match.group(2))
    return out


def _extract_query(section: str) -> str:
    patterns = [
        r"^####\s*Запрос\s*\n\s*(.+?)\s*\n\s*####",
        r"^####\s*Запрос\s*\n\s*(.+?)\s*\Z",
    ]
    for pattern in patterns:
        match = re.search(pattern, section, flags=re.S | re.M)
        if match:
            return _normalize_text(match.group(1))
    return ""


def _issue(kind: str, message: str) -> str:
    return f"{kind}::{message}"


def _iter_issue_groups(issues: List[str]) -> Dict[str, List[str]]:
    groups: Dict[str, List[str]] = {
        "no_header": [],
        "missing_phone": [],
        "duplicate_phone": [],
        "duplicate_crm": [],
        "crm_conflict": [],
        "other": [],
    }
    for item in issues:
        if "::" in item:
            kind, message = item.split("::", 1)
            if kind in groups:
                groups[kind].append(message)
                continue
        groups["other"].append(item)
    return groups


def _build_validation_payload(
    report: ValidationReport,
    clients_file: Optional[Path] = None,
) -> Dict[str, Any]:
    grouped_issues = _iter_issue_groups(report.issues)
    blocked = (
        report.parsed == 0
        or report.skipped_no_header > 0
        or report.skipped_missing_phone > 0
        or report.crm_conflicts_with_existing > 0
    )

    return {
        "ok": not blocked,
        "parsed": report.parsed,
        "skipped_no_header": report.skipped_no_header,
        "skipped_missing_phone": report.skipped_missing_phone,
        "duplicates_in_source_by_phone": report.duplicates_in_source_by_phone,
        "duplicates_in_source_by_crm": report.duplicates_in_source_by_crm,
        "crm_conflicts_with_existing": report.crm_conflicts_with_existing,
        "issue_counts": {
            "no_header": len(grouped_issues["no_header"]),
            "missing_phone": len(grouped_issues["missing_phone"]),
            "duplicate_phone": len(grouped_issues["duplicate_phone"]),
            "duplicate_crm": len(grouped_issues["duplicate_crm"]),
            "crm_conflict": len(grouped_issues["crm_conflict"]),
            "other": len(grouped_issues["other"]),
        },
        "issues": {
            "items": [
                {"type": kind, "message": message}
                for kind, messages in grouped_issues.items()
                for message in messages
            ],
            "groups": grouped_issues,
        },
        "can_import": not blocked,
        "clients_file": str(clients_file) if clients_file else None,
    }


def _iter_preview_sections(text: str) -> List[str]:
    """Разбивает preview на карточки."""
    blocks = re.split(r"\r?\n---\r?\n", text)
    sections: List[str] = []
    for block in blocks:
        if not block.strip():
            continue
        header_positions = [m.start() for m in re.finditer(r"(?m)^###\s+\d+\.\s+", block)]
        if not header_positions:
            continue
        for idx, start in enumerate(header_positions):
            end = header_positions[idx + 1] if idx + 1 < len(header_positions) else len(block)
            section = block[start:end]
            sections.append(section)
    return sections


def _parse_entry(section: str, section_no: int, report: ValidationReport) -> Optional[Dict[str, str]]:
    header = re.search(
        r"^###\s+\d+\.\s+(.*?)\s+—\s+(#[^\r\n]+)\s*$",
        section,
        flags=re.M,
    )
    if not header:
        if section.strip():
            report.skipped_no_header += 1
            first_line = section.strip().splitlines()[0][:80]
            report.issues.append(
                _issue("no_header", f"Секция {section_no}: не найден заголовок карточки — {first_line!r}")
            )
        return None

    name = _normalize_text(header.group(1))
    if not name:
        report.skipped_no_header += 1
        report.issues.append(_issue("no_header", f"Секция {section_no}: невалидный заголовок карточки"))
        return None

    fields = _extract_fields(section)
    phone = fields.get("Телефон", "").strip()
    phone_key = _phone_key(phone)
    if not phone or not phone_key:
        report.skipped_missing_phone += 1
        report.issues.append(
            _issue("missing_phone", f"Секция {section_no}: карточка {name!r} без корректного телефона")
        )
        return None

    request = fields.get("Запрос", "").strip()
    if not request:
        request = _extract_query(section)

    budget = fields.get("Бюджет", UNKNOWN).strip()
    wants = request or UNKNOWN
    if budget and budget not in {UNKNOWN, "Не указано", ""}:
        if wants != UNKNOWN:
            wants = f"{wants} · {budget}"
        else:
            wants = budget

    crm_id = _normalize_crm_id(
        fields.get("CRM ID", "")
        or fields.get("Ключ", "")
        or header.group(2)
    )
    stage = fields.get("Статус", "Новый").strip() or "Новый"
    nextcall = fields.get("Дата и время следующей задачи", "").strip() or UNKNOWN
    source = fields.get("Источник", "").strip()
    priority = fields.get("Приоритет", "").strip()
    city = fields.get("Город", "").strip()
    key = fields.get("Ключ", header.group(2)).strip()

    note = " · ".join(
        part
        for part in (
            key,
            f"CRM {crm_id}" if crm_id else "",
            source,
            f"приоритет: {priority}" if priority else "",
            city,
        )
        if part
    )

    return {
        "name": name,
        "phone": phone,
        "crm_id": crm_id,
        "wants": wants,
        "stage": stage,
        "nextcall": nextcall,
        "note": note,
    }


def parse_preview(path: Path) -> Tuple[List[Dict[str, str]], ValidationReport]:
    text = path.read_text(encoding="utf-8")
    sections = _iter_preview_sections(text)

    report = ValidationReport()
    raw_items: List[Dict[str, str]] = []
    for idx, section in enumerate(sections, 1):
        item = _parse_entry(section, idx, report)
        if item:
            raw_items.append(item)

    dedup_by_phone: List[Dict[str, str]] = []
    phone_index: Dict[str, int] = {}
    for item in raw_items:
        phone_key = _phone_key(item["phone"])
        existing_index = phone_index.get(phone_key)
        if existing_index is None:
            phone_index[phone_key] = len(dedup_by_phone)
            dedup_by_phone.append(item)
            continue
        report.duplicates_in_source_by_phone += 1
        report.issues.append(_issue("duplicate_phone", f"Дубликат телефона в preview: {phone_key}"))
        dedup_by_phone[existing_index] = item

    parsed: List[Dict[str, str]] = []
    crm_index: Dict[str, int] = {}
    for item in dedup_by_phone:
        crm_id = _normalize_crm_id(item.get("crm_id", ""))
        if not crm_id:
            parsed.append(item)
            continue
        existing_index = crm_index.get(crm_id)
        if existing_index is None:
            crm_index[crm_id] = len(parsed)
            parsed.append(item)
            continue
        report.duplicates_in_source_by_crm += 1
        report.issues.append(_issue("duplicate_crm", f"Дубликат CRM ID в preview: {crm_id}"))
        parsed[existing_index] = item

    report.parsed = len(parsed)
    return parsed, report


def _build_clients_crm_index(clients: List[Dict[str, Any]]) -> Dict[str, str]:
    index: Dict[str, str] = {}
    for item in clients:
        crm_id = _normalize_crm_id(item.get("crm_id", ""))
        if not crm_id:
            crm_id = _extract_crm_id_from_note(item.get("note", ""))
        if not crm_id:
            continue
        phone_key = _phone_key(item.get("phone", ""))
        if phone_key:
            index[crm_id] = phone_key
    return index


def _strip_internal_fields(item: Dict[str, str]) -> Dict[str, Any]:
    cleaned = dict(item)
    cleaned.pop("crm_id", None)
    return cleaned


def _has_crm_conflict(
    item: Dict[str, str],
    crm_to_phone: Dict[str, str],
    report: ImportReport,
) -> bool:
    crm_id = _normalize_crm_id(item.get("crm_id", ""))
    if not crm_id:
        return False
    phone_key = _phone_key(item["phone"])
    existing_phone = crm_to_phone.get(crm_id)
    if existing_phone and existing_phone != phone_key:
        report.skipped_crm_conflicts += 1
        return True
    crm_to_phone[crm_id] = phone_key
    return False


def _merge_imported(
    existing: List[Dict[str, Any]],
    imported: List[Dict[str, str]],
    report: ImportReport,
) -> List[Dict[str, Any]]:
    by_phone = {
        _phone_key(item.get("phone", "")): item
        for item in existing
        if _phone_key(item.get("phone", ""))
    }
    next_id = max((_coerce_id(x.get("id")) for x in existing), default=0) + 1
    crm_to_phone = _build_clients_crm_index(existing)

    for item in imported:
        report.imported += 1
        if _has_crm_conflict(item, crm_to_phone, report):
            continue

        phone_key = _phone_key(item["phone"])
        cleaned = _strip_internal_fields(item)
        if phone_key in by_phone:
            by_phone[phone_key].update(cleaned)
            report.updated += 1
            continue

        cleaned["id"] = next_id
        existing.append(cleaned)
        by_phone[phone_key] = cleaned
        next_id += 1
        report.inserted += 1

    return existing


def _replace_imported(imported: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(imported, start=1):
        cleaned = _strip_internal_fields(item)
        cleaned["id"] = idx
        out.append(cleaned)
    return out


def _validate_crm_conflicts(
    imported: List[Dict[str, str]],
    clients: List[Dict[str, Any]],
    report: ValidationReport,
) -> None:
    crm_to_phone = _build_clients_crm_index(clients)
    for item in imported:
        crm_id = _normalize_crm_id(item.get("crm_id", ""))
        if not crm_id:
            continue
        phone_key = _phone_key(item["phone"])
        existing_phone = crm_to_phone.get(crm_id)
        if existing_phone and existing_phone != phone_key:
            report.crm_conflicts_with_existing += 1
            report.issues.append(
                _issue(
                    "crm_conflict",
                    f"Конфликт CRM ID {crm_id}: в import {phone_key}, в клиентской базе {existing_phone}",
                )
            )


def validate_preview(preview_path: Path, clients_file: Optional[Path] = None) -> ValidationReport:
    imported, report = parse_preview(preview_path)
    if clients_file and clients_file.exists():
        try:
            clients = _read_json(clients_file)
        except RuntimeError as exc:
            report.issues.append(_issue("other", str(exc)))
            return report
        _validate_crm_conflicts(imported, clients, report)
    return report


def import_preview(
    preview_path: Path,
    clients_file: Path,
    mode: str = "replace",
    dry_run: bool = False,
    no_backup: bool = False,
) -> ImportReport:
    if not preview_path.exists():
        raise FileNotFoundError(f"Файл preview не найден: {preview_path}")

    imported, validation = parse_preview(preview_path)
    report = ImportReport(
        parsed=validation.parsed,
        skipped_duplicates_in_source=validation.duplicates_in_source_by_phone,
        skipped_duplicates_in_source_by_crm=validation.duplicates_in_source_by_crm,
        skipped_missing_phone=validation.skipped_missing_phone,
    )
    if not imported:
        raise RuntimeError("В исходном файле не найдено карточек для импорта")

    if mode == "replace":
        out = _replace_imported(imported)
        if clients_file.exists() and not dry_run and not no_backup:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = clients_file.with_name(f"{clients_file.name}.{ts}.bak")
            backup.write_text(clients_file.read_text(encoding="utf-8"), encoding="utf-8")
            # klienty.json несёт реальные телефоны/имена клиентов — бэкап той
            # же чувствительности не должен получить права по умолчанию
            # (0644, читаемо группой/всеми). См. logger.py/backup.py — та же
            # причина, тот же 0600.
            os.chmod(backup, 0o600)
            report.backup_path = str(backup)
        if not dry_run:
            _write_json(clients_file, out)
        return report

    try:
        existing = _read_json(clients_file)
    except RuntimeError:
        report.skipped_invalid_clients_file += 1
        if mode == "append":
            existing = []
        else:
            raise
    if mode == "append":
        max_id = max((_coerce_id(item.get("id")) for item in existing), default=0)
        crm_to_phone = _build_clients_crm_index(existing)
        for i, item in enumerate(imported, start=max_id + 1):
            report.imported += 1
            if _has_crm_conflict(item, crm_to_phone, report):
                continue
            entry = _strip_internal_fields(item)
            entry["id"] = i
            existing.append(entry)
            report.inserted += 1
        if not dry_run:
            _write_json(clients_file, existing)
        return report

    if mode == "merge":
        _merge_imported(existing, imported, report)
        if not dry_run:
            _write_json(clients_file, existing)
        return report

    raise ValueError(f"Неизвестный режим импорта: {mode}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Импорт клиентов из preview.md в klienty.json")
    parser.add_argument("preview", help="путь к файлу preview.md", type=Path)
    parser.add_argument(
        "--clients-file",
        help="путь к klienty.json (по умолчанию в корне проекта)",
        default=DEFAULT_CLIENTS_FILE,
        type=Path,
    )
    parser.add_argument(
        "--mode",
        choices=("replace", "merge", "append"),
        default="replace",
        help="replace=перезапись всего файла; merge=обновление по номеру телефона; append=добавить в конец",
    )
    parser.add_argument("--dry-run", action="store_true", help="проверить разбор, без записи")
    parser.add_argument("--no-backup", action="store_true", help="не делать бэкап при replace")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="только валидация preview: показать проблемы и конфликтные CRM ID, без записи",
    )
    parser.add_argument(
        "--validate-json",
        action="store_true",
        help="только валидация preview в JSON формате для UI/автопроверок",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not args.preview.exists():
        raise FileNotFoundError(f"Файл не найден: {args.preview}")

    if args.validate or args.validate_json:
        report = validate_preview(preview_path=args.preview, clients_file=args.clients_file)

        if args.validate_json:
            payload = _build_validation_payload(report, args.clients_file)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if payload["ok"] else 1

        print(f"Валидация: распознано карточек = {report.parsed}")
        print(f"  Пропущено без структуры: {report.skipped_no_header}")
        print(f"  Пропущено без корректного телефона: {report.skipped_missing_phone}")
        print(f"  Дубликатов телефонов в preview: {report.duplicates_in_source_by_phone}")
        print(f"  Дубликатов CRM ID в preview: {report.duplicates_in_source_by_crm}")
        print(f"  Конфликтов CRM ID с klienty.json: {report.crm_conflicts_with_existing}")

        if report.issues:
            print("  Замечания:")
            buckets = _iter_issue_groups(report.issues)
            if buckets["no_header"]:
                print("  - Не удалось распознать заголовок карточки: исправьте разметку раздела `### N. ... — #...`.")
                for issue in buckets["no_header"][:3]:
                    print(f"    · {issue}")
            if buckets["missing_phone"]:
                print("  - Нет корректного телефона:")
                for issue in buckets["missing_phone"][:3]:
                    print(f"    · {issue}")
            if buckets["duplicate_phone"]:
                print("  - Дубли по телефону в preview (будут склеены, оставлен последний):")
                for issue in buckets["duplicate_phone"][:3]:
                    print(f"    · {issue}")
            if buckets["duplicate_crm"]:
                print("  - Дубли CRM ID в preview (будут склеены, оставлен последний):")
                for issue in buckets["duplicate_crm"][:3]:
                    print(f"    · {issue}")
            if buckets["crm_conflict"]:
                print("  - Конфликты с существующей базой: CRM ID в `klienty.json` привязан к другому номеру:")
                for issue in buckets["crm_conflict"][:3]:
                    print(f"    · {issue}")
            for issue in buckets["other"][:3]:
                print(f"  - {issue}")

            if report.skipped_no_header or report.skipped_missing_phone or report.crm_conflicts_with_existing:
                print("Итого: требуется правка preview перед импортом.")
            else:
                print("Итого: критичных блокеров нет, дубли склеены автоматически.")

        if (
            report.parsed == 0
            or report.skipped_no_header > 0
            or report.skipped_missing_phone > 0
            or report.crm_conflicts_with_existing > 0
        ):
            return 1
        return 0

    report = import_preview(
        preview_path=args.preview,
        clients_file=args.clients_file,
        mode=args.mode,
        dry_run=args.dry_run,
        no_backup=args.no_backup,
    )

    prefix = "DRY-RUN: " if args.dry_run else ""
    if args.mode == "replace":
        print(
            f"{prefix}replace: parsed={report.parsed}, written={report.parsed}, "
            f"backup={report.backup_path or '—'} -> {args.clients_file}"
        )
    elif args.mode == "merge":
        print(
            f"{prefix}merge: parsed={report.parsed}, updated={report.updated}, "
            f"inserted={report.inserted}, total={report.imported}"
        )
    else:
        print(
            f"{prefix}append: parsed={report.parsed}, inserted={report.inserted}, "
            f"to={args.clients_file}"
        )

    if report.skipped_duplicates_in_source:
        print(f"Внимание: обнаружены дубли телефонов в preview: {report.skipped_duplicates_in_source}")
    if report.skipped_duplicates_in_source_by_crm:
        print(f"Внимание: обнаружены дубли CRM ID в preview: {report.skipped_duplicates_in_source_by_crm}")
    if report.skipped_invalid_clients_file:
        print("Внимание: klienty.json был повреждён и обработан как пустой (режим append).")
    if report.skipped_missing_phone:
        print(f"Пропущено без телефона: {report.skipped_missing_phone}")
    if report.skipped_crm_conflicts:
        print(f"Пропущено из-за CRM-конфликтов: {report.skipped_crm_conflicts}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
