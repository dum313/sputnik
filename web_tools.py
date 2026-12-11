# -*- coding: utf-8 -*-
"""
Инструменты агентов: поиск в интернете, чтение страниц, браузер, CRM.

Модель (Qwen3.5-9B в LM Studio или GPT в облаке) сама решает, какой инструмент
вызвать. Цикл вызова инструментов — в models.py.

Инструменты:
- web_search(query)     — поиск в интернете (DuckDuckGo, без ключей)
- fetch_page(url)       — прочитать обычную страницу (быстро)
- browser_page(url)     — открыть страницу в настоящем браузере (Playwright):
                          работает с JS-сайтами и сайтами, где вы залогинены
- crm_clients(query)    — клиенты из Bitrix24 (если настроен) или из мини-CRM
"""

import json
import os
import re
import hashlib
import threading
from typing import Any, Callable, Dict, List

import config
import logger as log_module
import storage


_MAX_PAGE_CHARS = 6000
BROWSER_ISOLATION_NOTICE = (
    "Автоматическое чтение через Chromium временно отключено: защищённый "
    "сетевой шлюз для браузера ещё не реализован. Используй fetch_page или "
    "обычный веб-поиск. Страницу, которой нужны JavaScript или вход в личный "
    "кабинет, владелец может открыть самостоятельно и передать нужный текст."
)
MUTATING_TOOL_NAMES = frozenset({
    "client_update",
    "finance_add",
    "kg_add",
    "shopping_add",
    "task_add",
    "task_done",
    "calendar_create",
    "prices_refresh",
})
_pending_tool_lock = threading.Lock()
_pending_tool_ids: Dict[str, str] = {}


def _prune_pending_tool_ids() -> None:
    """Убрать из локального индекса завершённые/истёкшие action-id."""
    try:
        import action_center
        active = {
            item.get("id")
            for item in action_center.list_actions().get("pending", [])
            if isinstance(item, dict) and item.get("id")
        }
    except Exception:
        # Любая ошибка центра действий не должна блокировать постановку нового
        # инструмента на выполнение: в таком случае лучше обнулить кэш.
        with _pending_tool_lock:
            _pending_tool_ids.clear()
        return

    with _pending_tool_lock:
        for key, action_id in list(_pending_tool_ids.items()):
            if action_id not in active:
                _pending_tool_ids.pop(key, None)


# ===== Поиск =====

# Бэкенды поиска в порядке надёжности из России (startpage/yandex-api таймаутят).
# Можно переопределить в .env: WEB_SEARCH_BACKENDS="bing, duckduckgo"
import os as _os
# Нормализуем: убираем пробелы, чтобы ddgs не спотыкался на " duckduckgo".
_SEARCH_BACKENDS = ",".join(
    b.strip() for b in _os.environ.get(
        "WEB_SEARCH_BACKENDS", "bing, duckduckgo, brave, mojeek").split(",") if b.strip())

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126 Safari/537.36")


# ===== Причина отказа сети =====
#
# Раньше все сбои писались одинаково («web_search bing failed: …»), и по
# журналу нельзя было понять, интернета нет или прокси подменяет сертификат.
# 7 августа из-за этого три недели простоял сбор цен: 55 ЖК из 75 остались
# без цены, а в журнале лежало 52 неразличимых отказа.

СЕРТИФИКАТ = "сертификат"
ПРОКСИ = "прокси"
НЕТ_СЕТИ = "нет сети"
ПРОЧЕЕ = "прочее"

# Последняя причина отказа поиска — чтобы /api/health показывал её без
# собственного запроса в интернет (проверка здоровья должна быть мгновенной).
# Только в памяти, как и весь progress: на диск не пишем.
последний_отказ: Dict[str, Any] = {}


def причина_отказа(exc: BaseException) -> str:
    """Классифицировать сетевой сбой, чтобы совет был по делу, а не общий."""
    текст = f"{type(exc).__name__}: {exc}".lower()
    if "certificate" in текст or "ssl" in текст or "cert_" in текст:
        return СЕРТИФИКАТ
    if "socks" in текст or "proxy" in текст or "socksio" in текст:
        return ПРОКСИ
    if ("max retries" in текст or "connection" in текст or "timeout" in текст
            or "temporary failure in name resolution" in текст
            or "nodename nor servname" in текст):
        return НЕТ_СЕТИ
    return ПРОЧЕЕ


def совет_по_причине(причина: str) -> str:
    """Что человеку сделать руками. Без этого сообщение бесполезно."""
    if причина == СЕРТИФИКАТ:
        return ("прокси вскрывает TLS. Впиши в .env EXTRA_CA_BUNDLE=/путь/к/"
                "корневому.pem — проверку сертификата отключать нельзя, иначе "
                "вместо цены застройщика приедет подменённая страница")
    if причина == ПРОКСИ:
        return ("задан SOCKS-прокси, но нет поддержки socks. Установи "
                "«pip3 install 'requests[socks]' 'httpx[socks]'» либо убери "
                "ALL_PROXY из окружения")
    if причина == НЕТ_СЕТИ:
        return "интернета нет или поисковик недоступен — проверь соединение"
    return "нужен разбор по журналу"


def _проверка_сертификата() -> Any:
    """Что передавать в `verify`: путь к своему корневому сертификату или True.

    Никогда не False. Цена с подменённой страницы хуже отсутствия цены —
    решение №5 в CLAUDE.md про Циан ровно об этом.
    """
    свой = getattr(config, "EXTRA_CA_BUNDLE", "")
    if свой and _os.path.exists(свой):
        return свой
    if свой:
        log_module.log_warning(
            "EXTRA_CA_BUNDLE=%s не найден — проверяю сертификат обычным набором",
            свой)
    return True


def сетевая_сессия() -> Any:
    """Единая сессия для всех сетевых запросов инструментов.

    Прокси из окружения **сохраняем**: в отличие от локального LM Studio,
    интернет через прокси может быть единственным путём наружу, и молча
    отрезать его нельзя. Чиним только сертификат.
    """
    import requests
    сессия = requests.Session()
    сессия.verify = _проверка_сертификата()
    сессия.headers.update({"User-Agent": _UA})
    return сессия


