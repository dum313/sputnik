# -*- coding: utf-8 -*-
"""
Измеримое самоулучшение: меняем — замеряем — оставляем или откатываем.

Чем отличается от прежнего самообучения. Раньше Джарвис по накопленному
опыту рисовал черновики новых навыков, но никогда не проверял, стало ли
от этого лучше. Здесь работает научный подход: сначала замер, потом одна
гипотеза, потом сравнение через неделю. Не подтвердилось — откат.

Как измеряем качество без твоего участия. Оценки 👍/👎 ты почти не жмёшь
(на 342 записи опыта их было 4), поэтому основные признаки — косвенные,
но честные:

1. Доведено до конца     — задача завершилась успехом, а не ошибкой.
2. Работа с данными      — агент вызвал инструмент, а не ответил по памяти.
3. Без переспроса        — ты не задал похожий вопрос снова в ближайший час
                           (переспрос почти всегда значит «ответ не подошёл»).
4. Явные оценки          — если они всё же есть, учитываются с большим весом.

Всё считается локально из журнала опыта и архива разговоров.
Правки навыков делаются с резервной копией, откат — в одно действие.
"""

import json
import os
import shutil
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import config
import logger as log_module

# Сколько дней длится эксперимент, прежде чем судить о результате
TRIAL_DAYS = int(os.environ.get("IMPROVE_TRIAL_DAYS", "7"))
# Минимум задач за период, иначе выводы недостоверны
MIN_TASKS = int(os.environ.get("IMPROVE_MIN_TASKS", "8"))
# Насколько должно вырасти качество, чтобы признать улучшение (в пунктах)
MIN_GAIN = float(os.environ.get("IMPROVE_MIN_GAIN", "5"))


def _knowledge_dir() -> str:
    return os.path.dirname(config.PERSONAL_MEMORY_FILE)


def _experience_path() -> str:
    return os.path.join(_knowledge_dir(), "опыт.jsonl")


def _experiments_path() -> str:
    return os.path.join(_knowledge_dir(), "эксперименты.json")


def _backups_dir() -> str:
    path = os.path.join(_knowledge_dir(), "навыки-до-правок")
    os.makedirs(path, exist_ok=True)
    return path


# ---------- 1. ЗАМЕР ----------

def _load_experience() -> List[Dict[str, Any]]:
    path = _experience_path()
    records: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return records


