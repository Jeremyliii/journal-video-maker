from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from app.models.storyboard import (
    PublishMetadata,
    StoryboardInput,
    StoryboardPlan,
    StoryboardScene,
)
from app.services import storyboard_workflow as workflow
from app.services.image_providers import FakeImageProvider, get_image_provider


def _ffprobe_binary() -> str:
    resolved = shutil.which("ffprobe") or "ffprobe"
    if resolved.lower().endswith(".cmd"):
        command_text = Path(resolved).read_text(encoding="utf-8")
        match = re.search(r'"([^"]*ffprobe\.exe)"', command_text, re.IGNORECASE)
        if match:
            return os.path.expandvars(match.group(1).replace("%USERPROFILE%", os.environ["USERPROFILE"]))
    return resolved


FFPROBE = _ffprobe_binary()


def input_data() -> StoryboardInput:
    return StoryboardInput(
        topic="生活便利",
        rough_copy="一些城市商店关门较早。",
        core_conclusion="不要盲目增加滤镜。",
        known_facts=["部分城市营业时间较短"],
        target_duration=20,
    )


def plan_data() -> StoryboardPlan:
    scenes = [
        StoryboardScene(
            scene_id=index,
            voice_text=f"这是第{index}个镜头。",
            screen_text=f"镜头{index}",
            visual_description="城市生活对比插画",
            image_prompt=f"城市生活场景 {index}",
            motion=("zoom_in", "zoom_out", "pan_left", "static")[index - 1],
            estimated_duration=5,
        )
        for index in range(1, 5)
    ]
    return StoryboardPlan(
        cover_text="生活便利的真相",
        opening_hook="你习惯的便利，并非处处都有。",
        full_voiceover="".join(scene.voice_text for scene in scenes),
        scenes=scenes,
        publish=PublishMetadata(
            title="生活便利的真相",
            description="看看日常生活的差异。",
            hashtags=["生活便利", "#城市观察"],
        ),
    )


@pytest.fixture
def task_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    monkeypatch.setattr(workflow.utils, "task_dir", lambda: str(tasks))
    return tasks


def test_storyboard_input_validation():
    with pytest.raises(ValidationError):
        StoryboardInput(
            topic="x",
            rough_copy="x",
            core_conclusion="x",
            known_facts=[],
        )
    with pytest.raises(ValidationError):
        StoryboardInput.model_validate(
            {**input_data().model_dump(), "target_duration": 19}
        )


def test_scene_ids_and_hashtags_and_prompt_normalization():
    plan = plan_data()
    assert plan.publish.hashtags == ["#生活便利", "#城市观察"]
    plan.normalize_image_prompts(aspect_ratio="9:16", image_style="写实新闻插画")
    assert "竖屏9:16" in plan.scenes[0].image_prompt
    assert "无文字" in plan.scenes[0].image_prompt
    assert "无水印" in plan.scenes[0].image_prompt
    data = plan.model_dump()
    data["scenes"][2]["scene_id"] = 9
    with pytest.raises(ValidationError, match="continuously"):
        StoryboardPlan.model_validate(data)


def test_fake_provider_creates_valid_image(tmp_path: Path):
    output = FakeImageProvider().generate("preview", tmp_path / "image.png")
    with Image.open(output) as image:
        assert image.format == "PNG"
        assert image.size == (1024, 1536)


def test_manual_mode_exposes_prompts_without_generating_images(task_storage: Path):
    created = workflow.create_task(input_data(), plan=plan_data())
    result = workflow.prepare_manual_images(created["task_id"])
    root = task_storage / created["task_id"]
    assert result["status"] == workflow.STATUS_IMAGES_REVIEW
    assert result["image_provider"] == "manual"
    assert all(scene["status"] == "awaiting_upload" for scene in result["scenes"])
    assert all(scene["image_prompt"] for scene in result["scenes"])
    assert not list((root / "images").glob("*.png"))
    assert result["usage"]["image_generations"] == 0


def test_regenerate_only_one_image(task_storage: Path):
    created = workflow.create_task(input_data(), plan=plan_data())
    task_id = created["task_id"]
    workflow.generate_images(task_id, provider=FakeImageProvider())
    root = task_storage / task_id
    before = {
        path.name: path.stat().st_mtime_ns for path in (root / "images").glob("*.png")
    }
    workflow.regenerate_image(task_id, 2, provider=FakeImageProvider())
    after = {
        path.name: path.stat().st_mtime_ns for path in (root / "images").glob("*.png")
    }
    assert before["scene_001.png"] == after["scene_001.png"]
    assert before["scene_003.png"] == after["scene_003.png"]
    assert after["scene_002.png"] >= before["scene_002.png"]


def test_upload_replacement_and_path_safety(task_storage: Path, tmp_path: Path):
    created = workflow.create_task(input_data(), plan=plan_data())
    task_id = created["task_id"]
    upload = tmp_path / "upload.webp"
    Image.new("RGB", (64, 64), "red").save(upload, "WEBP")
    result = workflow.replace_scene_image(
        task_id, 1, upload, original_name="../../unsafe.webp"
    )
    root = task_storage / task_id
    assert result["scenes"][0]["image_source"] == "uploaded"
    assert (root / "images" / "scene_001.png").is_file()
    assert (root / "uploads" / "scene_001_original.webp").is_file()
    assert not (tmp_path / "unsafe.webp").exists()


def test_render_scene_clip_is_portrait(tmp_path: Path):
    source = FakeImageProvider().generate("clip", tmp_path / "image.png")
    output = tmp_path / "clip.mp4"
    workflow._render_scene_clip(
        source,
        output,
        duration=0.5,
        aspect_ratio="9:16",
        motion="zoom_in",
    )
    result = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stream = json.loads(result.stdout)["streams"][0]
    assert (stream["width"], stream["height"]) == (1080, 1920)


def test_full_fake_workflow_creates_video_with_audio(task_storage: Path):
    created = workflow.create_task(input_data(), plan=plan_data())
    task_id = created["task_id"]
    workflow.generate_images(task_id, provider=FakeImageProvider())
    result = workflow.render_task(task_id, voice_name="no-voice")
    root = task_storage / task_id
    final_video = root / result["final_video"]
    assert final_video.is_file()
    probe = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height",
            "-of",
            "json",
            str(final_video),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(probe.stdout)["streams"]
    assert any(item["codec_type"] == "audio" for item in streams)
    video_stream = next(item for item in streams if item["codec_type"] == "video")
    assert (video_stream["width"], video_stream["height"]) == (1080, 1920)
    assert (root / "output" / "cover.png").is_file()
    assert (root / "output" / "publish.json").is_file()


def test_missing_provider_config_is_clear(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(workflow.config.app, "image_provider", "unsupported")
    with pytest.raises(Exception, match="unsupported image provider"):
        get_image_provider()
