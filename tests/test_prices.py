# -*- coding: utf-8 -*-
"""Сбор цен по ЖК: разбор чисел, сохранение по ходу, продолжение после обрыва."""

import json
import os
import sys
from datetime import datetime, timedelta
from functools import partial

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import prices  # noqa: E402
import repo_prices  # noqa: E402


@pytest.fixture
def хранилище(tmp_path, monkeypatch):
    monkeypatch.setattr(prices, "ЦЕНЫ_ФАЙЛ", str(tmp_path / "цены.json"))
    return tmp_path


@pytest.fixture(autouse=True)
def изолированная_бд(tmp_path, monkeypatch):
    """Цены с Этапа 1 живут в SQLite (repo_prices.py), а не в JSON.

    Без своей базы на тест все тесты этого файла делили бы один и тот же
    process-wide файл из conftest.py — успешная цена «Портовый» из одного
    теста осталась бы last-known-good и для другого, где ожидается None."""
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "test-prices.db"))
    db.reset_connection()
    yield
    db.reset_connection()


# ---------- разбор чисел ----------

@pytest.mark.parametrize("текст,ожидаем", [
    ("Квартиры от 163 000 ₽/м²", 163_000),
    ("цена за м2 — 105 000 руб.", 105_000),
    ("177 000 ₽ за м²", 177_000),
    ("200 000 руб/кв.м", 200_000),
])
def test_цена_за_метр(текст, ожидаем):
    assert prices.найти_цены(текст)["за_метр"] == ожидаем


@pytest.mark.parametrize("текст,ожидаем", [
    ("Квартиры от 4 780 000 ₽", 4_780_000),
    ("от 5,15 млн рублей", 5_150_000),
    ("студии от 2631 тыс. и от 9 200 000 ₽", 9_200_000),
])
def test_цена_квартиры(текст, ожидаем):
    assert prices.найти_цены(текст)["квартира_от"] == ожидаем


def test_берём_минимум_а_не_первое_попавшееся():
    """Клиента интересует «от», поэтому берём самое дешёвое из найденного."""
    текст = "1-комн от 5 900 000 ₽, 2-комн от 8 800 000 ₽, 3-комн от 11 800 000 ₽"
    assert prices.найти_цены(текст)["квартира_от"] == 5_900_000


@pytest.mark.parametrize("мусор", [
    "тел. +7 391 000-00-00",          # телефон
    "сдача в 2027 году",              # год
    "площадь застройки 34 300 м²",    # площадь
    "комиссия 0.93%",                 # процент
])
def test_мусор_не_становится_ценой(мусор):
    """Телефоны, годы и площади — не цены."""
    цены = prices.найти_цены(мусор)
    assert цены["за_метр"] is None and цены["квартира_от"] is None


def test_пустой_текст():
    цены = prices.найти_цены("")
    assert цены["за_метр"] is None and цены["квартира_от"] is None


# ---------- сохранение по ходу ----------

def _поиск(ответ):
    return lambda запрос: ответ


def test_сохраняет_после_каждого_жк(хранилище, monkeypatch):
    """Главное свойство: обрыв не съедает уже собранное."""
    monkeypatch.setattr(prices, "список_жк", lambda: [
        {"жк": "Портовый", "застройщик": "Арбан"},
        {"жк": "Барбарис", "застройщик": "Арбан"},
        {"жк": "Чижи", "застройщик": "Арбан"},
    ])

    обработано = []

    def падает_на_третьем(запрос):
        if "официальный сайт" in запрос:      # запрос про застройщика, не про ЖК
            return ""
        обработано.append(запрос)
        if len(обработано) == 3:
            raise KeyboardInterrupt("пользователь закрыл окно")
        return "квартиры от 5 900 000 ₽"

    with pytest.raises(KeyboardInterrupt):
        prices.собрать(пауза=0, искать=падает_на_третьем)

    сохранено = prices.загрузить()["жк"]
    assert "Портовый" in сохранено and "Барбарис" in сохранено
    цена = repo_prices.get_price(repo_prices.canonical_project_id("Портовый"), "any")
    assert цена["amount"] == 5_900_000


