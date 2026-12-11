# -*- coding: utf-8 -*-
"""
Аудио-дневник: расшифровка голосовых заметок, дневниковые записи, личная память.

Как это работает:
1. Аудио/видео попадает в data/diary (запись из интерфейса или просто
   перетащить файл — голосовую заметку с телефона, диктофона и т.д.).
2. transcribe() расшифровывает запись локально через faster-whisper
   (интернет не нужен, модель скачивается один раз).
3. Текст сохраняется дневниковой заметкой (markdown с датой) в DIARY_NOTES_DIR —
   можно указать папку Obsidian, тогда дневник будет прямо в хранилище.
4. Локальная LLM извлекает важные факты и дописывает их в файл личной памяти
   (PERSONAL_MEMORY_FILE). Агенты видят эту память в каждой задаче.

process_new_recordings() обрабатывает все новые записи — вызывается после
загрузки файла и по расписанию.
"""

import os
import difflib
import re
import json
import hashlib
import unicodedata
import importlib.util
import subprocess
import threading
import shutil
import time
import stat
from datetime import datetime
from typing import Any, Dict, List, Optional

import config
import db
import identity
import logger as log_module
import repo_workflow
import storage

# Сколько раз подряд можно провалить один и тот же workflow-шаг (память/
# граф/задачи), прежде чем перестать пытаться автоматически и уйти в HELD —
# ждать, пока не разберутся руками (см. process_recording, АУДИТ REL-02).
DIARY_MAX_STEP_ATTEMPTS = 5

# Один файл обрабатывается строго по одному за раз — защита от дублей при
# одновременном вызове (загрузка + расписание).
_process_lock = threading.Lock()

# Расширения, которые умеем расшифровывать
AUDIO_EXTENSIONS = {
    ".webm", ".mp3", ".m4a", ".wav", ".ogg", ".mp4", ".aac", ".flac",
    ".opus", ".oga", ".amr", ".3gp", ".mov", ".mkv", ".m4v", ".wma", ".mpeg", ".mpga",
}

# Ленивая загрузка модели Whisper (тяжёлая, грузим один раз)
_whisper_model: Optional[Any] = None
_whisper_probe: Dict[str, Any] = {"at": 0.0, "ready": False}

# Журнал обработанных файлов, чтобы не расшифровывать повторно
def _processed_index_path() -> str:
    return os.path.join(os.path.dirname(config.PERSONAL_MEMORY_FILE), "diary-index.json")


def _whisper_cache_root() -> str:
    """Корень кэша Hugging Face для ускорения повторной транскрибации."""
    path = os.path.expanduser(str(config.WHISPER_CACHE_DIR or "").strip())
    if not path:
        path = os.path.join(os.path.expanduser("~"), ".cache", "huggingface")
    return path


def _whisper_cache_env() -> dict[str, str]:
    """Переменные окружения для predictable-использования одного кэша Whisper."""
    cache_root = _whisper_cache_root()
    cache_hub = os.path.join(cache_root, "hub")
    os.makedirs(cache_hub, exist_ok=True)
    # Старайся использовать единый кэш независимо от запуска в основном
    # окружении или из whisper-worker.
    env = os.environ.copy()
    # Явно переопределяем пути, а не только добавляем defaults:
    # если у пользователя в окружении задано «чужое» HF_HOME, модель
    # может «теряться» между запусками и снова качаться.
    env["HF_HUB_CACHE"] = cache_hub
    env["HF_HUB_HOME"] = cache_root
    env["HF_HOME"] = cache_root
    env["TRANSFORMERS_CACHE"] = cache_hub
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    return env


def _format_bytes(size_bytes: int) -> str:
    """Человеческий формат размера для UI."""
    value = max(0, int(size_bytes or 0))
    if value < 1024:
        return f"{value} B"
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024:
            return f"{value:.1f} {unit}"
    return f"{value:.1f} PB"


def _dir_size_bytes(path: str) -> tuple[int, int]:
    """Размер каталога и число файлов (байты, количество)."""
    if not path or not os.path.isdir(path):
        return 0, 0

    total_bytes = 0
    total_files = 0
    for root, _dirs, files in os.walk(path):
        # Игнорируем служебные скрытые каталоги, чтобы считать только полезный кэш.
        # Это делает диагностические цифры стабильнее в тестах и для пользовательского UI.
        _dirs[:] = [name for name in _dirs if not name.startswith(".")]
        if os.path.basename(root).startswith("."):
            continue
        for filename in files:
            if filename.startswith("."):
                continue
            file_path = os.path.join(root, filename)
            try:
                st = os.stat(file_path)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_size < 0:
                continue
            total_bytes += st.st_size
            total_files += 1
    return total_bytes, total_files


def whisper_cache_status() -> Dict[str, Any]:
    """Диагностика состояния HF-кэша Whisper для UI и API."""
    cache_root = _whisper_cache_root()
    cache_hub = os.path.join(cache_root, "hub")
    size_bytes, files_count = _dir_size_bytes(cache_hub)
    return {
        "cache_root": cache_root,
        "cache_hub": cache_hub,
        "cached": whisper_model_cached(),
        "exists": bool(os.path.isdir(cache_root)),
        "exists_hub": bool(os.path.isdir(cache_hub)),
        "files": files_count,
        "size_bytes": size_bytes,
        "size_human": _format_bytes(size_bytes),
    }


def clear_whisper_cache(dry_run: bool = False) -> Dict[str, Any]:
    """Очистка локального HF-кэша Whisper (без затрагивания других сервисов)."""
    cache_root = _whisper_cache_root()
    cache_hub = os.path.join(cache_root, "hub")
    removed_bytes, removed_files = _dir_size_bytes(cache_hub)
    if not os.path.isdir(cache_hub):
        return {
            "cache_root": cache_root,
            "removed_bytes": 0,
            "removed_files": 0,
            "size_human": _format_bytes(0),
            "dry_run": bool(dry_run),
        }

    if dry_run:
        return {
            "cache_root": cache_root,
            "removed_bytes": removed_bytes,
            "removed_files": removed_files,
            "size_human": _format_bytes(removed_bytes),
            "dry_run": True,
        }

    shutil.rmtree(cache_hub, ignore_errors=True)
    os.makedirs(cache_hub, exist_ok=True)
    return {
        "cache_root": cache_root,
        "removed_bytes": removed_bytes,
        "removed_files": removed_files,
        "size_human": _format_bytes(removed_bytes),
        "dry_run": False,
    }


# ===== Расшифровка =====

def get_whisper_model() -> Any:
    """Загрузить модель faster-whisper (один раз)."""
    global _whisper_model
    if _whisper_model is None:
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise RuntimeError(
                "Компонент распознавания речи пока не готов. "
                "Перезапусти Джарвис: он установит его отдельно и безопасно."
            )
        os.environ.update(_whisper_cache_env())
        log_module.log_info(f"Loading Whisper model: {config.WHISPER_MODEL}")
        _whisper_model = WhisperModel(
            config.WHISPER_MODEL,
            device=config.WHISPER_DEVICE,
            compute_type=config.WHISPER_COMPUTE_TYPE,
        )
    return _whisper_model


