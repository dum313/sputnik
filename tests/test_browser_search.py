# -*- coding: utf-8 -*-
"""Собственный браузер как запасной путь поиска.

Обычный поиск ходит голым HTTP-запросом, и половина поисковиков такие
запросы не обслуживает. Настоящий Chromium проходит там, где запрос
упирается в капчу, — но он медленный, поэтому идёт последним.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import web_tools  # noqa: E402


def _глушим_быстрые(monkeypatch):
    """Все быстрые способы молчат — остаётся только браузер."""
    monkeypatch.setattr(web_tools, "_bing_fallback", lambda *a, **k: [])
    monkeypatch.setattr(web_tools, "_ddg_html_fallback", lambda *a, **k: [])


def test_браузер_подхватывает_когда_остальное_молчит(monkeypatch):
    _глушим_быстрые(monkeypatch)
    monkeypatch.setattr(web_tools, "браузер_доступен", lambda: True)
    monkeypatch.setattr(web_tools, "_браузер_поиск", lambda q, n=5: [
        {"title": "ЖК Портовый", "href": "https://arban.ru/portovy",
         "body": "квартиры от 9 200 000 ₽"},
    ])
    ответ = web_tools.web_search("ЖК Портовый цена")
    assert "Портовый" in ответ and "9 200 000" in ответ


def test_браузер_идёт_последним(monkeypatch):
    """Он в разы медленнее — пока быстрые работают, его трогать не нужно."""
    вызывали = []
    monkeypatch.setattr(web_tools, "_bing_fallback", lambda *a, **k: [
        {"title": "быстро", "href": "https://x.ru", "body": "нашлось"},
    ])
    monkeypatch.setattr(web_tools, "браузер_доступен", lambda: True)
    monkeypatch.setattr(web_tools, "_браузер_поиск",
                        lambda q, n=5: вызывали.append(q) or [])

    # ddgs может быть не установлен — тогда сразу отработает bing
    ответ = web_tools.web_search("что-нибудь")
    assert вызывали == [], "браузер запускать не понадобилось"
    assert ответ.strip()


def test_совет_поставить_браузер_когда_его_нет(monkeypatch):
    _глушим_быстрые(monkeypatch)
    monkeypatch.setattr(web_tools, "браузер_доступен", lambda: False)
    try:
        import ddgs  # noqa: F401
        есть_ddgs = True
    except ImportError:
        есть_ddgs = False
    if есть_ddgs:
        monkeypatch.setattr(web_tools, "_SEARCH_BACKENDS", "несуществующий")

    ответ = web_tools.web_search("запрос без единого рабочего способа")
    if "недоступен" in ответ:
        assert "Включить-браузер.command" in ответ, ответ


def test_поломка_браузера_не_роняет_поиск(monkeypatch):
    """Если Chromium упал — это ещё одна строчка в списке причин, не крах."""
    _глушим_быстрые(monkeypatch)
    monkeypatch.setattr(web_tools, "браузер_доступен", lambda: True)

    def падает(q, n=5):
        raise RuntimeError("Chromium не запустился")

    monkeypatch.setattr(web_tools, "_браузер_поиск", падает)
    ответ = web_tools.web_search("запрос")
    assert isinstance(ответ, str) and ответ.strip()


def test_браузер_доступен_честно_отвечает():
    """Не притворяемся, что браузер есть, если Playwright не установлен."""
    результат = web_tools.браузер_доступен()
    assert isinstance(результат, bool)
    try:
        import playwright  # noqa: F401
        assert результат is True
    except ImportError:
        assert результат is False, "Playwright нет — значит и браузера нет"


def test_автоматический_chromium_закрыт_до_сетевой_изоляции(monkeypatch):
    import pytest
    import web_policy
    monkeypatch.setenv("JARVIS_BROWSER_NETWORK_CONFIRMED", "1")
    with pytest.raises(web_policy.PolicyError, match="сетевой шлюз"):
        web_tools._браузер_поиск("synthetic")
    result = web_tools.browser_page("https://93.184.216.34/")
    assert "временно отключено" in result
    assert "владелец" in result
