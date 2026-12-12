(() => {
  "use strict";

  function element(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  }

  function highlightedPassage(text, ranges) {
    const paragraph = document.createElement("p");
    paragraph.className = "pf-found-passage";
    const characters = Array.from(text);
    let offset = 0;
    for (const [start, end] of ranges || []) {
      if (!Number.isInteger(start) || !Number.isInteger(end) ||
          start < offset || start >= end || end > characters.length) continue;
      paragraph.append(characters.slice(offset, start).join(""),
        element("mark", characters.slice(start, end).join("")));
      offset = end;
    }
    paragraph.append(characters.slice(offset).join(""));
    return paragraph;
  }

  async function open(item) {
    const dialog = document.createElement("dialog");
    dialog.className = "pf-document-reader";
    dialog.setAttribute("aria-label", "Найденное место в документе");
    const header = document.createElement("header");
    const close = element("button", "Закрыть");
    close.type = "button";
    close.className = "pf-button pf-secondary-action";
    close.addEventListener("click", () => dialog.close());
    header.append(element("h2", item.path), close);
    const body = document.createElement("article");
    body.append(element("p", "Открываю фрагмент…"));
    dialog.append(header, body);
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    // Родительский лист сохраняет результаты и фокус после закрытия читателя.
    dialog.addEventListener("keydown", event => {
      if (event.key === "Escape") event.stopPropagation();
    });
    document.body.append(dialog);
    dialog.showModal();
    try {
      const data = await window.JarvisAPI.requestJSON(
        "/api/index/passage/" + encodeURIComponent(item.source_id) + "/" + item.position
      );
      if (!dialog.open) return;
      if (window.SputnikHandoff) header.insertBefore(window.SputnikHandoff.sendButton(() => ({
        kind:"passage", source_id:item.source_id, position:item.position, highlights:item.highlights || []
      })), close);
      if (window.SputnikCases) header.insertBefore(window.SputnikCases.linkButton(() => ({
        kind:"passage", source_id:item.source_id, position:item.position, highlights:item.highlights || []
      })), close);
      const selected = highlightedPassage(data.text, item.highlights);
      body.replaceChildren(element("p", data.label));
      if (data.before) body.append(element("p", data.before));
      body.append(selected);
      if (data.after) body.append(element("p", data.after));
      (selected.querySelector("mark") || selected).scrollIntoView({ block: "center" });
    } catch (error) {
      if (dialog.open) body.replaceChildren(element("p", error.message || "Не удалось открыть документ."));
    }
  }

  window.SputnikDocument = { open };
})();
