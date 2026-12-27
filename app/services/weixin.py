"""The Chinese journal videos on WeChat Channels (视频号) too (2026-11-30).
A video that passed Douyin's checks is queued here as well; mpt-weixin-post.timer posts one per run through
视频号助手 (scripts/weixin_browser.py). Only the user can log in ("视频号登录" by ntfy sends the QR code to scan).

    python -m app.services.weixin --post-next | --add <task id> ... | --list | --login
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from loguru import logger

from app.utils import utils

ROOT = Path(utils.root_dir())
SCRIPT = ROOT / "scripts" / "weixin_browser.py"
BROWSER_PYTHON = Path.home() / "tools" / "browser-venv" / "bin" / "python"
PROFILE = Path.home() / ".config" / "mpt-weixin" / "profile"
# sex is not passed by WeChat's review (2026-10-30); the journal pipeline already keeps such topics out


def _queue_path() -> Path:
    return Path(utils.storage_dir("weixin", create=True)) / "queue.json"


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
    if task_id in tasks or (Path(utils.storage_dir("motion")) / task_id / "weixin.json").is_file():
        return False
    _save(tasks + [task_id])
    return True


def text(task_id: str, cfg: dict) -> str:
    """The post's words: the title, the description, the paper, then the topics as #话题 (视频号 has no separate title)."""
    from app.services import motion_video as mv

    root = mv.task_root(task_id)
    plan = mv._read(root / "plan.json")
    title = str(plan.get("title") or "").strip()
    description = str(plan.get("description") or "").strip()
    tags = " ".join("#" + str(t).replace(" ", "").lstrip("#") for t in (plan.get("hashtags") or [])[:5])
    return f"{title}\n{description}{mv.bgm_credit(root, cfg) if not (mv._bgm_choice(root) or {}).get('douyin_only') else ''}\n{tags}".strip()


def post(task_id: str, cfg: dict) -> bool:
    root = Path(utils.storage_dir("motion")) / task_id
    video = root / "output" / "final_video.mp4"
    if not video.is_file():
        logger.warning(f"weixin: {task_id} has no video")
        return False
    out = root / "weixin"
    from app.services import motion_video as mv

    title = str(mv._read(root / "plan.json").get("title") or "").strip()
    command = [str(BROWSER_PYTHON), str(SCRIPT), "publish", str(PROFILE), str(video), str(out), "--text", text(task_id, cfg),
               "--short-title", title]
    (out / "result.json").unlink(missing_ok=True)  # never an earlier run's answer
    try:
        code = subprocess.run(command, timeout=2400).returncode
    except subprocess.TimeoutExpired:  # may be out: "unknown" below counts it as posted, unconfirmed (audit 2026-12-05)
        code = 4
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(json.dumps({"state": "unknown", "note": "发布超时"}, ensure_ascii=False), "utf-8")
    try:
        state = json.loads((out / "result.json").read_text("utf-8"))
    except (OSError, ValueError):
        state = {}
    if code == 0:
        (root / "weixin.json").write_text(json.dumps({"at": time.time(), "state": state}, ensure_ascii=False), "utf-8")
        logger.info(f"weixin: posted {task_id}")
        return True
    if state.get("state") == "unknown":  # 发表 was clicked: it may well be out; posting again would double it (audit 2026-12-04)
        (root / "weixin.json").write_text(json.dumps({"at": time.time(), "state": state, "unconfirmed": True}, ensure_ascii=False), "utf-8")
        logger.warning(f"weixin: {task_id} clicked 发表 but no confirmation; counted as posted, not tried again")
        return True
    logger.warning(f"weixin: {task_id} not posted (exit {code}): {state.get('note')}")
    return False


