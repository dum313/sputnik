# -*- coding: utf-8 -*-
"""
Самодоработка кода: Джарвис предлагает правки, решение принимает человек.

Как это работает (безопасный цикл):
1. scan()     — собирает сигналы: ошибки из журнала, отклонённые ответы (👎),
                повторяющиеся сбои. Формирует список проблем.
2. propose()  — просит модель написать ИСПРАВЛЕННЫЙ файл целиком, сверяет
                синтаксис, сохраняет предложение в data/proposals/ (не применяя).
3. request_apply() — ставит применение в Центр действий. После подтверждения
                делает резервную копию, применяет предложение и гоняет тесты.
                Тесты упали → автоматический откат.
4. request_rollback() — ставит ручной откат в Центр действий.

Правила безопасности:
- Меняются только .py-файлы этого проекта (без .env, без данных, без venv).
- Перед применением обязательна проверка синтаксиса.
- Каждое применение сопровождается резервной копией.
- Ничего не применяется само: команда лишь создаёт действие, которое человек
  отдельно подтверждает после просмотра точного diff.
"""

import ast
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

import logger as log_module
import storage

_BASE = os.path.dirname(os.path.abspath(__file__))
PROPOSALS_DIR = os.path.join(_BASE, "data", "proposals")
BACKUP_DIR = os.path.join(_BASE, "data", "backups", "self-code")
INDEX_FILE = os.path.join(PROPOSALS_DIR, "index.json")

# Файлы, которые Джарвису запрещено трогать: конфигурация, секреты, точка входа
PROTECTED = {"config.py", ".env", ".env.example", "app.py", "self_code.py"}
MAX_FILE_BYTES = 60_000          # слишком большие файлы модель не осилит целиком
MAX_TASK_CHARS = 2_000
_operation_lock = threading.RLock()
_pending_action_ids: Dict[str, str] = {}


# ===== Вспомогательное =====

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _tag() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_editable(filename: str) -> Optional[str]:
    """Разрешить только обычный root-level Python-файл этого проекта."""
    if not isinstance(filename, str) or filename not in _editable_files():
        return None
    if os.path.basename(filename) != filename or os.path.isabs(filename):
        return None
    base = os.path.realpath(_BASE)
    path = os.path.join(base, filename)
    if os.path.islink(path):
        return None
    resolved = os.path.realpath(path)
    try:
        if os.path.commonpath([base, resolved]) != base:
            return None
    except ValueError:
        return None
    return resolved if os.path.isfile(resolved) else None


def _proposal_path(pid: str) -> Optional[str]:
    if not isinstance(pid, str) or not re.fullmatch(r"[\w.-]{1,160}", pid):
        return None
    base = os.path.realpath(PROPOSALS_DIR)
    path = os.path.realpath(os.path.join(base, pid + ".py"))
    try:
        if os.path.commonpath([base, path]) != base:
            return None
    except ValueError:
        return None
    return path


def _editable_files() -> List[str]:
    """Файлы проекта, которые разрешено предлагать к правке."""
    out = []
    for name in sorted(os.listdir(_BASE)):
        if not name.endswith(".py") or name in PROTECTED:
            continue
        path = os.path.join(_BASE, name)
        if os.path.isfile(path) and os.path.getsize(path) <= MAX_FILE_BYTES:
            out.append(name)
    return out


def _load_index() -> List[Dict[str, Any]]:
    items = storage.load_json(INDEX_FILE, [])
    return items if isinstance(items, list) else []


# ===== 1. Поиск проблем =====

