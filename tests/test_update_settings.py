"""Управление доставкой выпусков через локальный кабинет."""

from pathlib import Path
from urllib.parse import urlsplit

import pytest

import app


def test_cabinet_uses_fixed_updater_actions(monkeypatch):
    from scripts import install_update_agent
    calls = []

    def invoke(script, action):
        calls.append((script, action))
        return {"ok": True, "current": "1.0.0", "state": "current"}

    monkeypatch.setattr(app, "_update_command", invoke)
    monkeypatch.setattr(install_update_agent, "status",
                        lambda project: {"enabled": False, "bound_elsewhere": False})
    client = app.app.test_client()
    assert client.get("/api/updates").json["automatic"]["enabled"] is False
    assert client.post("/api/updates/automatic", json={"enabled": "false"}).status_code == 400
    assert client.post("/api/updates/automatic", json={"enabled": True}).json["ok"]
    assert client.post("/api/updates/check").json["ok"]
    assert client.post("/api/updates/automatic", json={"enabled": False}).json["ok"]
    assert calls == [("sputnik_update.py", "status"), ("install_update_agent.py", "enable"),
                     ("sputnik_update.py", "sync"), ("install_update_agent.py", "disable")]


def test_settings_shows_pending_version_and_auto_toggle_in_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    interface = Path(__file__).resolve().parents[1] / "interface"
    state = {"ok": True, "current": "1.0.0", "pending": None, "message": "Готово.",
             "automatic": {"enabled": False, "bound_elsewhere": False}}
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Для проверки нужен Chromium Playwright")
        with driver.chromium.launch(executable_path=driver.chromium.executable_path) as browser:
            page = browser.new_page(reduced_motion="reduce")
            def serve(route):
                req = route.request
                url = urlsplit(req.url)
                if url.hostname != "sputnik.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=interface / "index.html", content_type="text/html")
                if url.path.startswith("/assets/"):
                    return route.fulfill(path=interface / "assets" / Path(url.path).name)
                if url.path == "/api/updates/automatic":
                    state["automatic"]["enabled"] = req.post_data_json["enabled"]
                if url.path == "/api/updates/check":
                    state["pending"] = "1.1.0"
                return route.fulfill(json=state if url.path.startswith("/api/updates") else {})

            page.route("**/*", serve)
            page.goto("http://sputnik.test/")
            page.locator('#app-sidebar [data-pf-view="settings"]').click()
            playwright.expect(page.get_by_text("Версия на этом Mac · 1.0.0")).to_be_visible()
            page.get_by_role("button", name="Включить автообновление").click()
            playwright.expect(page.get_by_role("button", name="Выключить автообновление")).to_be_visible()
            page.get_by_role("button", name="Проверить обновления").click()
            playwright.expect(page.get_by_text("Версия 1.1.0 готова.", exact=False)).to_be_visible()
