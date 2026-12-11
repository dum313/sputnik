# -*- coding: utf-8 -*-
"""
Единый реестр всех «долгоживущих» хранилищ Джарвиса (АУДИТ-КОДА-2026-08-21.md,
DATA-03).

Раньше единственным местом, где было перечислено «что вообще нужно
бэкапить», был `TARGETS` в backup.py — плоский список путей без метаданных:
нельзя было программно спросить «что здесь обязательно», «что содержит
личные данные», «как проверить, что ЭТО восстановилось не битым». Из-за
этого список расходился с реальностью тихо: `data/архив-разговоров.jsonl`
(dialog_archive.py), `data/diary` (диктофонные заметки) и
`data/whatsapp-webhook-state.json` (дедупликация вебхука WhatsApp Cloud) в
`TARGETS` не попадали вовсе — их резервные копии никогда не делались,
и это обнаружилось только при построении этого реестра.

`backup.py` строит список файлов ИЗ этого реестра, а не наоборот — второй
независимый список означал бы, что раскол между «что реально бэкапится» и
«что должно бэкапиться» повторится снова при следующем новом хранилище.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, List, Optional

_BASE = os.path.dirname(os.path.abspath(__file__))

# Токены Google Calendar и .env намеренно НЕ в реестре: секреты доступа во
# внешние сервисы бэкапить так же, как личные данные, нельзя — компрометация
# архива бэкапа не должна означать компрометацию Google-аккаунта.
_DENY_PREFIXES = ("data/google-calendar/",)


@dataclass(frozen=True)
class DurableStore:
    name: str
    kind: str  # "sqlite" | "json" | "jsonl" | "directory" | "text"
    path: str  # имя в архиве (и, по умолчанию, путь чтения) относительно
    # корня проекта, всегда со слэшем "/"
    required: bool = False
    contains_pii: bool = False
    contains_secrets: bool = False
    # (relative_restore_root: str) -> Optional[str]: None — ок, иначе текст
    # ошибки. Вызывается на ВОССТАНОВЛЕННЫХ файлах во временной директории
    # restore-теста, никогда на рабочих данных проекта.
    restore_validator: Optional[Callable[[str], Optional[str]]] = None
    # (base: str) -> Optional[str]: если задано и возвращает непустой путь —
    # ЧИТАТЬ данные для бэкапа реально оттуда (может быть вне проекта), а не
    # из os.path.join(base, path). `base` — корень проекта ГЛАЗАМИ ВЫЗЫВАЮЩЕГО
    # (backup.py передаёт свой текущий _BASE, который тесты подменяют через
    # monkeypatch) — не константа этого модуля: тест, подменивший
    # backup._BASE на tmp_path, должен получать пустой/синтетический
    # результат, а не реальные файлы пользователя с диска. Имя в архиве/
    # manifest остаётся `path` — так восстановление кладёт содержимое в
    # предсказуемое место независимо от того, где оно жило на диске у
    # конкретного пользователя. Вернуть None, если источник не
    # сконфигурирован или уже покрыт внутренним путём проекта (иначе один и
    # тот же файл попал бы в архив дважды под разными именами).
    # АУДИТ-КОДА-2026-08-23.md, BAK-02.
    external_root: Optional[Callable[[str], Optional[str]]] = None
    note: str = ""


def resolve_source_root(store: "DurableStore", base: str) -> str:
    """Реальный путь на диске, откуда читать данные ЭТОГО хранилища.

    `base` обязателен и берётся у вызывающего (backup._BASE), а не у этого
    модуля: свой собственный `_BASE` здесь — константа модульной загрузки,
    её никто не подменяет в тестах, и функция, которая молча использовала бы
    её вместо `base`, читала бы реальные файлы проекта даже когда
    backup._BASE подменён на временный каталог."""
    if store.external_root is not None:
        external = store.external_root(base)
        if external:
            return external
    return os.path.join(base, store.path)


def _diary_notes_external_root(base: str) -> Optional[str]:
    """DIARY_NOTES_DIR из .env, если он указывает НАРУЖУ проекта.

    По умолчанию (config.py) DIARY_NOTES_DIR = data/diary/notes — это уже
    внутри записи «Дневник: аудио/видео и текстовые заметки» ниже, второй
    раз бэкапить не нужно. Но на машине, где .env переопределяет его на
    внешнее Obsidian-хранилище (ровно так, как сделано в этом проекте —
    см. note записи «Дневник: аудио/видео» выше), эти заметки не попадали
    ни в один архив вообще. АУДИТ-КОДА-2026-08-23.md, BAK-02: подтверждено
    на реальном .env этой машины, не гипотетически.

    `base` сравнивается с ТЕКУЩИМ config.DIARY_NOTES_DIR, а не с
    захардкоженным путём модуля — тесты, изолирующие DIARY_NOTES_DIR через
    переменную окружения (tests/conftest.py), должны получать «нечего
    бэкапить» (несуществующий путь), а не реальный внешний каталог."""
    import config

    configured = os.path.abspath(config.DIARY_NOTES_DIR)
    project_diary_dir = os.path.abspath(os.path.join(base, "data", "diary"))
    if configured == project_diary_dir or configured.startswith(project_diary_dir + os.sep):
        return None  # уже покрыто записью "data/diary" ниже
    if not os.path.isdir(configured):
        return None  # ничего ещё не написано — нечего бэкапить
    return configured


def _configured_source(env_name: str, *, config_name: str = "", suffix: str = ""):
    """Путь рабочего хранилища, включая явные env-переопределения.

    Не импортируем рабочие модули с побочными эффектами. Отсутствующий
    настроенный путь остаётся отсутствующим, вместо чтения старой копии
    по прежнему адресу внутри проекта.
    """
    def resolve(_base: str) -> Optional[str]:
        if config_name:
            import config
            path = getattr(config, config_name)
        else:
            path = os.environ.get(env_name)
        return os.path.abspath(os.fspath(path)) + suffix if path else None
    return resolve


def document_knowledge_dir(base: str) -> str:
    data = os.environ.get("AGENT_DATA_DIR", os.path.join(base, "data"))
    return os.path.realpath(os.environ.get("AGENT_KNOWLEDGE_DIR", os.path.join(data, "knowledge")))


def _model_preference_source(_base: str) -> str:
    import db
    from local_model_setup import preference_path
    return os.fspath(preference_path(db.DB_FILE))


def _memory_neighbor(filename: str):
    def resolve(_base: str) -> str:
        import config
        return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), filename)
    return resolve


def _first_touch_audit_source(_base: str) -> Optional[str]:
    configured = os.environ.get("FIRST_TOUCH_AUDIT_FILE", "").strip()
    if configured:
        return os.path.abspath(configured)
    store = os.environ.get("FIRST_TOUCH_STORE_FILE", "")
    if not store:
        return None
    stem = store[:-5] if store.endswith(".json") else store
    return os.path.abspath(stem + "-аудит.jsonl")


def _validate_sqlite(restore_root: str) -> Optional[str]:
    """Восстановленная база открывается, не повреждена и версия схемы —
    та, что понимает текущий код (см. db.MIGRATIONS)."""
    import os
    import sqlite3

    import db

    path = os.path.join(restore_root, "data", "jarvis.db")
    if not os.path.exists(path):
        # Отсутствие в АРХИВЕ, хотя файл существовал на диске на момент
        # бэкапа, — забота _target_missing() (сравнение с диском), а не
        # этого валидатора: он проверяет целостность ТОГО, что реально
        # восстановилось, а не полноту архива относительно диска.
        return None
    try:
        conn = sqlite3.connect(path)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return "data/jarvis.db: PRAGMA integrity_check не прошла"
            tables = {
                row[0] for row in
                conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "schema_migrations" not in tables:
                return "data/jarvis.db: нет таблицы schema_migrations"
            versions = [
                row[0] for row in
                conn.execute("SELECT version FROM schema_migrations ORDER BY version")
            ]
            known = {v for v, _ in db.MIGRATIONS}
            unsupported = [v for v in versions if v not in known]
            if unsupported:
                return (
                    f"data/jarvis.db: применены миграции {unsupported}, которых "
                    "текущий код не знает — это бэкап от более новой версии кода"
                )
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        return f"data/jarvis.db повреждена: {exc}"
    return None


def _validate_first_touch_key_consistency(restore_root: str) -> Optional[str]:
    """STOP-лист/согласия не должны пережить восстановление без ключа,
    которым посчитаны их fingerprints (АУДИТ-КОДА-2026-08-21.md, DATA-01):
    если ключ потерян или подменён, старые STOP-fingerprints тихо перестают
    совпадать, и человек, попросивший не связываться, снова станет «новым»."""
    import json
    import os

    import первое_касание as ft

    store_path = os.path.join(restore_root, "data", "первое-касание.json")
    key_path = store_path + ".key"
    check_path = store_path + ".key.check"

    if not os.path.exists(store_path):
        return None  # нечего проверять — первое касание ещё не использовалось

    with open(store_path, "r", encoding="utf-8") as stream:
        data = json.load(stream)
    has_policy_data = bool(
        data.get("suppressions") or data.get("address_suppressions")
        or data.get("consents") or data.get("processed_inbound")
        or any(
            isinstance(item, dict) and item.get("recipient_fingerprint")
            for item in data.get("records", [])
        )
    )
    if not has_policy_data:
        return None

    if not os.path.exists(key_path):
        return ("data/первое-касание.json: есть STOP-лист/согласия, но ключ "
                "подписи (.key) отсутствует в восстановленной копии")
    with open(key_path, "r", encoding="utf-8") as stream:
        key_value = stream.read().strip()
    if not os.path.exists(check_path):
        return None  # контрольного файла могло не быть ещё до этой правки

    with open(check_path, "r", encoding="utf-8") as stream:
        expected_check = stream.read().strip()
    if expected_check and ft._key_check_value(key_value) != expected_check:
        return ("data/первое-касание.json.key: ключ не совпадает с "
                "контрольным значением — похоже на восстановление не того "
                "ключа, старые STOP-fingerprints перестанут совпадать")
    return None


REGISTRY: List[DurableStore] = [
    DurableStore(
        name="Клиенты, задачи, финансы (SQLite)",
        kind="sqlite",
        path="data/jarvis.db",
        required=True,
        contains_pii=True,
        restore_validator=_validate_sqlite,
        note="Снимок делается через sqlite3 backup API (_sqlite_snapshot), "
             "не сырым копированием файла — WAL-режим держит недавние "
             "транзакции в отдельном -wal, который сырая копия могла бы "
             "пропустить.",
    ),
    DurableStore(
        name="Выбор локальной модели", kind="json",
        path="data/local.nosync/jarvis.db.model.json", contains_pii=True,
        external_root=_model_preference_source,
    ),
    DurableStore(
        name="Первое касание: очередь и STOP-лист",
        kind="json", path="data/первое-касание.json",
        required=True, contains_pii=True,
        external_root=_configured_source("FIRST_TOUCH_STORE_FILE"),
        restore_validator=_validate_first_touch_key_consistency,
    ),
    DurableStore(
        name="Первое касание: ключ подписи fingerprints",
        kind="text", path="data/первое-касание.json.key",
        required=True, contains_secrets=True,
        external_root=_configured_source("FIRST_TOUCH_STORE_FILE", suffix=".key"),
    ),
    DurableStore(
        name="Первое касание: контрольное значение ключа",
        kind="text", path="data/первое-касание.json.key.check",
        required=True,
        external_root=_configured_source("FIRST_TOUCH_STORE_FILE", suffix=".key.check"),
    ),
    DurableStore(
        name="Первое касание: журнал аудита",
        kind="jsonl", path="data/первое-касание-аудит.jsonl",
        contains_pii=True,
        external_root=_first_touch_audit_source,
    ),
    DurableStore(
        name="Архив разговоров (весь диалог с Джарвисом)",
        kind="jsonl", path="data/архив-разговоров.jsonl",
        contains_pii=True,
        external_root=_configured_source("DIALOG_ARCHIVE_FILE"),
        note="До этого реестра отсутствовал в TARGETS backup.py — "
             "не бэкапился вовсе.",
    ),
    DurableStore(
        name="Дневник: аудио/видео и текстовые заметки",
        kind="directory", path="data/diary",
        contains_pii=True,
        note="До этого реестра отсутствовал в TARGETS backup.py.",
    ),
    DurableStore(
        name="Дневник: текстовые заметки вне проекта (DIARY_NOTES_DIR)",
        kind="directory", path="data/дневник-заметки-внешние",
        contains_pii=True,
        external_root=_diary_notes_external_root,
        note="АУДИТ-КОДА-2026-08-23.md, BAK-02: если .env переопределяет "
             "DIARY_NOTES_DIR на путь вне проекта (у этой машины — так и "
             "есть), записи выше 'data/diary' его не видят. Читается "
             "динамически из config.DIARY_NOTES_DIR при каждом бэкапе — "
             "нет отдельного места, где это можно снова забыть завести.",
    ),
    DurableStore(
        name="Разговоры с клиентами: входящие и расшифровки",
        kind="directory", path="data/разговоры",
        contains_pii=True,
        external_root=_configured_source("CONVERSATIONS_DIR"),
        note="АУДИТ-КОДА-2026-08-23.md, BAK-01: раньше запись покрывала "
             "только подпапку расшифровки/ — сырые записи, ещё не "
             "обработанные (лежат прямо в data/разговоры до переноса в "
             "расшифровки/), в архив не попадали вовсе. Родительская папка "
             "нерекурсивно расширена до самой data/разговоры; отдельная "
             "запись на .обработано.json ниже остаётся — точечные .-файлы "
             "обход директорий пропускает.",
    ),
    DurableStore(
        name="Разговоры с клиентами: что уже обработано",
        kind="json", path="data/разговоры/.обработано.json",
    ),
    DurableStore(
        name="Граф знаний, память, черновики навыков",
        kind="directory", path="data/knowledge",
        contains_pii=True,
        note="Личная память (config.PERSONAL_MEMORY_FILE) и индекс дневника "
             "(diary-index.json) по умолчанию лежат здесь же.",
    ),
    DurableStore(
        name="WhatsApp Cloud: состояние вебхука",
        kind="json", path="data/whatsapp-webhook-state.json",
        note="Дедупликация входящих и подтверждение верификации вебхука. "
             "До этого реестра отсутствовал в TARGETS backup.py — без него "
             "восстановление могло бы заново обрабатывать уже отвеченные "
             "входящие. Не PII: только служебные токены/метки, не текст "
             "сообщений.",
    ),
    DurableStore(
        name="Диспетчер дня: состояние и дедупликация уведомлений",
        kind="json", path="data/day_dispatcher_state.json",
        external_root=_configured_source("DAY_DISPATCHER_STATE_FILE"),
    ),
    DurableStore(
        name="Диспетчер дня: настройки",
        kind="json", path="data/day_dispatcher_settings.json",
        external_root=_configured_source("DAY_DISPATCHER_SETTINGS_FILE"),
    ),
    DurableStore(
        name="Журнал действий",
        kind="jsonl", path="data/история-действий.jsonl",
    ),
    DurableStore(
        name="Клиенты (легаси JSON, до перехода на SQLite)",
        kind="json", path="klienty.json", contains_pii=True,
        external_root=_configured_source("CLIENTS_FILE"),
        note="Больше не источник истины (см. repo_clients.py), но модули "
             "self_test.py/app.py всё ещё на него ссылаются как на "
             "легаси-путь — бэкапится, пока не удалён из кода.",
    ),
    DurableStore(name="Объекты недвижимости (легаси)", kind="json", path="objekty.json",
                 external_root=_configured_source("OBJ_FILE")),
    DurableStore(name="Диалоговая память агента", kind="json", path="dialog.json", contains_pii=True,
                 external_root=_configured_source("DIALOG_FILE", config_name="DIALOG_FILE")),
    DurableStore(name="Личная память агента (легаси JSON)", kind="json", path="pamyat.json", contains_pii=True,
                 external_root=_configured_source("PAMYAT_FILE", config_name="PAMYAT_FILE")),
    DurableStore(name="История чата UI", kind="json", path="chat_history.json", contains_pii=True,
                 external_root=_configured_source("CHAT_FILE")),
    DurableStore(name="Бюджет и покупки", kind="json", path="data/finance.json"),
    DurableStore(name="Список покупок", kind="json", path="data/покупки.json"),
    DurableStore(name="Задачи (легаси JSON)", kind="json", path="data/задачи.json"),
    DurableStore(name="Сообщения, ожидающие отправки", kind="directory", path="data/мои-сообщения",
                 external_root=_configured_source("STYLE_EXAMPLES_DIR")),
    DurableStore(name="Навыки и черновики", kind="directory", path="skills",
                 contains_pii=True,
                 external_root=_configured_source("SKILLS_DIR", config_name="SKILLS_DIR")),
    DurableStore(name="Постоянный контекст владельца", kind="text", path="Контекст.md",
                 contains_pii=True,
                 external_root=_configured_source("CONTEXT_FILE", config_name="CONTEXT_FILE")),
    DurableStore(name="Личная память", kind="text", path="data/knowledge/личная-память.md",
                 contains_pii=True,
                 external_root=_configured_source("PERSONAL_MEMORY_FILE", config_name="PERSONAL_MEMORY_FILE")),
    DurableStore(name="Выбранная папка поиска", kind="json", path="data/knowledge/document-source.json",
                 contains_pii=True,
                 external_root=lambda base: os.path.join(document_knowledge_dir(base), "document-source.json")),
    # Это известные собственные файлы Джарвиса, а не вся родительская папка
    # PERSONAL_MEMORY_FILE: она может содержать другие документы владельца.
    *[DurableStore(name=f"Память: {filename}", kind=kind,
                   path=f"data/knowledge/{filename}", contains_pii=True,
                   external_root=_memory_neighbor(filename))
      for filename, kind in (
          ("граф.json", "json"), ("граф-история.jsonl", "jsonl"),
          ("опыт.jsonl", "jsonl"), ("обучение.json", "json"),
          ("стиль.md", "text"), ("diary-index.json", "json"),
      )],
    DurableStore(name="Цены и источники", kind="json", path="data/knowledge/цены.json",
                 external_root=_configured_source("PRICES_FILE")),
    DurableStore(name="Ручные ссылки ЖК", kind="text", path="data/knowledge/ссылки-жк.txt",
                 external_root=_configured_source("PRICES_LINKS_FILE")),
    DurableStore(name="Справка об истории чата", kind="json", path="data/сжатая-история.json",
                 contains_pii=True, external_root=_configured_source("CHAT_SUMMARY_FILE")),
]


def sqlite_stores() -> List[DurableStore]:
    return [store for store in REGISTRY if store.kind == "sqlite"]


def file_and_directory_stores() -> List[DurableStore]:
    """Всё, что backup.py копирует обычным чтением файлов (не через
    sqlite3 backup API) — то есть весь реестр, кроме SQLite."""
    return [store for store in REGISTRY if store.kind != "sqlite"]


def required_stores() -> List[DurableStore]:
    return [store for store in REGISTRY if store.required]


def is_denied(relative_path: str) -> bool:
    return relative_path.startswith(_DENY_PREFIXES)
