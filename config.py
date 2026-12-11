# -*- coding: utf-8 -*-
"""
Configuration module: modes, models, constants, environment validation.
"""

import os
from typing import Optional

import local_model_setup

# Путь к проекту нужен до загрузки .env: приложение может быть запущено
# двойным кликом по .app, когда текущая папка — не папка проекта.
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Загружаем переменные из .env (ключи API, MODE и т.д.)
try:
    from dotenv import load_dotenv
    # Не полагаемся на версию python-dotenv: старые сборки не знают этот
    # флаг, но тесты и приёмка обязаны не читать рабочие ключи вообще.
    if os.environ.get("PYTHON_DOTENV_DISABLED", "").lower() not in {"1", "true", "yes", "on"}:
        load_dotenv(dotenv_path=os.path.join(_BASE_DIR, ".env"))
except ImportError:
    # python-dotenv не установлен — используем только переменные окружения
    pass


def _ensure_native_arch() -> None:
    """
    На Apple Silicon перезапускаемся в arm64, если Python стартовал
    под Rosetta (x86_64) — иначе не грузятся arm64-библиотеки
    (ошибка «incompatible architecture»).
    """
    import sys
    import platform
    if sys.platform != "darwin" or platform.machine() != "x86_64":
        return
    if os.environ.get("AGENTS_ARCH_REEXEC"):
        return  # уже перезапускались — не зацикливаемся
    import subprocess
    try:
        is_arm_mac = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "hw.optional.arm64"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip() == "1"
    except Exception:
        return
    if is_arm_mac:
        os.environ["AGENTS_ARCH_REEXEC"] = "1"
        print("↻ Перезапуск в родном режиме Apple Silicon (arm64)…")
        os.execv("/usr/bin/arch",
                 ["/usr/bin/arch", "-arm64", sys.executable] + sys.argv)


_ensure_native_arch()


# ===== Helper functions =====

def _env_float(name: str, default: float) -> float:
    """Безопасно читает float из окружения."""
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    """Безопасно читает целое число из окружения."""
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# ===== Режимы работы =====
MODE: str = os.environ.get("MODE", "offline").strip().lower()
VALID_MODES = {"offline", "cloud"}

if MODE not in VALID_MODES:
    raise ValueError(
        f"Неверный MODE={MODE!r}. Допустимые значения: {VALID_MODES}. "
        "Установи в .env: MODE=offline или MODE=cloud"
    )


# ===== Модели =====
import db

LOCAL_MODEL_PREFERENCE = (
    local_model_setup.load_preference(db.DB_FILE) if MODE == "offline" else None
)
MODEL_CLAUDE_FAST = "claude-haiku-4-5-20251001"   # дешёвая, для рутины
MODEL_CLAUDE_SMART = "claude-sonnet-5"            # умнее, для анализа
MODEL_GPT = "gpt-4o"                              # модель OpenAI
LOCAL_BASE_URL = os.environ.get("LOCAL_BASE_URL", "http://localhost:1234/v1")
# LM Studio может показывать полное имя репозитория/квантизации. models.py
# сверяет этот короткий идентификатор с /v1/models и подставляет точное имя.
MODEL_LOCAL = os.environ.get("LOCAL_MODEL", "gpt-oss-20b").strip() or "gpt-oss-20b"
if LOCAL_MODEL_PREFERENCE and LOCAL_MODEL_PREFERENCE.backend == "lmstudio":
    MODEL_LOCAL = LOCAL_MODEL_PREFERENCE.target
LOCAL_MODEL = MODEL_LOCAL  # Явное имя для обратной совместимости и диагностики.

# Быстрая локальная модель для фоновой рутины (дневник, граф, разговоры,
# самообучение). Пусто = использовать основную. Если задана, но не загружена
# в LM Studio — автоматически откатываемся на основную.
MODEL_LOCAL_FAST = os.environ.get("LOCAL_MODEL_FAST", "").strip()


def local_routine_model() -> str:
    """Модель для фоновой рутины: быстрая, если задана, иначе основная."""
    return MODEL_LOCAL_FAST or MODEL_LOCAL

# Таймауты и retry
# Локальные модели отвечают медленно — даём до 2 минут на ответ
LOCAL_TIMEOUT = _env_float("LOCAL_TIMEOUT", 120.0)
API_TIMEOUT = _env_float("API_TIMEOUT", 30.0)
MAX_RETRIES = 3


# ===== Пути файлов =====
PAMYAT_FILE = os.environ.get("PAMYAT_FILE", os.path.join(_BASE_DIR, "pamyat.json"))
DIALOG_FILE = os.environ.get("DIALOG_FILE", os.path.join(_BASE_DIR, "dialog.json"))
ERRORS_LOG_FILE = os.environ.get(
    "ERRORS_LOG_FILE", os.path.join(_BASE_DIR, "errors.log")
)

