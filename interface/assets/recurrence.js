(() => {
  "use strict";
  const rules = {weekly: "Каждую неделю", weekdays: "По будням", months_after: "Через месяц после выполнения"};
  const states = {done: "Выполнено", skipped: "Пропущено", stopped: "Повтор выключен", removed: "Задача удалена"};
  function node(tag, title, cls) {
    const element = document.createElement(tag);
    if (title !== undefined) element.textContent = title;
    if (cls) element.className = cls;
    return element;
  }
  function button(title, run) {
    const control = node("button", title, "pf-button");
    control.type = "button";
    control.addEventListener("click", () => run(control));
    return control;
  }
  function field(title, input) {
    const label = node("label", undefined, "pf-inbox-field");
    label.append(node("span", title), input);
    return label;
  }
  async function api(path, body) {
    const response = await fetch("/api/repeats" + path, body === undefined ? {cache:"no-store"} : {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Не удалось получить ответ Mac.");
    return result;
  }
  function id() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = bytes[6] & 15 | 64; bytes[8] = bytes[8] & 63 | 128;
    return Array.from(bytes, (b,i) => ([4,6,8,10].includes(i) ? "-" : "") + b.toString(16).padStart(2,"0")).join("");
  }
  function launch(task) {
    const dialog = node("dialog", undefined, "pf-document-reader");
    dialog.setAttribute("aria-label", "Повторы и чек-листы");
    const header = node("header");
    header.append(node("h2", "Повторы и чек-листы"), button("Закрыть", () => dialog.close()));
    const body = node("article"), status = node("p", undefined, "pf-source-note");
    status.setAttribute("role","status");
    dialog.append(header, status, body); document.body.append(dialog); dialog.showModal();
    let changed = false;
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (changed) {
        window.JarvisAPI?.invalidate?.("/api/tasks");
        window.JarvisAPI?.invalidate?.("/api/day/overview");
        window.ProductivityShell?.navigate("tasks");
      }
    }, {once:true});
    function safe(title, run) {
      return button(title, async control => {
        if (control.disabled) return;
        control.disabled = true;
        try { status.textContent = ""; await run(); }
        catch (error) { status.textContent = error.message; }
        finally { control.disabled = false; }
      });
    }
    async function list() {
      const data = await api("");
      body.replaceChildren(safe("Новая серия", () => form(null, null)));
      if (!data.items.length) body.append(node("p","Серий пока нет."));
      for (const item of data.items) {
        const row = node("p");
        row.append(safe(item.title, () => detail(item.id)), node("span"," · " + (item.active ? rules[item.rule] : "Повтор выключен")));
        body.append(row);
      }
    }
    function form(series, original) {
      const formNode = node("form", undefined, "pf-inbox-form");
      const title = node("input"); title.value = series?.title || original?.text || ""; title.required=true; title.maxLength=300; title.readOnly=Boolean(original);
      const rule = node("select");
      for (const [value,name] of Object.entries(rules)) rule.add(new Option(name,value));
      rule.value = series?.rule || "weekly";
      const due = series?.current?.due || series?.resumable?.due || original?.due || "";
      const date = node("input"); date.type="date"; date.required=true; date.value=due.slice(0,10);
      const clock = node("input"); clock.type="time"; clock.value=due.slice(11,16);
      const steps = node("textarea"); steps.rows=4; steps.value=(series?.steps || []).join("\n");
      const save = node("button", series ? "Сохранить серию" : "Создать серию", "pf-button pf-button-primary");
      save.type="submit";
      formNode.append(field("Название",title),field("Повторять",rule),field(series ? "Срок текущего выполнения" : "Первый срок",date),
        field("Время (если нужно)",clock),field("Чек-лист, по одному пункту на строку",steps),save,safe("Назад", list));
      let prior, key;
      formNode.addEventListener("submit", async event => {
        event.preventDefault(); if (save.disabled) return;
        const payload = {title:title.value.trim(),rule:rule.value,due:date.value+(clock.value?"T"+clock.value:""),
          steps:steps.value.split("\n").map(item=>item.trim()).filter(Boolean)};
        if (series) {
          payload.revision=series.revision;
          payload.version=(series.current || series.resumable)?.version || null;
          if (!series.active) payload.action="resume";
        }
        if (original) {payload.task_id=Number(original.id);payload.version=original.version;}
        const signature=JSON.stringify(payload);
        if (prior!==signature) {key=id();prior=signature;}
        save.disabled=true;
        try {
          const result=await api(series ? "/"+series.id : "",{...payload,request_id:key}); changed=true;
          status.textContent="Серия сохранена."; await detail(result.id);
        } catch (error) {status.textContent=error.message;}
        finally {save.disabled=false;}
      });
      body.replaceChildren(formNode);
    }
    async function detail(identity) {
      const series = await api("/"+identity);
      const current = series.current;
      body.replaceChildren(node("h3",series.title),node("p",rules[series.rule]),safe("Все серии",list));
      if (current) {
        body.append(node("p","Ближайший срок · "+current.due));
        const checks = series.steps.map((title, i) => {
          const input=node("input"); input.type="checkbox"; input.checked=current.checked.includes(i);
          const label=node("label");label.append(input,document.createTextNode(" "+title));
          body.append(label,node("br"));return input;
        });
        const selected=()=>checks.flatMap((box,i)=>box.checked?[i]:[]);
        const store=async()=>{
          const after=selected();
          if (JSON.stringify(after)!==JSON.stringify(current.checked)) {
            await api("/action",{request_id:id(),action:"repeat_checks",id:current.id,version:current.version,before:current.checked,checked:after});
            current.checked=after;changed=true;
          }
        };
        const actions=node("div",undefined,"pf-actions");
        body.append(actions);
        if (checks.length) actions.append(safe("Сохранить пункты",async()=>{await store(); await detail(identity);}));
        const advance=async action=>{
          await store();await api("/action",{request_id:id(),id:current.id,version:current.version,action});changed=true;
          await detail(identity);
        };
        actions.append(safe("Выполнено",()=>advance("repeat_done")),safe("Пропустить раз",()=>advance("repeat_skip")),
          safe("Настроить серию",()=>form(series,null)),safe("Выключить повтор",()=>{
            const confirmation=node("p","Текущая задача останется в плане. ");
            confirmation.append(safe("Подтвердить выключение",async()=>{
              await api("/"+identity,{action:"stop",version:current.version,revision:series.revision});changed=true;await detail(identity);
            })); body.append(confirmation);
          }));
      } else body.append(node("p","Повтор выключен."),safe("Возобновить серию",()=>form(series,null)));
      const history=node("div");
      body.append(node("h3","История выполнений"),history);
      const append=page=>{
        for (const occurrence of page.history) {
          const row=node("details");row.append(node("summary",occurrence.due+" · "+states[occurrence.state]));
          if (occurrence.finished_at) row.append(node("p",occurrence.finished_at.slice(0,16).replace("T"," ")));
          occurrence.steps.forEach((step,i)=>row.append(node("p",(occurrence.checked.includes(i)?"☑ ":"☐ ")+step)));
          history.append(row);
        }
        if (page.before) {
          const more=safe("Ранние выполнения",async()=>{
            const next=await api("/"+identity+"?before="+page.before); more.remove(); append(next);
          }); history.append(more);
        }
      };
      append(series);
      if (!series.history.length) history.append(node("p","Здесь появятся выполненные и пропущенные повторы."));
    }
    (async()=>{
      if (task) {
        const data=await api("/task/"+Number(task.id));
        if (data.series) return detail(data.series);
        if (data.task) return form(null,data.task);
      }
      return list();
    })().catch(error=>{status.textContent=error.message;});
  }
  window.SputnikRecurrence={button:task=>button("Повторы и чек-листы",()=>launch(task))};
})();
