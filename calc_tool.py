# -*- coding: utf-8 -*-
"""
Точные вычисления вместо арифметики «на глаз».

Языковые модели считают плохо: 9-миллиардная спокойно ошибётся в проценте
по ипотеке или в сумме за метры. Здесь модель пишет короткий расчёт на
ограниченном подмножестве Python, а исполняет его собственный интерпретатор
этого модуля — не `exec`/`eval` настоящего Python.

Что можно: арифметика, переменные, if/for, списки/словари, f-строки, готовые
функции math/statistics, ипотека/проценты/цена за метр, разница дат.
Чего нельзя: импортировать модули, обращаться к атрибутам объектов (`x.y`),
определять функции/классы — то есть ровно то, через что классически ломают
песочницы на denylist+exec (например `"{0.__class__...}".format(obj)`).

Почему не denylist поверх exec (как было раньше): любой список запрещённых
имён/атрибутов конечен, а способов дотянуться до `__builtins__` через связку
живых объектов — нет. Здесь список типов узлов AST, которые интерпретатор
вообще умеет выполнять, — конечен и закрыт: `ast.Attribute` и `ast.Import`
не реализованы вовсе, а не «запрещены проверкой» — значит, обойти их
исполнение нечем в принципе, а не «мы не придумали, как».

Защита (несколько независимых слоёв):
- сам интерпретатор не вызывает exec/eval/compile и не открывает getattr —
  доступны только явно зарегистрированные функции и разрешённые узлы AST;
- бюджет операций и стенных часов внутри интерпретатора останавливает любой
  цикл без реального системного таймаута;
- расчёт всё равно исполняется в отдельном процессе с минимальным `env`,
  RLIMIT на CPU/память/файлы и жёстким таймаутом — если в самом интерпретаторе
  есть баг, второй процесс просто убьют, а Джарвису всё равно.
"""

import ast
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict

import logger as log_module
import utils

TIMEOUT_SECONDS = float(os.environ.get("CALC_TIMEOUT", "10"))
MAX_CODE_LENGTH = 4000
MAX_OUTPUT_LENGTH = 4000
MAX_CAPTURE_LENGTH = 20_000
MAX_MEMORY_BYTES = int(os.environ.get("CALC_MAX_MEMORY_MB", "512")) * 1024 * 1024
MAX_SEQUENCE_ITEMS = 100_000
MAX_OPERATIONS = 300_000  # бюджет шагов интерпретатора — останавливает любой цикл
MAX_POW_EXPONENT = 4096   # степень больше — почти наверняка не расчёт, а бомба

_PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


class UnsafeCode(ValueError):
    """Код просит то, чего этот интерпретатор не умеет/не даёт делать."""


class CalcRuntimeError(RuntimeError):
    """Ошибка во время самого расчёта (не в разрешённости кода)."""


class _BudgetExceeded(RuntimeError):
    """Превышен бюджет операций, времени или объёма вывода."""


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


# ---------- разрешённые типы значений и операций ----------

_SAFE_VALUE_TYPES = (int, float, str, bool, type(None), list, tuple, dict, set, range)


def _check_value_type(value: Any) -> Any:
    if not isinstance(value, _SAFE_VALUE_TYPES):
        raise UnsafeCode(f"Значение типа «{type(value).__name__}» здесь не поддерживается.")
    return value


def _guard_repeat_size(seq_len: int, times: int) -> None:
    if times < 0:
        times = 0
    if seq_len * max(times, 1) > MAX_SEQUENCE_ITEMS and seq_len * times > MAX_SEQUENCE_ITEMS:
        raise UnsafeCode(
            f"Создание последовательности длиннее {MAX_SEQUENCE_ITEMS} элементов запрещено."
        )


def _guard_pow(base: Any, exp: Any) -> None:
    if isinstance(exp, (int, float)) and abs(exp) > MAX_POW_EXPONENT:
        raise UnsafeCode(f"Степень больше {MAX_POW_EXPONENT} запрещена.")
    if isinstance(base, (int, float)) and isinstance(exp, (int, float)):
        if abs(base) > 1 and abs(exp) > MAX_POW_EXPONENT:
            raise UnsafeCode(f"Степень больше {MAX_POW_EXPONENT} запрещена.")


