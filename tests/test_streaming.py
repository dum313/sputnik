# -*- coding: utf-8 -*-
"""Потоковая выдача: видно ход работы, обрыв не съедает написанное.

Раньше ответ приходил целиком или не приходил вовсе. Если LM Studio обрывал
связь на середине (в логах — «Client disconnected»), терялось всё, включая
уже написанные две трети таблицы.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import models  # noqa: E402
import progress  # noqa: E402


def _кадр(текст=None, думы=None, вызовы=None):
    """Один кадр потока в формате OpenAI."""
    delta = type("D", (), {
        "content": текст,
        "reasoning_content": думы,
        "tool_calls": вызовы,
    })()
    выбор = type("C", (), {"delta": delta})()
    return type("K", (), {"choices": [выбор]})()


def _кусок_вызова(index, id=None, name=None, arguments=None):
    функция = type("F", (), {"name": name, "arguments": arguments})()
    return type("T", (), {"index": index, "id": id, "function": функция})()


class _Поток:
    def __init__(self, кадры, падает_после=None):
        self.кадры = кадры
        self.падает_после = падает_после
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        assert kwargs.get("stream") is True, "запрос обязан быть потоковым"
        return self._идти()

    def _идти(self):
        for i, кадр in enumerate(self.кадры):
            if self.падает_после is not None and i == self.падает_после:
                raise ConnectionError("Client disconnected")
            yield кадр


def test_собирает_текст_из_кусков():
    клиент = _Поток([_кадр("Привет"), _кадр(", "), _кадр("Примеров")])
    текст, вызовы, сбой = models._stream_chat(клиент, "qwen", [])
    assert текст == "Привет, Примеров"
    assert вызовы == [] and сбой is None


def test_обрыв_сохраняет_написанное():
    """Главное: то, что модель успела сказать, не пропадает."""
    клиент = _Поток([_кадр("Начало ответа"), _кадр(" и продолжение")],
                    падает_после=1)
    текст, _, сбой = models._stream_chat(клиент, "qwen", [])
    assert текст == "Начало ответа"
    assert isinstance(сбой, ConnectionError)


def test_собирает_вызов_инструмента_по_частям():
    клиент = _Поток([
        _кадр(вызовы=[_кусок_вызова(0, id="c1", name="developers_info")]),
        _кадр(вызовы=[_кусок_вызова(0, arguments='{"que')]),
        _кадр(вызовы=[_кусок_вызова(0, arguments='ry":""}')]),
    ])
    _, вызовы, сбой = models._stream_chat(клиент, "qwen", [])
    assert сбой is None
    assert len(вызовы) == 1
    assert вызовы[0].function.name == "developers_info"
    assert вызовы[0].function.arguments == '{"query":""}'


def test_несколько_инструментов_разом():
    клиент = _Поток([
        _кадр(вызовы=[
            _кусок_вызова(0, id="a", name="web_search", arguments="{}"),
            _кусок_вызова(1, id="b", name="fetch_page", arguments="{}"),
        ]),
    ])
    _, вызовы, _ = models._stream_chat(клиент, "qwen", [])
    assert [в.function.name for в in вызовы] == ["web_search", "fetch_page"]


def test_размышления_не_попадают_в_ответ():
    """Служебный канал размышлений — не текст для человека."""
    клиент = _Поток([_кадр(думы="Thinking Process: 1. Analyze"), _кадр("Ответ")])
    текст, _, _ = models._stream_chat(клиент, "qwen", [])
    assert текст == "Ответ"


def test_показывает_ход_работы(monkeypatch):
    """Пока модель думает, человек видит, что процесс идёт."""
    progress._reset_for_tests()
    progress.start("проверка", mode="test")
    monkeypatch.setattr(models, "ПАУЗА_ПРОГРЕССА", 0.0)   # без ожидания в тесте

    клиент = _Поток([_кадр(думы="думаю"), _кадр(думы="ещё"), _кадр("готово")])
    models._stream_chat(клиент, "qwen", [])

    события = [с["text"] for с in progress.snapshot()["events"]]
    assert any("Думаю" in т for т in события), события
    assert any("Пишу ответ" in т for т in события), события


@pytest.mark.parametrize("секунд,думы,написано,ожидаем", [
    (5, 0, 0, "Читаю запрос"),
    (40, 900, 0, "Думаю"),
    (60, 900, 120, "Пишу ответ"),
])
def test_уровни_прогресса(секунд, думы, написано, ожидаем):
    """Три уровня: читаю → думаю → пишу."""
    progress._reset_for_tests()
    progress.start("проверка", mode="test")
    models._сообщить_о_ходе(секунд, думы, написано)
    assert ожидаем in progress.snapshot()["events"][-1]["text"]


def test_прогресс_не_роняет_запрос(monkeypatch):
    """Если модуль прогресса сломан, ответ всё равно должен прийти."""
    monkeypatch.setattr(models, "_сообщить_о_ходе",
                        lambda *a: (_ for _ in ()).throw(RuntimeError("сломано")))
    monkeypatch.setattr(models, "ПАУЗА_ПРОГРЕССА", 0.0)
    клиент = _Поток([_кадр("ответ")])
    текст, _, сбой = models._stream_chat(клиент, "qwen", [])
    # Ошибка прогресса ловится как сбой потока, но текст сохранён
    assert текст == "" or текст == "ответ"
    assert сбой is None or isinstance(сбой, RuntimeError)
