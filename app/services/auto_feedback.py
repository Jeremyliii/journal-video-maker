"""Revise a finished auto video from a one-line "反馈：..." message.

The LLM revises the script and storyboard (touching only what the feedback asks
for); images are kept for every shot whose picture did not change, so a revision
only redraws the affected shots. Render choices that are not part of the
storyboard (background music, speaking speed) are read from the feedback text.
The previous version's video, changed images and voice are archived under
history/v<N>/ before anything is overwritten.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import ValidationError

from app.models.storyboard import StoryboardInput, StoryboardPlan
from app.models.storyboard_exception import StoryboardValidationError
from app.services import storyboard_workflow as workflow
from app.services.storyboard_prompts import build_storyboard_revision_prompt
from app.utils import utils


FEEDBACK_PATTERN = re.compile(
    r"^反馈\s*(?:([0-9a-f]{8})\s*)?[:：,，\s]\s*(.+)$", re.DOTALL | re.IGNORECASE
)
NO_MUSIC = re.compile(r"(不要|去掉|关掉|取消|删掉|别要).{0,3}(背景)?(音乐|bgm|配乐)", re.IGNORECASE)
NEW_MUSIC = re.compile(r"(换|另)一?(首|个|下)?.{0,3}(背景)?(音乐|bgm|配乐)", re.IGNORECASE)
WITH_MUSIC = re.compile(r"(加|要|加上|配上).{0,3}(背景)?(音乐|bgm|配乐)", re.IGNORECASE)
FASTER = re.compile(r"(语速|说话|念|读|配音).{0,4}(快|加快)|快一点|快一些|说快点")
SLOWER = re.compile(r"(语速|说话|念|读|配音).{0,4}(慢|放慢)|慢一点|慢一些|说慢点")


def parse_feedback(text: str) -> tuple[str | None, str] | None:
    """("3fa56d6c" or None, instruction) when the message starts with 反馈."""
    match = FEEDBACK_PATTERN.match((text or "").strip())
    if not match or not match.group(2).strip():
        return None
    return (match.group(1) or "").lower() or None, match.group(2).strip()


def task_root(task_id: str) -> Path:
    return Path(utils.task_dir()) / task_id


def load_options(task_id: str) -> dict[str, Any]:
    path = task_root(task_id) / "auto_options.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_options(task_id: str, options: dict[str, Any]) -> None:
    path = task_root(task_id) / "auto_options.json"
    path.write_text(json.dumps(options, ensure_ascii=False, indent=2), encoding="utf-8")


def render_option_changes(instruction: str, options: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Apply music/speed wishes in the feedback to the task's render options."""
    updated = dict(options)
    notes: list[str] = []
    if NO_MUSIC.search(instruction):
        updated["bgm"] = ""
        notes.append("去掉了背景音乐")
    elif NEW_MUSIC.search(instruction):
        updated["bgm"] = "random"
        updated["bgm_offset"] = int(updated.get("bgm_offset", 0)) + 1
        notes.append("换了一首背景音乐")
    elif WITH_MUSIC.search(instruction) and updated.get("bgm") == "":
        updated["bgm"] = "random"
        notes.append("加上了背景音乐")
    rate = float(updated.get("voice_rate", 0) or 0)
    if FASTER.search(instruction):
        updated["voice_rate"] = round(min(1.3, (rate or 1.0) + 0.1), 2)
        notes.append(f"语速调到 {updated['voice_rate']}")
    elif SLOWER.search(instruction):
        updated["voice_rate"] = round(max(0.8, (rate or 1.0) - 0.1), 2)
        notes.append(f"语速调到 {updated['voice_rate']}")
    return updated, notes


def _extract_facts(instruction: str) -> list[str]:
    facts: list[str] = []
    in_facts = False
    for line in instruction.splitlines():
        line = line.strip()
        heading = re.match(r"^(事实|facts)\s*[:：]\s*(.*)$", line, re.IGNORECASE)
        if heading:
            in_facts = True
            if heading.group(2).strip():
                facts.append(heading.group(2).strip())
        elif in_facts and line:
            facts.append(line.lstrip("-•· ").strip())
    return facts