def _guard_iterable_len(value: Any, what: str) -> Any:
    if isinstance(value, range) and len(value) > MAX_SEQUENCE_ITEMS:
        raise UnsafeCode(f"{what}: последовательность длиннее {MAX_SEQUENCE_ITEMS} элементов.")
    return value


# ---------- типизированные доменные функции (вместо общего Python) ----------

def _mortgage_payment(principal: float, annual_rate_percent: float, months: int) -> float:
    months = int(months)
    if months <= 0:
        raise CalcRuntimeError("mortgage_payment: months должен быть больше 0")
    r = float(annual_rate_percent) / 100 / 12
    if r == 0:
        return float(principal) / months
    return float(principal) * r / (1 - (1 + r) ** (-months))


def _mortgage_overpayment(principal: float, annual_rate_percent: float, months: int) -> float:
    payment = _mortgage_payment(principal, annual_rate_percent, months)
    return payment * int(months) - float(principal)


def _percent_of(value: float, percent: float) -> float:
    return float(value) * float(percent) / 100


def _price_per_meter(total_price: float, area: float) -> float:
    if float(area) == 0:
        raise CalcRuntimeError("price_per_meter: area не может быть 0")
    return float(total_price) / float(area)


def _parse_iso_date(value: str):
    import datetime
    if not isinstance(value, str):
        raise CalcRuntimeError("дата должна быть строкой в формате ГГГГ-ММ-ДД")
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise CalcRuntimeError(f"«{value}» — не дата в формате ГГГГ-ММ-ДД")


def _days_between(date1: str, date2: str) -> int:
    d1, d2 = _parse_iso_date(date1), _parse_iso_date(date2)
    return (d2 - d1).days


def _add_days(date_str: str, days: int) -> str:
    import datetime
    d = _parse_iso_date(date_str)
    return (d + datetime.timedelta(days=int(days))).isoformat()


def _today() -> str:
    return utils.krasnoyarsk_now().date().isoformat()


_WEEKDAYS_RU = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


def _weekday_name(date_str: str) -> str:
    return _WEEKDAYS_RU[_parse_iso_date(date_str).weekday()]


def _items(d: Any):
    if not isinstance(d, dict):
        raise CalcRuntimeError("items() принимает словарь")
    return list(d.items())


def _keys(d: Any):
    if not isinstance(d, dict):
        raise CalcRuntimeError("keys() принимает словарь")
    return list(d.keys())


def _values(d: Any):
    if not isinstance(d, dict):
        raise CalcRuntimeError("values() принимает словарь")
    return list(d.values())


def _guarded_factorial(n: Any) -> int:
    n = int(n)
    if n < 0 or n > 10_000:
        raise UnsafeCode("factorial: аргумент должен быть от 0 до 10000")
    return math.factorial(n)


def _guarded_comb(n: Any, k: Any) -> int:
    n = int(n)
    if n < 0 or n > 10_000:
        raise UnsafeCode("comb: n должен быть от 0 до 10000")
    return math.comb(n, int(k))


def _guarded_pow_builtin(base: Any, exp: Any, mod: Any = None) -> Any:
    _guard_pow(base, exp)
    return pow(base, exp) if mod is None else pow(base, exp, mod)


def _guarded_list(iterable: Any = ()):
    return list(_guard_iterable_len(iterable, "list"))


def _guarded_tuple(iterable: Any = ()):
    return tuple(_guard_iterable_len(iterable, "tuple"))


def _guarded_set(iterable: Any = ()):
    return set(_guard_iterable_len(iterable, "set"))


def _guarded_dict(*args, **kwargs):
    if args and isinstance(args[0], (range,)):
        _guard_iterable_len(args[0], "dict")
    return dict(*args, **kwargs)


def _guarded_sorted(iterable: Any, reverse: bool = False):
    return sorted(_guard_iterable_len(iterable, "sorted"), reverse=bool(reverse))


