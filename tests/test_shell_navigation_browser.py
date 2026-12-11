"""Клавиатура и состояния ошибок оболочки на синтетических HTTP-ответах."""

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest


INTERFACE = Path(__file__).resolve().parents[1] / "interface"


def test_mobile_commands_leave_overlays_and_preserve_keyboard_focus():
    playwright = pytest.importorskip("playwright.sync_api")
    expect = playwright.expect
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Для проверки нужен установленный Chromium Playwright")
        browser = driver.chromium.launch(executable_path=driver.chromium.executable_path)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            page.set_default_timeout(3000)
            failures = set()

            def serve(route):
                # Обслуживаем запросы в памяти, включая ошибки двух API, без сокетов.
                url = urlsplit(route.request.url)
                if url.hostname != "jarvis.test":
                    return route.abort()
                if url.path == "/":
                    return route.fulfill(path=INTERFACE / "index.html", content_type="text/html")
                if "/assets/" in url.path:
                    asset = INTERFACE / "assets" / Path(url.path).name
                    if asset.is_file():
                        return route.fulfill(path=asset)
                if url.path in failures:
                    return route.fulfill(status=503, json={"error": "Сервис временно недоступен"})
                payloads = {
                    "/api/local-models": {"ok": True, "options": []},
                    "/api/chat/history": {"messages": []},
                    "/api/files": {"files": []},
                    "/api/tasks": {"tasks": []},
                    "/api/clients": {"clients": []},
                }
                return route.fulfill(json=payloads.get(url.path, {}))

            def command(name):
                page.keyboard.press("Meta+k")
                query = page.locator("#palette-query")
                expect(query).to_be_focused()
                query.fill(name)
                query.press("Enter")

            page.route("**/*", serve)
            page.goto("http://jarvis.test/")
            page.get_by_role("button", name="Открыть чат").click()
            command("Клиенты")
            expect(page.locator("#chat-workspace")).not_to_have_class(re.compile(r"\bopen\b"))
            expect(page.locator("#pf-section-title")).to_be_focused()

            command("Настройки")
            expect(page.locator("#pf-section-title")).to_have_text("Настройки")
            expect(page.locator("#pf-view")).to_have_attribute("aria-busy", "false")
            page.locator("#pf-view").get_by_text("Дополнительные инструменты", exact=True).click()
            calendar = page.get_by_role("button", name="Календарь", exact=True)
            calendar.click()
            page.keyboard.press("Escape")
            expect(calendar).to_be_focused()
            calendar.click()
            command("Финансы")
            expect(page.locator("#overlay.show")).to_have_count(0)
            expect(page.locator("#pf-section-title")).to_have_text("Финансы")
            expect(page.locator("#pf-section-title")).to_be_focused()

            command("Создать цель")
            title = page.locator("#cc-goal-title")
            expect(title).to_be_focused()
            expect(title).to_be_in_viewport()
            command("Спросить Джарвиса")
            command("Файлы проекта")
            expect(page.locator("#overlay.show")).to_be_visible()
            expect(page.locator("#chat-workspace.open")).to_have_count(0)
            expect(page.locator("#fileStatus")).to_have_text("Доступных файлов проекта пока нет.")
            expect(page.locator("#fileSave")).to_be_hidden()

            failures.add("/api/tasks")
            command("Задачи")
            view = page.locator("#pf-view")
            expect(view).to_contain_text("Не удалось загрузить задачи")
            failures.clear()
            view.get_by_role("button", name="Повторить").click()
            expect(view).to_contain_text("В этой группе задач нет")

            failures.add("/api/actions")
            command("Решения")
            expect(view).to_contain_text("Часть очередей решений недоступна")
            expect(view).not_to_contain_text("Очередь чиста")
            command("Память")
            tab = page.locator('[data-memory-tab="important"]')
            tab.focus()
            tab.press("ArrowLeft")
            expect(page.locator('[data-memory-tab="search"]')).to_be_focused()
        finally:
            browser.close()