def _parse_time(value: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(str(value)[:19], fmt)
        except (ValueError, TypeError):
            continue
    return None


def _looks_like_repeat(task_a: str, task_b: str) -> bool:
    """Похожи ли два вопроса (грубо, по общим словам)."""
    words_a = {w for w in str(task_a).lower().split() if len(w) > 4}
    words_b = {w for w in str(task_b).lower().split() if len(w) > 4}
    if len(words_a) < 2 or len(words_b) < 2:
        return False
    common = words_a & words_b
    return len(common) >= max(2, min(len(words_a), len(words_b)) // 2)


def measure(since: Optional[datetime] = None,
            until: Optional[datetime] = None,
            skill: Optional[str] = None) -> Dict[str, Any]:
    """Посчитать качество работы за период. Всё в процентах, 0–100."""
    records = _load_experience()
    picked: List[Dict[str, Any]] = []

    for record in records:
        moment = _parse_time(record.get("time", ""))
        if since and (not moment or moment < since):
            continue
        if until and (not moment or moment > until):
            continue
        if skill and str(record.get("skill") or "") != skill:
            continue
        picked.append(record)

    total = len(picked)
    if total == 0:
        return {"задач": 0, "качество": None, "достоверно": False}

    done = sum(1 for r in picked if r.get("success"))

    # Инструменты стали записываться не сразу: у старых записей поля нет.
    # Считаем долю только по тем, где факт вообще фиксировался, иначе
    # получим ложные «0%» и неверный вывод о качестве.
    with_field = [r for r in picked if "tools_used" in r]
    with_tools = sum(1 for r in with_field if r.get("tools_used"))
    tools_known = len(with_field) >= max(3, total // 10)
    thumbs_up = sum(1 for r in picked if r.get("оценка") == "👍")
    thumbs_down = sum(1 for r in picked if r.get("оценка") == "👎")

    # переспросы: похожий вопрос в течение часа после предыдущего
    repeats = 0
    for i in range(1, len(picked)):
        prev, cur = picked[i - 1], picked[i]
        t1, t2 = _parse_time(prev.get("time", "")), _parse_time(cur.get("time", ""))
        if t1 and t2 and (t2 - t1) < timedelta(hours=1):
            if _looks_like_repeat(prev.get("task", ""), cur.get("task", "")):
                repeats += 1

    доля_готово = done / total * 100
    доля_переспросов = repeats / total * 100
    доля_инструментов = (with_tools / len(with_field) * 100) if with_field else None

    # Общая оценка: довели дело + взяли реальные данные + не переспрашивали.
    # Пока про инструменты нет данных — считаем по двум признакам, чтобы
    # не занижать оценку из-за того, что мы просто не умели их фиксировать.
    if tools_known and доля_инструментов is not None:
        качество = (доля_готово * 0.5
                    + доля_инструментов * 0.3
                    + (100 - доля_переспросов) * 0.2)
    else:
        качество = доля_готово * 0.7 + (100 - доля_переспросов) * 0.3

    # Явные оценки редки, но если есть — сдвигают итог заметно.
    if thumbs_up or thumbs_down:
        одобрение = thumbs_up / (thumbs_up + thumbs_down) * 100
        качество = качество * 0.7 + одобрение * 0.3

    return {
        "задач": total,
        "качество": round(качество, 1),
        "доведено_до_конца": round(доля_готово, 1),
        "с_инструментами": (round(доля_инструментов, 1)
                            if tools_known and доля_инструментов is not None else None),
        "переспросов": round(доля_переспросов, 1),
        "оценок_плюс": thumbs_up,
        "оценок_минус": thumbs_down,
        "достоверно": total >= MIN_TASKS,
    }


def measure_by_skill(days: int = 14) -> List[Dict[str, Any]]:
    """Качество по каждому навыку — чтобы найти слабое место."""
    since = datetime.now() - timedelta(days=days)
    skills = {str(r.get("skill") or "без навыка") for r in _load_experience()}
    result = []
    for name in skills:
        stats = measure(since=since, skill=None if name == "без навыка" else name)
        if stats["задач"]:
            stats["навык"] = name
            result.append(stats)
    return sorted(result, key=lambda s: (s["качество"] or 0))


# ---------- 2. ЭКСПЕРИМЕНТЫ ----------

def _load_experiments() -> Dict[str, Any]:
    try:
        with open(_experiments_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"опыты": []}
    except (OSError, json.JSONDecodeError):
        return {"опыты": []}


def _save_experiments(data: Dict[str, Any]) -> None:
    try:
        import storage
        storage.save_json(_experiments_path(), data)
    except Exception:
        with open(_experiments_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def active_experiment() -> Optional[Dict[str, Any]]:
    """Идущий опыт (одновременно ведём только один — иначе не понять причину)."""
    for опыт in _load_experiments().get("опыты", []):
        if опыт.get("состояние") == "идёт":
            return опыт
    return None


def start_experiment(файл_навыка: str, что_меняем: str,
                     новый_текст: str, гипотеза: str) -> Dict[str, Any]:
    """Начать опыт: сохранить копию, применить одно изменение, зафиксировать замер."""
    if active_experiment():
        return {"ok": False, "error": "Уже идёт другой опыт — сначала дождись итога"}

    if not os.path.exists(файл_навыка):
        return {"ok": False, "error": f"Нет файла навыка: {файл_навыка}"}

    базовый = measure(since=datetime.now() - timedelta(days=TRIAL_DAYS))
    if not базовый["достоверно"]:
        return {"ok": False,
                "error": f"Мало данных для сравнения ({базовый['задач']} задач, "
                         f"нужно {MIN_TASKS}). Поработай ещё немного."}

    метка = datetime.now().strftime("%Y%m%d-%H%M%S")
    копия = os.path.join(_backups_dir(),
                         f"{os.path.basename(файл_навыка)}.{метка}")
    shutil.copy2(файл_навыка, копия)

    with open(файл_навыка, "w", encoding="utf-8") as f:
        f.write(новый_текст)

    опыт = {
        "id": метка,
        "навык": os.path.basename(файл_навыка),
        "путь": файл_навыка,
        "копия": копия,
        "что_меняем": что_меняем,
        "гипотеза": гипотеза,
        "начат": datetime.now().isoformat(timespec="seconds"),
        "проверить_после": (datetime.now() + timedelta(days=TRIAL_DAYS)
                            ).isoformat(timespec="seconds"),
        "качество_до": базовый,
        "состояние": "идёт",
    }
    данные = _load_experiments()
    данные.setdefault("опыты", []).append(опыт)
    _save_experiments(данные)

    log_module.log_info(f"Начат опыт над навыком {опыт['навык']}: {гипотеза}")
    return {"ok": True, "опыт": опыт}


def check_experiment(force: bool = False) -> Dict[str, Any]:
    """Подвести итог: стало лучше — оставляем, хуже — откатываем."""
    опыт = active_experiment()
    if not опыт:
        return {"ok": False, "error": "Идущих опытов нет"}

    срок = _parse_time(опыт.get("проверить_после", ""))
    if not force and срок and datetime.now() < срок:
        осталось = (срок - datetime.now()).days
        return {"ok": False, "error": f"Ещё рано, осталось дней: {осталось}"}

    начало = _parse_time(опыт.get("начат", "")) or datetime.now()
    стало = measure(since=начало)
    было = опыт.get("качество_до", {})

    if not стало["достоверно"]:
        return {"ok": False,
                "error": f"За время опыта было всего {стало['задач']} задач — "
                         f"мало для вывода. Продолжаю наблюдение."}

    разница = (стало["качество"] or 0) - (было.get("качество") or 0)
    улучшение = разница >= MIN_GAIN

    if улучшение:
        опыт["состояние"] = "оставлено"
        итог = (f"Изменение помогло: качество {было.get('качество')} → "
                f"{стало['качество']} (+{round(разница, 1)}). Оставляю.")
    else:
        # откатываем: возвращаем сохранённую копию
        try:
            shutil.copy2(опыт["копия"], опыт["путь"])
            опыт["состояние"] = "откачено"
            итог = (f"Изменение не помогло: качество {было.get('качество')} → "
                    f"{стало['качество']} ({round(разница, 1):+}). Вернул как было.")
        except OSError as e:
            опыт["состояние"] = "ошибка отката"
            итог = f"Не смог откатить: {e}"

    опыт["качество_после"] = стало
    опыт["итог"] = итог
    опыт["завершён"] = datetime.now().isoformat(timespec="seconds")

    данные = _load_experiments()
    данные["опыты"] = [опыт if o.get("id") == опыт["id"] else o
                       for o in данные.get("опыты", [])]
    _save_experiments(данные)

    log_module.log_info(f"Опыт завершён: {итог}")
    return {"ok": True, "улучшение": улучшение, "итог": итог, "опыт": опыт}


# ---------- 3. ОТЧЁТ ЧЕЛОВЕКУ ----------

def report() -> str:
    """Понятная сводка: как работаю и что меняю."""
    сейчас = measure(since=datetime.now() - timedelta(days=7))
    прошлая = measure(since=datetime.now() - timedelta(days=14),
                      until=datetime.now() - timedelta(days=7))

    строки = ["📊 Как я работаю", ""]

    if not сейчас["задач"]:
        return "📊 За неделю задач не было — измерять нечего."

    строки.append(f"За неделю задач: {сейчас['задач']}")
    оговорка = ("" if сейчас["с_инструментами"] is not None
                else "  (предварительно: считаю по двум признакам из трёх)")
    строки.append(f"Общее качество: {сейчас['качество']} из 100{оговорка}")
    if прошлая["качество"] is not None:
        сдвиг = round((сейчас["качество"] or 0) - прошлая["качество"], 1)
        знак = "выросло" if сдвиг > 0 else ("упало" if сдвиг < 0 else "без изменений")
        строки.append(f"По сравнению с прошлой неделей: {знак} ({сдвиг:+})")
    строки += ["", f"· Доведено до конца: {сейчас['доведено_до_конца']}%"]
    if сейчас["с_инструментами"] is not None:
        строки.append(f"· С реальными данными (не по памяти): "
                      f"{сейчас['с_инструментами']}%")
    else:
        строки.append("· С реальными данными: пока не измеряю — "
                      "начал записывать это только сейчас")
    строки.append(f"· Пришлось переспрашивать: {сейчас['переспросов']}%")
    if сейчас["оценок_плюс"] or сейчас["оценок_минус"]:
        строки.append(f"· Твои оценки: 👍 {сейчас['оценок_плюс']} · 👎 {сейчас['оценок_минус']}")

    опыт = active_experiment()
    if опыт:
        срок = _parse_time(опыт.get("проверить_после", ""))
        осталось = (срок - datetime.now()).days if срок else "?"
        строки += ["", "🧪 Сейчас проверяю гипотезу:",
                   f"   {опыт.get('гипотеза', '')}",
                   f"   Навык: {опыт.get('навык')} · итог через {осталось} дн."]

    завершённые = [o for o in _load_experiments().get("опыты", [])
                   if o.get("состояние") in {"оставлено", "откачено"}]
    if завершённые:
        строки += ["", "Что уже проверил:"]
        for o in завершённые[-3:]:
            значок = "✅" if o["состояние"] == "оставлено" else "↩️"
            строки.append(f"   {значок} {o.get('итог', '')}")

    # Слабое место — только если оно заметно хуже общего уровня.
    порог = (сейчас["качество"] or 100) - MIN_GAIN
    слабые = [s for s in measure_by_skill()
              if s["достоверно"] and (s["качество"] or 100) < порог][:2]
    if слабые:
        строки += ["", "Слабые места (над ними стоит поработать):"]
        for s in слабые:
            строки.append(f"   · {s['навык']}: качество {s['качество']}, "
                          f"задач {s['задач']}")

    return "\n".join(строки)