def scan(limit: int = 10) -> List[Dict[str, Any]]:
    """Собрать сигналы о проблемах из журнала ошибок и опыта работы."""
    problems: List[Dict[str, Any]] = []

    # Ошибки из журнала
    log_path = os.path.join(_BASE, "errors.log")
    if os.path.exists(log_path):
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-400:]
        except OSError:
            lines = []
        counter: Dict[str, int] = {}
        for line in lines:
            if "[ERROR]" not in line:
                continue
            # свернём до узнаваемой сигнатуры
            sig = re.sub(r"\d+", "N", line.split("[ERROR]")[-1]).strip()[:160]
            counter[sig] = counter.get(sig, 0) + 1
        for sig, count in sorted(counter.items(), key=lambda x: -x[1])[:limit]:
            problems.append({
                "тип": "ошибка",
                "описание": sig,
                "повторов": count,
                "важность": "высокая" if count >= 3 else "обычная",
            })

    # Отрицательные оценки ответов
    exp_path = os.path.join(_BASE, "data", "knowledge", "опыт.json")
    if os.path.exists(exp_path):
        try:
            with open(exp_path, "r", encoding="utf-8") as f:
                exp = json.load(f)
            bad = [e for e in exp if str(e.get("vote", "")) == "down"][-5:]
            for e in bad:
                problems.append({
                    "тип": "недовольство",
                    "описание": (e.get("comment") or e.get("task") or "")[:160],
                    "повторов": 1,
                    "важность": "обычная",
                })
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    return problems[:limit]


# ===== 2. Предложение правки =====

_PROPOSAL_ROLE = (
    "Ты — аккуратный Python-разработчик. Тебе дают файл проекта и задачу.\n"
    "Верни ПОЛНЫЙ исправленный файл целиком, без пояснений и без markdown-обёртки.\n"
    "Правила: меняй минимально необходимое; сохраняй стиль, комментарии и "
    "русские тексты; не удаляй существующие функции; не добавляй новые "
    "зависимости; код должен остаться рабочим на Python 3.10+."
)


def propose(filename: str, task: str) -> Dict[str, Any]:
    """Попросить модель исправить файл. Ничего не применяет — только сохраняет."""
    path = _resolve_editable(filename)
    if not path:
        return {"ok": False, "error": "Файл не входит в безопасный список автоправок."}
    task = str(task or "").strip()
    if not task:
        return {"ok": False, "error": "Опиши задачу для правки."}
    if len(task) > MAX_TASK_CHARS:
        return {"ok": False, "error": f"Задача длиннее {MAX_TASK_CHARS} символов."}

    with open(path, "r", encoding="utf-8") as f:
        current = f.read()
    if len(current.encode()) > MAX_FILE_BYTES:
        return {"ok": False, "error": "Файл слишком большой для автоправки."}

    import models
    import config as cfg
    provider = "local" if cfg.MODE == "offline" else (
        "anthropic" if cfg.has_provider_access("anthropic") else "openai")
    model = (cfg.MODEL_LOCAL if provider == "local"
             else cfg.MODEL_CLAUDE_SMART if provider == "anthropic" else cfg.MODEL_GPT)

    try:
        answer = models.query_agent(
            provider=provider, model=model, role=_PROPOSAL_ROLE,
            task=f"ЗАДАЧА: {task}\n\nФАЙЛ {filename}:\n```python\n{current}\n```",
        )
    except Exception as e:
        log_module.log_error(f"self_code.propose failed: {e}")
        return {"ok": False, "error": f"Модель не ответила: {e}"}

    new_code = _extract_code(answer)
    if not new_code:
        return {"ok": False, "error": "Модель не вернула код."}
    if len(new_code.encode("utf-8")) > MAX_FILE_BYTES:
        return {"ok": False, "error": "Предложенный файл слишком большой."}

    # Проверка синтаксиса — без этого не предлагаем
    try:
        ast.parse(new_code)
    except SyntaxError as e:
        return {"ok": False, "error": f"В предложенном коде синтаксическая ошибка: {e}"}

    if new_code.strip() == current.strip():
        return {"ok": False, "error": "Модель не внесла изменений."}

    # Сохраняем предложение
    os.makedirs(PROPOSALS_DIR, exist_ok=True)
    pid = f"{_tag()}-{secrets.token_hex(4)}"
    prop_path = _proposal_path(pid)
    if not prop_path:
        return {"ok": False, "error": "Не удалось создать безопасный id предложения."}
    storage.save_text(prop_path, new_code)

    diff = _diff(current, new_code)
    item = {
        "id": pid, "файл": filename, "задача": task, "когда": _now(),
        "статус": "предложено",
        "исходный_sha256": _sha256(current),
        "предложенный_sha256": _sha256(new_code),
        "строк_было": current.count("\n") + 1,
        "строк_стало": new_code.count("\n") + 1,
        "изменений": len([l for l in diff.splitlines() if l[:1] in "+-"]),
    }
    def add_item(items: List[Dict[str, Any]]) -> None:
        items.append(item)
        if len(items) > 100:
            del items[:-100]

    storage.mutate_json(INDEX_FILE, [], add_item)

    return {"ok": True, "предложение": item, "diff": diff}