def test_today_task_actions_preserve_draft_and_respect_navigation():
    playwright = pytest.importorskip("playwright.sync_api")
    expect = playwright.expect
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Для проверки нужен установленный Chromium Playwright")
        browser = driver.chromium.launch(executable_path=driver.chromium.executable_path)
        try:
            page = browser.new_page(viewport={"width": 1150, "height": 850}, reduced_motion="reduce")
            page.set_default_timeout(3000)
            tasks = [
                {"id": i, "text": f"Проверить пример {i}", "bucket": "today", "done": False}
                for i in (1, 2)
            ]
            writes = []

            def serve(route):
                path = urlsplit(route.request.url).path
                if urlsplit(route.request.url).hostname != "jarvis.test":
                    return route.abort()
                if path == "/":
                    return route.fulfill(path=INTERFACE / "index.html", content_type="text/html")
                if "/assets/" in path:
                    asset = INTERFACE / "assets" / Path(path).name
                    if asset.is_file():
                        return route.fulfill(path=asset)
                if path == "/api/day/action":
                    writes.append(route)
                    return
                if path == "/api/day/overview":
                    active = [item for item in tasks if not item["done"]]
                    return route.fulfill(json={
                        "focus": active[0] if active else None,
                        "timeline": tasks,
                        "summary": {"active": len(active), "completed_today": len(tasks) - len(active)},
                    })
                if path == "/api/tasks/preview":
                    return route.fulfill(json={"text": route.request.post_data_json["text"]})
                if path == "/api/tasks":
                    return route.fulfill(json={"tasks": tasks})
                return route.fulfill(json={})

            page.route("**/*", serve)
            page.goto("http://jarvis.test/")
            view = page.locator("#pf-view")
            draft = view.get_by_label("Что нужно сделать?")
            draft.fill("Незаконченная задача")
            focus_controls = view.locator('#pf-now-section [data-task-id="1"]')
            plan_controls = view.locator('#pf-today-section [data-task-id="1"]')
            complete = focus_controls.get_by_role("button", name="Готово")
            with page.expect_request("**/api/day/action"):
                complete.press("Enter")
            expect(plan_controls.get_by_role("button", name="На завтра")).to_be_disabled()
            expect(complete).to_be_disabled()
            assert len(writes) == 1
            assert writes[0].request.post_data_json == {"action": "complete", "task_id": 1}
            writes[0].fulfill(status=503, json={"error": "Сервис недоступен"})
            expect(view.get_by_role("status").filter(has_text="Не удалось подтвердить")).to_be_visible()
            expect(complete).to_be_enabled()
            expect(complete).to_be_focused()

            with page.expect_request("**/api/day/action"):
                complete.press("Enter")
            tasks[0]["done"] = True
            writes[1].fulfill(json={"ok": True})
            expect(view.locator("#pf-now-section")).to_contain_text("Проверить пример 2")
            expect(view.locator("#pf-today-section")).to_contain_text("Выполнено сегодня: 1")
            expect(view.get_by_role("status").filter(has_text="Задача выполнена.")).to_be_visible()
            expect(draft).to_have_value("Незаконченная задача")
            expect(draft).to_be_focused()

            # Завершение старого запроса после перехода не меняет открытый раздел.
            with page.expect_request("**/api/day/action"):
                view.locator('#pf-now-section [data-task-id="2"]').get_by_role("button", name="На завтра").click()
            assert writes[2].request.post_data_json == {"action": "tomorrow", "task_id": 2}
            page.locator('#app-sidebar [data-pf-view="tasks"]').click()
            search = view.get_by_role("searchbox", name="Поиск задач")
            search.fill("пример")
            with page.expect_response("**/api/tasks?include_done=1"):
                writes[2].fulfill(json={"ok": True})
            expect(page.locator("#pf-section-title")).to_have_text("Задачи")
            expect(search).to_have_value("пример")
            expect(search).to_be_focused()
        finally:
            browser.close()
