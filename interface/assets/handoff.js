(() => {
  "use strict";
  const names = {attachment:"Вложение", task:"Задача", client:"Клиент", goal:"Цель", finance:"Операция", meeting:"Встреча", voice:"Голосовой черновик", passage:"Фрагмент документа"};
  function node(tag, text) {
    const item = document.createElement(tag);
    item.textContent = text;
    return item;
  }
  function button(title, click) {
    const control = node("button", title);
    control.className = "pf-button";
    control.type = "button";
    control.addEventListener("click", () => click(control));
    return control;
  }
  async function api(path, options = {}) {
    const response = await fetch(path, {cache:"no-store", ...options});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Не удалось связаться с Mac.");
    return data;
  }
  function requestId() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = bytes[6] & 15 | 64;
    bytes[8] = bytes[8] & 63 | 128;
    const hex = Array.from(bytes, v => v.toString(16).padStart(2,"0")).join("");
    return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join("-");
  }
  function sendButton(read) {
    const group = node("span", "");
    group.className = "pf-button-row";
    const feedback = node("span", "");
    feedback.setAttribute("role", "status");
    let previous, id;
    const label = window.SputnikDevice === "android" ? "Продолжить на Mac" : "Продолжить на телефоне";
    const send = button(label, async control => {
      if (control.disabled) return;
      control.disabled = true;
      try {
        const context = read();
        const key = JSON.stringify(context);
        if (previous !== key) { id = requestId(); previous = key; }
        const result = await api("/api/handoffs", {method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify({request_id:id, context})});
        feedback.textContent = result.recipient === "mac" ? "Доступно на Mac." : "Доступно на телефоне.";
        // «Убрать» завершает передачу. Новое явное нажатие может отправить её снова.
        previous = null;
      } catch (error) { feedback.textContent = error.message || "Передача не удалась."; }
      finally { control.disabled = false; }
    });
    group.append(send, feedback);
    return group;
  }
  async function open(id) {
    const {context, record} = await api("/api/handoffs/" + id);
    const shell = window.ProductivityShell;
    if (context.kind === "attachment") return window.SputnikInbox.openAttachment({...context, name:record.name});
    if (context.kind === "passage") return window.SputnikDocument.open({...context, path:record.path});
    if (context.kind === "voice") return shell.navigate("inbox", {resume:{...context, item:record}});
    if (context.kind === "meeting") return shell.openLegacy("meeting", {id:context.id, source:context.source});
    const view = {task:"tasks", goal:"finance", client:"clients", finance:"finance"}[context.kind];
    if (view && await shell.navigate(view)) shell.openContext(context.kind, record);
  }
  async function mount(host) {
    const section = node("section", ""); section.className = "pf-section";
    const status = node("p", ""); status.setAttribute("role", "status");
    const list = node("div", "");
    let before = null, seq = 0;
    const more = button("Показать ещё", () => load(true)); more.hidden = true;
    section.append(button("Обновить", () => load()), status, list, more);
    host.replaceChildren(section);
    function entry(item) {
      const line = node("article", ""); line.className = "pf-subsection";
      const when = new Date(item.created_at).toLocaleString("ru-RU", {dateStyle:"short",timeStyle:"short"});
      const launch = button(item.label, async control => {
        control.disabled = true;
        try { await open(item.id); }
        catch (error) { status.textContent = error.message; }
        finally { control.disabled = false; }
      });
      const hide = button("Убрать из списка", async control => {
        control.disabled = true;
        try { await api("/api/handoffs/" + item.id, {method:"DELETE"}); await load(); }
        catch (error) { status.textContent = error.message; control.disabled = false; }
      });
      line.append(node("p", names[item.kind] + " · " + when), launch, hide);
      return line;
    }
    async function load(append = false) {
      const turn = ++seq;
      more.disabled = true;
      try {
        const data = await api("/api/handoffs" + (append && before ? "?before=" + before : ""));
        if (!section.isConnected || turn !== seq) return;
        if (!append) list.replaceChildren();
        status.textContent = !append && !data.items.length ? "Здесь появится то, что вы передали с другого устройства." : "";
        list.append(...data.items.map(entry));
        before = data.before; more.hidden = !before;
      } catch (error) { if (turn === seq) status.textContent = error.message; }
      finally { if (turn === seq) more.disabled = false; }
    }
    await load();
  }
  window.SputnikHandoff = {sendButton, mount};
})();