def _archive(root: Path, version: int, relative: str) -> None:
    source = root / relative
    if source.is_file():
        target = root / "history" / f"v{version}" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def apply_feedback(task_id: str, instruction: str) -> dict[str, Any]:
    """Revise the task in place and drop the assets the revision invalidated."""
    root = task_root(task_id)
    manifest = workflow.get_task(task_id)
    version = int(manifest.get("version", 1))
    data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text(encoding="utf-8")))
    new_facts = [fact for fact in _extract_facts(instruction) if fact not in data.known_facts]
    if new_facts:
        data.known_facts = [*data.known_facts, *new_facts][:50]
        workflow._write_json(root / "input.json", data.model_dump())
    current = workflow.get_storyboard(task_id)

    generated = workflow._request_json(
        build_storyboard_revision_prompt(data, current, instruction), task_id=task_id, stage="feedback"
    )
    if not isinstance(generated, dict):
        raise StoryboardValidationError("revised storyboard must be a JSON object", task_id=task_id, stage="feedback")
    generated["scenes"] = workflow._enforce_scene_ending(workflow._normalize_generated_scenes(generated.get("scenes")))
    opening = workflow._enforce_question_opening(
        data,
        {"opening_hook": generated.get("opening_hook", ""), "full_voiceover": generated.get("full_voiceover", "")},
    )
    generated.update(workflow._enforce_fixed_ending(opening))
    generated.update(workflow._visual_globals(generated, fallback=current))
    try:
        revised = StoryboardPlan.model_validate(generated)
    except ValidationError as exc:
        raise StoryboardValidationError(f"revised storyboard is invalid: {exc}", task_id=task_id, stage="feedback") from exc
    revised.normalize_image_prompts(aspect_ratio=data.aspect_ratio, image_style=data.image_style)
    if revised.cover_scene is None:
        revised.cover_scene = current.cover_scene

    # Keep the old image wherever the picture itself did not change.
    look_changed = (revised.visual_style, revised.character_design) != (
        current.visual_style,
        current.character_design,
    )
    old_scenes = {scene.scene_id: scene for scene in current.scenes}
    redrawn: list[int] = []
    for scene in revised.scenes:
        old = old_scenes.get(scene.scene_id)
        image = root / "images" / f"scene_{scene.scene_id:03d}.png"
        is_ending = workflow.FIXED_VOICEOVER_ENDING in scene.voice_text
        keep = (
            not look_changed
            and old is not None
            and old.image_file
            and old.image_source not in ("title_card", "info_card")  # cards are redrawn
            and not is_ending
            and (old.sd_prompt or "") == (scene.sd_prompt or "")
        )
        if keep:
            scene.image_file, scene.image_source = old.image_file, old.image_source
            continue
        scene.image_file, scene.image_source = None, None
        if image.is_file():
            _archive(root, version, f"images/{image.name}")
            image.unlink()
        if not is_ending:
            redrawn.append(scene.scene_id)
    for stale in (root / "images").glob("scene_*.png"):  # shots removed by the revision
        if int(stale.stem.split("_")[1]) > len(revised.scenes):
            _archive(root, version, f"images/{stale.name}")
            stale.unlink()

    old_options = load_options(task_id)
    options, notes = render_option_changes(instruction, old_options)
    voice_changed = (
        revised.full_voiceover != current.full_voiceover
        or options.get("voice_rate") != old_options.get("voice_rate")
    )
    if voice_changed:  # render_task re-runs TTS and subtitles when these are missing
        for relative in ("audio/full_voice.mp3", "subtitles/final.srt"):
            _archive(root, version, relative)
            (root / relative).unlink(missing_ok=True)
    _archive(root, version, "output/final_video.mp4")
    _archive(root, version, "storyboard.json")
    save_options(task_id, options)

    workflow._write_json(root / "storyboard.json", revised.model_dump())
    (root / "voiceover.txt").write_text(revised.full_voiceover, encoding="utf-8")
    workflow._write_json(root / "output" / "publish.json", revised.publish.model_dump())
    changes = []
    if redrawn:
        changes.append("重画镜头 " + "、".join(str(scene_id) for scene_id in redrawn))
    if revised.full_voiceover != current.full_voiceover:
        changes.append("口播文案已修改")
    if look_changed:
        changes.append("画风/主角已修改")
    changes.extend(notes)
    if not changes:
        changes.append("没有识别到需要改动的地方，按原样重新生成")
    feedback_log = [*manifest.get("feedback", []), {"version": version + 1, "instruction": instruction, "changes": changes}]
    workflow._update_manifest(
        task_id,
        status=workflow.STATUS_IMAGES_REVIEW,
        version=version + 1,
        feedback=feedback_log,
        error=None,
    )
    logger.info(f"feedback applied to {task_id}: v{version + 1}, {changes}")
    return {"version": version + 1, "changes": changes, "redrawn": redrawn}
