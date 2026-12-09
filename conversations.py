# -*- coding: utf-8 -*-
"""
Разговоры с клиентами.

Скидываешь в папку data/разговоры:
- аудио звонка (m4a, mp3, webm, wav…) — расшифруется офлайн через Whisper;
- переписку текстом (.txt, .md) — прочитается как есть.

Система для каждого разговора:
1. Определяет клиента и суть разговора (LLM).
2. Сохраняет расшифровку с разбором в data/разговоры/расшифровки/.
3. Договорённости → в граф знаний и личную память.
4. «Следующий шаг» → задача в план дня.

Identity = UUID, не имя файла (АУДИТ-КОДА-2026-08-21.md, REL-03). Раньше
идентичность разговора была именем файла: два разных файла с одинаковым
stem затирали заметку друг друга, а файл, удалённый и заменённый новым под
тем же именем, считался уже обработанным навсегда и терялся молча. Здесь
каждый файл при первом обнаружении переименовывается на месте в
"<uuid>__исходное-имя" — сам файл после этого никогда не перезаписывается
и не читается по имени повторно; identity workflow_runs.source_id — этот
uuid, а не имя.

Обработка — через repo_workflow.py (workflow_runs/workflow_steps, тот же
фундамент, что и у diary.py): run коммитится только когда все обязательные
шаги DONE, и {} от модели никогда не считается успехом — раньше analyze()
на любую ошибку/мусор возвращал {}, а process_conversation() всё равно
писал "ok": True с фейковыми дефолтами ("клиент": "неизвестен" и т.д.),
как будто анализ удался.
"""

import hashlib
import json
import os
import re
import threading
import uuid
from datetime import datetime
from typing import Any, Dict, List, Tuple

import config
import db
import identity
import logger as log_module
import repo_workflow as wf
import storage

_BASE = os.path.dirname(os.path.abspath(__file__))
CONVERSATIONS_DIR = os.environ.get(
    "CONVERSATIONS_DIR", os.path.join(_BASE, "data", "разговоры"))
TRANSCRIPTS_SUBDIR = "расшифровки"

TEXT_EXTENSIONS = {".txt", ".md"}
_processing_lock = threading.Lock()

# Сколько раз подряд можно провалить один и тот же шаг (чтение или анализ),
# прежде чем перестать пытаться автоматически и уйти в HELD.
CONVERSATION_MAX_STEP_ATTEMPTS = 5

_UUID_PREFIX_RE = re.compile(r"^([0-9a-f]{32})__(.+)$")

ANALYSIS_ROLE = (
    identity.UNIVERSAL_AGENT_ROLE
    + " В этой задаче тебе дают расшифровку разговора "
    "или переписку с клиентом. Верни ТОЛЬКО JSON без пояснений:\n"
    '{"клиент": "имя или «неизвестен»", "суть": "1-2 предложения", '
    '"договорённости": ["...", "..."], "следующий_шаг": "что сделать (или пусто)", '
    '"срок": "когда (сегодня 15:00 / завтра / 20.07 / пусто)"}'
)


def ensure_dirs() -> str:
    transcripts = os.path.join(CONVERSATIONS_DIR, TRANSCRIPTS_SUBDIR)
    os.makedirs(transcripts, exist_ok=True)
    return transcripts


def _split_uuid_prefix(name: str) -> Tuple[str, str] | None:
    """Вернуть (source_id, исходное_имя), если файл уже переименован под
    identity; None — если это ещё "сырое" имя (первое обнаружение)."""
    m = _UUID_PREFIX_RE.match(name)
    return (m.group(1), m.group(2)) if m else None


def _content_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _looks_like_timeout(exc: Exception) -> bool:
    """Best-effort: models.query_agent() сегодня не гарантирует различимый
    тип таймаута после собственных внутренних ретраев, поэтому TIMEOUT
    иногда неотличим от FAILED — это осознанное ограничение v1."""
    if isinstance(exc, TimeoutError):
        return True
    return "timeout" in type(exc).__name__.lower()


