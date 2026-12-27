"""A TikTok post deleted in TikTok Studio (2026-12-10: the flush episode). The row is the one whose
caption contains <text>; there must be exactly one. --dry-run opens the confirmation and cancels.

    tiktok_delete.py <profile> <out dir> --text <unique part of the caption> [--dry-run]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.argv, _args = sys.argv[:1] + ["works"], sys.argv[1:]  # the profile lock's wait is keyed on the command name
from tiktok_browser import _context, sync_playwright  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("profile")
ap.add_argument("out")
ap.add_argument("--text", required=True)
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args(_args)
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    c = _context(p, a.profile)
    pg = c.pages[0] if c.pages else c.new_page()
    pg.goto("https://www.tiktok.com/tiktokstudio/content", wait_until="domcontentloaded", timeout=60000)
    time.sleep(12)
    decline = pg.get_by_role("button", name="Decline optional cookies")
    if decline.count():
        decline.first.click()
        time.sleep(1)
    t = json.dumps(a.text)
    cells = pg.locator(f"xpath=//*[contains(text(), {t})]")
    found = []  # the caption also sits in a hidden tooltip whose nearest "row" is the whole page: the table row is the small one
    for i in range(cells.count()):
        r = cells.nth(i).locator("xpath=ancestor::*[.//*[text()='Everyone' or text()='Only me' or text()='Friends']][1]")
        if len(r.inner_text()) < 400:
            found.append(r)
    print("rows:", [r.inner_text()[:70].replace("\n", " ") for r in found])
    if len(found) != 1:
        pg.screenshot(path=str(out / "list.png"))
        sys.exit(4)
    row = found[0]
    row.hover()
    time.sleep(1)
    row.locator("button").last.click()
    time.sleep(2)
    pg.screenshot(path=str(out / "menu.png"))
    pg.get_by_text("Delete", exact=True).last.click()
    time.sleep(2)
    pg.screenshot(path=str(out / "confirm.png"))
    dlg = pg.locator("[role=dialog]:visible").last
    print("dialog:", dlg.inner_text()[:300].replace("\n", " | ") if dlg.count() else "(none)")
    if a.dry_run:
        pg.keyboard.press("Escape")
        c.close()
        sys.exit(0)
    dlg.get_by_role("button", name="Delete").last.click()
    time.sleep(6)
    pg.reload(wait_until="domcontentloaded")
    time.sleep(12)
    pg.screenshot(path=str(out / "after.png"))
    left = pg.locator(f"xpath=//*[contains(text(), {t})]").count()
    print("deleted" if not left else "still listed")
    c.close()
    sys.exit(0 if not left else 4)
