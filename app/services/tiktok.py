"""TikTok account for posting the English journal videos (2026-11-11).

Like app/services/douyin.py: a headless browser that stays logged in as the user. "TikTok登录" typed into the
ntfy topic starts scripts/tiktok_browser.py; the QR code comes back as an ntfy picture (again each time
TikTok renews it) and the user scans it with the TikTok app. The login is kept in
~/.config/mpt-tiktok/profile (mode 700). A puzzle or other human check is reported, never bypassed.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from loguru import logger

from app.utils import utils

LOGIN_WORDS = {"tiktok登录", "登录tiktok", "tiktok扫码", "tiktok 登录", "登录 tiktok"}
PROFILE = Path.home() / ".config" / "mpt-tiktok" / "profile"
BROWSER_PYTHON = Path.home() / "tools" / "browser-venv" / "bin" / "python"
SCRIPT = Path(utils.root_dir()) / "scripts" / "tiktok_browser.py"
MINUTES = 10
MAX_CODES = 6

_running = threading.Lock()


def logged_in() -> bool | None:
    """True / False, or None when it could not be looked at (profile busy, browser would not start, too slow): that is
    no news about the login and is not reported as a lapse (audit 2026-12-05)."""
    try:
        code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "check", str(PROFILE)], timeout=120).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None if code == 75 else code == 0


def _login(notify, mirror: Path | None = None) -> int:
    """Run the QR login; every new code goes out by ntfy (and to ``mirror``, a file behind a share link)."""
    out = Path(utils.storage_dir("tiktok", create=True)) / "login"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*"):
        old.unlink()
    process = subprocess.Popen([str(BROWSER_PYTHON), str(SCRIPT), "login", str(PROFILE), str(out), "--minutes", str(MINUTES)])
    sent, seen = 0, 0.0
    try:
        while process.poll() is None:
            code = out / "qr.png"
            if code.is_file() and code.stat().st_mtime > seen:
                seen = code.stat().st_mtime
                if mirror is not None:
                    mirror.write_bytes(code.read_bytes())
                if sent < MAX_CODES:
                    sent += 1
                    notify("用 TikTok App 扫这个码登录（我 → 右上角菜单 → 扫一扫；在这台手机上就先保存图片，再从相册选），然后点确认。"
                           "码过期了我会发新的。" if sent == 1 else "二维码换新了，用这张。",
                           title="TikTok 登录" if sent == 1 else f"TikTok 登录（第 {sent} 张）", tags=["key"], attachment=code)
            time.sleep(2)
    finally:
        if process.poll() is None:
            process.kill()
        if mirror is not None and mirror.is_file():
            mirror.unlink()
    state = {}
    try:
        state = json.loads((out / "status.json").read_text("utf-8"))
    except (OSError, ValueError):
        pass
    if process.returncode == 0:
        notify("TikTok 登录好了，登录状态保存在小主机上。", title="TikTok 已登录", tags=["white_check_mark"])
    elif process.returncode == 3:
        notify("TikTok 弹出了人机验证（拼图之类），我不会去绕过它。过一会儿再发“TikTok登录”试试。", title="TikTok 登录没成功", tags=["warning"])
    else:
        notify(f"{MINUTES} 分钟内没有扫码（{state.get('state') or '浏览器出错'}）。准备好了再发“TikTok登录”。", title="TikTok 登录没成功", tags=["warning"])
    logger.info(f"tiktok login finished: exit {process.returncode}, {sent} codes sent")
    return process.returncode


def handle_message(text: str, notify) -> bool:
    """"TikTok登录": start the QR login in the background; False when the text is something else."""
    if text.strip().lower() not in LOGIN_WORDS:
        return False
    if not _running.acquire(blocking=False):
        notify("已经在等你扫码了，看上一条消息里的二维码。", title="TikTok 登录", tags=["key"])
        return True

    def work() -> None:
        try:
            _login(notify)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"tiktok login failed: {exc}")
            notify(f"TikTok 登录出错：{str(exc)[:200]}", title="TikTok 登录没成功", tags=["warning"])
        finally:
            _running.release()

    threading.Thread(target=work, daemon=True, name="tiktok-login").start()
    return True


# Posting (the English version of each journal video) and the queue, as for Douyin: finished English videos wait
# in storage/tiktok/queue.json in the order they were made, mpt-tiktok-post.timer posts the oldest one at each
# of its daily times, mpt-tiktok-check.timer looks the posts up afterwards and reports a problem once.
CHECK_DAYS = 2


def _queue_path() -> Path:
    return Path(utils.storage_dir("tiktok", create=True)) / "queue.json"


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
    tasks = queued()
    if task_id in tasks or (Path(utils.storage_dir("motion")) / task_id / "tiktok.json").is_file():
        return False
    _save(tasks + [task_id])
    return True


def problems(task_id: str) -> list[str]:
    """What the look at the finished English video found wrong (visual_review.json, motion_video.final_look)."""
    try:
        seen = json.loads((Path(utils.storage_dir("motion")) / task_id / "visual_review.json").read_text("utf-8"))
    except (OSError, ValueError):
        return []  # made before the English videos were looked at
    return [f"画面：{p}" for p in seen.get("problems") or ["成片画面有问题"]] if not seen.get("ok", True) else []


def enqueue_checked(task_id: str, notify=None) -> bool:
    """Queue a finished English video for TikTok unless the look at it found a problem (2026-11-20: the English
    versions are checked like the Chinese ones); then the user is told and it waits for a fix
    ("python -m app.services.tiktok --add <id>" queues it by hand)."""
    found = problems(task_id)
    if not found:
        try:  # the same English video goes to the user's YouTube channel as a Short (2026-11-30)
            from app.config import config as _config

            if _config.auto_video.get("youtube_auto_post", True):
                from app.services import youtube

                youtube.enqueue(task_id)
        except Exception as exc:  # noqa: BLE001 (TikTok goes on regardless)
            logger.warning(f"youtube: {task_id} not queued: {exc}")
        return enqueue(task_id)
    logger.warning(f"tiktok: {task_id} held back: {found}")
    if notify:
        notify("英文版画面检查发现问题，没有排进 TikTok 发布队列：\n" + "\n".join(f"· {p}" for p in found[:6])
               + f"\n告诉 Claude 修这期（英文任务 {task_id[:8]}），修好再发。", title="这期先不发 TikTok", tags=["warning"])
    return False


def _cover(root: Path, plan: dict) -> Path | None:
    """The Douyin cover in English: the paper's first page on top, the journal badge and the title under it."""
    from app.services import douyin

    meta = {}
    for folder in (root, root.parent / (root / "english_of.txt").read_text("utf-8").strip() if (root / "english_of.txt").is_file() else root):
        try:
            meta = json.loads((folder / "journal.json").read_text("utf-8"))
            break
        except (OSError, ValueError):
            continue
    day = str(meta.get("date") or "")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    when = f"{months[int(day[5:7]) - 1]} {day[:4]}" if len(day) >= 7 and day[5:7].isdigit() and 1 <= int(day[5:7]) <= 12 else ""
    badge = (str(meta.get("journal") or "").strip(), when) if meta.get("journal") else None
    return douyin.make_cover(root, plan, filename="cover-tiktok.jpg", badge=badge, english=True)