def test_продолжает_с_места_обрыва(хранилище, monkeypatch):
    """Свежие ЖК пропускаются — второй запуск доделывает остаток."""
    monkeypatch.setattr(prices, "список_жк", lambda: [
        {"жк": "Портовый", "застройщик": "Арбан"},
        {"жк": "Барбарис", "застройщик": "Арбан"},
    ])
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "квартира_от": 9_200_000,
        "проверено": datetime.now().isoformat(timespec="seconds"),
    }}})

    опрошены = []

    def поиск(запрос):
        if "официальный сайт" not in запрос:   # запросы про застройщика не в счёт
            опрошены.append(запрос)
        return "от 4 780 000 ₽"

    prices.собрать(пауза=0, искать=поиск)

    assert len(опрошены) == 1, "Портовый уже свежий — его трогать не нужно"
    assert "Барбарис" in опрошены[0]


def test_старая_цена_обновляется(хранилище, monkeypatch):
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "квартира_от": 1_500_000,
        "проверено": (datetime.now() - timedelta(days=40)).isoformat(timespec="seconds"),
    }}})

    prices.собрать(пауза=0, искать=_поиск("от 9 200 000 ₽"))
    цена = repo_prices.get_price(repo_prices.canonical_project_id("Портовый"), "any")
    assert цена["amount"] == 9_200_000


def test_сбой_поиска_не_роняет_обход(хранилище, monkeypatch):
    """Один недоступный сайт не должен останавливать все семьдесят пять."""
    monkeypatch.setattr(prices, "список_жк", lambda: [
        {"жк": "Первый", "застройщик": ""},
        {"жк": "Второй", "застройщик": ""},
    ])

    def через_раз(запрос):
        if "Первый" in запрос:
            raise ConnectionError("сайт недоступен")
        return "от 4 780 000 ₽"

    итог = prices.собрать(пауза=0, искать=через_раз)
    assert итог["ok"] is True
    assert итог["обошли"] == 2 and итог["с_ценой"] == 1
    assert "ошибка" in prices.загрузить()["жк"]["Первый"]


def test_скобки_из_названия_не_идут_в_поиск(хранилище, monkeypatch):
    """«Портовый (через домклик)» — ищем «Портовый»."""
    import import_developers

    файл = хранилище / "застройщики.json"
    файл.write_text(json.dumps({"novostroyki": [
        {"жк": "Портовый (через домклик)", "застройщик": "Арбан"},
        {"жк": "Портовый", "застройщик": "Арбан"},
    ]}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(import_developers, "DEVELOPERS_FILE", str(файл))

    список = prices.список_жк()
    assert [ж["жк"] for ж in список] == ["Портовый"], "дубли нужно схлопывать"


# ---------- BIZ-01/BIZ-02: last-known-good и раздельные комнатности (Этап 1/2) ----------

def test_собрать_записывает_каждую_комнатность_отдельной_строкой(хранилище, monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, BIZ-02: студия/1-комн/2-комн/3-комн должны
    попасть в SQLite раздельными (project_id, room_type) строками, а не
    слиться в один общий «квартира_от» на весь ЖК."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    текст = ("Студии от 3 200 000 ₽, 1-комнатные от 4 500 000 ₽, "
             "2-комн. квартиры от 6 400 000 ₽, трёхкомнатные от 9 100 000 ₽")
    prices.собрать(пауза=0, искать=lambda з: текст, читать=lambda u: "")

    project_id = repo_prices.canonical_project_id("Портовый")
    ожидаем = {"studio": 3_200_000, "one_room": 4_500_000,
               "two_room": 6_400_000, "three_room": 9_100_000}
    for room_type, сумма in ожидаем.items():
        цена = repo_prices.get_price(project_id, room_type)
        assert цена is not None and цена["amount"] == сумма, f"{room_type}: {цена}"


def test_временный_сбой_поиска_не_стирает_последнюю_известную_цену(хранилище, monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, BIZ-01, сквозная проверка через собрать():
    источник временно недоступен — LKG-цена из прошлого успешного захода
    должна остаться на месте, а не превратиться в None."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    project_id = repo_prices.canonical_project_id("Портовый")
    repo_prices.record_price_success(project_id, "Арбан", "any", 9_200_000, "сайт")

    def падает(запрос):
        if "официальный сайт" in запрос:
            return ""
        raise ConnectionError("сайт недоступен")

    итог = prices.собрать(пауза=0, искать=падает)
    assert итог["ok"] is True

    цена = repo_prices.get_price(project_id, "any")
    assert цена["amount"] == 9_200_000, "временный сбой стёр LKG-цену"
    assert цена["refresh_status"] in ("unavailable", "parse_error")


def test_устаревшая_цена_видна_в_сводке_с_пометкой(хранилище):
    """Цена не пропадает молча при устаревании — видно, что её пора
    перепроверить, а не тихо показывать как свежую."""
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "застройщик": "Арбан",
        "проверено": datetime.now().isoformat(timespec="seconds"),
    }}})
    project_id = repo_prices.canonical_project_id("Портовый")
    старая_дата = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    repo_prices.record_price_success(project_id, "Арбан", "any", 9_200_000, "сайт", at=старая_дата)

    текст = prices.цены_текстом()
    assert "9 200 000" in текст and "устарела" in текст


