"""The English journal videos as YouTube Shorts on the user's channel (2026-11-30).
Posted through YouTube Studio in the agent browser, where the user is signed in
(scripts/youtube_browser.py); a queue like TikTok's, one post per run of mpt-youtube-post.timer.

    python -m app.services.youtube --post-next | --add <task id> ... | --list
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

from loguru import logger

from app.utils import utils

ROOT = Path(utils.root_dir())
SCRIPT = ROOT / "scripts" / "youtube_browser.py"
BROWSER_PYTHON = Path.home() / "tools" / "browser-venv" / "bin" / "python"


def _queue_path() -> Path:
    return Path(utils.storage_dir("youtube", create=True)) / "queue.json"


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
    """Queue an English video (once; a video already on YouTube is not queued again)."""
    tasks = queued()
    if task_id in tasks or (Path(utils.storage_dir("motion")) / task_id / "youtube.json").is_file():
        return False
    _save(tasks + [task_id])
    return True


def texts(task_id: str, cfg: dict) -> tuple[str, str]:
    """(title, description) of the Short: the claim; the summary, the paper's link, the music's credit, a few hashtags."""
    from app.services import motion_video as mv

    root = mv.task_root(task_id)
    plan = mv._read(root / "plan.json")
    paper = mv._journal(root) or {}
    tags = " ".join("#" + str(t).replace(" ", "").lstrip("#") for t in (plan.get("hashtags") or [])[:4])
    link = paper.get("doi_url") or ""
    description = f"{str(plan.get('description') or '').strip()}\n\n" + (f"Paper: {link}" if link else "") \
        + mv.bgm_credit(root, cfg) + f"\n\n#Shorts {tags}".rstrip()
    return str(plan.get("title") or "").strip()[:100], description.strip()


def post(task_id: str, cfg: dict) -> bool:
    root = Path(utils.storage_dir("motion")) / task_id
    video = root / "output" / "final_video.mp4"
    if not video.is_file():
        logger.warning(f"youtube: {task_id} has no video")
        return False
    title, description = texts(task_id, cfg)
    out = root / "youtube"
    (out / "result.json").unlink(missing_ok=True)  # never an earlier run's answer
    try:
        code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "upload", str(video), str(out), "--title", title,
                               "--description", description, "--visibility", str(cfg.get("youtube_visibility", "public"))],
                              timeout=2400).returncode
    except subprocess.TimeoutExpired:  # the upload may be out: counted as posted, unconfirmed (audit 2026-12-05)
        code = 0
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(json.dumps({"state": "unknown", "note": "上传超时"}, ensure_ascii=False), "utf-8")
    try:
        state = json.loads((out / "result.json").read_text("utf-8"))
    except (OSError, ValueError):
        state = {}
    if code == 0:
        (root / "youtube.json").write_text(json.dumps({"at": time.time(), "title": title, "link": state.get("link", ""),
                                                       **({"unconfirmed": True} if state.get("state") == "unknown" else {})},
                                                      ensure_ascii=False), "utf-8")
        logger.info(f"youtube: posted {task_id}: {title} {state.get('link', '')}")
        return True
    logger.warning(f"youtube: {task_id} not posted (exit {code}): {state.get('note')}")
    return False


def set_thumbnail(task_id: str) -> bool:
    """The posted Short's cover set to its title card (youtube_browser.py thumbnail); kept in youtube.json."""
    import re

    root = Path(utils.storage_dir("motion")) / task_id
    try:
        record = json.loads((root / "youtube.json").read_text("utf-8"))
    except (OSError, ValueError):
        return False
    match = re.search(r"(?:shorts/|youtu\.be/|v=)([\w-]{11})", str(record.get("link") or ""))
    if not match and not record.get("thumb"):
        logger.warning(f"youtube: {task_id} has no link (posted unconfirmed?); its cover cannot be set")
    if record.get("thumb") or not match or int(record.get("thumb_tries", 0)) >= 4:
        return bool(record.get("thumb"))
    code = subprocess.run([str(BROWSER_PYTHON), str(SCRIPT), "thumbnail", match.group(1), str(record.get("title") or ""),
                           str(root / "youtube")], timeout=600).returncode
    record.update(thumb=code == 0, thumb_tries=int(record.get("thumb_tries", 0)) + 1)
    (root / "youtube.json").write_text(json.dumps(record, ensure_ascii=False), "utf-8")
    logger.info(f"youtube: cover of {task_id} {'set' if code == 0 else 'not set (tried again next run)'}")
    return code == 0


def _pending_thumbnails() -> list[str]:
    """Posted Shorts whose cover is not set yet (the frames are made a few minutes after the upload)."""
    out = []
    for record in Path(utils.storage_dir("motion")).glob("*/youtube.json"):
        try:
            data = json.loads(record.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if (not data.get("thumb") and data.get("link") and int(data.get("thumb_tries", 0)) < 4
                and time.time() - float(data.get("at") or 0) < 7 * 86400):
            out.append(record.parent.name)
    return out


def post_next(cfg: dict, notify=None) -> str | None:
    """Post the oldest queued video; one that fails stays first for the next run."""
    base = Path(utils.storage_dir("motion"))
    tasks = queued()
    while tasks and not (base / tasks[0] / "output" / "final_video.mp4").is_file():
        tasks = tasks[1:]
        _save(tasks)
    if not tasks:
        logger.info("youtube queue is empty")
        return None
    from app.services import douyin

    task_id = douyin.first_ready("YouTube", tasks, english=True, notify=notify)  # checked before posting (audit 2026-12-04)
    if task_id is None:
        return None
    if not post(task_id, cfg):
        if notify:
            notify(f"YouTube 这次没发成（任务 {task_id[:8]}），下一班再试。浏览器里的谷歌账号要是退出了，告诉 Claude。",
                   title="YouTube 没发成", tags=["warning"])
        return None
    _save([t for t in queued() if t != task_id])
    time.sleep(120)  # YouTube offers the frames to choose from once it has processed the upload
    for pending in _pending_thumbnails():  # this one, and any an earlier run could not set
        try:
            if not set_thumbnail(pending) and notify:
                record = json.loads((base / pending / "youtube.json").read_text("utf-8"))
                if int(record.get("thumb_tries", 0)) >= 4:  # gave up: said once, not left silent (audit 2026-12-05)
                    notify(f"YouTube 视频（{str(record.get('title') or pending)[:30]}）试了 4 次都没设上封面，会显示 YouTube "
                           "自己挑的画面。告诉 Claude 看一下。", title="YouTube 封面没设上", tags=["warning"])
        except Exception as exc:  # noqa: BLE001 (the post is out; the cover is tried again next run)
            logger.warning(f"youtube: cover of {pending} not set: {exc}")
    return task_id


if __name__ == "__main__":
    from app.services import auto_video, motion_video

    parser = argparse.ArgumentParser(description="YouTube Shorts posting queue")
    parser.add_argument("--post-next", action="store_true")
    parser.add_argument("--add", nargs="*", default=[])
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--thumbnail", nargs="*", default=None, help="set the covers of these posted tasks (none: all pending)")
    args = parser.parse_args()
    if args.thumbnail is not None:
        for task in args.thumbnail or _pending_thumbnails():
            print(task, set_thumbnail(task))
    for task in args.add:
        print(task, "queued" if enqueue(task) else "already queued or posted")
    if args.list:
        print("\n".join(queued()) or "(empty)")
    if args.post_next:
        settings = motion_video.settings()
        print(post_next(settings, auto_video._notify) or "nothing posted")
