(() => {
  "use strict";
  const sources = {mac: "Mac", cabinet: "Телефон", android: "Телефон", selection: "Выделение на Mac", voice: "Голос с телефона"};
  const decisions = {archive: "Разобрано", task: "Добавлено в план", watch: "Взято на контроль", received: "Результат получен"};
  const stamp = value => new Intl.DateTimeFormat("ru-RU", {dateStyle: "short", timeStyle: "short", timeZone: "Asia/Krasnoyarsk"}).format(new Date(value));
  function el(tag, cls, copy) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (copy !== undefined) node.textContent = copy;
    return node;
  }
  function button(label, click, primary = false) {
    const control = el("button", primary ? "pf-button pf-button-primary" : "pf-button", label);
    control.type = "button";
    control.addEventListener("click", () => click(control));
    return control;
  }
  function field(label, input) {
    const wrap = el("label", "pf-inbox-field");
    wrap.append(el("span", "", label), input);
    return wrap;
  }
  async function request(url, body) {
    const response = await fetch(url, body === undefined ? {cache: "no-store"} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Не удалось получить ответ Спутника.");
    return data;
  }
  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = bytes[6] & 15 | 64;
    bytes[8] = bytes[8] & 63 | 128;
    const hex = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20)].join("-");
  }

  async function mount(host) {
    const main = el("div", "pf-inbox");
    host.replaceChildren(main);
    const form = el("form", "pf-section pf-inbox-form");
    const text = el("textarea", "pf-search-input");
    text.rows = 2; text.required = true; text.maxLength = 65536;
    const url = el("input", "pf-search-input");
    url.maxLength = 8192; url.type = "url"; url.placeholder = "https://";
    const save = el("button", "pf-button pf-button-primary", "Во входящие");
    save.type = "submit";
    const notice = el("p", "pf-source-note");
    notice.setAttribute("role", "status");
    form.append(field("Текст входящего", text), field("Ссылка на источник (если есть)", url), save);
    const bar = el("div", "pf-button-row");
    const list = el("div");
    const more = button("Показать ещё", () => load(true));
    let state = "open", cursor = null, paged = false, sequence = 0, busy = 0, previousInput = null;
    const blobs = new Set();
    const filters = [["open", "Новые"], ["reviewed", "Разобранные"]].map(([key, label]) => {
      const control = button(label, () => { state = key; load(); });
      return {key, control};
    });
    const refresh = button("Обновить", () => load());
    bar.append(...filters.map(f => f.control), refresh);
    main.append(form, notice, bar, list, more);
    more.hidden = true;
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (save.disabled || !text.value.trim()) return;
      const input = JSON.stringify([text.value.trim(), url.value.trim()]);
      if (previousInput?.input !== input) previousInput = {input, id: uuid()};
      save.disabled = true; text.readOnly = url.readOnly = true;
      try {
        await request("/api/inbox", {text: text.value, source_url: url.value.trim(), request_id: previousInput.id});
        text.value = ""; url.value = ""; previousInput = null; state = "open";
        notice.textContent = "Сохранено во входящие."; await load();
      } catch (error) { notice.textContent = error.message; }
      finally { save.disabled = false; text.readOnly = url.readOnly = false; }
    });

    function clearAudio() {
      for (const objectURL of blobs) URL.revokeObjectURL(objectURL);
      blobs.clear();
    }
    async function load(append = false) {
      const current = ++sequence;
      const query = new URLSearchParams({state});
      if (append && cursor) query.set("before", cursor);
      more.disabled = true;
      for (const f of filters) f.control.setAttribute("aria-pressed", String(f.key === state));
      try {
        const data = await request("/api/inbox?" + query);
        if (current !== sequence || !main.isConnected) return;
        paged = append;
        if (!append) { list.replaceChildren(); clearAudio(); }
        if (!append && !data.items.length) list.append(el("p", "pf-source-note", state === "open" ? "Новых входящих нет." : "Разобранных входящих пока нет."));
        list.append(...data.items.map(card));
        cursor = data.before; more.hidden = !cursor;
      } catch (error) {
        if (current === sequence) notice.textContent = error.message;
      } finally { if (current === sequence) more.disabled = false; }
    }
    function card(item) {
      const section = el("article", "pf-section pf-inbox-card");
      const heading = el("h2", "", sources[item.source] || "Входящее");
      const head = el("header", "pf-section-head");
      head.append(heading, el("span", "pf-source-note", stamp(item.captured_at)));
      section.append(head);
      if (item.annotation) section.append(el("p", "pf-inbox-text", item.annotation));
      const original = item.transcript || item.text;
      if (original) section.append(el("p", "pf-inbox-text", original));
      if (item.source_url) {
        const link = el("a", "pf-button", "Открыть источник");
        link.href = item.source_url; link.target = "_blank"; link.rel = "noopener noreferrer";
        section.append(link);
      }
      const feedback = el("p", "pf-source-note");
      feedback.setAttribute("role", "status");
      const actions = el("div", "pf-button-row");
      if (item.voice) {
        section.append(el("p", "pf-source-note", item.voice.message));
        const listen = button("Прослушать запись", async control => {
          control.disabled = true;
          try {
            const response = await fetch("/api/inbox/" + item.id + "/voice/audio", {cache: "no-store"});
            if (!response.ok) throw new Error("Запись недоступна.");
            const blob = await response.blob();
            if (!section.isConnected) return;
            const objectURL = URL.createObjectURL(blob);
            blobs.add(objectURL);
            const audio = el("audio"); audio.controls = true; audio.src = objectURL;
            control.replaceWith(audio); await audio.play().catch(() => {});
          } catch (error) { feedback.textContent = error.message; control.disabled = false; }
        });
        actions.append(listen);
        if (item.voice.can_retry) actions.append(button("Повторить расшифровку", async control => {
          control.disabled = true;
          try { await request("/api/inbox/" + item.id + "/voice/retry", {}); await load(); }
          catch (error) { feedback.textContent = error.message; control.disabled = false; }
        }));
      }
      if (item.reviewed_at) section.append(el("p", "pf-source-note", decisions[item.decision] + " · " + stamp(item.reviewed_at)));
      if (item.history?.length > 1) {
        const log = el("details");
        const steps = el("ol");
        item.history.forEach(step => steps.append(el("li", "", stamp(step.decided_at) + " · " + decisions[step.action])));
        log.append(el("summary", "", "История действий"), steps);
        section.append(log);
      }
      for (const task of item.tasks) {
        const row = el("div", "pf-button-row");
        const title = task.text || task.title;
        if (task.id) row.append(button(title, () => window.ProductivityShell.runCommand("entity-task-" + task.id, {entity: {type: "task", record: task}})));
        else row.append(el("span", "", title));
        const status = task.id ? (task.received ? "Получено" : task.done ? "Выполнено" : task.received === 0 ? "На контроле" : "В плане") : "Задача удалена";
        row.append(el("span", "pf-source-note", [status, task.due || task.confirmed_due].filter(Boolean).join(" · ")));
        if (task.id && task.received === 0) row.append(button("Результат получен", async control => {
          control.disabled = true;
          try {
            await request("/api/inbox/" + item.id + "/tasks/" + task.id + "/receive", {});
            await load();
          } catch (error) { feedback.textContent = error.message; control.disabled = false; }
        }));
        section.append(row);
      }
      section.append(actions, feedback);
      if (item.reviewed_at) return section;
      const editor = el("div");
      section.append(editor);
      const review = async (action, tasks, control) => {
        if (control.disabled) return;
        control.disabled = true; busy++;
        try {
          const result = await request("/api/inbox/" + item.id + "/review", {action, tasks});
          notice.textContent = result.item.reviewed_at ? decisions[action] + "." : "Выбранные задачи добавлены. Остались черновики.";
          for (const path of ["/api/tasks", "/api/day/overview"]) window.JarvisAPI?.invalidate?.(path);
          await load();
        } catch (error) { feedback.textContent = error.message; control.disabled = false; }
        finally { busy--; }
      };
      function edit(action) {
        actions.hidden = true;
        const rows = [];
        const confirmed = new Set(item.tasks.map(t => t.draft_index));
        const candidates = (item.suggestions || []).map((draft, index) => ({...draft, index})).filter(d => !confirmed.has(d.index));
        const defaults = {title: original.trim().split(/\s+/).join(" ").slice(0, 200)};
        const drafts = action === "archive" ? [] : action === "watch" ? [{title: "Проверить обещание: " + defaults.title}] : candidates.length ? candidates : [defaults];
        for (const draft of drafts) {
          const title = el("input", "pf-search-input"); title.value = draft.title; title.maxLength = 500;
          const due = el("input", "pf-search-input"); due.type = "datetime-local";
          if (draft.due) due.value = draft.due.length === 10 ? draft.due + "T09:00" : draft.due.replace(" ", "T");
          const selected = el("input"); selected.type = "checkbox"; selected.checked = true;
          const group = el("fieldset", "pf-inbox-draft");
          if (drafts.length > 1) {
            const choice = el("label"); choice.append(selected, " Добавить этот черновик"); group.append(choice);
          }
          group.append(field("Название задачи", title), field(action === "watch" ? "Когда проверить (Красноярск)" : "Срок (Красноярск, если нужен)", due));
          rows.push({title, selected, due, index: draft.index}); editor.append(group);
        }
        const controls = el("div", "pf-button-row");
        const confirm = button(action === "archive" ? "Подтвердить разбор" : action === "watch" ? "Подтвердить контроль" : "Добавить в план", control => {
          const chosen = rows.filter(row => row.selected.checked);
          if (action !== "archive" && !chosen.length) { feedback.textContent = "Выберите хотя бы один черновик."; return; }
          return review(action, chosen.map(row => ({title: row.title.value, due: row.due.value, draft_index: row.index})), control);
        }, true);
        controls.append(confirm, button("Отмена", () => { editor.replaceChildren(); actions.hidden = false; feedback.textContent = ""; }));
        editor.append(controls);
        (rows[0]?.title || confirm).focus();
      }
      if (original) actions.append(button("Создать задачу", () => edit("task"), true), button("Взять на контроль", () => edit("watch")));
      actions.append(button("Разобрано", () => edit("archive")));
      return section;
    }
    const poll = setInterval(() => {
      if (!document.hidden && !busy && !list.querySelector("fieldset, audio, .pf-button-row[hidden]")
          && !list.contains(document.activeElement) && !paged && state === "open") load();
    }, 12000);
    const observer = new MutationObserver(() => {
      if (!main.isConnected) { clearInterval(poll); clearAudio(); observer.disconnect(); }
    });
    observer.observe(host, {childList: true});
    await load();
  }
  window.SputnikInbox = {mount};
})();