# ---------- показ ----------

def test_текст_предупреждает_о_проверке(хранилище):
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "застройщик": "Арбан",
        "проверено": datetime.now().isoformat(timespec="seconds"),
    }}})
    project_id = repo_prices.canonical_project_id("Портовый")
    repo_prices.record_price_success(project_id, "Арбан", "any", 9_200_000, "сайт")
    repo_prices.record_price_success(project_id, "Арбан", "per_meter", 163_000, "сайт")

    текст = prices.цены_текстом()
    assert "подтверди у застройщика" in текст
    assert "9 200 000" in текст and "163 000" in текст


def test_текст_когда_цен_нет(хранилище):
    assert "ещё не собраны" in prices.цены_текстом()


# ---------- запуск из командной строки ----------

@pytest.mark.parametrize("аргументы,ожидаем", [
    ([], None),              # без аргументов — обходим все
    ([""], None),            # скрипт передал пустую строку — тоже все
    (["  "], None),          # пробелы
    (["мусор"], None),       # не число
    (["0"], None),           # ноль ЖК смысла не имеет
    (["-5"], None),          # отрицательное
    (["10"], 10),
])
def test_предел_из_аргументов(аргументы, ожидаем):
    """Пустой аргумент от .command не должен ронять запуск."""
    assert prices._предел_из_аргументов(аргументы) == ожидаем


# ---------- Джарвис делает это сам ----------

def test_фоновый_сбор_не_блокирует_чат(хранилище, monkeypatch):
    """Сбор идёт минутами — чат ждать не должен."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": ""}])
    monkeypatch.setattr(prices, "собрать", lambda **k: {"ok": True})

    итог = prices.обновить_в_фоне()
    assert итог["ok"] is True and итог["запущено"] == 1
    assert "фоне" in итог["сообщение"]


def test_два_сбора_разом_не_запускаются(хранилище, monkeypatch):
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": ""}])
    prices._работа.acquire()
    try:
        итог = prices.обновить_в_фоне()
        assert итог["ok"] is False and итог["уже_идёт"] is True
    finally:
        prices._работа.release()


def test_свежие_цены_не_пересобираются(хранилище, monkeypatch):
    """Незачем ходить в интернет, если данные вчерашние."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": ""}])
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "квартира_от": 9_200_000,
        "проверено": datetime.now().isoformat(timespec="seconds"),
    }}})
    итог = prices.обновить_в_фоне()
    assert итог.get("нечего_обновлять") is True


def test_считает_сколько_устарело(хранилище, monkeypatch):
    monkeypatch.setattr(prices, "список_жк", lambda: [
        {"жк": "Свежий", "застройщик": ""},
        {"жк": "Старый", "застройщик": ""},
        {"жк": "Новый", "застройщик": ""},
    ])
    prices.сохранить({"жк": {
        "Свежий": {"проверено": datetime.now().isoformat(timespec="seconds")},
        "Старый": {"проверено": (datetime.now() - timedelta(days=30)
                                 ).isoformat(timespec="seconds")},
    }})
    assert prices.сколько_устарело() == 2, "старый и ни разу не проверенный"