ALLOWED_FUNCTIONS: Dict[str, Any] = {
    # math
    "floor": math.floor, "ceil": math.ceil, "sqrt": math.sqrt,
    "log": math.log, "log10": math.log10, "log2": math.log2, "exp": math.exp,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "hypot": math.hypot,
    "gcd": math.gcd, "trunc": math.trunc, "fmod": math.fmod,
    "isnan": math.isnan, "isinf": math.isinf,
    "factorial": _guarded_factorial,
    "comb": _guarded_comb,
    "perm": lambda n, k=None: math.perm(int(n)) if k is None else math.perm(int(n), int(k)),
    # статистика
    "mean": statistics.mean, "median": statistics.median,
    "median_low": statistics.median_low, "median_high": statistics.median_high,
    "mode": statistics.mode, "stdev": statistics.stdev, "pstdev": statistics.pstdev,
    "variance": statistics.variance, "pvariance": statistics.pvariance,
    "fmean": statistics.fmean,
    # встроенные
    "round": round, "abs": abs, "min": min, "max": max, "sum": sum, "len": len,
    "pow": _guarded_pow_builtin, "divmod": divmod,
    "int": int, "float": float, "str": str, "bool": bool,
    "list": _guarded_list, "tuple": _guarded_tuple, "dict": _guarded_dict, "set": _guarded_set,
    "sorted": _guarded_sorted, "reversed": lambda x: list(reversed(x)),
    "enumerate": lambda x, start=0: list(enumerate(x, start=start)),
    "zip": lambda *xs: list(zip(*xs)),
    "all": all, "any": any, "range": range,
    "items": _items, "keys": _keys, "values": _values,
    # доменные
    "mortgage_payment": _mortgage_payment,
    "mortgage_overpayment": _mortgage_overpayment,
    "percent_of": _percent_of,
    "price_per_meter": _price_per_meter,
    "days_between": _days_between,
    "add_days": _add_days,
    "today": _today,
    "weekday_name": _weekday_name,
}

ALLOWED_CONSTANTS: Dict[str, Any] = {
    "pi": math.pi, "e": math.e, "tau": math.tau,
}

# Узлы AST, которые интерпретатор умеет исполнять. Всё остальное —
# `ast.Import`, `ast.Attribute`, `ast.Lambda`, `ast.FunctionDef` и т. д. —
# просто не реализовано: обойти нечем, а не «запрещено проверкой».
_ALLOWED_STMT = (
    ast.Expr, ast.Assign, ast.AugAssign, ast.If, ast.For, ast.Pass,
    ast.Break, ast.Continue,
)
_ALLOWED_EXPR = (
    ast.Constant, ast.Name, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare,
    ast.Call, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Subscript,
    ast.Slice, ast.IfExp, ast.JoinedStr, ast.FormattedValue, ast.Load,
    ast.Store,
)


def _validate(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Module):
            continue
        if isinstance(node, _ALLOWED_STMT) or isinstance(node, _ALLOWED_EXPR):
            continue
        if isinstance(node, (ast.operator, ast.unaryop, ast.boolop, ast.cmpop)):
            continue
        if isinstance(node, ast.keyword):
            if node.arg is None:
                raise UnsafeCode("Распаковка **kwargs не поддерживается.")
            continue
        if isinstance(node, ast.Import):
            names = ", ".join(f"«{a.name}»" for a in node.names)
            raise UnsafeCode(f"Импорт модулей не поддерживается (запрошено: {names}).")
        if isinstance(node, ast.ImportFrom):
            raise UnsafeCode(f"Импорт модулей не поддерживается (запрошено: «{node.module}»).")
        if isinstance(node, ast.Attribute):
            raise UnsafeCode(
                f"Обращение к атрибутам объектов (`.{node.attr}`) не поддерживается. "
                "Используй готовые функции вместо методов объектов."
            )
        if isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            raise UnsafeCode("Определение функций/классов не поддерживается.")
        if isinstance(node, ast.While):
            raise UnsafeCode("`while` не поддерживается — используй `for i in range(...)`.")
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            raise UnsafeCode("Генераторы/comprehension не поддерживаются — используй `for`.")
        if isinstance(node, ast.Starred):
            raise UnsafeCode("`*args`/`*seq` в этой позиции не поддерживается.")
        if isinstance(node, ast.NamedExpr):
            raise UnsafeCode("`:=` не поддерживается.")
        raise UnsafeCode(f"Конструкция «{type(node).__name__}» не поддерживается.")