# Папка с навыками (markdown-инструкции для агентов).
# По умолчанию — папка skills рядом с проектом; можно указать свою через .env,
# например путь к папке "Навыки" в Obsidian-хранилище.
SKILLS_DIR = os.environ.get("SKILLS_DIR", os.path.join(_BASE_DIR, "skills"))

# Файл глобального контекста/памяти пользователя (Контекст.md).
# Если папка навыков находится в Obsidian (например, .../00-Система/Навыки),
# то Контекст.md лежит на уровень выше — в .../00-Система/Контекст.md.
_skills_parent = os.path.dirname(SKILLS_DIR)
CONTEXT_FILE = os.environ.get("CONTEXT_FILE", os.path.join(_skills_parent, "Контекст.md"))


# ===== Аудио-дневник =====
# Модель распознавания речи (faster-whisper): tiny / base / small / medium
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
# Whisper изолирован от основного Python 3.14: отдельное окружение не может
# сломать сервер Джарвиса зависимостями PyAV/CTranslate2.
WHISPER_PYTHON = os.environ.get(
    "WHISPER_PYTHON", os.path.join(_BASE_DIR, ".whisper-venv", "bin", "python3")
)
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE_TYPE", "int8")
WHISPER_TRANSCRIBE_TIMEOUT_SECONDS = _env_int("WHISPER_TRANSCRIBE_TIMEOUT_SECONDS", 60 * 60)
WHISPER_CACHE_DIR = os.environ.get(
    "WHISPER_CACHE_DIR",
    os.path.join(_BASE_DIR, "data", "whisper-cache"),
)
# Лимит размера загружаемого файла дневника (для защиты памяти/диска от 1-гига
# видеозаписей; влияет на автоматический пропуск с понятной пометкой в отчёте.
DIARY_MAX_FILE_BYTES = _env_int("DIARY_MAX_FILE_BYTES", 750 * 1024 * 1024)
# Куда складывать текстовые дневниковые заметки (можно указать папку Obsidian,
# например .../Хранилище/03-Дневник)
DIARY_NOTES_DIR = os.environ.get(
    "DIARY_NOTES_DIR", os.path.join(_BASE_DIR, "data", "diary", "notes")
)
# Файл личной памяти — важные факты из дневника; агенты видят его в контексте
PERSONAL_MEMORY_FILE = os.environ.get(
    "PERSONAL_MEMORY_FILE",
    os.path.join(_BASE_DIR, "data", "knowledge", "личная-память.md"),
)


# ===== Инструменты агентов =====
# Bitrix24: URL входящего вебхука (Разработчикам → Другое → Входящий вебхук)
BITRIX_WEBHOOK_URL = os.environ.get("BITRIX_WEBHOOK_URL", "").strip()
# Профиль браузера Playwright (сохраняет логины между запусками)
BROWSER_PROFILE_DIR = os.environ.get(
    "BROWSER_PROFILE_DIR", os.path.join(_BASE_DIR, "data", "browser-profile")
)
# Максимум раундов вызова инструментов за один запрос агента
MAX_TOOL_ROUNDS = int(os.environ.get("MAX_TOOL_ROUNDS", "6"))
# Через сколько дней база ЖК/акций считается требующей перепроверки.
DEVELOPERS_MAX_AGE_DAYS = max(1, _env_int("DEVELOPERS_MAX_AGE_DAYS", 7))
# Корневой сертификат, если интернет идёт через прокси, который вскрывает TLS
# (корпоративный, антивирусный, песочница ИИ-агента). Без него поиск падает
# с «self-signed certificate in certificate chain». Проверку сертификата
# отключать нельзя: подменённая страница даст цену посредника (см. CLAUDE.md).
EXTRA_CA_BUNDLE = os.environ.get("EXTRA_CA_BUNDLE", "").strip()

# Быстрый режим: один агент вместо трёх (ответ втрое быстрее). 0 = вся команда.
FAST_MODE = os.environ.get("FAST_MODE", "1").strip().lower() in {"1", "true", "yes", "on"}
# Ограничение длины ответа локальной модели — короче ответ, быстрее генерация
LOCAL_MAX_TOKENS = int(os.environ.get("LOCAL_MAX_TOKENS", "900"))
# Отключить «размышления вслух» у reasoning-моделей (Qwen3.5 и подобных).
# Эти токены всё равно вырезаются из ответа, но время на них тратится
# полностью. 0 — вернуть размышления, если качество важнее скорости.
LOCAL_DISABLE_THINKING = os.environ.get(
    "LOCAL_DISABLE_THINKING", "1"
).strip().lower() in {"1", "true", "yes", "on"}

# Telegram-бот: токен от @BotFather; chat id владельца (через запятую).
# Пока токен пуст — бот просто не запускается.
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

