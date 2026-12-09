# -*- coding: utf-8 -*-
"""
Pytest fixtures and configuration for agent tests.
"""

import atexit
import importlib
import ipaddress
import json
import os
import shutil
import socket
import tempfile
import sys
from pathlib import Path

import pytest

from scripts.acceptance_safety import install_network_guard

# Autouse fixtures запускаются ПОСЛЕ collection. Сетевой барьер нужен до
# первого импорта тестового модуля, включая module-scoped fixtures.
install_network_guard(allow_loopback=True)
sys.dont_write_bytecode = True

# Всю pytest-сессию держим в одном закрытом временном корне. Этот
# блок выполняется до collection test-модулей: модульные константы
# config.py, db.py, backup.py и остальных хранилищ сразу получат безопасные
# пути и не успеют прочитать или записать рабочие данные.
_PYTEST_SESSION_ROOT = Path(tempfile.mkdtemp(
    prefix=f"jarvis-pytest-{os.getpid()}-",
)).resolve()
try:
    _PYTEST_SESSION_ROOT.chmod(0o700)
except OSError:
    pass
atexit.register(shutil.rmtree, _PYTEST_SESSION_ROOT, ignore_errors=True)


def _session_path(*parts: str) -> str:
    return str(_PYTEST_SESSION_ROOT.joinpath(*parts))


# config.py не должен даже читать реальный .env в unit-тестах.
# python-dotenv штатно понимает этот флаг; тесты, которые проверяют
# иные MODE/ключи, по-прежнему точечно меняют os.environ через monkeypatch.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["EMBEDDED_MODEL"] = "0"
os.environ["JARVIS_TEST_NO_NETWORK"] = "1"
os.environ["MODE"] = "offline"
os.environ["LOCAL_BASE_URL"] = "http://127.0.0.1:9/v1"

# Все долгоживущие хранилища, для которых production-код поддерживает
# env-переопределение. Отдельные пути креденшиалов Google заданы явно,
# чтобы ни один импорт не зависел от порядка вычисления CALENDAR_DIR.
_PERSISTENT_PATHS = {
    "PAMYAT_FILE": ("data", "pamyat.json"),
    "DIALOG_FILE": ("data", "dialog.json"),
    "CHAT_FILE": ("data", "chat_history.json"),
    "OBJ_FILE": ("data", "objekty.json"),
    "AGENT_DATA_DIR": ("data", "agent"),
    "AGENT_DIARY_DIR": ("data", "diary"),
    "AGENT_KNOWLEDGE_DIR": ("data", "knowledge"),
    "AGENT_LOG_DIR": ("logs", "agent"),
    "ERRORS_LOG_FILE": ("logs", "errors.log"),
    "JARVIS_DB_FILE": ("data", "local.nosync", "jarvis.db"),
    "SKILLS_DIR": ("obsidian", "00-Система", "Навыки"),
    "CONTEXT_FILE": ("obsidian", "00-Система", "Контекст.md"),
    "WHISPER_CACHE_DIR": ("cache", "whisper"),
    "DIARY_NOTES_DIR": ("data", "diary", "notes"),
    "PERSONAL_MEMORY_FILE": ("data", "knowledge", "личная-память.md"),
    "BROWSER_PROFILE_DIR": ("data", "browser-profile"),
    "CONVERSATIONS_DIR": ("data", "разговоры"),
    "DIALOG_ARCHIVE_FILE": ("data", "архив-разговоров.jsonl"),
    "BACKUPS_DIR": ("data", "backups"),
    "DAY_DISPATCHER_SETTINGS_FILE": ("data", "day_dispatcher_settings.json"),
    "DAY_DISPATCHER_STATE_FILE": ("data", "day_dispatcher_state.json"),
    "FIRST_TOUCH_STORE_FILE": ("data", "первое-касание.json"),
    "GOOGLE_CALENDAR_DIR": ("data", "google-calendar"),
    "GOOGLE_CALENDAR_CREDENTIALS_FILE": (
        "data", "google-calendar", "client_secret.json",
    ),
    "GOOGLE_CALENDAR_TOKEN_FILE": ("data", "google-calendar", "token.json"),
    "MCP_CONFIG_FILE": ("data", "mcp-servers.json"),
    "PRICES_FILE": ("data", "knowledge", "цены.json"),
    "PRICES_LINKS_FILE": ("data", "knowledge", "ссылки-жк.txt"),
    "EXPORT_DIR": ("data", "экспорт"),
    "PDF_DIR": ("data", "подборки"),
    "SCREENSHOTS_DIR": ("data", "скриншоты"),
    "STYLE_EXAMPLES_DIR": ("data", "мои-сообщения"),
    "CHAT_SUMMARY_FILE": ("data", "сжатая-история.json"),
    "PIPER_VOICES": ("data", "голоса"),
    "CLIENTS_FILE": ("data", "import", "klienty.json"),
    "HF_HOME": ("cache", "huggingface"),
    "HF_HUB_CACHE": ("cache", "huggingface", "hub"),
    "HF_HUB_HOME": ("cache", "huggingface", "hub-home"),
}
for _env_name, _relative_parts in _PERSISTENT_PATHS.items():
    os.environ[_env_name] = _session_path(*_relative_parts)
    Path(os.environ[_env_name]).parent.mkdir(parents=True, exist_ok=True)

