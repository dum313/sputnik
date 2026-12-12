(() => {
  "use strict";

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, onClick) {
    const control = el("button", label, "pf-button");
    control.type = "button";
    control.addEventListener("click", onClick);
    return control;
  }
  function field(parent, label, input) {
    const wrap = el("label", undefined, "pf-inbox-field");
    wrap.append(el("span", label), input);
    parent.append(wrap);
  }
  async function api(path, body) {
    const response = await fetch(path, body === undefined ? {cache: "no-store"} : {
      method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Не удалось связаться с Mac.");
    return result;
  }

  function edit(draft, page) {
    const box = el("fieldset", undefined, "pf-inbox-draft");
    const picked = el("input");
    picked.type = "checkbox"; picked.checked = true;
    const choice = el("label");
    choice.append(picked, " Включить в план");
    const legend = el("legend"); legend.append(choice); box.append(legend);
    const quote = el("blockquote", draft.quote, "pf-inbox-text");
    quote.setAttribute("aria-label", (page ? "Цитата со страницы " + page : "Цитата из переписки") + ". " + draft.quote);
    box.append(quote);
    const kind = el("select", undefined, "pf-search-input");
    kind.add(new Option("Выберите тип", ""));
    kind.add(new Option("Моя задача", "task"));
    kind.add(new Option("Жду результата", "watch"));
    kind.value = draft.kind;
    field(box, "Кто выполняет", kind);
    const title = el("input", undefined, "pf-search-input");
    title.value = draft.title; title.maxLength = 500;
    field(box, "Действие", title);
    const day = el("input", undefined, "pf-search-input"); day.type = "date";
    const time = el("input", undefined, "pf-search-input"); time.type = "time";
    [day.value, time.value] = (draft.due || "").split(" ").concat("");
    field(box, "Дата (Красноярск)", day);
    field(box, "Время (если указано)", time);
    if (draft.note) box.append(el("p", draft.note, "pf-source-note"));
    const noDate = el("input"); noDate.type = "checkbox";
    const noDateLabel = el("label"); noDateLabel.append(noDate, " Оставить задачу без срока");
    box.append(noDateLabel);
    const syncDate = () => {
      noDateLabel.hidden = kind.value === "watch" || Boolean(day.value);
      if (noDateLabel.hidden) noDate.checked = false;
    };
    kind.addEventListener("change", syncDate);
    day.addEventListener("input", syncDate);
    syncDate();

    function value() {
      if (!picked.checked) return null;
      if (!kind.value || !title.value.trim()) throw new Error("Выберите тип и введите название действия.");
      if (!day.value && !noDate.checked) throw new Error("Выберите дату или отметьте задачу без срока.");
      if (!day.value && time.value) throw new Error("Для выбранного времени укажите дату.");
      return {key:draft.key, kind:kind.value, title:title.value.trim(),
              due:day.value + (time.value ? " " + time.value : ""), without_due:noDate.checked};
    }
    return {box, value};
  }

  async function open(item, initialPage, onChange) {
    const base = "/api/inbox/" + encodeURIComponent(item.id);
    let page = initialPage || 0, revision = 0, changed = false, archived = false, finishing = false, next = null;
    const dialog = el("dialog", undefined, "pf-document-reader");
    dialog.setAttribute("aria-label", "Разбор в задачи");
    const head = el("header"); head.append(el("h2", "Разбор в задачи"));
    const close = button("Закрыть", () => dialog.close()); head.append(close);
    const content = el("article");
    const note = el("p", "", "pf-source-note"); note.setAttribute("role", "status");
    const nav = el("div", undefined, "pf-button-row");
    const form = el("div");
    const footer = el("div", undefined, "pf-button-row");
    const flash = el("p", "", "pf-source-note"); flash.setAttribute("role", "status");
    content.append(nav, note, form, footer, flash);
    dialog.append(head, content); document.body.append(dialog); dialog.showModal();
    dialog.addEventListener("close", () => {
      revision++; dialog.remove();
      if (changed) {
        for (const path of ["/api/tasks", "/api/day/overview"]) window.JarvisAPI?.invalidate?.(path);
        if (onChange) onChange(archived);
      }
    }, {once:true});
    // Смена страницы явная. Во время отправки её кнопки, включая закрытие, заблокированы.
    async function load(after = 0) {
      const id = ++revision;
      const route = base + "/actions?page=" + page;
      nav.replaceChildren(); form.replaceChildren(); footer.replaceChildren();
      note.textContent = "Читаю исходный текст…";
      try {
        const data = await api(route + "&after=" + after);
        if (id !== revision || !dialog.open) return;
        next = data.next;
        if (page) {
          const prev = button("Предыдущая страница", () => { page--; load(); });
          const more = button("Следующая страница", () => { page++; load(); });
          prev.disabled = page <= 1; more.disabled = page >= data.pages;
          nav.append(prev, el("span", "Страница " + page + " из " + data.pages), more);
          nav.append(button("Показать источник", () => window.SputnikInbox.openAttachment({id:item.id, name:item.text, page})));
        } else if (data.source_url) {
          const link = el("a", "Открыть источник", "pf-button"); link.href = data.source_url;
          link.target = "_blank"; link.rel = "noopener noreferrer"; nav.append(link);
        }
        if (data.reviewed) { note.textContent = "Входящее уже разобрано."; return; }
        note.textContent = data.items.length ? "Сверьте с цитатой, кто выполняет действие и к какому сроку." :
          data.confirmed ? (data.pages > 1 ? "Предложения на этой странице подтверждены. Можно перейти на другую страницу или завершить разбор всего документа." : "Все предложения подтверждены.") : "Явных поручений или сроков не обнаружено. Можно создать задачу вручную из входящего.";
        const edits = data.items.map(draft => edit(draft, page));
        form.append(...edits.map(d => d.box));
        const submit = button("Подтвердить выбранные", async () => {
          if (finishing) return;
          try {
            const selected = edits.map(d => d.value()).filter(Boolean);
            if (!selected.length) throw new Error("Выберите хотя бы одно действие.");
            lock(true); await api(route, {items:selected});
            changed = true; flash.textContent = "Подтверждено действий: " + selected.length + ".";
            await load();
          } catch (error) { flash.textContent = error.message; }
          finally { lock(false); }
        });
        submit.classList.add("pf-button-primary");
        if (edits.length) footer.append(submit);
        if (next !== null) footer.append(button("Ещё предложения", () => load(next)));
        if (data.confirmed && !edits.length) footer.append(button("Завершить разбор входящего", async () => {
          if (finishing) return;
          lock(true);
          try {
            await api(base + "/review", {action:"archive",tasks:[]});
            changed = true; archived = true; dialog.close();
          } catch (error) { flash.textContent = error.message; }
          finally { lock(false); }
        }));
      } catch (error) {
        if (id === revision) note.textContent = error.message;
      }
    }
    function lock(value) {
      finishing = value;
      close.disabled = value; form.inert = value; nav.inert = value; footer.inert = value;
    }
    dialog.addEventListener("cancel", event => { if (finishing) event.preventDefault(); });
    await load();
  }
  window.SputnikIntake = {open};
})();