def test_ночное_обновление_берёт_порцию(хранилище, monkeypatch):
    """Проход ограничен размером порции."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": f"ЖК-{i}", "застройщик": ""} for i in range(60)])
    обойдено = []
    monkeypatch.setattr(prices, "собрать",
                        lambda максимум=None, **k: обойдено.append(максимум) or {"ok": True})
    prices.обновить_по_расписанию(максимум=25)
    assert обойдено == [25]


def test_ночное_обновление_не_застревает_на_недавних_ошибках(хранилище, monkeypatch):
    сейчас = datetime.now().replace(microsecond=0)
    названия = ["Недавняя ошибка", "Старая ошибка", "Новый проект"]
    monkeypatch.setattr(prices, "список_жк", lambda: [
        {"жк": имя, "застройщик": ""} for имя in названия
    ])
    prices.сохранить({"жк": {
        имя: {"проверено": (сейчас - timedelta(days=дней)).isoformat(), "ошибка": "Нет цены"}
        for имя, дней in zip(названия, (1, 2))
    }})
    попытки = []

    def проверить(имя, _застройщик, **_kwargs):
        попытки.append(имя)
        return {"проверено": сейчас.isoformat(), "ошибка": "Нет цены"}

    monkeypatch.setattr(prices, "проверить_жк", проверить)
    monkeypatch.setattr(prices, "собрать", partial(prices.собрать, пауза=0))

    for _ in названия:
        assert prices.обновить_по_расписанию(максимум=1)["обошли"] == 1

    assert попытки == названия[::-1]


# ---------- сайт ЖК находится и запоминается ----------

ВЫДАЧА = """1. ЖК Портовый — Домклик
   https://krasnoyarsk.domclick.ru/complex/portovyy
   квартиры от 9 200 000 ₽
2. ЖК «Портовый» — официальный сайт
   https://portovyy.arban.ru/
   старт продаж
3. Портовый на Циан
   https://cian.ru/zhk-portovyy
   от 8 000 000 ₽
"""


def test_агрегатор_не_считается_сайтом_жк():
    """Домклик и Циан — посредники. Нужен сайт застройщика."""
    сайт = prices.найти_сайт(ВЫДАЧА, "Портовый", "Арбан")
    assert сайт == "https://portovyy.arban.ru/"


def test_узнаёт_название_в_домене():
    """«Барбарис» → barbaris.ru, даже если он не первый в выдаче."""
    выдача = ("1. О районе\n   https://某.example.org/rayon\n"
              "2. ЖК Барбарис\n   https://barbaris24.ru/prices\n")
    assert prices.найти_сайт(выдача, "Барбарис", "Арбан") == "https://barbaris24.ru/prices"


def test_сайта_нет_когда_одни_агрегаторы():
    выдача = "1. x\n   https://www.avito.ru/krasnoyarsk\n2. y\n   https://cian.ru/zhk\n"
    assert prices.найти_сайт(выдача, "Портовый") is None


@pytest.mark.parametrize("слово,ожидаем", [
    ("Портовый", "portovyy"),
    ("Барбарис", "barbaris"),
    ("Мята", "myata"),
])
def test_транслитерация(слово, ожидаем):
    assert prices.латиницей(слово) == ожидаем


def test_сайт_сохраняется_в_базу(хранилище, monkeypatch):
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.собрать(пауза=0, искать=lambda з: ВЫДАЧА, читать=lambda u: "")
    assert prices.загрузить()["жк"]["Портовый"]["сайт"] == "https://portovyy.arban.ru/"


def test_во_второй_раз_идём_на_сайт_а_не_в_поиск(хранилище, monkeypatch):
    """Главная выгода: запомненный адрес экономит поиск целиком."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.сохранить({
        "жк": {"Портовый": {
            "жк": "Портовый", "сайт": "https://portovyy.arban.ru/",
            "проверено": (datetime.now() - timedelta(days=30)
                          ).isoformat(timespec="seconds"),
        }},
        "застройщики": {"Арбан": {"сайт": "https://arban.ru/"}},
    })

    искали, открывали = [], []
    prices.собрать(пауза=0,
                   искать=lambda з: искали.append(з) or ВЫДАЧА,
                   читать=lambda u: открывали.append(u) or "квартиры от 9 700 000 ₽")

    assert открывали == ["https://portovyy.arban.ru/"]
    assert искали == [], "поиск не понадобился — адрес уже знали"
    цена = repo_prices.get_price(repo_prices.canonical_project_id("Портовый"), "any")
    assert цена["amount"] == 9_700_000


