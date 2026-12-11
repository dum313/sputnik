# -*- coding: utf-8 -*-
"""
Telegram-бот: весь Джарвис с телефона.

Включается сам, когда в .env появится TELEGRAM_BOT_TOKEN
(создать бота: в Telegram найди @BotFather → /newbot → скопируй токен).

Безопасность:
- отвечает ТОЛЬКО разрешённым chat id (TELEGRAM_CHAT_ID в .env, через запятую);
- если список пуст — первому написавшему бот сообщает его chat id
  и просит добавить его в .env (никому больше не отвечает).

Умеет:
- любой текст → задача агентам (та же оркестрация, что и в интерфейсе);
- голосовое сообщение → офлайн-расшифровка Whisper → задача агентам;
- /старт или /start — справка; /задачи — план дня; /клиенты — сводка CRM.

Работает через long-polling (getUpdates) — белый IP не нужен,
достаточно включённого Мака с интернетом. LLM остаётся локальной.
"""

import os
import json
import time
import threading
from typing import Any, Dict, List, Optional

import config
import logger as log_module

API = "https://api.telegram.org/bot{token}/{method}"
_BASE = os.path.dirname(os.path.abspath(__file__))
VOICE_DIR = os.path.join(_BASE, "data", "разговоры")  # голосовые падают сюда же


class TelegramAPIError(RuntimeError):
    """Ошибка обращения к Telegram API. Сообщение НЕ содержит URL/токен.

    АУДИТ-КОДА-2026-08-21.md, SEC-02: URL Telegram — это .../bot<ТОКЕН>/....
    `requests.RequestException` при обрыве связи/таймауте печатает URL целиком
    в своём сообщении, и это действующий токен уходил в errors.log просто от
    вызова `str(e)` в любом `except Exception as e: log(...)`. Централизуем
    исключение здесь один раз — чем чинить каждый вызывающий код по одному.
    """

HELP = (
    "🤖 Джарвис на связи. Пиши задачу текстом или голосом:\n"
    "· «подборка для клиента, 2-комн до 6 млн»\n"
    "· «какие клиенты ждут звонка?»\n"
    "· «добавь задачу: позвонить застройщику завтра в 10»\n\n"
    "Команды: /задачи — план дня · /help — эта справка"
)

_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def allowed_chat_ids() -> List[int]:
    """Разрешённые chat id из .env (пустой список = ещё не настроено)."""
    raw = getattr(config, "TELEGRAM_CHAT_ID", "") or ""
    ids = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ids.append(int(part))
    return ids


def _api(method: str, **params: Any) -> Dict[str, Any]:
    import requests
    token = config.TELEGRAM_BOT_TOKEN
    try:
        r = requests.post(API.format(token=token, method=method),
                          json=params, timeout=70)
    except requests.RequestException as exc:
        raise TelegramAPIError(
            f"Telegram API запрос не удался: {type(exc).__name__}"
        ) from None
    return r.json()


def send_message(chat_id: int, text: str) -> None:
    """Отправить сообщение (Telegram ограничивает 4096 символов)."""
    for i in range(0, max(len(text), 1), 3900):
        chunk = text[i:i + 3900]
        try:
            _api("sendMessage", chat_id=chat_id, text=chunk)
        except Exception as e:
            # _api() уже оборачивает сетевые ошибки в TelegramAPIError без
            # URL/токена (см. класс выше) — здесь можно безопасно печатать {e}.
            log_module.log_warning(f"Telegram send failed: {e}")
            return


def push(text: str) -> bool:
    """Написать хозяину первым — из фоновых задач, без его вопроса.

    Раньше все напоминания уходили только в уведомления macOS, то есть
    работали, лишь когда Пользователь за компьютером. Телефон при этом молчал.
    Здесь мессенджер становится равноправным каналом: напоминание доходит
    туда, где человек на самом деле находится.

    Молча ничего не делает, если бот не настроен или chat id не задан —
    фоновая задача не должна падать из-за ненастроенного канала.
    Возвращает True, если сообщение ушло хотя бы одному адресату.
    """
    if not getattr(config, "TELEGRAM_BOT_TOKEN", ""):
        return False
    ids = allowed_chat_ids()
    if not ids:
        return False
    отправлено = False
    for chat_id in ids:
        try:
            send_message(chat_id, text)
            отправлено = True
        except Exception as e:
            log_module.log_warning(f"Telegram push failed ({chat_id}): {e}")
    return отправлено


