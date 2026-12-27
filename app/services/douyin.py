"""Douyin account for posting the journal videos (2026-11-10).

The login: Douyin has no publishing API for a personal account, so the videos go up
through the creator centre (creator.douyin.com) in a headless browser that stays logged in as the
user. Only the user can log in: "抖音登录" typed into the ntfy topic starts scripts/douyin_browser.py,
the QR code comes back as an ntfy picture (again each time Douyin renews it), the user scans it with
the Douyin app. The login is kept in ~/.config/mpt-douyin/profile (mode 700), nowhere else.
A human check (slider) is reported, never bypassed.
"""

from __future__ import annotations

import json
import re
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


def logged_in() -> bool | None:
    """True / False, or None when it could not be looked at (profile busy, browser would not start, too slow): that is
    no news about the login and is not reported as a lapse (audit 2026-12-05)."""
    try:
        code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "check", str(PROFILE)], timeout=120).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None if code == 75 else code == 0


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
        notify("抖音登录好了，登录状态保存在小主机上。", title="抖音已登录", tags=["white_check_mark"])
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


def _already_up(title: str) -> tuple[dict | None, bool]:
    """(the account's post with this title from the last week, or None; whether the list of works could be read)."""
    out = Path(utils.storage_dir("douyin", create=True)) / "works-before-post.json"
    try:
        code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "works", str(PROFILE), str(out)], timeout=300).returncode
        rows = json.loads(out.read_text("utf-8")) if code == 0 else None
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"douyin: list of works not read before posting: {exc}")
        rows = None
    if rows is None:
        return None, False
    key = title[:16]
    same = [r for r in rows if key and key in str(r.get("text") or "") and time.time() - float(r.get("created") or 0) < 7 * 86400
            and not r.get("deleted")]
    return (same[0] if same else None), True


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
        posted_title = title
        meta = {}
        try:
            meta = json.loads((root / "journal.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        if cfg.get("douyin_papermark", True) and meta and meta.get("kind") != "ainews":
            # Douyin's 科研人成长计划 (2026-11-25): paper read-throughs titled "PaperMark：…" with #papermark
            # #科研人成长计划 may be picked for extra traffic; the video, its cover and our own title stay as they are
            posted_title = f"PaperMark：{title}"
            tags = ["papermark", "科研人成长计划"] + [t for t in tags if t.lower() not in ("papermark", "科研人成长计划")][:3]
        elif cfg.get("douyin_papermark", True) and (root / "style.txt").is_file() and \
                (root / "style.txt").read_text("utf-8").strip() == "brainhole":
            # the 脑洞科普 cartoons answer a "what if" question: the same plan's 科研人的有问必答 track (2026-12-08)
            posted_title = f"科研人的有问必答：{title}"
            tags = ["科研人的有问必答", "科研人成长计划"] + [t for t in tags if t not in ("科研人的有问必答", "科研人成长计划")][:3]
        visibility = visibility or str(cfg.get("douyin_visibility", "public"))
        out = root / "douyin"
        if not dry_run:  # never twice (2026-11-23: a post that went out was not confirmed, stayed first in the queue, went out again)
            already, readable = _already_up(title)
            attempted = (out / "attempt.json").is_file()
            if already:
                mark.write_text(json.dumps({"at": float(already.get("created") or time.time()), "visibility": visibility, "title": title,
                                            "state": already, "found_before_posting": True}, ensure_ascii=False), "utf-8")
                logger.warning(f"douyin: {task_id} is already on the account ({already.get('id')}), not posted again")
                return True
            if attempted and not readable:
                say(f"{title}\n上次发布没确认成功，这次又读不到作品列表，为了不重复发，先不发。告诉 Claude 看一下。", title="抖音先不发", tags=["warning"])
                return False
            out.mkdir(parents=True, exist_ok=True)
            (out / "attempt.json").write_text(json.dumps({"at": time.time()}), "utf-8")
        command = [str(BROWSER_PYTHON), str(SCRIPT), "publish", str(PROFILE), str(video), str(out), "--title", posted_title[:30],
                   "--text", str(plan.get("description") or title).strip()[:600], "--tags", ",".join(tags), "--visibility", visibility]
        style = (root / "style.txt").read_text("utf-8").strip() if (root / "style.txt").is_file() else ""
        cover = None
        try:  # the history series brings its own finished cover (big title on a painting; 2026-12-13)
            if style == "history":
                raise LookupError("own cover")
            # the paper page on top with the authors' portraits, badge and title under it: the account's cover
            # (2026-12-04, after it was swapped for the video's first frame: the old design stays, only the photos are added)
            cover = make_cover(root, plan)
        except LookupError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"douyin cover not made, the video's first frame is used: {exc}")
        cover = cover or root / "output" / "cover.jpg"
        if cover is not None and cover.is_file():
            command += ["--cover", str(cover)]
            if (root / "style.txt").is_file() and (root / "style.txt").read_text("utf-8").strip() in ("brainhole", "vlog", "history"):
                # the cartoon cover is the video's first frame, no paper page (2026-12-10); the same for the owner's own
                # camera vlogs (style "vlog", 2026-12-12: the hike from the DJI camera)
                command += ["--plain-cover"]
            if style == "history" and (root / "output" / "cover-wide.jpg").is_file():  # a wide video: 4:3 and 3:4 covers
                command += ["--wide-cover", str(root / "output" / "cover-wide.jpg")]
        try:  # the song of Douyin's library mixed into the video: the post is labelled with it (motion_video.render, 2026-11-28)
            music = json.loads((root / "bgm.json").read_text("utf-8")).get("douyin_music") or {}
        except (OSError, ValueError):
            music = {}
        if music.get("title"):
            command += ["--music-title", music["title"], "--music-author", music.get("author", ""),
                        "--music-query", music.get("query") or music["title"]]
        if relationship_topic(root, plan) and cfg.get("douyin_relationship_collection"):
            command += ["--collection", str(cfg["douyin_relationship_collection"])]
        if style == "history" and cfg.get("douyin_history_collection"):  # its own 合集 (2026-12-13)
            command += ["--collection", str(cfg["douyin_history_collection"])]
        own_footage = (root / "style.txt").is_file() and (root / "style.txt").read_text("utf-8").strip() == "vlog"
        if cfg.get("douyin_declare_ai", False) and not own_footage:  # the owner's camera vlogs are not AI-made (2026-12-12)
            command += ["--declare", "内容由AI生成"]
        (out / "result.json").unlink(missing_ok=True)  # never an earlier run's answer
        code = subprocess.run(command + (["--dry-run"] if dry_run else []), timeout=1800).returncode
        state = {}
        try:
            state = json.loads((out / "result.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        if code == 75 or (code and state.get("state") in ("error", "login", "blocked")):
            # stopped before 发布 was clicked: not out, so no "tried before" mark (it held the queue's head once the list
            # of works could not be read; audit 2026-12-05)
            (out / "attempt.json").unlink(missing_ok=True)
        if code == 0:
            if not dry_run:
                mark.write_text(json.dumps({"at": time.time(), "visibility": visibility, "title": title}, ensure_ascii=False), "utf-8")
                ledger_add(task_id, title, time.time())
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


# The Douyin cover (2026-11-10): the paper's own first page readable in the
# upper half, then the same badge, title and yellow rule as the video's opening shot on the dark lower half.
COVER_SIZE = (1080, 1920)
NAVY, YELLOW = (13, 16, 28), (252, 196, 54)


def _font(style: str, size: int):
    from PIL import ImageFont

    path = subprocess.run(["fc-match", "-f", "%{file}", f"Noto Sans CJK SC:style={style}"], capture_output=True, text=True,
                          timeout=30).stdout.strip()
    return ImageFont.truetype(path, size)


# a line of a title never starts with these: they lean on the word before ("陌生人 | 之间", "感情 | 吗")
LEANING = ("之间", "之后", "之前", "以后", "以前", "以来", "的", "地", "得", "了", "吗", "呢", "吧", "啊", "着", "过", "们",
           "里", "上", "中", "后", "时", "？", "?", "！", "。")
# nor does a first line end with one that leans on what follows ("伤害会 | 影响")
LEANING_ON = tuple("会能要在把被和跟对是让给从向更最很都也就还不没才又再")


def _title_cuts(title: str) -> dict[int, int]:
    """{place a comma-less title may be broken: strength}: after a prosodic boundary (PaddleSpeech's predictor, as
    for the voice, pronounce.prosody_levels; strength = its level), else between dictionary words (jieba, 1);
    never inside a word ("陌生人之|间", 2026-11-20)."""
    from app.services import pronounce

    kept = [i for i, ch in enumerate(title) if pronounce.KEPT.match(ch)]
    try:
        levels = pronounce.prosody_levels(title)
        if len(levels) == len(kept):
            cuts = {kept[k] + 1: level for k, level in enumerate(levels[:-1]) if level >= 1}
            if cuts:
                return cuts
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"title break by prosody skipped: {exc}")
    import jieba

    jieba.setLogLevel(60)
    cuts, at = {}, 0
    for word in jieba.cut(title, HMM=False):
        at += len(word)
        cuts[at] = 1
    cuts.pop(len(title), None)
    return cuts


def _title_lines(title: str, font, width: int) -> list[str]:
    """One line if it fits; else two, broken after the comma nearest the middle, else at the best word boundary:
    near the middle, a strong prosodic boundary, both lines fitting, the second not starting with a leaning word."""
    if font.getlength(title) <= width:
        return [title]
    commas = [i + 1 for i, ch in enumerate(title[:-1]) if ch in "，、：；,"]
    if commas:
        cut = min(commas, key=lambda i: abs(i - len(title) / 2))
        return [title[:cut], title[cut:]]
    cuts = _title_cuts(title) or {(len(title) + 1) // 2: 1}

    def score(cut: int) -> float:
        lean = 10 if title[cut:].startswith(LEANING) or title[:cut].endswith(LEANING_ON) else 0
        tight = 3 if font.getlength(title[:cut]) > width or font.getlength(title[cut:]) > width else 0
        return abs(cut - len(title) / 2) - 1.5 * (cuts[cut] >= 2) + lean + tight

    cut = min(cuts, key=score)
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
    _portraits(root, image, english=english)
    y = 1090
    journal = badge or _journal_badge(root)
    if journal:
        name, date = journal
        gap = 28 if date else 0
        for size in range(44, 22, -2):  # a long English name must still fit (2026-11-20: it ran off both edges)
            name_font, date_font = _font("Black", size), _font("Bold", min(30, size - 10))
            width = name_font.getlength(name) + gap + (date_font.getlength(date) if date else 0) + 96
            if width <= w - 60:
                break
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


def _portraits(root: Path, image, *, english: bool = False) -> None:
    """The lead and senior authors' photos over the lower part of the page, named (app/services/authors.py; serious
    topics only, 2026-11-19). Nothing when no photo passed its checks."""
    from PIL import Image, ImageDraw

    from app.services import authors

    try:
        people = authors.find(root)   # every topic (2026-11-19: the cover and the first page with the authors)
    except Exception as exc:  # noqa: BLE001 (the cover goes out without them)
        logger.warning(f"author photos skipped: {type(exc).__name__}: {exc}")
        people = []
    if not people:
        return
    w = image.width
    pw, ph, gap, top = 330, 400, 40, 560
    left = (w - len(people) * pw - (len(people) - 1) * gap) / 2
    draw = ImageDraw.Draw(image)
    name_font, place_font = _font("Black", 34), _font("Bold", 24)
    for i, person in enumerate(people):
        with Image.open(root / "authors" / person["photo"]) as opened:
            photo = opened.convert("RGB")
        scale = max(pw / photo.width, ph / photo.height)
        photo = photo.resize((round(photo.width * scale), round(photo.height * scale)))
        cx, cy = (photo.width - pw) // 2, min((photo.height - ph) // 2, round(photo.height * 0.08))  # keep the head in
        photo = photo.crop((cx, cy, cx + pw, cy + ph))
        x = round(left + i * (pw + gap))
        draw.rectangle((x - 8, top - 8, x + pw + 8, top + ph + 8), fill=(255, 255, 255))
        image.paste(photo, (x, top))
        draw.rectangle((x, top + ph - 92, x + pw, top + ph), fill=(13, 16, 28))
        draw.text((x + pw / 2, top + ph - 62), _fit_text(_short_name(person["name"], name_font, pw - 24), name_font, pw - 24), font=name_font,
                  fill=(255, 255, 255), anchor="mm")
        place = _smaller_to_fit(person["institution"], place_font, pw - 24)  # "University College Lond…" (2026-12-03)
        draw.text((x + pw / 2, top + ph - 24), _fit_text(person["institution"], place, pw - 24), font=place, fill=YELLOW, anchor="mm")


def _short_name(name: str, font, width: int) -> str:
    """The name as it fits: middle names left out when the whole one is too long ("Daniel Simon Mills" -> "Daniel Mills")."""
    parts = name.split()
    if font.getlength(" ".join(parts)) > width and len(parts) > 2:
        parts = [parts[0], parts[-1]]
    return " ".join(parts)


def _smaller_to_fit(text: str, font, width: int, least: float = 0.7):
    """The font, a size smaller until ``text`` fits ``width`` (down to ``least`` of its size); cut only below that."""
    size = font.size
    while font.getlength(text) > width and font.size > size * least:
        font = font.font_variant(size=font.size - 1)
    return font


def _fit_text(text: str, font, width: int) -> str:
    while font.getlength(text) > width and len(text) > 4:
        text = text[:-2].rstrip() + "…"
    return text


def _journal_badge(root: Path) -> tuple[str, str] | None:
    """(《期刊名》, "2026年11月发表") as on the video's paper shot."""
    try:
        meta = json.loads((root / "journal.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if meta.get("kind") == "ainews":  # a news page: the source as it is called, the day it came out (ai_news.py)
        day = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(meta.get("date") or ""))
        return str(meta.get("source") or ""), (f"{int(day.group(2))}月{int(day.group(3))}日发布" if day else "")
    chinese = str(meta.get("journal_zh") or "").strip()
    if not chinese:  # the record lacks it: the name the voice-over gives, as on the video's paper shot (motion_video)
        try:
            named = re.search(r"《([^》]{2,20})》", json.loads((root / "plan.json").read_text("utf-8")).get("full_voiceover") or "")
            chinese = named.group(1) if named else ""
        except (OSError, ValueError):
            pass
    name = f"《{chinese}》" if chinese else str(meta.get("journal") or "").strip()
    if not name:
        return None
    day = str(meta.get("date") or "")
    date = f"{day[:4]}年{int(day[5:7])}月发表" if len(day) >= 7 and day[:4].isdigit() and day[5:7].isdigit() else ""
    return name, date


# The posting queue (2026-11-10): finished journal videos wait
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
    try:  # the same Chinese video on WeChat Channels too (2026-11-30)
        from app.config import config as _config

        if _config.auto_video.get("weixin_auto_post", True):
            from app.services import weixin

            weixin.enqueue(task_id)
    except Exception as exc:  # noqa: BLE001 (Douyin goes on regardless)
        logger.warning(f"weixin: {task_id} not queued: {exc}")
    return True


RELATIONSHIP = re.compile(r"恋爱|情侣|伴侣|婚|分手|吵架|约会|心动|吸引|招人喜欢|夫妻|前任|复合|吃醋|出轨|暧昧|对象|"
                          r"朋友|友谊|闺蜜|倾诉|亲密|依恋|孤独|共情|家人|爸妈|父母")


def relationship_topic(root: Path, plan: dict) -> bool:
    """A video for the 情感关系 合集: the morning list's theme said so, or its title and description are about
    love, marriage, friends or family."""
    try:
        from app.services import authors

        if authors.theme(root) in ("恋爱", "情感与人际关系", "婚姻", "朋友", "家庭", "孤独"):
            return True
    except Exception:  # noqa: BLE001
        pass
    return bool(RELATIONSHIP.search(f"{plan.get('title', '')} {plan.get('description', '')}"))


def voice_problems(task_id: str) -> list[str]:
    """What the checks of a Chinese video's voice still found wrong when it was finished: words the voice
    joins against the meaning (split_check.json "left") and polyphones heard misread (pronounce_check.json).
    Such a video is not posted by itself (2026-11-13)."""
    root = Path(utils.storage_dir("motion")) / task_id
    found = []
    try:
        split = json.loads((root / "split_check.json").read_text("utf-8"))
        if split.get("skipped") or split.get("left") is None:
            found.append("断句检查没有做成")
        found += [f"断句：“{p.get('phrase')}”读成了 {p.get('wrong')}" for p in split.get("left") or []]
        if str(split.get("rules", "")).startswith("skipped"):  # the prosody rules (pronounce.rule_problems), 2026-11-20
            found.append(f"断句规则检查没有做成（{split['rules'][9:80]}）")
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
    try:  # the finished picture, looked at shot by shot (motion_video.final_look)
        seen = json.loads((root / "visual_review.json").read_text("utf-8"))
        if not seen.get("ok", True):
            found += [f"画面：{p}" for p in seen.get("problems") or ["成片画面有问题"]]
    except (OSError, ValueError):
        pass
    try:  # the reviewer's last look before posting (motion_video.final_review): what it said must not go out
        review = json.loads((root / "gpt_review.json").read_text("utf-8"))
        who = {"gpt": "GPT", "claude": "Claude"}.get(review.get("by"), "审查")
        found += [f"{who} 审查：{b}" for b in review.get("blockers") or []]
        if review.get("skipped"):
            found.append("发布前审查没有做成（GPT 和 Claude 都没回答）")
    except (OSError, ValueError):
        pass  # made before this review existed
    return found


def _ledger_path() -> Path:
    return Path(utils.storage_dir("douyin", create=True)) / "posted.json"


def ledger() -> list[dict]:
    """Every post ever made on Douyin: {task, title, at, deleted}; kept when the task folder is pruned."""
    try:
        return json.loads(_ledger_path().read_text("utf-8"))
    except (OSError, ValueError):
        return []


def ledger_add(task_id: str, title: str, at: float, deleted: bool = False) -> None:
    rows = [r for r in ledger() if r.get("task") != task_id]
    rows.append({"task": task_id, "title": title, "at": at, "deleted": deleted})
    _ledger_path().write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")


def posted_before(task_id: str) -> str:
    """The title of an earlier post of the same topic (same title, or the video this one was remade from), else ""."""
    base = Path(utils.storage_dir("motion"))
    root = base / task_id
    try:
        title = str(json.loads((root / "plan.json").read_text("utf-8")).get("title") or "")
    except (OSError, ValueError):
        title = ""
    chain, at = set(), root
    for _ in range(6):  # this video's line of remakes
        if not (at / "redo_of.txt").is_file():
            break
        at = base / (at / "redo_of.txt").read_text("utf-8").strip()
        chain.add(at.name)
    for mark in base.glob("*/douyin.json"):
        if mark.parent.name == task_id:
            continue
        try:
            meta = json.loads(mark.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        gone = meta.get("deleted") or any("找不到这条" in str(r) for r in meta.get("reported") or [])
        if gone:  # a post deleted from the account (deleted to be fixed and posted again) does not count as posted (2026-12-01)
            continue
        if meta.get("visibility") == "public" and (mark.parent.name in chain or (title and meta.get("title") == title)):
            return str(meta.get("title") or mark.parent.name)
    for row in ledger():  # posts whose folder was pruned
        if not row.get("deleted") and row.get("task") != task_id and (row.get("task") in chain or (title and row.get("title") == title)):
            return str(row.get("title") or "")
    return ""


def enqueue_checked(task_id: str, notify=None) -> bool | None:
    """Queue a finished video for posting unless its voice still has a known problem; then it is held back and
    the user is told what and how to let it through ("python -m app.services.douyin --add <id>" after a fix)."""
    if task_id in queued():
        return True  # queued already: nothing to mend (it set off a needless replacement, audit 2026-12-05)
    before = posted_before(task_id)
    if before:  # never the same topic twice (2026-11-16, about a sample of an already posted video going out again)
        logger.warning(f"douyin: {task_id} not queued, its topic was posted before ({before})")
        if notify:
            notify(f"这个选题已经发过抖音（{before}），不重复发。", title="这期不发抖音", tags=["warning"])
        return None  # not held: nothing for repair to do
    # every check a post needs, now (only the voice was looked at here; the spec was found out at posting time and
    # nothing mended it, audit 2026-12-05)
    problems = ready(task_id)
    if not problems:
        return enqueue(task_id)
    logger.warning(f"douyin: {task_id} held back, voice problems: {problems}")
    if notify:
        notify("这期配音还有没解决的问题，没有排进抖音发布队列：\n" + "\n".join(f"· {p}" for p in problems[:6])
               + f"\n告诉 Claude 修这期（任务 {task_id[:8]}），修好再发。", title="这期先不发抖音", tags=["warning"])
    return False


def _looked_at(root: Path) -> bool:
    """The finished picture was looked at; when the look could not run (2026-11-29: Claude's session limit and GPT's
    hourly limit both hit, "looked": false yet "ok": true, and the video went out unchecked) it is tried again now."""
    path = root / "visual_review.json"
    try:
        seen = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        seen = {"looked": False}  # no record is no look: it is made now (missing files passed, audit 2026-12-04)
    if seen.get("looked", True):
        return bool(seen.get("ok", True))
    try:
        from app.services import motion_video as mv

        path.unlink(missing_ok=True)
        mv.final_look(root, mv._read(root / "timing.json"))
        seen = json.loads(path.read_text("utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"final look again failed: {exc}")
        return False
    return bool(seen.get("looked")) and bool(seen.get("ok", True))


def spec_problems(task_id: str) -> list[str]:
    """Where a finished video is not what the owner agreed to (audit 2026-12-04: every one of these went out silently
    before): the 论文带读 style, the HyperFrames look, the red key words on the title card, one sentence for a title,
    30-odd seconds, and track #44 on the Chinese videos."""
    import subprocess

    from app.services import motion_video as mv

    root = Path(utils.storage_dir("motion")) / task_id
    english = (root / "lang.txt").is_file()
    found = []
    style = (root / "style.txt").read_text("utf-8").strip() if (root / "style.txt").is_file() else ""
    if str(mv.settings().get("journal_style") or "") == "academic" and (root / "journal.json").is_file() and style != "academic" \
            and not (root / "classic_ok.txt").is_file():   # the owner picked a paper with no free PDF (2026-12-25)
        found.append("没做成论文带读格式（是老格式）")
    renderer = (root / "renderer.txt").read_text("utf-8").strip() if (root / "renderer.txt").is_file() else ""
    if renderer and not renderer.startswith("hyperframes"):
        found.append(f"渲染换成了旧引擎（{renderer[:60]}）")
    try:
        plan = json.loads((root / "plan.json").read_text("utf-8"))
    except (OSError, ValueError):
        plan = {}
    title = str(plan.get("title") or "")
    if not english and re.search(r"[。！？!?].", title):
        found.append(f"标题不止一句：{title[:40]}")
    approved = (root / "owner_approved.txt").is_file()  # the owner took this video as it is (读不懂别人心思, 2026-12-04)
    if False:  # no longer a blocker (2026-12-05); the photo is still searched for when made
        a_json = root / "authors" / "authors.json"
        try:
            faces = [x for x in json.loads(a_json.read_text("utf-8")) if x.get("photo")] if a_json.is_file() else []
        except ValueError:
            faces = []
        if not faces:  # the half-empty title card the owner deleted twice (2026-12-04)
            found.append("开头标题卡没有作者照片（下面大半屏是空的）")
    if style == "academic" and not approved:  # the same figure over and over (four of six shots, 2026-12-04) or twice in a row
        shown = [str((x.get("data") or {}).get("image") or "") for x in (plan.get("scenes") or [])[1:-1]]
        have = {q.name for q in (root / "public").glob("scene_*.png")}
        from app.services import academic

        pub = root / "public"
        groups_all = academic.distinct_pictures(pub, sorted(have))
        # twice in a row only counts when there was another picture to show (a paper without figures has its first
        # page and its passages only, 2026-12-04)
        if len(groups_all) >= 3 and any(a and (a == b or academic.lookalike(pub / a, pub / b)) for a, b in zip(shown, shown[1:])):
            found.append("相邻两幕用了同一张图（或几乎一样的图）")
        groups = academic.distinct_pictures(pub, sorted(have))  # one per set of look-alike pictures
        same = lambda x, y: x == y or academic.lookalike(pub / x, pub / y)  # noqa: E731
        unused = [g for g in groups if not any(same(g, x) for x in shown if x)]
        if unused and any(sum(same(g, x) for x in shown if x) >= 2 for g in groups):
            found.append(f"同一张图用了好几次，另有 {len(unused)} 张图没用上")
    first = (plan.get("scenes") or [{}])[0]
    mark_words = str((first.get("data") or {}).get("highlight") or "")
    if style == "academic" and (not mark_words or mark_words not in str(first.get("headline") or "")):
        # an empty one passed before (the red went quietly, audit 2026-12-05)
        found.append("标题卡上的红色关键词丢了")
    try:
        seconds = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                        str(root / "output" / "final_video.mp4")], capture_output=True, text=True, timeout=30).stdout or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        seconds = 0
    if style == "academic" and not 24 <= seconds <= 45:  # 30-35 s agreed; 20-50 let a 48 s English video through
        found.append(f"时长 {seconds:.0f} 秒，不在 30 秒左右")
    if not english and style == "academic":
        try:
            want = (json.loads((Path(utils.storage_dir("journal")) / "bgm_choice.json").read_text("utf-8")).get("douyin_music") or {}).get("title")
            got = (json.loads((root / "bgm.json").read_text("utf-8")).get("douyin_music") or {}).get("title")
        except (OSError, ValueError):
            want, got = "?", None
        if want and got != want:
            found.append(f"配乐不是约定的那首（{got or '没有配乐记录'}）")
    return found


TERRITORY = re.compile(r"hong\s*kong|taiwan|macau|macao|tibet|香港|台湾|臺灣|澳门|西藏", re.I)
# a hit that is an address or a correct label, not an entry beside countries: "University of Macau, Taipa, Macau S.A.R.,
# China" on the paper's first page held a video that showed no list at all (2026-12-13); "Hong Kong, China", "中国香港"
_TERRITORY_OK_AFTER = re.compile(
    r"\s*,?\s*(?:S\.?\s?A\.?\s?R\b|Special\s+Administrative)|\s*,\s*(?:P\.?\s?R\.?\s*|People.?s\s+Republic\s+of\s+|Province\s+of\s+)?China\b"
    r"|\s*\(\s*China\s*\)|(?:\s+[A-Z][A-Za-z]+){0,2}\s+(?:Universit|Polytechnic|Institute|College|Hospital|Academy)"
    r"|an\b|ans\b|特别行政区|特區|地区|省|(?:中文|科技|理工|城市|浸会|教育|师范|民族)?大学", re.I)
_TERRITORY_OK_BEFORE = re.compile(r"(?:Universit\w*|College|Institute|Academy|Hospital)\s+of\s*$|中国\s*$|我国\s*$", re.I)
COUNTED_AS_COUNTRIES = re.compile(r"(\d+|[一二三四五六七八九十百两多几]+)个国家(?!和地区|或地区|及地区|与地区|/地区)")
_BARE_ZH = re.compile(r"(?<!中国)(?<!我国)(香港|台湾|臺灣|澳门|西藏)(?!特别行政区|地区|省|(?:中文|科技|理工|城市|浸会|教育|师范|民族)?大学)")
TERRITORY_CHECK = 3  # territory_check.json written by an older check is read anew


def territory_names(text: str) -> set[str]:
    """Hong Kong, Taiwan, Macau or Tibet named in ``text`` as an entry of its own (beside countries, in a comparison);
    not in an address or a label that says whose it is."""
    text = " ".join((text or "").split())
    found = set()
    for m in TERRITORY.finditer(text):
        if _TERRITORY_OK_AFTER.match(text, m.end()) or _TERRITORY_OK_BEFORE.search(text[max(0, m.start() - 40):m.start()]):
            continue
        found.add(re.sub(r"\s+", " ", m.group(0)).title())
    return found


def picture_territories(picture: Path) -> set[str] | None:
    """territory_names of what is printed in a picture (tesseract; remembered per file in the task's
    territory_ocr.json); None when it could not be read."""
    picture = Path(picture)
    memo = picture.parent.parent / "territory_ocr.json"
    try:
        stat = picture.stat()
    except OSError:
        return set()
    key = [stat.st_mtime_ns, stat.st_size, TERRITORY_CHECK]
    try:
        known = json.loads(memo.read_text("utf-8"))
    except (OSError, ValueError):
        known = {}
    entry = known.get(picture.name)
    if isinstance(entry, dict) and entry.get("key") == key:
        return set(entry.get("names") or [])
    try:
        result = subprocess.run(["tesseract", str(picture), "-"], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    names = territory_names(result.stdout)
    known[picture.name] = {"key": key, "names": sorted(names)}
    try:
        memo.write_text(json.dumps(known, ensure_ascii=False), "utf-8")
    except OSError:
        pass
    return names


def paper_territories(root: Path) -> set[str]:
    """The territories the paper itself names (its PDF when the task has one, the facts and the paper record): its
    sample is then "N个国家和地区", never "N个国家"."""
    text = ""
    for name in ("input.json", "journal.json"):
        try:
            text += (root / name).read_text("utf-8") + "\n"
        except OSError:
            pass
    if (root / "paper.pdf").is_file():
        try:
            import fitz

            with fitz.open(root / "paper.pdf") as doc:
                text += "\n".join(page.get_text() for page in doc)
        except Exception as exc:  # noqa: BLE001 (a PDF that does not open is no reason to stop a video)
            logger.info(f"territory: {root.name} paper.pdf not read: {exc}")
    return territory_names(text)


def territory_wording(text: str, listed: bool = True) -> str:
    """``text`` (Chinese words said or shown) with "N个国家" as "N个国家和地区" when the paper's list has a territory
    (``listed``), and 香港/台湾/澳门/西藏 never without 中国 before them."""
    if listed:
        text = COUNTED_AS_COUNTRIES.sub(lambda m: f"{m.group(1)}个国家和地区", text)
    return _BARE_ZH.sub(lambda m: "中国" + m.group(1), text)


_WORDED = ("voice_text", "full_voiceover", "title", "cover_text", "description", "headline", "text", "highlight", "opening_hook",
           "opening")


def territory_reworded(value, listed: bool = True, key: str = ""):
    """A plan or voice-over record with territory_wording applied to its spoken and shown Chinese fields."""
    if isinstance(value, str):
        return territory_wording(value, listed) if key in _WORDED else value
    if isinstance(value, list):
        return [territory_reworded(item, listed, key) for item in value]
    if isinstance(value, dict):
        return {k: territory_reworded(item, listed, k) for k, item in value.items()}
    return value


def _worded_strings(value, key: str = ""):
    if isinstance(value, str):
        if key in _WORDED:
            yield value
    elif isinstance(value, list):
        for item in value:
            yield from _worded_strings(item, key)
    elif isinstance(value, dict):
        for k, item in value.items():
            yield from _worded_strings(item, k)


def shown_pictures(plan: dict) -> list[str]:
    """The paper pictures the plan's shots show (figures, passages, the first page), in order, each once."""
    names = [str((s.get("data") or {}).get("image") or "") for s in plan.get("scenes") or []]
    return list(dict.fromkeys(n for n in names if n))


def territory_problems(task_id: str) -> list[str]:
    """Douyin cut "童年家境困难的人，成年后感恩更少" (109k plays) to friends-only for 涉及领土主权相关表述不当 (a
    screenshot, 2026-12-13): the paper's figure on screen listed Hong Kong among its countries and the voice said
    "22个国家". So for the Chinese platforms: no figure or quoted passage a shot shows names Hong Kong, Taiwan, Macau or
    Tibet as an entry, and the words never count such a list as "N个国家". The last check only: the pictures and the
    wording are kept clean when the video is made (academic.prepare, motion_video.synthesize_voice) and a held video is
    mended by repair (academic.fix_territory). Remembered until the plan changes."""
    root = Path(utils.storage_dir("motion")) / task_id
    mark = root / "territory_check.json"
    try:
        plan_text = (root / "plan.json").read_text("utf-8")
        plan = json.loads(plan_text)
        stamp = (root / "plan.json").stat().st_mtime_ns
    except (OSError, ValueError):
        return []
    try:
        known = json.loads(mark.read_text("utf-8"))
        if known.get("v") == TERRITORY_CHECK and known.get("plan") == stamp:
            return list(known["problems"])
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    found = []
    named: set[str] = set()
    for name in shown_pictures(plan):
        picture = root / "images" / name
        if not picture.is_file():
            picture = root / "public" / name
        got = picture_territories(picture)
        if got is None:
            return []  # not read: asked again next time, nothing remembered
        named |= got
    if named:
        found.append(f"画面上的论文图把{'、'.join(sorted(named))}和国家并列（抖音判过“领土主权相关表述不当”，限成好友可见）：换掉这张图")
    said = "\n".join(_worded_strings(plan))
    # a count ("48个国家") of a paper that names a territory; a loose "多个国家" only with such a list on screen (a paper
    # that mentions Taiwan in its literature review held a video whose own surveys had none, 2026-12-13)
    counts = [m.group(0) for m in COUNTED_AS_COUNTRIES.finditer(said) if named or not re.fullmatch(r"[多几]+", m.group(1))]
    if counts and (named or paper_territories(root)):
        found.append(f"旁白说“{counts[0]}”，名单里有地区：改成“{counts[0]}和地区”")
    if _BARE_ZH.search(said):
        found.append("文案里香港/台湾/澳门/西藏前面没写“中国”")
    mark.write_text(json.dumps({"at": time.time(), "v": TERRITORY_CHECK, "plan": stamp, "problems": found}, ensure_ascii=False), "utf-8")
    return found


def ready(task_id: str, english: bool = False) -> list[str]:
    """Everything that keeps a video from being posted on any platform: the voice and review checks (Chinese) or the
    look (English), and the agreed spec."""
    root = Path(utils.storage_dir("motion")) / task_id
    if (root / "style.txt").is_file() and (root / "style.txt").read_text("utf-8").strip() == "history":
        return []  # the history series is checked in its own repo (break and shot gates) and approved by the owner
    if not _looked_at(root):
        return ["画面检查没做成或没过"]
    if english:
        from app.services import tiktok

        found = tiktok.problems(task_id)
        try:  # what the review held the Chinese twin back for holds the English one too (audit 2026-12-05)
            twin = Path(utils.storage_dir("motion")) / (root / "english_of.txt").read_text("utf-8").strip()
            # a twin that was replaced (an off-topic version swapped out) or deleted by the owner takes its English copy
            # with it: two such were still queued for TikTok and YouTube (2026-12-05)
            if not (twin / "plan.json").is_file():
                found.append("中文原版已经被替换或删除")
            elif json.loads((twin / "douyin.json").read_text("utf-8") if (twin / "douyin.json").is_file() else "{}").get("deleted"):
                found.append("中文原版在抖音上被删了")
            found += [f"中文版审查拦下：{b}" for b in json.loads((twin / "gpt_review.json").read_text("utf-8")).get("blockers") or []]
        except (OSError, ValueError):
            pass
    else:
        found = voice_problems(task_id) + territory_problems(task_id)
    return found + spec_problems(task_id)


def ready_count(tasks: list[str] | None = None, english: bool = False) -> int:
    """Queued videos that would pass the gate now: held ones are no stock (they were counted, so no replacement was
    made and a posting time could pass empty, audit 2026-12-05)."""
    return sum(1 for t in (queued() if tasks is None else tasks) if not ready(t, english))


def first_ready(service: str, tasks: list[str], english: bool, notify=None) -> str | None:
    """The first queued video that passes ``ready``; the others stay queued and are reported once each (a held video
    left the posting time empty without a word, audit 2026-12-04)."""
    base = Path(utils.storage_dir("motion"))
    for task_id in tasks:
        found = ready(task_id, english)
        if not found:
            return task_id
        logger.warning(f"{service}: {task_id} held: {found}")
        flag = base / task_id / f"held-{service}.json"
        if not flag.is_file():
            if not notify:
                flag.write_text(json.dumps({"at": time.time(), "problems": found}, ensure_ascii=False), "utf-8")
            else:
                title = ""
                try:
                    title = json.loads((base / task_id / "plan.json").read_text("utf-8")).get("title") or ""
                except (OSError, ValueError):
                    pass
                if notify(f"{title}\n" + "\n".join(f"· {x}" for x in found[:5]) + f"\n这条先不在{service}发，发队列里的下一条。告诉 Claude 修。",
                          title=f"{service}有一条被拦下", tags=["warning"]):  # marked once it went out (audit 2026-12-05)
                    flag.write_text(json.dumps({"at": time.time(), "problems": found}, ensure_ascii=False), "utf-8")
    return None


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
    task_id = first_ready("抖音", tasks, english=False, notify=notify)
    if task_id is None:
        logger.warning("douyin queue: no video passes the checks; nothing posted")
        if notify:
            notify("抖音队列里没有一条能发的视频（都被检查拦下了），这一班空了。告诉 Claude。", title="抖音这一班没发", tags=["warning"])
        return None
    if not post(task_id, cfg, notify):
        # failed before 发布 (cover upload, music, page change): this posting time is not left empty, the next video that
        # passes the checks goes instead, once; the failed one stays first for the next time (audit 2026-12-05)
        try:
            state = json.loads((base / task_id / "douyin" / "result.json").read_text("utf-8")).get("state")
        except (OSError, ValueError):
            state = None
        others = [t for t in tasks if t != task_id]
        if state != "error" or not others:
            return None
        other = first_ready("抖音", others, english=False, notify=notify)
        if other is None or not post(other, cfg, notify):
            return None
        task_id = other
    _save([t for t in queued() if t != task_id])
    try:  # the check and its comment 40 minutes after every post, not only after the timer's posting times (a post
        # made by hand went without its comment for hours, 2026-12-04)
        done = subprocess.run(["sudo", "-n", "systemd-run", "--on-active=40m", f"--unit=mpt-douyin-check-after-{int(time.time())}",
                               "systemctl", "start", "mpt-douyin-check.service"], capture_output=True, text=True, timeout=30)
        if done.returncode:  # it failed silently before (audit 2026-12-05)
            logger.warning(f"douyin: check after the post not scheduled: {done.stderr.strip()[:200]}")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"douyin: check after the post not scheduled: {exc}")
    left = len(queued())
    if notify and left:
        logger.info(f"douyin queue: {left} left")
    return task_id


# After a post (2026-11-10):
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
    # our own declaration ("作者声明：内容由AI生成", set when posting) is no problem: it was reported for every post
    # (audit 2026-12-05); any other notice the platform adds is
    if row["notice"] and not re.search(r"作者声明.{0,4}内容由\s*AI\s*生成", str(row["notice"])):
        out.append(f"平台在作品上加了提示：“{row['notice']}”")
    return out


COMMENT_PROMPT = """下面是一条抖音科普短视频的标题和口播稿。视频发出去以后，账号要在评论区自己发一条评论，引导观众留言。
请写这条评论：一句问观众的话，不超过 25 个字，像真人博主随口问的，和这期内容直接相关；
最好让人想站队或想讲自己的经历（例如“你是倒苦水的那个，还是听的那个？”“你家猫被吼过以后改了吗？”），
可以有一点争议，但不能引战、不能问隐私或敏感的事，不出现稿子里没有的数字，不要表情符号，不要“评论区说说”这种套话。

标题：{title}
口播稿：
{script}

只返回 JSON：{{"comment": "……"}}"""


def comment_question(task_id: str) -> str:
    """The question the account asks under its own video (Claude first, like every other LLM request)."""
    from app.services import storyboard_workflow as workflow

    plan = json.loads((Path(utils.storage_dir("motion")) / task_id / "plan.json").read_text("utf-8"))
    answer = workflow._request_json(COMMENT_PROMPT.format(title=plan.get("title", ""), script=plan.get("full_voiceover", "")),
                                    task_id=task_id, stage="comment")
    text = str((answer or {}).get("comment") or "").strip()
    return text if 4 <= len(text) <= 30 else ""


def _comment(mark: Path, meta: dict, notify) -> None:
    """Once per post, when its id is known: the account's question in its comments (2026-11-22)."""
    row = meta.get("state") or {}
    if meta.get("comment") or not row.get("id") or row.get("prohibited") or row.get("deleted") or row.get("private"):
        return
    text = comment_question(mark.parent.name)
    if not text:
        return
    out = mark.parent / "douyin"
    code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "comment", str(PROFILE), str(row["id"]), str(out), "--text", text],
                          timeout=300).returncode
    try:
        result = json.loads((out / "comment.json").read_text("utf-8"))
    except (OSError, ValueError):
        result = {"state": "error"}
    if code == 0:
        meta["comment"] = {"text": text, "pinned": bool(result.get("pinned")), "at": time.time()}
        mark.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        logger.info(f"douyin comment posted under {row['id']}: {text} (pinned: {result.get('pinned')})")
    else:
        logger.warning(f"douyin comment not posted under {row['id']}: {result.get('note')}")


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
            flag = Path(utils.storage_dir("douyin", create=True)) / "check_logged_out.flag"
            if not flag.is_file() or time.time() - flag.stat().st_mtime > 12 * 3600:  # once per 12 h (audit 2026-12-05)
                if say("抖音登录过期了，没法检查审核状态，排队的视频也发不出去。发“抖音登录”重新扫码。", title="抖音需要重新登录", tags=["warning"]):
                    flag.write_text(str(time.time()), "utf-8")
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
        if any("删除" in p or "找不到这条" in p for p in problems) or meta.get("deleted"):
            ledger_add(mark.parent.name, title, float(meta.get("at") or 0), deleted=True)
        if new:
            reported += len(new)
            say(f"{title}\n" + "\n".join(f"· {p}" for p in new) + "\n要改内容或重发，告诉 Claude。", title="抖音这条有问题", tags=["warning"])
        logger.info(f"douyin check: {title[:16]} -> {problems or 'ok'}")
        # every post carries Douyin's own notice ("作者声明：内容由AI生成"), which counts as a problem above, so the
        # question went out never (2026-11-25); _comment itself skips a post that is banned, deleted or private
        if cfg.get("douyin_comment_question", True):
            try:
                _comment(mark, meta, say)
            except Exception as exc:  # noqa: BLE001 (a comment must not stop the check)
                logger.warning(f"douyin comment skipped: {type(exc).__name__}: {exc}")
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
            posted = post_next(settings, auto_video._notify)
            print(posted or "nothing posted")
            # a slow network makes the upload fail and the posting time stay empty (2026-12-12/13 evening): try again
            # 25 minutes later, at most 3 times in a row
            mark = Path(utils.storage_dir("douyin")) / "retry.json"
            if posted or not queued():
                mark.unlink(missing_ok=True)
            else:
                try:
                    seen = json.loads(mark.read_text("utf-8"))
                except (OSError, ValueError):
                    seen = {}
                count = seen.get("count", 0) + 1 if time.time() - seen.get("at", 0) < 3 * 3600 else 1
                mark.write_text(json.dumps({"at": time.time(), "count": count}), "utf-8")
                if count <= 3:
                    subprocess.run(["sudo", "-n", "systemd-run", "--on-active=25m", f"--unit=mpt-douyin-retry-{int(time.time())}",
                                    "systemctl", "start", "mpt-douyin-post.service"], capture_output=True, text=True, timeout=30)
                    print(f"retry {count}/3 in 25 minutes")
