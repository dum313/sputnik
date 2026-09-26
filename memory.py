# -*- coding: utf-8 -*-
"""
Shared memory module for agents to collaborate.
Persists agent outputs in JSON for collective context.
"""

import os
import difflib
import re
import unicodedata
from datetime import datetime
from typing import Any, Dict, List

import config
import logger as log_module
from storage import load_json, mutate_json, save_json

DEFAULT_SHARED_MEMORY_ENTRIES = 80
DEFAULT_SHARED_MEMORY_SEARCH_RESULTS = 20


def _normalize_text(text: str) -> str:
    """Нормализовать текст для поиска: NFC, без регистровых отличий и ё/е."""
    normalized = unicodedata.normalize("NFC", text)
    normalized = normalized.lower().replace("ё", "е")
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _coerce_query(query: str) -> str:
    return _normalize_text(query or "")


def _trim_text(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    suffix = "…"
    return text[: max(0, limit - len(suffix))] + suffix


def _match_score(haystack: str, query_terms: list[str], raw_query: str) -> int:
    """Скоринг совпадений для поиска в общей памяти."""
    if not haystack or not query_terms:
        return 0

    score = 0
    if raw_query and raw_query in haystack:
        score += 90

    words = haystack.split()
    word_set = set(words)
    matched_terms = 0

    query_phrases = [f"{query_terms[i]} {query_terms[i+1]}" for i in range(len(query_terms) - 1)]
    for phrase in query_phrases:
        if phrase in haystack:
            score += 30

    for term in query_terms:
        if not term:
            continue

        if term in word_set:
            matched_terms += 1
            score += 40
            continue

        if f" {term}" in f" {haystack} ":
            score += 8

        if haystack.startswith(term):
            score += 4

        # Нечёткий матч — полезен для опечаток/разброса окончаний.
        best_ratio = 0.0
        for word in words:
            if len(word) < 3 or len(term) < 3:
                continue
            ratio = difflib.SequenceMatcher(None, term, word).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
            if ratio >= 0.9:
                score += 30
                break
            if ratio >= 0.84:
                score += 18
                break
            if ratio >= 0.75:
                score += 8

        # Резервный мягкий фоллбек: пересечение символов для коротких/редких токенов.
        if best_ratio < 0.75:
            for word in words:
                if len(term) >= 4 and len(word) >= 4:
                    if (len(set(term) & set(word)) >= 3
                            and (term in word or word in term)):
                        score += 2
                        break

    if matched_terms:
        score += matched_terms * 6

    if matched_terms == len(query_terms):
        score += 20

    for term in query_terms:
        if not term:
            continue
        score += haystack.count(term) * 2

    return score


def load_memory() -> Dict[str, Any]:
    """
    Load shared memory from file.
    Returns dict with 'entries' list if file exists, empty dict otherwise.
    """
    data = load_json(config.PAMYAT_FILE, {"entries": []})
    log_module.log_debug(f"Loaded memory: {len(data.get('entries', []))} entries")
    return data


def save_memory(memory: Dict[str, Any]) -> None:
    """Save shared memory to file."""
    try:
        save_json(config.PAMYAT_FILE, memory)
        log_module.log_debug(f"Saved memory: {len(memory.get('entries', []))} entries")
    except OSError as e:
        log_module.log_error(f"Failed to save memory: {e}")


def append_to_memory(author: str, text: str) -> None:
    """
    Append an entry to shared memory.
    author: agent name (e.g., 'Исследователь')
    text: agent's output/findings
    """
    def append(memory: Dict[str, Any]) -> None:
        memory.setdefault("entries", []).append({
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "author": author,
            "text": text,
        })

    mutate_json(config.PAMYAT_FILE, {"entries": []}, append)
    log_module.log_info(f"Memory: {author} added entry ({len(text)} chars)")


def get_memory_as_text(
    max_entries: int = DEFAULT_SHARED_MEMORY_ENTRIES,
    max_chars: int = 12_000,
) -> str:
    """Return shared memory formatted as text for agent context."""
    max_entries = max(0, int(max_entries or 0))
    max_chars = max(0, int(max_chars or 0))

    memory = load_memory()
    entries = memory.get("entries", [])
    
    if not entries:
        return "(shared memory is empty)"
    
    if max_entries:
        entries = entries[-max_entries:]

    lines = []
    for entry in entries:
        author = entry.get("author", "Unknown")
        text = entry.get("text", "")
        lines.append(f"[{author}] {text}")
    
    result = "\n".join(lines)
    if max_chars:
        result = _trim_text(result, max_chars)
    log_module.log_debug(f"Memory context: {len(result)} chars")
    return result


def search_memory(
    query: str,
    limit: int = DEFAULT_SHARED_MEMORY_SEARCH_RESULTS,
    max_chars: int = 6000,
) -> List[Dict[str, Any]]:
    """
    Найти релевантные записи общей памяти по текстовому запросу.
    Возвращает список отсортированных результатов с полем `score`.
    """
    normalized_query = _coerce_query(query)
    if not normalized_query:
        return []

    try:
        limit = int(limit or 0)
    except (TypeError, ValueError):
        limit = DEFAULT_SHARED_MEMORY_SEARCH_RESULTS
    limit = min(max(limit, 1), 100)

    try:
        max_chars = int(max_chars or 0)
    except (TypeError, ValueError):
        max_chars = 6000
    if max_chars <= 0:
        max_chars = 6000

    memory_data = load_memory()
    entries = memory_data.get("entries", [])
    terms = [t for t in normalized_query.split() if len(t) > 1]
    if not terms:
        terms = [normalized_query]

    results = []
    for index, entry in enumerate(entries):
        text = str(entry.get("text", ""))
        author = str(entry.get("author", ""))
        normalized_entry_text = _coerce_query(f"{author} {text}")
        score = _match_score(normalized_entry_text, terms, normalized_query)

        if score <= 0:
            continue

        full_text = text.strip()
        results.append(
            {
                "idx": index,
                "author": author or "Unknown",
                "text": _trim_text(full_text, max_chars),
                "timestamp": str(entry.get("timestamp", "")),
                "score": score,
            }
        )

    results.sort(key=lambda item: (item["score"], item["idx"]), reverse=True)
    return results[:limit]


def clear_memory() -> None:
    """Clear all memory entries (careful!)."""
    try:
        save_json(config.PAMYAT_FILE, {"entries": []})
        log_module.log_warning("Memory cleared")
    except OSError as e:
        log_module.log_error(f"Failed to clear memory: {e}")


# ===== История диалога (продолжение разговора между запусками) =====

DIALOG_FILE = config.DIALOG_FILE
MAX_DIALOG_TURNS = 4  # сколько последних обменов помнить


def load_dialog() -> List[Dict[str, str]]:
    """История диалога: [{"user": ..., "assistant": ...}, ...]."""
    return load_json(DIALOG_FILE, {"turns": []}).get("turns", [])


def append_dialog(user_text: str, assistant_text: str) -> None:
    """Добавить обмен в историю диалога (храним последние MAX_DIALOG_TURNS)."""
    def append(data: Dict[str, Any]) -> int:
        turns = data.setdefault("turns", [])
        turns.append({"user": user_text[:1000], "assistant": assistant_text[:2000]})
        data["turns"] = turns[-MAX_DIALOG_TURNS:]
        return len(data["turns"])

    try:
        count = mutate_json(DIALOG_FILE, {"turns": []}, append)
        log_module.log_debug(f"Dialog saved: {count} turns")
    except OSError as e:
        log_module.log_error(f"Failed to save dialog: {e}")

    # Постоянный архив: короткая память хранит 4 обмена, архив — всё,
    # чтобы потом можно было искать «что я спрашивал две недели назад».
    try:
        import dialog_archive
        dialog_archive.append(user_text, assistant_text)
    except Exception as e:
        log_module.log_debug(f"Архив разговоров пропущен: {e}")


def get_dialog_as_text() -> str:
    """История диалога текстом для контекста агентов (пусто, если её нет)."""
    turns = load_dialog()
    if not turns:
        return ""
    lines = []
    for t in turns:
        lines.append(f"Пользователь: {t.get('user', '')}")
        lines.append(f"Ассистент: {t.get('assistant', '')}")
    return "\n".join(lines)


def clear_dialog() -> None:
    """Начать новый диалог."""
    try:
        save_json(DIALOG_FILE, {"turns": []})
        log_module.log_info("Dialog cleared")
    except OSError as e:
        log_module.log_error(f"Failed to clear dialog: {e}")


def get_memory_stats() -> Dict[str, Any]:
    """Return memory statistics."""
    memory = load_memory()
    entries = memory.get("entries", [])
    authors = {}
    
    for entry in entries:
        author = entry.get("author", "Unknown")
        authors[author] = authors.get(author, 0) + 1
    
    return {
        "total_entries": len(entries),
        "entries_by_author": authors,
        "file_size": os.path.getsize(config.PAMYAT_FILE) if os.path.exists(config.PAMYAT_FILE) else 0,
    }
