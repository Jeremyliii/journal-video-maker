"""Douyin creator centre in headless Chromium (Playwright), run with the browser venv:

    ~/tools/browser-venv/bin/python scripts/douyin_browser.py login <profile dir> <out dir> [--minutes 10]
    ~/tools/browser-venv/bin/python scripts/douyin_browser.py check <profile dir>
    ~/tools/browser-venv/bin/python scripts/douyin_browser.py publish <profile dir> <video> <out dir> --title … [--text … --tags a,b --visibility private|friends|public --dry-run]

login: opens creator.douyin.com with a browser profile kept in <profile dir> (the login lives there,
like a browser left open) and writes the login QR code to <out dir>/qr.png every time Douyin renews
it; the user scans it with the Douyin app. Exit 0 once logged in, 2 when the time is up, 3 when
Douyin asks for something this script will not do (a slider or other human check: never bypassed).
<out dir>/status.json says where it stands ("waiting", "ok", "timeout", "blocked").
check: exit 0 when the profile is still logged in, 1 when not.

Kept free of app imports: the app's venv does not have Playwright (app/services/douyin.py runs this).
"""

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
HOME = "https://creator.douyin.com/"
QR = 'img[src^="data:image/png;base64"]'
HUMAN_CHECK = ("captcha", "verify.zijieapi", "verifycenter")


def _context(playwright, profile: str):
    Path(profile).mkdir(parents=True, exist_ok=True)
    Path(profile).chmod(0o700)  # the login is in here
    return playwright.chromium.launch_persistent_context(
        profile, headless=True, user_agent=UA, locale="zh-CN", viewport={"width": 1500, "height": 1000}, device_scale_factor=2,
        args=["--disable-blink-features=AutomationControlled"])


def _logged_in(context) -> bool:
    return any(c["name"] == "sessionid" and c["value"] for c in context.cookies("https://creator.douyin.com"))


def _qr(page):
    """The login QR code: the square picture drawn from a data: URL (the logo at the top is one too, but wide)."""
    for image in page.query_selector_all(QR):
        box = image.bounding_box()
        if box and box["width"] >= 120 and abs(box["width"] - box["height"]) < 4:
            return image
    return None


def _qr_picture(page, code, path: Path) -> None:
    """A screenshot of the code with a white margin around it (a scanner needs the quiet zone)."""
    box = code.bounding_box()
    pad = 24
    page.screenshot(path=str(path), clip={"x": box["x"] - pad, "y": box["y"] - pad,
                                          "width": box["width"] + 2 * pad, "height": box["height"] + 2 * pad})


def _human_check(page) -> bool:
    """A captcha frame that is on screen (Douyin keeps a hidden one loaded all the time)."""
    for frame in page.query_selector_all("iframe"):
        box = frame.bounding_box()
        if box and box["width"] > 100 and box["height"] > 100 and frame.is_visible() \
                and any(word in (frame.get_attribute("src") or "") for word in HUMAN_CHECK):
            return True
    return False


def _status(out: Path, state: str, note: str = "") -> None:
    (out / "status.json").write_text(json.dumps({"state": state, "note": note, "at": time.time()}, ensure_ascii=False), "utf-8")


def login(profile: str, out_dir: str, minutes: float) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
        shown, deadline = "", time.monotonic() + minutes * 60
        try:
            while time.monotonic() < deadline:
                if _logged_in(context):
                    time.sleep(3)  # let the profile write its cookies
                    _status(out, "ok")
                    return 0
                if _human_check(page):
                    page.screenshot(path=str(out / "blocked.png"))
                    _status(out, "blocked", "抖音要求人机验证")
                    return 3
                code = _qr(page)
                src = code.get_attribute("src") if code else ""
                if src and src != shown:  # a new code (Douyin renews it every minute or so)
                    partial = out / "qr.partial.png"
                    _qr_picture(page, code, partial)
                    partial.replace(out / "qr.png")
                    shown = src
                    _status(out, "waiting")
                elif not code or page.get_by_text("二维码已失效").count():
                    expired = page.get_by_text("二维码已失效").or_(page.get_by_text("刷新二维码"))
                    if expired.count():
                        expired.first.click()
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
            page.goto(HOME + "creator-micro/home", wait_until="domcontentloaded", timeout=60000)
            time.sleep(5)
            return 0 if _logged_in(context) and "login" not in page.url and not _qr(page) else 1
        finally:
            context.close()


