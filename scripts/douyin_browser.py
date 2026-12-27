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
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
HOME = "https://creator.douyin.com/"
QR = 'img[src^="data:image/png;base64"]'
HUMAN_CHECK = ("captcha", "verify.zijieapi", "verifycenter")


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
            profile, headless=True, user_agent=UA, locale="zh-CN", viewport={"width": 1500, "height": 1000}, device_scale_factor=2,
            args=["--disable-blink-features=AutomationControlled"])
    except Exception as exc:  # noqa: BLE001  (a browser that will not start says nothing about the login)
        print(f"browser did not start: {exc}", file=sys.stderr)
        sys.exit(BUSY)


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
        if button.count() and button.first.is_visible() and button.first.is_enabled():  # the edit form has a greyed 完成
            button.first.click()
            time.sleep(0.8)


def _listed(context, title: str, out: Path) -> bool:
    """The work with this title is in the first screen of the creator centre's list of works."""
    page = context.new_page()
    page.goto(HOME + "creator-micro/content/manage", wait_until="domcontentloaded", timeout=60000)
    for _ in range(30):  # the list loads late (10 s was too short: a post that went out read as failed, 2026-11-23)
        time.sleep(2)
        if page.get_by_text("删除作品").count():
            break
    time.sleep(3)
    page.screenshot(path=str(out / "posted.png"))
    # the whole title: its first 12 characters were "PaperMark：" and two more, so any earlier work starting with the
    # same two characters read as this one posted (audit 2026-12-04)
    return title[:30] in page.inner_text("body")


def _set_cover(page, cover: str, out: Path, plain: bool = False) -> None:
    """The video's own cover picture (the paper page with the title on it, like the user's earlier posts)
    as the upright cover; Douyin makes the wide one from it. Raises when the picture did not take: it was clicked
    through after a fixed wait and once the old frame stayed (2026-12-02/03 the old cover came back, audit 2026-12-04).
    ``plain``: a cartoon cover that is also the video's first frame (脑洞科普, 2026-12-10): the preview cannot change and
    the top is not a light paper page, so the upload is given time to settle and the form's thumbnail just has to be there."""
    page.get_by_text("选择封面", exact=True).first.click()
    time.sleep(4)
    _preview(page, out / "cover-before.png")
    # the dialog has two picture inputs: the first feeds the "AI cover" reference, the second is 上传封面
    page.locator("input.semi-upload-hidden-input[type=file]").nth(1).set_input_files(cover)
    done = page.get_by_role("button", name="完成", exact=True)
    usable = []
    for _ in range(60):  # as in recover(): the big preview shows the new picture, no spinner, 完成 enabled
        time.sleep(1)
        _preview(page, out / "cover-now.png")
        shown = _changed(out / "cover-before.png", out / "cover-now.png") >= CHANGED_MIN or (plain and _ >= 10)
        spinning = page.locator(".semi-spin-spinning:visible").count()
        usable = [done.nth(i) for i in range(done.count()) if done.nth(i).is_visible() and done.nth(i).is_enabled()]
        if shown and usable and not spinning:
            time.sleep(2)
            break
        usable = []
    if not usable:
        page.screenshot(path=str(out / "cover-failed.png"))
        raise RuntimeError("封面图没换上（预览一直是原来的画面）")
    usable[-1].click()
    for _ in range(30):  # processed after 完成
        time.sleep(1)
        heading = page.get_by_text("设置竖封面", exact=True)
        if not (heading.count() and heading.first.is_visible()):
            break
    # the form's upright thumbnail is the account's cover: its upper part is the light paper page, where Douyin's own
    # frame (the title card) is dark (a change from the placeholder to that frame read as success, 2026-12-04)
    for _ in range(20):
        time.sleep(3)
        later = page.get_by_role("button", name="暂不设置", exact=True)  # "also set a wide cover?" (was unreachable, audit 2026-12-05)
        if later.count() and later.first.is_visible():
            later.first.click()
            time.sleep(2)
        try:
            if _paper_top(_upright_thumb(page, out / "thumb-after.png")) or plain:
                return
        except Exception:  # noqa: BLE001 (the thumbnail not there yet)
            continue
    raise RuntimeError("表单上的竖封面不是我们的封面（上半部分不是论文页）")
    later = page.get_by_role("button", name="暂不设置", exact=True)
    if later.count() and later.first.is_visible():
        later.first.click()
        time.sleep(2)