def post(task_id: str, cfg: dict, notify=None, *, visibility: str | None = None, dry_run: bool = False) -> bool:
    """Post a finished English journal video on TikTok: title + description as the caption, the hashtags, the
    AI-generated label (config tiktok_ai_label), the cover. Never raises; the same task is posted once
    (tiktok.json in the task folder)."""
    root = Path(utils.storage_dir("motion")) / task_id
    mark, video = root / "tiktok.json", root / "output" / "final_video.mp4"
    say = notify or (lambda *a, **k: None)
    try:
        if mark.is_file() and not dry_run:
            return True
        plan = json.loads((root / "plan.json").read_text("utf-8"))
        title = str(plan.get("title") or "").strip()
        if not title or not video.is_file():
            raise RuntimeError("没有标题或成片")
        text = f"{title} {str(plan.get('description') or '').strip()}".strip()[:1500]
        tags = [str(t).lstrip("#").strip().replace(" ", "") for t in plan.get("hashtags") or [] if str(t).strip()][:6]
        visibility = visibility or str(cfg.get("tiktok_visibility", "public"))
        out = root / "tiktok"
        if not dry_run:  # never twice: the same title already up this week counts as posted (Douyin posted one twice, 2026-11-23)
            listing = Path(utils.storage_dir("tiktok", create=True)) / "works-before-post.json"
            try:
                code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "works", str(PROFILE), str(listing)], timeout=300).returncode
                rows = json.loads(listing.read_text("utf-8")) if code == 0 else []
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"tiktok: list of posts not read before posting: {exc}")
                rows = []
            attempt = out / "attempt.json"
            if not rows and attempt.is_file():
                # tried before and the list cannot tell whether it went out: never posted blind, and said (audit 2026-12-05)
                logger.warning(f"tiktok: {task_id} was tried before and the list of posts is unreadable; not posted again")
                if notify:
                    notify(f"TikTok：任务 {task_id[:8]} 之前试发过，现在读不到作品列表，不知道发没发出去，为了不重复先不发。"
                           "请在 TikTok 上看一眼；告诉 Claude 结果。", title="TikTok 这条先不发", tags=["warning"])
                return False
            out.mkdir(parents=True, exist_ok=True)
            attempt.write_text(json.dumps({"at": time.time()}), "utf-8")
            same = [r for r in rows if title[:48] and title[:48] in str(r.get("text") or "") and time.time() - float(r.get("created") or 0) < 7 * 86400]
            if same:
                mark.write_text(json.dumps({"at": float(same[0].get("created") or time.time()), "visibility": visibility, "title": title,
                                            "state": same[0], "found_before_posting": True}, ensure_ascii=False), "utf-8")
                logger.warning(f"tiktok: {task_id} is already on the account ({same[0].get('id')}), not posted again")
                return True
        command = [str(BROWSER_PYTHON), str(SCRIPT), "publish", str(PROFILE), str(video), str(out), "--text", text,
                   "--tags", ",".join(tags), "--visibility", visibility]
        cover = None
        try:
            cover = _cover(root, plan)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"tiktok cover not made, the video's first frame is used: {exc}")
        cover = cover or root / "output" / "cover.jpg"
        if cover.is_file():
            command += ["--cover", str(cover)]
        if cfg.get("tiktok_ai_label", True):
            command += ["--ai-label"]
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
                say(f"{title}\n已发到 TikTok（{where}）。" + (f"\n{state.get('note')}" if state.get("note") else ""), title="TikTok 已发布", tags=["white_check_mark"])
            return True
        why = {1: "TikTok 登录过期了，发“TikTok登录”重新扫码", 3: "TikTok 弹出了人机验证，我没有去绕过；这条需要你手动发"}.get(
            code, f"页面没按预期走（{state.get('note') or '原因不明'}）")
        say(f"{title}\n没发到 TikTok：{why}。", title="TikTok 没发成", tags=["warning"])
        return False
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"tiktok post failed: {exc}")
        say(f"没发到 TikTok：{str(exc)[:200]}", title="TikTok 没发成", tags=["warning"])
        return False


