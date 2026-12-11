"""Открытие найденного места из оболочки с реальным локальным HTTP API."""

from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import agent_core
import app as cabinet


def test_folder_choice_belongs_to_profile_and_cancel_keeps_previous(tmp_path, monkeypatch):
    folder = tmp_path / "Выбранные заметки"
    folder.mkdir()
    profile = tmp_path / "knowledge"
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(profile))
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", "")
    monkeypatch.setattr(cabinet.sys, "platform", "darwin")
    outputs = iter([str(folder) + "\n", "\n"])
    monkeypatch.setattr(cabinet.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=next(outputs)))
    client = cabinet.app.test_client()
    assert client.post("/api/index/choose-folder").get_json() == {"folder": folder.name}
    assert Path(agent_core.selected_document_root()) == folder
    assert client.post("/api/index/choose-folder").get_json() == {"cancelled": True}
    assert Path(agent_core.selected_document_root()) == folder
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "fresh"))
    assert agent_core.selected_document_root() == ""


def test_chat_search_links_open_after_reload_without_copying_passage(tmp_path, monkeypatch):
    source = tmp_path / "documents"
    source.mkdir()
    (source / "заметка.txt").write_text("Проверка фонаря завершена.", encoding="utf-8")
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "index"))
    monkeypatch.setattr(cabinet, "CHAT_FILE", str(tmp_path / "chat.json"))
    agent_core.index_workspace(str(source))

    client = cabinet.app.test_client()
    response = client.post("/api/chat", json={"message": "Найди в документах: фонарь"}).get_json()
    hit, = response["documents"]
    url = f"/api/index/passage/{hit['source_id']}/{hit['position']}"
    assert client.get(url).get_json()["text"] == "Проверка фонаря завершена."
    history = client.get("/api/chat/history").get_json()["messages"]
    assert history[-1]["documents"] == [hit] and "snippet" not in hit
    assert "Проверка фонаря завершена." not in str(history)


def test_open_late_document_passage_from_search_in_browser(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from werkzeug.serving import make_server

    source = tmp_path / "documents"
    source.mkdir()
    doc = source / "Инструкция.md"
    passage = "Метка проверки находится в последнем абзаце."
    doc.write_text(("Вступительная часть для примера.\n\n" * 100) + passage, encoding="utf-8")
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "knowledge"))
    agent_core.index_workspace(str(source))
    server = make_server("127.0.0.1", 0, cabinet.app, threaded=True)
    port = server.server_port
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setitem(cabinet.app.config, "SERVER_NAME", f"127.0.0.1:{port}")
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with playwright.sync_playwright() as driver:
            chromium = driver.chromium
            if not Path(chromium.executable_path).is_file():
                pytest.skip("Для проверки нужен Chromium Playwright")
            with chromium.launch(executable_path=chromium.executable_path) as browser:
                page = browser.new_page(reduced_motion="reduce")
                page.set_default_timeout(7000)

                def serve(route):
                    url = urlsplit(route.request.url)
                    if url.hostname != "127.0.0.1" or url.port != port:
                        return route.abort()
                    if url.path.startswith("/api/") and not (
                        url.path.startswith("/api/index/passage/") or url.path == "/api/memory/search/all"
                    ):
                        return route.fulfill(json={})
                    return route.continue_()

                page.route("**/*", serve)
                page.goto(f"http://127.0.0.1:{port}/")
                page.locator('#app-sidebar [data-pf-view="memory"]').click()
                search = page.get_by_role("searchbox", name="Поиск в памяти")
                search.fill("метка проверки")
                search.press("Enter")
                hit = page.get_by_role("button", name="Инструкция.md", exact=False)
                hit.click()
                dialog = page.get_by_role("dialog", name="Найденное место в документе")
                playwright.expect(dialog.locator(".pf-found-passage")).to_contain_text(passage)
                playwright.expect(dialog.locator("mark").first).to_be_in_viewport()
                dialog.get_by_role("button", name="Закрыть").click()
                playwright.expect(hit).to_be_focused()
                doc.unlink()
                hit.click()
                playwright.expect(dialog).to_contain_text("Файл изменён или недоступен")
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()
