"""Voice and render a finished animated video again, as a new task (the old one stays as it is):

    .venv/bin/python scripts/revoice.py <task id or its first 8 characters> [--replace "old" "new"] ...

Same script, pictures and paper page; new voice (current reading and pause rules), new captions, new render
and cover. --replace changes wording in the script first (the opening line, a clumsy phrase), everywhere
it appears: voice-over, the shots' voice text and on-screen headline. The new task takes the old one's place
in the Douyin posting queue. Nothing is sent by ntfy.
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.storyboard import StoryboardInput  # noqa: E402
from app.services import auto_video, douyin  # noqa: E402
from app.services import motion_video as mv  # noqa: E402
from app.utils import utils  # noqa: E402

STALE = ("timing.json", "props.json", "split_check.json", "pronounce.json", "pronounce_check.json", "de_readings.json", "gpt_review.json",
         "douyin.json", "tiktok.json", "renderer.txt", "public/voice.mp3")
STALE_DIRS = ("output", "hyperframes", "douyin", "tiktok", "audio")


def _swap(value, old: str, new: str):
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_swap(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _swap(item, old, new) for key, item in value.items()}
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("task")
    parser.add_argument("--replace", nargs=2, action="append", default=[], metavar=("OLD", "NEW"))
    parser.add_argument("--title", default="", help="a new title (cover and post title)")
    args = parser.parse_args()
    base = Path(utils.storage_dir("motion"))
    old = next(p for p in base.iterdir() if p.is_dir() and p.name.startswith(args.task))
    cfg = mv.settings()
    auto_video.apply_llm_settings(cfg)
    task_id = utils.get_uuid()
    root = base / task_id
    shutil.copytree(old, root)
    for name in STALE:
        (root / name).unlink(missing_ok=True)
    for name in STALE_DIRS:
        shutil.rmtree(root / name, ignore_errors=True)
    (root / "output").mkdir()
    (root / "redo_of.txt").write_text(old.name, "utf-8")
    plan = json.loads((root / "plan.json").read_text("utf-8"))
    for before, after in args.replace:
        if before not in json.dumps(plan, ensure_ascii=False):
            raise SystemExit(f"not in the script: {before}")
        plan = _swap(plan, before, after)
    if args.title:
        plan["title"] = args.title
        if len(args.title) <= 20:
            plan["cover_text"] = args.title
    (root / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), "utf-8")
    data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text("utf-8")))
    timing = mv.synthesize_voice(root, plan, cfg)
    mv.generate_pictures(root, plan, data, cfg)
    mv.render(root, plan, timing, task_id, cfg)
    mv.make_cover(root, plan, data)
    queue = douyin.queued()
    if old.name in queue:
        douyin._save([task_id if t == old.name else t for t in queue])
    split = json.loads((root / "split_check.json").read_text("utf-8")) if (root / "split_check.json").is_file() else {}
    print(json.dumps({"task": task_id, "redo_of": old.name, "seconds": timing.get("seconds"),
                      "split_left": split.get("left"), "de": json.loads((root / "de_readings.json").read_text("utf-8")) if (root / "de_readings.json").is_file() else None,
                      "renderer": (root / "renderer.txt").read_text("utf-8").strip() if (root / "renderer.txt").is_file() else None},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
