"""Smoke-test the running dashboard without opening or reading a personal account."""
from playwright.sync_api import sync_playwright, expect


def main():
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        page.goto("http://127.0.0.1:8765/", wait_until="domcontentloaded")
        expect(page.locator("#message")).to_contain_text("برنامه آماده است")
        expect(page.locator("#filter option")).to_have_count(7)
        expect(page.locator('#progress')).to_be_visible()
        expect(page.locator('#start')).to_be_visible()
        # Do not submit credentials, start/cancel a job or inspect stored records.
        expect(page.locator('#password')).to_have_attribute('type', 'password')
        expect(page.locator('#otp')).to_have_attribute('type', 'password')
        assert not errors, "Dashboard JavaScript failed"
        print("Dashboard, API, in-app login controls and progress display: OK")
        browser.close()


if __name__ == "__main__":
    main()
