"""One news article in headless Chromium, run with the browser venv (~/tools/browser-venv):

    news_page.py <url> <screenshot.png>

Prints JSON {ok, title, text, url, why}: the article's readable text (the <article> element when there is one,
else the page body) and a phone-sized screenshot of its top (1080x1920), shown in the video the way a journal
video shows the paper's first page (app/services/ai_news.py). A human check is never got round: ok false then.
"""

import json
import sys
import time

from playwright.sync_api import sync_playwright

UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
      "Version/17.5 Mobile/15E148 Safari/604.1")


def main() -> None:
    url, shot = sys.argv[1], sys.argv[2]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA, viewport={"width": 540, "height": 960}, device_scale_factor=2, locale="en-US")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            time.sleep(6)
            title = page.title()
            if any(w in title.lower() for w in ("just a moment", "attention required", "verify you are human", "captcha")):
                print(json.dumps({"ok": False, "why": "human check", "title": title}))
                return
            # cookie / consent dialogs (some sit in an iframe): agree, then hide whatever still floats over the page
            for frame in page.frames:
                for label in ("Accept", "Accept all", "Accept All", "I Accept", "I agree", "Agree", "AGREE", "OK", "Got it",
                              "Continue", "同意", "接受", "我知道了"):
                    try:
                        button = frame.get_by_role("button", name=label, exact=True)
                        if button.count() and button.first.is_visible():
                            button.first.click(timeout=3000)
                            time.sleep(1)
                    except Exception:  # noqa: BLE001
                        pass
            page.add_style_tag(content="[id*=consent i],[class*=consent i],[id*=cookie i],[class*=cookie i],[aria-modal=true],"
                                       "[role=dialog]{display:none!important}")
            page.evaluate("""() => {
                for (const e of document.querySelectorAll('body *')) {
                    const st = getComputedStyle(e);
                    if ((st.position === 'fixed' || st.position === 'sticky') && e.getBoundingClientRect().height < window.innerHeight * 0.9)
                        e.style.setProperty('display', 'none', 'important');
                }
                document.documentElement.style.overflow = 'auto'; document.body.style.overflow = 'auto';
                const h = document.querySelector('article h1, main h1, h1');
                // the site's own header and menus above the headline are cut in half by the frame: hide them
                for (const e of document.querySelectorAll('header, nav, [role=banner], [role=navigation]'))
                    if (!h || !e.contains(h)) e.style.setProperty('display', 'none', 'important');
                // everything above the headline goes (a site's wordmark, ads, menus were cut in half by the frame,
                // 2026-11-24): the screenshot starts at the story itself
                if (h) {
                    const hTop = h.getBoundingClientRect().top + window.scrollY;
                    for (const e of document.querySelectorAll('body *')) {
                        if (e.contains(h) || h.contains(e)) continue;
                        const r = e.getBoundingClientRect();
                        if (r.height && r.bottom + window.scrollY <= hTop + 1) e.style.setProperty('visibility', 'hidden', 'important');
                    }
                    const now = h.getBoundingClientRect().top + window.scrollY;
                    window.scrollTo(0, Math.max(0, now - 190));  // room for the source badge laid over the top
                }
            }""")
            time.sleep(1.5)
            text = page.evaluate("""() => {
                const main = document.querySelector('article') || document.querySelector('main') || document.body;
                return (main.innerText || '').replace(/\\n{3,}/g, '\\n\\n').slice(0, 20000);
            }""")
            page.screenshot(path=shot)
            print(json.dumps({"ok": len(text) > 400, "title": title, "text": text, "url": page.url,
                              "why": "" if len(text) > 400 else "page has almost no text"}, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"ok": False, "why": f"{type(exc).__name__}: {str(exc)[:200]}"}))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
