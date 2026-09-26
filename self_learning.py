# -*- coding: utf-8 -*-
"""
Самообучение: агент адаптируется и сам создаёт навыки по мере работы.

Как это работает:
1. Каждая выполненная задача записывается в журнал опыта
   (data/knowledge/опыт.jsonl): текст задачи, применённый навык, результат.
2. Цикл рефлексии learn_cycle() (по расписанию раз в день или вручную):
   - смотрит накопленный опыт и список существующих навыков;
   - если видит повторяющийся тип задач БЕЗ навыка — создаёт новый навык
     (markdown с триггерами и шагами) со статусом «авто-черновик»;
   - если видит полезное уточнение к существующему навыку — создаёт
     отдельный черновик, не меняя активную инструкцию.
3. Авточерновики лежат в подпапке «Черновики» и не попадают в промпты,
   расписание или ручной запуск до проверки человеком.

Ограничители: не более MAX_NEW_SKILLS новых навыков за цикл; цикл не
запускается, пока не накопится MIN_EXPERIENCE новых записей опыта.
"""

import hashlib
import json
import os
import re
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

import config
import logger as log_module
import storage

MAX_NEW_SKILLS = 2       # максимум новых навыков за один цикл
MIN_EXPERIENCE = 5       # минимум новых записей опыта для запуска цикла
EXPERIENCE_LIMIT = 40    # сколько последних записей давать модели
DRAFTS_SUBDIR = "Черновики"
_draft_action_lock = threading.Lock()
_pending_draft_actions: Dict[str, str] = {}


def _experience_path() -> str:
    return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), "опыт.jsonl")


def _state_path() -> str:
    return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), "обучение.json")


def _drafts_dir() -> str:
    return os.path.join(config.SKILLS_DIR, DRAFTS_SUBDIR)


def _resolve_draft(filename: str) -> Optional[str]:
    if not isinstance(filename, str) or os.path.basename(filename) != filename:
        return None
    if not filename.lower().endswith(".md") or not re.fullmatch(r"[\w .()\-а-яёА-ЯЁ]{1,180}\.md", filename):
        return None
    base = os.path.realpath(_drafts_dir())
    path = os.path.realpath(os.path.join(base, filename))
    try:
        if os.path.commonpath([base, path]) != base:
            return None
    except ValueError:
        return None
    return path if os.path.isfile(path) and not os.path.islink(path) else None


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ===== Журнал опыта =====

def log_experience(task: str, skill_name: Optional[str],
                   success: bool, summary: str = "",
                   tools_used: Optional[list] = None) -> None:
    """Записать выполненную задачу в журнал опыта.

    ``tools_used`` — какие инструменты вызывались. Без этого нельзя отличить
    ответ с реальными данными от выдуманного по памяти, а значит нечем
    измерять качество работы (см. self_improve).
    """
    path = _experience_path()
    if tools_used is None:
        try:
            import progress
            tools_used = progress.tools_used()
        except Exception:
            tools_used = []

    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "task": task[:500],
        "skill": skill_name,
        "success": success,
        "summary": summary[:300],
        "tools_used": [str(t)[:60] for t in (tools_used or [])][:20],
    }
    try:
        storage.append_jsonl(path, entry)
    except OSError as e:
        log_module.log_warning(f"Experience log failed: {e}")


def log_feedback(vote: str, comment: str = "") -> bool:
    """
    Оценка последнего ответа: vote = "up" | "down".
    Дописывается к последней записи опыта — самообучение учтёт.
    """
    path = _experience_path()
    if not os.path.exists(path):
        return False

    def update(entries: List[Any]) -> bool:
        if not entries or not isinstance(entries[-1], dict):
            return False
        entries[-1]["оценка"] = "👍" if vote == "up" else "👎"
        if comment.strip():
            entries[-1]["комментарий"] = comment.strip()[:300]
        return True

    try:
        changed = storage.mutate_jsonl(path, update)
    except OSError as exc:
        log_module.log_warning(f"Feedback log failed: {exc}")
        return False
    if changed:
        log_module.log_info(f"Feedback: {'👍' if vote == 'up' else '👎'} {comment[:50]}")
    return changed