def _download_voice(file_id: str) -> Optional[str]:
    """Скачать голосовое в data/разговоры, вернуть путь."""
    import requests
    try:
        info = _api("getFile", file_id=file_id)
        path = info["result"]["file_path"]
        url = (f"https://api.telegram.org/file/bot"
               f"{config.TELEGRAM_BOT_TOKEN}/{path}")
        os.makedirs(VOICE_DIR, exist_ok=True)
        out = os.path.join(VOICE_DIR,
                           f"тг-голос-{time.strftime('%Y%m%d-%H%M%S')}.ogg")
        try:
            content = requests.get(url, timeout=120).content
        except requests.RequestException as exc:
            # url выше содержит токен — исключение requests его печатает
            # целиком, поэтому здесь своя обёртка, а не общий except ниже.
            raise TelegramAPIError(
                f"Скачивание голосового не удалось: {type(exc).__name__}"
            ) from None
        with open(out, "wb") as f:
            f.write(content)
        return out
    except Exception as e:
        log_module.log_warning(f"Telegram voice download failed: {e}")
        return None


def handle_text(text: str) -> str:
    """Текст → команда или задача агентам. Возвращает ответ."""
    t = text.strip()
    low = t.lower().lstrip("/")
    if low in {"start", "старт", "help", "помощь"}:
        return HELP
    if low in {"задачи", "план", "план дня"}:
        try:
            import tasks_planner
            items = tasks_planner.list_tasks()
            if not items:
                return "📅 План дня пуст."
            lines = [("✅ " if i.get("done") else "· ") + i.get("text", "")
                     + (f" ({i['due']})" if i.get("due") else "")
                     for i in items]
            return "📅 План дня:\n" + "\n".join(lines[:30])
        except Exception as e:
            return f"Не смог прочитать задачи: {e}"
    if low in {"джарвис", "jarvis"}:
        return ("⚡ Я здесь. Я Джарвис, а не Ультрон — мировое господство "
                "не планирую, максимум господство в новостройках Красноярска.")
    # Всё остальное — задача агентам
    import agents

    # В переписке важнее скорость: один агент вместо двух, короткий ответ,
    # урезанный контекст. Вернуть полную команду с Критиком: TELEGRAM_QUICK=0.
    if getattr(config, "TELEGRAM_QUICK", True):
        try:
            answer = agents.answer_fast(t)
        except Exception as e:
            log_module.log_error(f"Быстрый ответ не удался: {e}")
            return f"⚠ Ошибка агентов: {e}"
        return answer or "Не получилось составить ответ — попробуй переформулировать."

    try:
        result = agents.orchestrate_command(t)
    except Exception as e:
        return f"⚠ Ошибка агентов: {e}"
    steps = result.get("steps", [])
    final = ""
    for s in steps:
        if s.get("status") == "success":
            final = s.get("output", "")
    return final or "Не получилось составить ответ — попробуй переформулировать."


def _handle_update(upd: Dict[str, Any]) -> None:
    msg = upd.get("message") or upd.get("edited_message") or {}
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    if chat_id is None:
        return
    allowed = allowed_chat_ids()
    if not allowed:
        send_message(chat_id,
                     f"🔒 Привет! Твой chat id: {chat_id}\n"
                     f"Добавь в .env строку:\nTELEGRAM_CHAT_ID={chat_id}\n"
                     f"и перезапусти Джарвиса — тогда начну отвечать.")
        return
    if chat_id not in allowed:
        return  # чужим не отвечаем вообще

    if msg.get("voice") or msg.get("audio"):
        file_id = (msg.get("voice") or msg.get("audio"))["file_id"]
        send_message(chat_id, "🎙 Слушаю голосовое…")
        path = _download_voice(file_id)
        if not path:
            send_message(chat_id, "Не смог скачать голосовое.")
            return
        try:
            import diary
            text = diary.transcribe(path)
        except Exception as e:
            send_message(chat_id, f"Не смог расшифровать: {e}")
            return
        if not text.strip():
            send_message(chat_id, "Пустая расшифровка — повтори, пожалуйста.")
            return
        send_message(chat_id, f"📝 Понял: «{text[:300]}»\n⏳ Работаю…")
        send_message(chat_id, handle_text(text))
        return

    text = (msg.get("text") or "").strip()
    if not text:
        return
    if not text.startswith("/"):
        send_message(chat_id, "⏳ Думаю…")
    send_message(chat_id, handle_text(text))


def _poll_loop() -> None:
    log_module.log_info("Telegram-бот запущен (long-polling)")
    offset = 0
    while not _stop.is_set():
        try:
            resp = _api("getUpdates", offset=offset, timeout=50,
                        allowed_updates=["message"])
            for upd in resp.get("result", []):
                offset = max(offset, upd["update_id"] + 1)
                try:
                    _handle_update(upd)
                except Exception as e:
                    log_module.log_error(f"Telegram update failed: {e}")
        except Exception as e:
            log_module.log_warning(f"Telegram poll error: {e}")
            time.sleep(10)


def start_bot() -> bool:
    """Запустить бота в фоне, если настроен токен. True = запущен."""
    global _thread
    token = getattr(config, "TELEGRAM_BOT_TOKEN", "")
    if not token:
        return False
    if _thread and _thread.is_alive():
        return True
    _stop.clear()
    _thread = threading.Thread(target=_poll_loop, daemon=True)
    _thread.start()
    return True


def stop_bot() -> None:
    _stop.set()
