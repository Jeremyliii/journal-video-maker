"""Post one approved task on named platforms right now (used by one-off timers for owner-approved cartoons).

usage: post_once.py <task_id> douyin|weixin|tiktok|youtube ...
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import auto_video, douyin, motion_video, tiktok, weixin, youtube

task, platforms = sys.argv[1], sys.argv[2:]
cfg = motion_video.settings()
notify = auto_video._notify
for p in platforms:
    try:
        ok = {"douyin": lambda: douyin.post(task, cfg, notify), "weixin": lambda: weixin.post(task, cfg),
              "tiktok": lambda: tiktok.post(task, cfg, notify), "youtube": lambda: youtube.post(task, cfg)}[p]()
    except Exception as exc:  # one platform failing must not stop the others
        ok = False
        print(p, "error", exc)
    print(p, ok)
    if not ok:
        notify(f"{task} 在 {p} 没发出去，看日志 post-once", title="定时发布失败", tags=["warning"])
