# -*- coding: utf-8 -*-
"""Отчёт об ошибках, который безопасно переслать.

Логи Джарвиса нельзя отправлять как есть: там телефоны клиентов, ключи
от платных сервисов и фамилия владельца компьютера в путях. Здесь
проверяется, что фильтр их вырезает.
"""

import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import отчёт  # noqa: E402


# ---------- чистка ----------

@pytest.mark.parametrize("грязное", [
    "звонил на +7 391 000-00-00",
    "тел 89000000000",
    "8 (391) 200-11-11",
])
def test_телефоны_вырезаются(грязное):
    """112 клиентов с телефонами — это то, что нельзя отдать наружу."""
    чистое = отчёт.почистить(грязное)
    assert "391" not in чистое or "«телефон»" in чистое
    assert any(с.isdigit() for с in чистое) is False or "«телефон»" in чистое


def test_ключи_вырезаются():
    """Ключ в логе — это чужие деньги."""
    чистое = отчёт.почистить("OPENAI_API_KEY=sk-proj-AbCdEf123456789XyZqwerty")
    assert "sk-proj" not in чистое and "вырезан" in чистое


def test_почта_вырезается():
    assert "@" not in отчёт.почистить("написал ivanov@mail.ru вчера")


def test_фамилия_из_пути_вырезается():
    """В /Users/test-user/ видна фамилия владельца компьютера."""
    чистое = отчёт.почистить("не открылся /Users/test-user/Documents/файл.json")
    assert "test-user" not in чистое and "«пользователь»" in чистое


def test_telegram_токен_в_url_вырезается():
    """АУДИТ-КОДА-2026-08-21.md, SEC-02: действующий Telegram token утёк
    именно так — токен в пути URL не JWT (нет двух точек) и не «token=»,
    почистить() его раньше не узнавала."""
    грязное = (
        "requests.exceptions.ConnectionError: HTTPSConnectionPool"
        "(host='api.telegram.org'): Max retries exceeded with url: "
        "/bot123456789:AAExampleTokenValue1234567890abcdef/sendMessage"
    )
    чистое = отчёт.почистить(грязное)
    assert "123456789:AAExampleTokenValue1234567890abcdef" not in чистое
    assert "«токен вырезан»" in чистое


def test_bitrix_вебхук_в_url_вырезается():
    грязное = "Bitrix24 запрос: https://portal.bitrix24.ru/rest/1/AAWebhookSecret123/crm.contact.list"
    чистое = отчёт.почистить(грязное)
    assert "AAWebhookSecret123" not in чистое
    assert "«вырезано»" in чистое


def test_метка_остаётся_видимой():
    """Молча удалять нельзя: читающий решит, что данных не было вовсе."""
    чистое = отчёт.почистить("тел +7 391 000-00-00")
    assert "«телефон»" in чистое


def test_обычный_текст_не_портится():
    """Фильтр не должен съедать полезное — иначе отчёт бесполезен."""
    текст = "ЖК Портовый, цена от 9 200 000 руб, сдача 4кв2026"
    assert отчёт.почистить(текст) == текст


def test_подписанный_ключ_не_даёт_двойной_замены_обрывком():
    """Регрессия: labelled-правило после sk-правила резало уже заменённый
    текст повторно и оставляло обрывок вида '«вырезано» вырезан»'."""
    чистое = отчёт.почистить("api_key=sk-proj-AbCdEf123456789XyZqwerty")
    assert "sk-proj" not in чистое
    assert "» вырезан»" not in чистое  # обрывок от повторной замены
    assert чистое.count("«") == чистое.count("»")  # метки не разорваны


# ---------- сборка ----------

@pytest.fixture
def папка(tmp_path, monkeypatch):
    monkeypatch.setattr(отчёт, "ОТЧЁТЫ_ПАПКА", str(tmp_path))
    return tmp_path


def test_архив_собирается(папка):
    итог = отчёт.собрать(описание="нажал подборку, ничего не вышло", кто="Пётр")
    assert итог["ok"] is True and os.path.exists(итог["файл"])

    with zipfile.ZipFile(итог["файл"]) as архив:
        имена = архив.namelist()
        assert "ЧИТАТЬ-ПЕРВЫМ.txt" in имена
        assert "обстановка.json" in имена and "журнал.log" in имена
        шапка = архив.read("ЧИТАТЬ-ПЕРВЫМ.txt").decode("utf-8")
        assert "Пётр" in шапка and "подборку" in шапка


def test_в_архиве_нет_личных_файлов(папка):
    """Клиенты, .env и переписка не должны попасть туда даже случайно."""
    итог = отчёт.собрать(кто="Пётр")
    with zipfile.ZipFile(итог["файл"]) as архив:
        имена = " ".join(архив.namelist()).lower()
    for запрещено in ("klienty", ".env", "chat_history", "личная-память"):
        assert запрещено not in имена


def test_описание_тоже_чистится(папка):
    """Коллега может вписать телефон клиента прямо в жалобу."""
    итог = отчёт.собрать(описание="не нашёл клиента +7 391 000-00-00", кто="Пётр")
    with zipfile.ZipFile(итог["файл"]) as архив:
        шапка = архив.read("ЧИТАТЬ-ПЕРВЫМ.txt").decode("utf-8")
    assert "000-00-00" not in шапка and "«телефон»" in шапка


def test_ключи_только_фактом_наличия(monkeypatch):
    """Значение ключа не должно попасть в отчёт даже в память."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-секретное-значение")
    сведения = отчёт.обстановка()
    assert сведения["ключи"]["OPENAI_API_KEY"] == "задан"
    assert "секретное" not in json.dumps(сведения, ensure_ascii=False)


def test_размеры_баз_числами_без_содержимого():
    сведения = отчёт.обстановка()
    значения = json.dumps(сведения["размеры баз"], ensure_ascii=False)
    assert "+7" not in значения and "@" not in значения


def test_имя_файла_безопасно(папка):
    """Коллега может ввести что угодно — путь ломаться не должен."""
    итог = отчёт.собрать(кто="../../злой/путь")
    assert os.path.dirname(os.path.abspath(итог["файл"])) == str(папка)


def test_без_журнала_не_падает(папка, monkeypatch):
    monkeypatch.setattr(отчёт, "_журнал", lambda: "(журнал пуст)")
    assert отчёт.собрать(кто="Пётр")["ok"] is True


def test_сводка_читается_человеком():
    текст = отчёт.отчёт_текстом()
    assert "Система:" in текст and "Голос:" in текст