class _Interpreter:
    """Тот самый tree-walking интерпретатор: реальный `exec`/`eval` нигде не вызывается."""

    def __init__(self, deadline: float):
        self.ns: Dict[str, Any] = dict(ALLOWED_CONSTANTS)
        self.output: list = []
        self.output_len = 0
        self.ops = 0
        self.deadline = deadline

    # ---------- бюджет ----------

    def _tick(self) -> None:
        self.ops += 1
        if self.ops > MAX_OPERATIONS:
            raise _BudgetExceeded("операций")
        if self.ops % 2000 == 0 and time.monotonic() > self.deadline:
            raise _BudgetExceeded("времени")

    def _write(self, text: str) -> None:
        self.output_len += len(text)
        if self.output_len > MAX_CAPTURE_LENGTH:
            raise _BudgetExceeded("вывода")
        self.output.append(text)

    # ---------- операторы ----------

    def run(self, tree: ast.Module) -> None:
        self.exec_body(tree.body)

    def exec_body(self, stmts) -> None:
        for stmt in stmts:
            self.exec_stmt(stmt)

    def exec_stmt(self, node) -> None:
        self._tick()
        if isinstance(node, ast.Expr):
            self.eval_expr(node.value)
        elif isinstance(node, ast.Pass):
            return
        elif isinstance(node, ast.Break):
            raise _Break()
        elif isinstance(node, ast.Continue):
            raise _Continue()
        elif isinstance(node, ast.Assign):
            value = self.eval_expr(node.value)
            for target in node.targets:
                self._assign(target, value)
        elif isinstance(node, ast.AugAssign):
            if not isinstance(node.target, ast.Name):
                raise UnsafeCode("Составное присваивание допускается только для переменных.")
            current = self.ns.get(node.target.id)
            if current is None and node.target.id not in self.ns:
                raise CalcRuntimeError(f"Переменная «{node.target.id}» не определена.")
            rhs = self.eval_expr(node.value)
            self.ns[node.target.id] = self._binop(current, node.op, rhs)
        elif isinstance(node, ast.If):
            if self._truthy(self.eval_expr(node.test)):
                self.exec_body(node.body)
            else:
                self.exec_body(node.orelse)
        elif isinstance(node, ast.For):
            self._exec_for(node)
        else:
            raise UnsafeCode(f"Конструкция «{type(node).__name__}» не поддерживается.")

    def _exec_for(self, node: ast.For) -> None:
        iterable = self.eval_expr(node.iter)
        if isinstance(iterable, dict):
            iterable = list(iterable.keys())
        if not isinstance(iterable, (list, tuple, set, str, range)):
            raise UnsafeCode(f"Перебор значения типа «{type(iterable).__name__}» не поддерживается.")
        for item in iterable:
            self._tick()
            self._assign(node.target, item)
            try:
                self.exec_body(node.body)
            except _Continue:
                continue
            except _Break:
                break

    def _assign(self, target, value) -> None:
        if isinstance(target, ast.Name):
            self.ns[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            values = list(value)
            if len(values) != len(target.elts):
                raise CalcRuntimeError("Число переменных не совпадает с числом значений.")
            for sub_target, sub_value in zip(target.elts, values):
                self._assign(sub_target, sub_value)
        elif isinstance(target, ast.Subscript):
            obj = self.eval_expr(target.value)
            key = self._eval_slice_or_index(target.slice)
            if not isinstance(obj, (list, dict)):
                raise UnsafeCode("Присваивание по индексу поддерживается только для списков и словарей.")
            obj[key] = value
        else:
            raise UnsafeCode("Такая цель присваивания не поддерживается.")

    @staticmethod
    def _truthy(value: Any) -> bool:
        return bool(value)

    # ---------- выражения ----------

    def eval_expr(self, node) -> Any:
        self._tick()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, str, bool)) or node.value is None:
                return node.value
            raise UnsafeCode("Такой литерал не поддерживается.")
        if isinstance(node, ast.Name):
            if node.id in self.ns:
                return self.ns[node.id]
            if node.id in ALLOWED_FUNCTIONS:
                raise UnsafeCode(f"«{node.id}» — это функция, её нужно вызвать: {node.id}(...)")
            raise CalcRuntimeError(f"Переменная «{node.id}» не определена.")
        if isinstance(node, ast.BinOp):
            left = self.eval_expr(node.left)
            right = self.eval_expr(node.right)
            return self._binop(left, node.op, right)
        if isinstance(node, ast.UnaryOp):
            operand = self.eval_expr(node.operand)
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.Not):
                return not self._truthy(operand)
            raise UnsafeCode("Такой унарный оператор не поддерживается.")
        if isinstance(node, ast.BoolOp):
            values = node.values
            if isinstance(node.op, ast.And):
                result = True
                for v in values:
                    result = self.eval_expr(v)
                    if not self._truthy(result):
                        return result
                return result
            else:
                result = False
                for v in values:
                    result = self.eval_expr(v)
                    if self._truthy(result):
                        return result
                return result
        if isinstance(node, ast.Compare):
            left = self.eval_expr(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = self.eval_expr(comparator)
                if not self._compare(left, op, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            if self._truthy(self.eval_expr(node.test)):
                return self.eval_expr(node.body)
            return self.eval_expr(node.orelse)
        if isinstance(node, ast.List):
            return [self.eval_expr(e) for e in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(self.eval_expr(e) for e in node.elts)
        if isinstance(node, ast.Set):
            return {self.eval_expr(e) for e in node.elts}
        if isinstance(node, ast.Dict):
            return {self.eval_expr(k): self.eval_expr(v) for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.Subscript):
            obj = self.eval_expr(node.value)
            key = self._eval_slice_or_index(node.slice)
            if not isinstance(obj, (list, tuple, dict, str, range)):
                raise UnsafeCode(f"Индексирование значения типа «{type(obj).__name__}» не поддерживается.")
            try:
                return obj[key]
            except (KeyError, IndexError) as e:
                raise CalcRuntimeError(str(e)) from e
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.JoinedStr):
            return "".join(self._format_part(v) for v in node.values)
        raise UnsafeCode(f"Конструкция «{type(node).__name__}» не поддерживается.")

    def _format_part(self, node) -> str:
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.FormattedValue):
            value = self.eval_expr(node.value)
            if not isinstance(value, (int, float, str, bool, type(None))):
                raise UnsafeCode("В f-строке можно форматировать только числа/строки.")
            spec = ""
            if node.format_spec is not None:
                spec = self.eval_expr(node.format_spec)
            return format(value, spec)
        raise UnsafeCode("Неподдерживаемая часть f-строки.")

    def _eval_slice_or_index(self, node):
        if isinstance(node, ast.Slice):
            lower = self.eval_expr(node.lower) if node.lower is not None else None
            upper = self.eval_expr(node.upper) if node.upper is not None else None
            step = self.eval_expr(node.step) if node.step is not None else None
            return slice(lower, upper, step)
        return self.eval_expr(node)

    def _call(self, node: ast.Call) -> Any:
        if not isinstance(node.func, ast.Name):
            raise UnsafeCode("Вызывать можно только функции по имени (без `.метод()`).")
        name = node.func.id
        if name == "print":
            return self._builtin_print(node)
        if name not in ALLOWED_FUNCTIONS:
            raise UnsafeCode(f"Функция «{name}» не разрешена.")
        args = [self._eval_call_arg(a) for a in node.args]
        kwargs = {}
        for kw in node.keywords:
            kwargs[kw.arg] = self.eval_expr(kw.value)
        try:
            return ALLOWED_FUNCTIONS[name](*args, **kwargs)
        except UnsafeCode:
            raise
        except CalcRuntimeError:
            raise
        except _BudgetExceeded:
            raise
        except (TypeError, ValueError, ZeroDivisionError, OverflowError, KeyError, IndexError) as e:
            raise CalcRuntimeError(f"{type(e).__name__}: {e}") from e

    def _eval_call_arg(self, node):
        if isinstance(node, ast.Starred):
            raise UnsafeCode("`*seq` в вызове функции не поддерживается.")
        return self.eval_expr(node)

    def _builtin_print(self, node: ast.Call) -> None:
        args = [self._eval_call_arg(a) for a in node.args]
        sep = " "
        end = "\n"
        for kw in node.keywords:
            if kw.arg == "sep":
                sep = self.eval_expr(kw.value)
            elif kw.arg == "end":
                end = self.eval_expr(kw.value)
            else:
                raise UnsafeCode(f"print: параметр «{kw.arg}» не поддерживается.")
        text = sep.join(_safe_str(a) for a in args) + end
        self._write(text)
        return None

    def _binop(self, left: Any, op: ast.operator, right: Any) -> Any:
        try:
            if isinstance(op, ast.Add):
                return left + right
            if isinstance(op, ast.Sub):
                return left - right
            if isinstance(op, ast.Mult):
                if isinstance(left, (str, list, tuple)) and isinstance(right, int):
                    _guard_repeat_size(len(left), right)
                if isinstance(right, (str, list, tuple)) and isinstance(left, int):
                    _guard_repeat_size(len(right), left)
                return left * right
            if isinstance(op, ast.Div):
                return left / right
            if isinstance(op, ast.FloorDiv):
                return left // right
            if isinstance(op, ast.Mod):
                return left % right
            if isinstance(op, ast.Pow):
                _guard_pow(left, right)
                return left ** right
        except UnsafeCode:
            raise
        except (TypeError, ValueError, ZeroDivisionError, OverflowError) as e:
            raise CalcRuntimeError(f"{type(e).__name__}: {e}") from e
        raise UnsafeCode("Такой оператор не поддерживается.")

    @staticmethod
    def _compare(left: Any, op: ast.cmpop, right: Any) -> bool:
        if isinstance(op, ast.Eq):
            return left == right
        if isinstance(op, ast.NotEq):
            return left != right
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.GtE):
            return left >= right
        if isinstance(op, ast.In):
            return left in right
        if isinstance(op, ast.NotIn):
            return left not in right
        raise UnsafeCode("Такое сравнение не поддерживается.")