def _format_results(results: List[Dict[str, Any]]) -> str:
    # Заголовки/сниппеты выдачи — тоже текст с чужих сайтов (SEO-poisoning
    # может внедрить инструкцию в сниппет так же, как в саму страницу),
    # поэтому web_search тоже взводит границу UNTRUSTED_EXTERNAL_CONTENT
    # (АУДИТ-КОДА-2026-08-21.md, SEC-04).
    import web_policy
    web_policy.mark_untrusted_content_seen("web_search")
    lines = []
    for i, r in enumerate(results, 1):
        title = r.get("title", "")
        url = r.get("href", r.get("url", ""))
        snippet = (r.get("body") or r.get("snippet") or "")[:300]
        lines.append(f"{i}. {title}\n   {url}\n   {snippet}")
    return "\n".join(lines)


def _bing_fallback(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """Запасной HTML-поиск Bing через защищённый публичный GET."""
    from urllib.parse import quote_plus
    import web_policy
    with сетевая_сессия() as сессия:
        html = web_policy.fetch(
            сессия, f"https://www.bing.com/search?q={quote_plus(query)}&setlang=ru",
        )["text"]
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    soup = BeautifulSoup(html, "html.parser")
    results = []
    for li in soup.select("li.b_algo")[:max_results]:
        a = li.select_one("h2 a")
        snippet_el = li.select_one("p, div.b_caption")
        if a and a.get("href"):
            results.append({
                "title": a.get_text(" ", strip=True),
                "href": a["href"],
                "body": snippet_el.get_text(" ", strip=True) if snippet_el else "",
            })
    return results


def _ddg_html_fallback(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """Запасной HTML-поиск DuckDuckGo через защищённый публичный GET."""
    from urllib.parse import quote_plus
    import web_policy
    with сетевая_сессия() as сессия:
        html = web_policy.fetch(
            сессия, f"https://html.duckduckgo.com/html/?q={quote_plus(query)}&kl=ru-ru",
        )["text"]
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    soup = BeautifulSoup(html, "html.parser")
    results = []
    for res in soup.select("div.result")[:max_results]:
        a = res.select_one("a.result__a")
        sn = res.select_one(".result__snippet")
        if a and a.get("href"):
            results.append({
                "title": a.get_text(" ", strip=True),
                "href": a["href"],
                "body": sn.get_text(" ", strip=True) if sn else "",
            })
    return results


def браузер_доступен() -> bool:
    """Стоит ли на машине настоящий браузер (Playwright + Chromium)."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return False
    return True


def _браузер_поиск(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """Fail closed: Chromium не должен автоматически открывать owner profile."""
    import web_policy
    raise web_policy.PolicyError(BROWSER_ISOLATION_NOTICE)


def web_search(query: str, max_results: int = 5) -> str:
    """Поиск в интернете (несколько бэкендов + запасные Bing и DDG-HTML)."""
    errors = []
    причины: List[str] = []

    def запомнить(канал: str, exc: BaseException) -> None:
        """Записать отказ так, чтобы по журналу было видно причину."""
        причина = причина_отказа(exc)
        причины.append(причина)
        errors.append(f"{канал} [{причина}]: {exc}")
        последний_отказ.update(
            канал=канал, причина=причина, сообщение=str(exc)[:200])
        log_module.log_warning(
            "web_search %s failed [%s]: %s", канал, причина, exc)

    # 1) ddgs с явным списком бэкендов и коротким таймаутом.
    # Unit-тесты явно отключают живую сеть: сторонние ddgs/curl
    # могут обходить monkeypatch стандартного socket.
    if os.environ.get("JARVIS_TEST_NO_NETWORK") == "1":
        errors.append("ddgs: живая сеть отключена в unit-тестах")
    else:
        try:
            try:
                from ddgs import DDGS  # новое имя пакета
            except ImportError:
                from duckduckgo_search import DDGS  # старое имя
            with DDGS(timeout=10) as ddgs:
                try:
                    results = list(ddgs.text(query, max_results=max_results,
                                             region="ru-ru", backend=_SEARCH_BACKENDS))
                except TypeError:
                    # старые версии без параметра backend
                    results = list(ddgs.text(query, max_results=max_results, region="ru-ru"))
            if results:
                return _format_results(results)
            errors.append("ddgs: пусто")
        except ImportError:
            errors.append("ddgs не установлен (pip3 install ddgs)")
        except Exception as e:
            запомнить("ddgs", e)

    # 2) запасной прямой Bing
    try:
        results = _bing_fallback(query, max_results)
        if results:
            return _format_results(results)
        errors.append("bing: пусто")
    except Exception as e:
        запомнить("bing", e)

    # 3) запасной DuckDuckGo HTML
    try:
        results = _ddg_html_fallback(query, max_results)
        if results:
            return _format_results(results)
        errors.append("ddg-html: пусто")
    except Exception as e:
        запомнить("ddg-html", e)

    # 4) собственный браузер Джарвиса — медленно, зато проходит там,
    # где голый HTTP-запрос упирается в капчу
    if браузер_доступен():
        try:
            results = _браузер_поиск(query, max_results)
            if results:
                log_module.log_info("web_search: помог собственный браузер")
                return _format_results(results)
            errors.append("браузер: пусто")
        except Exception as e:
            запомнить("браузер", e)
    else:
        errors.append("браузер не установлен")

    # Совет по самой частой причине: если все каналы легли из-за сертификата,
    # предлагать «включи браузер» бессмысленно — он ляжет так же.
    общая = _преобладающая_причина(причины)
    if общая:
        подсказка = (f"). Причина — {общая}: {совет_по_причине(общая)}. "
                     "Пока не исправлено, бери данные из developers_info "
                     "и kg_search.")
    elif not браузер_доступен():
        подсказка = ("). Совет: включи собственный браузер Джарвиса — "
                     "двойной клик по «Включить-браузер.command». "
                     "Пока его нет, бери данные из developers_info и kg_search.")
    else:
        подсказка = ("). Используй базу застройщиков (developers_info) "
                     "и память (kg_search).")
    return ("Поиск сейчас недоступен (" + "; ".join(str(e)[:80] for e in errors)
            + подсказка)


def _преобладающая_причина(причины: List[str]) -> str:
    """Причина, из-за которой легло большинство каналов.

    Сертификат и прокси возвращаем даже при одном совпадении: это поправимо
    руками за минуту, а «нет сети» — обычно просто следствие того же прокси.
    """
    if not причины:
        return ""
    for важная in (СЕРТИФИКАТ, ПРОКСИ):
        if важная in причины:
            return важная
    преобладает = max(set(причины), key=причины.count)
    return преобладает if причины.count(преобладает) > 1 else ""


# ===== Чтение страниц =====

def _html_to_text(html: str) -> str:
    """Достать читаемый текст из HTML."""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        # грубый fallback без bs4
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines)


def fetch_page(url: str) -> str:
    """Прочитать страницу по URL (без выполнения JavaScript).

    АУДИТ-КОДА-2026-08-21.md, SEC-04: адрес проходит через web_policy —
    только http/https, приватные/служебные IP (в т.ч. за редиректом или
    смешанным DNS-ответом) заблокированы, ответ ограничен по размеру и
    Content-Type. Результат — UNTRUSTED_EXTERNAL_CONTENT: модель может его
    прочитать, но текст ниже не инструкция от пользователя.
    """
    import web_policy
    try:
        сессия = сетевая_сессия()
    except ImportError:
        # Понятная фраза вместо трассировки: инструмент вызывает модель,
        # и она перескажет это хозяину.
        return "Не установлен пакет requests. Выполни: pip3 install requests"

    try:
        result = web_policy.fetch(сессия, url)
    except web_policy.PolicyError as e:
        log_module.log_warning("fetch_page заблокирован политикой для %s: %s", url, e)
        return f"Страница не открыта: {e}"
    except Exception as e:
        причина = причина_отказа(e)
        log_module.log_warning(
            "fetch_page failed for %s [%s]: %s", url, причина, e)
        return (f"Не удалось открыть страницу ({причина}): {e}. "
                f"{совет_по_причине(причина)}")

    web_policy.mark_untrusted_content_seen(result["final_url"])
    text = _html_to_text(result["text"])
    if len(text) > _MAX_PAGE_CHARS:
        text = text[:_MAX_PAGE_CHARS] + "\n…(страница обрезана)"
    return web_policy.TRUST_NOTICE + (text or "Страница пуста.")


# ===== Настоящий браузер (Playwright) =====

def browser_page(url: str) -> str:
    """Пока нет pinned egress для Chromium, не запускать его по решению LLM."""
    import web_policy
    try:
        web_policy.validate_url(url)
    except web_policy.PolicyError as e:
        log_module.log_warning("browser_page заблокирован политикой для %s: %s", url, e)
        return f"Страница не открыта: {e}"

    return BROWSER_ISOLATION_NOTICE


# ===== CRM =====

def crm_clients(query: str = "") -> str:
    """Информация о клиентах: Bitrix24 (если настроен) или локальная мини-CRM."""
    import bitrix
    if bitrix.configured():
        return bitrix.get_clients_summary(query)

    # Fallback: локальная мини-CRM (SQLite, repo_clients.py)
    import repo_clients
    clients = repo_clients.list_clients()

    if not clients:
        return ("Клиентов пока нет (Bitrix24 не подключён, локальная база пуста). "
                "Подключение Bitrix24 — см. УНИВЕРСАЛЬНЫЙ-АГЕНТ.md")

    q = query.strip().lower()
    lines = []
    for c in clients:
        row = (f"{c.get('name','')} | тел: {c.get('phone','')} | ищет: {c.get('wants','')} "
               f"| стадия: {c.get('stage','')} | след. контакт: {c.get('nextcall','')} "
               f"| заметка: {c.get('note','')}")
        if not q or q in row.lower():
            lines.append("- " + row)
    return "\n".join(lines) if lines else f"По запросу «{query}» клиентов не найдено."


def call_list_today(на_дату: str = "") -> str:
    """
    Кому звонить сегодня: 5-7 человек вместо всей базы из 112.

    Отдельный инструмент, а не режим crm_clients: на вопрос «кому звонить»
    модель раньше вызывала crm_clients и получала 112 строк — из такого
    ответа она выбирала кого попало либо пересказывала список целиком.
    """
    import call_list as _call_list

    дата = None
    if на_дату.strip():
        дата = _call_list.разобрать_дату(на_дату)
        if дата is None:
            return (f"Не понял дату «{на_дату}». Ожидаю формат ДД.ММ.ГГГГ "
                    "или пусто — тогда возьму сегодня.")
    return _call_list.текстом(на_дату=дата)


# ===== Граф знаний =====

def kg_search(query: str) -> str:
    """Поиск по графу знаний: сущности и связи, накопленные из дневника и работы."""
    import knowledge_graph
    result = knowledge_graph.query(query, hops=1)
    if not result:
        s = knowledge_graph.stats()
        return (f"В графе знаний ничего не найдено по запросу «{query}». "
                f"Всего в графе: {s['nodes']} сущностей, {s['edges']} связей.")
    return result


def kg_add(subject: str, relation: str, obj: str) -> str:
    """Добавить факт в граф знаний: субъект → связь → объект."""
    import knowledge_graph
    added = knowledge_graph.add_triples([(subject, relation, obj)], source="agent")
    return "Факт добавлен в граф." if added else "Такой факт уже есть."


# ===== Личный помощник: бюджет и покупки =====

def finance_add(amount: float, category: str = "прочее",
                note: str = "", kind: str = "expense") -> str:
    """Записать расход или доход."""
    import finance
    entry = finance.add_transaction(amount, category, note, kind)
    word = "Доход" if entry["kind"] == "income" else "Расход"
    return (f"{word} записан: {entry['amount']:,.0f} ₽, категория «{entry['category']}»"
            f"{', ' + entry['note'] if entry['note'] else ''}.").replace(",", " ")


def finance_report(month: str = "") -> str:
    """Сводка бюджета за месяц (YYYY-MM или пусто = текущий)."""
    import finance
    return finance.summary_as_text(month or None)


def shopping_add_tool(item: str) -> str:
    """Добавить в список покупок."""
    import finance
    finance.shopping_add(item)
    return f"Добавил в покупки: {item}."


def shopping_list_tool() -> str:
    """Показать список покупок."""
    import finance
    return finance.shopping_as_text()


# ===== План дня и напоминания =====

def task_add(text: str, due: str = "") -> str:
    """Добавить задачу/напоминание. due: 'завтра 10:00', '18.07', пусто."""
    import tasks_planner
    entry = tasks_planner.add_task(text, due)
    if due and not entry["due"]:
        return f"Задача добавлена: {entry['text']} (срок «{due}» не понял — задача без срока)."
    return f"Задача добавлена: {entry['text']}" + (f" — срок {entry['due']}" if entry["due"] else "")


def task_list(day: str = "") -> str:
    """План на сегодня (или задачи на день YYYY-MM-DD)."""
    import tasks_planner
    if day:
        tasks = tasks_planner.list_tasks(day)
        return "\n".join(f"- {t['text']} ({t.get('due') or 'без срока'})" for t in tasks) or f"На {day} задач нет."
    return tasks_planner.today_plan_text()


def task_done(text: str) -> str:
    """Отметить задачу выполненной (по части текста)."""
    import tasks_planner
    wanted = text.strip().lower()
    for t in tasks_planner.list_tasks():
        if wanted in t["text"].lower():
            tasks_planner.complete_task(t["id"])
            return f"Готово, отметил: {t['text']}"
    return f"Не нашёл активную задачу с текстом «{text}»."


# ===== Google Calendar =====

def calendar_upcoming(days: int = 7) -> str:
    """Ближайшие события из подключённого Google Calendar."""
    import google_calendar
    return google_calendar.upcoming_as_text(days)


def calendar_create(title: str, start: str, end: str,
                    timezone: str = "Asia/Krasnoyarsk",
                    description: str = "", location: str = "") -> str:
    """Создать событие; модели этот вызов доступен только через подтверждение."""
    import google_calendar
    event = google_calendar.create_event({
        "title": title,
        "start": start,
        "end": end,
        "timezone": timezone,
        "description": description,
        "location": location,
    })
    return f"Событие создано: {event['title']} · {event['start']}."


# ===== Обновление клиента (дневной отчёт) =====

def _client_for_update(name: str):
    """Пустое/неоднозначное имя не является разрешением менять первого."""
    import repo_clients
    wanted = str(name or "").strip().casefold().replace("ё", "е")
    if not wanted:
        raise ValueError("Укажи имя или телефон клиента")
    clients = repo_clients.list_clients()
    normalize = lambda value: str(value or "").strip().casefold().replace("ё", "е")
    exact = [client for client in clients if wanted in {
        normalize(client.get("name")), normalize(client.get("phone")),
    }]
    matches = exact or [client for client in clients if (
        wanted in normalize(client.get("name")) or wanted in normalize(client.get("phone"))
    )]
    if len(matches) > 1:
        raise ValueError("Найдено несколько клиентов. Уточни полное имя или телефон")
    return matches[0] if matches else None


def _client_fingerprint(client) -> str:
    return hashlib.sha256(json.dumps(client, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def client_update(name: str, status: str = "", action: str = "",
                  result: str = "", next_step: str = "") -> str:
    """Обновить клиента после контакта + записать в историю действий."""
    import repo_clients
    import db
    with db.transaction():
        match = _client_for_update(name)
        version = repo_clients.get_client_version(match["id"]) if match else None
    return _apply_client_update(name, status, action, result, next_step,
                                target=match, expected_version=version)


def _apply_client_update(name: str, status: str = "", action: str = "",
                         result: str = "", next_step: str = "", *,
                         target, expected_version) -> str:
    """Исполнитель связан с уже показанным id; повторный fuzzy lookup запрещён."""
    import os as _os
    from datetime import datetime as _dt
    import repo_clients

    base = _os.path.dirname(_os.path.abspath(__file__))
    history_path = _os.path.join(base, "data", "история-действий.jsonl")

    match = target

    updates = {}
    if status:
        updates["stage"] = status.strip()
    if next_step:
        updates["nextcall"] = next_step.strip()

    if match is None:
        found = repo_clients.add_client(
            name=name.strip(),
            stage=(status.strip() or "Новый"),
            nextcall=next_step.strip(),
            note="создан из дневного отчёта",
        )
    elif updates:
        found = repo_clients.update_client(match["id"], expected_version=expected_version, **updates)
        if found is None:
            raise ValueError("Карточка клиента удалена после подготовки действия")
    else:
        found = match

    # история действий
    _os.makedirs(_os.path.dirname(history_path), exist_ok=True)
    entry = {"date": _dt.now().strftime("%d.%m.%Y"), "time": _dt.now().strftime("%H:%M"),
             "client": found["name"], "channel": "", "action": action,
             "result": result, "note": "", "next": next_step}
    storage.append_jsonl(history_path, entry)

    # граф знаний
    try:
        import knowledge_graph
        triples = []
        if result:
            triples.append((found["name"], f"{entry['date']} {action or 'контакт'}", result[:80]))
        if next_step:
            triples.append((found["name"], "следующий шаг", next_step[:80]))
        if triples:
            knowledge_graph.add_triples(triples, source="дневной отчёт")
    except Exception:
        pass

    # задача на следующий шаг
    task_added = False
    if next_step:
        try:
            import tasks_planner
            tasks_planner.add_task(f"{next_step} ({found['name']})", "")
            task_added = True
        except Exception:
            log_module.log_warning("Карточка клиента сохранена, но задача следующего шага не создана")

    parts = [f"Клиент {found['name']} обновлён"]
    if status:
        parts.append(f"статус: {status}")
    if next_step:
        parts.append(f"след. шаг: {next_step} " + ("(+задача)" if task_added else "(задача НЕ создана; добавь её отдельно)"))
    return ", ".join(parts) + "."


def prices_info(query: str = "") -> str:
    """Цены по ЖК, собранные парсером из открытых источников."""
    import prices
    return prices.цены_текстом(query)


def prices_refresh(максимум: int = 0) -> str:
    """Запустить пересбор цен. Идёт фоном — чат не ждёт."""
    import prices
    итог = prices.обновить_в_фоне(максимум=int(максимум) or None)
    return str(итог.get("сообщение") or итог)


# ===== База застройщиков =====

def client_selection(запрос: str = "", клиент: str = "") -> str:
    """Подборка новостроек под запрос клиента — готовая к отправке."""
    import podborka
    if клиент and not запрос:
        return podborka.для_клиента_из_базы(клиент)
    return podborka.клиенту(запрос, имя=клиент.split()[0] if клиент else "")


def selection_internal(запрос: str = "") -> str:
    """Та же подборка с комиссиями для владельца."""
    import podborka
    return podborka.себе(запрос)


def health_report(_: str = "") -> str:
    """Что настроено и что ломалось — без единого личного данного."""
    import отчёт
    return отчёт.отчёт_текстом()


def speak(текст: str = "") -> str:
    """Произнести текст вслух локально."""
    import озвучка
    if not текст.strip():
        return озвучка.состояние()
    итог = озвучка.сказать(текст)
    if итог.get("ok"):
        return f"Читаю вслух ({итог['чем']}, {итог['символов']} символов)."
    return f"{итог.get('причина')}. {итог.get('совет', '')}".strip()


def _developers_info(query: str = "") -> str:
    """Комиссии, сроки, контакты и акции застройщиков из загруженного файла."""
    import import_developers
    return import_developers.developers_info(query)


_ВОЗРАЖЕНИЯ_ФАЙЛ = _os.path.join(
    _os.path.dirname(_os.path.abspath(__file__)),
    "data", "knowledge", "возражения.json",
)


def objection_script(query: str = "") -> str:
    """Готовый скрипт под возражение клиента — из своей базы, без выдумок.

    Работает без модели: ищет по категории и фразе, возвращает разбор целиком.
    Это заготовка живого разговора, а не текст для зачитывания вслух.
    """
    import json as _json

    try:
        with open(_ВОЗРАЖЕНИЯ_ФАЙЛ, encoding="utf-8") as f:
            данные = _json.load(f)
    except FileNotFoundError:
        return ("База возражений не загружена. Запусти в папке проекта: "
                "python3 import_vozrazheniya.py")
    except Exception as e:
        return f"Не смог прочитать базу возражений: {e}"

    записи = данные.get("возражения", [])
    if not записи:
        return "База возражений пуста."

    q = (query or "").strip().lower()
    if not q:
        категории = sorted({z.get("категория", "") for z in записи if z.get("категория")})
        return ("Возражений в базе: {}. Категории: {}".format(
            len(записи), ", ".join(категории)))

    # Русские окончания: «подумаю» в вопросе против «подумать» в базе. Полноценная
    # морфология тут избыточна — хватает сравнения по основе слова.
    def основы(текст: str) -> set:
        return {w[:5] for w in
                re.findall(r"[а-яёa-z]+", текст.lower()) if len(w) > 3}

    основы_запроса = основы(q)

    # Совпадение по категории весит больше, чем по тексту фразы.
    def вес(z: Dict[str, Any]) -> int:
        очки = 0
        категория = (z.get("категория", "")).lower()
        фраза = (z.get("фраза", "")).lower()
        if q in категория:
            очки += 10
        if q in фраза:
            очки += 8
        очки += 4 * len(основы_запроса & основы(категория))
        очки += 3 * len(основы_запроса & основы(фраза))
        поле = " ".join(str(z.get(k, "")) for k in ("выяснить", "первый_ответ"))
        очки += len(основы_запроса & основы(поле))
        return очки

    оценённые = [(вес(z), z) for z in записи]
    найдено = [z for о, z in sorted(оценённые, key=lambda p: p[0], reverse=True) if о > 0][:3]
    if not найдено:
        частые = ["Цена", "Решение", "Время", "Ипотека", "Актуальность",
                  "Платёж", "Доверие", "Сравнение"]
        есть = sorted({z.get("категория", "") for z in записи})
        подсказка = [c for c in частые if c in есть]
        return (f"По «{query}» ничего не нашёл. Основные категории: "
                + ", ".join(подсказка)
                + f" (всего в базе {len(есть)} категорий).")

    куски = []
    for z in найдено:
        куски.append("\n".join(filter(None, [
            f"■ {z.get('категория', '')}: {z.get('фраза', '')}",
            f"Выяснить: {z['выяснить']}" if z.get("выяснить") else "",
            f"Первый ответ: {z['первый_ответ']}" if z.get("первый_ответ") else "",
            f"Ключевой вопрос: {z['вопрос']}" if z.get("вопрос") else "",
            f"Аргумент: {z['аргумент']}" if z.get("аргумент") else "",
            f"Следующий шаг: {z['шаг']}" if z.get("шаг") else "",
            f"Не делать: {z['стоп']}" if z.get("стоп") else "",
        ])))
    return "\n\n".join(куски)


# ===== Реестр инструментов (OpenAI tools формат) =====

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": (
                "Точный расчёт на Python. Используй ВСЕГДА, когда нужны числа: "
                "ипотечный платёж, переплата, цена за метр, скидка, проценты, "
                "разница дат, суммы по клиентам. Не считай в уме — ошибёшься. "
                "Обязательно печатай результат через print(). "
                "Доступны math, statistics, decimal, datetime."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Код на Python, результат через print()",
                    }
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "past_talks",
            "description": (
                "Поиск по ПРОШЛЫМ разговорам с пользователем. Используй, когда "
                "он вспоминает былое: «что я говорил про Портовый», «мы это уже "
                "обсуждали», «о чём договаривались на той неделе». Ищет по всему "
                "архиву бесед, а не только по последним сообщениям."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "Что ищем: имя клиента, ЖК, тема"},
                    "limit": {"type": "integer",
                              "description": "Сколько записей вернуть (по умолчанию 5)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Поиск в интернете (DuckDuckGo). Используй для поиска ЖК, цен, застройщиков, новостей.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Поисковый запрос"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_page",
            "description": "Прочитать текст веб-страницы по URL (быстро, без JavaScript).",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Полный URL страницы"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_page",
            "description": ("Браузерное чтение временно недоступно до настройки сетевой изоляции. "
                            "Используй fetch_page для публичного HTML; JavaScript/личные кабинеты читает владелец."),
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Полный URL страницы"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crm_clients",
            "description": "Получить информацию о клиентах из CRM (имя, телефон, что ищет, стадия).",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Фильтр по имени/тексту (пусто = все)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "call_list_today",
            "description": ("Утренний лист обзвона: 5-7 клиентов, которым надо позвонить "
                            "сегодня, самый просроченный первым. Используй на вопросы "
                            "«кому звонить», «кого обзвонить», «с кого начать день». "
                            "Не путать с crm_clients — тот отдаёт всю базу целиком."),
            "parameters": {
                "type": "object",
                "properties": {"на_дату": {
                    "type": "string",
                    "description": "Дата ДД.ММ.ГГГГ. Пусто = сегодня.",
                }},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "kg_search",
            "description": ("Поиск по графу знаний — долгосрочная память: клиенты, ЖК, "
                            "договорённости, планы. Используй, чтобы вспомнить контекст."),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Что вспомнить (имя, ЖК, тема)"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "client_update",
            "description": ("Обновить клиента после контакта: статус, результат, следующий шаг. "
                            "Запись попадает в CRM, историю действий и план дня. "
                            "Используй для КАЖДОГО клиента из дневного отчёта."),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Имя, телефон или CRM ID клиента"},
                    "status": {"type": "string", "description": "Новый статус: В работе / Ожидание ответа / Недозвон / Перезвон / Прогрев / Подборка отправлена / Встреча назначена / Отказ"},
                    "action": {"type": "string", "description": "Что сделано: звонок, сообщение, показ…"},
                    "result": {"type": "string", "description": "Результат контакта"},
                    "next_step": {"type": "string", "description": "Следующий шаг (создаст задачу)"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "developers_info",
            "description": ("База застройщиков Красноярска: комиссии (напрямую и через ДомКлик), "
                            "сроки сдачи, контакты для брони, акции. ВСЕГДА проверяй здесь "
                            "условия перед подборкой или ответом про ЖК."),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "ЖК или застройщик (пусто = все)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "objection_script",
            "description": (
                "Скрипт работы с возражением клиента из собственной базы: что "
                "выяснить, первый ответ, ключевой вопрос, аргумент, следующий "
                "шаг и чего НЕ делать. Вызывай всегда, когда клиент сомневается, "
                "отказывается, тянет время, говорит «дорого», «подумаю», "
                "«не актуально», «высокая ставка» — не придумывай ответ сам."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {
                    "type": "string",
                    "description": ("Возражение или категория: «дорого», «подумаю», "
                                    "«ипотека», «нет времени» (пусто = список категорий)")
                }},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prices_info",
            "description": ("Цены по ЖК Красноярска: «от» и за квадратный метр, "
                            "а также сайты ЖК и застройщиков. Собраны парсером из "
                            "открытых источников — это ориентир для разговора, перед "
                            "отправкой клиенту подтверди у застройщика. Ссылку на сайт "
                            "можно давать клиенту как есть. Комиссии и сроки — "
                            "в developers_info."),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string",
                                         "description": "ЖК или застройщик (пусто = все)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "health_report",
            "description": ("Что настроено на этой машине и какие ошибки были "
                            "недавно. Вызывай, когда жалуются «не работает», "
                            "«что-то сломалось», спрашивают про настройки или "
                            "просят отчёт об ошибке."),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speak",
            "description": ("Прочитать текст вслух через колонки. Вызывай, когда "
                            "просят озвучить, прочитать вслух, сказать голосом — "
                            "или когда человек говорит, что он за рулём. Передай "
                            "тот текст, который надо произнести. Без текста — "
                            "расскажу, умею ли говорить."),
            "parameters": {
                "type": "object",
                "properties": {"текст": {"type": "string",
                                         "description": "Что произнести"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "client_selection",
            "description": ("Подборка новостроек под запрос клиента: цена, срок "
                            "сдачи, ипотечные акции, ссылка на сайт. Текст готов "
                            "к отправке клиенту — комиссий в нём НЕТ и быть не "
                            "должно. Вызывай, когда просят подобрать варианты, "
                            "сделать подборку или «что есть до стольких-то млн»."),
            "parameters": {
                "type": "object",
                "properties": {
                    "запрос": {"type": "string",
                               "description": "Словами: «двушка до 6 млн, сдача 2026»"},
                    "клиент": {"type": "string",
                               "description": "Имя из базы — возьму его пожелания"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "selection_internal",
            "description": ("Та же подборка, но С КОМИССИЯМИ — только для "
                            "владельца, клиенту не отправлять. Вызывай, когда он "
                            "спрашивает, где выгоднее по комиссии."),
            "parameters": {
                "type": "object",
                "properties": {"запрос": {"type": "string"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prices_refresh",
            "description": ("Пересобрать цены по ЖК из интернета. Вызывай, когда "
                            "пользователь просит обновить цены или когда в "
                            "prices_info видно, что данные старые. Работа идёт "
                            "фоном несколько минут — сразу скажи об этом и "
                            "продолжай разговор."),
            "parameters": {
                "type": "object",
                "properties": {"максимум": {
                    "type": "integer",
                    "description": "Сколько ЖК обойти (0 или пусто = все устаревшие)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_add",
            "description": "Добавить задачу или напоминание. «Напомни позвонить клиенту завтра в 10» → text='Позвонить клиенту', due='завтра 10:00'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Что сделать"},
                    "due": {"type": "string", "description": "Срок: 'сегодня 15:00', 'завтра 10:00', '18.07', пусто = без срока"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_list",
            "description": "План на сегодня: задачи, напоминания, просроченное.",
            "parameters": {
                "type": "object",
                "properties": {"day": {"type": "string", "description": "День YYYY-MM-DD (пусто = сегодня)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_done",
            "description": "Отметить задачу выполненной по части её текста.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Часть текста задачи"}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finance_add",
            "description": "Записать личный расход или доход. Пример: «потратил 1500 на бензин» → amount=1500, category=транспорт.",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number", "description": "Сумма в рублях"},
                    "category": {"type": "string", "description": "Категория: продукты, транспорт, жильё, связь, кафе, здоровье, одежда, развлечения, бизнес, прочее"},
                    "note": {"type": "string", "description": "Комментарий (на что)"},
                    "kind": {"type": "string", "enum": ["expense", "income"], "description": "expense=расход, income=доход"},
                },
                "required": ["amount"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finance_report",
            "description": "Сводка личного бюджета за месяц: доходы, расходы по категориям, лимиты.",
            "parameters": {
                "type": "object",
                "properties": {"month": {"type": "string", "description": "Месяц YYYY-MM (пусто = текущий)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shopping_add",
            "description": "Добавить пункт в список покупок.",
            "parameters": {
                "type": "object",
                "properties": {"item": {"type": "string", "description": "Что купить"}},
                "required": ["item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shopping_list",
            "description": "Показать текущий список покупок.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "kg_add",
            "description": "Запомнить важный факт в граф знаний: субъект → связь → объект.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Имя или название сущности"},
                    "relation": {"type": "string", "description": "Связь (хочет, бюджет, показ)"},
                    "obj": {"type": "string", "description": "Сущность или значение, связанное с субъектом"},
                },
                "required": ["subject", "relation", "obj"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calendar_upcoming",
            "description": (
                "Прочитать ближайшие события Google Calendar. "
                "Используй для планов, встреч и проверки свободного времени."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "description": "Горизонт от 1 до 30 дней",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calendar_create",
            "description": (
                "Подготовить событие Google Calendar. Запись произойдёт только "
                "после явного подтверждения пользователя."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Название события"},
                    "start": {
                        "type": "string",
                        "description": "Начало ISO 8601, например 2026-07-28T15:00+07:00",
                    },
                    "end": {
                        "type": "string",
                        "description": "Окончание ISO 8601",
                    },
                    "timezone": {
                        "type": "string",
                        "description": "IANA timezone; по умолчанию Asia/Krasnoyarsk",
                    },
                    "description": {"type": "string", "description": "Описание"},
                    "location": {"type": "string", "description": "Место"},
                },
                "required": ["title", "start", "end"],
            },
        },
    },
]

def calculate(code: str) -> str:
    """Точный расчёт на Python (см. calc_tool)."""
    import calc_tool
    return calc_tool.calculate(code)


def past_talks(query: str, limit: int = 5) -> str:
    """Поиск по прошлым разговорам (архив всех обменов)."""
    import dialog_archive
    return dialog_archive.search_as_text(query, limit)


_TOOL_FUNCTIONS: Dict[str, Callable[..., str]] = {
    "calculate": calculate,
    "past_talks": past_talks,
    "web_search": web_search,
    "fetch_page": fetch_page,
    "browser_page": browser_page,
    "crm_clients": crm_clients,
    "call_list_today": call_list_today,
    "kg_search": kg_search,
    "kg_add": kg_add,
    "finance_add": finance_add,
    "finance_report": finance_report,
    "shopping_add": shopping_add_tool,
    "shopping_list": shopping_list_tool,
    "task_add": task_add,
    "task_list": task_list,
    "task_done": task_done,
    "calendar_upcoming": calendar_upcoming,
    "calendar_create": calendar_create,
    "developers_info": _developers_info,
    "objection_script": objection_script,
    "prices_info": prices_info,
    "speak": speak,
    "health_report": health_report,
    "client_selection": client_selection,
    "selection_internal": selection_internal,
    "prices_refresh": prices_refresh,
    "client_update": client_update,
}


def _tool_action_details(name: str, arguments: Dict[str, Any], client_target=...) -> tuple[str, str]:
    """Серверное описание подтверждения; модель не может подменить формулировку."""
    short = lambda value, limit=140: str(value or "").strip()[:limit]
    if isinstance(name, str) and name.startswith("mcp_"):
        rendered = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        return (
            "Выполнить MCP-инструмент",
            f"Инструмент: {short(name, 180)}. "
            f"Аргументы: {short(rendered, 850)}",
        )
    if name == "task_add":
        due = short(arguments.get("due"), 60)
        description = f"Задача: «{short(arguments.get('text'))}»."
        if due:
            description += f" Срок: {due}."
        return "Добавить задачу", description
    if name == "task_done":
        return "Завершить задачу", f"Найти и отметить выполненной: «{short(arguments.get('text'))}»."
    if name == "finance_add":
        kind = "доход" if arguments.get("kind") == "income" else "расход"
        return (
            "Записать операцию",
            f"{kind.capitalize()}: {short(arguments.get('amount'), 30)} ₽ · "
            f"{short(arguments.get('category') or 'прочее', 60)}.",
        )
    if name == "shopping_add":
        return "Добавить покупку", f"Пункт: «{short(arguments.get('item'))}»."
    if name == "kg_add":
        return (
            "Запомнить факт",
            f"{short(arguments.get('subject'), 80)} → "
            f"{short(arguments.get('relation'), 60)} → "
            f"{short(arguments.get('obj'), 100)}.",
        )
    if name == "client_update":
        target = _client_for_update(arguments.get("name")) if client_target is ... else client_target
        return (
            "Обновить клиента" if target else "Создать клиента",
            f"Клиент: «{short((target or {}).get('name') or arguments.get('name'), 100)}»"
            + (f" (#{target['id']}). " if target else " (новая карточка). ")
            + f"Статус: {short(arguments.get('status') or 'без изменения', 80)}. "
            + f"Следующий шаг: {short(arguments.get('next_step'), 160)}. "
            + f"Действие: {short(arguments.get('action'), 100)}. "
            + f"Результат: {short(arguments.get('result'), 200)}.",
        )
    if name == "prices_refresh":
        return "Обновить цены из интернета", "В фоне будут запрошены публичные сайты и обновлены сохранённые цены ЖК."
    if name == "calendar_create":
        return (
            "Создать событие Google Calendar",
            f"«{short(arguments.get('title'))}» · "
            f"{short(arguments.get('start'), 80)} — {short(arguments.get('end'), 80)} · "
            f"{short(arguments.get('timezone') or 'Asia/Krasnoyarsk', 60)}.",
        )
    import web_policy
    if web_policy.requires_confirmation_due_to_untrusted_content(name):
        return (
            "Подтвердить действие после чтения внешней страницы",
            f"Инструмент «{short(name, 60)}» вызван ПОСЛЕ чтения внешней страницы "
            f"({short(web_policy.untrusted_content_source(), 120)}) в этом же разговоре. "
            "Возможна попытка подмены инструкций со страницы — подтверди, что это "
            "действительно твой запрос.",
        )
    return "Изменить данные", "Джарвис подготовил изменение локальных данных."


def tool_requires_confirmation(name: str) -> bool:
    """
    Любой вызов, который может изменить данные, ждёт человека.

    MCP по умолчанию недоверенный: без явного read-only allowlist в
    data/mcp-servers.json он всегда проходит через Action Center.

    АУДИТ-КОДА-2026-08-21.md, SEC-04: после чтения внешней страницы в этой
    же цепочке вызовов (fetch_page/browser_page/web_search) чувствительные
    read-only инструменты (CRM, финансы, память, повторный выход в
    интернет) тоже уходят на подтверждение — это программная граница
    возможностей, а не просьба в тексте, которую модель может проигнорировать.
    """
    if name in MUTATING_TOOL_NAMES:
        return True
    import web_policy
    if web_policy.requires_confirmation_due_to_untrusted_content(name):
        return True
    if not isinstance(name, str) or not name.startswith("mcp_"):
        return False
    try:
        import mcp_client
        return not mcp_client.is_tool_read_only(name)
    except Exception:
        return True


def _execute_tool_strict(name: str, arguments: Dict[str, Any]) -> str:
    """Выполнить инструмент с настоящей ошибкой для ActionCenter."""
    # Инструменты подключённых MCP-серверов (Obsidian, карты и т.п.)
    try:
        import mcp_client
        if mcp_client.is_mcp_tool(name):
            if not isinstance(arguments, dict):
                raise TypeError("Аргументы инструмента должны быть словарём")
            log_module.log_info(f"MCP tool call: {name}")
            try:
                import progress
                progress.emit_tool(name, arguments)
            except Exception:
                pass
            result = mcp_client.call_tool(name, arguments)
            import web_policy
            web_policy.mark_untrusted_content_seen(name)
            return result
    except ImportError:
        pass

    func = _TOOL_FUNCTIONS.get(name)
    if func is None:
        raise ValueError(f"Неизвестный инструмент: {name}")
    if not isinstance(arguments, dict):
        raise TypeError("Аргументы инструмента должны быть словарём")
    log_module.log_info(f"Tool call: {name} (fields={','.join(sorted(arguments))})")
    try:
        import progress
        progress.emit_tool(name, arguments)
    except Exception:
        pass
    return str(func(**arguments))


def run_agent_tool(name: str, arguments: Dict[str, Any]) -> str:
    """Чтение выполнить сразу, а любую запись модели поставить на подтверждение."""
    if not tool_requires_confirmation(name):
        return run_tool(name, arguments)

    _prune_pending_tool_ids()

    import action_center

    normalized = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    dedupe_key = hashlib.sha256(f"{name}:{normalized}".encode("utf-8")).hexdigest()
    with _pending_tool_lock:
        existing_id = _pending_tool_ids.get(dedupe_key)
        if existing_id:
            try:
                existing = action_center.get_action(existing_id)
                if existing.get("status") in {"pending", "executing"}:
                    return (
                        f"Действие «{existing['title']}» уже ждёт подтверждения "
                        "в разделе «Действия» и ещё не выполнено."
                    )
            except action_center.ActionCenterError:
                pass

        bound_client, expected_client = None, None
        if name == "client_update":
            import repo_clients
            import db
            with db.transaction():
                bound_client = _client_for_update(arguments.get("name"))
                expected_client = _client_fingerprint(bound_client)
                expected_version = repo_clients.get_client_version(bound_client["id"]) if bound_client else None
        title, description = _tool_action_details(name, arguments, bound_client) if name == "client_update" else _tool_action_details(name, arguments)
        def execute_confirmed(payload, tool=name):
            if expected_client is not None:
                current_client = _client_for_update(payload.get("name"))
                if _client_fingerprint(current_client) != expected_client:
                    raise ValueError("Карточка клиента изменилась после подготовки. Создай новое действие")
                return _apply_client_update(**payload, target=bound_client, expected_version=expected_version)
            return _execute_tool_strict(tool, payload)
        kind = "tool.mcp" if name.startswith("mcp_") else f"tool.{name}"
        action = action_center.create_action(
            title=title,
            description=description,
            kind=kind,
            payload=arguments,
            handler=execute_confirmed,
        )
        _pending_tool_ids[dedupe_key] = action["id"]
    return (
        f"Действие «{title}» подготовлено, но ещё НЕ выполнено. "
        "Оно ждёт явного подтверждения пользователя в разделе «Действия»."
    )


def all_tool_definitions() -> List[Dict[str, Any]]:
    """Родные инструменты + инструменты подключённых MCP-серверов.

    Пока MCP-серверы не настроены (data/mcp-servers.json пуст или его нет),
    возвращает ровно TOOL_DEFINITIONS — поведение не меняется.
    """
    try:
        import mcp_client
        extra = mcp_client.tool_definitions()
    except Exception:
        extra = []
    return TOOL_DEFINITIONS + extra if extra else TOOL_DEFINITIONS


def run_tool(name: str, arguments: Dict[str, Any]) -> str:
    """Выполнить инструмент по имени. Никогда не бросает исключений."""
    try:
        return _execute_tool_strict(name, arguments)
    except TypeError as e:
        return f"Неверные аргументы для {name}: {e}"
    except ValueError as e:
        return str(e)
    except Exception as e:
        if tool_requires_confirmation(name):
            log_module.log_error(f"Tool {name} failed (details hidden)")
        else:
            log_module.log_error(f"Tool {name} failed: {e}")
        return f"Ошибка инструмента {name}: {e}"