# Скорость ответов в переписке. В мессенджере важнее получить ответ за 10 секунд,
# чем идеальный за минуту, поэтому у Telegram свои настройки.
#   TELEGRAM_QUICK=1 — отвечает один агент без Критика (второй проход по модели
#                      удваивал ожидание). 0 — как в интерфейсе, с Критиком.
#   TELEGRAM_MODEL   — своя модель для переписки, например лёгкая 4B рядом с
#                      основной 9B. Пусто = та же, что в LOCAL_MODEL.
#   TELEGRAM_MAX_TOKENS — потолок длины ответа: короче ответ = быстрее генерация.
TELEGRAM_QUICK = os.environ.get("TELEGRAM_QUICK", "1").strip().lower() in {
    "1", "true", "yes", "on"
}
TELEGRAM_MODEL = os.environ.get("TELEGRAM_MODEL", "").strip()
TELEGRAM_MAX_TOKENS = int(os.environ.get("TELEGRAM_MAX_TOKENS", "500"))
# Отдельный, более щедрый потолок для ответов с поиском и чтением страниц:
# в контекст приходит несколько тысяч токенов, и на 500 модель успевала
# только подумать — пользователь получал «модель задумалась».
TELEGRAM_TOOL_MAX_TOKENS = int(os.environ.get("TELEGRAM_TOOL_MAX_TOKENS", "1200"))

# Официальный WhatsApp Cloud API. Пустые значения означают «не настроено»;
# версия API задаётся явно, чтобы приложение не продолжало молча работать на
# устаревшей версии. Список шаблонов: name:language через запятую.
WHATSAPP_CLOUD_ACCESS_TOKEN = os.environ.get("WHATSAPP_CLOUD_ACCESS_TOKEN", "").strip()
WHATSAPP_CLOUD_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_CLOUD_PHONE_NUMBER_ID", "").strip()
WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID = os.environ.get(
    "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID", ""
).strip()
WHATSAPP_CLOUD_API_VERSION = os.environ.get("WHATSAPP_CLOUD_API_VERSION", "").strip()
WHATSAPP_CLOUD_APPROVED_TEMPLATES = os.environ.get(
    "WHATSAPP_CLOUD_APPROVED_TEMPLATES", ""
).strip()
WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON = os.environ.get(
    "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON", ""
).strip()
WHATSAPP_CLOUD_APP_SECRET = os.environ.get("WHATSAPP_CLOUD_APP_SECRET", "").strip()
WHATSAPP_CLOUD_VERIFY_TOKEN = os.environ.get("WHATSAPP_CLOUD_VERIFY_TOKEN", "").strip()
WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL = os.environ.get(
    "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL", ""
).strip()
WHATSAPP_CLOUD_TIMEOUT_SECONDS = min(
    60.0,
    max(5.0, _env_float("WHATSAPP_CLOUD_TIMEOUT_SECONDS", 30.0)),
)
WHATSAPP_WEBHOOK_RELAY_PORT = min(
    65535,
    max(1024, _env_int("WHATSAPP_WEBHOOK_RELAY_PORT", 5051)),
)



def get_api_key(provider: str) -> Optional[str]:
    """Получить и валидировать API ключ провайдера."""
    if provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if key and "вставь" not in key and key.startswith("sk-ant-"):
            return key
    elif provider == "openai":
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if key and "вставь" not in key and key.startswith("sk-"):
            return key
    elif provider == "local":
        return "lm-studio"  # локальной модели не требуется ключ
    return None


def has_provider_access(provider: str) -> bool:
    """Проверить доступ к провайдеру."""
    if provider == "local":
        return True  # локальная модель не требует ключа
    return bool(get_api_key(provider))


def validate_startup() -> list[str]:
    """
    Валидировать конфиг при старте.
    Возвращает список ошибок (пустой список = всё ОК).
    """
    errors = []
    
    # Проверить MODE
    if MODE not in VALID_MODES:
        errors.append(f"MODE={MODE!r} не валиден. Используй: offline или cloud")
    
    # Если offline, проверить LOCAL_BASE_URL
    if MODE == "offline":
        if not LOCAL_BASE_URL:
            errors.append("MODE=offline требует LOCAL_BASE_URL в .env")
        if not MODEL_LOCAL:
            errors.append("MODE=offline требует LOCAL_MODEL в .env")
        if LOCAL_TIMEOUT <= 0:
            errors.append("LOCAL_TIMEOUT должен быть больше 0 секунд")
    
    # Если cloud, проверить хотя бы один API ключ
    if MODE == "cloud":
        if not has_provider_access("anthropic") and not has_provider_access("openai"):
            errors.append(
                "MODE=cloud требует ANTHROPIC_API_KEY или OPENAI_API_KEY в .env. "
                "Получи ключ на https://console.anthropic.com или https://platform.openai.com"
            )
    
    return errors
