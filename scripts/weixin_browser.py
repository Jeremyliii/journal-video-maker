"""WeChat Channels (视频号) through 视频号助手 (channels.weixin.qq.com) in a browser profile kept on this machine
(2026-11-30). Only the user can log in: the QR code is scanned
with WeChat on the phone.

    login <profile> <out> [--minutes 10]   QR in <out>/qr.png (renewed when it expires), status in <out>/status.json
    check <profile>                        exit 0 when logged in
    publish <profile> <video> <out> --text "..." [--cover picture] [--dry-run]
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HOME = "https://channels.weixin.qq.com/platform"
CREATE = HOME + "/post/create"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"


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
            profile, headless=True, user_agent=UA, locale="zh-CN", viewport={"width": 1400, "height": 1000}, device_scale_factor=2,
            args=["--disable-blink-features=AutomationControlled"])
    except Exception as exc:  # noqa: BLE001  (a browser that will not start says nothing about the login)
        print(f"browser did not start: {exc}", file=sys.stderr)
        sys.exit(BUSY)


def _status(out: Path, state: str, note: str = "") -> None:
    (out / "status.json").write_text(json.dumps({"state": state, "note": note, "at": time.time()}, ensure_ascii=False), "utf-8")


def _logged_in(page) -> bool:
    return "/platform" in page.url and "login" not in page.url


def login(profile: str, out_dir: str, minutes: float) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(6000)
        shown, deadline, loaded = "", time.monotonic() + minutes * 60, time.monotonic()
        try:
            while time.monotonic() < deadline:
                if _logged_in(page):
                    page.wait_for_timeout(4000)  # let the profile write its cookies
                    _status(out, "ok")
                    return 0
                frame = next((f for f in page.frames if "qrconnect" in f.url), None)
                code = frame.locator("img.js_qrcode_img:visible").first if frame else None  # two copies, one hidden
                src = code.get_attribute("src") if code and code.count() else ""
                if src and src != shown:
                    partial = out / "qr.partial.png"
                    code.screenshot(path=str(partial))
                    partial.replace(out / "qr.png")
                    shown = src
                    _status(out, "waiting")
                if time.monotonic() - loaded > 240 or (frame and frame.get_by_text("二维码已失效").count()):
                    page.reload(wait_until="domcontentloaded")  # a fresh code every four minutes
                    page.wait_for_timeout(5000)
                    loaded = time.monotonic()
                page.wait_for_timeout(2000)
            _status(out, "timeout")
            return 2
        finally:
            context.close()


def check(profile: str) -> int:
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(6000)
            return 0 if _logged_in(page) else 1
        finally:
            context.close()


def import_cookies(profile: str, path: str) -> int:
    """The PC WeChat's 视频号助手 login (weixin_pc_cookies.py) put into the posting profile; exit 0 logged in, 1 not."""
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        context.clear_cookies(domain="channels.weixin.qq.com")
        context.add_cookies(json.loads(Path(path).read_text("utf-8")))
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(8000)
            return 0 if _logged_in(page) else 1
        finally:
            context.close()


def keepalive(profile: str) -> int:
    """Open 视频号助手 now and then so its login does not lapse (it lapsed within 9 hours unused, 2026-12-01);
    exit 0 still logged in, 1 logged out."""
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(8000)
            if not _logged_in(page):
                return 1
            page.goto(HOME + "/post/list", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)
            return 0
        finally:
            context.close()