def test_молчащий_сайт_возвращает_к_поиску(хранилище, monkeypatch):
    """Сайт мог переехать или перерисоваться — тогда откатываемся в поиск."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "сайт": "https://старый-адрес.ru/",
        "проверено": (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds"),
    }}})

    итог = prices.собрать(пауза=0, искать=lambda з: ВЫДАЧА,
                          читать=lambda u: "" if "старый" in u else "от 9 200 000 ₽")
    запись = prices.загрузить()["жк"]["Портовый"]
    assert итог["с_ценой"] == 1
    assert запись["сайт"] == "https://portovyy.arban.ru/", "адрес обновился"


def test_упавший_сайт_не_роняет_обход(хранилище, monkeypatch):
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "сайт": "https://лежит.ru/",
        "проверено": (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds"),
    }}})

    def падает(url):
        raise ConnectionError("сайт не отвечает")

    итог = prices.собрать(пауза=0, искать=lambda з: "от 9 200 000 ₽", читать=падает)
    assert итог["ok"] is True and итог["с_ценой"] == 1


def test_сайт_виден_в_сводке(хранилище):
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "застройщик": "Арбан", "квартира_от": 9_200_000,
        "сайт": "https://portovyy.arban.ru/",
        "проверено": datetime.now().isoformat(timespec="seconds"),
    }}})
    текст = prices.цены_текстом()
    assert "https://portovyy.arban.ru/" in текст
    assert "Сайтов запомнено: 1" in текст


def test_сайт_застройщика_ищется_один_раз(хранилище, monkeypatch):
    """У «Арбана» десяток ЖК — десять одинаковых запросов ни к чему."""
    monkeypatch.setattr(prices, "список_жк", lambda: [
        {"жк": "Портовый", "застройщик": "Арбан"},
        {"жк": "Барбарис", "застройщик": "Арбан"},
        {"жк": "Чижи", "застройщик": "Арбан"},
    ])
    запросы = []

    def поиск(з):
        запросы.append(з)
        return "1. Арбан\n   https://arban.ru/\n   от 9 200 000 ₽\n"

    prices.собрать(пауза=0, искать=поиск, читать=lambda u: "")
    про_застройщика = [з for з in запросы if "официальный сайт" in з]
    assert len(про_застройщика) == 1, про_застройщика
    assert prices.загрузить()["застройщики"]["Арбан"]["сайт"] == "https://arban.ru/"


def test_сайты_застройщиков_видны_в_сводке(хранилище):
    prices.сохранить({
        "жк": {"Портовый": {"жк": "Портовый", "застройщик": "Арбан",
                            "квартира_от": 9_200_000,
                            "проверено": datetime.now().isoformat(timespec="seconds")}},
        "застройщики": {"Арбан": {"сайт": "https://arban.ru/"}},
    })
    текст = prices.цены_текстом()
    assert "Сайты застройщиков:" in текст and "https://arban.ru/" in текст


def test_режим_заново_не_щадит_свежие(хранилище, monkeypatch):
    """После правок парсера старые записи надо перебрать, хоть они и свежие."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.сохранить({"жк": {"Портовый": {
        "жк": "Портовый", "квартира_от": 1_800_000,
        "проверено": datetime.now().isoformat(timespec="seconds"),
    }}})

    итог = prices.собрать(пауза=0, обновлять_старше_дней=0,
                          искать=lambda з: "от 9 200 000 ₽", читать=lambda u: "")
    assert итог["обошли"] == 1
    цена = repo_prices.get_price(repo_prices.canonical_project_id("Портовый"), "any")
    assert цена["amount"] == 9_200_000


# ---------- ссылки, вписанные руками ----------

@pytest.fixture
def ссылки(tmp_path, monkeypatch):
    файл = tmp_path / "ссылки-жк.txt"
    monkeypatch.setattr(prices, "ССЫЛКИ_ФАЙЛ", str(файл))
    return файл