UPLOAD = HOME + "creator-micro/content/upload"
DECLARE_AI = "内容由AI生成"
VISIBILITY = {"private": "仅自己可见", "friends": "好友可见", "public": "公开"}


def _dismiss(page) -> None:
    """Tips Douyin lays over the form ("我知道了", the posting assistant's "完成")."""
    for name in ("我知道了", "完成"):
        button = page.get_by_role("button", name=name, exact=True)
        if button.count() and button.first.is_visible():
            button.first.click()
            time.sleep(0.8)


def _listed(context, title: str, out: Path) -> bool:
    """The work with this title is in the first screen of the creator centre's list of works."""
    page = context.new_page()
    page.goto(HOME + "creator-micro/content/manage", wait_until="domcontentloaded", timeout=60000)
    time.sleep(10)
    page.screenshot(path=str(out / "posted.png"))
    return title[:30][:12] in page.inner_text("body")


def _set_cover(page, cover: str) -> None:
    """The video's own cover picture (the paper page with the title on it, like the account's earlier posts)
    as the upright cover; Douyin makes the wide one from it."""
    page.get_by_text("选择封面", exact=True).first.click()
    time.sleep(4)
    # the dialog has two picture inputs: the first feeds the "AI cover" reference, the second is 上传封面
    page.locator("input.semi-upload-hidden-input[type=file]").nth(1).set_input_files(cover)
    time.sleep(8)
    page.get_by_role("button", name="完成", exact=True).last.click()
    time.sleep(4)
    later = page.get_by_role("button", name="暂不设置", exact=True)  # "also set a wide cover?"
    if later.count() and later.first.is_visible():
        later.first.click()
        time.sleep(2)