def publish(profile: str, video: str, out_dir: str, text: str, cover: str, dry_run: bool, short_title: str = "") -> int:
    """0 posted (or filled in, with --dry-run), 1 logged out, 4 the page did not behave as expected (screenshots in out)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def result(state: str, note: str = "") -> None:
        (out / "result.json").write_text(json.dumps({"state": state, "note": note, "at": time.time()}, ensure_ascii=False), "utf-8")

    clicked = False
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(CREATE, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(6000)
            if not _logged_in(page):
                result("login", "视频号登录过期")
                return 1
            page.locator("input[type=file][accept*=video]").first.set_input_files(video, timeout=300000)
            # the upload: the form's description box shows at once, the 发表 button is enabled when the video is in
            editor = page.locator(".input-editor").first
            editor.wait_for(timeout=120000)
            editor.click()
            page.keyboard.type(text.strip()[:1000], delay=15)
            page.wait_for_timeout(1500)
            if short_title:  # 短标题: "有机会获得更多流量" (6 to 16 characters)
                box = page.locator("input[placeholder*='短标题']")
                if box.count():  # only 《》“”：+？%℃ are allowed; a comma is written as a space
                    clean = re.sub(r"[，,、；;。．!！]", " ", short_title)
                    clean = re.sub(r"[^\w\s《》“”\"：:+？?%℃]", "", clean).strip()
                    box.first.fill(re.sub(r"\s+", " ", clean)[:16].strip())
            # no location: it showed the user's town by itself (2026-11-30). It used to be tried and skipped silently on
            # any error; now it must read 不显示位置 afterwards or nothing is posted (audit 2026-12-05)
            place = page.locator(".position-display-wrap, .position-display").first
            for _ in range(2):
                try:
                    if "不显示位置" in place.inner_text(timeout=5000):
                        break
                    place.click(timeout=5000)
                    page.wait_for_timeout(1200)
                    page.get_by_text("不显示位置", exact=True).first.click(timeout=5000)
                    page.wait_for_timeout(800)
                except Exception:  # noqa: BLE001
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(800)
            try:
                shown = place.inner_text(timeout=5000)
            except Exception:  # noqa: BLE001
                shown = ""
            if "不显示位置" not in shown:
                page.screenshot(path=str(out / "position.png"), full_page=True)
                result("error", f"没能设成不显示位置（现在显示：{shown.strip()[:40] or '找不到位置栏'}），没发")
                return 4
            publish_button = page.get_by_role("button", name="发表", exact=True)
            cancel = page.get_by_text("取消上传", exact=True)
            for _ in range(300):  # up to ten minutes: the upload ("取消上传" shows while it runs) and the cover ("生成中")
                uploading = any(cancel.nth(i).is_visible() for i in range(cancel.count()))
                cover_pending = page.get_by_text("生成中", exact=True).count() > 0
                if publish_button.count() and publish_button.last.is_enabled() and not uploading and not cover_pending:
                    break
                page.wait_for_timeout(2000)
            page.wait_for_timeout(2000)
            page.screenshot(path=str(out / "form.png"), full_page=True)
            if dry_run:
                result("filled", "填好了，没有点发表。")
                return 0
            publish_button.last.click()
            clicked = True  # an error from here on is "maybe posted": not posted again (audit 2026-12-05)
            for _ in range(40):
                page.wait_for_timeout(3000)
                if "/post/list" in page.url or page.get_by_text("发表成功").count():
                    page.screenshot(path=str(out / "posted.png"))
                    result("posted")
                    return 0
            page.screenshot(path=str(out / "after.png"), full_page=True)
            result("unknown", "点了发表，但没看到发表成功")
            return 4
        except Exception as exc:  # noqa: BLE001
            try:
                page.screenshot(path=str(out / "error.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
            if clicked:
                result("unknown", f"点了发表之后出错：{type(exc).__name__}: {str(exc)[:200]}")
            else:
                result("error", f"{type(exc).__name__}: {str(exc)[:300]}")
            return 4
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
    commands.add_parser("keepalive").add_argument("profile")
    imp = commands.add_parser("import-cookies")
    imp.add_argument("profile")
    imp.add_argument("cookies")
    three = commands.add_parser("publish")
    three.add_argument("profile")
    three.add_argument("video")
    three.add_argument("out")
    three.add_argument("--text", default="")
    three.add_argument("--cover", default="")
    three.add_argument("--dry-run", action="store_true")
    three.add_argument("--short-title", default="")
    args = parser.parse_args()
    if args.command == "login":
        sys.exit(login(args.profile, args.out, args.minutes))
    if args.command == "check":
        sys.exit(check(args.profile))
    if args.command == "import-cookies":
        sys.exit(import_cookies(args.profile, args.cookies))
    if args.command == "keepalive":
        sys.exit(keepalive(args.profile))
    sys.exit(publish(args.profile, args.video, args.out, args.text, args.cover, args.dry_run, args.short_title))
