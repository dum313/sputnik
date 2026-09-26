# -*- coding: utf-8 -*-
"""Точные расчёты: правильность результата и защита от опасного кода.

calc_tool больше не исполняет настоящий Python через exec — свой
tree-walking интерпретатор поддерживает закрытый список узлов AST и не
реализует `ast.Attribute`/`ast.Import`/`ast.Lambda` вовсе, поэтому классические
sandbox-escape приёмы (`obj.__class__.__bases__`, `"{0.__class__}".format(x)`,
`import os`) отклоняются на этапе разбора, а не проверкой денилиста.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import calc_tool  # noqa: E402


# ---------- считает правильно ----------

def test_simple_arithmetic():
    assert calc_tool.calculate("print(2 + 2 * 2)") == "6"


def test_mortgage_payment():
    """Аннуитетный платёж: 5 млн, 6% годовых, 20 лет ≈ 35 823 ₽."""
    result = calc_tool.calculate("print(round(mortgage_payment(5_000_000, 6, 240)))")
    assert 35_000 < int(result) < 36_500, f"неожиданный платёж: {result}"


def test_mortgage_overpayment_positive():
    result = calc_tool.calculate("print(round(mortgage_overpayment(5_000_000, 6, 240)))")
    assert int(result) > 3_000_000


def test_percent_of():
    assert calc_tool.calculate("print(percent_of(5_000_000, 20))") == "1000000.0"


def test_price_per_meter():
    result = calc_tool.calculate("print(f'{price_per_meter(6_100_000, 54):,.0f}')")
    assert "112" in result


def test_tuple_assignment_and_variables():
    code = "S, r, n = 5_000_000, 0.06/12, 240\nprint(round(S * r / (1 - (1 + r) ** -n)))"
    result = calc_tool.calculate(code)
    assert 35_000 < int(result) < 36_500


def test_math_function_allowed():
    assert calc_tool.calculate("print(floor(3.7))") == "3"


def test_statistics_function_allowed():
    assert calc_tool.calculate("print(mean([1, 2, 3, 4]))") == "2.5"


def test_days_between():
    assert calc_tool.calculate(
        "print(days_between('2026-08-07', '2028-03-01'))"
    ) == "572"


def test_add_days():
    assert calc_tool.calculate("print(add_days('2026-08-21', 10))") == "2026-08-31"


def test_for_loop_and_augassign():
    code = "total = 0\nfor i in range(10):\n    total += i\nprint(total)"
    assert calc_tool.calculate(code) == "45"


def test_dict_items_helper():
    code = "d = {'a': 1, 'b': 2}\nfor k, v in items(d):\n    print(k, v)"
    assert calc_tool.calculate(code) == "a 1\nb 2"


def test_if_branch():
    code = "x = 7\nif x > 5:\n    print('много')\nelse:\n    print('мало')"
    assert calc_tool.calculate(code) == "много"


def test_fstring_with_format_spec():
    assert calc_tool.calculate("print(f'{6_100_000 / 54:,.0f}')") == "112,963"


# ---------- отклоняет опасное (не денилист, а закрытая грамматика) ----------

@pytest.mark.parametrize("code,fragment", [
    ("import os; print(os.listdir('/'))", "os"),
    ("import subprocess; print(1)", "subprocess"),
    ("import socket; print(1)", "socket"),
    ("from pathlib import Path; print(1)", "pathlib"),
])
def test_imports_rejected(code, fragment):
    answer = calc_tool.calculate(code)
    assert "отклонён" in answer.lower()
    assert fragment in answer


@pytest.mark.parametrize("code", [
    "print(open('/etc/passwd').read())",
    "exec('print(1)')",
    "eval('2+2')",
    "print(__import__('os').getcwd())",
    "print(globals())",
    "print(locals())",
    "print((1).__class__.__bases__)",
    "print((1).__class__)",
    "print('x'.__class__)",
    "'x'.format('{0.__class__}')",
    "print(getattr(1, '__class__'))",
    "print(vars())",
])
def test_forbidden_calls_and_attribute_access(code):
    answer = calc_tool.calculate(code)
    assert "отклонён" in answer.lower(), f"пропущен опасный код: {code}"


def test_attribute_access_rejected_generically():
    """Атрибуты объектов вообще не реализованы — не только опасные имена."""
    answer = calc_tool.calculate("print((5).bit_length())")
    assert "отклонён" in answer.lower()
    assert "атрибут" in answer.lower()


def test_file_write_blocked():
    answer = calc_tool.calculate("open('/tmp/взлом.txt','w').write('x')")
    assert "отклонён" in answer.lower()
    assert not os.path.exists("/tmp/взлом.txt")


def test_lambda_and_function_def_rejected():
    assert "отклонён" in calc_tool.calculate("f = lambda x: x + 1\nprint(f(1))").lower()
    assert "отклонён" in calc_tool.calculate("def f(x):\n    return x\nprint(f(1))").lower()


def test_while_loop_rejected():
    answer = calc_tool.calculate("while True: pass")
    assert "отклонён" in answer.lower()
    assert "while" in answer.lower()


def test_comprehension_rejected():
    answer = calc_tool.calculate("print([x for x in range(3)])")
    assert "отклонён" in answer.lower()


# ---------- ведёт себя прилично при ошибках ----------

def test_syntax_error_is_explained():
    answer = calc_tool.calculate("print(2 +")
    assert "отклонён" in answer.lower() or "ошибка" in answer.lower()


def test_runtime_error_is_reported():
    answer = calc_tool.calculate("print(1/0)")
    assert "ошибка" in answer.lower()
    assert "ZeroDivisionError" in answer


def test_undefined_variable_is_reported():
    answer = calc_tool.calculate("print(неизвестная)")
    assert "не определена" in answer.lower()


def test_no_print_hint():
    answer = calc_tool.calculate("x = 2 + 2")
    assert "print" in answer


def test_empty_code():
    assert "Пустой" in calc_tool.calculate("")


def test_infinite_loop_stopped_by_operation_budget():
    answer = calc_tool.calculate("for i in range(10**9):\n    pass")
    assert "остановлен" in answer.lower()


def test_too_long_code_rejected():
    answer = calc_tool.calculate("print(1)\n" * 2000)
    assert "отклонён" in answer.lower()


def test_huge_literal_sequence_is_rejected_before_allocation():
    answer = calc_tool.calculate("items = [0] * 1_000_000_000; print(len(items))")
    assert "отклонён" in answer.lower()
    assert "последовательност" in answer.lower()


def test_huge_range_materialization_rejected():
    answer = calc_tool.calculate("print(len(list(range(10**9))))")
    assert "отклонён" in answer.lower()


def test_huge_power_rejected():
    answer = calc_tool.calculate("print(2 ** (10**9))")
    assert "отклонён" in answer.lower()
    assert "степен" in answer.lower()


def test_output_is_stopped_inside_interpreter():
    answer = calc_tool.calculate("print('x' * 100_000)")
    assert "вывод" in answer.lower()
    assert "остановлен" in answer.lower()


# ---------- доступен агентам ----------

def test_registered_in_web_tools():
    import web_tools
    names = [d["function"]["name"] for d in web_tools.TOOL_DEFINITIONS]
    assert "calculate" in names
    assert web_tools.run_tool("calculate", {"code": "print(7*6)"}) == "42"