def _fail_conversation_step(
    run_id: int, step_name: str, error_code: str, error_summary: str,
    *, classification: str = "",
) -> None:
    """Провалить workflow-шаг и, если исчерпан
    CONVERSATION_MAX_STEP_ATTEMPTS — перевести run в HELD (как и у diary.py,
    HELD никогда не повторяется автоматически, ждёт человека)."""
    wf.fail_step(run_id, step_name, error_code, error_summary, classification=classification)
    step = wf.get_step(run_id, step_name)
    if step and step["attempts"] >= CONVERSATION_MAX_STEP_ATTEMPTS:
        wf.mark_run_held(
            run_id, "step_attempts_exceeded",
            f"Шаг {step_name!r} провалился {step['attempts']} раз подряд: {error_code}",
        )


def _get_text(path: str) -> str:
    """Текст разговора: аудио — через Whisper, текстовые файлы — как есть."""
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXT_EXTENSIONS:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    import diary
    return diary.transcribe(path)


def analyze(text: str) -> Tuple[Dict[str, Any], str]:
    """Разбор разговора через LLM.

    Возвращает (info, classification). classification — ЗАКРЫТЫЙ набор
    исходов (SUCCESS/PARTIAL/FAILED/INVALID_JSON/TIMEOUT — см. миграцию 9 в
    db.py): {} от модели, невалидный JSON и реальный сбой запроса — это
    РАЗНЫЕ вещи, и раньше все они схлопывались в один и тот же {} с
    "ok": True на выходе — то есть провал анализа выглядел как успех.
    """
    import models
    provider = "local" if config.MODE == "offline" else (
        "anthropic" if config.has_provider_access("anthropic") else "openai")
    model = (config.local_routine_model() if provider == "local"
             else config.MODEL_CLAUDE_FAST if provider == "anthropic"
             else config.MODEL_GPT)
    try:
        answer = models.query_agent(
            provider=provider, model=model, role=ANALYSIS_ROLE,
            task=f"Разговор:\n\n{text[:6000]}")
    except Exception as e:
        if _looks_like_timeout(e):
            log_module.log_warning(f"Conversation analysis timed out: {e}")
            return {}, "TIMEOUT"
        log_module.log_warning(f"Conversation analysis failed: {e}")
        return {}, "FAILED"

    start, end = answer.find("{"), answer.rfind("}")
    if start == -1 or end <= start:
        return {}, "INVALID_JSON"
    try:
        info = json.loads(answer[start:end + 1])
    except json.JSONDecodeError:
        return {}, "INVALID_JSON"
    if not isinstance(info, dict) or not info:
        return {}, "INVALID_JSON"

    # Структурированный ответ модели — недоверенные данные: null/число
    # не должно навсегда оставлять уже захваченный analyze-шаг в RUNNING.
    for field in ("клиент", "суть", "следующий_шаг", "срок"):
        if field in info and not isinstance(info[field], str):
            return {}, "INVALID_JSON"
    raw_agreements = info.get("договорённости", [])
    if not isinstance(raw_agreements, list) or not all(isinstance(a, str) for a in raw_agreements):
        return {}, "INVALID_JSON"
    client = info.get("клиент", "").strip()
    agreements = [a.strip() for a in raw_agreements if a.strip()]
    next_step = info.get("следующий_шаг", "").strip()
    summary = info.get("суть", "").strip()
    info = {"клиент": client, "суть": summary, "договорённости": agreements,
            "следующий_шаг": next_step, "срок": info.get("срок", "").strip()}
    has_real_content = bool((client and client != "неизвестен") or agreements or next_step or summary)
    return info, ("SUCCESS" if has_real_content else "PARTIAL")