def recent_experience(limit: int = EXPERIENCE_LIMIT) -> List[Dict[str, Any]]:
    """Последние записи опыта."""
    path = _experience_path()
    if not os.path.exists(path):
        return []
    entries = storage.load_jsonl(path, limit=limit)
    return [entry for entry in entries if isinstance(entry, dict)]


def _load_state() -> Dict[str, Any]:
    state = storage.load_json(
        _state_path(),
        {"processed_count": 0, "last_cycle": None, "created_skills": []},
    )
    return state if isinstance(state, dict) else {
        "processed_count": 0, "last_cycle": None, "created_skills": []}


def _save_state(state: Dict[str, Any]) -> None:
    storage.save_json(_state_path(), state)


# ===== «Учись у меня»: стиль из примеров сообщений =====

def _style_examples_dir() -> str:
    base = os.path.dirname(os.path.abspath(__file__))
    return os.environ.get("STYLE_EXAMPLES_DIR",
                          os.path.join(base, "data", "мои-сообщения"))


def _style_file() -> str:
    return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), "стиль.md")


STYLE_ROLE = (
    "Ты — лингвист-аналитик. Тебе дают реальные сообщения агента по недвижимости "
    "его клиентам. Выдели ЕГО стиль, чтобы ИИ писал так же. Верни короткую "
    "памятку (10-15 строк, маркированный список):\n"
    "- как здоровается и прощается (дословные формулы)\n"
    "- длина сообщений, короткие или развёрнутые\n"
    "- тон (на вы/ты, теплота, эмодзи, восклицания)\n"
    "- характерные обороты и слова (цитируй дословно)\n"
    "- как называет себя, как подписывается\n"
    "- чего НЕ делает (канцелярит, давление, длинные списки…)\n"
    "Только наблюдения из текстов, ничего не выдумывай."
)


def learn_style() -> Dict[str, Any]:
    """
    Прочитать примеры сообщений из папки, извлечь стиль через LLM,
    сохранить памятку стиля. Возвращает {"ok", "files", "style"|"error"}.
    """
    import models

    directory = _style_examples_dir()
    os.makedirs(directory, exist_ok=True)
    texts = []
    for name in sorted(os.listdir(directory)):
        if name.lower().endswith((".txt", ".md")) and not name.startswith("."):
            try:
                with open(os.path.join(directory, name), "r",
                          encoding="utf-8", errors="ignore") as f:
                    texts.append(f.read().strip())
            except OSError:
                continue
    if not texts:
        return {"ok": False, "files": 0,
                "error": f"Нет примеров. Положи свои сообщения (.txt) в: {directory}"}

    corpus = "\n\n---\n\n".join(texts)[:12000]
    provider = "local" if config.MODE == "offline" else (
        "anthropic" if config.has_provider_access("anthropic") else "openai")
    model = (config.local_routine_model() if provider == "local"
             else config.MODEL_CLAUDE_FAST if provider == "anthropic"
             else config.MODEL_GPT)
    try:
        style = models.query_agent(provider=provider, model=model,
                                   role=STYLE_ROLE,
                                   task=f"Сообщения:\n\n{corpus}")
    except Exception as e:
        return {"ok": False, "files": len(texts), "error": f"Модель недоступна: {e}"}

    storage.save_text(
        _style_file(),
        f"# 🗣 Мой стиль общения (выучено {datetime.now().strftime('%d.%m.%Y')}, "
        f"примеров: {len(texts)})\n\n{style.strip()}\n",
    )
    log_module.log_info(f"Style learned from {len(texts)} examples")
    return {"ok": True, "files": len(texts), "style": style.strip()}