def _safe_str(value: Any) -> str:
    if not isinstance(value, _SAFE_VALUE_TYPES):
        raise UnsafeCode(f"Печать значения типа «{type(value).__name__}» не поддерживается.")
    return str(value)


def _execute(code: str) -> str:
    """Разобрать, проверить и исполнить код внутри интерпретатора. Без exec/eval."""
    code = (code or "").strip()
    if not code:
        return "Пустой код — нечего считать."
    if len(code) > MAX_CODE_LENGTH:
        return f"Расчёт отклонён: код длиннее {MAX_CODE_LENGTH} символов."

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as e:
        return f"Расчёт отклонён: Ошибка в коде: {e.msg} (строка {e.lineno})"
    except (RecursionError, ValueError) as e:
        return f"Расчёт отклонён: код слишком сложный ({e})."

    try:
        _validate(tree)
    except UnsafeCode as e:
        return f"Расчёт отклонён: {e}"

    interp = _Interpreter(deadline=time.monotonic() + TIMEOUT_SECONDS)
    try:
        interp.run(tree)
    except UnsafeCode as e:
        return f"Расчёт отклонён: {e}"
    except _BudgetExceeded as e:
        reason = str(e)
        if reason == "вывода":
            return f"Расчёт остановлен: вывод длиннее {MAX_CAPTURE_LENGTH} символов."
        if reason == "времени":
            return f"Расчёт длился дольше {TIMEOUT_SECONDS:.0f} секунд и был остановлен. Похоже на бесконечный цикл."
        return "Расчёт остановлен: превышен лимит операций. Похоже на слишком большой цикл."
    except CalcRuntimeError as e:
        return f"Ошибка в расчёте: {str(e)[:500]}"
    except RecursionError:
        return "Расчёт отклонён: код слишком сложный (глубокая рекурсия)."
    except (TypeError, ValueError, ZeroDivisionError, OverflowError, KeyError, IndexError) as e:
        return f"Ошибка в расчёте: {type(e).__name__}: {e}"

    output = "".join(interp.output).strip()
    if not output:
        return "Расчёт выполнен, но ничего не напечатано. Добавь print() с результатом."
    if len(output) > MAX_OUTPUT_LENGTH:
        output = output[:MAX_OUTPUT_LENGTH] + "\n… (вывод обрезан)"
    return output


