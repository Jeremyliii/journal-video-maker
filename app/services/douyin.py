"""Douyin account for posting the journal videos.

The login: Douyin has no publishing API for a personal account, so the videos go up
through the creator centre (creator.douyin.com) in a headless browser that stays logged in as the
account holder. Only the account holder can log in: "抖音登录" typed into the ntfy topic starts scripts/douyin_browser.py,
the QR code comes back as an ntfy picture (again each time Douyin renews it), the account holder scans it with
the Douyin app. The login is kept in ~/.config/mpt-douyin/profile (mode 700), nowhere else.
A human check (slider) is reported, never bypassed.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from loguru import logger

from app.utils import utils

LOGIN_WORDS = {"抖音登录", "登录抖音", "抖音扫码"}
PROFILE = Path.home() / ".config" / "mpt-douyin" / "profile"
BROWSER_PYTHON = Path.home() / "tools" / "browser-venv" / "bin" / "python"
SCRIPT = Path(utils.root_dir()) / "scripts" / "douyin_browser.py"
MINUTES = 10
MAX_CODES = 6  # QR pictures sent in one login: the code is renewed about once a minute

_running = threading.Lock()


def logged_in() -> bool:
    try:
        return subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "check", str(PROFILE)], timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _login(notify) -> None:
    out = Path(utils.storage_dir("douyin", create=True)) / "login"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*"):
        old.unlink()
    process = subprocess.Popen([str(BROWSER_PYTHON), str(SCRIPT), "login", str(PROFILE), str(out), "--minutes", str(MINUTES)])
    sent, seen = 0, 0.0
    try:
        while process.poll() is None:
            code = out / "qr.png"
            if code.is_file() and code.stat().st_mtime > seen and sent < MAX_CODES:
                seen = code.stat().st_mtime
                sent += 1
                notify("用抖音 App 扫这个码登录创作者中心（在这台手机上：先保存图片，再用抖音“扫一扫”从相册选）。"
                       "码大约一分钟换一次，过期了我会发新的。" if sent == 1 else "二维码换新了，用这张。",
                       title="抖音登录" if sent == 1 else f"抖音登录（第 {sent} 张）", tags=["key"], attachment=code)
            time.sleep(2)
    finally:
        if process.poll() is None:
            process.kill()
    state = {}
    try:
        state = json.loads((out / "status.json").read_text("utf-8"))
    except (OSError, ValueError):
        pass
    if process.returncode == 0:
        notify("抖音登录好了，登录状态保存在这台机器上。", title="抖音已登录", tags=["white_check_mark"])
    elif process.returncode == 3:
        notify("抖音弹出了人机验证，我不会去绕过它。过一会儿再发“抖音登录”试试。", title="抖音登录没成功", tags=["warning"])
    else:
        notify(f"{MINUTES} 分钟内没有扫码（{state.get('state') or '浏览器出错'}）。准备好了再发“抖音登录”。", title="抖音登录没成功", tags=["warning"])
    logger.info(f"douyin login finished: exit {process.returncode}, {sent} codes sent")


def handle_message(text: str, notify) -> bool:
    """"抖音登录": start the QR login in the background; False when the text is something else."""
    if text.strip() not in LOGIN_WORDS:
        return False
    if not _running.acquire(blocking=False):
        notify("已经在等你扫码了，看上一条消息里的二维码。", title="抖音登录", tags=["key"])
        return True

    def work() -> None:
        try:
            _login(notify)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"douyin login failed: {exc}")
            notify(f"抖音登录出错：{str(exc)[:200]}", title="抖音登录没成功", tags=["warning"])
        finally:
            _running.release()

    threading.Thread(target=work, daemon=True, name="douyin-login").start()
    return True


def post(task_id: str, cfg: dict, notify=None, *, visibility: str | None = None, dry_run: bool = False) -> bool:
    """Post a finished journal video (the Chinese one) on Douyin: the plan's title, description and
    hashtags, with the video's own cover picture. Never raises: a failed post is reported by ntfy and the day's video
    is already delivered. config [auto_video]: douyin_auto_post, douyin_visibility (public / friends /
    private). The same task is posted once (douyin.json in the task folder)."""
    root = Path(utils.storage_dir("motion")) / task_id
    mark = root / "douyin.json"
    video = root / "output" / "final_video.mp4"
    say = notify or (lambda *a, **k: None)
    try:
        if mark.is_file() and not dry_run:
            logger.info(f"douyin: {task_id} was posted before, skipped")
            return True
        plan = json.loads((root / "plan.json").read_text("utf-8"))
        title = str(plan.get("title") or "").strip()
        if not title or not video.is_file():
            raise RuntimeError("没有标题或成片")
        tags = [str(t).lstrip("#").strip() for t in plan.get("hashtags") or [] if str(t).strip()][:5]
        visibility = visibility or str(cfg.get("douyin_visibility", "public"))
        out = root / "douyin"
        command = [str(BROWSER_PYTHON), str(SCRIPT), "publish", str(PROFILE), str(video), str(out), "--title", title[:30],
                   "--text", str(plan.get("description") or title).strip()[:600], "--tags", ",".join(tags), "--visibility", visibility]
        cover = None
        try:
            cover = make_cover(root, plan)  # the paper page readable on top, badge and title under it
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"douyin cover not made, the video's first frame is used: {exc}")
        cover = cover or root / "output" / "cover.jpg"
        if cover.is_file():
            command += ["--cover", str(cover)]
        if cfg.get("douyin_declare_ai", False):  # off by default
            command += ["--declare", "内容由AI生成"]
        code = subprocess.run(command + (["--dry-run"] if dry_run else []), timeout=1800).returncode
        state = {}
        try:
            state = json.loads((out / "result.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        if code == 0:
            if not dry_run:
                mark.write_text(json.dumps({"at": time.time(), "visibility": visibility, "title": title}, ensure_ascii=False), "utf-8")
                where = {"public": "公开", "friends": "好友可见", "private": "仅自己可见"}[visibility]
                say(f"{title}\n已发到抖音（{where}）。" + (f"\n{state.get('note')}" if state.get("note") else ""), title="抖音已发布", tags=["white_check_mark"])
            return True
        why = {1: "抖音登录过期了，发“抖音登录”重新扫码，然后告诉我补发", 3: "抖音弹出了人机验证，我没有去绕过；这条需要你手动发"}.get(
            code, f"页面没按预期走（{state.get('note') or '原因不明'}）")
        say(f"{title}\n没发到抖音：{why}。", title="抖音没发成", tags=["warning"])
        return False
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"douyin post failed: {exc}")
        say(f"没发到抖音：{str(exc)[:200]}", title="抖音没发成", tags=["warning"])
        return False


# The Douyin cover: the paper's own first page readable in the
# upper half, then the same badge, title and yellow rule as the video's opening shot on the dark lower half.
COVER_SIZE = (1080, 1920)
NAVY, YELLOW = (13, 16, 28), (252, 196, 54)


def _font(style: str, size: int):
    from PIL import ImageFont

    path = subprocess.run(["fc-match", "-f", "%{file}", f"Noto Sans CJK SC:style={style}"], capture_output=True, text=True,
                          timeout=30).stdout.strip()
    return ImageFont.truetype(path, size)


def _title_lines(title: str, font, width: int) -> list[str]:
    """One line if it fits; else two, broken after the comma nearest the middle (or in the middle)."""
    if font.getlength(title) <= width:
        return [title]
    cuts = [i + 1 for i, ch in enumerate(title[:-1]) if ch in "，、：；,"]
    cut = min(cuts, key=lambda i: abs(i - len(title) / 2)) if cuts else (len(title) + 1) // 2
    return [title[:cut], title[cut:]]


def _word_lines(title: str, font, width: int) -> list[str]:
    """An English title wrapped between words."""
    lines, line = [], ""
    for word in title.split():
        if line and font.getlength(f"{line} {word}") > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return lines + [line] if line else lines


def make_cover(root: Path, plan: dict, *, filename: str = "cover-douyin.jpg", badge: tuple[str, str] | None = None,
               english: bool = False) -> Path | None:
    """output/cover-douyin.jpg, or None when the task has no paper page (the plain cover is used then).
    ``english``: the same cover for TikTok (output/cover-tiktok.jpg), the title wrapped between words."""
    from PIL import Image, ImageDraw

    paper = root / "public" / "paper.png"
    title = str(plan.get("title") or "").strip()
    if not paper.is_file() or not title:
        return None
    w, h = COVER_SIZE
    with Image.open(paper) as opened:
        page = opened.convert("RGB")
    page = page.resize((w, round(page.height * w / page.width)))
    image = Image.new("RGB", COVER_SIZE, NAVY)
    image.paste(page.crop((0, 0, w, min(h, page.height))), (0, 0))
    # light veil over the page on top, falling to solid navy where the title stands
    shade = Image.new("L", (1, h))
    top, solid = 860, 1080
    shade.putdata([round(255 * (0.16 if y < top else min(1.0, 0.16 + 0.84 * (y - top) / (solid - top)))) for y in range(h)])
    image.paste(Image.new("RGB", COVER_SIZE, NAVY), (0, 0), shade.resize(COVER_SIZE))
    draw = ImageDraw.Draw(image)
    y = 1090
    journal = badge or _journal_badge(root)
    if journal:
        name_font, date_font = _font("Black", 44), _font("Bold", 30)
        name, date = journal
        gap = 28 if date else 0
        width = name_font.getlength(name) + gap + (date_font.getlength(date) if date else 0) + 96
        left = (w - width) / 2
        draw.rounded_rectangle((left, y, left + width, y + 80), radius=40, fill=YELLOW)
        draw.text((left + 48, y + 40), name, font=name_font, fill=NAVY, anchor="lm")
        if date:
            draw.text((left + 48 + name_font.getlength(name) + gap, y + 42), date, font=date_font, fill=NAVY, anchor="lm")
        y += 80 + 44
    size = 76 if english else 92
    font = _font("Black", size)
    if english:
        lines = _word_lines(title, font, w - 140)
        while len(lines) > 4 and size > 52:
            size -= 4
            font = _font("Black", size)
            lines = _word_lines(title, font, w - 140)
    else:
        lines = _title_lines(title, font, w - 120)
        while max(font.getlength(line) for line in lines) > w - 96 and size > 56:
            size -= 4
            font = _font("Black", size)
    for line in lines:
        draw.text((w / 2, y), line, font=font, fill=(255, 255, 255), anchor="ma")
        y += round(size * 1.22)
    draw.rounded_rectangle((w / 2 - 110, y + 30, w / 2 + 110, y + 44), radius=7, fill=YELLOW)
    out = root / "output" / filename
    image.save(out, "JPEG", quality=90)
    return out


def _journal_badge(root: Path) -> tuple[str, str] | None:
    """(《期刊名》, "2026年11月发表") as on the video's paper shot."""
    try:
        meta = json.loads((root / "journal.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    name = str(meta.get("journal_zh") or meta.get("journal") or "").strip()
    if not name:
        return None
    day = str(meta.get("date") or "")
    date = f"{day[:4]}年{int(day[5:7])}月发表" if len(day) >= 7 and day[:4].isdigit() and day[5:7].isdigit() else ""
    return (f"《{name}》" if meta.get("journal_zh") else name), date


# The posting queue: finished journal videos wait
# here in the order they were made, and mpt-douyin-post.timer posts the oldest one at each of its two
# daily times. With one new video a day, a backlog shrinks by one a day; without a backlog each day's
# video goes out at the first posting time after it is made.
def _queue_path() -> Path:
    return Path(utils.storage_dir("douyin", create=True)) / "queue.json"


def queued() -> list[str]:
    try:
        return [str(t) for t in json.loads(_queue_path().read_text("utf-8"))]
    except (OSError, ValueError):
        return []


def _save(tasks: list[str]) -> None:
    partial = _queue_path().with_suffix(".partial")
    partial.write_text(json.dumps(tasks, indent=1), "utf-8")
    partial.replace(_queue_path())


def enqueue(task_id: str) -> bool:
    """Put a finished video at the end of the queue; False when it is there already or was posted."""
    tasks = queued()
    if task_id in tasks or (Path(utils.storage_dir("motion")) / task_id / "douyin.json").is_file():
        return False
    _save(tasks + [task_id])
    return True


def voice_problems(task_id: str) -> list[str]:
    """What the checks of a Chinese video's voice still found wrong when it was finished: words the voice
    joins against the meaning (split_check.json "left") and polyphones heard misread (pronounce_check.json).
    Such a video is not posted by itself: such mistakes are too noticeable to publish unattended."""
    root = Path(utils.storage_dir("motion")) / task_id
    found = []
    try:
        split = json.loads((root / "split_check.json").read_text("utf-8"))
        if split.get("skipped") or split.get("left") is None:
            found.append("断句检查没有做成")
        found += [f"断句：“{p.get('phrase')}”读成了 {p.get('wrong')}" for p in split.get("left") or []]
    except (OSError, ValueError):
        found.append("没有断句检查记录")
    try:
        # 的 / 地 / 得 written for one another by the listener is spelling, not a misreading (they sound alike)
        found += [f"读音：{json.dumps(p, ensure_ascii=False)[:80]}" for p in json.loads((root / "pronounce_check.json").read_text("utf-8")) or []
                  if not (str(p.get("char")) in "的地得" and str(p.get("heard_as")) in "的地得")]
    except (OSError, ValueError):
        pass
    try:  # the opening line that was to be rewritten and read blind (app/services/opening.py)
        record = json.loads((root / "opening.json").read_text("utf-8"))
        if not record.get("chosen"):
            found.append(f"开场句和标题没通过盲读检查（{record.get('error') or '原因不明'}），用的还是初稿那句")
    except (OSError, ValueError):
        pass  # made before the workshop existed
    try:  # the reviewer's last look before posting (motion_video.final_review): what it said must not go out
        review = json.loads((root / "gpt_review.json").read_text("utf-8"))
        who = {"gpt": "GPT", "claude": "Claude"}.get(review.get("by"), "审查")
        found += [f"{who} 审查：{b}" for b in review.get("blockers") or []]
        if review.get("skipped"):
            found.append("发布前审查没有做成（GPT 和 Claude 都没回答）")
    except (OSError, ValueError):
        pass  # made before this review existed
    return found


def enqueue_checked(task_id: str, notify=None) -> bool:
    """Queue a finished video for posting unless its voice still has a known problem; then it is held back and
    the operator is told what and how to let it through ("python -m app.services.douyin --add <id>" after a fix)."""
    problems = voice_problems(task_id)
    if not problems:
        return enqueue(task_id)
    logger.warning(f"douyin: {task_id} held back, voice problems: {problems}")
    if notify:
        notify("这期配音还有没解决的问题，没有排进抖音发布队列：\n" + "\n".join(f"· {p}" for p in problems[:6])
               + f"\n告诉 Claude 修这期（任务 {task_id[:8]}），修好再发。", title="这期先不发抖音", tags=["warning"])
    return False


def post_next(cfg: dict, notify=None) -> str | None:
    """Post the oldest queued video; the task id, or None when nothing was posted. A video whose folder
    is gone is dropped; one that fails stays first in the queue for the next posting time."""
    base = Path(utils.storage_dir("motion"))
    tasks = queued()
    while tasks and not (base / tasks[0] / "output" / "final_video.mp4").is_file():
        logger.warning(f"douyin queue: {tasks[0]} has no video any more, dropped")
        tasks = tasks[1:]
        _save(tasks)
    if not tasks:
        logger.info("douyin queue is empty")
        return None
    task_id = tasks[0]
    if not post(task_id, cfg, notify):
        return None
    _save([t for t in queued() if t != task_id])
    left = len(queued())
    if notify and left:
        logger.info(f"douyin queue: {left} left")
    return task_id


# After a post, a failed review or a request for changes has to be noticed:
# mpt-douyin-check.timer looks the newest posts up in the creator centre's list about 45 minutes after each
# posting time, and again on the following runs for two days (a review can come later). A problem is
# reported by ntfy once; a post that is fine is not mentioned.
CHECK_DAYS = 2


def _problems(row: dict | None, meta: dict) -> list[str]:
    if row is None:
        return ["作品列表里找不到这条（可能没发出去，或者被删除了）"]
    out = []
    if row["deleted"]:
        out.append("这条已被删除")
    if row["prohibited"]:
        out.append("没过审：被平台禁止展示")
    if row["private"] and meta.get("visibility") == "public":
        out.append("被改成了仅自己可见（多半是审核没通过，或者被限制）")
    if row["reviewing"] and time.time() - float(meta.get("at") or 0) > 6 * 3600:
        out.append("发了 6 小时还在审核中")
    if row["notice"]:
        out.append(f"平台在作品上加了提示：“{row['notice']}”")
    return out


def check_posts(cfg: dict, notify=None) -> int:
    """Look up the posts of the last CHECK_DAYS days; the number of new problems reported."""
    base = Path(utils.storage_dir("motion"))
    recent = []
    for mark in base.glob("*/douyin.json"):
        try:
            meta = json.loads(mark.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if time.time() - float(meta.get("at") or 0) < CHECK_DAYS * 86400 and time.time() - float(meta.get("at") or 0) > 20 * 60:
            recent.append((mark, meta))
    if not recent:
        logger.info("douyin check: no recent posts")
        return 0
    out = Path(utils.storage_dir("douyin", create=True)) / "works.json"
    code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "works", str(PROFILE), str(out)], timeout=300).returncode
    say = notify or (lambda *a, **k: None)
    if code != 0:
        if code == 1:
            say("抖音登录过期了，没法检查审核状态，排队的视频也发不出去。发“抖音登录”重新扫码。", title="抖音需要重新登录", tags=["warning"])
        logger.warning(f"douyin check: the list of works was not read (exit {code})")
        return 0
    rows = json.loads(out.read_text("utf-8"))
    reported = 0
    for mark, meta in recent:
        title = str(meta.get("title") or "")
        # the same title can be there twice (a private test, then the public post): the one made after our post
        same = [r for r in rows if title[:12] and title[:12] in r["text"] and float(r.get("created") or 0) >= float(meta["at"]) - 1800]
        row = min(same, key=lambda r: abs(float(r.get("created") or 0) - float(meta["at"]))) if same else None
        problems = _problems(row, meta)
        new = [p for p in problems if p not in (meta.get("reported") or [])]
        meta.update(checked_at=time.time(), state=row, reported=[*(meta.get("reported") or []), *new])
        mark.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        if new:
            reported += len(new)
            say(f"{title}\n" + "\n".join(f"· {p}" for p in new) + "\n要改内容或重发，告诉 Claude。", title="抖音这条有问题", tags=["warning"])
        logger.info(f"douyin check: {title[:16]} -> {problems or 'ok'}")
    return reported


if __name__ == "__main__":
    import argparse

    from app.services import auto_video

    parser = argparse.ArgumentParser(description="Douyin posting queue")
    parser.add_argument("--post-next", action="store_true", help="post the oldest queued video (mpt-douyin-post.timer)")
    parser.add_argument("--add", nargs="*", default=[], help="task ids to put in the queue")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--check", action="store_true", help="look the recent posts up: review, limits, notices (mpt-douyin-check.timer)")
    args = parser.parse_args()
    for task in args.add:
        print(task, "queued" if enqueue(task) else "already queued or posted")
    if args.list:
        for task in queued():
            plan = Path(utils.storage_dir("motion")) / task / "plan.json"
            print(task, json.loads(plan.read_text("utf-8")).get("title") if plan.is_file() else "(gone)")
    if args.check:
        print(check_posts(auto_video.settings(), auto_video._notify), "new problems")
    if args.post_next:
        settings = auto_video.settings()
        if not settings.get("douyin_auto_post", False):
            print("douyin_auto_post is off")
        else:
            print(post_next(settings, auto_video._notify) or "nothing posted")
