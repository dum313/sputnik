# -*- coding: utf-8 -*-
"""
Граф знаний (по мотивам Graphify): память как сущности и связи, а не текст.

Вместо того чтобы класть в контекст модели всю память целиком, храним
триплеты «субъект → связь → объект»:

    Иван Петров —[хочет]→ двушка до 6 млн
    ЖК Эко —[застройщик]→ СМ.СИТИ
    Показ 18.07 —[клиент]→ Иван Петров

Под задачу достаётся только релевантный подграф — точнее и дешевле
по токенам, что критично для локальной модели.

Граф хранится в JSON (data/knowledge/граф.json), пополняется из дневника
и вручную, ищется инструментом kg_search.
"""

import os
import json
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import config
import logger as log_module
import storage


def _graph_path() -> str:
    return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), "граф.json")


def _graph_history_path() -> str:
    return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), "граф-история.jsonl")


# ===== Нормализация имён (падежи, ё/е, регистр) =====

_TRAILING = "аяуюоеыиьй"


def _norm(name: str) -> str:
    s = unicodedata.normalize("NFC", name).strip().lower().replace("ё", "е")
    words = []
    for w in s.split():
        for _ in range(2):
            if len(w) > 4 and w[-1] in _TRAILING:
                w = w[:-1]
        words.append(w)
    return " ".join(words)


# ===== Хранилище =====

def load_graph() -> Dict[str, Any]:
    return storage.load_json(_graph_path(), {"nodes": [], "edges": []})


def save_graph(graph: Dict[str, Any]) -> None:
    storage.save_json(_graph_path(), graph)