def _write_conversation_note(original_name: str, source_id: str, text: str, info: Dict[str, Any]) -> str:
    """Заметка тоже с uuid-префиксом — вторая защита от перезаписи: два
    исходника с одинаковым stem раньше давали одну и ту же заметку."""
    client = (info.get("клиент") or "неизвестен").strip()
    agreements = [a for a in info.get("договорённости", []) if isinstance(a, str) and a.strip()]
    next_step = (info.get("следующий_шаг") or "").strip()
    due = (info.get("срок") or "").strip()

    transcripts = ensure_dirs()
    stem = os.path.splitext(original_name)[0]
    note_path = os.path.join(transcripts, f"{source_id}__{stem}.md")
    when = datetime.now().strftime("%d.%m.%Y %H:%M")
    lines = [f"# Разговор: {client} — {when}", ""]
    if info.get("суть"):
        lines.extend([f"**Суть:** {info['суть']}", ""])
    if agreements:
        lines.extend([
            "**Договорённости:**",
            *[f"- {item}" for item in agreements],
            "",
        ])
    if next_step:
        lines.extend([
            f"**Следующий шаг:** {next_step}" + (f" ({due})" if due else ""),
            "",
        ])
    lines.extend(["---", "", text, ""])
    storage.save_text(note_path, "\n".join(lines))
    return note_path


