"""A posted Douyin work deleted (2026-12-08). The work is the one whose title contains
<title>; there must be exactly one. --dry-run opens the confirm dialog and cancels.

    douyin_delete.py <profile> <out dir> --title <unique part of the title> [--dry-run]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from douyin_browser import HOME, _context, _logged_in, _qr, sync_playwright  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("profile")
parser.add_argument("out")
parser.add_argument("--title", required=True)
parser.add_argument("--dry-run", action="store_true")
args = parser.parse_args()
out = Path(args.out)
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as playwright:
    context = _context(playwright, args.profile)
    page = context.pages[0] if context.pages else context.new_page()
    page.goto(HOME + "creator-micro/content/manage", wait_until="domcontentloaded", timeout=60000)
    time.sleep(10)
    if not _logged_in(context) or _qr(page):
        print("not logged in")
        sys.exit(1)
    t = json.dumps(args.title, ensure_ascii=False)
    named = page.locator(f"xpath=//*[contains(., {t}) and not(*[contains(., {t})])]")
    if named.count() != 1:
        page.screenshot(path=str(out / "list.png"))
        print(f"{named.count()} works match")
        sys.exit(4)
    named.first.locator("xpath=ancestor::*[.//*[text()='删除作品']][1]").locator("text=删除作品").first.click()
    time.sleep(3)
    page.screenshot(path=str(out / "confirm.png"))
    if args.dry_run:
        print("dialog:", page.locator(".semi-modal:visible").inner_text() if page.locator(".semi-modal:visible").count() else "(none)")
        sys.exit(0)
    modal = page.locator(".semi-modal:visible").last
    modal.get_by_role("button").filter(has_text="确定").or_(modal.get_by_role("button").filter(has_text="删除")).last.click()
    time.sleep(6)
    page.reload(wait_until="domcontentloaded")
    time.sleep(10)
    page.screenshot(path=str(out / "after.png"))
    left = page.locator(f"xpath=//*[contains(., {t}) and not(*[contains(., {t})])]").count()
    print("deleted" if left == 0 else "still listed")
    sys.exit(0 if left == 0 else 4)
