(() => {
  "use strict";

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function action(text, run) {
    const button = el("button", text, "btn");
    button.type = "button";
    button.onclick = run;
    return button;
  }

  async function open(root, eventId, source) {
    const agenda = el("div");
    const body = el("div");
    root.replaceChildren(body, agenda);
    window.SputnikAgenda?.mount(agenda, () => PANELS.meeting());
    let revision = 0;

    async function load(choice) {
      const run = ++revision;
      body.setAttribute("aria-busy", "true");
      body.replaceChildren(el("p", "Собираю материалы встречи…", "hint"));
      try {
        const params = new URLSearchParams({event:eventId, source});
        const data = await window.JarvisAPI.requestJSON("/api/meeting-brief?" + params,
          choice ? {method:"POST", body:JSON.stringify(choice)} : {});
        if (!root.isConnected || run !== revision) return;
        body.replaceChildren();
        if (!data.event) {
          body.append(el("p", "В ближайшие 30 дней нет предстоящих встреч с указанным временем."));
          return;
        }
        const event = data.event;
        eventId = event.id;
        source = data.source;
        body.append(el("h3", event.title));
        if (window.SputnikHandoff) body.append(window.SputnikHandoff.sendButton(() => ({kind:"meeting", id:event.id, source:data.source})));
        if (window.SputnikCases) body.append(window.SputnikCases.linkButton(() => ({kind:"meeting",id:event.id,source:data.source})));
        const when = event.all_day ? event.start : new Date(event.start).toLocaleString("ru-RU", {
          timeZone:"Asia/Krasnoyarsk", day:"numeric", month:"long", hour:"2-digit", minute:"2-digit"
        });
        body.append(el("p", [when, event.location].filter(Boolean).join(" · "), "hint"));
        const binding = el("details");
        binding.open = !data.project;
        binding.append(el("summary", data.project ? "Проект: " + data.project + " · изменить" : "Выберите проект встречи"));
        const form = el("form", "", "card");
        const select = el("select");
        select.setAttribute("aria-label", "Проект встречи");
        select.add(new Option("Указать тему вручную", ""));
        data.projects.forEach(project => select.add(new Option(project, project)));
        select.value = data.kind === "folder" ? data.project : "";
        const input = el("input");
        input.type = "text";input.maxLength = 150;input.placeholder = "Например, ремонт кухни";
        input.setAttribute("aria-label", "Тема встречи");
        input.value = data.kind === "topic" ? data.project : "";
        const sync = () => {input.hidden = Boolean(select.value);input.required = !select.value;};
        select.onchange = sync;
        sync();
        const save = el("button", "Связать со встречей", "btn");
        save.type = "submit";
        form.onsubmit = event => {
          event.preventDefault();
          load({kind:select.value ? "folder" : "topic",project:select.value || input.value.trim(),scope:data.scope});
        };
        form.append(select, input, save);
        binding.append(form);
        body.append(binding);
        if (!data.project) return;

        const detail = el("div"); detail.setAttribute("aria-live","polite");
        let detailRequest = 0;
        const openQuote = async (card, kind = "pledge") => {
          const serial = ++detailRequest;
          detail.replaceChildren(el("p", "Открываю реплику…"));
          try {
            const params = new URLSearchParams({note:card.note,anchor:card.anchor,kind});
            const src = await window.JarvisAPI.requestJSON("/api/diary/pledge-source?" + params);
            if (!detail.isConnected || serial !== detailRequest) return;
            const mark = el("mark", src.quote);
            mark.tabIndex = -1;
            const passage = el("p");
            passage.style.whiteSpace = "pre-wrap";
            passage.append(src.before, mark, src.after);
            detail.replaceChildren(el("h4", src.note + " · строка " + src.line), passage);
            mark.focus();
          } catch (error) { if (serial === detailRequest) detail.textContent = error.message; }
        };
        body.append(el("h4", "Договорённости"));
        for (const card of data.agreements) {
          const record = el("div", "", "card");
          const state = card.closed ? "Закрыто" : card.group === "mine" ? "Сделать мне" : "Жду от других";
          record.append(el("div", card.quote), el("p", [state,card.actor,card.due].filter(Boolean).join(" · "), "hint"),
            action("Открыть реплику", () => openQuote(card)));
          if (window.SputnikCases) record.append(window.SputnikCases.linkButton(() => ({kind:"quote",note:card.note,anchor:card.anchor})));
          body.append(record);
        }
        if (!data.agreements.length) body.append(el("p", "В записях по этой теме договорённости не найдены.", "hint"));
        if (data.unreadable) body.append(el("p", "Часть записей дневника недоступна.", "hint"));
        if (data.questions.length) {
          body.append(el("h4", "Вопросы из записей"));
          for (const item of data.questions) body.append(action(item.quote, () => openQuote(item, "question")));
        }
        body.append(detail, el("h4", "Открытые задачи"));
        for (const task of data.tasks) body.append(action(task.text, async () => {
          try {
            const current = await window.JarvisAPI.requestJSON("/api/tasks/" + task.id);
            if (detail.isConnected) window.ProductivityShell.runCommand("entity-task-" + task.id,
              {entity:{type:"task",record:current}});
          } catch (error) { if (detail.isConnected) detail.textContent = error.message; }
        }));
        if (!data.tasks.length) body.append(el("p", "Связанных открытых задач нет.", "hint"));
        body.append(el("h4", "Документы"));
        for (const doc of data.documents) {
          const record = el("div", "", "card");
          record.append(action(doc.path + " · " + doc.label, () => window.SputnikDocument.open(doc)), el("p", doc.snippet, "hint"));
          body.append(record);
        }
        if (!data.documents.length) body.append(el("p", "В выбранной папке нет индексированных документов по теме.", "hint"));
      } catch (error) {
        if (root.isConnected && run === revision) body.replaceChildren(el("p", error.message), action("Повторить", () => load()));
      } finally { if (run === revision) body.setAttribute("aria-busy","false"); }
    }
    await load();
  }

  window.SputnikMeeting = {open};
})();
