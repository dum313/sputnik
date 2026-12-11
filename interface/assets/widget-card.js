(() => {
  "use strict";
  const params = new URLSearchParams(location.search);
  const kind = params.get("widget");
  const id = params.get("id");
  if (!["task", "pledge", "meeting"].includes(kind) || !id) return;

  async function openCard() {
    const shell = window.ProductivityShell;
    if (kind === "meeting") {
      const source = params.get("source");
      if (["local", "google"].includes(source)) shell.openLegacy("meeting", {id, source});
      return;
    }
    if (!/^[1-9][0-9]{0,18}$/.test(id)) return;
    try {
      const current = await shell.navigate("tasks");
      if (!current) return;
      const task = await window.JarvisAPI.requestJSON("/api/tasks/" + id, {ttl: 0, cache: "no-store"});
      shell.openContext("task", task);
    } catch (error) {
      window.JarvisDialog.error(error.message || "Не удалось открыть задачу на Mac.");
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", openCard, {once: true});
  else openCard();
})();
