from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node нужен для проверки JavaScript")
def test_local_model_panel_detects_and_saves_only_explicit_selection():
    source = (Path(__file__).parents[1] / "interface/assets/productivity-shell.js").read_text()
    start = source.index("  function localModelPanel(")
    end = source.index("\n  }", start) + len("\n  }")
    script = r"""
const assert = require('node:assert/strict');

class Element {
  constructor(tag, label = '') {
    this.tag = tag;
    this.textContent = label;
    this.children = [];
    this.value = '';
    this.dataset = {};
    this.events = {};
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, action) { this.events[name] = action; }
  click() { if (!this.disabled) return this.events.click(); }
}
const el = (tag, style, label) => new Element(tag, label);
const text = value => String(value ?? '').trim();
const list = value => Array.isArray(value) ? value : [];
const button = (label, onClick) => {
  const node = el('button', '', label);
  node.addEventListener('click', onClick);
  return node;
};
const openLegacy = name => assert.equal(name, 'chat');
const section = () => {
  const node = el('section'), actions = el('div'), body = el('div');
  node.append(actions, body);
  return { node, actions, body };
};
const snapshots = [];
const reads = [];
const writes = [];
let completeSave;
const readJSON = (url, options) => {
  reads.push({ url, options });
  return Promise.resolve(snapshots.shift());
};
const window = { JarvisAPI: { requestJSON(url, options) {
  writes.push({ url, options });
  return new Promise(resolve => { completeSave = resolve; });
} } };
const tick = () => new Promise(resolve => setImmediate(resolve));
""" + source[start:end] + r"""
(async () => {
  snapshots.push({ ok: true, status: 'unavailable', options: [] });
  const panel = localModelPanel(() => true);
  const [actions, body] = panel.children;
  const [message, picker] = body.children;
  const [field, detail, hints, buttons] = picker.children;
  const [chat, toggle] = actions.children;
  const [save, reload] = buttons.children;
  const [, select] = field.children;
  assert.equal(message.role, 'status');
  assert.equal(message.textContent, 'Ищу модели…');
  assert.equal(toggle.textContent, 'Выбрать модель');
  assert.equal(picker.hidden, true);
  await tick();
  assert.equal(message.textContent, 'Модели не найдены.');
  assert.equal(field.hidden, true);
  chat.click();
  toggle.click();
  assert.equal(toggle['aria-expanded'], 'true');
  assert.equal(picker.hidden, false);
  assert.equal(reads.length, 1);
  assert.equal(writes.length, 0);

  const options = [
    { id: 'mlx-1', label: 'Модель MLX', backend: 'mlx', ready: false },
    { id: 'lm-1', label: 'Модель LM Studio', backend: 'lmstudio', ready: true },
    { id: 'lm-2', label: 'Вторая модель LM Studio', backend: 'lmstudio', ready: true },
    { id: 'gguf-1', label: 'Файл GGUF', backend: 'lmstudio', ready: false },
  ];
  snapshots.push({ ok: true, status: 'unavailable', recommended_id: 'lm-1', options });
  await reload.click();
  assert.equal(reads.length, 2);
  assert.equal(reads[1].url, '/api/local-models');
  assert.equal(reads[1].options.ttl, 0);
  assert.equal(field.hidden, false);
  assert.equal(hints.children.length, 2);
  assert.match(hints.children[0].children.find(node => node.tag === 'code').textContent, /requirements_runtime.txt/);
  assert.match(hints.children[1].textContent, /Файл GGUF.*запусти локальный сервер/);
  assert.match(detail.textContent, /Модель LM Studio · LM Studio · Готова к подключению · Рекомендуемая/);
  assert.equal(select.value, 'lm-1');
  assert.equal(select.children.find(item => item.value === 'mlx-1').disabled, true);
  assert.equal(select.children.find(item => item.value === 'gguf-1').disabled, true);
  assert.equal(select.children.find(item => item.value === 'lm-2').disabled, false);
  assert.equal(writes.length, 0);

  const submission = save.click();
  assert.equal(save['aria-disabled'], 'true');
  save.click();
  assert.equal(writes.length, 1);
  assert.equal(writes[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(writes[0].options.body), { id: 'lm-1' });
  completeSave({ ok: true, restart_required: true });
  await submission;
  assert.match(message.textContent, /Модель LM Studio — выбрана, применится после перезапуска/);
  assert.equal(save['aria-disabled'], 'true');
  toggle.click();
  assert.equal(toggle.textContent, 'Сменить модель');
  toggle.click();
  await reload.click();
  assert.equal(message.textContent, 'Не удалось обновить список.');
  assert.equal(select.value, 'lm-1');
  assert.equal(reload['aria-disabled'], 'false');
  assert.equal(writes.length, 1);

  const ready = { ok: true, status: 'ready', current_id: 'lm-1', recommended_id: 'lm-1', preference_saved: true, options };
  snapshots.push(ready, ready, { ok: true, status: 'unavailable', options: [] });
  const todayWithModel = localModelPanel(() => true);
  const settingsWithModel = localModelPanel(() => true, true);
  let active = true;
  const left = localModelPanel(() => active);
  active = false;
  await tick();
  const [[, todayToggle], [todayMessage, todayPicker]] = todayWithModel.children.map(node => node.children);
  const [, settingsBody] = settingsWithModel.children;
  assert.equal(todayPicker.hidden, true);
  assert.equal(todayMessage.textContent, 'Используется Модель LM Studio.');
  assert.equal(todayToggle.textContent, 'Сменить модель');
  assert.equal(settingsBody.children[1].hidden, false);
  assert.equal(left.children[1].children[0].textContent, 'Ищу модели…');
  todayToggle.click();
  const [readyField, readyDetail, , readyButtons] = todayPicker.children;
  const [, readySelect] = readyField.children;
  assert.match(readyDetail.textContent, /Используется · Рекомендуемая/);
  assert.equal(readyButtons.children[0]['aria-disabled'], 'true');
  readySelect.value = 'lm-2';
  readySelect.events.change();
  assert.equal(readyButtons.children[0]['aria-disabled'], 'false');
  assert.match(readyDetail.textContent, /Вторая модель.*Готова к подключению/);
  assert.equal(writes.length, 1);
  const failedSave = readyButtons.children[0].click();
  completeSave({ ok: false });
  await failedSave;
  assert.match(todayMessage.textContent, /Не удалось сохранить/);
  assert.equal(readySelect.value, 'lm-2');
  assert.equal(readyButtons.children[0]['aria-disabled'], 'false');

  // A model chosen automatically can also be explicitly kept for the next run.
  snapshots.push({ ...ready, preference_saved: false });
  const first = localModelPanel(() => true, true);
  await tick();
  const [firstStatus, firstPicker] = first.children[1].children;
  const [keep] = firstPicker.children[3].children;
  assert.equal(keep['aria-disabled'], 'false');
  const confirmation = keep.click();
  completeSave({ ok: true, restart_required: false });
  await confirmation;
  assert.equal(firstStatus.textContent, 'Выбор сохранён. Используется Модель LM Studio.');
  assert.equal(keep['aria-disabled'], 'true');

  snapshots.push({ ok: true, current_id: 'gguf-1', unavailable_saved_label: 'Файл GGUF',
    preference_saved: true, options: [options[3]] });
  const lost = localModelPanel(() => true, true);
  await tick();
  const [lostStatus, lostPicker] = lost.children[1].children;
  assert.match(lostStatus.textContent, /Сохранённая модель «Файл GGUF» сейчас недоступна/);
  assert.doesNotMatch(lostStatus.textContent, /Используется/);
  assert.doesNotMatch(lostPicker.children[0].children[1].children[1].textContent, /Используется/);
  snapshots.push({ ok: true, lmstudio_error: true, options: [] },
    { ...ready, lmstudio_error: true }, {ok: true, current_id: 'gone', running_without_files: 'MLX в памяти', options: []});
  const failed = localModelPanel(() => true, true);
  const partial = localModelPanel(() => true, true);
  const running = localModelPanel(() => true, true);
  await tick();
  assert.equal(failed.children[1].children[0].textContent, 'Не удалось обновить список LM Studio.');
  assert.match(partial.children[1].children[0].textContent, /Используется.*Не удалось обновить список/);
  assert.match(running.children[1].children[0].textContent, /Используется MLX в памяти.*диске/);
  snapshots.push({ ok: true, unavailable_saved_label: 'MLX с диска', lmstudio_error: true, options: [] });
  const missingSaved = localModelPanel(() => true, true);
  await tick();
  assert.match(missingSaved.children[1].children[0].textContent, /Сохранённая модель «MLX с диска» сейчас недоступна.*Не удалось обновить список LM Studio/);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([shutil.which("node"), "-e", script], check=True, timeout=10)