def publish(profile: str, video: str, out_dir: str, title: str, text: str, tags: list[str], visibility: str,
            declare: str, dry_run: bool, cover: str = "") -> int:
    """Upload one video and post it. Exit 0 posted (or, with --dry-run, filled in and left unposted),
    1 not logged in, 3 a human check came up, 4 the page did not behave as expected (see result.json and
    the screenshots in <out dir>)."""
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
            time.sleep(6)
            if not _logged_in(context) or _qr(page):
                result("login", "登录过期")
                return 1
            page.set_input_files('input[type=file][accept*="video"]', video)
            page.wait_for_selector('input[placeholder*="填写作品标题"]', timeout=180000)
            time.sleep(4)
            _dismiss(page)
            cover_note = ""
            if cover:
                try:
                    _set_cover(page, cover)
                except Exception as exc:  # noqa: BLE001 (the post matters more than its cover)
                    cover_note = f"封面没设上（{type(exc).__name__}），用了抖音默认的"
                    page.keyboard.press("Escape")
                    time.sleep(1)
            page.fill('input[placeholder*="填写作品标题"]', title[:30])
            editor = page.locator('div[contenteditable="true"][data-slate-editor="true"]').first
            editor.click()
            page.keyboard.type(text.strip(), delay=20)
            for tag in tags:  # a topic is "#word" closed by a space
                page.keyboard.type(f" #{tag}", delay=40)
                time.sleep(1.2)
                page.keyboard.press("Space")
            if declare:
                page.get_by_text("请选择自主声明").first.click()
                time.sleep(1.5)
                page.locator("label.semi-radio", has_text=declare).first.click(force=True)  # the dialog is still sliding in
                time.sleep(0.8)
                page.get_by_role("button", name="确定", exact=True).first.click()
                time.sleep(1)
            page.locator("label", has_text=VISIBILITY[visibility]).first.click()
            deadline = time.monotonic() + 900  # the upload itself
            while time.monotonic() < deadline:
                body = page.inner_text("body")
                if "上传失败" in body:
                    raise RuntimeError("抖音提示上传失败")
                if "取消上传" not in body and "重新上传" in body:
                    break
                time.sleep(3)
            else:
                raise RuntimeError("15 分钟没传完")
            time.sleep(3)
            _dismiss(page)
            if _human_check(page):
                page.screenshot(path=str(out / "blocked.png"))
                result("blocked", "抖音要求人机验证")
                return 3
            page.screenshot(path=str(out / "form.png"), full_page=True)
            if dry_run:
                result("filled", "填好了，没有点发布。" + cover_note)
                return 0
            page.get_by_role("button", name="发布", exact=True).first.click()
            clicked = True
            for _ in range(40):  # posted: the page moves on to the list of works
                time.sleep(3)
                if "content/manage" in page.url:
                    page.screenshot(path=str(out / "posted.png"))
                    result("posted", cover_note)
                    return 0
                if _human_check(page):
                    page.screenshot(path=str(out / "blocked.png"))
                    result("blocked", "抖音要求人机验证")
                    return 3
            page.screenshot(path=str(out / "stuck.png"), full_page=True)
            result("unknown", "点了发布，但页面没有跳到作品列表")
            return 4
        except Exception as exc:  # noqa: BLE001
            if clicked:  # the tab can crash right after the click (2026-11-10) although the post went through
                try:
                    if _listed(context, title, out):
                        result("posted", "发布后页面崩了，已在作品列表里确认")
                        return 0
                except Exception:  # noqa: BLE001
                    pass
            try:
                page.screenshot(path=str(out / "error.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
            result("error", f"{type(exc).__name__}: {str(exc)[:300]}")
            return 4
        finally:
            context.close()


def works(profile: str, out_file: str) -> int:
    """The newest works as the creator centre lists them, written to <out file> as JSON: title text, time,
    whether in review, prohibited, private, deleted, and the notice Douyin attached (risk). Exit 1 when
    logged out, 4 when the list did not load."""
    found: list[dict] = []

    def on_response(response) -> None:
        if "creator/pc/work_list" not in response.url:
            return
        try:
            for item in response.json().get("aweme_list") or []:
                status, risk = item.get("status") or {}, item.get("risk_infos") or {}
                found.append({"id": str(item.get("aweme_id") or ""), "text": item.get("desc") or "", "created": item.get("create_time"),
                              "reviewing": bool(status.get("in_reviewing")), "prohibited": bool(status.get("is_prohibited")),
                              "deleted": bool(status.get("is_delete")), "private": bool(status.get("is_private")),
                              "status_value": item.get("status_value"),
                              "notice": (risk.get("content") or "") if risk.get("warn") else ""})
        except Exception:  # noqa: BLE001
            pass

    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.on("response", on_response)
            page.goto(HOME + "creator-micro/content/manage", wait_until="domcontentloaded", timeout=60000)
            time.sleep(12)
            if not _logged_in(context) or _qr(page):
                return 1
            if not found:
                return 4
            seen, rows = set(), []
            for row in found:
                if row["id"] not in seen:
                    seen.add(row["id"])
                    rows.append(row)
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
    three.add_argument("--title", required=True)
    three.add_argument("--text", default="")
    three.add_argument("--tags", default="", help="comma separated, without #")
    three.add_argument("--visibility", choices=sorted(VISIBILITY), default="private")
    three.add_argument("--declare", default="", help=f'自主声明, e.g. "{DECLARE_AI}"; "" for none')
    three.add_argument("--cover", default="", help="picture for the upright cover")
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
    sys.exit(publish(args.profile, args.video, args.out, args.title, args.text, [t for t in args.tags.split(",") if t.strip()],
                     args.visibility, args.declare, args.dry_run, args.cover))