def get_style() -> str:
    """Памятка стиля для контекста агентов (пусто, если не выучена)."""
    try:
        with open(_style_file(), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


# ===== Цикл рефлексии =====

LEARN_ROLE = (
    "Ты — модуль самообучения ИИ-ассистента агента по недвижимости. "
    "Тебе дают журнал выполненных задач и список существующих навыков. "
    "Найди закономерности и предложи улучшения. Верни ТОЛЬКО JSON-массив "
    "(без пояснений), максимум 3 элемента:\n"
    '[{"действие": "создать", "название": "...", "триггеры": ["...", "..."], '
    '"тело": "## Когда применять\\n...\\n## Шаги\\n1. ...\\n## Формат результата\\n..."},\n'
    ' {"действие": "дополнить", "навык": "id-существующего-навыка", '
    '"дополнение": "- уточнение ..."}]\n'
    "Правила:\n"
    "- «создать» — только если в журнале 3+ похожие задачи, для которых НЕТ навыка;\n"
    "- «дополнить» — только конкретные полезные уточнения по опыту;\n"
    "- оценки пользователя 👍/👎 — важнейший сигнал: если ответы по навыку получают 👎, "
    "предложи «дополнить» этот навык исправлением (учти комментарий пользователя);\n"
    "- если улучшать нечего, верни []."
)


def _slugify(name: str) -> str:
    """Название навыка → безопасное имя файла."""
    s = name.strip().lower().replace(" ", "-")
    s = re.sub(r"[^\wа-яё\-]", "", s, flags=re.IGNORECASE)
    return s[:60] or "новый-навык"


def create_skill_file(name: str, triggers: List[str], body: str) -> Optional[str]:
    """Создать инертный файл-черновик, который не загружается агентами."""
    import skills as skills_module

    if skills_module.get_skill(name):
        log_module.log_info(f"Self-learning: skill already exists: {name}")
        return None

    name = str(name or "").strip()[:120]
    clean_triggers = [
        str(trigger).strip()[:80]
        for trigger in triggers[:12]
        if str(trigger).strip()
    ]
    body = str(body or "").strip()[:8_000]
    if not name or not clean_triggers or not body:
        return None
    drafts_dir = _drafts_dir()
    filename = _slugify(name) + ".md"
    path = os.path.join(drafts_dir, filename)
    if os.path.exists(path):
        return None

    content = (
        "---\n"
        f"название: {name}\n"
        f"триггеры: {', '.join(clean_triggers)}\n"
        "статус: авто-черновик\n"
        f"создан: {datetime.now().strftime('%Y-%m-%d')} (самообучение)\n"
        "---\n\n"
        f"# Навык: {name}\n\n"
        "> 🤖 Создан автоматически по накопленному опыту. Проверь и поправь при желании.\n\n"
        f"{body.strip()}\n"
    )
    storage.save_text(path, content)
    log_module.log_info(f"Self-learning: created skill {filename}")
    return path


def append_to_skill(skill_id: str, addition: str) -> bool:
    """Создать инертный черновик уточнения, не меняя активный навык."""
    import skills as skills_module

    skill = skills_module.get_skill(skill_id)
    if not skill:
        log_module.log_warning(f"Self-learning: skill not found: {skill_id}")
        return False

    clean_addition = str(addition or "").strip().lstrip("-").strip()[:2_000]
    if not clean_addition:
        return False
    drafts_dir = _drafts_dir()
    filename = (
        f"{_slugify(skill['id'])}-уточнение-"
        f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.md"
    )
    path = os.path.join(drafts_dir, filename)
    content = (
        "---\n"
        f"название: Уточнение к {skill['name']}\n"
        "статус: авто-черновик\n"
        f"цель: {skill['id']}\n"
        f"исходный_sha256: {_text_hash(storage.load_text(skill['path']))}\n"
        f"создан: {datetime.now().strftime('%Y-%m-%d')} (самообучение)\n"
        "---\n\n"
        f"# Предложение к навыку: {skill['name']}\n\n"
        "> 🤖 Неактивно до проверки человеком.\n\n"
        f"## Предлагаемое уточнение\n\n{clean_addition}\n"
    )
    storage.save_text(path, content)
    log_module.log_info(f"Self-learning: created update draft for {skill['name']}")
    return True


def list_skill_drafts() -> List[Dict[str, Any]]:
    """Неактивные черновики для просмотра человеком."""
    import skills as skills_module

    directory = _drafts_dir()
    if not os.path.isdir(directory):
        return []
    result = []
    for filename in sorted(os.listdir(directory)):
        path = _resolve_draft(filename)
        if not path:
            continue
        raw = storage.load_text(path)
        meta = skills_module._parse_frontmatter(raw)
        result.append({
            "id": filename,
            "name": meta.get("название", filename[:-3]),
            "target": meta.get("цель", ""),
            "kind": "update" if meta.get("цель") else "new",
            "created": meta.get("создан", ""),
        })
    return result


def read_skill_draft(filename: str) -> Optional[str]:
    path = _resolve_draft(filename)
    return storage.load_text(path) if path else None


def _archive_approved_draft(path: str) -> None:
    archive = os.path.join(_drafts_dir(), "Одобрено")
    os.makedirs(archive, exist_ok=True)
    destination = os.path.join(archive, os.path.basename(path))
    if os.path.exists(destination):
        destination = os.path.join(
            archive,
            f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{os.path.basename(path)}",
        )
    os.replace(path, destination)


def _approve_draft_confirmed(filename: str, expected_hash: str) -> None:
    import skills as skills_module

    path = _resolve_draft(filename)
    if not path:
        raise RuntimeError("Черновик не найден")
    raw = storage.load_text(path)
    if _text_hash(raw) != expected_hash:
        raise RuntimeError("Черновик изменился после подтверждения; просмотри его заново")
    meta = skills_module._parse_frontmatter(raw)
    target_id = meta.get("цель", "").strip()
    if target_id:
        skill = skills_module.get_skill(target_id)
        if not skill:
            raise RuntimeError("Целевой навык не найден")
        current = storage.load_text(skill["path"])
        if _text_hash(current) != meta.get("исходный_sha256"):
            raise RuntimeError("Навык изменился после создания черновика")
        marker = "## Предлагаемое уточнение"
        if marker not in raw:
            raise RuntimeError("В черновике нет уточнения")
        addition = raw.split(marker, 1)[1].strip()
        approved = datetime.now().strftime("%d.%m.%Y")
        storage.save_text(
            skill["path"],
            current.rstrip() + f"\n\n## Уточнение (одобрено {approved})\n\n{addition}\n",
        )
    else:
        destination = os.path.join(config.SKILLS_DIR, filename)
        if os.path.exists(destination):
            raise RuntimeError("Активный навык с таким именем уже существует")
        active = re.sub(
            r"(?mi)^\s*статус\s*:\s*авто-черновик\s*$",
            "статус: active",
            raw,
            count=1,
        )
        storage.save_text(destination, active)
    _archive_approved_draft(path)


def request_approve_draft(filename: str) -> Dict[str, Any]:
    """Подготовить активацию черновика в Action Center."""
    import action_center
    import skills as skills_module

    path = _resolve_draft(filename)
    if not path:
        return {"ok": False, "error": "Черновик не найден."}
    raw = storage.load_text(path)
    meta = skills_module._parse_frontmatter(raw)
    digest = _text_hash(raw)
    with _draft_action_lock:
        previous = _pending_draft_actions.get(filename)
        if previous:
            try:
                action = action_center.get_action(previous)
                if action.get("status") in {"pending", "executing"}:
                    return {"ok": True, "queued": True, "action": action}
            except action_center.ActionCenterError:
                pass

        def handler(payload: Dict[str, Any]) -> None:
            _approve_draft_confirmed(
                str(payload.get("filename", "")),
                str(payload.get("sha256", "")),
            )

        kind_text = (
            "уточнение к " + meta.get("цель", "")
            if meta.get("цель") else "новый навык"
        )
        action = action_center.create_action(
            title=f"Одобрить навык: {meta.get('название', filename[:-3])}",
            description=(
                f"Тип: {kind_text}. После подтверждения инструкция станет активной."
            ),
            kind="skills.approve_draft",
            payload={"filename": filename, "sha256": digest},
            handler=handler,
        )
        _pending_draft_actions[filename] = action["id"]
        return {"ok": True, "queued": True, "action": action}


def learn_cycle(force: bool = False) -> Dict[str, Any]:
    """
    Цикл самообучения: анализ опыта → создание/дополнение навыков.
    Возвращает {"created": [...], "updated": [...], "skipped": причина|None}.
    """
    import models
    import skills as skills_module

    state = _load_state()
    experience = recent_experience()
    total = len(_all_experience_count())

    new_count = total - state.get("processed_count", 0)
    if not force and new_count < MIN_EXPERIENCE:
        return {"created": [], "updated": [],
                "skipped": f"мало нового опыта ({new_count}/{MIN_EXPERIENCE})"}
    if not experience:
        return {"created": [], "updated": [], "skipped": "журнал опыта пуст"}

    existing = skills_module.load_skills()
    skills_desc = "\n".join(
        f"- id={s['id']} | {s['name']} | триггеры: {', '.join(s['triggers'])}"
        for s in existing
    )
    exp_desc = "\n".join(
        f"- [{e.get('time','')[:10]}] задача: {e.get('task','')} | навык: "
        f"{e.get('skill') or 'БЕЗ НАВЫКА'} | успех: {e.get('success')}"
        + (f" | оценка пользователя: {e['оценка']}" if e.get("оценка") else "")
        + (f" ({e['комментарий']})" if e.get("комментарий") else "")
        for e in experience
    )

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
            provider=provider, model=model, role=LEARN_ROLE,
            task=f"СУЩЕСТВУЮЩИЕ НАВЫКИ:\n{skills_desc}\n\nЖУРНАЛ ОПЫТА:\n{exp_desc}",
        )
    except Exception as e:
        log_module.log_warning(f"Learn cycle LLM failed: {e}")
        return {"created": [], "updated": [], "skipped": f"модель недоступна: {e}"}

    start, end = answer.find("["), answer.rfind("]")
    proposals = []
    if start != -1 and end > start:
        try:
            proposals = json.loads(answer[start:end + 1])
        except json.JSONDecodeError:
            proposals = []

    created, updated = [], []
    for p in proposals:
        if not isinstance(p, dict):
            continue
        action = p.get("действие", "")
        if action == "создать" and len(created) < MAX_NEW_SKILLS:
            name = (p.get("название") or "").strip()
            triggers = [t for t in p.get("триггеры", []) if isinstance(t, str)]
            body = p.get("тело", "")
            if name and triggers and body:
                path = create_skill_file(name, triggers, body)
                if path:
                    created.append(name)
        elif action == "дополнить":
            skill_id = (p.get("навык") or "").strip()
            addition = (p.get("дополнение") or "").strip()
            if skill_id and addition and append_to_skill(skill_id, addition):
                updated.append(skill_id)

    state["processed_count"] = total
    state["last_cycle"] = datetime.now().isoformat(timespec="seconds")
    state["created_skills"] = state.get("created_skills", []) + created
    _save_state(state)

    log_module.log_info(f"Learn cycle: created={created}, updated={updated}")
    return {"created": created, "updated": updated, "skipped": None}


def _all_experience_count() -> List[int]:
    """Все записи опыта (для подсчёта)."""
    path = _experience_path()
    return [1] * len(storage.load_jsonl(path))
