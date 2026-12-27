"""Draw a video's block-figure shots again (same designs, the current voxel/stage.js) and render the video again,
in place. For a video that has not been posted yet:  .venv/bin/python scripts/reanimate.py <task id or its start> ...
"""

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.storyboard import StoryboardInput  # noqa: E402
from app.services import auto_video, voxel_shots  # noqa: E402
from app.services import motion_video as mv  # noqa: E402
from app.utils import utils  # noqa: E402

base = Path(utils.storage_dir("motion"))
cfg = mv.settings()
auto_video.apply_llm_settings(cfg)
for prefix in sys.argv[1:]:
    root = next(p for p in base.iterdir() if p.is_dir() and p.name.startswith(prefix))
    plan, timing = (json.loads((root / n).read_text("utf-8")) for n in ("plan.json", "timing.json"))
    kinds = {s["scene_id"]: s["type"] for s in plan["scenes"]}
    shots = {int(s["id"].rsplit("_", 1)[1]): s for s in json.loads((root / "voxel_shots.json").read_text("utf-8"))}
    hook = {s["scene_id"] for s in plan["scenes"] if voxel_shots.is_hook(s)}
    shots = {k: v for k, v in shots.items() if kinds.get(k) in voxel_shots.DIRECTED or k in hook}
    for old in root.glob("public/voxel_*.mp4"):
        old.unlink()
    for name in ("voxel.json", "voxel_review.json", "visual_review.json", "props.json"):
        (root / name).unlink(missing_ok=True)
    shutil.rmtree(root / "hyperframes", ignore_errors=True)
    shutil.rmtree(root / "output", ignore_errors=True)
    (root / "output").mkdir()
    clips = voxel_shots.render(root, shots)
    found = voxel_shots.measured(root, clips)
    voxel_shots.drop(root, clips, found, "measured")
    bad = voxel_shots.look(root, plan, shots, clips) if not (root / "lang.txt").is_file() else {}
    voxel_shots.drop(root, clips, bad, "look")
    voxel_shots._record(root, found, bad)
    bad = {**found, **bad}
    (root / "voxel.json").write_text(json.dumps(clips), "utf-8")
    data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text("utf-8")))
    mv.generate_pictures(root, plan, data, cfg)  # a shot whose clip was thrown out gets a picture
    mv.render(root, plan, timing, root.name, cfg)
    verdict = mv.final_look(root, timing)  # English versions are looked at too (2026-11-20)
    mv.make_cover(root, plan, data)
    print(json.dumps({"task": root.name, "clips": len(clips), "thrown_out": bad, "final_look": verdict}, ensure_ascii=False))
