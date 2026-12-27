"""Design, direct and draw a video's block-figure shots afresh (current voxel_shots rules) and render it again, in place;
its English version (second argument, optional) takes the Chinese video's kept shots at its own timing. For a video
that has not been posted yet:  .venv/bin/python scripts/reanimate_full.py <zh task start> [<en task start>]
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
roots = [next(p for p in base.iterdir() if p.is_dir() and p.name.startswith(a)) for a in sys.argv[1:3]]
for i, root in enumerate(roots):
    plan, timing = (json.loads((root / n).read_text("utf-8")) for n in ("plan.json", "timing.json"))
    for old in root.glob("public/voxel_*"):
        old.unlink()
    for name in ("voxel.json", "voxel_review.json", "voxel_shots.json", "visual_review.json", "props.json") + (("voxel_design.json",) if i == 0 else ()):
        (root / name).unlink(missing_ok=True)
    for d in ("hyperframes", "output", "voxel_review", "voxel_models"):
        shutil.rmtree(root / d, ignore_errors=True)
    (root / "output").mkdir()
    clips = voxel_shots.make(root, plan, timing, root.name) if i == 0 else voxel_shots.remake(root, roots[0], timing)
    data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text("utf-8")))
    mv.generate_pictures(root, plan, data, cfg)
    mv.render(root, plan, timing, root.name, cfg)
    verdict = mv.final_look(root, timing)  # English versions are looked at too (2026-11-20)
    mv.make_cover(root, plan, data)
    seconds = {s["scene_id"]: s.get("seconds", 0) for s in timing["scenes"]}
    print(json.dumps({"task": root.name, "clips": sorted(clips), "animated": round(sum(seconds.get(k, 0) for k in clips) / sum(seconds.values()), 2),
                      "final_look": verdict}, ensure_ascii=False))