def _set_covers_wide(page, wide: str, upright: str, out: Path) -> None:
    """A wide video (the history series, 2026-12-13) has two covers in the dialog: 设置横封面 (4:3, shown first) and
    设置竖封面 (3:4, the one in the account's grid). Each gets its own picture; raises when 完成 never became usable."""
    def settle(shot: str) -> None:
        for i in range(60):
            time.sleep(1)
            if i >= 10 and not page.locator(".semi-spin-spinning:visible").count():
                break
        time.sleep(2)
        page.screenshot(path=str(out / shot))

    page.get_by_text("选择封面", exact=True).first.click()
    time.sleep(4)
    upload = page.locator("input.semi-upload-hidden-input[type=file]")
    upload.nth(1).set_input_files(wide)
    settle("cover-wide.png")
    page.get_by_role("button", name="设置竖封面", exact=True).last.click()
    time.sleep(3)
    upload = page.locator("input.semi-upload-hidden-input[type=file]")
    upload.nth(upload.count() - 1).set_input_files(upright)
    settle("cover-upright.png")
    done = page.get_by_role("button", name="完成", exact=True)
    usable = [done.nth(i) for i in range(done.count()) if done.nth(i).is_visible() and done.nth(i).is_enabled()]
    if not usable:
        page.screenshot(path=str(out / "cover-failed.png"))
        raise RuntimeError("封面对话框的“完成”点不了")
    usable[-1].click()
    for _ in range(30):
        time.sleep(1)
        heading = page.get_by_text("设置竖封面", exact=True)
        if not (heading.count() and heading.first.is_visible()):
            break
    time.sleep(6)
    _upright_thumb(page, out / "thumb-after.png")


def _add_to_collection(page, name: str) -> bool:
    """The work into the creator's 合集 ``name`` (the form's 添加合集 → 请选择合集); True when it shows as chosen."""
    page.get_by_text("请选择合集", exact=True).first.click(timeout=8000)
    page.wait_for_timeout(1500)
    option = page.get_by_text(name, exact=True)
    for i in range(option.count()):
        if option.nth(i).is_visible():
            option.nth(i).click()
            page.wait_for_timeout(1500)
            return page.get_by_text("请选择合集", exact=True).count() == 0 or name in page.inner_text("body")
    page.keyboard.press("Escape")
    return False