# FIRST_TOUCH_AUDIT_FILE важно именно очистить: production fallback
# строит аудит рядом с FIRST_TOUCH_STORE_FILE, уже уведённым в общий
# session-root. Это одновременно не даёт унаследовать реальный путь из shell
# и сохраняет контракт тестов, которые точечно подменяют STORE_FILE.
os.environ.pop("FIRST_TOUCH_AUDIT_FILE", None)

# Даже если pytest запущен из production-shell с экспортированными
# секретами, внешние провайдеры в тестовом процессе отключены.
for _secret_name in (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "BITRIX_WEBHOOK_URL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "EXTRA_CA_BUNDLE",
    "WHATSAPP_CLOUD_ACCESS_TOKEN",
    "WHATSAPP_CLOUD_PHONE_NUMBER_ID",
    "WHATSAPP_CLOUD_BUSINESS_ACCOUNT_ID",
    "WHATSAPP_CLOUD_API_VERSION",
    "WHATSAPP_CLOUD_APPROVED_TEMPLATES",
    "WHATSAPP_CLOUD_TEMPLATE_BODIES_JSON",
    "WHATSAPP_CLOUD_APP_SECRET",
    "WHATSAPP_CLOUD_VERIFY_TOKEN",
    "WHATSAPP_CLOUD_WEBHOOK_PUBLIC_URL",
):
    os.environ[_secret_name] = ""


@pytest.fixture(scope="session")
def isolated_session_root() -> Path:
    """Единый корень всех env-изолированных хранилищ этой pytest-сессии."""
    return _PYTEST_SESSION_ROOT


@pytest.fixture(autouse=True)
def _block_external_network(monkeypatch):
    """Unit-тесты могут поднимать localhost, но не ходят в живой интернет."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo

    def allowed(address) -> bool:
        if not isinstance(address, tuple) or not address:
            return True  # Unix domain socket
        host = str(address[0]).strip("[]").lower()
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def guarded_connect(sock, address):
        if not allowed(address):
            raise RuntimeError(f"Внешняя сеть запрещена в unit-тесте: {address[0]}")
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        if not allowed(address):
            raise RuntimeError(f"Внешняя сеть запрещена в unit-тесте: {address[0]}")
        return original_connect_ex(sock, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host is not None and not allowed((host, 0)):
            raise socket.gaierror(f"Внешний DNS запрещён в unit-тесте: {host}")
        return original_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)

@pytest.fixture(autouse=True)
def _restore_config():
    """
    Тесты, которые делают importlib.reload(config) с изменённым окружением,
    оставляют config в «грязном» состоянии для следующих тестов.
    Восстанавливаем config после каждого теста.
    """
    yield
    import config
    saved = {}
    for var in ("MODE", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        if var in os.environ:
            saved[var] = os.environ.pop(var)
    try:
        importlib.reload(config)
    finally:
        os.environ.update(saved)


@pytest.fixture
def temp_dir():
    """Temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield tmpdir


@pytest.fixture
def memory_file(temp_dir, monkeypatch):
    """Mock memory file in temp directory."""
    memory_path = os.path.join(temp_dir, "pamyat.json")
    monkeypatch.setattr("config.PAMYAT_FILE", memory_path)
    return memory_path


@pytest.fixture
def clean_memory(memory_file):
    """Initialize clean memory file."""
    with open(memory_file, "w") as f:
        json.dump({"entries": []}, f)
    return memory_file


@pytest.fixture
def sample_memory_data():
    """Sample memory with entries from different agents."""
    return {
        "entries": [
            {
                "timestamp": "2026-01-01T10:00:00",
                "author": "Исследователь",
                "text": "Found 3 options in Moscow"
            },
            {
                "timestamp": "2026-01-01T10:05:00",
                "author": "Аналитик",
                "text": "Best option is ЖК Квартира на Пречистенке"
            }
        ]
    }


@pytest.fixture
def mock_env(monkeypatch):
    """Set up mock environment variables."""
    monkeypatch.setenv("MODE", "cloud")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-12345")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-key-67890")
    monkeypatch.setenv("LOCAL_BASE_URL", "http://localhost:1234/v1")


@pytest.fixture
def mock_offline_env(monkeypatch):
    """Set up offline environment."""
    monkeypatch.setenv("MODE", "offline")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _owner_api_clients(monkeypatch):
    """Existing behavior tests act as owner; security tests use raw FlaskClient.

    The real production guard stays enabled. No TESTING bypass or alternate
    password exists: requests use this process's actual in-memory capability.
    """
    from flask import Flask
    original = Flask.test_client

    def owner_client(application, *args, **kwargs):
        client = original(application, *args, **kwargs)
        token = application.config.get("JARVIS_API_TOKEN")
        if token:
            client.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return client

    monkeypatch.setattr(Flask, "test_client", owner_client)