def test_читает_вписанные_ссылки(ссылки):
    ссылки.write_text(
        "# заметка\n"
        "Портовый = https://portovyy.arban.ru/flats\n"
        "Барбарис =\n"                       # адрес не вписан — пропускаем
        "Чижи = не ссылка\n"                 # мусор — пропускаем
        "\n"
        "  Мята  =  https://myata.ru/  \n",  # лишние пробелы не мешают
        encoding="utf-8")
    прочитано = prices.ручные_ссылки()
    assert прочитано == {"портовый": "https://portovyy.arban.ru/flats",
                         "мята": "https://myata.ru/"}


def test_файла_ссылок_может_не_быть(ссылки):
    assert prices.ручные_ссылки() == {}


def test_ручная_ссылка_отменяет_поиск(хранилище, ссылки, monkeypatch):
    """Главное: с вписанным адресом на Циан никто не ходит."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    ссылки.write_text("Портовый = https://portovyy.arban.ru/flats\n", encoding="utf-8")

    искали, открывали = [], []
    prices.собрать(
        пауза=0,
        искать=lambda з: искали.append(з) or "1. Циан\n   https://cian.ru/x\n от 1 000 000 ₽",
        читать=lambda u: открывали.append(u) or "1-комнатные от 6 400 000 ₽")

    запись = prices.загрузить()["жк"]["Портовый"]
    assert открывали == ["https://portovyy.arban.ru/flats"]
    assert [з for з in искали if "купить квартиру" in з] == [], "поиск по ЖК не нужен"
    цена = repo_prices.get_price(repo_prices.canonical_project_id("Портовый"), "any")
    assert цена["amount"] == 6_400_000
    assert запись["ссылка_вручную"] is True


def test_ручная_ссылка_сильнее_найденной(хранилище, ссылки, monkeypatch):
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    prices.сохранить({"жк": {"Портовый": {"жк": "Портовый",
                                          "сайт": "https://найдено-роботом.ru/"}}})
    ссылки.write_text("Портовый = https://вписано-руками.ru/\n", encoding="utf-8")

    открывали = []
    prices.собрать(пауза=0, искать=lambda з: "",
                   читать=lambda u: открывали.append(u) or "от 6 400 000 ₽")
    assert открывали == ["https://вписано-руками.ru/"]


def test_молчащая_ручная_ссылка_не_подменяется_цианом(хранилище, ссылки, monkeypatch):
    """Лучше честно без цены, чем с ценой посредника."""
    monkeypatch.setattr(prices, "список_жк",
                        lambda: [{"жк": "Портовый", "застройщик": "Арбан"}])
    ссылки.write_text("Портовый = https://portovyy.arban.ru/flats\n", encoding="utf-8")

    prices.собрать(пауза=0,
                   искать=lambda з: "от 1 000 000 ₽ на Циане",
                   читать=lambda u: "")
    запись = prices.загрузить()["жк"]["Портовый"]
    цена = repo_prices.get_price(repo_prices.canonical_project_id("Портовый"), "any")
    assert цена is None or цена["amount"] is None, "неудача не должна придумывать цену"
    assert "цен не нашлось" in запись["ошибка"]


# ---------- цены по комнатности ----------

def test_цены_по_комнатам():
    """Клиент спрашивает «двушку», а не «квартиру»."""
    текст = ("Студии от 3 200 000 ₽, 1-комнатные от 4 500 000 ₽, "
             "2-комн. квартиры от 6 400 000 ₽, трёхкомнатные от 9 100 000 ₽")
    по = prices.найти_цены(текст)["по_комнатам"]
    assert по == {0: 3_200_000, 1: 4_500_000, 2: 6_400_000, 3: 9_100_000}


def test_комнатность_словами():
    по = prices.найти_цены("двухкомнатные квартиры от 6 400 000 ₽")["по_комнатам"]
    assert по == {2: 6_400_000}


def test_из_нескольких_цен_на_тип_берём_минимум():
    текст = "2-комн от 7 900 000 ₽ и 2-комнатные от 6 400 000 ₽"
    assert prices.найти_цены(текст)["по_комнатам"][2] == 6_400_000


def test_мусорная_комнатность_отсеивается():
    """Границы правдоподобия действуют и здесь."""
    assert prices.найти_цены("9-комнатные от 500 000 ₽")["по_комнатам"] is None


def test_комнатные_цены_учитываются_в_общем_от():
    """Если «от» отдельно не написано, минимум по комнатам — тоже ответ."""
    цены = prices.найти_цены("1-комнатные от 4 500 000 ₽, 2-комн от 6 400 000 ₽")
    assert цены["квартира_от"] == 4_500_000


def test_без_комнатности_поле_пустое():
    assert prices.найти_цены("квартиры от 4 780 000 ₽")["по_комнатам"] is None


@pytest.mark.parametrize("failure", ["http500", "empty"])
def test_неудачная_попытка_не_откладывает_следующий_сбор_на_неделю(
    хранилище, ссылки, monkeypatch, failure,
):
    """Collect → ошибка → scheduled retry; LKG живёт до успешного обновления."""
    import web_tools

    project = "Синтетический аудит"
    project_id = repo_prices.canonical_project_id(project)
    monkeypatch.setattr(prices, "список_жк", lambda: [{"жк": project, "застройщик": ""}])
    old_time = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    repo_prices.record_price_success(project_id, "", "any", 9_200_000, "old-source", at=old_time)
    calls = []

    def search(query):
        calls.append(query)
        if len(calls) == 1:
            if failure == "http500":
                raise RuntimeError("Источник вернул HTTP 500")
            return ""
        return "2-комнатные квартиры от 6 400 000 ₽"

    monkeypatch.setattr(web_tools, "web_search", search)
    first = prices.собрать(пауза=0)
    assert first["обошли"] == 1 and first["с_ценой"] == 0
    previous = repo_prices.get_price(project_id, "any")
    assert previous["amount"] == 9_200_000
    assert previous["source"] == "old-source"
    assert previous["observed_at"] == old_time
    assert prices.загрузить()["жк"][project].get("ошибка"), "неудача должна быть явной"
    assert prices.сколько_устарело() == 1, "ошибка источника не подтверждает свежесть цены"

    second = prices.обновить_по_расписанию(максимум=25)
    assert second["обошли"] == 1 and second["с_ценой"] == 1
    assert len(calls) == 2
    current = repo_prices.get_price(project_id, "any")
    assert current["amount"] == 6_400_000 and current["refresh_status"] == "ok"
    assert not prices.загрузить()["жк"][project].get("ошибка")
    assert prices.сколько_устарело() == 0

    third = prices.обновить_по_расписанию(максимум=25)
    assert third["нечего_обновлять"] is True
    assert len(calls) == 2, "успешный период свежести остаётся прежним"


def test_сохранение_цен_не_перезаписывает_чужой_фиксированный_temp(хранилище):
    """Старая временная запись другого процесса не должна исчезнуть при save."""
    from pathlib import Path

    other_temporary = Path(prices.ЦЕНЫ_ФАЙЛ + ".tmp")
    other_temporary.write_text("synthetic concurrent writer", encoding="utf-8")
    prices.сохранить({"жк": {"Аудит": {"сайт": "https://example.invalid/"}}})

    assert prices.загрузить()["жк"]["Аудит"]["сайт"] == "https://example.invalid/"
    assert other_temporary.read_text(encoding="utf-8") == "synthetic concurrent writer"


def test_сбой_замены_цен_сохраняет_старый_json_и_убирает_свой_temp(хранилище, monkeypatch):
    from pathlib import Path

    prices.сохранить({"жк": {"Аудит": {"сайт": "old-source"}}})
    target = Path(prices.ЦЕНЫ_ФАЙЛ)
    before = target.read_bytes()
    original_replace = os.replace

    def unavailable_commit(source, destination):
        if os.fspath(destination) == str(target):
            raise OSError("synthetic commit failure")
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", unavailable_commit)
    with pytest.raises(OSError, match="synthetic commit failure"):
        prices.сохранить({"жк": {"Аудит": {"сайт": "new-source"}}})

    assert target.read_bytes() == before
    assert list(хранилище.glob("*.tmp")) == []
    assert list(хранилище.glob(".*.tmp")) == []
