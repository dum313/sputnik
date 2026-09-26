# -*- coding: utf-8 -*-
"""
Скриншоты переписок (WhatsApp/Telegram) → текст → разбор как разговор.

Скинул скрин в панель «Разговоры» (или в папку data/скриншоты) →
vision-модель в LM Studio (Gemma / Qwen-VL) читает переписку с картинки →
дальше тот же конвейер, что и для звонков: клиент, суть, договорённости →
граф знаний, личная память, задача в план дня.

Настройка: в LM Studio должна быть загружена модель с поддержкой изображений
(например, gemma-3-12b-it). Имя — в .env: VISION_MODEL=gemma (по части имени).
"""

import os
import base64
from typing import Any, Dict, List

import logger as log_module

_BASE = os.path.dirname(os.path.abspath(__file__))
SCREENSHOTS_DIR = os.environ.get(
    "SCREENSHOTS_DIR", os.path.join(_BASE, "data", "скриншоты"))

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}

VISION_ROLE = (
    "Ты читаешь скриншот переписки с клиентом (WhatsApp/Telegram/СМС). "
    "Перепиши ВЕСЬ видимый текст переписки дословно, в формате:\n"
    "Клиент: ...\nЯ: ...\n"
    "Ничего не выдумывай и не добавляй от себя. Если текст не читается — "
    "напиши «не читается»."
)


def vision_model_name() -> str:
    return os.environ.get("VISION_MODEL", "gemma").strip() or "gemma"


def ensure_dirs() -> None:
    os.makedirs(SCREENSHOTS_DIR, exist_ok=True)


def image_to_text(path: str) -> str:
    """Прочитать переписку со скриншота через vision-модель LM Studio."""
    import models
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    mime = "jpeg" if ext in {"jpg", "jpeg"} else ext
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    client = models.get_local_client()
    model = models.resolve_local_model(vision_model_name())
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": VISION_ROLE},
            {"role": "user", "content": [
                {"type": "text", "text": "Перепиши текст переписки со скриншота."},
                {"type": "image_url", "image_url": {
                    "url": f"data:image/{mime};base64,{b64}"}},
            ]},
        ],
    )
    text = (response.choices[0].message.content or "").strip()
    log_module.log_info(f"Скриншот прочитан: {os.path.basename(path)} "
                        f"({len(text)} символов, модель {model})")
    return text


def process_screenshot(path: str) -> Dict[str, Any]:
    """Скриншот → текст → стандартный разбор разговора."""
    try:
        text = image_to_text(path)
    except Exception as e:
        log_module.log_error(f"Vision не прочитал {os.path.basename(path)}: {e}")
        return {"file": os.path.basename(path), "ok": False,
                "error": f"Vision-модель недоступна или не читает: {e}. "
                         f"Проверь, что в LM Studio загружена модель "
                         f"с изображениями (VISION_MODEL={vision_model_name()})."}
    if not text or "не читается" in text.lower()[:40]:
        return {"file": os.path.basename(path), "ok": False,
                "error": "Текст на скриншоте не читается"}

    # Дальше — как обычный разговор: разбор, память, задача
    import conversations
    stem = os.path.splitext(os.path.basename(path))[0]
    txt_path = os.path.join(conversations.CONVERSATIONS_DIR, f"скрин-{stem}.txt")
    conversations.ensure_dirs()
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(f"[Переписка со скриншота {os.path.basename(path)}]\n\n{text}")
    result = conversations.process_conversation(txt_path)
    result["source"] = "скриншот"
    result["recognized_text"] = text[:600]
    return result


def process_new_screenshots() -> List[Dict[str, Any]]:
    """Обработать все новые изображения в папке скриншотов."""
    ensure_dirs()
    index_path = os.path.join(SCREENSHOTS_DIR, ".обработано.json")
    import json
    try:
        with open(index_path, "r", encoding="utf-8") as f:
            processed = set(json.load(f).get("processed", []))
    except (OSError, json.JSONDecodeError):
        processed = set()

    results = []
    for name in sorted(os.listdir(SCREENSHOTS_DIR)):
        path = os.path.join(SCREENSHOTS_DIR, name)
        ext = os.path.splitext(name)[1].lower()
        if (not os.path.isfile(path) or name.startswith(".")
                or name in processed or ext not in IMAGE_EXTENSIONS):
            continue
        results.append(process_screenshot(path))
        processed.add(name)

    with open(index_path, "w", encoding="utf-8") as f:
        json.dump({"processed": sorted(processed)}, f,
                  ensure_ascii=False, indent=2)
    return results