def _find_node(graph: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    wanted = _norm(name)
    for node in graph["nodes"]:
        if _norm(node["name"]) == wanted:
            return node
    return None


def upsert_node(graph: Dict[str, Any], name: str, node_type: str = "") -> Dict[str, Any]:
    """Найти или создать узел (по нормализованному имени)."""
    node = _find_node(graph, name)
    if node:
        if node_type and not node.get("type"):
            node["type"] = node_type
        return node
    node = {
        "id": max((int(item.get("id", 0) or 0) for item in graph["nodes"]), default=0) + 1,
        "name": name.strip(),
        "type": node_type,
        "created": datetime.now().strftime("%Y-%m-%d"),
    }
    graph["nodes"].append(node)
    return node


def add_triples(triples: List[Tuple[str, str, str]],
                source: str = "") -> int:
    """
    Добавить триплеты (субъект, связь, объект) в граф. Дубликаты не плодятся.
    Возвращает число новых связей.
    """
    if not triples:
        return 0
    total = 0

    def update(graph: Dict[str, Any]) -> int:
        nonlocal total
        graph.setdefault("nodes", [])
        graph.setdefault("edges", [])
        existing = {
            (e["src"], _norm(e["rel"]), e["dst"]) for e in graph["edges"]
        }
        added = 0
        for subj, rel, obj in triples:
            if not (subj and rel and obj):
                continue
            s = upsert_node(graph, subj)
            o = upsert_node(graph, obj)
            key = (s["id"], _norm(rel), o["id"])
            if key in existing:
                continue
            graph["edges"].append({
                "src": s["id"], "rel": rel.strip(), "dst": o["id"],
                "date": datetime.now().strftime("%Y-%m-%d"),
                "source": source,
            })
            existing.add(key)
            added += 1
        total = len(graph["edges"])
        return added

    added = storage.mutate_json(
        _graph_path(), {"nodes": [], "edges": []}, update
    )
    log_module.log_info(f"Knowledge graph: +{added} связей "
                        f"(всего {total})")
    return added


# ===== Извлечение триплетов из текста (LLM) =====

EXTRACTION_ROLE = (
    "Ты извлекаешь факты из текста в виде триплетов для графа знаний "
    "агента по недвижимости. Верни ТОЛЬКО JSON-массив массивов, без пояснений:\n"
    '[["субъект", "связь", "объект"], ...]\n'
    "Примеры связей: хочет, бюджет, телефон, стадия, показ, застройщик, "
    "цена, срок сдачи, договорились, дедлайн.\n"
    "Субъекты и объекты — короткие (имя, ЖК, число). "
    "Если фактов нет, верни []."
)


def extract_triples(text: str) -> List[Tuple[str, str, str]]:
    """Извлечь триплеты из текста через LLM."""
    import models

    provider = "local" if config.MODE == "offline" else (
        "anthropic" if config.has_provider_access("anthropic") else "openai"
    )
    model = (
        config.local_routine_model() if provider == "local"
        else config.MODEL_CLAUDE_FAST if provider == "anthropic"
        else config.MODEL_GPT
    )
    try:
        answer = models.query_agent(
            provider=provider, model=model,
            role=EXTRACTION_ROLE, task=f"Текст:\n\n{text}",
        )
    except Exception as e:
        # АУДИТ-КОДА-2026-08-23.md, DIA-01: раньше сбой ВЫЗОВА модели
        # (не "модель ничего не нашла", а сама отправка запроса упала —
        # обрыв сети, недоступен провайдер) тихо превращался в "триплетов
        # нет" и ничем не отличался от честного нулевого результата.
        # process_recording() в diary.py оборачивает learn_from_text() в
        # try/except с _fail_diary_step() → retry → HELD именно для такого
        # случая — но перехватывать там было нечего, если исключение здесь
        # проглочено. Поэтому: залогировать и пробросить дальше, а не
        # проглатывать в [].
        log_module.log_warning(f"Triple extraction failed: {e}")
        raise

    # Вырезаем JSON из ответа (модель может добавить текст вокруг)
    start, end = answer.find("["), answer.rfind("]")
    if start == -1 or end <= start:
        raise ValueError("Модель не вернула JSON-массив фактов графа")
    try:
        data = json.loads(answer[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError("Модель вернула повреждённый JSON фактов графа") from exc
    if not isinstance(data, list):
        raise ValueError("Результат извлечения графа должен быть списком")

    triples = []
    for item in data:
        if (not isinstance(item, list) or len(item) != 3
                or not all(isinstance(x, str) and x.strip() for x in item)):
            raise ValueError("Модель вернула неверную структуру факта графа")
        triples.append(tuple(x.strip() for x in item))
    return triples


def learn_from_text(text: str, source: str = "") -> int:
    """Извлечь факты из текста и добавить в граф. Возвращает число связей."""
    triples = extract_triples(text)
    return add_triples(triples, source=source)


# ===== Поиск подграфа под задачу =====

def _node_matches(node: Dict[str, Any], stems: Set[str]) -> bool:
    """Совпадение по основам слов в обе стороны: «Сказочному» найдёт «Сказочный»."""
    name_words = _norm(node["name"]).split()
    for stem in stems:
        if len(stem) < 4:
            continue
        for word in name_words:
            if len(word) >= 4 and (word.startswith(stem) or stem.startswith(word)):
                return True
    return False


def query(text: str, hops: int = 1, max_edges: int = 40) -> str:
    """
    Найти в графе всё, что относится к тексту задачи.
    Возвращает связи в читаемом виде: «Иван Петров —[хочет]→ двушка до 6 млн».
    """
    graph = load_graph()
    if not graph["edges"]:
        return ""

    stems = set(_norm(text).split())
    seed_ids = {n["id"] for n in graph["nodes"] if _node_matches(n, stems)}
    if not seed_ids:
        return ""

    # Расширяем на соседей (hops раундов)
    selected = set(seed_ids)
    for _ in range(hops):
        neighbours = set()
        for e in graph["edges"]:
            if e["src"] in selected:
                neighbours.add(e["dst"])
            if e["dst"] in selected:
                neighbours.add(e["src"])
        selected |= neighbours

    names = {n["id"]: n["name"] for n in graph["nodes"]}
    lines = []
    for e in graph["edges"]:
        if e["src"] in selected and e["dst"] in selected:
            lines.append(f"{names.get(e['src'], '?')} —[{e['rel']}]→ {names.get(e['dst'], '?')}")
            if len(lines) >= max_edges:
                break
    return "\n".join(lines)


def stats() -> Dict[str, int]:
    graph = load_graph()
    return {"nodes": len(graph["nodes"]), "edges": len(graph["edges"])}


def record_daily_snapshot(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Записать сегодняшний размер графа в историю — Командный центр,
    Phase 3 "Knowledge growth timeline" (АУДИТ-КОДА-2026-08-23.md,
    консолидированный список пробелов: `stats()` отдавал только текущий
    момент, роста во времени было не увидеть). Идемпотентно на день:
    повторный вызов в тот же день обновляет сегодняшнюю запись на месте,
    а не плодит дубликаты (планировщик может вызвать это не строго раз)."""
    today = (now or datetime.now()).strftime("%Y-%m-%d")
    current = stats()

    def _mutate(items: List[Any]) -> Dict[str, Any]:
        entry = {"date": today, "nodes": current["nodes"], "edges": current["edges"]}
        if items and isinstance(items[-1], dict) and items[-1].get("date") == today:
            items[-1] = entry
        else:
            items.append(entry)
        return entry

    return storage.mutate_jsonl(_graph_history_path(), _mutate)


def growth_trend(days: int = 30) -> Dict[str, Any]:
    """Последние `days` дневных снимков размера графа, по возрастанию даты."""
    if days < 1:
        raise ValueError("days должно быть не меньше 1")
    items = storage.load_jsonl(_graph_history_path())
    valid = [item for item in items if isinstance(item, dict) and item.get("date")]
    valid.sort(key=lambda item: item["date"])
    return {"days": valid[-days:]}
