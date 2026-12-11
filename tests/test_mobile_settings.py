"""Настройки Android остаются локальными, сетевой сервис привязан к одному профилю."""

from pathlib import Path
import plistlib
import subprocess
from urllib.parse import urlsplit

import pytest

import app
from scripts import install_mobile_agent as mobile


def test_only_private_active_interfaces(monkeypatch):
    report = """lo0: flags=1<UP,LOOPBACK>
    inet 127.0.0.1 netmask 0xff000000
en0: flags=3<UP,RUNNING>
    inet 192.168.0.24 netmask 0xffffff00
    inet 203.0.113.9 netmask 0xffffff00
utun4: flags=3<UP,POINTOPOINT>
    inet 100.64.0.7 netmask 0xffffffff
en1: flags=0<BROADCAST>
    inet 10.0.0.1 netmask 0xff000000
"""
    monkeypatch.setattr(mobile.sys, "platform", "darwin")
    monkeypatch.setattr(mobile.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, report))
    assert [item["host"] for item in mobile.interface_choices()] == ["192.168.0.24", "100.64.0.7"]


def test_lifecycle_is_exclusive_and_preserves_only_profile_paths(monkeypatch, tmp_path):
    path = tmp_path / "launchd/agent.plist"
    project = tmp_path / "profile"
    python = project / ".venv/bin/python3"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(mobile.sys, "platform", "darwin")
    monkeypatch.setattr(mobile, "_plist", lambda: path)
    monkeypatch.setattr(mobile, "interface_choices", lambda: [{"host": "10.0.0.3", "label": "LAN"}])
    monkeypatch.setattr(mobile, "_loaded", lambda: subprocess.CompletedProcess([], 1, ""))
    monkeypatch.setattr(mobile.lifecycle, "_launchctl", lambda *args: 0)
    monkeypatch.setenv("JARVIS_DB_FILE", str(tmp_path / "example.db"))
    with pytest.raises(mobile.MobileAgentError):
        mobile.configure(project, True, "0.0.0.0")
    assert mobile.configure(project, True, "10.0.0.3")["enabled"]
    job = plistlib.loads(path.read_bytes())
    assert job["KeepAlive"] and job["RunAtLoad"] and job["ProgramArguments"][-3:] == ["serve", "--host", "10.0.0.3"]
    assert job["EnvironmentVariables"]["JARVIS_DB_FILE"] == str(tmp_path / "example.db")
    assert set(job["EnvironmentVariables"]) <= {"JARVIS_DB_FILE", "DIARY_NOTES_DIR", "PYTHON_DOTENV_DISABLED"}
    assert path.stat().st_mode & 0o077 == 0
    assert mobile.status(tmp_path / "other")["bound_elsewhere"]
    with pytest.raises(mobile.MobileAgentError):
        mobile.configure(tmp_path / "other", False)
    with pytest.raises(mobile.MobileAgentError):
        mobile.pairing(project)
    monkeypatch.setattr(mobile, "_listening", lambda *args: True)
    import mobile_companion
    monkeypatch.setattr(mobile_companion, "create_pairing", lambda p, host: "synthetic-pairing")
    assert mobile.pairing(project)["uri"] == "synthetic-pairing"
    assert not mobile.configure(project, False)["enabled"]
    assert not path.exists()


def test_background_yields_to_new_staged_release_only_when_idle(tmp_path, monkeypatch):
    stamp = [10]
    monkeypatch.setattr(mobile.time, "monotonic", lambda: stamp[0])
    busy = [True]
    monkeypatch.setattr(mobile.lifecycle, "_legacy_active", lambda *_: busy[0])
    should_stop = mobile._update_check(tmp_path)
    pending = tmp_path / ".sputnik-release/pending.json"
    pending.parent.mkdir()
    pending.touch()
    stamp[0] += 6
    assert not should_stop()
    busy[0] = False
    stamp[0] += 6
    assert should_stop()


def test_pairing_is_owner_only_and_uncached(monkeypatch):
    import mobile_companion
    monkeypatch.setattr(mobile, "pairing", lambda project: {"uri": "synthetic-once", "ok": True})
    client = app.app.test_client()
    assert client.get("/api/mobile/pair").status_code in (404, 405)
    assert client.post("/api/mobile/pair", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.post("/api/mobile/pair", headers={"Origin": "https://example.invalid"}).status_code == 403
    response = client.post("/api/mobile/pair")
    assert response.json["uri"] == "synthetic-once" and "no-store" in response.headers["Cache-Control"]
    assert client.post("/api/mobile/connection", json={"enabled": "false"}).status_code == 400
    def fail(project):
        raise mobile_companion.MobileError("Связь выключена.")
    monkeypatch.setattr(mobile, "pairing", fail)
    assert client.post("/api/mobile/pair").status_code == 409


def test_android_settings_can_pair_and_revoke_in_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    interface = Path(__file__).resolve().parents[1] / "interface"
    state = {"ok": True, "enabled": False, "device_count": 0, "host": None,
             "interfaces": [{"host": "10.0.0.4", "label": "Локальная сеть"}]}
    data = {"ok": True, "expires_in": 300, "uri": "sputnik://pair?example"}
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Нужен Chromium Playwright")
        with driver.chromium.launch(executable_path=driver.chromium.executable_path) as browser:
            page = browser.new_page()
            def route_request(route):
                url = urlsplit(route.request.url)
                if url.hostname != "sputnik.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=interface / "index.html", content_type="text/html")
                if url.path.startswith(("/assets/", "/vendor/")):
                    return route.fulfill(path=interface / url.path.lstrip("/"))
                if url.path == "/api/mobile/connection":
                    state.update(route.request.post_data_json)
                    state["listening"] = state["enabled"]
                if url.path == "/api/mobile/pair":
                    return route.fulfill(json=data)
                return route.fulfill(json=state if url.path.startswith("/api/mobile") else {})
            page.route("**/*", route_request)
            page.goto("http://sputnik.test/")
            page.locator('#app-sidebar [data-pf-view="settings"]').click()
            page.get_by_role("button", name="Включить связь").click()
            page.get_by_role("button", name="Подключить телефон").click()
            playwright.expect(page.get_by_label("Строка подключения")).to_have_value(data["uri"])
            playwright.expect(page.get_by_role("img", name="QR-код для подключения Android к этому Mac")).to_be_visible()
            page.on("dialog", lambda dialog: dialog.accept())
            page.get_by_role("button", name="Отозвать все привязки").click()
            playwright.expect(page.get_by_label("Строка подключения")).to_have_count(0)
            playwright.expect(page.get_by_text("Привязки отозваны.")).to_be_visible()