def process_conversation(path: str) -> Dict[str, Any]:
    """Полный цикл для одного файла разговора.

    Принимает и уже переименованный ("<uuid>__имя"), и "сырой" путь — если
    имя ещё не в форме identity, переименовывает на месте сама (нужно и для
    process_new_conversations(), и для screenshots.py, который вызывает эту
    функцию напрямую на файле, которого process_new_conversations() ещё не
    видел)."""
    path = os.path.abspath(path)
    name = os.path.basename(path)
    parsed = _split_uuid_prefix(name)
    if parsed is None:
        original_name = name
        source_id = uuid.uuid4().hex
        new_path = os.path.join(os.path.dirname(path), f"{source_id}__{original_name}")
        os.rename(path, new_path)
        path = new_path
    else:
        source_id, original_name = parsed

    content_hash = _content_hash(path)
    # АУДИТ-КОДА-2026-08-23.md, DIA-02: run раньше ключевался по source_id
    # (случайный uuid, назначаемый заново каждому НОВОМУ имени файла) — тот
    # же байт-в-байт разговор под другим именем получал другой source_id и
    # обрабатывался (LLM, заметка, задача) заново, дублируя все побочные
    # эффекты. source_id остаётся отдельным identity САМОГО ФАЙЛА на диске
    # (переименование защищает от перезаписи — см. докстринг модуля), но
    # workflow-run теперь ключуется по содержимому, как и у diary.py
    # (start_or_get_run("diary", fhash, fhash)) — так повторный файл с тем
    # же содержимым находит уже существующий/завершённый run и не
    # запускает обработку заново.
    run = wf.start_or_get_run("conversation", content_hash, content_hash)

    if run["state"] == "COMMITTED":
        return {"file": original_name, "ok": True, "skipped": True,
                "skip_reason": "already_committed"}
    if run["state"] == "HELD":
        return {
            "file": original_name, "ok": False, "skipped": True,
            "skip_reason": "workflow_held",
            "error": "Обработка приостановлена после повторных ошибок — нужна проверка.",
        }

    wf.mark_run_processing(run["id"])

    # --- read: транскрипция/чтение текста ---
    # АУДИТ-КОДА-2026-08-23.md, DIA-03/DIA-05: begin_step() теперь атомарно
    # захватывает шаг и говорит, выиграл ли ЭТОТ вызов гонку — важно здесь
    # и для process_new_conversations() (один и тот же файл может попасть
    # в два скана подряд), и для screenshots.py, который вызывает
    # process_conversation() напрямую, минуя _processing_lock.
    read_step = wf.get_step(run["id"], "read")
    if read_step is not None and read_step["state"] == "DONE":
        text = str(json.loads(read_step["output_ref"] or "{}").get("text", ""))
    else:
        claim = wf.begin_step(run["id"], "read")
        if not claim["claimed"]:
            return {"file": original_name, "ok": True, "skipped": True,
                    "skip_reason": "race_lost"}
        try:
            text = _get_text(path)
        except Exception as e:
            log_module.log_error(f"Conversation read failed ({original_name}): {e}")
            _fail_conversation_step(run["id"], "read", type(e).__name__, str(e)[:300])
            return {"file": original_name, "ok": False,
                    "error": "не удалось прочитать/расшифровать файл"}
        if not text:
            # Пустой текст — факт, не временный сбой: файл действительно
            # пуст, повторять расшифровку/чтение нет смысла.
            wf.complete_step(run["id"], "read", output_ref=json.dumps({"text": ""}))
            wf.mark_run_held(run["id"], "empty_text", "Файл прочитан, но текст пуст")
            return {"file": original_name, "ok": False, "error": "пустой текст"}
        wf.complete_step(run["id"], "read", output_ref=json.dumps({"text": text}, ensure_ascii=False))

    # --- analyze: LLM + классификация (SUCCESS/PARTIAL/FAILED/INVALID_JSON/TIMEOUT) ---
    analyze_step = wf.get_step(run["id"], "analyze")
    if analyze_step is not None and analyze_step["state"] == "DONE":
        info = json.loads(analyze_step["output_ref"] or "{}")
        classification = analyze_step["classification"]
    else:
        claim = wf.begin_step(run["id"], "analyze")
        if not claim["claimed"]:
            return {"file": original_name, "ok": True, "skipped": True,
                    "skip_reason": "race_lost"}
        info, classification = analyze(text)
        if classification in ("SUCCESS", "PARTIAL"):
            wf.complete_step(
                run["id"], "analyze",
                output_ref=json.dumps(info, ensure_ascii=False),
                classification=classification,
            )
        else:
            _fail_conversation_step(
                run["id"], "analyze", classification.lower(),
                "Модель не вернула пригодный для использования разбор",
                classification=classification,
            )

    if not wf.is_step_done(run["id"], "analyze"):
        # Транскрипт уже надёжно сохранён — и в workflow_steps.output_ref
        # шага "read" (SQLite), и в самом исходном файле (переименован,
        # но никогда не перезаписывается). Разбор/граф/память/задача
        # откладываются до успешного анализа на одном из следующих
        # плановых сканов (авто-retry — см. process_new_conversations()),
        # а не подставляются фейковыми дефолтами, как раньше.
        return {
            "file": original_name, "ok": False, "pending": True,
            "classification": classification,
            "error": "Расшифровка сохранена, разбор не завершён и будет повторён.",
            "client": None, "agreements": [], "next_step": "", "task": None,
            "note": None,
        }

    client = (info.get("клиент") or "неизвестен").strip()
    agreements = [a for a in info.get("договорённости", []) if isinstance(a, str) and a.strip()]
    next_step = (info.get("следующий_шаг") or "").strip()
    due = (info.get("срок") or "").strip()

    # --- commit_note: расшифровка + разбор в читаемом .md ---
    commit_note_step = wf.get_step(run["id"], "commit_note")
    if commit_note_step is not None and commit_note_step["state"] == "DONE":
        note_path = json.loads(commit_note_step["output_ref"] or "{}").get("note_path")
    else:
        note_path = None
        if wf.begin_step(run["id"], "commit_note")["claimed"]:
            try:
                note_path = _write_conversation_note(original_name, source_id, text, info)
                wf.complete_step(run["id"], "commit_note", output_ref=json.dumps({"note_path": note_path}))
            except OSError as e:
                log_module.log_warning(f"Note write failed: {e}")
                _fail_conversation_step(run["id"], "commit_note", type(e).__name__, str(e)[:300])
                note_path = None

    # --- graph_memory: договорённости → граф знаний и личная память ---
    if not wf.is_step_done(run["id"], "graph_memory") and \
            wf.begin_step(run["id"], "graph_memory")["claimed"]:
        try:
            import knowledge_graph
            triples = [(client, "договорённость", a) for a in agreements]
            if next_step:
                triples.append((client, "следующий шаг", next_step))
            knowledge_graph.add_triples(triples, source=original_name)
            import diary
            facts = [f"{client}: {a}" for a in agreements]
            # Workflow идентифицируется содержимым: повтор под другим именем
            # не должен получить новый маркер после сбоя complete_step().
            diary.append_to_personal_memory(facts, run_marker=f"conversation:{content_hash}")
            wf.complete_step(run["id"], "graph_memory")
        except Exception as e:
            log_module.log_warning(f"Graph/memory update failed: {e}")
            _fail_conversation_step(run["id"], "graph_memory", type(e).__name__, str(e)[:300])

    # --- task: следующий шаг → задача (атомарно вместе с complete_step) ---
    task = None
    if not wf.is_step_done(run["id"], "task") and \
            wf.begin_step(run["id"], "task")["claimed"]:
        try:
            if next_step:
                import tasks_planner
                with db.transaction() as c:
                    task = tasks_planner.add_task(f"{next_step} ({client})", due, conn=c)
                    wf.complete_step(run["id"], "task", conn=c)
            else:
                wf.complete_step(run["id"], "task")
        except Exception as e:
            log_module.log_warning(f"Task add failed: {e}")
            _fail_conversation_step(run["id"], "task", type(e).__name__, str(e)[:300])

    committed = wf.commit_if_all_done(
        run["id"], ["read", "analyze", "commit_note", "graph_memory", "task"],
    )

    complete = committed["state"] == "COMMITTED"
    log_module.log_info(f"Conversation workflow: {'committed' if complete else 'pending'}")
    return {
        "file": original_name, "ok": complete, "pending": not complete, "client": client,
        "classification": classification,
        "summary": info.get("суть", ""), "agreements": agreements,
        "next_step": next_step, "task": task, "note": note_path,
    }