def douyin_plays(base: Path) -> dict[str, int]:
    """Chinese task id -> its Douyin plays, for the task posted and every task it was remade from (redo_of.txt)."""
    plays: dict[str, int] = {}
    for mark in base.glob("*/douyin.json"):
        try:
            meta = json.loads(mark.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        n = int(((meta.get("state") or {}).get("plays")) or 0)
        at = mark.parent
        for _ in range(8):
            plays[at.name] = max(plays.get(at.name, 0), n)
            if not (at / "redo_of.txt").is_file():
                break
            at = base / (at / "redo_of.txt").read_text("utf-8").strip()
    return plays


def best_first(tasks: list[str], base: Path) -> list[str]:
    """The queue with the video whose Chinese twin drew the most plays on Douyin first (2026-12-03, TikTok down
    to one post a day: only the best); without numbers the order stays."""
    plays = douyin_plays(base)

    def score(task: str) -> int:
        try:
            return plays.get((base / task / "english_of.txt").read_text("utf-8").strip(), 0)
        except OSError:
            return 0
    def failed_lately(task: str) -> bool:  # the one that failed last time goes last: it held the queue for days (audit 2026-12-05)
        try:
            state = json.loads((base / task / "tiktok" / "result.json").read_text("utf-8"))
            return state.get("state") in ("error", "blocked") and time.time() - float(state.get("at") or 0) < 86400
        except (OSError, ValueError):
            return False
    return sorted(tasks, key=lambda t: (failed_lately(t), -score(t)))  # stable: equal keys keep their order


def post_next(cfg: dict, notify=None) -> str | None:
    base = Path(utils.storage_dir("motion"))
    tasks = queued()
    while tasks and not (base / tasks[0] / "output" / "final_video.mp4").is_file():
        logger.warning(f"tiktok queue: {tasks[0]} has no video any more, dropped")
        tasks = tasks[1:]
        _save(tasks)
    if not tasks:
        logger.info("tiktok queue is empty")
        return None
    from app.services import douyin

    task_id = douyin.first_ready("TikTok", best_first([t for t in tasks if (base / t / "output" / "final_video.mp4").is_file()], base),
                                 english=True, notify=notify)  # checked before posting (audit 2026-12-04)
    if task_id is None:
        return None
    if not post(task_id, cfg, notify):
        return None
    _save([t for t in queued() if t != task_id])
    logger.info(f"tiktok queue: {len(queued())} left")
    return task_id


def check_posts(cfg: dict, notify=None) -> int:
    """Look up the posts of the last CHECK_DAYS days; the number of new problems reported by ntfy."""
    base, now = Path(utils.storage_dir("motion")), time.time()
    recent = []
    for mark in base.glob("*/tiktok.json"):
        try:
            meta = json.loads(mark.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if 20 * 60 < now - float(meta.get("at") or 0) < CHECK_DAYS * 86400:
            recent.append((mark, meta))
    if not recent:
        logger.info("tiktok check: no recent posts")
        return 0
    out = Path(utils.storage_dir("tiktok", create=True)) / "works.json"
    code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "works", str(PROFILE), str(out)], timeout=300).returncode
    say = notify or (lambda *a, **k: None)
    if code != 0:
        if code == 1:
            say("TikTok 登录过期了，没法检查审核状态，排队的视频也发不出去。发“TikTok登录”重新扫码。", title="TikTok 需要重新登录", tags=["warning"])
        logger.warning(f"tiktok check: the list of posts was not read (exit {code})")
        if code != 1:  # say so once a day: a check that cannot look is no check (it failed unnoticed, 2026-11-20)
            flag = Path(utils.storage_dir("tiktok", create=True)) / "check_failed.txt"
            today = time.strftime("%Y-%m-%d")
            if not (flag.is_file() and flag.read_text("utf-8").strip() == today):
                flag.write_text(today, "utf-8")
                say(f"TikTok 发后检查读不到作品列表（退出码 {code}），今天发的英文版有没有被限流、下架，现在看不到。告诉 Claude 修。",
                    title="TikTok 检查失灵", tags=["warning"])
        return 0
    rows = json.loads(out.read_text("utf-8"))
    reported = 0
    for mark, meta in recent:
        title = str(meta.get("title") or "")
        same = [r for r in rows if title[:24] and title[:24] in r["text"] and r["created"] >= float(meta["at"]) - 1800]
        row = min(same, key=lambda r: abs(r["created"] - float(meta["at"]))) if same else None
        problems = []
        if row is None:
            problems.append("作品列表里找不到这条（可能没发出去，或者被删除了）")
        else:
            if row["private"] and meta.get("visibility") == "public":
                problems.append("被改成了仅自己可见（多半是审核没通过，或者被限制）")
            if row["label"] and row["label"] != "Content under review":
                problems.append(f"TikTok 标了“{row['label']}”")
            if (row["reviewing"] or row["label"] == "Content under review") and now - float(meta["at"]) > 6 * 3600:
                problems.append("发了 6 小时还在审核中")
        new = [p for p in problems if p not in (meta.get("reported") or [])]
        meta.update(checked_at=now, state=row, reported=[*(meta.get("reported") or []), *new])
        mark.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        if new:
            reported += len(new)
            say(f"{title}\n" + "\n".join(f"· {p}" for p in new) + "\n要改内容或重发，告诉 Claude。", title="TikTok 这条有问题", tags=["warning"])
        logger.info(f"tiktok check: {title[:24]} -> {problems or 'ok'}")
    return reported


if __name__ == "__main__":
    import argparse

    from app.services import auto_video

    parser = argparse.ArgumentParser(description="TikTok posting queue")
    parser.add_argument("--post-next", action="store_true", help="post the oldest queued video (mpt-tiktok-post.timer)")
    parser.add_argument("--add", nargs="*", default=[], help="task ids to put in the queue")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--check", action="store_true", help="look the recent posts up (mpt-tiktok-check.timer)")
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
        if not settings.get("tiktok_auto_post", False):
            print("tiktok_auto_post is off")
        else:
            print(post_next(settings, auto_video._notify) or "nothing posted")
