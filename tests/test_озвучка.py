# -*- coding: utf-8 -*-
"""Озвучка ответов.

Голос внутрь был (Whisper), голоса наружу — нет. Самая частая обстановка,
ради которой это делается: за рулём между показами.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import озвучка  # noqa: E402


# ---------- подготовка текста ----------

def test_ссылку_вслух_не_читаем():
    """«эйч-ти-ти-пи-эс-двоеточие-слэш-слэш» слушать невозможно."""
    текст = озвучка.подготовить("Смотри https://arban.ru/portovy — там всё")
    assert "http" not in текст and "ссылку отправил" in текст


def test_разметка_и_значки_убираются():
    текст = озвучка.подготовить("**ЖК «Портовый»** 💰 _от застройщика_")
    assert "*" not in текст and "_" not in текст and "💰" not in текст
    assert "Портовый" in текст


@pytest.mark.parametrize("сумма,ожидаем", [
    (9_200_000, "девять миллионов двести тысяч"),
    (4_500_000, "четыре миллиона пятьсот тысяч"),
    (1_000_000, "один миллион"),
    (6_000_000, "шесть миллионов"),
])
def test_цены_словами(сумма, ожидаем):
    """Цену цифрами синтезатор читает по одной — слушать нельзя."""
    assert озвучка._миллионы_словами(сумма) == ожидаем


@pytest.mark.parametrize("сумма", [12_500_000, 900_000, 5_150_123])
def test_некруглые_суммы_оставляем_цифрами(сумма):
    """Лучше цифры, чем неправильное склонение."""
    assert озвучка._миллионы_словами(сумма) == ""


def test_цена_в_тексте_заменяется():
    текст = озвучка.подготовить("Портовый — от 9 200 000 ₽")
    assert "девять миллионов двести тысяч" in текст and "рублей" in текст


def test_длинный_ответ_обрезается_честно():
    """Никто не слушает пять минут подряд."""
    текст = озвучка.подготовить("Очень длинное предложение. " * 200)
    assert len(текст) <= озвучка.ПРЕДЕЛ_СИМВОЛОВ + 40
    assert "смотри на экране" in текст


def test_пустой_текст_не_озвучивается():
    assert озвучка.сказать("   ")["ok"] is False


# ---------- выбор способа ----------

def test_piper_предпочтительнее_встроенного(monkeypatch):
    monkeypatch.setattr(озвучка, "путь_к_piper", lambda: "/usr/bin/piper")
    monkeypatch.setattr(озвучка, "файл_голоса", lambda и="": "/г/ru.onnx")
    monkeypatch.setattr(озвучка, "есть_say", lambda: True)
    assert озвучка.как_говорим() == "piper"


def test_без_piper_берём_встроенный(monkeypatch):
    monkeypatch.setattr(озвучка, "путь_к_piper", lambda: None)
    monkeypatch.setattr(озвучка, "есть_say", lambda: True)
    assert озвучка.как_говорим() == "say"


def test_без_всего_честно_признаёмся(monkeypatch):
    """Не притворяемся, что говорим, если говорить нечем."""
    monkeypatch.setattr(озвучка, "путь_к_piper", lambda: None)
    monkeypatch.setattr(озвучка, "есть_say", lambda: False)
    assert озвучка.как_говорим() == "нет"

    итог = озвучка.сказать("привет")
    assert итог["ok"] is False and "Включить-голос" in итог["совет"]


def test_piper_без_голоса_не_считается(monkeypatch):
    """Программа есть, а файла голоса нет — говорить всё равно нечем."""
    monkeypatch.setattr(озвучка, "путь_к_piper", lambda: "/usr/bin/piper")
    monkeypatch.setattr(озвучка, "файл_голоса", lambda и="": None)
    monkeypatch.setattr(озвучка, "есть_say", lambda: True)
    assert озвучка.как_говорим() == "say"


def test_состояние_объясняет_человеку(monkeypatch):
    monkeypatch.setattr(озвучка, "путь_к_piper", lambda: None)
    monkeypatch.setattr(озвучка, "есть_say", lambda: False)
    assert "Включить-голос.command" in озвучка.состояние()


def test_поломка_синтезатора_не_роняет_ответ(monkeypatch, tmp_path):
    """Джарвис должен ответить текстом, даже если голос не сработал."""
    monkeypatch.setattr(озвучка, "путь_к_piper", lambda: None)
    monkeypatch.setattr(озвучка, "есть_say", lambda: False)
    итог = озвучка.в_файл("привет", str(tmp_path / "а.wav"))
    assert итог["ok"] is False and "причина" in итог
