(() => {
  "use strict";
  const kinds = {inbox:"Входящее", task:"Задача", attachment:"Страница вложения",
    meeting:"Встреча", passage:"Документ", quote:"Договорённость"};

  function el(tag, text, cls) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  }
  function btn(label, click, primary=false) {
    const b = el("button", label, primary ? "pf-button pf-button-primary" : "pf-button");
    b.type = "button"; b.addEventListener("click", () => click(b));
    return b;
  }
  function field(label, tag, max) {
    const box = el("label", undefined, "pf-inbox-field");
    const input = el(tag, undefined, "pf-search-input");
    input.maxLength = max;
    box.append(el("span", label), input);
    return {box,input};
  }
  function message() {
    const node = el("p", "", "pf-source-note");
    node.setAttribute("role", "status");
    node.setAttribute("aria-live", "polite");
    return node;
  }
  function id() {
    const hex = crypto.getRandomValues(new Uint8Array(16));
    hex[6] = (hex[6] & 15) | 64; hex[8] = (hex[8] & 63) | 128;
    const raw = Array.from(hex, n => n.toString(16).padStart(2,"0")).join("");
    return raw.slice(0,8)+"-"+raw.slice(8,12)+"-"+raw.slice(12,16)+"-"+raw.slice(16,20)+"-"+raw.slice(20);
  }
  async function api(path, method="GET", data) {
    const options = {method, cache:"no-store"};
    if (data !== undefined) {
      options.headers = {"Content-Type":"application/json"}; options.body = JSON.stringify(data);
    }
    const response = await fetch("/api/cases" + path, options);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Не удалось открыть дело.");
    return body;
  }
  function sendOnce(path) {
    let previous, identity;
    return async data => {
      const value = JSON.stringify(data);
      if (previous !== value) { previous = value; identity = id(); }
      const result = await api(path,"POST",{...data, request_id:identity});
      previous = null;
      return result;
    };
  }

  function caseList(host, choose) {
    const form = el("form", undefined, "pf-search-form");
    const search = field("Поиск по названию дела","input",200);
    search.input.type = "search";
    const submit = el("button","Найти дела","pf-button"); submit.type="submit";
    form.append(search.box,submit);
    const list = el("div"), feedback = message();
    let cursor=null, query="", turn=0;
    const more=btn("Показать ещё дела", () => load(true)); more.hidden=true;
    const createName = field("Название нового дела","input",150);
    const createForm=el("form",undefined,"pf-section pf-inbox-form");
    const create=el("button","Создать дело","pf-button"); create.type="submit";
    createName.input.required=true; createForm.append(createName.box,create);
    host.append(form,list,more,feedback,createForm);
    async function load(append=false) {
      const serial=++turn;
      if (!append) query=search.input.value.trim();
      const params=new URLSearchParams({q:query});
      if (append && cursor) params.set("before",cursor);
      more.disabled=true;
      try {
        const data=await api("?"+params);
        if (!host.isConnected || serial!==turn) return;
        if (!append) list.replaceChildren();
        feedback.textContent=!append && !data.items.length ? (query ? "Совпадений нет." : "Дел пока нет.") : "";
        for (const item of data.items) {
          const row=el("article",undefined,"pf-subsection");
          row.append(btn(item.title,b=>select(item,b)));
          if (item.next_step) row.append(el("p","Дальше — "+item.next_step));
          if (item.waiting) row.append(el("p","Ждём — "+item.waiting));
          list.append(row);
        }
        cursor=data.before; more.hidden=!cursor;
      } catch(e) { if (serial===turn) feedback.textContent=e.message; }
      finally { if (serial===turn) more.disabled=false; }
    }
    async function select(item,control) {
      control.disabled=true;
      try { await choose(item); }
      catch(e) { feedback.textContent=e.message; }
      finally { control.disabled=false; }
    }
    form.onsubmit=e=>{ e.preventDefault();load(); };
    const createCase=sendOnce("");
    createForm.onsubmit=async e=>{
      e.preventDefault();
      const title=createName.input.value.trim(); if (!title || create.disabled) return;
      create.disabled=true;
      try {
        const item=await createCase({title});
        createName.input.value="";
        await load();
        await choose(item);
      } catch(error){feedback.textContent=error.message;}
      finally{create.disabled=false;}
    };
    return load();
  }

  function linkButton(read) {
    const feedback=message(), group=el("span",undefined,"pf-button-row");
    group.append(btn("Прикрепить к делу",()=>{
      const ref=read(), dialog=el("dialog",undefined,"pf-document-reader");
      dialog.setAttribute("aria-label","Выберите дело");
      const header=el("header");
      header.append(el("h2","Выберите дело"),btn("Закрыть",()=>dialog.close()));
      const list=el("article");
      dialog.append(header,list); document.body.append(dialog); dialog.showModal();
      dialog.addEventListener("close",()=>dialog.remove(),{once:true});
      dialog.addEventListener("keydown",event=>{if(event.key==="Escape") event.stopPropagation();});
      const eventId=id();
      caseList(list,async item=>{
        await api("/"+item.id+"/events","POST",{kind:"source",source:ref,request_id:eventId});
        feedback.textContent="В деле «"+item.title+"».";
        dialog.close();
      });
    }),feedback);
    return group;
  }

  async function openTask(taskId) {
    const record=await window.JarvisAPI.requestJSON("/api/tasks/"+taskId,{ttl:0});
    if (await window.ProductivityShell.navigate("tasks")) window.ProductivityShell.openContext("task",record);
  }
  function showRecord(label,title,content) {
    const dialog=el("dialog",undefined,"pf-document-reader");
    dialog.setAttribute("aria-label",label);
    dialog.append(el("h2",title),content,btn("Закрыть",()=>dialog.close()));
    document.body.append(dialog);dialog.showModal();
    dialog.addEventListener("close",()=>dialog.remove(),{once:true});
  }
  function showQuote(quote) {
    const content=el("p",undefined,"pf-inbox-text");
    content.append(quote.before,el("mark",quote.quote),quote.after);
    showRecord("Исходная реплика",quote.note+" · строка "+quote.line,content);
  }

  async function openSource(path,event) {
    const {source,record}=await api(path+"/sources/"+event.id);
    const shell=window.ProductivityShell;
    switch(source.kind) {
      case "task":
        if(await shell.navigate("tasks")) shell.openContext("task",record);
        break;
      case "attachment": await window.SputnikInbox.openAttachment({...source,name:record.name}); break;
      case "passage": await window.SputnikDocument.open({...source,path:record.path}); break;
      case "meeting":
        if (record?.archived) {
          const when = record.all_day ? record.start : new Date(record.start).toLocaleString("ru-RU",{timeZone:"Asia/Krasnoyarsk"});
          const saved = el("section");
          saved.append(el("p",[when,record.location].filter(Boolean).join(" · ")),
                       el("p","Данные встречи на момент прикрепления к делу.","pf-source-note"));
          showRecord("Сохранённая встреча",record.title,saved);
        } else shell.openLegacy("meeting",{id:source.id,source:source.source});
        break;
      case "inbox": await shell.navigate("inbox",{resume:{item:record,focus:true}}); break;
      case "quote": showQuote(record); break;
    }
  }
  function taskState(task) {
    return [task.received ? "Результат получен" : task.done ? "Выполнено" :
      task.received===0 ? "На контроле" : "В плане", task.due].filter(Boolean).join(" · ");
  }

  function questionPanel(path, initial, refresh) {
    const panel = el("section", undefined, "pf-subsection");
    panel.setAttribute("aria-label", "Открытые вопросы");
    const list = el("div"), feedback = message(), forms = new Map();
    const more = btn("Ещё открытые вопросы", loadMore);
    let cursor, generation = 0;

    function questionForm(label, action, data) {
      const form = el("form", undefined, "pf-inbox-form");
      const fieldText = field(label, "textarea", 4000);
      fieldText.input.required = true;
      fieldText.input.rows = 2;
      const submit = el("button", action, "pf-button");
      submit.type = "submit";
      form.append(fieldText.box, submit);
      const send = sendOnce(path + "/events");
      form.onsubmit = async event => {
        event.preventDefault();
        if (!fieldText.input.value.trim() || submit.disabled) return;
        submit.disabled = true;
        fieldText.input.readOnly = true;
        try {
          await send({...data, text:fieldText.input.value});
          fieldText.input.value = "";
          feedback.textContent = data.kind === "answer" ? "Ответ сохранён в истории." : "Вопрос добавлен.";
          await refresh();
        } catch(error) { feedback.textContent = error.message; }
        finally { submit.disabled = false; fieldText.input.readOnly = false; }
      };
      return form;
    }
    function questionRow(question) {
      if (!forms.has(question.id)) {
        const row = el("article", undefined, "pf-subsection"), details = el("details");
        details.append(el("summary", "Ответить"), questionForm("Ответ на вопрос", "Закрыть с ответом",
                       {kind:"answer", question_id:question.id}));
        row.append(el("p", question.text, "pf-inbox-text"), details);
        forms.set(question.id, row);
      }
      return forms.get(question.id);
    }
    function draw(page, append=false) {
      if (!append) {
        generation++;
        const visible = new Set(page.items.map(question => question.id));
        for (const key of forms.keys()) if (!visible.has(key)) forms.delete(key);
        list.replaceChildren();
        if (!page.items.length) list.append(el("p", "Открытых вопросов нет."));
      }
      list.append(...page.items.map(questionRow));
      cursor = page.before;
      more.hidden = !cursor;
    }
    async function loadMore() {
      const current = generation;
      more.disabled = true;
      try {
        const page = await api(path + "/questions?before=" + cursor);
        if (panel.isConnected && current === generation) draw(page, true);
      } catch(error) { feedback.textContent = error.message; }
      finally { more.disabled = false; }
    }
    panel.append(el("h3", "Открытые вопросы"), list, more,
                 questionForm("Новый вопрос", "Задать вопрос", {kind:"question"}), feedback);
    draw(initial);
    return {panel, draw};
  }

  async function mount(host, identity) {
    const root=el("section",undefined,"pf-section");host.replaceChildren(root);
    const open=item=>window.ProductivityShell.navigate("cases",{caseId:item.id});
    if (!identity) return caseList(root,open);
    const path="/"+identity;
    const {case:item,history,questions}=await api(path);
    if (!root.isConnected) return;

    const back=btn("Все дела",()=>window.ProductivityShell.navigate("cases"));
    root.append(back,el("h2",item.title));
    const next=field("Ближайший шаг","input",500), waiting=field("От кого и чего ждём","input",500);
    next.input.value=item.next_step; waiting.input.value=item.waiting;
    const stateForm=el("form",undefined,"pf-inbox-form");
    const status=message(), save=el("button","Сохранить состояние","pf-button");save.type="submit";
    stateForm.append(next.box,waiting.box,save,status);
    const eventForm=el("form",undefined,"pf-inbox-form");
    const entry=field("Добавить в историю","textarea",4000); entry.input.rows=2;entry.input.required=true;
    const kind=el("select",undefined,"pf-search-input"); kind.setAttribute("aria-label","Вид записи");
    kind.add(new Option("Заметка","note"));kind.add(new Option("Результат","result"));
    const add=el("button","Записать","pf-button");add.type="submit";
    const reply=message();eventForm.append(entry.box,kind,add,reply);
    const events=el("div"), notice=message(), more=btn("Предыдущие записи",()=>older());
    more.hidden=!history.before;
    const openQuestions = questionPanel(path, questions, reloadHistory);
    root.append(openQuestions.panel,stateForm,eventForm,el("h3","История дела"),events,more,notice);
    let revision=item.version,cursor=null,sequence=0;
    const refresh=btn("Обновить карточку",()=>open(item));root.insertBefore(refresh,events);
    function row(event) {
      const section=el("article",undefined,"pf-subsection");
      const time=new Date(event.stamp).toLocaleString("ru-RU",{timeZone:"Asia/Krasnoyarsk",dateStyle:"short",timeStyle:"short"});
      const source=event.kind==="source";
      const type=source ? kinds[event.data.kind] : {note:"Заметка",status:"Состояние",result:"Результат",question:"Вопрос",answer:"Ответ на вопрос"}[event.kind];
      section.append(el("p",time+" · "+type,"pf-source-note"));
      if (source) {
        section.append(btn(event.task?.text || event.title,async b=>{
          b.disabled=true;try{await openSource(path,event);}catch(e){notice.textContent=e.message;}finally{b.disabled=false;}
        }));
        if (event.data.kind==="task") section.append(el("p",event.task ? taskState(event.task) : "Задача удалена."));
        for (const task of event.related_tasks || []) {
          section.append(btn(task.text,()=>openTask(task.id).catch(e=>{notice.textContent=e.message;})),
                         el("span"," · "+taskState(task),"pf-source-note"));
        }
        const remove=btn("Отвязать источник",async b=>{
          b.disabled=true;
          try{await api(path+"/sources/"+event.id,"DELETE");await reloadHistory();}
          catch(e){notice.textContent=e.message;b.disabled=false;}
        });
        section.append(remove);
      } else if (event.kind==="answer") {
        section.append(el("p",event.title,"pf-source-note"), el("p",event.data.text,"pf-inbox-text"));
      } else if (event.kind==="status") {
        section.append(el("p","Дальше — "+(event.data.next_step||"не указан")),
                       el("p","Ждём — "+(event.data.waiting||"ответов нет")));
      } else section.append(el("p",event.data.text,"pf-inbox-text"));
      return section;
    }
    function draw(page,append=false) {
      if(!append)events.replaceChildren();
      if(!append&&!page.items.length)events.append(el("p","Записей пока нет."));
      events.append(...page.items.map(row));cursor=page.before;more.hidden=!cursor;
    }
    async function reloadHistory() {
      const seq=++sequence;
      const fresh=await api(path);
      if (root.isConnected && seq === sequence) {
        draw(fresh.history);
        openQuestions.draw(fresh.questions);
      }
    }
    async function older() {
      const seq=++sequence;
      more.disabled=true;
      try{const fresh=await api(path+"?before="+cursor);if(root.isConnected&&seq===sequence)draw(fresh.history,true);}
      catch(e){notice.textContent=e.message;}
      finally{more.disabled=false;}
    }
    draw(history);
    const updateState=sendOnce(path+"/events"), addEntry=sendOnce(path+"/events");
    stateForm.onsubmit=async e=>{
      e.preventDefault(); if(save.disabled)return;
      save.disabled=true;
      try {
        await updateState({kind:"status",version:revision,next_step:next.input.value,waiting:waiting.input.value});
        revision++;status.textContent="Сохранено.";await reloadHistory();
      }catch(error){status.textContent=error.message;}
      finally{save.disabled=false;}
    };
    eventForm.onsubmit=async e=>{
      e.preventDefault(); if(add.disabled||!entry.input.value.trim())return;
      add.disabled=true;entry.input.readOnly=true;
      try {
        await addEntry({kind:kind.value,text:entry.input.value});
        entry.input.value="";reply.textContent="Запись добавлена.";await reloadHistory();
      }catch(error){reply.textContent=error.message;}
      finally{add.disabled=false;entry.input.readOnly=false;}
    };
  }

  window.SputnikCases={mount,linkButton};
})();
