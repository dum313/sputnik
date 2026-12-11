(() => {
  "use strict";
  async function mount(host, onChange) {
    const note = document.createElement("p");
    note.className = "hint";
    note.setAttribute("role", "status");
    const choose = document.createElement("button");
    const disconnect = document.createElement("button");
    choose.type = disconnect.type = "button";
    choose.className = disconnect.className = "btn";
    choose.textContent = "Выбрать файл календаря (.ics)";
    disconnect.textContent = "Отключить файл";
    disconnect.hidden = true;
    host.replaceChildren(note, choose, disconnect);

    function show(source) {
      note.textContent = source.configured
        ? "Источник встреч — " + source.filename + ". Спутник читает текущую версию файла."
        : "Можно выбрать экспорт календаря в формате .ics для работы без Google.";
      disconnect.hidden = !source.configured;
    }
    async function change(action) {
      choose.disabled = disconnect.disabled = true;
      try {
        const source = await window.JarvisAPI.requestJSON("/api/meeting-calendar/" + action, {
          method: "POST", timeoutMs: 185000
        });
        if (!source.cancelled && host.isConnected) {
          show(source);
          if (onChange) await onChange();
        }
      } catch (error) {
        note.textContent = error.message || "Не удалось изменить источник встреч.";
      } finally {
        choose.disabled = disconnect.disabled = false;
      }
    }
    choose.onclick = () => change("choose");
    disconnect.onclick = () => change("disconnect");
    choose.disabled = true;
    try { show(await window.JarvisAPI.requestJSON("/api/meeting-calendar")); }
    catch (error) { note.textContent = error.message || "Источник встреч недоступен."; }
    finally { choose.disabled = false; }
  }

  window.SputnikAgenda = { mount };
})();
