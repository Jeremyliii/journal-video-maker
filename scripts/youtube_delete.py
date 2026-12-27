"""A Short deleted from YouTube Studio (2026-12-10: the flush episode). The row is found by its video id.
--dry-run opens the confirmation and stops there.

    youtube_delete.py <video id> <out dir> [--dry-run]
"""
import argparse
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

CDP, STUDIO = "http://127.0.0.1:9222", "https://studio.youtube.com/"
ap = argparse.ArgumentParser()
ap.add_argument("video_id")
ap.add_argument("out")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
assert len(a.video_id) == 11
with sync_playwright() as p:
    page = p.chromium.connect_over_cdp(CDP).contexts[0].new_page()
    try:
        page.bring_to_front()
        page.goto(STUDIO, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(6000)
        ch = re.search(r"/channel/(UC[\w-]+)", page.url).group(1)
        page.goto(f"{STUDIO}channel/{ch}/videos/short", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_selector("ytcp-video-row", timeout=60000)
        page.wait_for_timeout(2000)
        row = page.locator("ytcp-video-row").filter(has=page.locator(f"a[href*='{a.video_id}']"))
        if row.count() != 1:
            page.screenshot(path=str(out / "list.png"))
            print("rows matching:", row.count())
            sys.exit(4)
        row.hover()
        page.wait_for_timeout(800)
        row.locator("ytcp-icon-button#menu-button, #menu-button, [aria-label='选项'], [aria-label='Options']").first.click()
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out / "menu.png"))
        items = page.locator("tp-yt-paper-item:visible, ytcp-text-menu tp-yt-paper-item")
        print("menu:", [items.nth(i).inner_text().strip() for i in range(items.count())])
        page.get_by_text(re.compile("永久删除|Delete forever")).first.click()
        page.wait_for_timeout(2000)
        page.screenshot(path=str(out / "confirm.png"))
        dialog = page.locator("ytcp-dialog:visible, tp-yt-paper-dialog:visible").last
        print("dialog:", dialog.inner_text()[:300].replace("\n", " | "))
        if a.dry_run:
            page.keyboard.press("Escape")
            sys.exit(0)
        dialog.locator("ytcp-checkbox-lit, #checkbox, [role=checkbox]").first.click()
        page.wait_for_timeout(800)
        dialog.get_by_role("button", name=re.compile("永久删除|Delete forever")).last.click()
        page.wait_for_timeout(6000)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("ytcp-video-row", timeout=60000)
        page.wait_for_timeout(3000)
        page.screenshot(path=str(out / "after.png"))
        left = page.locator(f"ytcp-video-row a[href*='{a.video_id}']").count()
        print("deleted" if not left else "still listed")
        sys.exit(0 if not left else 4)
    finally:
        page.close()