def _extract_code(answer: str) -> str:
    """Достать код из ответа модели (с markdown-обёрткой или без)."""
    m = re.search(r"```(?:python)?\s*\n(.*?)```", answer, re.S)
    code = m.group(1) if m else answer
    return code.strip("\n") + "\n"


def _diff(old: str, new: str) -> str:
    import difflib
    return "\n".join(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile="было", tofile="станет", lineterm="", n=2,
    ))


def get_diff(pid: str) -> str:
    """Показать различия по сохранённому предложению."""
    item = next((i for i in _load_index() if i["id"] == pid), None)
    if not item:
        return "Предложение не найдено."
    prop = _proposal_path(pid)
    orig = _resolve_editable(item.get("файл", ""))
    if not (prop and orig and os.path.exists(prop) and os.path.exists(orig)):
        return "Файлы предложения недоступны."
    with open(orig, encoding="utf-8") as f:
        old = f.read()
    with open(prop, encoding="utf-8") as f:
        new = f.read()
    return _diff(old, new)


# ===== 3. Применение с проверкой =====

def _find_item(pid: str) -> Optional[Dict[str, Any]]:
    return next((i for i in _load_index() if i.get("id") == pid), None)


def _set_item_fields(pid: str, **fields: Any) -> None:
    def update(items: List[Dict[str, Any]]) -> None:
        item = next((i for i in items if i.get("id") == pid), None)
        if not item:
            raise ValueError("Предложение не найдено")
        item.update(fields)

    storage.mutate_json(INDEX_FILE, [], update)


def _apply_confirmed(pid: str) -> Dict[str, Any]:
    """Применить уже подтверждённое в Action Center предложение."""
    with _operation_lock:
        item = _find_item(pid)
        if not item:
            return {"ok": False, "error": "Предложение не найдено."}
        if item.get("статус") != "предложено":
            return {"ok": False, "error": "Предложение уже не находится в статусе «предложено»."}

        filename = item.get("файл", "")
        target = _resolve_editable(filename)
        prop = _proposal_path(pid)
        if not target or not prop or not os.path.isfile(prop):
            return {"ok": False, "error": "Файлы предложения недоступны."}

        with open(target, "r", encoding="utf-8") as stream:
            current = stream.read()
        expected_hash = item.get("исходный_sha256")
        if not expected_hash or _sha256(current) != expected_hash:
            return {
                "ok": False,
                "error": "Файл изменился после создания предложения. Создай новое предложение.",
            }

        with open(prop, "r", encoding="utf-8") as stream:
            new_code = stream.read()
        try:
            ast.parse(new_code)
        except SyntaxError as exc:
            return {"ok": False, "error": f"Синтаксис предложения повреждён: {exc}"}
        if _sha256(new_code) != item.get("предложенный_sha256"):
            return {"ok": False, "error": "Файл предложения был изменён после проверки."}

        os.makedirs(BACKUP_DIR, exist_ok=True)
        backup = os.path.join(BACKUP_DIR, f"{_tag()}-{filename}")
        shutil.copy2(target, backup)
        storage.save_text(target, new_code)
        log_module.log_info(f"self_code: применено {pid} → {filename}")

        passed, output = _run_tests()
        result = {
            "ok": passed,
            "файл": filename,
            "копия": os.path.basename(backup),
            "тесты": "прошли" if passed else "упали",
            "вывод_тестов": output[-1500:],
        }
        if not passed:
            storage.save_text(target, current)
            result["error"] = "Тесты не прошли — изменения откачены."
            _set_item_fields(pid, **{"статус": "откачено (тесты)"})
            log_module.log_warning(f"self_code: откат {pid} — тесты не прошли")
            return result

        _set_item_fields(pid, **{
            "статус": "применено",
            "копия": os.path.basename(backup),
            "применённый_sha256": _sha256(new_code),
        })
        return result