def post_next(cfg: dict, notify=None) -> str | None:
    base = Path(utils.storage_dir("motion"))
    tasks = queued()
    while tasks and not (base / tasks[0] / "output" / "final_video.mp4").is_file():
        tasks = tasks[1:]
        _save(tasks)
    if not tasks:
        logger.info("weixin queue is empty")
        return None
    from app.services import douyin

    # a title already on 视频号 (a remake has a new task id) is not posted twice (audit 2026-12-05)
    posted_titles = set()
    for mark in base.glob("*/weixin.json"):
        try:
            posted_titles.add(str(json.loads((mark.parent / "plan.json").read_text("utf-8")).get("title") or ""))
        except (OSError, ValueError):
            pass
    again = [t for t in tasks if str(json.loads((base / t / "plan.json").read_text("utf-8")).get("title") or "") in posted_titles]
    if again:
        logger.warning(f"weixin queue: already on 视频号 under the same title, dropped: {again}")
        _save([t for t in queued() if t not in again])
        tasks = [t for t in tasks if t not in again]
    task_id = douyin.first_ready("视频号", tasks, english=False, notify=notify)  # the same checks as Douyin (audit 2026-12-04)
    if task_id is None:
        return None
    if not post(task_id, cfg):
        try:
            state = json.loads((base / task_id / "weixin" / "result.json").read_text("utf-8"))
        except (OSError, ValueError):
            state = {}
        if notify:
            if state.get("state") == "login":
                pass  # said by the watchdog every 12 hours, not at every posting time (7 a day, audit 2026-12-05)
            else:
                notify(f"视频号这次没发成（任务 {task_id[:8]}：{str(state.get('note') or '')[:80]}），下一班再试。",
                       title="视频号没发成", tags=["warning"])
        return None
    _save([t for t in queued() if t != task_id])
    try:
        if json.loads((base / task_id / "weixin.json").read_text("utf-8")).get("unconfirmed") and notify:
            notify(f"视频号点了发表但没看到成功提示（任务 {task_id[:8]}），为了不重复发，不再重试。请在视频号里看一眼有没有发出去。",
                   title="视频号这条没确认", tags=["warning"])
    except (OSError, ValueError):
        pass
    return task_id


def login(notify=None, minutes: float = 10) -> bool:
    """The QR code to the user by ntfy (renewed codes too) until they scanned it; True when logged in."""
    import hashlib

    from app.services import ntfy

    out = Path(utils.storage_dir("weixin", create=True)) / "login"
    out.mkdir(exist_ok=True)
    for old in out.glob("*"):
        old.unlink()
    process = subprocess.Popen([str(BROWSER_PYTHON), str(SCRIPT), "login", str(PROFILE), str(out), "--minutes", str(minutes)])
    sent = ""
    from app.config import config as _config

    server, topic = _config.auto_video.get("ntfy_server", "https://ntfy.sh"), _config.auto_video.get("ntfy_topic", "")
    while process.poll() is None:
        qr = out / "qr.png"
        if qr.is_file():
            digest = hashlib.md5(qr.read_bytes()).hexdigest()
            if digest != sent:
                ntfy.publish(server, topic, "用手机微信扫这个码登录视频号助手（在另一块屏幕上打开这张图再扫）。过期了会推新的。",
                             title="视频号登录二维码", tags=["iphone"], attachment=qr)
                sent = digest
        time.sleep(2)
    ok = process.returncode == 0
    if notify:
        notify("视频号登录成功，以后中文版会同时发视频号。" if ok else "视频号没登录上（二维码过期了）。发“视频号登录”再试。",
               title="视频号登录" + ("成功" if ok else "没成功"), tags=["white_check_mark" if ok else "warning"])
    return ok


def keepalive(notify=None) -> bool | None:
    """mpt-weixin-keepalive.timer: the login kept fresh; when it has lapsed, the user is told once (until it works again).
    None: not looked at (the profile is busy posting, or the browser would not start), which says nothing about the login
    (audit 2026-12-05: the watchdog and this timer both opened the profile at :40 and the loser read as logged out)."""
    try:
        code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "keepalive", str(PROFILE)], timeout=300).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
    if code == 75:
        return None
    if code == 1:  # the web login lapses after 24 h: a fresh one from the PC WeChat on :101, no QR (2026-12-10)
        try:
            code = subprocess.run([sys.executable, str(ROOT / "scripts" / "weixin_pc_refresh.py")], timeout=300).returncode
            logger.info(f"weixin: login renewed from the PC WeChat: {code == 0}")
        except (OSError, subprocess.TimeoutExpired):
            pass
    flag = Path(utils.storage_dir("weixin", create=True)) / "logged_out.flag"
    if code == 0:
        flag.unlink(missing_ok=True)
        return True
    if notify and not flag.is_file():
        notify("视频号登录过期了，电脑微信也没能自动续上（可能电脑微信掉线了）。发“视频号登录”，我把二维码推给你扫。", title="视频号需要重新登录", tags=["warning"])
        flag.write_text(str(time.time()), "utf-8")
    return False


if __name__ == "__main__":
    from app.services import auto_video, motion_video

    parser = argparse.ArgumentParser(description="WeChat Channels posting queue")
    parser.add_argument("--post-next", action="store_true")
    parser.add_argument("--add", nargs="*", default=[])
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--login", action="store_true")
    parser.add_argument("--keepalive", action="store_true")
    args = parser.parse_args()
    for task in args.add:
        print(task, "queued" if enqueue(task) else "already queued or posted")
    if args.list:
        print("\n".join(queued()) or "(empty)")
    if args.login:
        print(login(auto_video._notify))
    if args.keepalive:
        print(keepalive(auto_video._notify))
    if args.post_next:
        print(post_next(motion_video.settings(), auto_video._notify) or "nothing posted")
