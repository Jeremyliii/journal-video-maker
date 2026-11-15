"""Make a storyboard video from a topic with no manual steps.

    python auto_video.py make "为什么……？" [--duration 60] [--fact "..."]... [--no-notify]
    python auto_video.py resume <task_id> [--feedback "第3个镜头换成超市"]
    python auto_video.py listen          # take orders from the ntfy video topic
    python auto_video.py notify-test     # send a test push to the video topic

Heavy commands re-launch themselves under the [auto_video] limit_wrapper, so a
run can never take more CPU or memory than configured.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from loguru import logger

from app.services import auto_video, ntfy
from app.utils import utils


def _relaunch_capped() -> None:
    """Re-run this command inside a resource-capped unit unless already in one."""
    if os.environ.get("MPT_LIMITED") == "1":
        return
    from app.services import resource_guard

    cfg = auto_video.settings()
    argv, env = resource_guard.limited_command(
        [sys.executable, *sys.argv],
        cfg,
        memory=str(cfg.get("pipeline_memory", "1200M")),
        unit=f"mpt-video-{os.getpid()}",
    )
    if argv[0] != sys.executable:  # wrapper available
        os.chdir(utils.root_dir())
        os.execvpe(argv[0], argv, env)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("make", help="make one video now")
    make.add_argument("topic")
    make.add_argument("--duration", type=int, default=None, help="target seconds (20-180)")
    make.add_argument("--fact", action="append", default=[], help="a fact the script must use")
    make.add_argument("--aspect", default="9:16", choices=["9:16", "16:9", "1:1"])
    make.add_argument("--no-notify", action="store_true")
    make.add_argument("--quiet", action="store_true", help="push without sound (ntfy priority 2)")
    resume = commands.add_parser("resume", help="continue a task from where it stopped")
    resume.add_argument("task_id")
    resume.add_argument("--no-notify", action="store_true")
    resume.add_argument("--quiet", action="store_true")
    resume.add_argument("--feedback", default="", help="revise the finished video with this instruction")
    run_order = commands.add_parser("run-order", help=argparse.SUPPRESS)
    run_order.add_argument("path")
    commands.add_parser("listen", help="take orders from the ntfy video topic")
    commands.add_parser("daily", help="queue today's topic from storage/auto_video/daily_topics.json")
    commands.add_parser("notify-test", help="send a test push")
    args = parser.parse_args()

    logger.add(
        str(auto_video.work_dir("logs") / "{time:YYYY-MM-DD}.log"),
        rotation="00:00",
        retention="30 days",
        encoding="utf-8",
    )

    if args.command == "listen":
        auto_video.listen()
        return 0
    if args.command == "daily":  # light: only adds to the queue the listener works through
        order = auto_video.enqueue_daily()
        print(f"queued: {order.topic}" if order else "nothing queued (already done today or list empty)")
        return 0
    if args.command == "notify-test":
        cfg = auto_video.settings()
        ok = ntfy.publish(
            str(cfg.get("ntfy_server", "https://ntfy.sh")),
            str(cfg.get("ntfy_topic", "")),
            "视频频道连通了。以后在这里发一个主题，比如“为什么欧洲人不爱开空调？”，"
            "服务器就会自动做视频，做好后推送到这里。发“状态”可以看进度。",
            title="视频频道测试",
            tags=["clapper"],
        )
        print("ok" if ok else "FAILED")
        return 0 if ok else 1

    _relaunch_capped()
    if getattr(args, "quiet", False):
        os.environ["MPT_NTFY_PRIORITY"] = "2"
    if args.command == "make":
        order = auto_video.parse_order_message(args.topic)
        order.facts = args.fact
        order.aspect_ratio = args.aspect
        if args.duration:
            order.duration = min(180, max(20, args.duration))
        order.order_id = "cli"
        path = auto_video.work_dir("cli") / f"{order.created_at.replace(':', '')}.json"
        path.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
        task_id = auto_video.run_order(order, notify=not args.no_notify, order_path=path)
    elif args.command == "resume":
        input_path = Path(utils.task_dir()) / args.task_id / "input.json"
        data = json.loads(input_path.read_text(encoding="utf-8"))
        order = auto_video.Order(
            topic=data["topic"],
            duration=data.get("target_duration", 60),
            task_id=args.task_id,
            feedback=args.feedback,
        )
        task_id = auto_video.run_order(order, notify=not args.no_notify)
    else:  # run-order: one queued order, locked and filed by itself
        return auto_video.run_order_file(Path(args.path))
    print(Path(utils.task_dir()) / task_id / "output" / "final_video.mp4")
    return 0


if __name__ == "__main__":
    sys.exit(main())
