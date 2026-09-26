# -*- coding: utf-8 -*-
"""Сеть для поиска: сертификат, прокси и различимые причины отказа.

Предыстория. С 7 августа 2026 все три канала поиска отказывали, но в журнале
лежали неотличимые строки «web_search bing failed: …». Из-за этого три недели
не собирались цены: 55 ЖК из 75 остались без цены, а `/api/health` показывал
поиск зелёным, потому что проверял только наличие пакета ddgs.
"""

import pytest

import config
import system_health
import web_tools


@pytest.fixture(autouse=True)
def _чистый_последний_отказ():
    """`последний_отказ` — модульный словарь, его мутации живут между тестами.

    Без этой уборки вызов web_search в одном тесте оставлял след, и
    test_system_health видел поиск сломанным (overall = degraded вместо ready).
    """
    web_tools.последний_отказ.clear()
    yield
    web_tools.последний_отказ.clear()


# ===== Классификация причин =====

def test_сертификат_отличается_от_отсутствия_сети():
    """Прокси, вскрывающий TLS, и обрыв связи — разные беды и разные советы."""
    серт = web_tools.причина_отказа(
        Exception("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
                  "self-signed certificate in certificate chain"))
    сеть = web_tools.причина_отказа(
        Exception("HTTPSConnectionPool(host='www.bing.com', port=443): "
                  "Max retries exceeded"))

    assert серт == web_tools.СЕРТИФИКАТ
    assert сеть == web_tools.НЕТ_СЕТИ
    assert серт != сеть


def test_socks_прокси_узнаётся_по_ошибке_импорта():
    """Именно этой ошибкой падала локальная модель 504 раза за 7–8 августа."""
    причина = web_tools.причина_отказа(
        ImportError("Using SOCKS proxy, but the 'socksio' package is not installed"))

    assert причина == web_tools.ПРОКСИ


def test_совет_по_сертификату_называет_переменную():
    """Совет должен говорить, что именно вписать, а не «разберись»."""
    совет = web_tools.совет_по_причине(web_tools.СЕРТИФИКАТ)

    assert "EXTRA_CA_BUNDLE" in совет


def test_совет_по_сертификату_не_предлагает_отключить_проверку():
    """Цена с подменённой страницы хуже отсутствия цены (CLAUDE.md, №5)."""
    for причина in (web_tools.СЕРТИФИКАТ, web_tools.ПРОКСИ,
                    web_tools.НЕТ_СЕТИ, web_tools.ПРОЧЕЕ):
        совет = web_tools.совет_по_причине(причина).lower()
        assert "verify=false" not in совет
        assert "отключи проверку" not in совет


# ===== Сессия =====

def test_проверка_сертификата_никогда_не_отключается(monkeypatch):
    """Даже если EXTRA_CA_BUNDLE указывает в никуда — verify остаётся включён."""
    monkeypatch.setattr(config, "EXTRA_CA_BUNDLE", "/нет/такого/файла.pem")

    assert web_tools._проверка_сертификата() is True


def test_свой_корневой_сертификат_используется(monkeypatch, tmp_path):
    """Если файл есть — путь к нему уходит в verify."""
    свой = tmp_path / "корневой.pem"
    свой.write_text("-----BEGIN CERTIFICATE-----", encoding="utf-8")
    monkeypatch.setattr(config, "EXTRA_CA_BUNDLE", str(свой))

    assert web_tools._проверка_сертификата() == str(свой)


def test_сессия_поиска_сохраняет_прокси_окружения(monkeypatch):
    """В отличие от localhost, наружу прокси может быть единственным путём.

    Молча отрезать его — значит сломать поиск там, где он работал.
    """
    monkeypatch.setenv("HTTPS_PROXY", "http://localhost:3128")

    сессия = web_tools.сетевая_сессия()

    assert getattr(сессия, "trust_env", True) is True


# ===== Журнал и совет =====

