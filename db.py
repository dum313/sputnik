# -*- coding: utf-8 -*-
"""
SQLite-фундамент: одна локальная база, WAL, транзакции, миграции.

Почему SQLite вместо JSON-файлов (АУДИТ-КОДА-2026-08-21.md, DATA-02): лок в
storage.py — обычный `threading.RLock`, то есть process-local. Разные
процессы (веб, планировщик, WhatsApp-relay, CLI-импортёры) читают одну и ту
же версию файла и по очереди атомарно её заменяют — 4 процесса по 100
инкрементов дали 114 вместо 400. SQLite в WAL-режиме даёт настоящие
межпроцессные транзакции штатно, без собственного протокола блокировок.

Почему не ORM: локальный single-user продукт с десятком таблиц не нуждается
в абстракции поверх SQL — её пришлось бы изучать, чтобы читать код. Прямой
SQL в repo_*.py проще писать, проще мигрировать и не добавляет зависимость.

Миграции пронумерованы одним общим списком (не по таблице на файл): SQLite
хранит одну `schema_migrations`, и порядок применения должен быть глобальным,
иначе таблица из миграции 3 может создаться раньше внешнего ключа из
миграции 2 при добавлении новых модулей в будущем.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Iterator

_BASE = os.path.dirname(os.path.abspath(__file__))
# АУДИТ-КОДА-2026-08-23.md, SQL-01: data/ живёт внутри проекта, а сам проект
# — в обычной (не .nosync) папке iCloud Drive. WAL-режим держит недавние
# транзакции в отдельном -wal файле до чекпоинта; на iCloud-синхронизируемом
# пути это тот же риск, что CLAUDE.md уже описывает для .venv/.venv.nosync —
# синхронизация или "Оптимизация хранилища" может задеть файл посреди
# записи. data/local.nosync — тот же приём: суффикс .nosync заставляет
# iCloud пропускать путь целиком, независимо от глубины вложенности.
DB_FILE = os.environ.get(
    "JARVIS_DB_FILE", os.path.join(_BASE, "data", "local.nosync", "jarvis.db")
)

_local = threading.local()


class SchemaError(RuntimeError):
    """База повреждена или её схема новее, чем понимает этот код."""


# Каждая миграция — атомарный шаг. `executescript` сам оборачивает несколько
# statements транзакцией достаточно, но мы всё равно применяем миграции
# внутри своей транзакции (см. _apply_migration), чтобы упавшая на середине
# миграция не отметилась как применённая.
MIGRATIONS: list[tuple[int, str]] = [
    (1, """
        CREATE TABLE clients (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            name            TEXT NOT NULL DEFAULT '',
            phone           TEXT NOT NULL DEFAULT '',
            phone_norm      TEXT NOT NULL DEFAULT '',
            wants           TEXT NOT NULL DEFAULT '',
            stage           TEXT NOT NULL DEFAULT 'Новый',
            nextcall        TEXT NOT NULL DEFAULT '',
            note            TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            deleted_at      TEXT,
            version         INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX idx_clients_phone_norm ON clients(phone_norm)
            WHERE deleted_at IS NULL;
        CREATE INDEX idx_clients_stage ON clients(stage)
            WHERE deleted_at IS NULL;
    """),
    (2, """
        CREATE TABLE tasks (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            text            TEXT NOT NULL,
            due             TEXT,
            done            INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
            notified        INTEGER NOT NULL DEFAULT 0 CHECK (notified IN (0, 1)),
            created_at      TEXT NOT NULL,
            completed_at    TEXT,
            updated_at      TEXT NOT NULL,
            version         INTEGER NOT NULL DEFAULT 0,
            CHECK ((done = 1) = (completed_at IS NOT NULL))
        );
        CREATE INDEX idx_tasks_due ON tasks(done, due);

        -- Активность задач (снуз/выполнение/перенос) — раньше писалась в
        -- day_dispatcher_state.json ВТОРЫМ, отдельным mutate_json-вызовом
        -- после изменения задачи: crash между ними терял событие или менял
        -- задачу без следа (АУДИТ-КОДА-2026-08-21.md, BIZ-04). Теперь пишется
        -- в той же SQL-транзакции, что и сама задача.
        CREATE TABLE task_activity (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id         INTEGER,
            kind            TEXT NOT NULL,
            at              TEXT NOT NULL,
            data_json       TEXT
        );
        CREATE INDEX idx_task_activity_at ON task_activity(at DESC);
    """),
    (3, """
        -- Деньги — только целые копейки, никогда float (АУДИТ-КОДА-2026-08-21.md,
        -- BIZ-05). amount_kopecks > 0 — направление кодирует kind, не знак.
        CREATE TABLE finance_transactions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT NOT NULL,
            amount_kopecks  INTEGER NOT NULL CHECK (amount_kopecks > 0),
            kind            TEXT NOT NULL CHECK (kind IN ('income', 'expense')),
            category        TEXT NOT NULL DEFAULT 'прочее',
            note            TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL,
            -- Исправление ошибочной записи — новая проводка встречным kind,
            -- а не тихое изменение/удаление истории.
            reverses_id     INTEGER REFERENCES finance_transactions(id),
            reversed_by_id  INTEGER REFERENCES finance_transactions(id)
        );
        CREATE INDEX idx_finance_date ON finance_transactions(date);

        CREATE TABLE finance_budgets (
            category        TEXT PRIMARY KEY,
            limit_kopecks   INTEGER NOT NULL CHECK (limit_kopecks > 0)
        );

        CREATE TABLE shopping_items (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            item            TEXT NOT NULL,
            done            INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
            created_at      TEXT NOT NULL
        );
    """),
    (4, """
        -- Честная очередь для группы «сверка» в call_list.py
        -- (АУДИТ-КОДА-2026-08-21.md, BIZ-03): раньше каждый день брались
        -- первые N клиентов статически отсортированного списка — 59 из 61
        -- никогда не доходили до обзвона. Теперь при каждом попадании в
        -- лист клиент отмечается здесь, и следующий раз выбираются те, кого
        -- не показывали дольше всех (round-robin, а не голова списка).
        CREATE TABLE call_list_shown (
            client_id       INTEGER PRIMARY KEY,
            last_shown_at   TEXT NOT NULL
        );
    """),
    (5, """
        -- Цены ЖК: одна строка на (проект, тип комнатности), а не одно
        -- число «квартира_от» на весь ЖК (АУДИТ-КОДА-2026-08-21.md, BIZ-01/02).
        -- amount_kopecks/source/observed_at — last-known-good; неудачная
        -- попытка обновления (record_price_failure в repo_prices.py) их не
        -- трогает вообще, только refresh_attempted_at/refresh_status/error_code.
        -- room_type — закрытый список канонических значений, не свободная
        -- строка: подстановка цены studio под запрос "2-комн" структурно
        -- невозможна, потому что studio и two_room — разные строки таблицы.
        CREATE TABLE price_observations (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id              TEXT NOT NULL,
            developer               TEXT NOT NULL DEFAULT '',
            room_type               TEXT NOT NULL CHECK (room_type IN (
                                         'any', 'per_meter', 'studio',
                                         'one_room', 'two_room', 'three_room',
                                         'four_room', 'five_room',
                                         'euro_two', 'euro_three'
                                     )),
            amount_kopecks          INTEGER CHECK (amount_kopecks IS NULL OR amount_kopecks > 0),
            source                  TEXT NOT NULL DEFAULT '',
            observed_at             TEXT,
            refresh_attempted_at    TEXT NOT NULL,
            refresh_status          TEXT NOT NULL CHECK (refresh_status IN
                                         ('ok', 'stale', 'unavailable', 'parse_error')),
            error_code               TEXT NOT NULL DEFAULT '',
            UNIQUE(project_id, room_type)
        );
        CREATE INDEX idx_price_observations_lookup
            ON price_observations(project_id, room_type, observed_at);
    """),
    (6, """
        -- Постоянный профиль характера (personality.py). Одна строка
        -- (id=1, PK-CHECK защищает от второй) — это не переключаемые между
        -- собой профили, а один персистентный набор черт человека, который
        -- их настроил. `mode` — режим последнего использования в браузерном
        -- UI, а не хранимый набор черт на каждый режим: сами черты для
        -- SALES_CLIENT и то же для PLANNING одни и те же, режим только
        -- накладывает ограничения при сборке промпта (personality.py,
        -- MODE_CONSTRAINTS) — приоритет режима выше личных черт.
        CREATE TABLE personality_profile (
            id                  INTEGER PRIMARY KEY CHECK (id = 1),
            mode                TEXT NOT NULL DEFAULT 'PERSONAL' CHECK (mode IN (
                                     'PERSONAL', 'PLANNING', 'FINANCE',
                                     'STRATEGY', 'ENGINEERING', 'SALES_CLIENT'
                                 )),
            ambition            REAL NOT NULL DEFAULT 0.5 CHECK (ambition BETWEEN 0.0 AND 1.0),
            first_principles    REAL NOT NULL DEFAULT 0.5 CHECK (first_principles BETWEEN 0.0 AND 1.0),
            systems_thinking    REAL NOT NULL DEFAULT 0.5 CHECK (systems_thinking BETWEEN 0.0 AND 1.0),
            initiative          REAL NOT NULL DEFAULT 0.5 CHECK (initiative BETWEEN 0.0 AND 1.0),
            directness          REAL NOT NULL DEFAULT 0.6 CHECK (directness BETWEEN 0.0 AND 1.0),
            challenge_user      REAL NOT NULL DEFAULT 0.4 CHECK (challenge_user BETWEEN 0.0 AND 1.0),
            discipline          REAL NOT NULL DEFAULT 0.6 CHECK (discipline BETWEEN 0.0 AND 1.0),
            automation_bias     REAL NOT NULL DEFAULT 0.5 CHECK (automation_bias BETWEEN 0.0 AND 1.0),
            humor               REAL NOT NULL DEFAULT 0.3 CHECK (humor BETWEEN 0.0 AND 1.0),
            irony               REAL NOT NULL DEFAULT 0.2 CHECK (irony BETWEEN 0.0 AND 1.0),
            risk_tolerance      REAL NOT NULL DEFAULT 0.4 CHECK (risk_tolerance BETWEEN 0.0 AND 1.0),
            verbosity           REAL NOT NULL DEFAULT 0.4 CHECK (verbosity BETWEEN 0.0 AND 1.0),
            updated_at          TEXT NOT NULL
        );
    """),
    (7, """
        -- Транзакционный outbox (АУДИТ-КОДА-2026-08-21.md, REL-04): раньше
        -- "первое касание" переводило запись в SENDING, звало провайдера и
        -- писало SENT/HELD одним прямым вызовом (первое_касание.execute_send) —
        -- крэш между HTTP-ответом провайдера и записью локального состояния
        -- оставлял запись зависшей в SENDING без пути восстановления.
        -- Здесь claim (PENDING->SENDING с лизом) и сам вызов провайдера —
        -- разные шаги, разделённые worker'ом (outbox_worker.py), и любой
        -- незавершённый лиз обрабатывается через outbox_attempts (см. ниже),
        -- а не переводится обратно в PENDING вслепую.
        CREATE TABLE outbox (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            kind                TEXT NOT NULL,
            aggregate_type      TEXT NOT NULL DEFAULT '',
            aggregate_id        TEXT NOT NULL DEFAULT '',
            idempotency_key     TEXT NOT NULL UNIQUE,
            payload_json        TEXT NOT NULL CHECK (json_valid(payload_json)),
            state               TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN (
                                     'PENDING', 'SENDING', 'SENT', 'HELD',
                                     'FAILED', 'CANCELLED'
                                 )),
            attempts            INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            available_at        TEXT NOT NULL,
            lease_owner         TEXT,
            lease_until         TEXT,
            provider_id         TEXT,
            last_error_code     TEXT NOT NULL DEFAULT '',
            last_error_summary  TEXT NOT NULL DEFAULT '',
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL,
            sent_at             TEXT,
            -- sent_at разрешён только для SENT (см. REPORT §REL-04).
            CHECK ((sent_at IS NULL) = (state != 'SENT'))
        );
        -- provider_id не должен молча связаться с двумя разными строками —
        -- частичный индекс: NULL (ещё не отправляли) не участвует в UNIQUE.
        CREATE UNIQUE INDEX idx_outbox_provider_id ON outbox(provider_id)
            WHERE provider_id IS NOT NULL;
        CREATE INDEX idx_outbox_state_available ON outbox(state, available_at);
        CREATE INDEX idx_outbox_lease_until ON outbox(lease_until);
        CREATE INDEX idx_outbox_aggregate ON outbox(aggregate_type, aggregate_id);
        CREATE INDEX idx_outbox_created_at ON outbox(created_at);

        -- Журнал попыток — append-only, без секретов (см. REPORT §5): нужен,
        -- чтобы reconciler мог отличить "лиз истёк, а provider.send() ни разу
        -- не вызывался" (безопасный reclaim в PENDING) от "вызывался, но
        -- результат неизвестен" (обязан остаться/стать HELD).
        CREATE TABLE outbox_attempts (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            outbox_id           INTEGER NOT NULL REFERENCES outbox(id),
            attempt_no          INTEGER NOT NULL,
            started_at          TEXT NOT NULL,
            finished_at         TEXT,
            result              TEXT CHECK (result IS NULL OR result IN (
                                     'CONFIRMED_SENT', 'RETRYABLE_FAILURE',
                                     'PERMANENT_FAILURE', 'UNKNOWN'
                                 )),
            provider_id         TEXT,
            error_code          TEXT NOT NULL DEFAULT '',
            safe_error_summary  TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX idx_outbox_attempts_outbox_id ON outbox_attempts(outbox_id);
    """),
    (8, """
        -- Общий workflow-фундамент для дневника и разговоров с клиентами
        -- (АУДИТ-КОДА-2026-08-21.md, REL-02/REL-03). Раньше "обработано"
        -- ставилось диневником ДО извлечения памяти/графа/задач (провал
        -- одного из них терялся молча и не повторялся) и разговорами уже
        -- ПОСЛЕ всех шагов, но идентичность разговора была именем файла —
        -- два файла с одинаковым stem затирали друг друга. Здесь run
        -- COMMITTED ставится только когда все обязательные шаги DONE,
        -- source_id — не пользовательское имя файла (в conversations это
        -- UUID, в diary — content-hash, который там и был фактической
        -- идентичностью и раньше).
        CREATE TABLE workflow_runs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            kind                TEXT NOT NULL,
            source_id           TEXT NOT NULL,
            content_hash        TEXT NOT NULL,
            state               TEXT NOT NULL DEFAULT 'RECEIVED' CHECK (state IN (
                                     'RECEIVED', 'PROCESSING', 'COMMITTED',
                                     'FAILED', 'HELD'
                                 )),
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL,
            committed_at        TEXT,
            last_error_code     TEXT NOT NULL DEFAULT '',
            last_error_summary  TEXT NOT NULL DEFAULT '',
            -- committed_at разрешён только для COMMITTED.
            CHECK ((committed_at IS NULL) = (state != 'COMMITTED')),
            UNIQUE(kind, source_id)
        );
        CREATE INDEX idx_workflow_runs_state ON workflow_runs(kind, state);
        CREATE INDEX idx_workflow_runs_content_hash ON workflow_runs(kind, content_hash);

        CREATE TABLE workflow_steps (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id              INTEGER NOT NULL REFERENCES workflow_runs(id),
            step_name           TEXT NOT NULL,
            state               TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN (
                                     'PENDING', 'RUNNING', 'DONE', 'FAILED', 'SKIPPED'
                                 )),
            attempts            INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            started_at          TEXT,
            completed_at        TEXT,
            output_ref          TEXT,
            last_error_code     TEXT NOT NULL DEFAULT '',
            last_error_summary  TEXT NOT NULL DEFAULT '',
            UNIQUE(run_id, step_name)
        );
        CREATE INDEX idx_workflow_steps_run_id ON workflow_steps(run_id);
    """),
    (9, """
        -- classification — ОТДЕЛЬНАЯ ось от state (АУДИТ REL-03, conversations.py).
        -- state отвечает "шаг выполнился без падения" (PENDING/RUNNING/DONE/
        -- FAILED/SKIPPED), а classification — "результат LLM был осмысленным"
        -- (SUCCESS/PARTIAL/FAILED/INVALID_JSON/TIMEOUT). Шаг "analyze" может
        -- быть state=DONE с classification=INVALID_JSON одновременно — модель
        -- ответила без исключения, но её JSON оказался мусором; {} от модели
        -- никогда не считается SUCCESS. Закрытый enum по тому же принципу,
        -- что и price_observations.refresh_status (миграция 5) — структурно
        -- невозможна опечатка вместо одного из известных исходов.
        ALTER TABLE workflow_steps ADD COLUMN classification TEXT NOT NULL DEFAULT ''
            CHECK (classification = '' OR classification IN (
                'SUCCESS', 'PARTIAL', 'FAILED', 'INVALID_JSON', 'TIMEOUT'
            ));
    """),
    (10, """
        -- Ручное разрешение HELD-записей outbox — типизированный аудит-трейл
        -- (АУДИТ-КОДА-2026-08-21.md, REL-04, ручной путь). НЕ переиспользует
        -- outbox_attempts: это не попытка вызова провайдера, а решение
        -- человека, принятое ВНЕ системы (например, увидел сообщение в
        -- WhatsApp своими глазами). provider_id здесь может быть NULL —
        -- намеренно: синтетический/выдуманный provider_id не пишется никогда
        -- (owner явно попросил не изобретать заведомо фиктивные значения).
        CREATE TABLE outbox_resolutions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            outbox_id       INTEGER NOT NULL REFERENCES outbox(id),
            resolution_kind TEXT NOT NULL CHECK (resolution_kind IN (
                                 'MANUAL_CONFIRMED', 'MANUAL_CANCELLED'
                             )),
            provider_id     TEXT,
            note            TEXT NOT NULL DEFAULT '',
            resolved_at     TEXT NOT NULL,
            resolved_by     TEXT NOT NULL DEFAULT 'local_owner'
        );
        CREATE INDEX idx_outbox_resolutions_outbox_id ON outbox_resolutions(outbox_id);
    """),
    (11, """
        -- Командный центр (JARVIS COMMAND CENTER, Phase 2/3): личные цели с
        -- измеримым прогрессом (взнос ПВ, вес, число сделок...) — раньше в
        -- проекте не было ни одной сущности "цель с числовым target и
        -- current" (см. АУДИТ-КОДА-2026-08-23.md, консолидированный список
        -- пробелов: "нет объекта цели нигде"). target_value/current_value —
        -- REAL, а не kopecks: цель не обязана быть деньгами (finance_budgets
        -- уже покрывает месячный лимит по категории — это отдельная от
        -- накопительной цели с дедлайном сущность).
        CREATE TABLE goals (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            title           TEXT NOT NULL,
            category        TEXT NOT NULL DEFAULT 'личное',
            target_value    REAL NOT NULL CHECK (target_value > 0),
            current_value   REAL NOT NULL DEFAULT 0 CHECK (current_value >= 0),
            unit            TEXT NOT NULL DEFAULT '',
            deadline        TEXT,
            status          TEXT NOT NULL DEFAULT 'active'
                                CHECK (status IN ('active', 'done', 'archived')),
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL
        );
        CREATE INDEX idx_goals_status ON goals(status);
    """),
    (12, """
        -- SQLite REAL affinity сама по себе принимает TEXT. Пересоздаём
        -- новую таблицу целей с явным typeof-инвариантом: некорректный
        -- импорт не должен уронить весь /api/goals при следующем чтении.
        CREATE TABLE goals_v12 (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            title           TEXT NOT NULL,
            category        TEXT NOT NULL DEFAULT 'личное',
            target_value    REAL NOT NULL CHECK (
                                typeof(target_value) IN ('integer', 'real')
                                AND target_value > 0
                            ),
            current_value   REAL NOT NULL DEFAULT 0 CHECK (
                                typeof(current_value) IN ('integer', 'real')
                                AND current_value >= 0
                            ),
            unit            TEXT NOT NULL DEFAULT '',
            deadline        TEXT,
            status          TEXT NOT NULL DEFAULT 'active'
                                CHECK (status IN ('active', 'done', 'archived')),
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL
        );
        INSERT INTO goals_v12
            (id, title, category, target_value, current_value, unit,
             deadline, status, created_at, updated_at)
        SELECT id, title, category, target_value, current_value, unit,
               deadline, status, created_at, updated_at
        FROM goals;
        DROP INDEX idx_goals_status;
        DROP TABLE goals;
        ALTER TABLE goals_v12 RENAME TO goals;
        CREATE INDEX idx_goals_status ON goals(status);

        -- Оба поля участвуют в range-запросе тренда выполнения.
        CREATE INDEX idx_task_activity_kind_at ON task_activity(kind, at);
    """),
    (13, """
        CREATE TABLE task_creation_requests (
            request_id      TEXT PRIMARY KEY NOT NULL,
            payload_hash    TEXT NOT NULL,
            task_id         INTEGER REFERENCES tasks(id) ON DELETE SET NULL
        );
        CREATE INDEX idx_task_creation_requests_task ON task_creation_requests(task_id);
    """),
    (14, """
        CREATE INDEX idx_tasks_completed_at ON tasks(done, completed_at) WHERE done = 1;
        CREATE INDEX idx_task_completion_events ON task_activity(task_id)
            WHERE kind IN ('task_completed', 'task_completed_bulk');
    """),
    (15, """
        CREATE TABLE pledge_tracking (
            source_key      TEXT PRIMARY KEY NOT NULL,
            task_id         INTEGER UNIQUE REFERENCES tasks(id) ON DELETE SET NULL,
            received        INTEGER NOT NULL DEFAULT 0 CHECK (received IN (0, 1)),
            revision        INTEGER NOT NULL DEFAULT 0
        );
    """),
    (16, """
        CREATE TABLE capture_sources (
            task_id    INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
            selection  TEXT NOT NULL,
            source_url TEXT NOT NULL
        );
    """),
    (17, """
        CREATE TABLE meeting_projects (
            calendar_source TEXT NOT NULL,
            event_key TEXT NOT NULL,
            project TEXT NOT NULL,
            folder_scope TEXT NOT NULL,
            PRIMARY KEY(calendar_source, event_key)
        );
    """),
]

# АУДИТ-КОДА-2026-08-23.md, SQL-03: раньше copy-paste ошибка (два шага с
# одинаковым version) молча делала вторую миграцию no-op — `applied` в
# _ensure_schema хранит версии как множество, "version in applied" совпал бы
# уже после первой из пары, и вторая миграция никогда бы не выполнилась, без
# единого предупреждения. Падаем при импорте модуля, а не в рантайме на
# случайной установке.
def _assert_no_duplicate_migration_versions(migrations: list[tuple[int, str]]) -> None:
    versions = [version for version, _ in migrations]
    if len(versions) != len(set(versions)):
        duplicates = sorted({v for v in versions if versions.count(v) > 1})
        raise AssertionError(f"MIGRATIONS содержит повторяющиеся version: {duplicates}")


_assert_no_duplicate_migration_versions(MIGRATIONS)


def _retry_on_lock(func, *, what: str, max_attempts: int = 10):
    """Повторить func() при транзиентном sqlite3.OperationalError (лок).
    Найдено вживую 24.08.2026 тестом с двумя реальными потоками: переход
    свежего файла БД в WAL-режим (PRAGMA journal_mode = WAL) сам по себе
    требует эксклюзивного доступа на момент создания -wal/-shm — если два
    потока ОБА впервые открывают connect() на новый файл одновременно,
    один получает "database is locked" здесь же, до PRAGMA busy_timeout
    (тот применяется только со следующей строки, курица и яйцо). На
    существующей (уже WAL) базе это окно намного уже — поэтому раньше не
    проявлялось: реальный сервер эту гонку не ловил, но новый временный
    файл в тесте ловит почти всегда."""
    for attempt in range(1, max_attempts + 1):
        try:
            func()
            return
        except sqlite3.OperationalError as exc:
            if attempt == max_attempts:
                raise SchemaError(f"{what}: не удалось после {max_attempts} попыток: {exc}") from exc
            time.sleep(min(0.5, 0.02 * attempt))


def _configure(conn: sqlite3.Connection) -> None:
    _retry_on_lock(lambda: conn.execute("PRAGMA journal_mode = WAL"), what="переход в WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.row_factory = sqlite3.Row


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     INTEGER PRIMARY KEY,
            applied_at  TEXT NOT NULL
        )
    """)
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    known = {version for version, _sql in MIGRATIONS}
    unknown = sorted(applied - known)
    if unknown:
        raise SchemaError(
            "Схема базы новее этого кода; неизвестные миграции: "
            + ", ".join(map(str, unknown))
        )
    for version, sql in MIGRATIONS:
        if version in applied:
            continue
        _apply_migration(conn, version, sql)


