# -*- coding: utf-8 -*-
"""
Озвучка ответов Джарвиса — локально, без интернета.

Зачем. Голос внутрь уже есть (Whisper слышит), голоса наружу не было.
А самая частая обстановка — за рулём между показами: смотреть в экран
нельзя, слушать можно.

Чем говорим. Три пути, от лучшего к худшему:

1. piper — маленький офлайн-синтезатор с приличным русским голосом.
   Ставится один раз, дальше работает без интернета и бесплатно.
2. macOS `say` — встроен в систему, ставить нечего. Русский голос
   (Milena) обычно уже есть. Звучит хуже piper, но работает всегда.
3. Ничего. Тогда честно говорим, что озвучки нет, и не притворяемся.

Что НЕ озвучивается. Ссылки, длинные числа и разметку читать вслух
бессмысленно — «эйч-ти-ти-пи-эс-двоеточие» никому не нужно. Текст
готовится к произношению отдельно: цены превращаются в «девять
миллионов двести тысяч», ссылки выбрасываются.
"""

import os
import re
import shutil
import subprocess
import threading
from typing import Any, Dict, Optional

import logger as log_module

_BASE = os.path.dirname(os.path.abspath(__file__))

ГОЛОСА_ПАПКА = os.environ.get(
    "PIPER_VOICES", os.path.join(_BASE, "data", "голоса"))
ГОЛОС_ПО_УМОЛЧАНИЮ = os.environ.get("PIPER_VOICE", "ru_RU-dmitri-medium")
ГОЛОС_MACOS = os.environ.get("MACOS_VOICE", "Milena")

# Длинный ответ вслух не дослушивают. Обрезаем и говорим об этом честно.
ПРЕДЕЛ_СИМВОЛОВ = int(os.environ.get("TTS_MAX_CHARS", "1200"))

_замок = threading.Lock()


# ===== Что умеет эта машина =====

def путь_к_piper() -> Optional[str]:
    return shutil.which("piper") or shutil.which("piper-tts")


def файл_голоса(имя: str = "") -> Optional[str]:
    """Найти файл голоса .onnx. Их кладут в data/голоса."""
    имя = имя or ГОЛОС_ПО_УМОЛЧАНИЮ
    прямой = os.path.join(ГОЛОСА_ПАПКА, f"{имя}.onnx")
    if os.path.exists(прямой):
        return прямой
    try:
        for файл in sorted(os.listdir(ГОЛОСА_ПАПКА)):
            if файл.endswith(".onnx"):
                return os.path.join(ГОЛОСА_ПАПКА, файл)
    except OSError:
        pass
    return None


def есть_say() -> bool:
    """Встроенный синтезатор macOS."""
    return bool(shutil.which("say"))


def как_говорим() -> str:
    """Каким способом озвучиваем: piper, say или никак."""
    if путь_к_piper() and файл_голоса():
        return "piper"
    if есть_say():
        return "say"
    return "нет"


def доступна() -> bool:
    return как_говорим() != "нет"


# ===== Подготовка текста =====

_ССЫЛКА = re.compile(r"https?://\S+|www\.\S+", re.I)
_РАЗМЕТКА = re.compile(r"[*_`#>|]+")
_ЗНАЧКИ = re.compile(
    "[\U0001F300-\U0001FAFF☀-➿️←-⇿]", flags=re.UNICODE)

_ЕДИНИЦЫ = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь",
            "восемь", "девять"]


_СОТНИ = ["", "сто", "двести", "триста", "четыреста", "пятьсот",
          "шестьсот", "семьсот", "восемьсот", "девятьсот"]
