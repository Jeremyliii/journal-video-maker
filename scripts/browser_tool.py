"""Headless Chromium helper (Playwright), run with its own venv:

    ~/tools/browser-venv/bin/python scripts/browser_tool.py cookies <url> <cookies.txt>
    ~/tools/browser-venv/bin/python scripts/browser_tool.py links <url> <regex>
    ~/tools/browser-venv/bin/python scripts/browser_tool.py screenshot <url> <out.png> [--width W --height H]

cookies: visitor cookies a site sets for a real browser (Douyin wants them before
yt-dlp may read a video), written in the Netscape format yt-dlp reads.
links: hrefs of the rendered page that match the regex, one per line (fresh sample
videos for the platform health check).
screenshot: the first screen of a page (the article page shown in journal videos).

Kept free of app imports: the app's venv does not have Playwright.
"""

import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"


def _open(playwright, url: str, wait: float, width: int, height: int, scale: float = 1.0):
    browser = playwright.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
    context = browser.new_context(user_agent=UA, locale="zh-CN", viewport={"width": width, "height": height},
                                  device_scale_factor=scale)
    page = context.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=int(wait * 1000) + 15000)
    except Exception:  # pages with endless polling never go idle
        pass
    time.sleep(wait)
    return browser, context, page


def cookies(url: str, out: str, wait: float) -> None:
    with sync_playwright() as p:
        browser, context, _ = _open(p, url, wait, 1366, 900)
        jar = context.cookies()
        browser.close()
    lines = ["# Netscape HTTP Cookie File"]
    for c in jar:
        domain = c["domain"]
        lines.append("\t".join([
            domain, "TRUE" if domain.startswith(".") else "FALSE", c.get("path") or "/",
            "TRUE" if c.get("secure") else "FALSE", str(int(c["expires"]) if c.get("expires", -1) > 0 else 0),
            c["name"], c["value"],
        ]))
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"{len(jar)} cookies: {', '.join(sorted({c['name'] for c in jar}))[:300]}")


def links(url: str, pattern: str, wait: float) -> None:
    with sync_playwright() as p:
        browser, _, page = _open(p, url, wait, 1366, 900)
        page.mouse.wheel(0, 3000)
        time.sleep(2)
        hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        browser.close()
    seen = []
    for href in hrefs:
        if re.search(pattern, href) and href not in seen:
            seen.append(href)
    print("\n".join(seen))


def screenshot(url: str, out: str, wait: float, width: int, height: int) -> None:
    with sync_playwright() as p:
        browser, _, page = _open(p, url, wait, width, height, scale=2.0)
        for text in ("Accept all", "Accept All Cookies", "Accept", "I agree", "Agree", "同意", "接受"):
            try:  # cookie banners cover the article
                page.get_by_role("button", name=text, exact=False).first.click(timeout=1500)
                time.sleep(1)
                break
            except Exception:
                continue
        page.screenshot(path=out)
        print(page.title())
        browser.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["cookies", "links", "screenshot"])
    parser.add_argument("url")
    parser.add_argument("arg")
    parser.add_argument("--wait", type=float, default=6.0)
    parser.add_argument("--width", type=int, default=900)
    parser.add_argument("--height", type=int, default=1200)
    a = parser.parse_args()
    if a.command == "cookies":
        cookies(a.url, a.arg, a.wait)
    elif a.command == "links":
        links(a.url, a.arg, a.wait)
    else:
        screenshot(a.url, a.arg, a.wait, a.width, a.height)
    return 0


if __name__ == "__main__":
    sys.exit(main())
