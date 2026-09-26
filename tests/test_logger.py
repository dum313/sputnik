# -*- coding: utf-8 -*-
"""Журналирование не должно останавливать приложение."""

import io
import logging

import config
import logger


def test_console_fallback_when_log_file_is_read_only(monkeypatch):
    def unavailable(*args, **kwargs):
        raise PermissionError("read only")

    # _setup_logger создаёт _PrivateRotatingFileHandler (наследник
    # RotatingFileHandler с chmod 0600, см. SEC-07), а не сам RotatingFileHandler
    # напрямую — патчить нужно то имя, которое реально вызывается.
    monkeypatch.setattr(logger, "_PrivateRotatingFileHandler", unavailable)
    instance = logger._setup_logger()

    assert isinstance(instance, logging.Logger)
    assert not any(isinstance(h, logging.FileHandler) for h in instance.handlers)
    assert any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in instance.handlers
    )
    instance.info("приложение продолжает работу")


def test_log_file_is_created_with_private_permissions(tmp_path, monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, SEC-07: errors.log читаем группой/всеми по
    умолчанию (umask), хотя несёт ПДн/пути пользователя даже после redaction."""
    import stat

    log_path = tmp_path / "errors.log"
    monkeypatch.setattr(config, "ERRORS_LOG_FILE", str(log_path))
    instance = logger._setup_logger()
    instance.info("проверка прав файла")
    for handler in instance.handlers:
        handler.flush()

    assert log_path.exists()
    assert stat.S_IMODE(log_path.stat().st_mode) == 0o600


def test_rotated_log_file_also_gets_private_permissions(tmp_path, monkeypatch):
    """Ротация открывает файл заново — chmod после __init__ одного раза
    недостаточно, поэтому проверяем именно повёрнутый файл."""
    import stat

    log_path = tmp_path / "errors.log"
    monkeypatch.setattr(config, "ERRORS_LOG_FILE", str(log_path))
    instance = logger._setup_logger()
    file_handler = next(
        h for h in instance.handlers if isinstance(h, logging.FileHandler)
    )
    file_handler.maxBytes = 1
    instance.info("первая строка вызывает ротацию")
    instance.info("вторая строка")
    for handler in instance.handlers:
        handler.flush()

    rotated = tmp_path / "errors.log.1"
    assert rotated.exists()
    assert stat.S_IMODE(rotated.stat().st_mode) == 0o600
    assert stat.S_IMODE(log_path.stat().st_mode) == 0o600


# ---------- редакция секретов (АУДИТ-КОДА-2026-08-21.md, SEC-02) ----------

def _captured_output(instance: logging.Logger, log):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    instance.addHandler(handler)
    try:
        log()
    finally:
        instance.removeHandler(handler)
    return stream.getvalue()


def test_telegram_token_not_written_to_any_handler():
    instance = logger.get_logger()
    out = _captured_output(instance, lambda: instance.warning(
        "Telegram send failed: url: "
        "/bot123456789:AAExampleFAKEtokenNotReal1234567890/sendMessage"
    ))
    assert "123456789:AAExampleFAKEtokenNotReal1234567890" not in out
    assert "«токен вырезан»" in out


def test_labelled_secret_not_double_substituted_into_garbage():
    instance = logger.get_logger()
    out = _captured_output(instance, lambda: instance.info(
        "api_key=sk-FAKEexampleNotReal1234567890ABCDEF"
    ))
    assert "sk-FAKEexampleNotReal1234567890ABCDEF" not in out
    assert "» вырезан»" not in out  # обрывок от повторной замены


def test_ordinary_message_not_mangled():
    instance = logger.get_logger()
    text = "обычное сообщение без секретов, всё как обычно"
    out = _captured_output(instance, lambda: instance.info(text))
    assert text in out


def test_redaction_applies_to_percent_style_args_too():
    instance = logger.get_logger()
    out = _captured_output(instance, lambda: instance.warning(
        "Bitrix24 URL: %s",
        "https://portal.bitrix24.ru/rest/1/abc123secretWebhookKey456/crm.contact.list",
    ))
    assert "abc123secretWebhookKey456" not in out


# ---------- RedactingFormatter: пробелы RedactingFilter (аргумент-исключение, traceback) ----------

_FAKE_TOKEN = "123456789:AAExampleFAKEtokenNotReal1234567890"


def test_редактирование_работает_для_аргумента_исключения():
    """RedactingFilter редактирует args, только если элемент уже str —
    исключение им не является (str(exc) вычисляется во время форматирования,
    уже ПОСЛЕ фильтра). RedactingFormatter ловит это на готовой строке."""
    record = logging.LogRecord(
        name="agents", level=logging.ERROR, pathname=__file__, lineno=1,
        msg="Сбой отправки: %s", args=(RuntimeError(_FAKE_TOKEN),), exc_info=None,
    )
    formatted = logger.RedactingFormatter("%(message)s").format(record)
    assert _FAKE_TOKEN not in formatted
    assert "«токен вырезан»" in formatted


def test_redacting_formatter_вырезает_секрет_из_traceback():
    """exc_info/traceback RedactingFilter не трогает вовсе — он видит record
    до formatException(). RedactingFormatter редактирует результат целиком,
    включая уже отрендеренный traceback."""
    import sys
    try:
        raise RuntimeError(f"боевая ошибка с токеном {_FAKE_TOKEN}")
    except RuntimeError:
        record = logging.LogRecord(
            name="agents", level=logging.ERROR, pathname=__file__, lineno=1,
            msg="Необработанная ошибка", args=(), exc_info=sys.exc_info(),
        )
    formatted = logger.RedactingFormatter("%(message)s").format(record)
    assert _FAKE_TOKEN not in formatted
    assert "«токен вырезан»" in formatted


def test_реальный_file_handler_редактирует_секрет_из_exception_arg(tmp_path, monkeypatch):
    """Сквозная проверка: не изолированный класс, а реально подключенный в
    _setup_logger() file_handler с RedactingFormatter."""
    monkeypatch.setattr(config, "ERRORS_LOG_FILE", str(tmp_path / "errors.log"))
    instance = logger._setup_logger()
    instance.error("Сбой: %s", RuntimeError(_FAKE_TOKEN))
    for handler in instance.handlers:
        handler.flush()
    content = (tmp_path / "errors.log").read_text(encoding="utf-8")
    assert _FAKE_TOKEN not in content
    assert "«токен вырезан»" in content
