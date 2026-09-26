# -*- coding: utf-8 -*-
"""
Открыть браузер агента, чтобы один раз войти в свои кабинеты
(Bitrix24, Avito и т.д.). Логины сохраняются в профиле — после этого
агенты через инструмент browser_page видят страницы под вашим логином.

Запуск:  python3 login_browser.py
Когда войдёте во все нужные сайты — просто закройте окно браузера.
"""

import config


def main() -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Сначала установи Playwright:")
        print("  pip3 install playwright && python3 -m playwright install chromium")
        return

    print("Открываю браузер агента. Войди в нужные кабинеты (Bitrix24, Avito...).")
    print("Когда закончишь — закрой окно браузера. Логины сохранятся.")

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            config.BROWSER_PROFILE_DIR, headless=False,
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.bitrix24.ru")
        # Ждём, пока пользователь закроет окно
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
        ctx.close()

    print("Готово. Профиль сохранён:", config.BROWSER_PROFILE_DIR)


if __name__ == "__main__":
    main()