def process_new_conversations() -> List[Dict[str, Any]]:
    """Обработать все новые/незавершённые файлы в папке разговоров."""
    # Upload, ручная кнопка и фоновый cron могут прийти одновременно. Весь
    # read-process-save цикл single-flight: один исходник не создаст две задачи.
    with _processing_lock:
        ensure_dirs()
        import diary
        results = []
        for name in sorted(os.listdir(CONVERSATIONS_DIR)):
            path = os.path.join(CONVERSATIONS_DIR, name)
            if not os.path.isfile(path) or name.startswith("."):
                continue

            parsed = _split_uuid_prefix(name)
            if parsed is None:
                ext = os.path.splitext(name)[1].lower()
                if ext not in (diary.AUDIO_EXTENSIONS | TEXT_EXTENSIONS):
                    continue
                # Первое обнаружение — process_conversation() сама
                # переименует файл под identity перед обработкой.
            else:
                # АУДИТ-КОДА-2026-08-23.md, DIA-02: короткий путь теперь по
                # content_hash, а не по source_id из имени файла — run
                # ключуется содержимым (см. process_conversation()), и
                # совпадение имени/uuid-префикса больше ничего не говорит
                # о run'е сам по себе.
                existing_run = wf.find_run("conversation", _content_hash(path))
                if existing_run is not None and existing_run["state"] in ("COMMITTED", "HELD"):
                    continue  # уже завершено или ждёт человека — не трогаем

            try:
                results.append(process_conversation(path))
            except Exception as e:
                log_module.log_error(f"Conversation failed ({name}): {e}")
                results.append({"file": name, "ok": False, "error": str(e)})
        return results


def list_transcripts() -> List[str]:
    transcripts = ensure_dirs()
    return sorted((n for n in os.listdir(transcripts) if n.endswith(".md")), reverse=True)
