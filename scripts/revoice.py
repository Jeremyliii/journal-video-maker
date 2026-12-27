"""Voice and render a finished animated video again, as a new task (the old one stays as it is):

    .venv/bin/python scripts/revoice.py <task id or its first 8 characters> [--replace "old" "new"] [--drop 7] [--voice 6 "…"] ...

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

STALE = ("timing.json", "territory_check.json", "props.json", "split_check.json", "pronounce.json", "pronounce_check.json", "de_readings.json", "gpt_review.json",
         "visual_review.json",  # the new picture is looked at anew (the old verdict was carried over, 2026-11-30)
         "douyin.json", "tiktok.json", "weixin.json", "youtube.json", "renderer.txt", "public/voice.mp3")
STALE_DIRS = ("output", "hyperframes", "douyin", "tiktok", "weixin", "youtube", "audio", "visual_review")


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
    parser.add_argument("--highlight", default="", help="the red words of a new opening line (title cards)")
    parser.add_argument("--drop", type=int, action="append", default=[], metavar="SCENE", help="leave a shot out")
    parser.add_argument("--voice", nargs=2, action="append", default=[], metavar=("SCENE", "TEXT"), help="a shot's voice-over said anew")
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
    if (root / "style.txt").is_file() and (root / "style.txt").read_text("utf-8").strip() == "academic" and not (root / "lang.txt").is_file():
        from app.services import academic

        academic.fix_territory(root)  # a picture or wording held by douyin.territory_problems: mended before the voice
    plan = json.loads((root / "plan.json").read_text("utf-8"))
    for before, after in args.replace:
        if before not in json.dumps(plan, ensure_ascii=False):
            raise SystemExit(f"not in the script: {before}")
        plan = _swap(plan, before, after)
    if args.drop or args.voice:  # shots left out or said anew: the whole voice-over is the shots' voice put together again
        said = {int(k): v for k, v in args.voice}
        unknown = (set(args.drop) | set(said)) - {s["scene_id"] for s in plan["scenes"]}
        if unknown:
            raise SystemExit(f"no such shots: {sorted(unknown)}")
        plan["scenes"] = [{**s, "voice_text": said.get(s["scene_id"], s["voice_text"])} for s in plan["scenes"] if s["scene_id"] not in args.drop]
        plan["full_voiceover"] = "".join(s["voice_text"] + ("\n" if s["voice_text"].endswith(("。", "？", "！")) else "") for s in plan["scenes"]).strip()
    if args.highlight:  # a new opening line needs its own red words; replacing the old ones everywhere hit the script too
        for scene in plan["scenes"]:
            if "highlight" in (scene.get("data") or {}):
                scene["data"]["highlight"] = args.highlight
    if args.title:
        plan["title"] = args.title
        if len(args.title) <= 20:
            plan["cover_text"] = args.title
    (root / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), "utf-8")
    data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text("utf-8")))
    timing = mv.synthesize_voice(root, plan, cfg)
    mv.author_photos(root)
    mv.generate_pictures(root, plan, data, cfg)
    mv.render(root, plan, timing, task_id, cfg)
    mv.make_cover(root, plan, data)
    if cfg.get("final_look", True):
        try:
            mv.final_look(root, timing)
        except Exception as exc:  # noqa: BLE001 (the gate then sees no verdict and the post waits for one)
            print(f"final look failed: {exc}", file=sys.stderr)
    from app.services import weixin

    # the remake takes the old one's place only when it passes every check a post needs (it went straight into the
    # queues before, unchecked, audit 2026-12-04)
    held = douyin.ready(task_id, english=(root / "lang.txt").is_file())
    if held:
        print(f"NOT QUEUED, the old video stays: {held}", file=sys.stderr)
    for service in (douyin, weixin) if not held else ():  # 视频号 posts the Chinese video too: the new one in the old one's place
        queue = service.queued()
        if old.name in queue:
            service._save([task_id if t == old.name else t for t in queue])
    split = json.loads((root / "split_check.json").read_text("utf-8")) if (root / "split_check.json").is_file() else {}
    print(json.dumps({"task": task_id, "redo_of": old.name, "seconds": timing.get("seconds"), "held": held,
                      "split_left": split.get("left"), "de": json.loads((root / "de_readings.json").read_text("utf-8")) if (root / "de_readings.json").is_file() else None,
                      "renderer": (root / "renderer.txt").read_text("utf-8").strip() if (root / "renderer.txt").is_file() else None},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
