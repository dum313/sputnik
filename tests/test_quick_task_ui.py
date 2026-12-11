"""Пустая форма, повторный Enter и повторная попытка после ошибки записи."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Для проверки JavaScript нужен Node")
def test_quick_task_submit_focus_retry_and_double_enter():
    shell = (Path(__file__).parents[1] / "interface/assets/productivity-shell.js").read_text()
    start = shell.index("  function quickTaskForm(")
    end = shell.index("\n  }\n", start) + len("\n  }\n")
    script = r"""
const assert = require("node:assert/strict");
const document = { activeElement: null };
const задачаПросрочена = ({due}) => due.startsWith("2030-01-10");
const el = (tag, css, textContent = "") => ({
  tag, textContent, isConnected: true, className: css, children: [], events: {}, dataset: {}, value: "", validity: { valid: true },
  append(...children) { this.children.push(...children); },
  setAttribute(name, value) { this[name] = value; },
  addEventListener(name, fn) { this.events[name] = fn; },
  focus() { document.activeElement = this; },
});
const button = (label, handler) => {
  const node = el("button", "", label);
  node.addEventListener("click", handler);
  return node;
};
let writes = 0, saved = 0, resolveWrite, rejectWrite, nextPreview;
const attempts = [];
const window = {
  crypto: require("node:crypto"),
  dispatchEvent() {},
  JarvisAPI: {
    invalidate() {},
    requestJSON(url, {body}) {
      if (url === "/api/tasks/preview") {
        return nextPreview || Promise.resolve({text: JSON.parse(body).text, due: null, clarification: ""});
      }
      assert.equal(url, "/api/tasks");
      const payload = JSON.parse(body);
      assert.equal(payload.due, "");
      assert.ok(payload.request_id);
      attempts.push(payload);
      writes++;
      return new Promise((resolve, reject) => { resolveWrite = resolve; rejectWrite = reject; });
    }
  }
};
class CustomEvent { constructor(type, detail) {} }
const tick = () => new Promise(resolve => setImmediate(resolve));
""" + shell[start:end] + r"""
(async () => {
  const form = quickTaskForm(() => { saved++; });
  const [, line, , , , message] = form.children;
  const [input, submit] = line.children;
  const enter = () => form.events.submit({ preventDefault() {} });
  assert.equal(submit.textContent, "Добавить задачу");
  await enter();
  assert.equal(writes, 0);
  assert.equal(document.activeElement, input);
  assert.match(message.textContent, /Введите название/);

  input.value = "Проверить макет";
  input.events.input();
  assert.equal(submit.textContent, "Сохранить");
  const first = enter();
  await tick();
  assert.equal(submit.disabled, true);
  await enter();
  assert.equal(writes, 1);
  rejectWrite(new Error("503"));
  await first;
  assert.match(message.textContent, /Не удалось сохранить/);
  assert.equal(input.value, "Проверить макет");
  assert.equal(submit.disabled, false);
  const retry = enter();
  await tick();
  assert.equal(attempts[1].request_id, attempts[0].request_id);
  resolveWrite({ok: true, entry: {id: 17}});
  await retry;
  assert.equal(writes, 2);
  assert.equal(saved, 1);
  assert.equal(input.value, "");
  assert.equal(submit.textContent, "Добавить задачу");
  assert.match(message.textContent, /Задача добавлена/);
  input.value = "Проверить макет";
  input.events.input();
  const nextTask = enter();
  await tick();
  assert.notEqual(attempts[2].request_id, attempts[1].request_id);
  rejectWrite(new Error("503"));
  await nextTask;
  input.value = "Проверить новый макет";
  input.events.input();
  const edited = enter();
  await tick();
  assert.notEqual(attempts[3].request_id, attempts[2].request_id);
  resolveWrite({ok: true, entry: {id: 18}});
  await edited;

  input.value = "Сверить отчёт завтра в 10";
  input.events.input();
  nextPreview = Promise.resolve({text: "Сверить отчёт", due: "2030-01-10 10:00", clarification: ""});
  await enter();
  assert.match(form.children[2].textContent, /срок уже прошёл/);
  const [edit, remove] = form.children[3].children;
  const [dateField, timeField] = form.children[4].children;
  edit.events.click();
  dateField.children[0].value = "2030-01-11";
  dateField.children[0].events.input();
  assert.equal(input.value, "Сверить отчёт 2030-01-11 10:00");
  timeField.children[0].value = "";
  timeField.children[0].events.input();
  assert.equal(input.value, "Сверить отчёт 2030-01-11");
  remove.events.click();
  assert.equal(input.value, "Сверить отчёт");

  let resolvePreview;
  nextPreview = new Promise(resolve => { resolvePreview = resolve; });
  input.value = "Записать дату";
  input.events.input();
  const leaving = enter();
  form.isConnected = false;
  resolvePreview({text: input.value, due: null, clarification: ""});
  await leaving;
  assert.equal(writes, 4);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([shutil.which("node"), "-e", script], check=True, timeout=10)