def _apply_migration(
    conn: sqlite3.Connection, version: int, sql: str, *, max_attempts: int = 10,
) -> None:
    """Гонка между потоками (обнаружена вживую 24.08.2026 при добавлении
    миграции 11: `goals`): каждый поток открывает СВОЁ соединение
    (connect()), и `applied` в _ensure_schema читается ДО захвата лока.
    Если два потока одновременно видят одну и ту же версию как
    неприменённую, наблюдалось два разных живых сбоя:
    1) BEGIN IMMEDIATE у проигравшего потока сам по себе кидает
       "database is locked" — PRAGMA busy_timeout не спасает это конкретное
       DDL-ожидание в WAL-режиме на практике (воспроизведено тестом с двумя
       реальными потоками, не гипотеза). Лечится ручным retry с бэкоффом.
    2) Если BEGIN IMMEDIATE всё же прошёл (лок получен вторым, после
       первого), проигравший поток по-прежнему думает, что version не
       применена, и повторно выполняет CREATE TABLE без IF NOT EXISTS
       поверх уже созданной первым потоком таблицы → "table X already
       exists" (воспроизведено реальным вторым потоком-планировщиком ровно
       через минуту после старта сервера). Лечится повторной проверкой
       schema_migrations сразу после захвата лока."""
    for attempt in range(1, max_attempts + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if attempt == max_attempts:
                raise SchemaError(
                    f"Миграция {version}: не удалось захватить лок после "
                    f"{max_attempts} попыток: {exc}"
                ) from exc
            time.sleep(min(0.5, 0.02 * attempt))
            continue

        try:
            if version in {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}:
                conn.execute("COMMIT")
                return
            # Не executescript(): оно само делает implicit COMMIT перед
            # запуском, что обрывает наш BEGIN IMMEDIATE и ломает атомарность
            # (проверено — «cannot commit, no transaction is active» на
            # следующей строке). Поэтому statement'ы выполняются по одному
            # внутри собственноручно управляемой транзакции.
            #
            # Комментарии (-- ...) вырезаются целыми строками ДО split(";") —
            # без этого «;» внутри текста комментария (обычная пунктуация:
            # «...last-known-good; неудачная...») разрывает statement пополам
            # и SQLite получает на вход середину русского предложения как SQL
            # (проверено — «near "неудачная": syntax error»).
            code_only = "\n".join(
                line for line in sql.splitlines()
                if not line.strip().startswith("--")
            )
            for statement in filter(None, (s.strip() for s in code_only.split(";"))):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
            conn.execute("COMMIT")
            return
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            raise SchemaError(f"Миграция {version} не применилась: {exc}") from exc


def connect() -> sqlite3.Connection:
    """Новое соединение. SQLite-соединения нельзя шарить между потоками —
    каждый вызывающий поток получает своё через get_connection()."""
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    try:
        conn = sqlite3.connect(DB_FILE, timeout=5.0, isolation_level=None)
    except sqlite3.OperationalError as exc:
        raise SchemaError(f"Не удалось открыть базу {DB_FILE}: {exc}") from exc
    try:
        _configure(conn)
        _ensure_schema(conn)
    except Exception:
        conn.close()
        raise
    return conn


def get_connection() -> sqlite3.Connection:
    """Одно соединение на поток — недорого переиспользовать между вызовами
    repo_*.py в рамках одного потока (веб-запроса, планировщика)."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = connect()
        _local.conn = conn
    return conn


def reset_connection() -> None:
    """Закрыть соединение текущего потока. Нужен тестам, которые меняют
    DB_FILE через monkeypatch и должны начать со свежего соединения."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE — берём write-lock сразу, а не при первой записи.

    Без IMMEDIATE два конкурентных writer'а оба проходят read-фазу с
    DEFERRED-транзакцией, и только на первой реальной записи один из них
    получает SQLITE_BUSY — уже потратив работу впустую внутри `with`. Здесь
    это невозможно: конфликт ловится сразу на входе в блок.
    """
    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
