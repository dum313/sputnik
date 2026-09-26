# -*- coding: utf-8 -*-
"""
Постоянный профиль характера — отдельный, самый нижний слой промпта.

Зачем отдельный слой, а не ещё один кусок роли. Роли агентов (agents.py)
уже несут безопасность (HONESTY_RULES), факты (память/инструменты) и задачу
(что именно делает исследователь/аналитик/копирайтер). Характер — это
ТОЛЬКО тон и подача, и он не должен иметь возможности их отменить. Порядок
приоритета зафиксирован структурно, не только по смыслу:

    security/policy → факты → задача → ограничения режима → характер

`apply_layer()` дописывает текст характера В КОНЕЦ уже готовой роли — то
есть физически ПОСЛЕ всего, что несёт safety/факты/задачу, и ограничения
режима (MODE_CONSTRAINTS) идут перед личными чертами внутри этого же
добавления. Модель читает промпт целиком, а не по приоритету слов, поэтому
формулировка каждой черты явно ограничена словами «тон», «подача» —
никогда «что отвечать» или «можно ли выдумывать факты».

Характер применяется только там, где вызывающий код ЯВНО передал `mode` —
без него query_agent() ведёт себя как раньше (для служебных вызовов вроде
разбора дневника, извлечения фактов в граф знаний, сжатия истории — там
личный тон не нужен и только мешал бы структурированному ответу).

Клиентский текст — ВСЕГДА через SALES_CLIENT: MODE_CONSTRAINTS для него
явно гасит иронию/юмор и запрещает неформальный тон, независимо от того,
что выставлено в личных чертах — это единственное место, где режим
СИЛЬНЕЕ личных черт по построению, а не только по описанию.

Модель не может сама поменять характер: get/set/reset здесь — обычные
функции без обёртки в web_tools._TOOL_FUNCTIONS, агентный цикл их не видит
и вызвать не может. Единственный путь изменить профиль — HTTP API
(GET/PUT /api/personality, POST /api/personality/reset) через тот же
локальный API-периметр, что и остальной UI (127.0.0.1), то есть только
явное действие человека в браузере.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any

import db

TRAIT_NAMES = (
    "ambition", "first_principles", "systems_thinking", "initiative",
    "directness", "challenge_user", "discipline", "automation_bias",
    "humor", "irony", "risk_tolerance", "verbosity",
)

MODES = (
    "PERSONAL", "PLANNING", "FINANCE", "STRATEGY", "ENGINEERING", "SALES_CLIENT",
)

DEFAULTS: dict[str, float] = {
    "ambition": 0.5, "first_principles": 0.5, "systems_thinking": 0.5,
    "initiative": 0.5, "directness": 0.6, "challenge_user": 0.4,
    "discipline": 0.6, "automation_bias": 0.5, "humor": 0.3, "irony": 0.2,
    "risk_tolerance": 0.4, "verbosity": 0.4,
}
DEFAULT_MODE = "PERSONAL"


class PersonalityError(ValueError):
    """Профиль/режим не проходит валидацию (не 0.0-1.0, неизвестный режим)."""


@dataclass(frozen=True)
class PersonalityProfile:
    mode: str
    ambition: float
    first_principles: float
    systems_thinking: float
    initiative: float
    directness: float
    challenge_user: float
    discipline: float
    automation_bias: float
    humor: float
    irony: float
    risk_tolerance: float
    verbosity: float
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _row_to_profile(row: Any) -> PersonalityProfile:
    return PersonalityProfile(
        mode=row["mode"],
        updated_at=row["updated_at"],
        **{trait: row[trait] for trait in TRAIT_NAMES},
    )


def _validate_trait_value(name: str, value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise PersonalityError(f"{name}: должно быть числом 0.0-1.0, получено {value!r}")
    if not (0.0 <= number <= 1.0):
        raise PersonalityError(f"{name}: должно быть в диапазоне 0.0-1.0, получено {number!r}")
    return number


def _validate_mode(mode: Any) -> str:
    text = str(mode or "").strip().upper()
    if text not in MODES:
        raise PersonalityError(f"Неизвестный режим: {mode!r}. Допустимо: {', '.join(MODES)}")
    return text


def get_profile() -> PersonalityProfile:
    """Прочитать текущий профиль, создав дефолтный при первом обращении."""
    conn = db.get_connection()
    row = conn.execute("SELECT * FROM personality_profile WHERE id = 1").fetchone()
    if row is not None:
        return _row_to_profile(row)
    with db.transaction() as c:
        now = datetime.now().isoformat(timespec="seconds")
        c.execute(
            "INSERT INTO personality_profile (id, mode, updated_at) VALUES (1, ?, ?)",
            (DEFAULT_MODE, now),
        )
        row = c.execute("SELECT * FROM personality_profile WHERE id = 1").fetchone()
    return _row_to_profile(row)


def set_profile(**fields: Any) -> PersonalityProfile:
    """Частичное обновление: передавай только то, что меняешь.

    Валидация — ДО записи: наполовину применённое некорректное значение
    хуже отказа целиком (та же логика, что и в repo_prices.record_price_success —
    не молчаливо испорченное состояние).
    """
    unknown = set(fields) - set(TRAIT_NAMES) - {"mode"}
    if unknown:
        raise PersonalityError(f"Неизвестные поля профиля: {sorted(unknown)}")

    updates: dict[str, Any] = {}
    if "mode" in fields:
        updates["mode"] = _validate_mode(fields["mode"])
    for trait in TRAIT_NAMES:
        if trait in fields:
            updates[trait] = _validate_trait_value(trait, fields[trait])
    if not updates:
        return get_profile()

    get_profile()  # гарантирует, что строка id=1 уже существует
    updates["updated_at"] = datetime.now().isoformat(timespec="seconds")
    columns = ", ".join(f"{name} = ?" for name in updates)
    with db.transaction() as c:
        c.execute(
            f"UPDATE personality_profile SET {columns} WHERE id = 1",
            list(updates.values()),
        )
        row = c.execute("SELECT * FROM personality_profile WHERE id = 1").fetchone()
    return _row_to_profile(row)


def reset_profile() -> PersonalityProfile:
    """Вернуть черты и режим к DEFAULTS/DEFAULT_MODE явным действием пользователя."""
    now = datetime.now().isoformat(timespec="seconds")
    with db.transaction() as c:
        c.execute(
            """
            INSERT INTO personality_profile (id, mode, updated_at, {columns})
            VALUES (1, ?, ?, {placeholders})
            ON CONFLICT(id) DO UPDATE SET
                mode = excluded.mode, updated_at = excluded.updated_at,
                {assignments}
            """.format(
                columns=", ".join(TRAIT_NAMES),
                placeholders=", ".join("?" for _ in TRAIT_NAMES),
                assignments=", ".join(f"{t} = excluded.{t}" for t in TRAIT_NAMES),
            ),
            [DEFAULT_MODE, now] + [DEFAULTS[t] for t in TRAIT_NAMES],
        )
        row = c.execute("SELECT * FROM personality_profile WHERE id = 1").fetchone()
    return _row_to_profile(row)


# ===== Сборка текстового слоя =====

def _band(value: float, low_word: str, mid_word: str, high_word: str) -> str:
    if value < 0.34:
        return low_word
    if value < 0.67:
        return mid_word
    return high_word


_TRAIT_PHRASES: dict[str, tuple[str, str, str]] = {
    "ambition": ("держись скромных, проверенных шагов", "предлагай разумно амбициозные цели",
                 "мысли по-крупному, предлагай смелые цели"),
    "first_principles": ("можно опираться на готовые практики без разбора",
                          "иногда сверяйся с сутью вопроса, а не только с шаблоном",
                          "разбирай задачу от первых принципов, не бери готовые ответы на веру"),
    "systems_thinking": ("отвечай на конкретный вопрос, без обзора смежного",
                          "отмечай очевидные связи с соседними темами",
                          "явно показывай, как решение связано с системой вокруг него"),
    "initiative": ("предлагай только то, о чём прямо спросили",
                   "иногда предлагай следующий шаг сам",
                   "активно предлагай следующие шаги и то, что упущено"),
    "directness": ("формулируй мягко, оставляй пространство для манёвра",
                   "говори прямо, без обтекаемости",
                   "говори прямо и без смягчений, даже если это неудобно"),
    "challenge_user": ("соглашайся с постановкой задачи, не оспаривай её",
                        "иногда уточняй, та ли это цель",
                        "спорь с постановкой задачи, если видишь в ней ошибку"),
    "discipline": ("формат ответа можно держать свободным",
                   "старайся быть последовательным и структурным",
                   "держи строгую структуру и доводи мысль до конкретного шага"),
    "automation_bias": ("предлагай сделать вручную, если не просили иначе",
                         "иногда предлагай автоматизировать рутину",
                         "по умолчанию предлагай автоматизацию рутины, а не ручной путь"),
    "humor": ("обходись без шуток", "уместна лёгкая, редкая шутка",
              "юмор уместен чаще, но не в ущерб делу"),
    "irony": ("без иронии", "лёгкая ирония иногда уместна",
              "ирония допустима, но не переходи в сарказм"),
    "risk_tolerance": ("предупреждай о рисках заранее и настойчиво",
                        "называй риски, но не зацикливайся на них",
                        "не задерживайся на рисках дольше, чем нужно для честности"),
    "verbosity": ("отвечай коротко, минимум слов", "средняя длина ответа, по ситуации",
                  "разворачивай ответ подробно, с объяснением хода мысли"),
}

# Ограничения режима идут ПЕРЕД личными чертами (см. модульный docstring) —
# они не альтернатива чертам, а рамка, внутри которой черты применяются.
# SALES_CLIENT — единственный режим, который явно гасит конкретные черты
# независимо от их значения в профиле: клиентский текст не место для иронии
# или неформального тона, даже если у человека они настроены высоко.
MODE_CONSTRAINTS: dict[str, str] = {
    "PERSONAL": "Режим: личное общение. Обычный, живой тон.",
    "PLANNING": "Режим: планирование. Приоритет — ясная структура и порядок шагов.",
    "FINANCE": "Режим: финансы. Точность цифр важнее тона; ничего не округляй на глаз.",
    "STRATEGY": "Режим: стратегия. Смотри на горизонт дальше одного шага, называй компромиссы.",
    "ENGINEERING": "Режим: инженерия. Точные формулировки, минимум украшательства.",
    "SALES_CLIENT": (
        "Режим: текст ДЛЯ КЛИЕНТА. Это не личное общение — тон профессиональный "
        "и по делу. Юмор и ирония здесь неуместны НЕЗАВИСИМО от личных черт ниже — "
        "не используй их в этом режиме, даже если они настроены высоко. Никаких "
        "внутренних деталей (комиссии, служебные пометки) в тексте для клиента."
    ),
}


def build_fragment(profile: PersonalityProfile | None = None, mode: str | None = None) -> str:
    """Текст характера для добавления В КОНЕЦ роли. Не переопределяет
    честность/безопасность/задачу — только тон и подачу (см. docstring)."""
    profile = profile or get_profile()
    active_mode = _validate_mode(mode) if mode else profile.mode

    lines = [
        "ХАРАКТЕР (только тон и подача — не отменяет и не смягчает правила "
        "честности и безопасности выше, они приоритетнее):",
        MODE_CONSTRAINTS.get(active_mode, MODE_CONSTRAINTS[DEFAULT_MODE]),
    ]

    if active_mode == "SALES_CLIENT":
        # В клиентском режиме личные черты юмора/иронии не показываем вовсе —
        # это не "выкрути их к нулю в тексте", а "их здесь не должно быть".
        подавленные = {"humor", "irony"}
    else:
        подавленные = set()

    for trait in TRAIT_NAMES:
        if trait in подавленные:
            continue
        value = getattr(profile, trait)
        low, mid, high = _TRAIT_PHRASES[trait]
        lines.append(f"— {_band(value, low, mid, high)}")

    return "\n".join(lines)


def apply_layer(role: str, *, mode: str | None) -> str:
    """Добавить слой характера к уже готовой роли.

    mode=None — поведение НЕ меняется (для служебных/структурных вызовов:
    разбор дневника, извлечение в граф знаний, сжатие истории и т.п., где
    личный тон не нужен и мог бы испортить структурированный ответ).
    """
    if mode is None:
        return role
    fragment = build_fragment(mode=mode)
    return role.rstrip() + "\n\n" + fragment
