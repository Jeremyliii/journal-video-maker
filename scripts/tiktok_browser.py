"""TikTok in headless Chromium (Playwright), run with the browser venv:

    ~/tools/browser-venv/bin/python scripts/tiktok_browser.py login <profile dir> <out dir> [--minutes 10]
    ~/tools/browser-venv/bin/python scripts/tiktok_browser.py check <profile dir>

login: opens tiktok.com's QR login with a browser profile kept in <profile dir> (the login lives there) and
writes the QR code to <out dir>/qr.png every time TikTok renews it; the user scans it with the TikTok app
and confirms. Exit 0 once logged in, 2 when the time is up, 3 when TikTok shows a puzzle or other human
check (never bypassed). <out dir>/status.json says where it stands.
check: exit 0 when the profile is still logged in, 1 when not.

Kept free of app imports: the app's venv does not have Playwright (app/services/tiktok.py runs this).
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
LOGIN = "https://www.tiktok.com/login/qrcode"
HOME = "https://www.tiktok.com/"


BUSY = 75  # exit code (EX_TEMPFAIL; 3 is taken): the profile is in use by another run, or the browser would not start; nothing is known about the login
_held = None


def _lock(profile: str) -> None:
    """One browser on a profile at a time (audit 2026-12-05: the hourly watchdog and the keepalive both opened 视频号's
    profile at :40; the second Chromium would not start and that read as "logged out"). Quick looks wait a minute or
    four (inside their callers' time limits), posting and login up to 15 minutes; then exit BUSY."""
    global _held
    import fcntl

    if _held is not None:
        return
    wait = {"check": 60, "keepalive": 60, "works": 240, "comment": 240}.get(sys.argv[1] if len(sys.argv) > 1 else "", 900)
    handle = open(str(Path(profile)) + ".lock", "w")
    end = time.time() + wait  # inside the caller's own time limit
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _held = handle
            return
        except OSError:
            if time.time() > end:
                print(f"profile busy: {profile}", file=sys.stderr)
                sys.exit(BUSY)
            time.sleep(5)


def _context(playwright, profile: str):
    Path(profile).mkdir(parents=True, exist_ok=True)
    Path(profile).chmod(0o700)  # the login is in here
    _lock(profile)
    try:
        return playwright.chromium.launch_persistent_context(
            profile, headless=True, user_agent=UA, locale="en-US", viewport={"width": 1400, "height": 1000}, device_scale_factor=2,
            args=["--disable-blink-features=AutomationControlled"])
    except Exception as exc:  # noqa: BLE001  (a browser that will not start says nothing about the login)
        print(f"browser did not start: {exc}", file=sys.stderr)
        sys.exit(BUSY)


def _logged_in(context) -> bool:
    return any(c["name"] == "sessionid" and c["value"] for c in context.cookies("https://www.tiktok.com"))


def _human_check(page) -> bool:
    """A captcha that is on screen (the puzzle slider, "Verify to continue")."""
    for selector in ('[id*="captcha"]', '[class*="captcha"]', 'iframe[src*="captcha"]'):
        for element in page.query_selector_all(selector):
            box = element.bounding_box()
            if box and box["width"] > 100 and box["height"] > 100 and element.is_visible():
                return True
    return False


def _qr(page):
    """The login QR code: the square canvas."""
    for canvas in page.query_selector_all("canvas"):
        box = canvas.bounding_box()
        if box and box["width"] >= 120 and abs(box["width"] - box["height"]) < 6:
            return canvas
    return None


def _status(out: Path, state: str, note: str = "") -> None:
    (out / "status.json").write_text(json.dumps({"state": state, "note": note, "at": time.time()}, ensure_ascii=False), "utf-8")


def login(profile: str, out_dir: str, minutes: float) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(LOGIN, wait_until="domcontentloaded", timeout=60000)
        shown, deadline = "", time.monotonic() + minutes * 60
        try:
            while time.monotonic() < deadline:
                if _logged_in(context):
                    time.sleep(4)  # let the profile write its cookies
                    _status(out, "ok")
                    return 0
                if _human_check(page):
                    page.screenshot(path=str(out / "blocked.png"))
                    _status(out, "blocked", "TikTok 要求人机验证")
                    return 3
                code = _qr(page)
                drawn = code.evaluate("c => c.toDataURL().slice(-200)") if code else ""
                if drawn and drawn != shown:  # a new code
                    box, pad = code.bounding_box(), 20
                    partial = out / "qr.partial.png"
                    page.screenshot(path=str(partial), clip={"x": box["x"] - pad, "y": box["y"] - pad,
                                                             "width": box["width"] + 2 * pad, "height": box["height"] + 2 * pad})
                    partial.replace(out / "qr.png")
                    shown = drawn
                    _status(out, "waiting")
                if "expired" in page.inner_text("body").lower():  # an expired code: load the page again for a new one
                    page.goto(LOGIN, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(4)
                    continue
                time.sleep(2)
            _status(out, "timeout")
            return 2
        finally:
            context.close()


def check(profile: str) -> int:
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
            time.sleep(6)
            return 0 if _logged_in(context) else 1
        finally:
            context.close()


UPLOAD = "https://www.tiktok.com/tiktokstudio/upload?from=webapp"
VISIBILITY = {"private": "Only you", "friends": "Friends", "public": "Everyone"}


def _clear(page) -> None:
    """The cookie banner and the feature tour lie over the form and take the clicks: hidden with a style (taking
    their nodes out of the page made TikTok's own code fall over: "Something went wrong"). The "automatic
    content checks?" offer is declined."""
    page.add_style_tag(content="tiktok-cookie-banner, #react-joyride-portal, .react-joyride__overlay, .__floater"
                               "{display:none !important; pointer-events:none !important}")
    cancel = page.get_by_role("button", name="Cancel", exact=True)
    if cancel.count() and cancel.first.is_visible():
        cancel.first.click()
        time.sleep(1)


def _set_cover(page, cover: str) -> None:
    page.get_by_text("Edit cover", exact=True).first.click()
    time.sleep(4)
    page.get_by_text("Upload cover", exact=True).first.click()
    time.sleep(2)
    page.locator('input[type=file][accept*="image"]').last.set_input_files(cover)
    time.sleep(6)
    page.get_by_role("button", name="Save", exact=True).last.click()
    time.sleep(4)


def publish(profile: str, video: str, out_dir: str, text: str, tags: list[str], visibility: str, ai_label: bool,
            dry_run: bool, cover: str = "") -> int:
    """Upload one video and post it. Exit 0 posted (or, with --dry-run, filled in and left unposted), 1 not
    logged in, 3 a human check came up, 4 the page did not behave as expected (result.json, screenshots)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def result(state: str, note: str = "") -> None:
        (out / "result.json").write_text(json.dumps({"state": state, "note": note, "at": time.time()}, ensure_ascii=False), "utf-8")

    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        clicked = False
        try:
            page.goto(UPLOAD, wait_until="domcontentloaded", timeout=60000)
            time.sleep(8)
            if not _logged_in(context) or "login" in page.url:
                result("login", "登录过期")
                return 1
            if _human_check(page):
                page.screenshot(path=str(out / "blocked.png"))
                result("blocked", "TikTok 要求人机验证")
                return 3
            page.set_input_files('input[type=file][accept*="video"]', video)
            page.get_by_text("Uploaded", exact=False).first.wait_for(timeout=900000)
            time.sleep(3)
            _clear(page)
            note = ""
            if cover:
                try:
                    _set_cover(page, cover)
                except Exception as exc:  # noqa: BLE001 (the post matters more than its cover)
                    note = f"封面没设上（{type(exc).__name__}），用了默认的"
                    page.keyboard.press("Escape")
                    time.sleep(1)
                _clear(page)
            editor = page.locator(".public-DraftEditor-content").first
            editor.click()
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")  # the file name TikTok puts there
            page.keyboard.type(text.strip(), delay=15)
            for tag in tags:  # a hashtag is "#word" closed by a space, once its suggestion list has come up
                page.keyboard.type(f" #{tag}", delay=40)
                time.sleep(1.5)
                page.keyboard.press("Space")
            if visibility != "public":
                page.locator('[data-e2e="video_visibility_container"] button').first.click()
                time.sleep(1.5)
                page.get_by_role("option", name=VISIBILITY[visibility]).or_(page.get_by_text(VISIBILITY[visibility], exact=True)).first.click()
                time.sleep(1)
            if ai_label:
                page.locator('[data-e2e="advanced_settings_container"] .more-btn').click()
                time.sleep(1.5)
                row = page.locator("div", has_text="AI-generated content").filter(has=page.locator('input[role="switch"]')).last
                switch = row.locator('input[role="switch"]').first
                if switch.get_attribute("aria-checked") != "true" and not switch.is_checked():
                    switch.locator("xpath=..").click()
                    time.sleep(1.5)
                    turn_on = page.get_by_role("button", name="Turn on", exact=True)  # the first time TikTok explains the label
                    if turn_on.count() and turn_on.first.is_visible():
                        turn_on.first.click()
                        time.sleep(1)
            time.sleep(2)
            if _human_check(page):
                page.screenshot(path=str(out / "blocked.png"))
                result("blocked", "TikTok 要求人机验证")
                return 3
            page.screenshot(path=str(out / "form.png"), full_page=True)
            if dry_run:
                result("filled", "填好了，没有点发布。" + note)
                return 0
            page.get_by_role("button", name="Post", exact=True).first.click()
            clicked = True
            for _ in range(60):  # posted: the page moves on to the list of posts
                time.sleep(3)
                again = page.get_by_role("button", name="Post now", exact=True)  # "content check still running, post anyway?"
                if again.count() and again.first.is_visible():
                    again.first.click()
                if "tiktokstudio/content" in page.url:
                    time.sleep(4)
                    page.screenshot(path=str(out / "posted.png"))
                    result("posted", note)
                    return 0
                if _human_check(page):
                    page.screenshot(path=str(out / "blocked.png"))
                    result("blocked", "TikTok 要求人机验证")
                    return 3
            page.screenshot(path=str(out / "stuck.png"), full_page=True)
            result("unknown", "点了发布，但页面没有跳到作品列表")
            return 4
        except Exception as exc:  # noqa: BLE001
            try:
                page.screenshot(path=str(out / "error.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
            result("error" if not clicked else "unknown", f"{type(exc).__name__}: {str(exc)[:300]}")
            return 4
        finally:
            context.close()


def _rows_on_page(page) -> list[dict]:
    """The posts as the Posts table shows them: the video link gives the id; caption, date ("Nov 20, 1:04 AM",
    this machine's time) and privacy ("Everyone", "Only me", "Friends") are the row's text."""
    from datetime import datetime

    cells = page.evaluate("""() => [...document.querySelectorAll('a[href*="/video/"]')].map(a => {
        let row = a; for (let k = 0; k < 12 && row; k++, row = row.parentElement) {
            if (row.querySelector('[data-tt*="PrivacyCell"]')) break; }
        if (!row) return null;
        const privacy = row.querySelector('[data-tt*="PrivacyCell"]');
        return {href: a.href, text: row.innerText, privacy: privacy ? privacy.innerText.trim() : ""};
    }).filter(Boolean)""")
    rows, now = [], datetime.now()
    for cell in cells:
        lines = [re.sub(r"[\s\u202f\xa0]+", " ", line).strip() for line in cell["text"].splitlines() if line.strip()]  # "1:04\u202fAM"
        when = next((line for line in lines if re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}, \d{1,2}:\d{2} [AP]M", line)), "")
        created = 0
        if when:
            stamp = datetime.strptime(f"{now.year} {when}", "%Y %b %d, %I:%M %p")
            created = int((stamp if stamp <= now else stamp.replace(year=now.year - 1)).timestamp())
        caption = next((line for line in lines if len(line) > 12 and not re.fullmatch(r"[\d:.,KM]+", line) and line != when), "")
        private = cell["privacy"].lower().startswith("only")  # "Only me" / "Only you"
        rows.append({"id": cell["href"].rstrip("/").rsplit("/", 1)[-1], "text": caption.rstrip("…").rstrip("."), "created": created,
                     "reviewing": "Content under review" in cell["text"], "status_value": None, "private": private,
                     "visibility": cell["privacy"], "from": "table"})
    return rows


def works(profile: str, out_file: str) -> int:
    """The newest posts as TikTok Studio lists them, written to <out file> as JSON (caption, time, in review,
    status, private or not). Exit 1 when logged out, 4 when the list did not load."""
    found: list[dict] = []

    def on_response(response) -> None:
        if "creator/manage/item_list" not in response.url:
            return
        try:
            for item in response.json().get("item_list") or []:
                found.append({"id": str(item.get("item_id") or ""), "text": item.get("desc") or "", "created": int(item.get("create_time") or 0),
                              "reviewing": bool(item.get("in_review")), "status_value": item.get("status"),
                              "private": item.get("visibility") == 2, "visibility": item.get("visibility")})
        except Exception:  # noqa: BLE001
            pass

    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.on("response", on_response)
            page.goto("https://www.tiktok.com/tiktokstudio/content", wait_until="domcontentloaded", timeout=60000)
            time.sleep(12)
            if not _logged_in(context) or "login" in page.url:
                return 1
            if not found:  # since 2026-11-20 the list's API answers are not seen by Playwright: read the table itself
                found.extend(_rows_on_page(page))
            if not found:
                return 4
            rows = list({row["id"]: row for row in found}.values())
            body = page.inner_text("body")
            for row in rows:  # the list's own wording for a post that is held back
                at = body.find(row["text"][:40]) if row["text"] else -1
                row["label"] = next((w for w in ("Content under review", "Not eligible", "Removed", "Violation", "Restricted")
                                     if at >= 0 and w in body[at:at + len(row["text"]) + 80]), "")
            Path(out_file).write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
            return 0
        finally:
            context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("login")
    one.add_argument("profile")
    one.add_argument("out")
    one.add_argument("--minutes", type=float, default=10)
    two = commands.add_parser("check")
    two.add_argument("profile")
    three = commands.add_parser("publish")
    three.add_argument("profile")
    three.add_argument("video")
    three.add_argument("out")
    three.add_argument("--text", required=True)
    three.add_argument("--tags", default="", help="comma separated, without #")
    three.add_argument("--visibility", choices=sorted(VISIBILITY), default="private")
    three.add_argument("--ai-label", action="store_true", help='turn on "AI-generated content"')
    three.add_argument("--cover", default="")
    three.add_argument("--dry-run", action="store_true", help="fill the form in, do not post")
    four = commands.add_parser("works")
    four.add_argument("profile")
    four.add_argument("out")
    args = parser.parse_args()
    if args.command == "works":
        sys.exit(works(args.profile, args.out))
    if args.command == "login":
        sys.exit(login(args.profile, args.out, args.minutes))
    if args.command == "check":
        sys.exit(check(args.profile))
    sys.exit(publish(args.profile, args.video, args.out, args.text, [t for t in args.tags.split(",") if t.strip()],
                     args.visibility, args.ai_label, args.dry_run, args.cover))