def _run_tests() -> tuple:
    """Прогнать тесты проекта. Возвращает (успех, вывод)."""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--no-header", "-x"],
            cwd=_BASE, capture_output=True, text=True, timeout=300,
            env={**os.environ, "EMBEDDED_MODEL": "0"},
        )
        return proc.returncode == 0, (proc.stdout + proc.stderr)
    except FileNotFoundError:
        return False, "Python/pytest не найден — применение запрещено."
    except subprocess.TimeoutExpired:
        return False, "Тесты не уложились в 5 минут."
    except Exception as e:
        return False, f"Тесты не запустились ({type(e).__name__}) — применение запрещено."


def _rollback_confirmed(pid: str) -> Dict[str, Any]:
    """Вернуть файл после подтверждения и только если его не правили позже."""
    with _operation_lock:
        item = _find_item(pid)
        if not item or not item.get("копия"):
            return {"ok": False, "error": "Резервная копия не найдена."}
        target = _resolve_editable(item.get("файл", ""))
        backup_name = os.path.basename(str(item.get("копия", "")))
        backup = os.path.join(BACKUP_DIR, backup_name)
        if not target or not backup_name or not os.path.isfile(backup):
            return {"ok": False, "error": "Файл копии потерян или цель больше не разрешена."}
        with open(target, "r", encoding="utf-8") as stream:
            current = stream.read()
        applied_hash = item.get("применённый_sha256")
        if not applied_hash or _sha256(current) != applied_hash:
            return {"ok": False, "error": "Файл менялся после применения; автооткат небезопасен."}
        with open(backup, "r", encoding="utf-8") as stream:
            previous = stream.read()
        storage.save_text(target, previous)
        _set_item_fields(pid, **{"статус": "откачено вручную"})
        log_module.log_info(f"self_code: откат {pid}")
        return {"ok": True, "файл": item["файл"]}


def _queue_action(pid: str, operation: str) -> Dict[str, Any]:
    import action_center

    item = _find_item(pid)
    if not item:
        return {"ok": False, "error": "Предложение не найдено."}
    if operation == "apply" and item.get("статус") != "предложено":
        return {"ok": False, "error": "Предложение уже обработано."}
    if operation == "rollback" and not item.get("копия"):
        return {"ok": False, "error": "Резервная копия не найдена."}
    key = f"{operation}:{pid}"
    with _operation_lock:
        existing_id = _pending_action_ids.get(key)
        if existing_id:
            try:
                existing = action_center.get_action(existing_id)
                if existing.get("status") in {"pending", "executing"}:
                    return {"ok": True, "queued": True, "action": existing}
            except action_center.ActionCenterError:
                pass

        if operation == "apply":
            title = f"Применить правку: {item.get('файл', '')}"
            description = f"Задача: {str(item.get('задача', ''))[:900]}"
            worker = _apply_confirmed
            kind = "self_code.apply"
        else:
            title = f"Откатить правку: {item.get('файл', '')}"
            description = "Вернуть файл к резервной копии, если после правки он не менялся."
            worker = _rollback_confirmed
            kind = "self_code.rollback"

        def handler(payload: Dict[str, Any]) -> None:
            result = worker(str(payload.get("id", "")))
            if not result.get("ok"):
                raise RuntimeError(str(result.get("error") or "Операция self_code не выполнена"))

        action = action_center.create_action(
            title=title,
            description=description,
            kind=kind,
            payload={"id": pid},
            handler=handler,
        )
        _pending_action_ids[key] = action["id"]
        return {"ok": True, "queued": True, "action": action}


def request_apply(pid: str) -> Dict[str, Any]:
    """Поставить применение в Action Center; сам код здесь не меняется."""
    return _queue_action(pid, "apply")


def request_rollback(pid: str) -> Dict[str, Any]:
    """Поставить откат в Action Center."""
    return _queue_action(pid, "rollback")


def list_proposals(limit: int = 20) -> List[Dict[str, Any]]:
    return list(reversed(_load_index()))[:limit]


def editable_files() -> List[str]:
    return _editable_files()