def _sidecar_ready(force: bool = False) -> bool:
    """Готов ли faster-whisper в отдельном окружении."""
    now = time.monotonic()
    if not force and now - float(_whisper_probe["at"]) < 5:
        return bool(_whisper_probe["ready"])
    python = config.WHISPER_PYTHON
    ready = False
    if os.path.isfile(python) and os.access(python, os.X_OK):
        try:
            probe = subprocess.run(
                [python, "-c", "import faster_whisper"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_whisper_cache_env(),
                timeout=8,
                check=False,
            )
            ready = probe.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ready = False
    _whisper_probe.update({"at": now, "ready": ready})
    return ready


def whisper_status() -> Dict[str, Any]:
    """Состояние голосового движка без загрузки тяжёлой модели."""
    local = importlib.util.find_spec("faster_whisper") is not None
    sidecar = _sidecar_ready()
    installing = False
    pid_path = os.path.join(os.path.dirname(__file__), "logs", "whisper-install.pid")
    try:
        with open(pid_path, "r", encoding="utf-8") as stream:
            pid = int(stream.read().strip())
        os.kill(pid, 0)
        installing = True
    except (OSError, ValueError):
        installing = False
    state = "ready" if local or sidecar else "installing" if installing else "missing"
    return {
        "available": local or sidecar,
        "state": state,
        "model": config.WHISPER_MODEL,
        "cached": whisper_model_cached(),
        "busy": _process_lock.locked(),
        "backend": "основное окружение" if local else "изолированное окружение",
        "python": "" if local else config.WHISPER_PYTHON,
    }


def _iter_whisper_snapshot_roots() -> list[str]:
    """Возможные корни локального HF-кэша (без сети)."""
    root_candidates = []
    hf_hub_cache = os.environ.get("HF_HUB_CACHE")
    hf_home = os.environ.get("HF_HOME")
    hf_hub_default = os.environ.get("HF_HUB_HOME") or None
    root_candidates.extend([hf_hub_cache, hf_home, hf_hub_default])

    if not any(root_candidates):
        root_candidates.append(os.path.join(_whisper_cache_root(), "hub"))
        root_candidates.append(os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub"))
        try:
            from huggingface_hub.constants import HF_HUB_CACHE
            root_candidates.insert(0, HF_HUB_CACHE)
        except Exception:
            pass

    roots = []
    for candidate in root_candidates:
        if not candidate:
            continue
        root = os.path.expanduser(candidate)
        # Часть установок хранит кэш прямо в hub/.
        if os.path.basename(root) != "hub":
            roots.append(root)
            roots.append(os.path.join(root, "hub"))
        else:
            roots.append(root)
    # Базовый fallback добавляем только когда не заданы пользовательские
    # переменные окружения (иначе можем увидеть "готово" из старого случайного кэша).
    if not any(root_candidates):
        roots.append(os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub"))

    normalized = []
    for root in roots:
        if root and os.path.isdir(root) and root not in normalized:
            normalized.append(root)
    return normalized


def _snapshot_has_payload(snapshot_dir: str) -> bool:
    """Есть ли в ревизии минимальный комплект файлов модели."""
    try:
        for entry in os.listdir(snapshot_dir):
            if entry.startswith("README"):
                continue
            if entry.lower().endswith((".bin", ".pt", ".safetensors", ".onnx")):
                return True
            if entry in {"config.json", "tokenizer.json", "vocabulary.txt", "README.md"}:
                return True
    except OSError:
        return False
    return False


def whisper_model_cached(model: str | None = None) -> bool:
    """Проверить локальный кэш Whisper без сети и без загрузки модели в память."""
    model = str(config.WHISPER_MODEL if model is None else model or "").strip()
    if os.path.isdir(os.path.expanduser(model)):
        return True
    if not model:
        return False

    repo = model if "/" in model else f"Systran/faster-whisper-{model}"
    repo_folder = "models--" + repo.replace("/", "--")

    for root in _iter_whisper_snapshot_roots():
        snapshots = os.path.join(os.path.expanduser(root), repo_folder, "snapshots")
        if not os.path.isdir(snapshots):
            continue
        try:
            for revision in os.listdir(snapshots):
                if _snapshot_has_payload(os.path.join(snapshots, revision)):
                    return True
        except OSError:
            continue
    return False


def _transcribe_sidecar(audio_path: str) -> str:
    """Расшифровка отдельным Python, чтобы зависимости не затрагивали сервер."""
    worker = os.path.join(os.path.dirname(__file__), "whisper_worker.py")
    result = subprocess.run(
        [
            config.WHISPER_PYTHON,
            worker,
            audio_path,
            config.WHISPER_MODEL,
            config.WHISPER_DEVICE,
            config.WHISPER_COMPUTE_TYPE,
        ],
        env=_whisper_cache_env(),
        capture_output=True,
        text=True,
        timeout=int(getattr(config, "WHISPER_TRANSCRIBE_TIMEOUT_SECONDS", 60 * 60)),
        check=False,
    )
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    try:
        payload = json.loads(lines[-1]) if lines else {}
    except json.JSONDecodeError:
        payload = {}
    if result.returncode != 0 or payload.get("error"):
        detail = payload.get("error") or result.stderr.strip() or "неизвестная ошибка"
        raise RuntimeError(f"Whisper не смог расшифровать запись: {detail}")
    return str(payload.get("text", "")).strip()


def transcribe(audio_path: str) -> str:
    """Расшифровать аудио/видео файл в текст (офлайн)."""
    if not os.path.exists(audio_path):
        raise FileNotFoundError(audio_path)

    if importlib.util.find_spec("faster_whisper") is None and _sidecar_ready():
        text = _transcribe_sidecar(audio_path)
        log_module.log_info(
            f"Transcribed in isolated Whisper: {os.path.basename(audio_path)}: {len(text)} chars"
        )
        return text

    model = get_whisper_model()
    segments, info = model.transcribe(
        audio_path,
        language="ru",
        vad_filter=True,
        condition_on_previous_text=False,  # меньше «зацикливания» и выдумок на неясной речи
        temperature=0.0,                    # стабильнее, без фантазий
    )
    text = " ".join(segment.text.strip() for segment in segments).strip()
    log_module.log_info(
        f"Transcribed {os.path.basename(audio_path)}: {len(text)} chars"
    )
    return text


# ===== Дневниковые заметки =====

def _diary_run_marker(run_marker: str) -> str:
    return f"<!-- diary-run:{run_marker} -->" if run_marker else ""


def save_diary_note(
    text: str, source_file: str = "", when: Optional[datetime] = None,
    *, run_marker: str = "", recording_hash: str = "",
) -> str:
    """
    Сохранить расшифровку как дневниковую заметку.
    Заметки группируются по дням: один файл = один день, записи дописываются.
    Возвращает путь к заметке.

    `run_marker` (обычно content-hash записи) — необязательная защита от
    повторного дописывания того же самого содержимого при повторном вызове
    (workflow-резюме после крэша между записью заметки и коммитом шага
    "transcribe", см. process_recording). Без run_marker поведение прежнее —
    дописывает всегда, как и раньше (совместимо с conversations.py и тестами,
    которые вызывают эту функцию напрямую)."""
    when = when or datetime.now()
    os.makedirs(config.DIARY_NOTES_DIR, exist_ok=True)

    note_path = os.path.join(config.DIARY_NOTES_DIR, f"{when.strftime('%Y-%m-%d')}.md")
    marker = _diary_run_marker(run_marker)
    is_new = not os.path.exists(note_path)

    entry_lines = [
        f"\n## 🎙 {when.strftime('%H:%M')}",
    ]
    if source_file:
        entry_lines.append(f"*Запись: {os.path.basename(source_file)}*")
    entry_lines.append("")
    entry_lines.append(text.strip())
    if marker:
        entry_lines.append(marker)
    elif recording_hash:
        entry_lines.append(f"<!-- diary-audio:{recording_hash} -->")
    entry_lines.append("")

    # АУДИТ-КОДА-2026-08-23.md, DIA-04: раньше проверка маркера
    # (_file_contains_marker) и сама запись (open(..., "a")) были двумя
    # отдельными действиями без единого лока — окно между ними позволяло
    # двум одновременным вызовам обоим увидеть маркер отсутствующим и
    # обоим дописать. storage.append_text_once() делает проверку и запись
    # под одним и тем же захватом лока на путь.
    header = f"# Дневник — {when.strftime('%d.%m.%Y')}\n" if is_new else ""
    storage.append_text_once(note_path, marker, header + "\n".join(entry_lines))

    log_module.log_info(f"Diary note saved: {note_path}")
    return note_path


# ===== Личная память =====

MEMORY_EXTRACTION_ROLE = (
    identity.UNIVERSAL_AGENT_ROLE
    + " В этой задаче ты личный ассистент-архивариус. "
    "Из дневниковой записи выдели только ВАЖНОЕ, что стоит помнить долго: "
    "договорённости, имена и детали клиентов, планы, дедлайны, решения, идеи, выводы. "
    "Пиши кратко, маркированным списком, каждый факт с новой строки, по-русски. "
    "Если ничего важного нет — ответь ровно: НЕТ ВАЖНОГО."
)


def extract_memory(text: str) -> List[str]:
    """Извлечь важные факты из текста через LLM (локальную или облачную)."""
    import models  # локальный импорт, чтобы избежать циклов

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
            provider=provider,
            model=model,
            role=MEMORY_EXTRACTION_ROLE,
            task=f"Дневниковая запись:\n\n{text}",
        )
    except Exception as e:
        # АУДИТ-КОДА-2026-08-23.md, DIA-01: сбой самого ВЫЗОВА модели тихо
        # превращался в "фактов нет" — неотличимо от честной пустой записи.
        # process_recording() уже оборачивает extract_memory() в try/except
        # с _fail_diary_step() → retry → HELD, но перехватывать было нечего.
        log_module.log_warning(f"Memory extraction failed: {e}")
        raise

    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Модель не вернула результат извлечения памяти")
    if answer.strip().upper().rstrip(".! ") == "НЕТ ВАЖНОГО":
        return []

    facts = [
        line.strip().lstrip("-•*").strip()
        for line in answer.splitlines()
        if line.strip().lstrip("-•*").strip()
    ]
    if not facts:
        raise ValueError("Модель не вернула факты или явное 'НЕТ ВАЖНОГО'")
    return facts


TASK_EXTRACTION_ROLE = (
    identity.UNIVERSAL_AGENT_ROLE
    + " Из дневниковой записи выдели КОНКРЕТНЫЕ дела, которые "
    "человек собирается или должен сделать (позвонить, написать, отправить подборку, "
    "встретиться, проверить, перезвонить, подготовить). "
    "В план автора включай только его собственные дела. Обещание другого участника относится к ожиданиям. "
    "Верни СТРОГО JSON-массив: [{\"text\":\"что сделать\",\"due\":\"срок словами или пусто\"}]. "
    "Срок указывай, только если он назван в записи (например: сегодня 15:00, завтра, 18.07). "
    "Без пояснений и текста вокруг. Если дел нет — верни []."
)


def extract_tasks(text: str) -> List[Dict[str, str]]:
    """Извлечь из записи список дел (через LLM). Возвращает [{text, due}]."""
    import models
    provider = "local" if config.MODE == "offline" else (
        "anthropic" if config.has_provider_access("anthropic") else "openai"
    )
    model = (
        config.MODEL_LOCAL if provider == "local"
        else config.MODEL_CLAUDE_FAST if provider == "anthropic"
        else config.MODEL_GPT
    )
    try:
        answer = models.query_agent(
            provider=provider, model=model,
            role=TASK_EXTRACTION_ROLE, task=f"Дневниковая запись:\n\n{text}",
        )
    except Exception as e:
        # АУДИТ-КОДА-2026-08-23.md, DIA-01: см. тот же комментарий в
        # extract_memory() выше — сбой вызова модели должен доходить до
        # process_recording()'s try/except → _fail_diary_step(), а не
        # тихо становиться "дел нет".
        log_module.log_warning(f"Task extraction failed: {e}")
        raise

    m = re.search(r"\[.*\]", answer, re.S)
    if not m:
        raise ValueError("Модель не вернула JSON-массив задач")
    try:
        items = json.loads(m.group(0))
    except (ValueError, TypeError) as exc:
        raise ValueError("Модель вернула повреждённый JSON задач") from exc
    if not isinstance(items, list):
        raise ValueError("Результат извлечения задач должен быть списком")
    out = []
    for it in items:
        if (not isinstance(it, dict) or not isinstance(it.get("text"), str)
                or not it["text"].strip()
                or (it.get("due") is not None and not isinstance(it["due"], str))):
            raise ValueError("Модель вернула неверную структуру задачи")
        out.append({"text": it["text"].strip()[:200],
                    "due": (it.get("due") or "").strip()})
    return out


def _extract_other_tasks(text: str, audio_path: str) -> List[Dict[str, str]]:
    # Явные обещания попадают в карточки с идентификатором источника.
    # Остальные поручения по-прежнему добавляет штатный разбор дневника.
    import diary_pledges
    remainder = diary_pledges.without_pledges(text, os.path.basename(audio_path))
    return extract_tasks(remainder) if re.search(r"\w", remainder) else []


def append_to_personal_memory(
    facts: List[str], when: Optional[datetime] = None, *, run_marker: str = "",
) -> None:
    """Дописать факты в файл личной памяти.

    `run_marker` — как и в save_diary_note: без него поведение не меняется
    (используется conversations.py и напрямую тестами), с ним — повторный
    вызов с тем же run_marker не дублирует факты, даже если крэш случился
    между этой записью и коммитом workflow-шага "memory"."""
    if not facts:
        return
    when = when or datetime.now()
    os.makedirs(os.path.dirname(config.PERSONAL_MEMORY_FILE), exist_ok=True)

    marker = _diary_run_marker(run_marker)
    is_new = not os.path.exists(config.PERSONAL_MEMORY_FILE)
    lines = []
    if is_new:
        lines.append("# 🧠 Личная память\n\nВажное из дневника. Агенты видят этот файл.\n")
    lines.append(f"\n## {when.strftime('%d.%m.%Y')}\n")
    lines.extend(f"- {fact}\n" for fact in facts)
    if marker:
        lines.append(f"{marker}\n")
    # АУДИТ-КОДА-2026-08-23.md, DIA-04: проверка маркера и запись — под
    # одним и тем же локом (storage.append_text_once), а не раздельно, как
    # раньше (_file_contains_marker затем storage.append_text) — иначе два
    # одновременных вызова оба видят маркер отсутствующим и оба дописывают,
    # дублируя факты.
    if not storage.append_text_once(config.PERSONAL_MEMORY_FILE, marker, "".join(lines)):
        return

    log_module.log_info(f"Personal memory: +{len(facts)} facts")


def clear_personal_memory() -> None:
    """Полностью очистить файл личной памяти."""
    try:
        os.makedirs(os.path.dirname(config.PERSONAL_MEMORY_FILE), exist_ok=True)
        storage.save_text(config.PERSONAL_MEMORY_FILE, "")
    except OSError as exc:
        raise RuntimeError(f"Не удалось очистить личную память: {exc}") from exc


def get_personal_memory(max_chars: int = 4000) -> str:
    """
    Личная память для контекста агентов (последние записи, до max_chars).
    Возвращает пустую строку, если памяти ещё нет.
    """
    path = config.PERSONAL_MEMORY_FILE
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read().strip()
    except OSError as e:
        log_module.log_warning(f"Cannot read personal memory: {e}")
        return ""

    if len(content) > max_chars:
        content = "…(старые записи скрыты)…\n" + content[-max_chars:]
    return content


def _normalize_text(text: str) -> str:
    """Нормализовать текст для поиска: NFC, нижний регистр и единые ё/е."""
    normalized = unicodedata.normalize("NFC", str(text))
    normalized = normalized.lower().replace("ё", "е")
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _match_score(haystack: str, query_terms: list[str], raw_query: str) -> int:
    """Скоринг совпадений для поиска по памяти."""
    if not haystack or not query_terms:
        return 0

    score = 0
    if raw_query and raw_query in haystack:
        # Непосредственная фраза обычно наиболее релевантна.
        score += 85

    words = haystack.split()
    word_set = set(words)
    matched_terms = 0

    for i in range(len(query_terms) - 1):
        phrase = f"{query_terms[i]} {query_terms[i + 1]}"
        if phrase in haystack:
            score += 28

    for term in query_terms:
        if not term:
            continue
        if term in word_set:
            matched_terms += 1
            score += 44
            if f" {term}" in f" {haystack} ":
                score += 4
            if haystack.startswith(term):
                score += 2
            continue

        # Частичный/fuzzy fallback: помогает при опечатках и разных окончаниях.
        best_ratio = 0.0
        for word in words:
            if len(word) < 3 or len(term) < 3:
                continue
            ratio = difflib.SequenceMatcher(None, term, word).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
            if ratio >= 0.91:
                score += 30
                break
            if ratio >= 0.84:
                score += 16
                break
            if ratio >= 0.76:
                score += 8

        if best_ratio < 0.76:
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


def _trim_text(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    suffix = "…"
    return text[: max(0, limit - len(suffix))] + suffix


def search_personal_memory(
    query: str,
    max_results: int = 20,
    max_chars: int = 6000,
    context_chars: int = 160,
) -> List[Dict[str, Any]]:
    """
    Поиск по личной памяти. Возвращает результаты:
    {line, match, score, text, context}.
    """
    normalized_query = _normalize_text(query)
    if not normalized_query:
        return []

    try:
        max_results = int(max_results or 0)
    except (TypeError, ValueError):
        max_results = 20
    max_results = min(max(max_results, 1), 100)

    try:
        max_chars = int(max_chars or 0)
    except (TypeError, ValueError):
        max_chars = 6000
    max_chars = max_chars if max_chars > 0 else 6000

    try:
        context_chars = int(context_chars or 0)
    except (TypeError, ValueError):
        context_chars = 160
    context_chars = max(80, context_chars or 160)

    path = config.PERSONAL_MEMORY_FILE
    if not os.path.exists(path):
        return []

    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        log_module.log_warning(f"Cannot read personal memory for search: {e}")
        return []

    terms = [t for t in normalized_query.split() if len(t) > 1]
    if not terms:
        terms = [normalized_query]

    # Формируем индексируемые строки (пропускаем служебные заголовки).
    indexed: List[Dict[str, Any]] = []
    for line_no, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        normalized_line = _normalize_text(stripped)
        indexed.append({"line_no": line_no, "line": stripped, "normalized": normalized_line})

    results = []
    for i, item in enumerate(indexed):
        normalized_line = item["normalized"]
        score = _match_score(normalized_line, terms, normalized_query)
        if score <= 0:
            continue

        ctx_start = max(0, i - 1)
        ctx_end = min(len(indexed), i + 2)
        context_lines = [item_ctx["line"] for item_ctx in indexed[ctx_start:ctx_end]]
        context = _trim_text(" | ".join(context_lines), context_chars)

        results.append({
            "line": item["line_no"],
            "match": terms[0] if len(terms) == 1 else ", ".join(terms),
            "score": score,
            "text": _trim_text(item["line"], max_chars),
            "context": context,
        })

    results.sort(key=lambda item: (item["score"], item["line"]), reverse=True)
    return results[:max_results]


# ===== Обработка новых записей =====

def _load_processed() -> Dict[str, Any]:
    return storage.load_json(_processed_index_path(), {"processed": []})


def _save_processed(index: Dict[str, Any]) -> None:
    storage.save_json(_processed_index_path(), index)


def _file_hash(path: str) -> str:
    """MD5 содержимого файла — для дедупликации одинаковых записей."""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _noted_filenames() -> set:
    """Имена записей, которые уже попали в дневниковые заметки (по 'Запись: …')."""
    noted = set()
    d = config.DIARY_NOTES_DIR
    if not os.path.isdir(d):
        return noted
    for fn in os.listdir(d):
        if not fn.endswith(".md"):
            continue
        try:
            with open(os.path.join(d, fn), "r", encoding="utf-8") as f:
                for m in re.findall(r"Запись:\s*([^\*\n]+)", f.read()):
                    noted.add(m.strip())
        except OSError:
            continue
    return noted


def _repair_index(diary_dir: str) -> None:
    """Само-починка: индекс «обработанных» приводим в соответствие с заметками.
    Файлы, реально попавшие в дневник → помечаем по содержимому. Застрявшие
    (помечены, но заметки нет) → освобождаем, чтобы расшифровались снова."""
    with _process_lock:
        noted = _noted_filenames()
        idx = _load_processed()
        hashes = set(idx.get("hashes", []))
        processed = set(idx.get("processed", []))
        empty = set(idx.get("empty", []))
        results = dict(idx.get("results", {}))
        hash_names = dict(idx.get("hash_names", {}))

        # Прогоняем только файлы, которые реально есть в папке дневника.
        existing = set(os.listdir(diary_dir))
        missing = {
            name for name in set(processed) | set(empty) | set(results.keys())
            if name and name not in existing
        }
        for missing_name in missing:
            processed.discard(missing_name)
            empty.discard(missing_name)
            results.pop(missing_name, None)
            hash_names.pop(missing_name, None)

        # Пустые записи тоже окончательно обработаны: сохраняем их имена,
        # хотя дневниковой заметки для них закономерно нет.
        for fn in noted:
            p = os.path.join(diary_dir, fn)
            if os.path.exists(p):
                try:
                    hashes.add(_file_hash(p))
                    processed.add(fn)
                except OSError:
                    pass

        idx["hashes"] = sorted(hashes)
        idx["processed"] = sorted(processed)
        idx["empty"] = sorted(empty)
        idx["results"] = results
        idx["hash_names"] = hash_names
        _save_processed(idx)


def _status_map(
    idx: Dict[str, Any],
    processed_names: set[str],
    empty_names: set[str],
    *,
    noted_names: Optional[set[str]] = None,
) -> Dict[str, dict[str, Any]]:
    """Нормализовать статус файлов для UI и API."""
    processed_names = set(processed_names)
    empty_names = set(empty_names)
    last_results = idx.get("results", {})
    if not isinstance(last_results, dict):
        last_results = {}

    out: Dict[str, dict[str, Any]] = {}
    hash_names = idx.get("hash_names", {})
    noted = noted_names or set()
    status_names = (
        set(processed_names)
        | set(empty_names)
        | set(last_results.keys())
        | set(noted)
    )
    if isinstance(hash_names, dict):
        status_names.update({
            str(name)
            for name in hash_names.values()
            if isinstance(name, str) and name
        })

    for name in sorted(status_names):
        result = last_results.get(name, {})
        status = "new"
        reason = ""
        if name in processed_names:
            if name in empty_names:
                status = "empty"
            else:
                status = "processed"
        elif name in empty_names:
            status = "empty"
        elif isinstance(result, dict) and str(result.get("status")).strip():
            status = str(result.get("status")).strip()
        elif "reason" in result:
            status = "skipped"
            reason = str(result.get("reason") or "")

        out[name] = {
            "status": status,
            "reason": reason,
            "message": str(result.get("message") or ("Запись уже попала в дневник." if name in noted else "")),
            "updated_at": str(result.get("updated_at") or ""),
            "duration_ms": int(result.get("duration_ms") or 0),
            "note_exists": bool(name in noted),
        }
    return out


def _remove_from_index(name: str, index: Dict[str, Any]) -> Dict[str, Any]:
    """Удалить имя файла из индексов (например после удаления записи).

    Это важно для корректной пересборки и чистого UX: удалённый файл не должен
    оставаться как «обработанный».
    """
    processed = set(index.get("processed", []))
    empty = set(index.get("empty", []))
    hash_names = dict(index.get("hash_names", {}))
    results = dict(index.get("results", {}))

    processed.discard(name)
    empty.discard(name)
    hash_names.pop(name, None)
    results.pop(name, None)

    index["processed"] = sorted(processed)
    index["empty"] = sorted(empty)
    index["hash_names"] = hash_names
    index["results"] = results
    return index


def _record_processing_result(
    index: Dict[str, Any],
    name: str,
    *,
    status: str,
    reason: str,
    message: str,
    duration_ms: int = 0,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Сохранить последнюю причину/результат обработки в индексе."""
    results = dict(index.get("results", {}))
    if not isinstance(results, dict):
        results = {}
    entry = {
        "status": status,
        "reason": reason,
        "message": message,
        "duration_ms": max(0, int(duration_ms or 0)),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    if isinstance(extra, dict):
        entry.update({k: v for k, v in extra.items() if v is not None})
    results[str(name)] = entry
    index["results"] = results


def remove_from_index(name: str) -> None:
    """Убрать запись из индексной мета-информации дневника."""
    name = str(name or "").strip()
    if not name:
        return
    with _process_lock:
        index = _load_processed()
        if _remove_from_index(name, index):
            _save_processed(index)


def list_recording_statuses(recordings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Добавить к выдаче списка исходников поле status и диагностический reason."""
    index = _load_processed()
    noted = _noted_filenames()
    status_entries = _status_map(
        index,
        set(index.get("processed", [])),
        set(index.get("empty", [])),
        noted_names=noted,
    )
    out = []
    for item in recordings:
        entry = dict(item)
        name = entry.get("name")
        if name:
            s = status_entries.get(name, {"status": "new", "reason": "", "message": "", "note_exists": False})
            entry.update({
                "status": s["status"],
                "skip_reason": s["reason"],
                "skip_message": s["message"],
                "note_exists": bool(s.get("note_exists", False)),
            })
        else:
            entry.update({"status": "new", "skip_reason": "", "skip_message": "", "note_exists": False})
        out.append(entry)
    return out


def process_recording(audio_path: str, *, force: bool = False) -> Dict[str, Any]:
    """
    Полный цикл для одной записи: расшифровка → заметка → память → граф → задачи.

    Дедуп по СОДЕРЖИМОМУ: одинаковый файл не расшифровывается дважды, даже под
    другим именем (diary-index.json, как и раньше — быстрый путь для уже
    полностью завершённых записей, включая всё, что было обработано до этого
    рефакторинга).

    Для НОВЫХ записей (ещё не в diary-index.json) шаги извлечения —
    memory/graph/tasks — идут через repo_workflow.py (workflow_runs/
    workflow_steps): раньше «обработано» ставилось в JSON СРАЗУ после записи
    заметки, и провал любого из трёх шагов терял факт/связь/задачу молча и
    навсегда (АУДИТ-КОДА-2026-08-21.md, REL-02). Теперь diary-index.json
    (hashes/processed) для новой записи дописывается только когда workflow
    run переходит в COMMITTED — то есть когда действительно ВСЕ шаги DONE, —
    а до этого следующий проход планировщика подхватывает запись заново и
    выполняет только то, что ещё не done (is_step_done). После
    DIARY_MAX_STEP_ATTEMPTS провалов подряд одного шага run уходит в HELD и
    больше не трогается автоматически.

    force=True сознательно обходит и legacy-дедуп, и workflow-гейт — это
    явный запрос пользователя «обработай заново», а не восстановление после
    сбоя, и так было принято уже до этого рефакторинга.
    """
    key = os.path.basename(audio_path)
    if not os.path.exists(audio_path):
        return {
            "file": key,
            "text": "",
            "note": None,
            "facts": [],
            "duration_ms": 0,
            "skipped": True,
            "skip_reason": "file_missing",
            "skip_message": "Файл не найден или был удалён.",
        }

    try:
        fhash = _file_hash(audio_path)
    except OSError:
        fhash = ""

    file_size = _safe_file_size(audio_path)

    max_file_bytes = int(getattr(config, "DIARY_MAX_FILE_BYTES", 750 * 1024 * 1024) or 0)
    if file_size <= 0:
        return {
            "file": key,
            "text": "",
            "note": None,
            "facts": [],
            "duration_ms": 0,
            "skipped": True,
            "skip_reason": "empty_file" if file_size == 0 else "file_error",
            "skip_message": (
                "Файл пустой. Расшифровка невозможна."
                if file_size == 0
                else "Не удалось прочитать файл записи (нет доступа)."
            ),
        }
    if max_file_bytes > 0 and file_size > max_file_bytes:
        limit_mb = round(max_file_bytes / (1024 * 1024), 1)
        actual_mb = round(file_size / (1024 * 1024), 1)
        return {
            "file": key,
            "text": "",
            "note": None,
            "facts": [],
            "duration_ms": 0,
            "skipped": True,
            "skip_reason": "file_too_large",
            "skip_message": f"Файл слишком большой: {actual_mb:.1f} MB (лимит {limit_mb:.1f} MB).",
        }

    start = time.perf_counter()
    with _process_lock:
        idx = _load_processed()
        if not force and fhash and fhash in set(idx.get("hashes", [])):
            log_module.log_info(f"Diary skip (дубликат содержимого): {key}")
            duration_ms = int((time.perf_counter() - start) * 1000)
            _record_processing_result(
                idx,
                key,
                status="skipped",
                reason="duplicate_content",
                message="Уже есть в дневнике (дубликат по содержимому).",
                duration_ms=duration_ms,
                extra={"hash": fhash},
            )
            idx["hash_names"] = _index_hash_names(idx)
            _save_processed(idx)
            return {
                "file": key,
                "text": "",
                "note": None,
                "facts": [],
                "duration_ms": duration_ms,
                "skipped": True,
                "duplicate": True,
                "skip_reason": "duplicate_content",
                "skip_message": "Уже есть в дневнике (дубликат по содержимому).",
            }

        run = None if (force or not fhash) else repo_workflow.start_or_get_run(
            "diary", fhash, fhash
        )

        if run is not None and run["state"] in ("COMMITTED", "HELD"):
            duration_ms = int((time.perf_counter() - start) * 1000)
            if run["state"] == "COMMITTED":
                # Десинк-защита: workflow уже завершён, а diary-index.json
                # почему-то не совпал (например, JSON пересобрали отдельно от
                # SQLite). Ведём себя как обычный дубликат по содержимому и
                # заодно дописываем JSON — оба источника снова согласованы.
                hs = set(idx.get("hashes", [])) | ({fhash} if fhash else set())
                pr = set(idx.get("processed", [])) | {key}
                idx["hashes"] = sorted(hs)
                idx["processed"] = sorted(pr)
                idx["hash_names"] = _index_hash_names(idx)
                _record_processing_result(
                    idx, key, status="skipped", reason="duplicate_content",
                    message="Уже есть в дневнике (дубликат по содержимому).",
                    duration_ms=duration_ms, extra={"hash": fhash},
                )
                _save_processed(idx)
                return {
                    "file": key, "text": "", "note": None, "facts": [],
                    "duration_ms": duration_ms, "skipped": True, "duplicate": True,
                    "skip_reason": "duplicate_content",
                    "skip_message": "Уже есть в дневнике (дубликат по содержимому).",
                }
            # HELD: шаг исчерпал лимит попыток (DIARY_MAX_STEP_ATTEMPTS) —
            # ждём человека, как и HELD в repo_outbox.py — никогда не
            # трогается автоматически повторно.
            _record_processing_result(
                idx, key, status="skipped", reason="workflow_held",
                message="Обработка приостановлена после повторных ошибок — нужна проверка.",
                duration_ms=duration_ms, extra={"hash": fhash},
            )
            _save_processed(idx)
            return {
                "file": key, "text": "", "note": None, "facts": [],
                "duration_ms": duration_ms, "skipped": True,
                "skip_reason": "workflow_held",
                "skip_message": "Обработка приостановлена после повторных ошибок — нужна проверка.",
            }

        if run is not None:
            repo_workflow.mark_run_processing(run["id"])

        transcribe_step = repo_workflow.get_step(run["id"], "transcribe") if run else None
        if transcribe_step is not None and transcribe_step["state"] == "DONE":
            # Резюме после сбоя: текст уже расшифрован в прошлый раз — не
            # гоняем Whisper заново (дорого), берём готовое из output_ref.
            saved = json.loads(transcribe_step["output_ref"] or "{}")
            text = str(saved.get("text", ""))
            note_path = saved.get("note_path")
        else:
            text = transcribe(audio_path)
            if not text:
                # Успешная расшифровка без текста означает тишину/неразборчивую речь,
                # а не временный сбой. Запоминаем хэш, иначе этот же ролик будет
                # заново запускать Whisper при каждом ручном и фоновом проходе.
                hs = set(idx.get("hashes", []))
                empty = set(idx.get("empty", []))
                processed = set(idx.get("processed", []))
                if fhash:
                    hs.add(fhash)
                empty.add(key)
                processed.add(key)
                idx["hashes"] = sorted(hs)
                idx["empty"] = sorted(empty)
                idx["processed"] = sorted(processed)
                duration_ms = int((time.perf_counter() - start) * 1000)
                _record_processing_result(
                    idx,
                    key,
                    status="skipped",
                    reason="empty_transcript",
                    message="Речь не распознана или записан только шум/тишина.",
                    duration_ms=duration_ms,
                    extra={"hash": fhash},
                )
                _save_processed(idx)
                log_module.log_info(f"Diary skip (речь не найдена): {key}")
                if run is not None:
                    repo_workflow.complete_step(
                        run["id"], "transcribe",
                        output_ref=json.dumps({"text": "", "empty": True}),
                    )
                    repo_workflow.commit_if_all_done(run["id"], ["transcribe"])
                return {
                    "text": "",
                    "note": None,
                    "facts": [],
                    "duration_ms": duration_ms,
                    "skipped": True,
                    "empty": True,
                    "skip_reason": "empty_transcript",
                    "skip_message": "Речь не распознана или записан только шум/тишина.",
                }

            note_path = save_diary_note(
                text, source_file=audio_path, run_marker=(fhash if run else ""), recording_hash=fhash,
            )
            if run is not None:
                repo_workflow.complete_step(
                    run["id"], "transcribe",
                    output_ref=json.dumps({"text": text, "note_path": note_path}, ensure_ascii=False),
                )

        duration_ms = int((time.perf_counter() - start) * 1000)

        if run is None:
            # force=True или хэш не вычислен — старая схема: помечаем
            # обработанным сразу после заметки, извлечение — лучшее усилие
            # без гарантии повтора при сбое (как и до этого рефакторинга).
            idx = _load_processed()
            hs = set(idx.get("hashes", []))
            pr = set(idx.get("processed", []))
            if fhash:
                hs.add(fhash)
                if idx.get("hash_names") is None:
                    idx["hash_names"] = {}
                idx["hash_names"][fhash] = key
            pr.add(key)
            idx["hash_names"] = _index_hash_names(idx)
            idx["hashes"] = sorted(hs)
            idx["processed"] = sorted(pr)
            idx["results"] = idx.get("results", {})
            _record_processing_result(
                idx, key, status="processed", reason="", message="Готово",
                duration_ms=duration_ms, extra={"hash": fhash},
            )
            _save_processed(idx)

    # Память, граф и задачи — вне блокировки (может быть медленно), на
    # дедуп файла не влияет. Для run=None (force/без хэша) — лучшее усилие,
    # как и раньше; для обычного run — каждый шаг гейтится is_step_done() и
    # ЯВНО проваливается (fail_step), а не тихо проглатывается навсегда
    # (АУДИТ-КОДА-2026-08-21.md, REL-02).
    facts: List[str] = []
    added = 0
    tasks_added: List[Dict[str, Any]] = []

    if run is not None:
        # АУДИТ-КОДА-2026-08-23.md, DIA-03: begin_step() теперь атомарно
        # захватывает шаг (PENDING/FAILED -> RUNNING) и явно говорит,
        # выиграл ли ЭТОТ вызов гонку — claimed=False означает, что другой
        # одновременный вызов process_recording() для того же файла уже
        # взял шаг, и делать работу здесь (LLM, запись задачи) нельзя,
        # иначе получится дубликат.
        if not repo_workflow.is_step_done(run["id"], "memory") and \
                repo_workflow.begin_step(run["id"], "memory")["claimed"]:
            try:
                facts = extract_memory(text)
                append_to_personal_memory(facts, run_marker=fhash)
                repo_workflow.complete_step(run["id"], "memory")
            except Exception as e:
                log_module.log_warning(f"Memory extract failed: {e}")
                _fail_diary_step(run["id"], "memory", e)

        if not repo_workflow.is_step_done(run["id"], "graph") and \
                repo_workflow.begin_step(run["id"], "graph")["claimed"]:
            try:
                import knowledge_graph
                added = knowledge_graph.learn_from_text(text, source=key)
                repo_workflow.complete_step(run["id"], "graph")
            except Exception as e:
                log_module.log_warning(f"Graph learn failed: {e}")
                _fail_diary_step(run["id"], "graph", e)

        if not repo_workflow.is_step_done(run["id"], "tasks") and \
                repo_workflow.begin_step(run["id"], "tasks")["claimed"]:
            try:
                import tasks_planner
                new_tasks = _extract_other_tasks(text, audio_path)
                with db.transaction() as c:
                    for t in new_tasks:
                        tasks_added.append(
                            tasks_planner.add_task(t["text"], t.get("due", ""), conn=c)
                        )
                    repo_workflow.complete_step(run["id"], "tasks", conn=c)
            except Exception as e:
                log_module.log_warning(f"Diary tasks failed: {e}")
                tasks_added = []
                _fail_diary_step(run["id"], "tasks", e)

        committed = repo_workflow.commit_if_all_done(
            run["id"], ["transcribe", "memory", "graph", "tasks"],
        )
        if committed["state"] == "COMMITTED":
            with _process_lock:
                idx = _load_processed()
                hs = set(idx.get("hashes", []))
                pr = set(idx.get("processed", []))
                if fhash:
                    hs.add(fhash)
                    if idx.get("hash_names") is None:
                        idx["hash_names"] = {}
                    idx["hash_names"][fhash] = key
                pr.add(key)
                idx["hash_names"] = _index_hash_names(idx)
                idx["hashes"] = sorted(hs)
                idx["processed"] = sorted(pr)
                _record_processing_result(
                    idx, key, status="processed", reason="", message="Готово",
                    duration_ms=duration_ms, extra={"hash": fhash},
                )
                _save_processed(idx)
    else:
        try:
            facts = extract_memory(text)
            append_to_personal_memory(facts)
        except Exception as e:
            log_module.log_warning(f"Memory extract failed: {e}")

        try:
            import knowledge_graph
            added = knowledge_graph.learn_from_text(text, source=key)
        except Exception as e:
            log_module.log_warning(f"Graph learn failed: {e}")

        try:
            import tasks_planner
            for t in _extract_other_tasks(text, audio_path):
                tasks_added.append(tasks_planner.add_task(t["text"], t.get("due", "")))
        except Exception as e:
            log_module.log_warning(f"Diary tasks failed: {e}")

    try:
        summary = [
            "\n> 🧠 **Собрано воедино:**\n"
        ]
        if facts:
            for fact in facts:
                summary.append(f"> - {fact}\n")
        else:
            summary.append("> - важных фактов не выделено\n")
        if added:
            summary.append(f"> - 🕸 связей в граф знаний: +{added}\n")
        if tasks_added:
            summary.append("\n> ✅ **Задачи созданы (в плане дня):**\n")
            for task in tasks_added:
                due = f" — срок {task['due']}" if task.get("due") else ""
                summary.append(f"> - [ ] {task['text']}{due}\n")
        storage.append_text(note_path, "".join(summary))
    except OSError as e:
        log_module.log_warning(f"Summary append failed: {e}")

    return {
        "file": key,
        "text": text,
        "note": note_path,
        "duration_ms": duration_ms,
        "facts": facts,
        "graph_links": added,
        "tasks": tasks_added,
    }


def _fail_diary_step(run_id: int, step_name: str, exc: Exception) -> None:
    """Провалить workflow-шаг и, если исчерпан DIARY_MAX_STEP_ATTEMPTS —
    перевести run в HELD (перестать автоматически повторять, ждать человека)."""
    repo_workflow.fail_step(run_id, step_name, type(exc).__name__, str(exc)[:300])
    step = repo_workflow.get_step(run_id, step_name)
    if step and step["attempts"] >= DIARY_MAX_STEP_ATTEMPTS:
        repo_workflow.mark_run_held(
            run_id, "step_attempts_exceeded",
            f"Шаг {step_name!r} провалился {step['attempts']} раз подряд: "
            f"{type(exc).__name__}",
        )


def _index_hash_names(index: Dict[str, Any]) -> dict[str, str]:
    """Именованный маппинг хэша -> имя для диагностических целей.

    Формат сохранён в индексе для быстрой проверки статусов по имени без
    полного обхода директорий.
    """
    by_hash: Dict[str, str] = {}
    for key, value in index.get("hash_names", {}).items():
        if isinstance(key, str) and isinstance(value, str):
            by_hash[key] = value
    return by_hash


def _safe_file_size(path: str) -> int:
    """Безопасно вернуть размер файла или -1, если чтение невозможно."""
    try:
        return int(os.path.getsize(path))
    except OSError:
        return -1


def diary_stats(diary_dir: Optional[str] = None) -> Dict[str, Any]:
    """Сводка по хранилищу записей для UX-панели."""
    import agent_core

    directory = diary_dir or agent_core.DIARY_DIR
    if not os.path.isdir(directory):
        return {
            "exists": False,
            "file_count": 0,
            "total_bytes": 0,
            "total_size_human": "0 B",
            "extensions": {},
            "supported_processed": 0,
            "index": {"hashes": 0, "processed": 0, "empty": 0},
        }

    index = _load_processed()
    ext_stats: Dict[str, int] = {}
    total_bytes = 0
    files: list[tuple[str, int]] = []

    for fn in os.listdir(directory):
        path = os.path.join(directory, fn)
        if not os.path.isfile(path):
            continue
        ext = os.path.splitext(fn.lower())[1]
        if ext in AUDIO_EXTENSIONS:
            ext_stats[ext] = ext_stats.get(ext, 0) + 1
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            total_bytes += max(0, size)
            files.append((fn, int(size or 0)))

    return {
        "exists": True,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "total_size_human": _format_bytes(total_bytes),
        "extensions": ext_stats,
        "supported_processed": len([fn for fn, _ in files if fn in set(index.get("processed", []))]),
        "index": {
            "hashes": len(index.get("hashes", [])),
            "processed": len(index.get("processed", [])),
            "empty": len(index.get("empty", [])),
        },
    }


def cleanup_recordings(
    diary_dir: Optional[str] = None,
    *,
    retain_days: int = 30,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Удалить старые обработанные записи после дедупликации.

    Это косметическая очистка, чтобы не раздувался диск: удаляем только файлы,
    которые уже есть в индексах как обработанные (или пустые), и старше порога.
    """
    import agent_core

    directory = diary_dir or agent_core.DIARY_DIR
    if not os.path.isdir(directory):
        return {
            "ok": False,
            "error": "Директория дневника не найдена.",
            "checked": 0,
            "removed": 0,
            "removed_bytes": 0,
            "size_human": "0 B",
            "dry_run": bool(dry_run),
            "retain_days": int(retain_days),
        }

    try:
        keep_days = int(retain_days)
    except (TypeError, ValueError):
        keep_days = 30
    keep_days = max(0, keep_days)

    index = _load_processed()
    protected = set(index.get("processed", [])) | set(index.get("empty", []))
    if not protected:
        return {
            "ok": True,
            "checked": 0,
            "removed": 0,
            "removed_bytes": 0,
            "size_human": "0 B",
            "dry_run": bool(dry_run),
            "retain_days": keep_days,
        }

    threshold = time.time() - (keep_days * 86400)
    checked = 0
    removed = 0
    removed_bytes = 0

    for fn in os.listdir(directory):
        ext = os.path.splitext(fn.lower())[1]
        if ext not in AUDIO_EXTENSIONS:
            continue
        if fn not in protected:
            continue
        path = os.path.join(directory, fn)
        if not os.path.isfile(path):
            continue
        checked += 1
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if mtime > threshold:
            continue

        try:
            removed_bytes += max(0, os.path.getsize(path))
        except OSError:
            pass
        if dry_run:
            removed += 1
            continue
        try:
            os.remove(path)
            removed += 1
        except OSError:
            continue

    return {
        "ok": True,
        "checked": checked,
        "removed": removed,
        "removed_bytes": removed_bytes,
        "size_human": _format_bytes(removed_bytes),
        "dry_run": bool(dry_run),
        "retain_days": keep_days,
    }


def _normalize_skip_result(result: Dict[str, Any], filename: str) -> Dict[str, Any]:
    return {
        "file": filename,
        "status": result.get("status", "skipped"),
        "reason": result.get("skip_reason") or "unknown",
        "message": result.get("skip_message") or "Пропущено по ранее известному правилу",
        "duration_ms": int(result.get("duration_ms") or 0),
    }


def _collect_process_recording_results(
    diary_dir: str,
    *,
    file_name: Optional[str] = None,
    force: bool = False,
) -> tuple[list[Dict[str, Any]], list[Dict[str, Any]], list[Dict[str, Any]]]:
    """Обработать все файлы или один конкретный файл — единый отчет."""
    processed: list[Dict[str, Any]] = []
    skipped: list[Dict[str, Any]] = []
    errors: list[Dict[str, Any]] = []

    if file_name:
        if os.path.basename(file_name) != file_name:
            return processed, skipped, [{"file": file_name, "error": "Недопустимое имя файла."}]

        path = os.path.join(diary_dir, file_name)
        if not os.path.isfile(path):
            return processed, skipped, [{"file": file_name, "error": "Файл не найден в папке дневника."}]

        items = [(file_name, path)]
    else:
        items = []
        for filename in sorted(os.listdir(diary_dir)):
            ext = os.path.splitext(filename)[1].lower()
            if ext not in AUDIO_EXTENSIONS:
                continue
            path = os.path.join(diary_dir, filename)
            if os.path.isfile(path):
                items.append((filename, path))

    for filename, path in items:
        item_start = time.perf_counter()
        try:
            # process_recording сам дедуплицирует по содержимому и помечает
            result = process_recording(path, force=force)
            if result.get("skipped"):
                skipped.append(_normalize_skip_result(result, filename))
                continue
            if result.get("status") == "error":
                errors.append(_normalize_skip_result(result, filename))
                continue
            result["file"] = filename
            processed.append(result)
            log_module.log_info(f"Diary processed: {filename}")
        except Exception as e:
            msg = str(e) or "неизвестная ошибка"
            with _process_lock:
                idx = _load_processed()
                _record_processing_result(
                    idx,
                    filename,
                    status="error",
                    reason="exception",
                    message=msg[:2000],
                    duration_ms=int((time.perf_counter() - item_start) * 1000),
                    extra={"exception_type": e.__class__.__name__},
                )
                _save_processed(idx)
            errors.append({
                "file": filename,
                "status": "error",
                "reason": "exception",
                "error": msg,
                "message": msg,
                "duration_ms": int((time.perf_counter() - item_start) * 1000),
            })
            log_module.log_error(f"Diary processing failed for {filename}: {e}")
    return processed, skipped, errors


def _process_summary(processed: list[Dict[str, Any]], skipped: list[Dict[str, Any]], errors: list[Dict[str, Any]], *, duration_ms: int = 0) -> Dict[str, Any]:
    reason_counts: Dict[str, int] = {}
    for item in skipped:
        reason = str(item.get("reason") or "unknown")
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return {
        "processed": len(processed),
        "skipped": len(skipped),
        "errors": len(errors),
        "reason_counts": reason_counts,
        "duration_ms": int(duration_ms or 0),
    }


def process_new_recordings(
    diary_dir: Optional[str] = None,
    *,
    file: Optional[str] = None,
    force: bool = False,
    include_skipped: bool = False,
) -> List[Dict[str, Any]] | Dict[str, Any]:
    """
    Обработать все новые (ещё не расшифрованные) записи в папке дневника.
    Вызывается после загрузки файла и по расписанию.

    По умолчанию возвращаются только реально обработанные записи.
    Можно ограничить один файл через file и форсировать повторную обработку через force.
    Если нужен полный отчёт (включая дубликаты/тишину/ошибки), укажи
    include_skipped=True.
    """
    import agent_core
    directory = diary_dir or agent_core.DIARY_DIR
    if not os.path.isdir(directory):
        return {"processed": [], "skipped": [], "errors": []} if include_skipped else []

    _repair_index(directory)  # само-починка: освободить застрявшие, зафиксировать реальные
    start = time.perf_counter()
    processed, skipped, errors = _collect_process_recording_results(
        directory,
        file_name=file,
        force=force,
    )
    summary = _process_summary(processed, skipped, errors, duration_ms=int((time.perf_counter() - start) * 1000))

    if include_skipped:
        return {
            "processed": processed,
            "skipped": skipped,
            "errors": errors,
            "summary": summary,
        }
    return processed
