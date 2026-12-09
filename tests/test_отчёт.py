# -*- coding: utf-8 -*-
"""Проверки фильтрации чувствительных данных в отчётах об ошибках."""

import json
import os
import stat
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
    """Телефоны должны скрываться в отчёте."""
    чистое = отчёт.почистить(грязное)
    assert "391" not in чистое or "«телефон»" in чистое
    assert any(с.isdigit() for с in чистое) is False or "«телефон»" in чистое


def test_ключи_вырезаются():
    """Ключ в логе — это чужие деньги."""
    чистое = отчёт.почистить("OPENAI_API_KEY=sk-proj-AbCdEf123456789XyZqwerty")
    assert "sk-proj" not in чистое and "вырезан" in чистое


def test_почта_вырезается():
    assert "@" not in отчёт.почистить("написал user@example.com вчера")


def test_фамилия_из_пути_вырезается():
    """Фильтр скрывает имя домашнего каталога в пути macOS."""
    чистое = отчёт.почистить("не открылся /Users/test-user/Documents/файл.json")
    assert "test-user" not in чистое and "«пользователь»" in чистое


def test_telegram_токен_в_url_вырезается():
    """Токен Telegram скрывается и внутри пути URL."""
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


def test_повтор_в_ту_же_минуту_сохраняет_прошлый_приватный_архив(папка, monkeypatch):
    real_datetime = отчёт.datetime
    class FixedDateTime:
        @staticmethod
        def now():
            return real_datetime(2026, 10, 15, 12, 0)
    monkeypatch.setattr(отчёт, "datetime", FixedDateTime)
    first = отчёт.собрать(описание="Первое описание", кто="Тест")
    with open(first["файл"], "rb") as stream:
        original = stream.read()
    second = отчёт.собрать(описание="Другое описание", кто="Тест")
    assert first["файл"] != second["файл"]
    with open(first["файл"], "rb") as stream:
        assert stream.read() == original
    for item in (first, second):
        assert stat.S_IMODE(os.stat(item["файл"]).st_mode) == 0o600
        with zipfile.ZipFile(item["файл"]) as archive:
            assert archive.testzip() is None
    assert len(list(папка.glob("*.zip"))) == 2
    assert list(папка.glob(".jarvis-report-*.tmp")) == []


def test_сбой_записи_не_публикует_архив_и_убирает_временный(папка, monkeypatch):
    original_write = zipfile.ZipFile.writestr
    def fail_during_archive(archive, name, data, *args, **kwargs):
        if name == "обстановка.json":
            raise OSError("synthetic write failure")
        return original_write(archive, name, data, *args, **kwargs)
    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail_during_archive)
    with pytest.raises(OSError, match="synthetic write failure"):
        отчёт.собрать(описание="Тест сбоя", кто="Тест")
    assert list(папка.iterdir()) == []


def test_пакет_просит_проверить_содержимое_перед_передачей(папка):
    result = отчёт.собрать(описание="Свободный текст", кто="Тест")
    assert "проверьте содержимое" in result["сообщение"]
    assert "полное обезличивание не гарантируется" in result["сообщение"]
    assert "можно пересылать" not in result["сообщение"]
    with zipfile.ZipFile(result["файл"]) as archive:
        header = archive.read("ЧИТАТЬ-ПЕРВЫМ.txt").decode("utf-8")
    assert "полное обезличивание не гарантируется" in header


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