def publish(profile: str, video: str, out_dir: str, title: str, text: str, tags: list[str], visibility: str,
            declare: str, dry_run: bool, cover: str = "", music: dict | None = None, collection: str = "",
            plain_cover: bool = False, wide_cover: str = "") -> int:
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
            if cover:  # the account's cover or no post: Douyin's own frame went out silently once (audit 2026-12-04)
                for attempt in range(2):
                    try:
                        if wide_cover:
                            _set_covers_wide(page, wide_cover, cover, out)
                        else:
                            _set_cover(page, cover, out, plain_cover)
                        break
                    except Exception as exc:  # noqa: BLE001
                        page.keyboard.press("Escape")
                        time.sleep(1.5)
                        if attempt:
                            result("error", f"封面没设上（{type(exc).__name__}: {str(exc)[:120]}），这次不发")
                            return 4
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
            if music and music.get("title"):  # label the work with the library song its sound already carries
                try:
                    _open_music(page)
                    used = False
                    for query in dict.fromkeys([music["title"], music.get("query") or "", f"{music['title']} {music.get('author', '')}".strip()]):
                        if query:  # the song's own name first, then the search that found it
                            _search_music(page, query)
                            used = _use_music(page, music["title"], music.get("author", ""))
                            if used:
                                break
                    page.keyboard.press("Escape")
                    time.sleep(1.5)
                    # the song's name in the page once the search is closed: the label is on the form (the check
                    # read the search results themselves and was always true, audit 2026-12-04)
                    attached = used and music["title"] in page.inner_text("body")
                    if not attached:
                        page.screenshot(path=str(out / "music-missing.png"))
                        result("error", f"抖音音乐《{music['title']}》没挂上，这次不发")
                        return 4
                    cover_note += f"；挂上了抖音音乐《{music['title']}》"
                except Exception as exc:  # noqa: BLE001 (the label is part of the post: no post without it)
                    page.screenshot(path=str(out / "music-error.png"))
                    result("error", f"挂抖音音乐出错（{type(exc).__name__}: {str(exc)[:120]}），这次不发")
                    return 4
            if collection:  # a relationship video goes into the 合集 (2026-12-01)
                try:
                    cover_note += f"；加进了合集《{collection}》" if _add_to_collection(page, collection) else f"；没加进合集《{collection}》"
                except Exception as exc:  # noqa: BLE001
                    cover_note += f"；加合集失败（{type(exc).__name__}）"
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
            if clicked:  # 发布 was clicked: it may be out; never "error", which lets it be posted again (audit 2026-12-05)
                result("unknown", f"点了发布之后出错：{type(exc).__name__}: {str(exc)[:200]}")
            else:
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
                              # how it did: the morning topic list learns from these (journal_video, 2026-11-18)
                              "plays": (item.get("statistics") or {}).get("play_count"), "likes": (item.get("statistics") or {}).get("digg_count"),
                              "collects": (item.get("statistics") or {}).get("collect_count"), "comments": (item.get("statistics") or {}).get("comment_count"),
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
            for _ in range(3):  # older works load as the list scrolls
                page.mouse.wheel(0, 4000)
                time.sleep(2)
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


CHANGED_MIN = 12  # a moved comma in the title scored 26 (2026-12-02); an unchanged picture scores 0-3


def _upright_thumb(page, path: Path) -> Path:
    """A picture of the form's upright cover thumbnail (it sits right above its label 竖封面3:4)."""
    label = page.get_by_text("竖封面3:4", exact=True).first.bounding_box()
    page.screenshot(path=str(path), clip={"x": label["x"], "y": label["y"] - 130, "width": label["width"], "height": 118})
    return path


