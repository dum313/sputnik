"""Один и тот же дедлайн в таблице и контексте, независимо от timezone браузера."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


def test_same_day_deadline_is_overdue_in_krasnoyarsk():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node нужен для проверки исполняемого JavaScript")
    source = (Path(__file__).resolve().parents[1] / "interface/assets/productivity-shell.js").read_text()
    start = source.index("  function задачаПросрочена(")
    end = source.index("\n  const money", start)
    script = '''const text = value=>String(value??'').trim();
const datePart = value=>text(value).match(/^\\d{4}-\\d{2}-\\d{2}/)?.[0]||'';
''' + source[start:end] + '''
const now=new Date('2026-10-15T04:00:30Z');
console.log(JSON.stringify([
  задачаПросрочена({due:'2026-10-15 08:30'},now),
  задачаПросрочена({due:'2026-10-15 11:00'},now),
  задачаПросрочена({due:'2026-10-15 18:00'},now),
  задачаПросрочена({due:'2026-10-15'},now),
  задачаПросрочена({due:'2026-10-14'},now),
  задачаПросрочена({due:'2026-10-14',done:true},now),
  задачаПросрочена({due:''},now)
]));'''
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [True, True, False, False, True, False, False]


def test_task_date_label_preserves_calendar_day_in_western_browser(monkeypatch):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node нужен для проверки исполняемого JavaScript")
    source = (Path(__file__).resolve().parents[1] / "interface/assets/productivity-shell.js").read_text()
    start = source.index("  const formatDate =")
    end = source.index("  function el(", start)
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    script = "const text = String;\n" + source[start:end] + """
console.log(JSON.stringify([formatDate('2030-01-01'), formatDate('2030-01-01 00:15')]));
"""
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, timeout=10)
    day, timed = json.loads(result.stdout)
    assert day.startswith("01 ") and "2030" in day
    assert timed.startswith("01 ") and "00:15" in timed


def test_finance_form_preserves_decimal_comma_and_rejects_junk():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node нужен для проверки исполняемого JavaScript")
    source = (Path(__file__).resolve().parents[1] / "interface/index.html").read_text()
    start = source.index("      function суммаИзПоля(")
    end = source.index("\n      function loadFin", start)
    script = source[start:end] + '''
const values=['1 234,56','1234.56','12abc','NaN','-1','', '1,2,3'];
console.log(JSON.stringify(values.map(value=>{try{return суммаИзПоля(value);}catch(error){return null;}})));
'''
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [1234.56, 1234.56, None, None, None, None, None]


def test_failed_day_source_never_claims_no_tasks():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node нужен для проверки исполняемого JavaScript")
    source = (Path(__file__).resolve().parents[1] / "interface/assets/productivity-shell.js").read_text()
    start = source.index("  function пустойПланДня(")
    end = source.index("\n  const money", start)
    script = source[start:end] + '''
console.log(JSON.stringify([
  пустойПланДня(false,true,false,false),
  пустойПланДня(true,true,false,false),
  пустойПланДня(true,true,false,true),
  пустойПланДня(true,true,true,true),
  пустойПланДня(true,true,true,false)
]));'''
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, timeout=10)
    values = json.loads(result.stdout)
    assert values[0] == "Проверяю задачи и календарь…"
    assert "не подтверждено" in values[1] and "нет" not in values[1]
    assert "недоступны" in values[2] and "нет" not in values[2]
    assert values[3] == "Задач на сегодня нет; календарь сейчас недоступен."
    assert values[4] == "На сегодня нет задач и событий календаря."
