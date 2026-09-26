# -*- coding: utf-8 -*-
"""
Система навыков (Skills).

Навык — это markdown-файл с инструкцией «как выполнять вот такую задачу».
Файлы лежат в папке config.SKILLS_DIR (по умолчанию ./skills).

Структура файла навыка:

    ---
    название: Подборка новостроек        (необязательно, иначе имя файла)
    триггеры: подборка, подбери квартиру (по каким словам срабатывает)
    расписание: daily 09:00              (необязательно — для автозапуска)
    режим_характера: SALES_CLIENT        (необязательно — см. personality.py)
    ---

    # Навык: ...
    ## Когда применять
    ## Шаги
    ## Формат результата

Навык подключается к оркестрации: если задача пользователя совпадает
с триггерами навыка, его текст добавляется в контекст всех агентов.
"""

import os
import re
import unicodedata
from typing import Any, Dict, List, Optional

import config
import logger as log_module

_INACTIVE_STATUSES = frozenset({"авто-черновик", "черновик", "draft", "inactive"})

# ===== Парсинг =====

_FRONTMATTER_RE = re.compile(r"^\s*---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def _parse_frontmatter(text: str) -> Dict[str, str]:
    """Разобрать YAML-подобный frontmatter (простые пары ключ: значение)."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}
    meta: Dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip().lower()] = value.strip()
    return meta


def _strip_frontmatter(text: str) -> str:
    """Убрать frontmatter, оставить тело навыка."""
    return _FRONTMATTER_RE.sub("", text, count=1).strip()


def _parse_schedule(value: str) -> Optional[Dict[str, Any]]:
    """
    Разобрать строку расписания в параметры cron для apscheduler.

    Поддерживаются форматы:
        daily 09:00            — каждый день в 09:00
        weekly mon 10:30       — раз в неделю (mon..sun)
        hourly                 — каждый час
    """
    parts = value.strip().lower().split()
    if not parts:
        return None

    try:
        if parts[0] == "hourly":
            return {"trigger": "cron", "minute": 0}
        if parts[0] == "daily" and len(parts) >= 2:
            hour, _, minute = parts[1].partition(":")
            return {"trigger": "cron", "hour": int(hour), "minute": int(minute or 0)}
        if parts[0] == "weekly" and len(parts) >= 3:
            days = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
            if parts[1] not in days:
                return None
            hour, _, minute = parts[2].partition(":")
            return {
                "trigger": "cron",
                "day_of_week": parts[1],
                "hour": int(hour),
                "minute": int(minute or 0),
            }
    except (ValueError, IndexError):
        return None
    return None


# ===== Загрузка навыков =====

def load_skills(
    skills_dir: Optional[str] = None, *, include_drafts: bool = False
) -> List[Dict[str, Any]]:
    """
    Загрузить все навыки из папки.

    Возвращает список словарей:
        {
            "id": имя файла без расширения,
            "name": человекочитаемое название,
            "triggers": ["слово", ...],
            "schedule": {"trigger": "cron", ...} | None,
            "schedule_raw": "daily 09:00" | "",
            "body": текст инструкции без frontmatter,
            "path": путь к файлу,
        }
    """
    directory = skills_dir or config.SKILLS_DIR
    skills: List[Dict[str, Any]] = []

    if not os.path.isdir(directory):
        log_module.log_debug(f"Skills dir not found: {directory}")
        return skills

    for filename in sorted(os.listdir(directory)):
        if not filename.lower().endswith(".md") or filename.lower() == "readme.md":
            continue
        path = os.path.join(directory, filename)
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
        except OSError as e:
            log_module.log_warning(f"Cannot read skill {filename}: {e}")
            continue

        meta = _parse_frontmatter(raw)
        status = meta.get("статус", meta.get("status", "")).strip().lower()
        if status in _INACTIVE_STATUSES and not include_drafts:
            continue
        body = _strip_frontmatter(raw)
        skill_id = os.path.splitext(filename)[0]

        triggers = [
            t.strip().lower()
            for t in re.split(r"[,;]", meta.get("триггеры", meta.get("triggers", "")))
            if t.strip()
        ]

        schedule_raw = meta.get("расписание", meta.get("schedule", "")).strip()
        schedule = _parse_schedule(schedule_raw) if schedule_raw else None

        # АУДИТ-КОДА-2026-08-23.md, PERS-01: раньше режим характера (personality.py)
        # выбирался только по agent_id ("PERSONAL" для copywriter/assistant/critic),
        # без учёта того, что навык вроде «Ответ клиенту» производит текст ДЛЯ
        # КЛИЕНТА — а значит обязан идти через SALES_CLIENT (personality.py:25:
        # "Клиентский текст — ВСЕГДА через SALES_CLIENT"), а не через PERSONAL.
        # Явное поле в frontmatter — точечный, а не эвристический сигнал.
        personality_mode = meta.get(
            "режим_характера", meta.get("personality_mode", "")
        ).strip().upper() or None

        skills.append({
            "id": skill_id,
            "name": meta.get("название", meta.get("name", skill_id)),
            "status": status or "active",
            "triggers": triggers,
            "schedule": schedule,
            "schedule_raw": schedule_raw,
            "personality_mode": personality_mode,
            "body": body,
            "path": path,
        })

    log_module.log_info(f"Loaded {len(skills)} skills from {directory}")
    return skills


def _norm(text: str) -> str:
    """Нормализовать Unicode (NFC) — macOS хранит имена файлов в NFD."""
    return unicodedata.normalize("NFC", text).strip().lower()


def get_skill(skill_id: str, skills_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Найти навык по id (имени файла) или названию."""
    wanted = _norm(skill_id)
    for skill in load_skills(skills_dir):
        if _norm(skill["id"]) == wanted or _norm(skill["name"]) == wanted:
            return skill
    return None


_TRAILING_VOWELS = "аяуюоеыиьй"


def _stem(word: str) -> str:
    """Грубый стемминг: убрать до двух гласных окончаний (подборка → подборк)."""
    for _ in range(2):
        if len(word) > 4 and word[-1] in _TRAILING_VOWELS:
            word = word[:-1]
    return word


_ЗНАЧАЩАЯ_ОСНОВА = 3   # короче — служебное слово, само по себе ничего не значит


def _есть_основа(основа: str, задача: str) -> bool:
    """Есть ли основа в задаче как отдельное слово.

    Раньше здесь была проверка подстроки по всему тексту. Из-за неё основа
    «я» (от триггера «сегодня я») находилась внутри слова «мероприятия»,
    и вопрос про мероприятия уводил Джарвиса в навык «Дневной отчёт».

    Длинная основа ищется как начало слова — так ловятся падежи («клиент»
    находит «клиенту»). Короткая должна совпасть словом целиком, иначе
    служебное «я» или «на» подтверждало бы что угодно.
    """
    начало = r"(?<![а-яёa-z])"
    конец = "" if len(основа) >= _ЗНАЧАЩАЯ_ОСНОВА else r"(?![а-яёa-z])"
    return re.search(начало + re.escape(основа) + конец, задача) is not None


def _trigger_matches(trigger: str, task_lower: str) -> bool:
    """Триггер совпал, если все его слова нашлись в задаче отдельными словами."""
    основы = [_stem(w) for w in trigger.split() if w]
    if not основы:
        return False
    return all(_есть_основа(о, task_lower) for о in основы)


def find_skill_for_task(task: str, skills_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Подобрать навык под задачу по триггерам (с учётом падежей).
    Возвращает навык с наибольшим числом совпавших триггеров или None.
    """
    task_lower = task.lower()
    best: Optional[Dict[str, Any]] = None
    best_score = 0

    for skill in load_skills(skills_dir):
        # Точный триггер весит больше расплывчатого: «отчёт за день» — это
        # почти наверняка нужный навык, а одно слово «задачи» может попасться
        # в любой фразе. Навык подставляется в промпт как строгая инструкция,
        # поэтому ошибиться здесь дороже, чем не подобрать ничего.
        score = sum(
            len([w for w in trigger.split() if w])
            for trigger in skill["triggers"]
            if trigger and _trigger_matches(trigger, task_lower)
        )
        if score > best_score:
            best, best_score = skill, score

    if best:
        log_module.log_info(f"Skill matched for task: {best['name']} (score={best_score})")
    return best


def format_skill_context(skill: Dict[str, Any]) -> str:
    """Оформить навык как блок инструкции для промпта агента."""
    return (
        f"=== НАВЫК: {skill['name']} ===\n"
        f"Выполняй задачу строго по этой инструкции:\n\n"
        f"{skill['body']}\n"
        f"=== КОНЕЦ НАВЫКА ===\n"
    )


def get_scheduled_skills(skills_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Навыки с расписанием — для автоматического запуска планировщиком."""
    return [s for s in load_skills(skills_dir) if s["schedule"]]