_RUNNER = f'''
import sys, os
sys.path.insert(0, {_PROJECT_ROOT!r})
try:
    import resource
    memory = int(os.environ.get("JARVIS_CALC_MEMORY_BYTES", "0"))
    cpu = max(1, int(os.environ.get("JARVIS_CALC_CPU_SECONDS", "1")))
    for limit_name, value in (
        ("RLIMIT_CPU", cpu),
        ("RLIMIT_AS", memory),
        ("RLIMIT_DATA", memory),
        ("RLIMIT_FSIZE", 1024 * 1024),
    ):
        limit = getattr(resource, limit_name, None)
        if limit is None or value <= 0:
            continue
        try:
            _soft, hard = resource.getrlimit(limit)
            finite_hard = hard if hard != resource.RLIM_INFINITY else value
            target = min(value, finite_hard)
            resource.setrlimit(limit, (target, target))
        except (OSError, ValueError):
            pass
except ImportError:
    pass

import calc_tool as _m
src = sys.stdin.read()
sys.stdout.write(_m._execute(src))
'''


def calculate(code: str) -> str:
    """Выполнить расчёт в изолированном процессе и вернуть напечатанное.

    Модель должна печатать результат через print().
    """
    code = (code or "").strip()
    if not code:
        return "Пустой код — нечего считать."
    if len(code) > MAX_CODE_LENGTH:
        return f"Расчёт отклонён: код длиннее {MAX_CODE_LENGTH} символов."

    runner_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False,
                                         encoding="utf-8") as f:
            f.write(_RUNNER)
            runner_path = f.name

        env = {"PATH": "/usr/bin:/bin", "LANG": "ru_RU.UTF-8",
               "PYTHONIOENCODING": "utf-8",
               "JARVIS_CALC_MEMORY_BYTES": str(MAX_MEMORY_BYTES),
               "JARVIS_CALC_CPU_SECONDS": str(max(1, math.ceil(TIMEOUT_SECONDS))),
               "JARVIS_CALC_OUTPUT_CHARS": str(MAX_CAPTURE_LENGTH)}
        proc = subprocess.run(
            [sys.executable, "-S", runner_path],
            input=code, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS + 2, env=env,
            cwd=tempfile.gettempdir(),
        )
    except subprocess.TimeoutExpired:
        return (f"Расчёт длился дольше {TIMEOUT_SECONDS:.0f} секунд и был "
                f"остановлен. Похоже на бесконечный цикл.")
    except Exception as e:
        log_module.log_error(f"Ошибка расчёта: {e}")
        return f"Не удалось выполнить расчёт: {e}"
    finally:
        if runner_path:
            try:
                os.unlink(runner_path)
            except OSError:
                pass

    if proc.returncode != 0 and not (proc.stdout or "").strip():
        stderr = (proc.stderr or "").strip()
        log_module.log_info(f"Расчёт: дочерний процесс завершился с кодом {proc.returncode}")
        if "MemoryError" in stderr or proc.returncode in (-9, 137):
            return "Расчёт остановлен: превышен лимит памяти или времени."
        return "Расчёт остановлен: превышен лимит времени или памяти."

    output = (proc.stdout or "").strip()
    if not output:
        return "Расчёт выполнен, но ничего не напечатано. Добавь print() с результатом."
    log_module.log_info(f"Расчёт выполнен: {len(output)} символов результата")
    return output


# Описание инструмента для модели
TOOL_DEFINITION: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "calculate",
        "description": (
            "Точный расчёт на ограниченном Python (без импортов и без методов "
            "объектов вида x.y — только вызовы функций). Используй ВСЕГДА, "
            "когда нужны числа: ипотечный платёж, переплата, стоимость метра, "
            "скидка, проценты, разница дат. Не считай в уме — ошибёшься. "
            "Обязательно печатай результат через print(). "
            "Доступны: floor/ceil/sqrt/log/exp/sin/cos/tan/gcd/factorial, "
            "mean/median/stdev/variance, round/abs/min/max/sum/len/sorted, "
            "mortgage_payment(тело, ставка%, месяцы), "
            "mortgage_overpayment(тело, ставка%, месяцы), "
            "percent_of(значение, процент), price_per_meter(цена, площадь), "
            "days_between('2026-01-01','2026-06-01'), add_days(дата, n), "
            "today(), weekday_name(дата). "
            "Пример: print(f'Платёж: {mortgage_payment(5_000_000, 6, 240):,.0f} ₽')"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Код с print() в конце, без import и без x.метод()",
                }
            },
            "required": ["code"],
        },
    },
}