def _paper_top(path: Path) -> bool:
    """The picture's upper third is light (the paper page of the account's cover), not the dark title card."""
    from PIL import Image, ImageStat

    with Image.open(path) as im:
        grey = im.convert("L")
        top = grey.crop((0, 0, grey.width, grey.height // 3))
        return ImageStat.Stat(top).mean[0] >= 140


def _preview(page, path: Path) -> None:
    """The cover dialog's big preview (its largest picture on screen) saved to ``path``."""
    box = page.evaluate("""() => { let best = null, area = 0;
        for (const el of document.querySelectorAll('img, canvas')) { const r = el.getBoundingClientRect();
          if (r.width * r.height > area && r.top >= 0 && r.left >= 0 && r.bottom <= innerHeight && r.right <= innerWidth) {
            area = r.width * r.height; best = {x: r.left, y: r.top, width: r.width, height: r.height}; } }
        return best; }""")
    if box and box["width"] > 50:
        page.screenshot(path=str(path), clip=box)
    else:
        page.screenshot(path=str(path))


def _changed(before: Path, after: Path) -> float:
    """How much the most changed part of two thumbnails differs (0 same … 255): a cover that only gained the authors'
    photos changes in a few cells, so the largest cell difference is taken, not the mean."""
    from PIL import Image, ImageChops, ImageStat

    a, b = (Image.open(p).convert("L").resize((60, 80)) for p in (before, after))
    cells = [ImageStat.Stat(ImageChops.difference(a.crop(box), b.crop(box))).mean[0]
             for box in ((x, y, x + 10, y + 10) for x in range(0, 60, 10) for y in range(0, 80, 10))]
    return max(cells)


def recover(profile: str, title: str, cover: str, out_dir: str, dry_run: bool, new_title: str = "") -> int:
    """A posted work's upright cover replaced (2026-11-20: the covers with the authors' photos for the videos
    already out too). The work is the one whose title contains ``title``; there must be exactly one. Douyin allows
    5 edits per work. Exit 0 done (or, with --dry-run, set in the form and left unsaved), 1 not logged in, 3 a human
    check, 4 otherwise (result.json and screenshots in <out dir>). ``new_title``: the work's title (作品标题) changed too
    (2026-12-02: a title cut in the wrong place, "陌生人对视时间，长大脑也会同步")."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def result(state: str, note: str = "") -> None:
        (out / "result.json").write_text(json.dumps({"state": state, "note": note, "at": time.time()}, ensure_ascii=False), "utf-8")

    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(HOME + "creator-micro/content/manage", wait_until="domcontentloaded", timeout=60000)
            time.sleep(8)
            if not _logged_in(context) or _qr(page):
                result("login", "登录过期")
                return 1
            named = page.locator(f"xpath=//*[contains(., {json.dumps(title, ensure_ascii=False)}) and not(*[contains(., {json.dumps(title, ensure_ascii=False)})])]")
            if named.count() != 1:  # never the wrong work
                result("error", f"作品列表里标题含“{title}”的有 {named.count()} 条，不是 1 条")
                return 4
            named.first.locator("xpath=ancestor::*[.//*[text()='编辑作品']][1]").locator("text=编辑作品").first.click()
            time.sleep(8)
            page = context.pages[-1]
            if "enter_from=edit_item" not in page.url:
                raise RuntimeError(f"没有进到编辑页（{page.url[:120]}）")
            _dismiss(page)
            time.sleep(2)
            before = _upright_thumb(page, out / "thumb-before.png")
            label = page.get_by_text("竖封面3:4", exact=True).first.bounding_box()
            page.mouse.click(label["x"] + label["width"] / 2, label["y"] - 60)  # the thumbnail above its label
            time.sleep(5)
            # as on the posting page: of the dialog's picture inputs the second is 上传封面
            _preview(page, out / "dialog-before.png")
            page.locator("input.semi-upload-hidden-input[type=file]").nth(1).set_input_files(cover)
            done = page.get_by_role("button", name="完成", exact=True)
            usable = []
            # 完成 is clickable before the upload too, and then keeps the old cover (2026-12-02): it is clicked once the
            # dialog's big preview shows the new picture, no spinner is left and 完成 is enabled
            for _ in range(60):
                time.sleep(1)
                _preview(page, out / "dialog-now.png")
                shown = _changed(out / "dialog-before.png", out / "dialog-now.png") >= CHANGED_MIN
                spinning = page.locator(".semi-spin-spinning:visible").count()
                usable = [done.nth(i) for i in range(done.count()) if done.nth(i).is_visible() and done.nth(i).is_enabled()]
                if shown and usable and not spinning:
                    time.sleep(2)
                    break
                usable = []
            time.sleep(2)
            page.screenshot(path=str(out / "dialog.png"))
            if not usable:
                raise RuntimeError("封面对话框里没有能点的“完成”")
            usable[-1].click()
            for _ in range(120):  # up to 2 min on a slow day (2026-12-14); the cover is processed after 完成 (a spinner over the dialog for some seconds, 2026-12-02)
                time.sleep(1)
                heading = page.get_by_text("设置竖封面", exact=True)
                if not (heading.count() and heading.first.is_visible()):
                    break
            later = page.get_by_role("button", name="暂不设置", exact=True)
            if later.count() and later.first.is_visible():
                later.first.click()
                time.sleep(2)
            _dismiss(page)
            page.screenshot(path=str(out / "form.png"), full_page=True)
            if page.get_by_text("设置竖封面", exact=True).count() and page.get_by_text("设置竖封面", exact=True).first.is_visible():
                raise RuntimeError("封面对话框没有关上")
            change = 0.0
            for _ in range(20):  # the new cover shows in the form once Douyin has processed it
                time.sleep(3)
                change = _changed(before, _upright_thumb(page, out / "thumb-after.png"))
                if change >= CHANGED_MIN:
                    break
            if change < CHANGED_MIN:  # never save a form whose cover did not change (2026-11-20: one was saved unchanged)
                raise RuntimeError(f"封面没有换上（缩略图变化 {change:.0f}）")
            expect = os.environ.get("DOUYIN_EXPECT_THUMB")  # a thumbnail of the wanted cover from a dry run: when the new
            if expect:                                       # cover differs from the old one only in a small tag (2026-12-14)
                off = 255.0
                for _ in range(20):
                    off = _changed(Path(expect), _upright_thumb(page, out / "thumb-after.png"))
                    if off < 6:
                        break
                    time.sleep(3)
                if off >= 6:
                    raise RuntimeError(f"表单里的封面不是要换的那张（差 {off:.0f}）")
            if new_title:
                box = page.locator('input[placeholder*="填写作品标题"]').first
                box.fill(new_title[:30])
                time.sleep(1)
                if box.input_value() != new_title[:30]:
                    raise RuntimeError(f"标题没有改上（现在是“{box.input_value()}”）")
                page.screenshot(path=str(out / "form-title.png"), full_page=True)
            if dry_run:
                result("filled", "封面换好了，没有提交修改。")
                return 0
            page.get_by_role("button", name="提交修改", exact=True).first.click()
            for _ in range(30):
                time.sleep(2)
                if _human_check(page):
                    page.screenshot(path=str(out / "blocked.png"))
                    result("blocked", "抖音要求人机验证")
                    return 3
                if "content/manage" in page.url or "修改成功" in page.inner_text("body"):
                    page.screenshot(path=str(out / "saved.png"))
                    result("saved")
                    return 0
            page.screenshot(path=str(out / "stuck.png"), full_page=True)
            result("unknown", "点了提交修改，但页面没有回到作品列表")
            return 4
        except Exception as exc:  # noqa: BLE001
            try:
                page.screenshot(path=str(out / "error.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
            result("error", f"{type(exc).__name__}: {str(exc)[:300]}")
            return 4
        finally:
            context.close()


# Douyin's own music library (2026-11-28). The upload form's
# 添加音乐 side sheet searches the library; on the web, picking a song only labels the work with it ("仅影响作品底部
# 音乐信息显示，不影响作品声音"), so the video carries the same song in its own sound (the song's audio comes from the
# library's search answer) and the post is labelled with it: the same as "使用同款" in the app.
MUSIC_SEARCH = "music/search/"


def _open_music(page) -> None:
    """The 添加音乐 side sheet. After the cover is set the preview shows 预览封面/标题, and there the button opened
    nothing (two posts went out unlabelled, 2026-11-29): back to 预览视频 first, and a second click if need be."""
    for attempt in range(3):
        tab = page.get_by_text("预览视频", exact=True)
        if tab.count():
            tab.first.click()
            page.wait_for_timeout(1200)
        button = page.get_by_text("添加音乐", exact=True).last
        button.scroll_into_view_if_needed()
        button.locator("xpath=..").click()
        try:
            page.wait_for_selector("input[placeholder='搜索音乐']", timeout=8000)
            page.wait_for_timeout(1000)
            return
        except Exception:  # noqa: BLE001
            button.click(force=True)
            try:
                page.wait_for_selector("input[placeholder='搜索音乐']", timeout=6000)
                page.wait_for_timeout(1000)
                return
            except Exception:  # noqa: BLE001
                continue
    raise TimeoutError("添加音乐 did not open")


def _search_music(page, query: str) -> list[dict]:
    """The library's answer for ``query``: [{id, title, author, seconds, users, audio}] (best match first)."""
    found: list[dict] = []
    seen: list[str] = []

    def on(response):
        from urllib.parse import parse_qs, urlparse

        if MUSIC_SEARCH in response.url:
            seen.append((parse_qs(urlparse(response.url).query).get("keyword") or [""])[0])
        if MUSIC_SEARCH in response.url and seen[-1].strip().lower() == query.strip().lower():
            try:
                for m in response.json().get("music") or []:
                    found.append({"id": m.get("id_str") or str(m.get("id")), "title": m.get("title") or "", "author": m.get("author") or "",
                                  "seconds": (m.get("duration") or m.get("shoot_duration") or 0), "users": m.get("user_count") or 0,
                                  "audio": ((m.get("play_url") or {}).get("url_list") or [""])[0]})
            except Exception:  # noqa: BLE001
                pass

    page.context.on("response", on)
    try:
        box = page.locator("input[placeholder='搜索音乐']")
        box.click(timeout=10000)
        box.fill("")
        box.type(query, delay=40)  # typed key by key: a fill() alone set the value but searched only on the next change
        time.sleep(0.8)
        box.press("Enter")
        for _ in range(30):  # the answer for this very query; wait_for_timeout, not time.sleep: only it lets the events in
            page.wait_for_timeout(500)
            if found:
                break
        page.wait_for_timeout(1000)
    finally:
        page.context.remove_listener("response", on)
    if not found:
        print(f"music search {query!r}: answers seen for {seen}", file=sys.stderr)
    return found


def _use_music(page, title: str, author: str) -> bool:
    """Click 使用 on the card with this title and author (the search must be showing); True when the form shows it."""
    cards = page.locator("[class*=card-container]").filter(has=page.locator("[class*=song-name]", has_text=title))
    for _ in range(24):  # the cards show a moment after the search answer (the label was missed once, 2026-11-29)
        if cards.count():
            break
        page.wait_for_timeout(500)
    for i in range(cards.count()):
        card = cards.nth(i)
        if card.locator("[class*=song-name]").first.inner_text().strip() != title:
            continue
        if author and author not in card.locator("[class*=song-author]").first.inner_text():
            continue
        card.hover()
        time.sleep(0.5)
        card.locator("button", has_text="使用").first.click(force=True)
        time.sleep(2.5)
        return title in page.inner_text("body")
    return False


def sounds(profile: str, video: str, out_dir: str, queries: list[str]) -> int:
    """Search the library for each query (a short clip is uploaded to open the form; nothing is posted) and write
    sounds.json: {query: [songs]}. Exit 0, 1 logged out, 4 otherwise."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(UPLOAD, wait_until="domcontentloaded", timeout=60000)
            time.sleep(6)
            if not _logged_in(context) or _qr(page):
                return 1
            page.set_input_files('input[type=file][accept*="video"]', video)
            page.wait_for_selector('input[placeholder*="填写作品标题"]', timeout=180000)
            time.sleep(4)
            _dismiss(page)
            _open_music(page)
            answer = {q: _search_music(page, q) for q in queries}
            (out / "sounds.json").write_text(json.dumps(answer, ensure_ascii=False, indent=1), "utf-8")
            return 0
        except Exception as exc:  # noqa: BLE001
            page.screenshot(path=str(out / "error.png"))
            (out / "error.txt").write_text(f"{type(exc).__name__}: {exc}", "utf-8")
            return 4
        finally:
            context.close()


def comment(profile: str, video_id: str, text: str, out_dir: str) -> int:
    """The account's own comment under one of its videos, pinned when the page offers 置顶 (2026-11-22: the
    question for the viewers goes in the comments, not in the video). Exit 0 posted (result.json says whether it was
    pinned), 1 logged out, 3 a human check, 4 otherwise."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def result(state: str, note: str = "", pinned: bool = False) -> None:
        (out / "comment.json").write_text(json.dumps({"state": state, "note": note, "pinned": pinned, "text": text, "at": time.time()},
                                                     ensure_ascii=False), "utf-8")

    with sync_playwright() as playwright:
        context = _context(playwright, profile)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(f"https://www.douyin.com/video/{video_id}", wait_until="domcontentloaded", timeout=60000)
            time.sleep(10)
            if _human_check(page):
                page.screenshot(path=str(out / "blocked.png"))
                result("blocked", "抖音要求人机验证")
                return 3
            box = page.get_by_text("留下你的精彩评论吧").first
            if not box.count():
                page.screenshot(path=str(out / "no-box.png"))
                result("error", "没找到评论框（可能没登录）")
                return 1
            box.click()
            time.sleep(1.5)
            page.keyboard.type(text, delay=60)
            time.sleep(1)
            page.keyboard.press("Enter")
            time.sleep(5)
            mine = page.get_by_text(text, exact=True)
            if not mine.count():
                page.screenshot(path=str(out / "not-posted.png"), full_page=True)
                result("error", "回车后评论没有出现在评论区")
                return 4
            pinned = False
            # 2026-11-28: the web offers no 置顶 at all (the video page's ⋯ menu has only 删除评论, the creator centre's comment
            # list only 回复/删除/举报); pinning is in the phone app only. Kept in case the web adds it.
            try:  # the author's own comment: its ⋯ menu may offer 置顶
                mine.first.hover()
                time.sleep(1)
                row = mine.first.locator("xpath=ancestor::*[.//*[contains(@class,'more') or contains(@class,'More')]][1]")
                more = row.locator("[class*=more], [class*=More]").first
                if more.count():
                    more.hover()
                    time.sleep(1)
                    more.click()
                    time.sleep(1)
                pin = page.get_by_text("置顶", exact=True)
                if pin.count() and pin.first.is_visible():
                    pin.first.click()
                    time.sleep(2)
                    pinned = page.get_by_text("已置顶").count() > 0 or page.get_by_text("置顶").count() > 0
            except Exception:  # noqa: BLE001 (the comment is there; pinning is a bonus)
                pass
            page.screenshot(path=str(out / "commented.png"))
            result("posted", "", pinned)
            return 0
        except Exception as exc:  # noqa: BLE001
            try:
                page.screenshot(path=str(out / "error.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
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
    three.add_argument("--plain-cover", action="store_true", help="the cover is a cartoon frame, not the paper page")
    three.add_argument("--wide-cover", default="", help="a wide video's 4:3 cover; --cover is then its 3:4 one")
    three.add_argument("--music-title", default="", help="label the work with this song of Douyin's library")
    three.add_argument("--music-author", default="")
    three.add_argument("--music-query", default="")
    three.add_argument("--collection", default="", help="the creator's 合集 to put the work in")
    four = commands.add_parser("works")
    four.add_argument("profile")
    four.add_argument("out")
    five = commands.add_parser("recover", help="replace a posted work's upright cover")
    five.add_argument("profile")
    five.add_argument("out")
    five.add_argument("--title", required=True, help="a part of the work's title that only it has")
    five.add_argument("--cover", required=True)
    five.add_argument("--dry-run", action="store_true", help="set the cover in the form, do not save")
    five.add_argument("--new-title", default="", help="change the work's title too")
    six = commands.add_parser("comment", help="post (and pin) the account's own comment under a video")
    six.add_argument("profile")
    six.add_argument("video_id")
    six.add_argument("out")
    six.add_argument("--text", required=True)
    seven = commands.add_parser("sounds", help="search Douyin's music library (uploads a clip to open the form, posts nothing)")
    seven.add_argument("profile")
    seven.add_argument("video")
    seven.add_argument("out")
    seven.add_argument("--query", action="append", required=True)
    args = parser.parse_args()
    if args.command == "sounds":
        sys.exit(sounds(args.profile, args.video, args.out, args.query))
    if args.command == "comment":
        sys.exit(comment(args.profile, args.video_id, args.text, args.out))
    if args.command == "recover":
        sys.exit(recover(args.profile, args.title, args.cover, args.out, args.dry_run, args.new_title))
    if args.command == "works":
        sys.exit(works(args.profile, args.out))
    if args.command == "login":
        sys.exit(login(args.profile, args.out, args.minutes))
    if args.command == "check":
        sys.exit(check(args.profile))
    sys.exit(publish(args.profile, args.video, args.out, args.title, args.text, [t for t in args.tags.split(",") if t.strip()],
                     args.visibility, args.declare, args.dry_run, args.cover,
                     {"title": args.music_title, "author": args.music_author, "query": args.music_query} if args.music_title else None,
                     args.collection, args.plain_cover, args.wide_cover))