def test_отказ_поиска_пишет_причину_в_журнал(monkeypatch):
    """Без причины в журнале сбой три недели выглядел как «просто не работает»."""
    записи = []
    monkeypatch.setattr(web_tools.log_module, "log_warning",
                        lambda msg, *a, **k: записи.append(msg % a if a else msg))
    monkeypatch.setattr(web_tools, "браузер_доступен", lambda: False)

    def падает(*_a, **_k):
        raise Exception("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")

    monkeypatch.setattr(web_tools, "_bing_fallback", падает)
    monkeypatch.setattr(web_tools, "_ddg_html_fallback", падает)

    ответ = web_tools.web_search("ЖК Хвоя Красноярск цена")

    assert any(web_tools.СЕРТИФИКАТ in з for з in записи), записи
    assert "EXTRA_CA_BUNDLE" in ответ, "совет должен дойти до модели"


def test_при_сертификате_не_советуют_включить_браузер(monkeypatch):
    """Свой Chromium ляжет на том же сертификате — совет был бы вредным."""
    monkeypatch.setattr(web_tools.log_module, "log_warning", lambda *a, **k: None)
    monkeypatch.setattr(web_tools, "браузер_доступен", lambda: False)

    def падает(*_a, **_k):
        raise Exception("SSL: CERTIFICATE_VERIFY_FAILED")

    monkeypatch.setattr(web_tools, "_bing_fallback", падает)
    monkeypatch.setattr(web_tools, "_ddg_html_fallback", падает)

    ответ = web_tools.web_search("что угодно")

    assert "Включить-браузер" not in ответ


# ===== /api/health =====

def test_health_не_называет_поиск_здоровым_после_отказа(monkeypatch):
    """Установленный пакет — не признак работающего поиска."""
    monkeypatch.setattr(system_health, "_module_ready", lambda name: True)
    monkeypatch.setattr(
        web_tools, "последний_отказ",
        {"канал": "bing", "причина": web_tools.СЕРТИФИКАТ, "сообщение": "…"})

    assert system_health._состояние_поиска() == "setup"
    assert web_tools.СЕРТИФИКАТ in system_health._подробности_поиска()


def test_health_показывает_поиск_здоровым_когда_отказов_не_было(monkeypatch):
    monkeypatch.setattr(system_health, "_module_ready", lambda name: True)
    monkeypatch.setattr(web_tools, "последний_отказ", {})

    assert system_health._состояние_поиска() == "ready"
    assert system_health._подробности_поиска() == "ddgs"


def test_health_отличает_отсутствие_пакета_от_сбоя(monkeypatch):
    monkeypatch.setattr(system_health, "_module_ready", lambda name: False)
    monkeypatch.setattr(web_tools, "последний_отказ", {})

    assert system_health._состояние_поиска() == "missing"


# ===== Чтение страницы =====

def test_чтение_страницы_сообщает_причину(monkeypatch):
    """«Не удалось открыть» без причины не даёт модели ничего сказать хозяину."""
    import socket
    monkeypatch.setattr(web_tools.log_module, "log_warning", lambda *a, **k: None)
    # SEC-04: fetch_page теперь резолвит DNS через web_policy ДО запроса —
    # без этого «публичное» имя example.ru блокируется тестовой сетью
    # (conftest.py запрещает живой DNS), и до мока сессии дело не доходит.
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))
    ])

    class _Падающая:
        def get(self, *_a, **_k):
            raise Exception("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed")

    monkeypatch.setattr(web_tools, "сетевая_сессия", lambda: _Падающая())

    ответ = web_tools.fetch_page("https://example.ru/flats")

    assert web_tools.СЕРТИФИКАТ in ответ
    assert "EXTRA_CA_BUNDLE" in ответ


def test_преобладающая_причина_важнее_единичной_сети():
    """Один сертификат перевешивает два «нет сети»: он и есть корень."""
    итог = web_tools._преобладающая_причина(
        [web_tools.НЕТ_СЕТИ, web_tools.НЕТ_СЕТИ, web_tools.СЕРТИФИКАТ])

    assert итог == web_tools.СЕРТИФИКАТ


def test_единичное_прочее_не_выдаётся_за_диагноз():
    """Одна непонятная ошибка — не повод объявлять общую причину."""
    assert web_tools._преобладающая_причина([web_tools.ПРОЧЕЕ]) == ""
    assert web_tools._преобладающая_причина([]) == ""
