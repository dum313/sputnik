# -*- coding: utf-8 -*-
"""
Centralized logging module for all agents.
Provides structured logging with file rotation.
"""

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from typing import Optional

import config


# Singleton logger instance
_logger: Optional[logging.Logger] = None


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler открывает файл по umask процесса (обычно 0644) —
    и делает это заново при КАЖДОЙ ротации, так что chmod один раз после
    создания недостаточно. errors.log содержит ПДн/пути пользователя даже
    после redaction (АУДИТ-КОДА-2026-08-21.md, SEC-07), поэтому здесь и
    исходный файл, и каждый повёрнутый (errors.log.1, .2, ...) получают
    0600 сразу после открытия — единственная точка, через которую проходят
    оба случая."""

    def _open(self):
        stream = super()._open()
        try:
            os.chmod(self.baseFilename, 0o600)
        except OSError:
            pass
        return stream


# ===== Редакция секретов до записи в любой handler (файл/консоль) =====
#
# АУДИТ-КОДА-2026-08-21.md, SEC-02: действующий Telegram bot token попал в
# errors.log — `requests.RequestException` для URL вида
# `.../bot<TOKEN>/sendMessage` печатает URL целиком, а `отчёт.py` не
# распознавал именно этот формат (число:строка без "token=" перед ним, не
# JWT). Точечные правки в telegram_bot.py/bitrix.py убирают печать сырого
# исключения там, где URL содержит секрет — это первый, основной слой.
# Этот фильтр — второй, независимый слой на случай будущего кода с той же
# ошибкой: он не должен быть единственной защитой, но обязан ловить то, что
# точечные правки пропустят.
_СЕКРЕТ_ПРАВИЛА = (
    # Явно подписанные значения — первыми, чтобы не резать их вторично одним
    # из более узких правил ниже (иначе "api_key=sk-..." даёт двойную замену
    # с обрывком текста между вырезанными кусками).
    # АУДИТ-КОДА-2026-08-23.md, LOG-02: без \b перед группой — с ним
    # "auth_token=", "client_secret=", "access_token=", "webhook_secret="
    # не резались вовсе (перед "token"/"secret" стоит "_", а это тоже
    # словесный символ, поэтому границы между ними нет). Ложных срабатываний
    # не прибавляет: правило всё равно требует "=" или ":" сразу после
    # ключевого слова, так что случайное слово вроде "token" без знака
    # равенства по-прежнему не режется.
    (re.compile(r"(?i)(api[_-]?key|token|password|secret|секрет)\s*[=:]\s*\S+"),
     r"\1=«вырезано»"),
    # Authorization: Bearer <opaque-токен> — АУДИТ-КОДА-2026-08-23.md, LOG-03:
    # непрозрачный bearer-токен не подходит ни под JWT/sk-/Telegram форму
    # ниже и раньше уходил в лог целиком.
    (re.compile(r"(?i)authorization:\s*bearer\s+\S+"), "Authorization: Bearer «вырезано»"),
    # Telegram bot token в пути URL: /bot123456789:AAExampleTokenValue.../ —
    # без \b перед цифрами: после "bot" оба символа словесные, границы нет.
    (re.compile(r"\d{6,10}:[A-Za-z0-9_-]{30,}"), "«токен вырезан»"),
    # Bitrix24 входящий вебхук: .../rest/<N>/<СЕКРЕТ>/<метод> — секрет не
    # имеет узнаваемой формы сам по себе, поэтому матчим по позиции в URL.
    (re.compile(r"(?i)(rest/\d+/)[A-Za-z0-9]{8,}(/)"), r"\1«вырезано»\2"),
    # OpenAI-подобные ключи
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "«ключ вырезан»"),
    # JWT-подобные токены из трёх частей через точку
    (re.compile(r"\b[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
     "«токен вырезан»"),
)


def _redact_secrets(text: str) -> str:
    for правило, замена in _СЕКРЕТ_ПРАВИЛА:
        text = правило.sub(замена, text)
    return text


# Публичный алиас: АУДИТ-КОДА-2026-08-23.md, OUT-01 — provider_adapter.py
# кладёт str(exc) в outbox.last_error_summary (виден через /api/outbox), и
# ему нужен тот же редактор секретов, что и у логгера, а не собственная
# копия регулярок (как раньше сделал отчёт.py при LOG-02 — тот же паттерн
# дублирования, только для нового потребителя).
redact_secrets = _redact_secrets


class RedactingFilter(logging.Filter):
    r"""Вырезает секреты из сообщения и позиционных args перед форматированием.

    Два известных пробела ЭТОГО фильтра (закрываются RedactingFormatter
    ниже, а не здесь): (1) если args содержит объект-исключение (не str),
    он тут не редактируется — str(exc) вычисляется только во время
    форматирования (record.getMessage(), т.е. msg % args), уже ПОСЛЕ этого
    фильтра; (2) exc_info/traceback фильтр не трогает вовсе — он видит
    record ДО formatException(). Оставлен как первый, ранний слой (успевает
    до любого кода, читающего record.msg напрямую), но не единственный.

    АУДИТ-КОДА-2026-08-23.md, LOG-01 (P0): раньше redact гонялся по record.msg
    ДО подстановки args — а для строки вида "token=%s" правило секретов само
    подходит под `\S+` и съедает "%s". Дальше record.getMessage() падает
    (msg % args без единого "%s" в строке), и стандартный
    logging.Handler.handleError печатает СЫРОЙ секрет в stderr — редактор
    сам создавал утечку на самом обычном шаблоне логирования. Раз есть
    args — плейсхолдеры трогать нельзя; RedactingFormatter ниже всё равно
    редактирует уже подставленную строку, так что покрытие не теряется."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and not record.args:
            record.msg = _redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: _redact_secrets(v) if isinstance(v, str) else v
                               for k, v in record.args.items()}
            else:
                record.args = tuple(
                    _redact_secrets(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


class RedactingFormatter(logging.Formatter):
    """Второй, решающий слой редакции: работает над УЖЕ отформатированной
    строкой — после record.getMessage() (msg % args, включая нестроковые
    args вроде исключений — str(exc) к этому моменту уже вычислен) и после
    formatException() (сам текст traceback). RedactingFilter выше не может
    поймать эти два случая структурно (см. его докстринг) — здесь секрет
    вырезается из финального текста, который реально уйдёт в файл/консоль,
    поэтому это гарантия, а не эвристика по типу значения."""

    def format(self, record: logging.LogRecord) -> str:
        return _redact_secrets(super().format(record))


def reset_logger() -> None:
    """Закрыть файловые handlers; используется при смене test/runtime конфига."""
    global _logger
    instance = _logger or logging.getLogger("agents")
    for handler in list(instance.handlers):
        instance.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass
    _logger = None


def get_logger() -> logging.Logger:
    """Get or create the global logger instance."""
    global _logger
    if _logger is None:
        _logger = _setup_logger()
    return _logger


def _setup_logger() -> logging.Logger:
    """Setup logger with file and console handlers."""
    logger = logging.getLogger("agents")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for existing in list(logger.filters):
        logger.removeFilter(existing)
    logger.addFilter(RedactingFilter())

    # При повторной инициализации (например, в тестах) не дублируем вывод.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass
    
    # File handler with rotation (max 1MB, keep 3 backups)
    log_file = config.ERRORS_LOG_FILE
    file_handler = None
    file_error = None
    try:
        file_handler = _PrivateRotatingFileHandler(
            log_file,
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
    except OSError as e:
        # Журнал не должен останавливать агентов, если папка временно только
        # для чтения (iCloud, тестовый запуск, восстановление из бэкапа).
        file_error = e
    
    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    
    # Format: [TIME] [LEVEL] [MODULE] message
    # RedactingFormatter (не голый logging.Formatter): редактирует секрет из
    # ГОТОВОЙ строки — это ловит аргумент-исключение и traceback, которые
    # RedactingFilter (стоит на logger, см. addFilter выше) структурно не
    # может поймать (см. докстринги обоих классов).
    formatter = RedactingFormatter(
        "%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    if file_handler is not None:
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    if file_error is not None:
        logger.warning(
            "Файл журнала недоступен (%s); продолжаю с выводом в консоль",
            file_error,
        )
    
    return logger


def log_info(msg: str, *args, **kwargs) -> None:
    """Log info level."""
    get_logger().info(msg, *args, **kwargs)


def log_debug(msg: str, *args, **kwargs) -> None:
    """Log debug level."""
    get_logger().debug(msg, *args, **kwargs)


def log_warning(msg: str, *args, **kwargs) -> None:
    """Log warning level."""
    get_logger().warning(msg, *args, **kwargs)


def log_error(msg: str, *args, **kwargs) -> None:
    """Log error level."""
    get_logger().error(msg, *args, **kwargs)


def log_critical(msg: str, *args, **kwargs) -> None:
    """Log critical level."""
    get_logger().critical(msg, *args, **kwargs)