_ДЕСЯТКИ = ["", "десять", "двадцать", "тридцать", "сорок", "пятьдесят",
            "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]


def _тысячи_словами(тысяч: int) -> str:
    """«200» → «двести тысяч». Круглые сотни покрывают почти все цены."""
    if тысяч % 100 == 0 and тысяч < 1000:
        сотни = _СОТНИ[тысяч // 100]
        return f"{сотни} тысяч" if сотни else ""
    if тысяч % 10 == 0 and тысяч < 100:
        return f"{_ДЕСЯТКИ[тысяч // 10]} тысяч"
    return f"{тысяч} тысяч"          # некруглое — пусть читает цифрами


def _миллионы_словами(число: int) -> str:
    """«9200000» → «девять миллионов двести тысяч».

    Цену вслух цифрами слушать невозможно, а именно цены звучат чаще всего.
    Разбираем только круглые суммы — остальное оставляем как есть.
    """
    if число < 1_000_000 or число % 1000:
        return ""
    млн, остаток = divmod(число, 1_000_000)
    if млн > 9:
        return ""
    слово = "миллион" if млн == 1 else ("миллиона" if млн < 5 else "миллионов")
    части = [f"{_ЕДИНИЦЫ[млн].replace('одна', 'один').replace('две', 'два')} {слово}"]
    тысяч = остаток // 1000
    if тысяч:
        части.append(_тысячи_словами(тысяч))
    return " ".join(части)


def подготовить(текст: str) -> str:
    """Убрать из текста то, что бессмысленно произносить вслух."""
    т = str(текст or "")
    т = _ССЫЛКА.sub(" ссылку отправил ", т)
    т = _ЗНАЧКИ.sub(" ", т)
    т = _РАЗМЕТКА.sub("", т)

    # Цены — словами: «от 9 200 000 ₽» → «от девять миллионов двести тысяч рублей»
    def заменить(m):
        число = int(re.sub(r"[\s ]", "", m.group(1)))
        словами = _миллионы_словами(число)
        return словами if словами else m.group(1)

    т = re.sub(r"(\d[\d\s ]{5,}\d)", заменить, т)
    т = т.replace("₽", " рублей").replace("м²", " квадратных метров")
    т = re.sub(r"\s{2,}", " ", т).strip()

    if len(т) > ПРЕДЕЛ_СИМВОЛОВ:
        обрезано = т[:ПРЕДЕЛ_СИМВОЛОВ].rsplit(".", 1)[0]
        т = (обрезано or т[:ПРЕДЕЛ_СИМВОЛОВ]) + ". Дальше смотри на экране."
    return т


# ===== Произнесение =====

def _в_файл_piper(текст: str, куда: str, голос: str = "") -> bool:
    исполняемый, файл = путь_к_piper(), файл_голоса(голос)
    if not исполняемый or not файл:
        return False
    try:
        subprocess.run(
            [исполняемый, "--model", файл, "--output_file", куда],
            input=текст.encode("utf-8"),
            capture_output=True, timeout=120, check=True,
        )
        return os.path.exists(куда) and os.path.getsize(куда) > 0
    except (subprocess.SubprocessError, OSError) as exc:
        log_module.log_warning(f"piper не озвучил: {exc}")
        return False


def в_файл(текст: str, куда: str, голос: str = "") -> Dict[str, Any]:
    """Записать озвучку в файл. Нужно для Telegram и для скачивания."""
    готовый = подготовить(текст)
    if not готовый:
        return {"ok": False, "причина": "Пустой текст"}

    if _в_файл_piper(готовый, куда, голос):
        return {"ok": True, "файл": куда, "чем": "piper"}

    if есть_say():
        try:
            subprocess.run(["say", "-v", ГОЛОС_MACOS, "-o", куда,
                            "--data-format=LEF32@22050", готовый],
                           capture_output=True, timeout=120, check=True)
            return {"ok": True, "файл": куда, "чем": "say"}
        except (subprocess.SubprocessError, OSError) as exc:
            log_module.log_warning(f"say не озвучил: {exc}")

    return {"ok": False, "причина": "Синтезатор речи не установлен",
            "совет": "Запусти «Включить-голос.command»"}


def сказать(текст: str, голос: str = "") -> Dict[str, Any]:
    """Произнести вслух прямо сейчас, не блокируя ответ.

    Речь идёт отдельным потоком: иначе Джарвис молчал бы в чате, пока
    договаривает вслух. Второй запрос обрывает первый — перебивать
    естественнее, чем ждать очереди.
    """
    готовый = подготовить(текст)
    if not готовый:
        return {"ok": False, "причина": "Пустой текст"}
    способ = как_говорим()
    if способ == "нет":
        return {"ok": False, "причина": "Синтезатор речи не установлен",
                "совет": "Запусти «Включить-голос.command»"}

    def говорить():
        with _замок:
            try:
                if способ == "piper":
                    import tempfile
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                        врем = f.name
                    try:
                        if _в_файл_piper(готовый, врем, голос):
                            subprocess.run(["afplay", врем], capture_output=True,
                                           timeout=300)
                    finally:
                        try:
                            os.remove(врем)
                        except OSError:
                            pass
                else:
                    subprocess.run(["say", "-v", ГОЛОС_MACOS, готовый],
                                   capture_output=True, timeout=300)
            except Exception as exc:
                log_module.log_warning(f"Озвучка не удалась: {exc}")

    threading.Thread(target=говорить, daemon=True, name="озвучка").start()
    return {"ok": True, "чем": способ, "символов": len(готовый)}


def замолчать() -> None:
    """Прервать речь. Нужно, когда человек уже понял и хочет дальше."""
    for имя in ("say", "afplay"):
        try:
            subprocess.run(["pkill", "-x", имя], capture_output=True, timeout=5)
        except (subprocess.SubprocessError, OSError):
            pass


def состояние() -> str:
    """Человеческий ответ на «умеешь ли ты говорить»."""
    способ = как_говорим()
    if способ == "piper":
        return (f"Говорю голосом piper ({os.path.basename(файл_голоса() or '')}). "
                f"Работает офлайн.")
    if способ == "say":
        return (f"Говорю встроенным голосом macOS ({ГОЛОС_MACOS}). "
                f"Для голоса получше запусти «Включить-голос.command».")
    return ("Говорить пока не умею — синтезатор не установлен. "
            "Запусти «Включить-голос.command».")
