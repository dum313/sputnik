(() => {
  "use strict";
  const KEY = "jarvis-agent-team-v1";
  const defaults = { enabled: window.JarvisAgentTeamDefaultEnabled !== false, reasoning: { assistant: false, analyst: true, editor: false } };
  let stored = null;
  try { stored = JSON.parse(localStorage.getItem(KEY)); } catch (_) { /* Используем безопасные значения. */ }
  const isNew = !stored || typeof stored !== "object" || Array.isArray(stored);
  const settings = { enabled: typeof stored?.enabled === "boolean" ? stored.enabled : defaults.enabled, reasoning: { ...defaults.reasoning } };
  for (const id of Object.keys(defaults.reasoning)) {
    if (typeof stored?.reasoning?.[id] === "boolean") settings.reasoning[id] = stored.reasoning[id];
  }
  const get = () => ({ enabled: settings.enabled, reasoning: { ...settings.reasoning } });
  // Однократная миграция: выбранный затем «Быстро» переживает reload.
  if (isNew) { try { localStorage.setItem(KEY, JSON.stringify(get())); } catch (_) {} }
  let masterInput = null;
  function getMode() {
    try { const value = localStorage.getItem("jarvis-chat-mode"); if (["fast", "thorough", "team"].includes(value)) return value; } catch (_) {}
    return settings.enabled ? "team" : "fast";
  }
  function rememberMode(value) {
    try { localStorage.setItem("jarvis-chat-mode", value); return true; } catch (_) { return false; }
  }
  function save() {
    let persisted = true;
    try { localStorage.setItem(KEY, JSON.stringify(get())); } catch (_) { persisted = false; }
    window.dispatchEvent(new CustomEvent("jarvis:agent-team-settings", { detail: get() }));
    return persisted;
  }
  function setEnabled(value) {
    if (settings.enabled === value) return;
    settings.enabled = value;
    if (masterInput) masterInput.checked = value;
    save();
  }
  function node(tag, text = "", className = "") {
    const element = document.createElement(tag); element.textContent = text; element.className = className; return element;
  }
  function controls(agents) {
    const section = node("section", "", "pf-team-settings");
    section.setAttribute("aria-labelledby", "pf-team-heading");
    const heading = node("h3", "Команда агентов"); heading.id = "pf-team-heading"; section.append(heading);
    section.append(node("p", "Исполнитель → Аналитик → Редактор. Одна локальная модель; каждый агент получает результат предыдущего."));
    const status = node("p", "Настройки действуют в этом браузере.", "pf-team-save-status"); status.setAttribute("role", "status");
    function checkbox(label, checked, onChange) {
      const field = node("label", "", "pf-team-toggle"); const input = document.createElement("input");
      input.type = "checkbox"; input.checked = checked; input.setAttribute("aria-label", label);
      input.addEventListener("change", () => {
        onChange(input.checked);
        status.textContent = save() ? "Настройки сохранены в этом браузере." : "Настройки действуют до закрытия вкладки: браузер запретил сохранение.";
      });
      field.append(input, node("span", label)); return field;
    }
    const master = checkbox("Использовать команду в чате", settings.enabled, value => { settings.enabled = value; });
    masterInput = master.children[0]; section.append(master);
    for (const agent of agents || []) {
      if (!Object.hasOwn(defaults.reasoning, agent.id)) continue;
      const row = node("div", "", "pf-team-agent"); const description = node("div");
      description.append(node("strong", agent.label), node("p", agent.description));
      row.append(description, checkbox("Размышления: " + agent.label, settings.reasoning[agent.id], value => { settings.reasoning[agent.id] = value; }));
      section.append(row);
    }
    section.append(node("p", "Включённые размышления проходят ограниченным этапом. Затем та же модель формулирует результат. В ответ попадает итог; внутренние черновики не показываются."), status);
    return section;
  }
  window.JarvisAgentTeam = Object.freeze({ get, controls, isNew, getMode, rememberMode, setEnabled });
})();
