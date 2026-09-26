# -*- coding: utf-8 -*-
"""
Архив разговоров и поиск по ним.

Джарвис помнит только несколько последних обменов — этого хватает для
продолжения беседы, но не для вопроса «что я спрашивал про Портовый
две недели назад». Здесь каждый обмен дописывается в архив навсегда,
и по нему можно искать.

Хранение: data/архив-разговоров.jsonl — по строке на обмен, дозапись
в конец (быстро и не портит файл при сбое). Личные данные, в git не
попадает.

Поиск умеет русскую морфологию: «подборку» найдёт «подборка» —
используется тот же стемминг, что и в триггерах навыков.
"""

import os
import re
from datetime import datetime
from typing import Any, Dict, List

import logger as log_module
import storage

_BASE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_FILE = os.environ.get(
    "DIALOG_ARCHIVE_FILE", os.path.join(_BASE, "data", "архив-разговоров.jsonl"))

# Сколько записей держать (старые отсекаются при уборке)
MAX_RECORDS = int(os.environ.get("DIALOG_ARCHIVE_MAX", "5000"))


def _stem(word: str) -> str:
    """Тот же грубый стемминг, что и в навыках (подборку → подборк)."""
    try:
        import skills
        return skills._stem(word)
    except Exception:
        vowels = "аеёиоуыэюя"
        for _ in range(2):
            if len(word) > 4 and word[-1] in vowels:
                word = word[:-1]
        return word


def _normalize(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)


def append(user_text: str, assistant_text: str,
           tags: List[str] | None = None) -> bool:
    """Дописать обмен в архив. Никогда не роняет вызывающий код."""
    user_text = (user_text or "").strip()
    assistant_text = (assistant_text or "").strip()
    if not user_text and not assistant_text:
        return False

    record = {
        "когда": datetime.now().isoformat(timespec="seconds"),
        "вопрос": user_text[:2000],
        "ответ": assistant_text[:4000],
    }
    if tags:
        record["метки"] = [str(t)[:40] for t in tags[:10]]

    try:
        storage.append_jsonl(ARCHIVE_FILE, record)
        return True
    except OSError as e:
        log_module.log_warning(f"Архив разговоров недоступен: {e}")
        return False


def load_all() -> List[Dict[str, Any]]:
    """Все записи архива (битые строки пропускаем)."""
    return [item for item in storage.load_jsonl(ARCHIVE_FILE) if isinstance(item, dict)]


def search(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Найти прошлые разговоры по смыслу слов запроса.

    Совпадение считаем по основам слов, чтобы падежи не мешали.
    Свежие записи при равном счёте идут выше.
    """
    query = (query or "").strip()
    if not query:
        return []

    terms = [_stem(w) for w in _normalize(query).split() if len(w) > 2]
    if not terms:
        return []

    try:
        limit = max(1, min(int(limit), 20))
    except (TypeError, ValueError):
        limit = 5

    scored = []
    for index, record in enumerate(load_all()):
        haystack = _normalize(
            f"{record.get('вопрос', '')} {record.get('ответ', '')} "
            f"{' '.join(record.get('метки', []))}")
        words = {_stem(w) for w in haystack.split()}

        hits = sum(1 for t in terms if t in words)
        if not hits:
            # запасной вариант: подстрока (для длинных слов и названий ЖК)
            hits = sum(1 for t in terms if len(t) > 4 and t in haystack)
        if hits:
            # свежесть даёт крошечный бонус, чтобы не путать порядок
            scored.append((hits, index, record))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [r for _, _, r in scored[:limit]]


def search_as_text(query: str, limit: int = 5) -> str:
    """Результат поиска в виде текста для модели."""
    found = search(query, limit)
    if not found:
        return (f"В прошлых разговорах про «{query}» ничего не нашлось. "
                f"Всего записей в архиве: {len(load_all())}.")

    lines = [f"Нашёл в прошлых разговорах ({len(found)}):", ""]
    for record in found:
        when = str(record.get("когда", ""))[:16].replace("T", " ")
        question = str(record.get("вопрос", ""))[:200]
        answer = str(record.get("ответ", ""))[:400]
        lines.append(f"— {when}")
        lines.append(f"  Спрашивал: {question}")
        lines.append(f"  Ответ был: {answer}")
        lines.append("")
    return "\n".join(lines).strip()


def stats() -> Dict[str, Any]:
    records = load_all()
    if not records:
        return {"записей": 0, "первая": None, "последняя": None}
    return {
        "записей": len(records),
        "первая": records[0].get("когда"),
        "последняя": records[-1].get("когда"),
        "размер_кб": round(os.path.getsize(ARCHIVE_FILE) / 1024, 1)
        if os.path.exists(ARCHIVE_FILE) else 0,
    }


def prune(keep: int = MAX_RECORDS) -> int:
    """Оставить только последние `keep` записей. Возвращает сколько удалено."""
    if keep < 0:
        raise ValueError("keep не может быть отрицательным")

    def trim(records: List[Dict[str, Any]]) -> int:
        removed = max(0, len(records) - keep)
        if removed:
            records[:] = records[-keep:] if keep else []
        return removed

    try:
        removed = storage.mutate_jsonl(ARCHIVE_FILE, trim)
    except OSError as e:
        log_module.log_warning(f"Не смог подрезать архив: {e}")
        return 0
    log_module.log_info(f"Архив разговоров подрезан: удалено {removed}")
    return removed
