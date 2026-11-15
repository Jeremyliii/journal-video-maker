from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, get_args
from uuid import UUID

from loguru import logger
from PIL import Image, ImageDraw, ImageFilter, ImageFont, UnidentifiedImageError
from pydantic import ValidationError

from app.config import config
from app.models.storyboard import InfoCard, SceneMotion, StoryboardInput, StoryboardPlan
from app.models.storyboard_exception import (
    ImageGenerationError,
    SceneRenderError,
    StoryboardGenerationError,
    StoryboardValidationError,
    TaskStateError,
)
from app.services import bgm, llm, storyboard_motion, voice
from app.services.image_providers import BaseImageProvider, get_image_provider
from app.services.real_image_search import (
    download_search_preview,
    search_news_images,
    search_topic_news_images,
)
from app.services.storyboard_prompts import (
    build_storyboard_check_prompt,
    build_storyboard_revision_prompt,
    build_storyboard_prompt,
    build_voiceover_prompt,
)
from app.utils import utils


STATUS_CREATED = "created"
STATUS_SCRIPT_GENERATING = "script_generating"
STATUS_SCRIPT_REVIEW = "script_review"
STATUS_IMAGES_GENERATING = "images_generating"
STATUS_IMAGES_REVIEW = "images_review"
STATUS_VOICE_GENERATING = "voice_generating"
STATUS_SUBTITLES_GENERATING = "subtitles_generating"
STATUS_RENDERING = "rendering"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
FIXED_VOICEOVER_ENDING = "关注我，带你了解更多世界真相"

ALLOWED_UPLOAD_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_generation_jobs: dict[str, threading.Event] = {}
_generation_jobs_lock = threading.RLock()
_render_jobs: set[str] = set()
_render_jobs_lock = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _task_root(task_id: str, *, create: bool = False) -> Path:
    try:
        normalized = str(UUID(task_id))
    except (TypeError, ValueError) as exc:
        raise TaskStateError("invalid task_id", task_id=task_id, stage="storage") from exc
    root = Path(utils.task_dir()) / normalized
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise TaskStateError(f"missing task artifact: {path.name}", stage="storage")
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise TaskStateError(f"invalid task artifact: {path.name}", stage="storage")
    return value


def _manifest(task_id: str) -> dict[str, Any]:
    return _read_json(_task_root(task_id) / "manifest.json")


def _update_manifest(task_id: str, **updates: Any) -> dict[str, Any]:
    path = _task_root(task_id) / "manifest.json"
    manifest = _read_json(path)
    manifest.update(updates)
    manifest["updated_at"] = _utc_now()
    _write_json(path, manifest)
    return manifest


def _record_failure(
    task_id: str, stage: str, exc: Exception, *, scene_id: int | None = None
) -> None:
    error = {
        "stage": stage,
        "scene_id": scene_id,
        "type": type(exc).__name__,
        "message": str(exc),
        "retryable": bool(getattr(exc, "retryable", False)),
    }
    _update_manifest(task_id, status=STATUS_FAILED, error=error)
    logger.error(
        f"storyboard task failed: task_id={task_id}, stage={stage}, "
        f"scene_id={scene_id}, error={type(exc).__name__}: {exc}"
    )


def _strip_json_fence(value: str) -> str:
    text = value.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


# The provider account itself refuses (no credit, bad key): retrying cannot help.
ACCOUNT_ERROR = re.compile(r"insufficient.balance|Error code: 40[12]\b|invalid.api.key|authentication", re.I)


def _stand_in(prompt: str, task_id: str, stage: str, *, claude: bool = True) -> str | None:
    """Claude (the Claude CLI on this machine) answers when the
    DeepSeek account cannot: on 2026-10-27 its credit ran out halfway through the daily
    video. GPT (codex-ro) only when Claude cannot: its 20 calls an hour are kept for the
    script discussion, and standing in for DeepSeek used them all up that morning."""
    from app.services import script_review

    answer = None
    if claude:
        logger.warning(f"LLM account refused the request (stage={stage}): asking Claude instead")
        answer = script_review.claude_text(prompt, timeout=600)
    if answer is None:
        logger.warning(f"Claude could not answer (stage={stage}): asking GPT")
        answer = script_review.ask(prompt, f"{stage}-{str(task_id)[:8]}-{int(datetime.now().timestamp())}")
    return answer


def _answer(prompt: str, task_id: str, stage: str) -> str:
    """The LLM's raw answer. With ``claude_first`` (Claude instead of
    DeepSeek, which costs money and can run dry) Claude answers and DeepSeek only stands in when
    Claude cannot; otherwise DeepSeek first, Claude and then GPT when its account refuses."""
    claude_first = bool(config.auto_video.get("claude_first", False))
    if claude_first:
        from app.services import script_review

        answer = script_review.claude_text(prompt, timeout=600)
        if answer:
            return answer
        logger.warning(f"Claude could not answer (stage={stage}): asking DeepSeek")
    response = llm._generate_response(prompt)
    if isinstance(response, str) and response.startswith("Error: ") and ACCOUNT_ERROR.search(response):
        response = _stand_in(prompt, task_id, stage, claude=not claude_first) or response
    return response


def _request_json(prompt: str, *, task_id: str, stage: str) -> Any:
    last_error: Exception | None = None
    for attempt in range(1, 4):
        response = ""
        try:
            response = _answer(prompt, task_id, stage)
            return json.loads(_strip_json_fence(response))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            last_error = exc
            # llm._generate_response reports provider failures as "Error: ..." text
            logger.warning(
                f"invalid storyboard JSON: task_id={task_id}, stage={stage}, "
                f"attempt={attempt}/3, error={exc}, response={str(response)[:200]!r}"
            )
            prompt += (
                "\n上次输出无法通过 JSON 解析。请只返回严格 JSON，不要注释、Markdown 或多余文字。"
            )
    raise StoryboardGenerationError(
        f"LLM returned invalid JSON after 3 attempts: {last_error}",
        task_id=task_id,
        stage=stage,
        retryable=True,
    ) from last_error


ALLOWED_MOTIONS = set(get_args(SceneMotion))
# Used when the LLM leaves motion out or repeats the previous shot's move.
FALLBACK_MOTIONS = (
    "zoom_in",
    "pan_right",
    "zoom_out",
    "pan_left",
    "pan_up",
    "zoom_in_left",
    "drift",
    "pan_down",
    "zoom_in_right",
)


def _shorten_screen_text(text: str, limit: int = 18) -> str:
    """Fit the on-screen caption without cutting it off mid-phrase."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(mark) for mark in "，、；：,;:｜|")
    if cut >= 4:
        return head[:cut]
    return head


def _normalize_generated_scenes(value: Any) -> Any:
    """Tolerate common LLM formatting drift before strict model validation."""
    scenes = value.get("scenes") if isinstance(value, dict) else value
    if not isinstance(scenes, list):
        return scenes
    normalized: list[Any] = []
    previous_motion = None
    cards = 0
    for index, item in enumerate(scenes[:24], start=1):
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        scene = dict(item)
        scene["scene_id"] = index
        scene["screen_text"] = _shorten_screen_text(str(scene.get("screen_text") or ""))
        duration = scene.get("estimated_duration")
        if isinstance(duration, (int, float)):
            scene["estimated_duration"] = min(8.0, max(2.0, float(duration)))
        motion = scene.get("motion")
        if motion not in ALLOWED_MOTIONS or (motion == previous_motion and motion != "static"):
            candidates = [m for m in FALLBACK_MOTIONS if m != previous_motion]
            motion = candidates[(index - 1) % len(candidates)]
        scene["motion"] = previous_motion = motion
        sd_prompt = str(scene.get("sd_prompt") or "").strip()
        scene["sd_prompt"] = sd_prompt[:600] or None
        scene["key_visual"] = str(scene.get("key_visual") or "").strip()[:200] or None
        fact_ids = scene.get("fact_ids")
        scene["fact_ids"] = (
            [str(item).strip()[:8] for item in fact_ids if str(item).strip()][:10]
            if isinstance(fact_ids, list)
            else []
        )
        card = scene.get("card")
        scene["card"] = None
        if isinstance(card, dict) and cards < 2:
            try:
                scene["card"] = InfoCard.model_validate(card).model_dump()
                cards += 1
            except ValidationError:
                logger.info(f"dropping invalid info card on scene {index}: {card}")
        normalized.append(scene)
    return normalized


def _visual_globals(value: Any, fallback: StoryboardPlan | None = None) -> dict[str, str]:
    """Shared art style and character from the storyboard JSON object, if any."""
    source = value if isinstance(value, dict) else {}
    result = {}
    for key in ("visual_style", "character_design"):
        text = str(source.get(key) or "").strip()[:300]
        if not text and fallback is not None:
            text = getattr(fallback, key, "")
        result[key] = text
    return result


def _enforce_question_opening(data: StoryboardInput, voiceover: dict) -> dict:
    """Guarantee that new voiceovers open with a curiosity-driven question."""
    normalized = dict(voiceover)
    original_hook = str(normalized.get("opening_hook") or "").strip()
    hook = original_hook
    if not hook.endswith(("？", "?")):
        topic = data.topic.rstrip("。！？?! ")
        hook = f"{topic}，背后的原因是什么？"
    full_voiceover = str(normalized.get("full_voiceover") or "").strip()
    if original_hook and full_voiceover.startswith(original_hook):
        full_voiceover = full_voiceover[len(original_hook) :].lstrip("，。！？?! ")
    if not full_voiceover.startswith(hook):
        full_voiceover = f"{hook}{full_voiceover}"
    normalized["opening_hook"] = hook
    normalized["full_voiceover"] = full_voiceover
    return normalized


def _enforce_fixed_ending(voiceover: dict, ending: str = FIXED_VOICEOVER_ENDING) -> dict:
    """Guarantee the configured call-to-action is the final spoken sentence."""
    normalized = dict(voiceover)
    full_voiceover = str(normalized.get("full_voiceover") or "").strip()
    without_punctuation = full_voiceover.rstrip("。！？?! ")
    if ending != FIXED_VOICEOVER_ENDING and without_punctuation.endswith(FIXED_VOICEOVER_ENDING):
        # a rewrite fell back to the usual sign-off: swap it rather than say both
        without_punctuation = without_punctuation.removesuffix(FIXED_VOICEOVER_ENDING).rstrip("。！？?!，, ")
    if not without_punctuation.endswith(ending):
        full_voiceover = (
            f"{without_punctuation}。{ending}。"
            if without_punctuation
            else f"{ending}。"
        )
    else:
        full_voiceover = f"{without_punctuation}。"
    normalized["full_voiceover"] = full_voiceover
    return normalized


def _enforce_scene_ending(scenes: Any) -> Any:
    """Keep the last storyboard scene aligned with the fixed voiceover ending."""
    if not isinstance(scenes, list) or not scenes or not isinstance(scenes[-1], dict):
        return scenes
    last_scene = dict(scenes[-1])
    voice_text = str(last_scene.get("voice_text") or "").strip()
    without_punctuation = voice_text.rstrip("。！？?! ")
    if not without_punctuation.endswith(FIXED_VOICEOVER_ENDING):
        last_scene["voice_text"] = (
            f"{without_punctuation}。{FIXED_VOICEOVER_ENDING}。"
            if without_punctuation
            else f"{FIXED_VOICEOVER_ENDING}。"
        )
    else:
        last_scene["voice_text"] = f"{without_punctuation}。"
    scenes[-1] = last_scene
    return scenes


def generate_storyboard_plan(
    task_id: str, data: StoryboardInput
) -> StoryboardPlan:
    voiceover = _request_json(
        build_voiceover_prompt(data), task_id=task_id, stage=STATUS_SCRIPT_GENERATING
    )
    required = {
        "opening_hook",
        "full_voiceover",
        "title",
        "cover_text",
        "description",
        "hashtags",
    }
    if not isinstance(voiceover, dict) or not required.issubset(voiceover):
        raise StoryboardValidationError(
            "voiceover JSON is missing required fields",
            task_id=task_id,
            stage=STATUS_SCRIPT_GENERATING,
            retryable=True,
        )
    voiceover = _enforce_fixed_ending(_enforce_question_opening(data, voiceover))
    storyboard = _request_json(
        build_storyboard_prompt(data, voiceover),
        task_id=task_id,
        stage=STATUS_SCRIPT_GENERATING,
    )
    scenes = _enforce_scene_ending(_normalize_generated_scenes(storyboard))
    try:
        return StoryboardPlan.model_validate(
            {
                "cover_text": str(voiceover["cover_text"])[:20],
                "opening_hook": voiceover["opening_hook"],
                "full_voiceover": voiceover["full_voiceover"],
                "scenes": scenes,
                "publish": {
                    "title": voiceover["title"],
                    "description": voiceover["description"],
                    "hashtags": voiceover["hashtags"],
                },
                "cover_scene": storyboard.get("cover_scene") if isinstance(storyboard, dict) else None,
                **_visual_globals(storyboard),
            }
        ).normalize_image_prompts(
            aspect_ratio=data.aspect_ratio, image_style=data.image_style
        )
    except ValidationError as exc:
        raise StoryboardValidationError(
            f"storyboard validation failed: {exc}",
            task_id=task_id,
            stage=STATUS_SCRIPT_GENERATING,
            retryable=True,
        ) from exc


def _initialize_task(data: StoryboardInput) -> tuple[str, Path]:
    task_id = utils.get_uuid()
    root = _task_root(task_id, create=True)
    for name in ("images", "audio", "subtitles", "clips", "output", "uploads"):
        (root / name).mkdir(exist_ok=True)
    now = _utc_now()
    manifest = {
        "task_id": task_id,
        "created_at": now,
        "updated_at": now,
        "generation_mode": "storyboard_image",
        "status": STATUS_CREATED,
        "llm_model": config.app.get(
            f"{config.app.get('llm_provider', '')}_model_name", ""
        ),
        "image_provider": config.app.get("image_provider", "openai"),
        "image_model": config.app.get("image_model", "gpt-image-2"),
        "tts": None,
        "scenes": [],
        "final_video": None,
        "error": None,
        "usage": {
            "text_model_calls": 0,
            "image_generations": 0,
            "tts_calls": 0,
            "cache_hits": 0,
        },
    }
    _write_json(root / "input.json", data.model_dump())
    _write_json(root / "manifest.json", manifest)
    _update_manifest(task_id, status=STATUS_SCRIPT_GENERATING)
    return task_id, root


def _generate_initialized_task(
    task_id: str,
    root: Path,
    data: StoryboardInput,
    *,
    plan: StoryboardPlan | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    try:
        generated = plan or generate_storyboard_plan(task_id, data)
        if cancel_event and cancel_event.is_set():
            return _update_manifest(task_id, status=STATUS_CANCELLED, error=None)
        usage = _manifest(task_id)["usage"]
        usage["text_model_calls"] += 0 if plan else 2
        _write_json(root / "storyboard.json", generated.model_dump())
        (root / "voiceover.txt").write_text(generated.full_voiceover, encoding="utf-8")
        _write_json(root / "output" / "publish.json", generated.publish.model_dump())
        if plan is None:
            refresh_news_candidates(task_id, plan=generated, data=data)
        return _update_manifest(
            task_id,
            status=STATUS_SCRIPT_REVIEW,
            usage=usage,
            scenes=[
                {"scene_id": scene.scene_id, "status": "pending", "image_file": None}
                for scene in generated.scenes
            ],
        )
    except Exception as exc:
        if cancel_event and cancel_event.is_set():
            return _update_manifest(task_id, status=STATUS_CANCELLED, error=None)
        _record_failure(task_id, STATUS_SCRIPT_GENERATING, exc)
        raise


def create_task(data: StoryboardInput, *, plan: StoryboardPlan | None = None) -> dict:
    task_id, root = _initialize_task(data)
    return _generate_initialized_task(task_id, root, data, plan=plan)


def submit_task(data: StoryboardInput) -> dict:
    """Submit storyboard generation in the background for an interruptible WebUI."""
    task_id, root = _initialize_task(data)
    cancel_event = threading.Event()
    with _generation_jobs_lock:
        _generation_jobs[task_id] = cancel_event

    def worker() -> None:
        try:
            _generate_initialized_task(
                task_id, root, data, cancel_event=cancel_event
            )
        except Exception:
            logger.exception(f"background storyboard generation failed: {task_id}")
        finally:
            with _generation_jobs_lock:
                _generation_jobs.pop(task_id, None)

    threading.Thread(
        target=worker, name=f"storyboard-{task_id[:8]}", daemon=True
    ).start()
    return _manifest(task_id)


def cancel_task(task_id: str) -> dict:
    with _generation_jobs_lock:
        cancel_event = _generation_jobs.get(task_id)
        if cancel_event:
            cancel_event.set()
    manifest = _manifest(task_id)
    if manifest.get("status") != STATUS_SCRIPT_GENERATING:
        raise TaskStateError(
            "task is not running", task_id=task_id, stage="cancel"
        )
    return _update_manifest(task_id, status=STATUS_CANCELLED, error=None)


def get_task(task_id: str) -> dict:
    root = _task_root(task_id)
    manifest = _manifest(task_id)
    if (root / "storyboard.json").is_file():
        manifest["storyboard"] = _read_json(root / "storyboard.json")
    if (root / "news_candidates.json").is_file():
        manifest["news_candidates"] = _read_json(root / "news_candidates.json")
    return manifest


def list_tasks(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent storyboard tasks for the WebUI history picker."""
    tasks_root = Path(utils.task_dir())
    if not tasks_root.is_dir():
        return []
    summaries: list[dict[str, Any]] = []
    for root in tasks_root.iterdir():
        if not root.is_dir() or not (root / "manifest.json").is_file():
            continue
        try:
            manifest = _read_json(root / "manifest.json")
            if manifest.get("generation_mode") != "storyboard_image":
                continue
            input_payload = (
                _read_json(root / "input.json")
                if (root / "input.json").is_file()
                else {}
            )
            storyboard_payload = (
                _read_json(root / "storyboard.json")
                if (root / "storyboard.json").is_file()
                else {}
            )
            summaries.append(
                {
                    "task_id": root.name,
                    "topic": input_payload.get("topic") or root.name,
                    "title": storyboard_payload.get("publish", {}).get("title", ""),
                    "status": manifest.get("status", STATUS_CREATED),
                    "updated_at": manifest.get("updated_at", ""),
                    "has_video": (root / "output" / "final_video.mp4").is_file(),
                }
            )
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(f"skip invalid storyboard history task: {root.name}, {exc}")
    summaries.sort(key=lambda item: item["updated_at"], reverse=True)
    return summaries[: max(1, min(int(limit), 100))]


def get_storyboard(task_id: str) -> StoryboardPlan:
    return StoryboardPlan.model_validate(
        _read_json(_task_root(task_id) / "storyboard.json")
    )


def save_storyboard(task_id: str, plan: StoryboardPlan) -> StoryboardPlan:
    root = _task_root(task_id)
    data = StoryboardInput.model_validate(_read_json(root / "input.json"))
    plan.normalize_image_prompts(
        aspect_ratio=data.aspect_ratio, image_style=data.image_style
    )
    _write_json(root / "storyboard.json", plan.model_dump())
    (root / "voiceover.txt").write_text(plan.full_voiceover, encoding="utf-8")
    _write_json(root / "output" / "publish.json", plan.publish.model_dump())
    _update_manifest(task_id, status=STATUS_SCRIPT_REVIEW, error=None)
    return plan


def revise_storyboard(task_id: str, instruction: str) -> StoryboardPlan:
    """Revise a review-stage storyboard through the configured LLM provider."""
    instruction = instruction.strip()
    if not instruction:
        raise ValueError("adjustment instruction cannot be empty")
    manifest = _manifest(task_id)
    if manifest.get("status") != STATUS_SCRIPT_REVIEW:
        raise TaskStateError(
            "storyboard can only be adjusted before images are confirmed",
            task_id=task_id,
            stage=manifest.get("status", STATUS_CREATED),
        )
    root = _task_root(task_id)
    data = StoryboardInput.model_validate(_read_json(root / "input.json"))
    current = get_storyboard(task_id)
    generated = _request_json(
        build_storyboard_revision_prompt(data, current, instruction),
        task_id=task_id,
        stage=STATUS_SCRIPT_REVIEW,
    )
    if not isinstance(generated, dict):
        raise StoryboardValidationError(
            "revised storyboard must be a JSON object",
            task_id=task_id,
            stage=STATUS_SCRIPT_REVIEW,
            retryable=True,
        )
    generated["scenes"] = _enforce_scene_ending(
        _normalize_generated_scenes(generated.get("scenes"))
    )
    generated.update(_visual_globals(generated, fallback=current))
    opening = _enforce_question_opening(
        data,
        {
            "opening_hook": generated.get("opening_hook", ""),
            "full_voiceover": generated.get("full_voiceover", ""),
        },
    )
    generated.update(_enforce_fixed_ending(opening))
    try:
        revised = StoryboardPlan.model_validate(generated)
    except ValidationError as exc:
        raise StoryboardValidationError(
            f"revised storyboard validation failed: {exc}",
            task_id=task_id,
            stage=STATUS_SCRIPT_REVIEW,
            retryable=True,
        ) from exc
    save_storyboard(task_id, revised)
    refresh_news_candidates(task_id, plan=revised, data=data)
    usage = _manifest(task_id)["usage"]
    usage["text_model_calls"] += 1
    _update_manifest(task_id, usage=usage, error=None)
    return revised


def _valid_cached_image(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.verify()
        return path.stat().st_size > 0
    except (OSError, UnidentifiedImageError):
        return False


def generate_images(
    task_id: str,
    *,
    provider: BaseImageProvider | None = None,
    force_regenerate: bool = False,
    scene_ids: set[int] | None = None,
) -> dict:
    root = _task_root(task_id)
    plan = get_storyboard(task_id)
    data = StoryboardInput.model_validate(_read_json(root / "input.json"))
    image_provider = provider or get_image_provider()
    provider_name = type(image_provider).__name__.removesuffix("ImageProvider").lower()
    manifest = _update_manifest(
        task_id,
        status=STATUS_IMAGES_GENERATING,
        image_provider=provider_name,
        error=None,
    )
    usage = manifest["usage"]
    scene_states = {item["scene_id"]: item for item in manifest.get("scenes", [])}
    try:
        for scene in plan.scenes:
            if scene_ids is not None and scene.scene_id not in scene_ids:
                continue
            if scene.image_source in ("title_card", "info_card"):
                continue  # the CTA ending and info cards are drawn locally, never generated
            target = root / "images" / f"scene_{scene.scene_id:03d}.png"
            if not force_regenerate and _valid_cached_image(target):
                usage["cache_hits"] += 1
            else:
                started = datetime.now(timezone.utc)
                logger.info(
                    f"generating image {scene.scene_id}/{len(plan.scenes)}: task_id={task_id}"
                )
                try:
                    image_provider.generate(
                        image_provider.prompt_for(scene, plan),
                        target,
                        negative_prompt=image_provider.negative_prompt_for(scene, plan),
                        aspect_ratio=data.aspect_ratio,
                    )
                except Exception as exc:
                    state = scene_states.setdefault(
                        scene.scene_id, {"scene_id": scene.scene_id}
                    )
                    state.update(status="failed", error=str(exc))
                    _update_manifest(
                        task_id, scenes=list(scene_states.values()), usage=usage
                    )
                    raise ImageGenerationError(
                        str(exc),
                        task_id=task_id,
                        scene_id=scene.scene_id,
                        stage=STATUS_IMAGES_GENERATING,
                        retryable=True,
                    ) from exc
                usage["image_generations"] += 1
                elapsed = (datetime.now(timezone.utc) - started).total_seconds()
                logger.info(f"image {scene.scene_id}/{len(plan.scenes)} done in {elapsed:.0f}s")
            scene.image_file = str(target.relative_to(root)).replace("\\", "/")
            scene.image_source = (
                "regenerated" if force_regenerate else "ai_generated"
            )
            state = scene_states.setdefault(scene.scene_id, {"scene_id": scene.scene_id})
            state.update(
                status="complete",
                image_file=scene.image_file,
                image_source=scene.image_source,
                error=None,
            )
            _write_json(root / "storyboard.json", plan.model_dump())
            _update_manifest(
                task_id, scenes=list(scene_states.values()), usage=usage
            )
        return _update_manifest(
            task_id,
            status=STATUS_IMAGES_REVIEW,
            scenes=list(scene_states.values()),
            usage=usage,
            error=None,
        )
    except Exception as exc:
        _record_failure(
            task_id,
            STATUS_IMAGES_GENERATING,
            exc,
            scene_id=getattr(exc, "scene_id", None),
        )
        raise


def prepare_title_cards(task_id: str) -> StoryboardPlan:
    """Draw the fixed CTA ending card and the number/comparison info cards."""
    plan = get_storyboard(task_id)
    root = _task_root(task_id)
    data = StoryboardInput.model_validate(_read_json(root / "input.json"))
    for scene in plan.scenes:
        if FIXED_VOICEOVER_ENDING in scene.voice_text:
            _make_ending_title_card(root, scene, data.aspect_ratio)
        elif scene.card is not None:
            _make_info_card(root, scene, data.aspect_ratio)
        elif scene.image_source == "info_card":  # the card was dropped: generate a picture
            (root / "images" / f"scene_{scene.scene_id:03d}.png").unlink(missing_ok=True)
            scene.image_file, scene.image_source = None, None
    _write_json(root / "storyboard.json", plan.model_dump())
    return plan


def _card_backdrop(root: Path, scene_id: int, size: tuple[int, int]) -> Image.Image:
    """Blurred, darkened neighbouring shot (or plain dark) behind a drawn card."""
    width, height = size
    image = Image.new("RGB", (width, height), (18, 20, 24))
    for neighbour in (scene_id - 1, scene_id + 1):
        path = root / "images" / f"scene_{neighbour:03d}.png"
        if not _valid_cached_image(path):
            continue
        with Image.open(path) as source:
            backdrop = source.convert("RGB")
        scale = max(width / backdrop.width, height / backdrop.height)
        backdrop = backdrop.resize((round(backdrop.width * scale), round(backdrop.height * scale)))
        left, top = (backdrop.width - width) // 2, (backdrop.height - height) // 2
        backdrop = backdrop.crop((left, top, left + width, top + height))
        backdrop = backdrop.filter(ImageFilter.GaussianBlur(radius=width // 40))
        return Image.blend(image, backdrop, 0.35)
    return image


def _fit_font(draw: ImageDraw.ImageDraw, text: str, font_path: Path, size: int, max_width: float):
    """Largest font up to ``size`` that keeps ``text`` within ``max_width``."""
    while True:
        try:
            font = ImageFont.truetype(str(font_path), size)
        except OSError:
            return ImageFont.load_default()
        if draw.textlength(text, font=font) <= max_width or size <= 28:
            return font
        size -= 4


def _make_info_card(root: Path, scene, aspect_ratio: str) -> Path:
    """Draw a number card (one big figure) or a comparison card (two sides)."""
    width, height = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}[aspect_ratio]
    card = scene.card
    image = _card_backdrop(root, scene.scene_id, (width, height))
    draw = ImageDraw.Draw(image, "RGBA")
    font_path = Path(utils.font_dir()) / "STHeitiMedium.ttc"
    max_text = width * 0.82
    panel = (round(width * 0.06), round(height * 0.24), round(width * 0.94), round(height * 0.72))
    draw.rounded_rectangle(panel, radius=width // 24, fill=(0, 0, 0, 165))

    def centered(text: str, y: int, font, fill) -> int:
        box = draw.textbbox((0, 0), text, font=font)
        draw.text(((width - (box[2] - box[0])) // 2 - box[0], y - box[1]), text, font=font, fill=fill)
        return y + box[3] - box[1]

    accent = (255, 214, 102)
    y = panel[1] + round(height * 0.04)
    y = centered(card.title, y, _fit_font(draw, card.title, font_path, width // 12, max_text), "white")
    if card.kind == "number":
        value_font = _fit_font(draw, card.value, font_path, width // 5, max_text)
        value_box = draw.textbbox((0, 0), card.value, font=value_font)
        y = (panel[1] + panel[3]) // 2 - (value_box[3] - value_box[1]) // 2
        centered(card.value, y, value_font, accent)
    else:
        # Two rows rather than two narrow columns: a 9:16 frame is too narrow.
        rows = [card.left, card.right]
        row_font = _fit_font(draw, max(rows, key=len), font_path, width // 11, max_text)
        middle = (panel[1] + panel[3]) // 2
        gap = height // 22
        row_h = draw.textbbox((0, 0), "国", font=row_font)[3]
        centered(rows[0], middle - gap - row_h, row_font, accent)
        draw.line((width * 0.3, middle, width * 0.7, middle), fill=(255, 255, 255, 120), width=3)
        centered(rows[1], middle + gap, row_font, (180, 220, 255))
    if card.note:
        note_font = _fit_font(draw, card.note, font_path, width // 26, max_text)
        note_y = panel[3] - round(height * 0.04) - (draw.textbbox((0, 0), card.note, font=note_font)[3])
        centered(card.note, note_y, note_font, (210, 210, 210))
    target = root / "images" / f"scene_{scene.scene_id:03d}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, "PNG")
    scene.image_file = str(target.relative_to(root)).replace("\\", "/")
    scene.image_source = "info_card"
    scene.motion = "static"
    return target


def self_check_storyboard(task_id: str) -> list[str]:
    """One LLM pass that fixes picture/voice contradictions and unsupported claims
    before any image is drawn. Returns a short note per fixed scene."""
    root = _task_root(task_id)
    plan = get_storyboard(task_id)
    data = StoryboardInput.model_validate(_read_json(root / "input.json"))
    result = _request_json(build_storyboard_check_prompt(data, plan), task_id=task_id, stage="self_check")
    issues = result.get("issues") if isinstance(result, dict) else None
    if not isinstance(issues, list):
        return []
    scenes = {scene.scene_id: scene for scene in plan.scenes}
    last_id = plan.scenes[-1].scene_id
    notes: list[str] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        scene = scenes.get(issue.get("scene_id"))
        if scene is None:
            continue
        changed = []
        prompt = str(issue.get("sd_prompt") or "").strip()[:600]
        if prompt and prompt != scene.sd_prompt:
            scene.sd_prompt = prompt
            changed.append("画面")
            stale = root / "images" / f"scene_{scene.scene_id:03d}.png"
            if scene.image_source not in ("title_card", "info_card") and stale.is_file():
                stale.unlink()  # the picture no longer matches its prompt
                scene.image_file, scene.image_source = None, None
        visual = str(issue.get("key_visual") or "").strip()[:200]
        if visual:
            scene.key_visual = visual
        caption = str(issue.get("screen_text") or "").strip()
        if caption and caption != scene.screen_text:
            scene.screen_text = _shorten_screen_text(caption)
            changed.append("标题")
        line = str(issue.get("voice_text") or "").strip()
        if (
            line
            and line != scene.voice_text
            and scene.scene_id not in (1, last_id)
            and plan.full_voiceover.count(scene.voice_text) == 1
        ):
            plan.full_voiceover = plan.full_voiceover.replace(scene.voice_text, line)
            scene.voice_text = line
            changed.append("口播")
        if issue.get("drop_card") and scene.card is not None:
            scene.card = None
            changed.append("信息卡")
        if changed:
            notes.append(f"镜头{scene.scene_id}改了{'/'.join(changed)}：{str(issue.get('problem') or '')[:60]}")
    if notes:
        if any("口播" in note for note in notes):  # cached voice no longer matches the script
            for relative in ("audio/full_voice.mp3", "subtitles/final.srt"):
                (root / relative).unlink(missing_ok=True)
        _write_json(root / "storyboard.json", plan.model_dump())
        (root / "voiceover.txt").write_text(plan.full_voiceover, encoding="utf-8")
        logger.info("self check: " + "; ".join(notes))
    return notes


def prepare_manual_images(task_id: str) -> dict:
    """Move a reviewed script to image review without calling any image API."""
    plan = prepare_title_cards(task_id)
    root = _task_root(task_id)
    manifest = _manifest(task_id)
    existing = {
        item["scene_id"]: item for item in manifest.get("scenes", [])
    }
    scene_states = []
    prompt_sections = []
    for scene in plan.scenes:
        state = existing.get(scene.scene_id, {"scene_id": scene.scene_id})
        image_ready = bool(scene.image_file) and _valid_cached_image(
            root / scene.image_file
        )
        state.update(
            status="complete" if image_ready else "awaiting_upload",
            image_file=scene.image_file if image_ready else None,
            image_source=scene.image_source if image_ready else None,
            image_prompt=scene.image_prompt,
            error=None,
        )
        scene_states.append(state)
        if scene.image_source != "title_card":
            prompt_sections.append(
                f"镜头 {scene.scene_id:03d}\n"
                f"口播：{scene.voice_text}\n"
                f"生图提示词：{scene.image_prompt}"
            )
    prompt_file = root / "image-prompts.txt"
    prompt_file.write_text("\n\n".join(prompt_sections), encoding="utf-8")
    return _update_manifest(
        task_id,
        status=STATUS_IMAGES_REVIEW,
        image_provider="manual",
        image_prompts="image-prompts.txt",
        scenes=scene_states,
        error=None,
    )


def _make_ending_title_card(root: Path, scene, aspect_ratio: str) -> Path:
    """Create the fixed CTA ending as a black, static text card."""
    width, height = {
        "9:16": (1080, 1920),
        "16:9": (1920, 1080),
        "1:1": (1080, 1080),
    }[aspect_ratio]
    image = Image.new("RGB", (width, height), "black")
    previous = root / "images" / f"scene_{scene.scene_id - 1:03d}.png"
    if _valid_cached_image(previous):
        # Blurred, darkened last shot behind the CTA instead of a flat black card.
        with Image.open(previous) as source:
            backdrop = source.convert("RGB")
        scale = max(width / backdrop.width, height / backdrop.height)
        backdrop = backdrop.resize((round(backdrop.width * scale), round(backdrop.height * scale)))
        left, top = (backdrop.width - width) // 2, (backdrop.height - height) // 2
        backdrop = backdrop.crop((left, top, left + width, top + height))
        backdrop = backdrop.filter(ImageFilter.GaussianBlur(radius=width // 40))
        image = Image.blend(image, backdrop, 0.35)
    draw = ImageDraw.Draw(image)
    font_path = Path(utils.font_dir()) / "STHeitiMedium.ttc"
    try:
        headline_font = ImageFont.truetype(str(font_path), max(80, width // 7))
        detail_font = ImageFont.truetype(str(font_path), max(54, width // 12))
    except OSError:
        headline_font = detail_font = ImageFont.load_default()
    lines = [("关注我", headline_font), ("带你了解更多世界真相", detail_font)]
    gap = max(42, height // 27)
    boxes = [draw.textbbox((0, 0), text, font=font) for text, font in lines]
    heights = [box[3] - box[1] for box in boxes]
    y = (height - sum(heights) - gap) // 2
    for (text, font), box, line_height in zip(lines, boxes, heights):
        text_width = box[2] - box[0]
        draw.text(
            ((width - text_width) // 2, y),
            text,
            font=font,
            fill="white",
        )
        y += line_height + gap
    target = root / "images" / f"scene_{scene.scene_id:03d}.png"
    image.save(target, "PNG")
    scene.image_file = str(target.relative_to(root)).replace("\\", "/")
    scene.image_source = "title_card"
    scene.motion = "static"
    scene.screen_text = "关注我｜带你了解更多世界真相"
    return target


def regenerate_image(
    task_id: str,
    scene_id: int,
    *,
    image_prompt: str | None = None,
    provider: BaseImageProvider | None = None,
) -> dict:
    plan = get_storyboard(task_id)
    scene = next((item for item in plan.scenes if item.scene_id == scene_id), None)
    if scene is None:
        raise TaskStateError(
            "scene not found", task_id=task_id, scene_id=scene_id, stage="images_review"
        )
    if image_prompt:
        scene.image_prompt = image_prompt
        save_storyboard(task_id, plan)
    return generate_images(
        task_id,
        provider=provider,
        force_regenerate=True,
        scene_ids={scene_id},
    )


def replace_scene_image(
    task_id: str, scene_id: int, source: Path, *, original_name: str
) -> dict:
    root = _task_root(task_id)
    plan = get_storyboard(task_id)
    scene = next((item for item in plan.scenes if item.scene_id == scene_id), None)
    if scene is None:
        raise TaskStateError("scene not found", task_id=task_id, scene_id=scene_id)
    suffix = Path(original_name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ValueError("upload must be PNG, JPG, JPEG, or WEBP")
    if source.stat().st_size > MAX_UPLOAD_BYTES:
        raise ValueError("uploaded image exceeds 20 MB")
    try:
        with Image.open(source) as image:
            image.verify()
        with Image.open(source) as image:
            converted = image.convert("RGB")
            target = root / "images" / f"scene_{scene_id:03d}.png"
            converted.save(target, "PNG")
            original = root / "uploads" / f"scene_{scene_id:03d}_original{suffix}"
            shutil.copy2(source, original)
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("uploaded file is not a valid image") from exc
    scene.image_file = str(target.relative_to(root)).replace("\\", "/")
    scene.image_source = "uploaded"
    _write_json(root / "storyboard.json", plan.model_dump())
    manifest = _manifest(task_id)
    for state in manifest.get("scenes", []):
        if state["scene_id"] == scene_id:
            state.update(
                status="complete",
                image_file=scene.image_file,
                image_source="uploaded",
                error=None,
            )
    return _update_manifest(
        task_id, status=STATUS_IMAGES_REVIEW, scenes=manifest["scenes"], error=None
    )


def search_real_images(task_id: str, scene_id: int, query: str) -> list[dict[str, str]]:
    plan = get_storyboard(task_id)
    if not any(scene.scene_id == scene_id for scene in plan.scenes):
        raise TaskStateError("scene not found", task_id=task_id, scene_id=scene_id)
    return search_news_images(query)


def refresh_news_candidates(
    task_id: str,
    *,
    plan: StoryboardPlan | None = None,
    data: StoryboardInput | None = None,
) -> dict[str, Any]:
    """Search the overall topic for related news images without auto-selecting."""
    root = _task_root(task_id)
    current_data = data or StoryboardInput.model_validate(
        _read_json(root / "input.json")
    )
    query = current_data.topic.strip()
    try:
        candidates = search_topic_news_images(query, limit=6)
    except Exception as exc:
        logger.warning(f"topic news search failed: task_id={task_id}, {exc}")
        candidates = []
    results: dict[str, Any] = {"query": query, "candidates": candidates}
    _write_json(root / "news_candidates.json", results)
    return results


def import_real_image(
    task_id: str,
    scene_id: int,
    *,
    image_url: str,
    source_page: str = "",
    title: str = "",
    author: str = "",
    license_name: str = "",
) -> dict:
    root = _task_root(task_id)
    plan = get_storyboard(task_id)
    scene = next((item for item in plan.scenes if item.scene_id == scene_id), None)
    if scene is None:
        raise TaskStateError("scene not found", task_id=task_id, scene_id=scene_id)
    fd, temporary_name = tempfile.mkstemp(prefix=".search-preview-", dir=root / "uploads")
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        download_search_preview(image_url, temporary, max_bytes=MAX_UPLOAD_BYTES)
        with Image.open(temporary) as image:
            converted = image.convert("RGB")
            target = root / "images" / f"scene_{scene_id:03d}.png"
            converted.save(target, "PNG")
            original_format = (image.format or "img").lower()
        original = root / "uploads" / f"scene_{scene_id:03d}_search.{original_format}"
        shutil.copy2(temporary, original)
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("downloaded file is not a valid image") from exc
    finally:
        temporary.unlink(missing_ok=True)
    scene.image_file = str(target.relative_to(root)).replace("\\", "/")
    scene.image_source = "searched_real"
    _write_json(root / "storyboard.json", plan.model_dump())
    manifest = _manifest(task_id)
    for state in manifest.get("scenes", []):
        if state["scene_id"] == scene_id:
            state.update(
                status="complete",
                image_file=scene.image_file,
                image_source="searched_real",
                real_image={
                    "image_url": image_url,
                    "source_page": source_page,
                    "title": title,
                    "author": author,
                    "license": license_name,
                },
                error=None,
            )
    next_status = (
        STATUS_SCRIPT_REVIEW
        if manifest.get("status") == STATUS_SCRIPT_REVIEW
        else STATUS_IMAGES_REVIEW
    )
    return _update_manifest(
        task_id, status=next_status, scenes=manifest["scenes"], error=None
    )


def _render_scene_clip(
    image_path: Path,
    output_path: Path,
    *,
    duration: float,
    aspect_ratio: str,
    motion: str,
) -> None:
    width, height = {
        "9:16": (1080, 1920),
        "16:9": (1920, 1080),
        "1:1": (1080, 1080),
    }[aspect_ratio]
    filters = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height}"
    )
    if motion in {"pan_left", "pan_right"}:
        work_width, work_height = width * 2, height * 2
        canvas_width = round(work_width * 1.12 / 2) * 2
        canvas_height = round(work_height * 1.12 / 2) * 2
        progress = f"(1-cos(PI*t/{duration:.6f}))/2"
        x = (
            f"(in_w-out_w)*(1-{progress})"
            if motion == "pan_left"
            else f"(in_w-out_w)*{progress}"
        )
        filters = (
            f"scale={canvas_width}:{canvas_height}:"
            "force_original_aspect_ratio=increase,"
            f"crop={canvas_width}:{canvas_height},"
            f"crop={work_width}:{work_height}:x='{x}':y='(in_h-out_h)/2',"
            f"scale={width}:{height}:flags=lanczos"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        utils.get_ffmpeg_binary(),
        "-y",
        "-loop",
        "1",
        "-i",
        str(image_path),
        "-vf",
        filters,
        "-t",
        f"{duration:.3f}",
        "-r",
        "30",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(output_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0 or not output_path.is_file():
        raise SceneRenderError(
            f"FFmpeg scene render failed: {result.stderr[-1000:]}",
            stage=STATUS_RENDERING,
            retryable=True,
        )


def _concat_clips(clips: list[Path], output: Path) -> None:
    list_file = output.parent / "clips.txt"
    list_file.write_text(
        "\n".join(f"file '{path.as_posix().replace(chr(39), chr(39) * 2)}'" for path in clips),
        encoding="utf-8",
    )
    command = [
        utils.get_ffmpeg_binary(),
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_file),
        "-c",
        "copy",
        str(output),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SceneRenderError(
            f"FFmpeg clip concatenation failed: {result.stderr[-1000:]}",
            stage=STATUS_RENDERING,
            retryable=True,
        )


def _pick_bgm(choice: str | None, task_id: str) -> Path | None:
    """Resolve the background music choice; same task always gets the same song."""
    choice = (choice or "").strip()
    if not choice:
        return None
    try:
        if choice == "random":
            songs = bgm.list_bgm_files()
            if not songs:
                return None
            return Path(songs[int(task_id.replace("-", "")[:8], 16) % len(songs)])
        return Path(bgm.resolve_bgm_file(choice))
    except (OSError, ValueError) as exc:
        logger.warning(f"background music skipped: {choice!r}, {exc}")
        return None


def _compose_storyboard_video(
    video_path: Path,
    audio_path: Path,
    subtitle_path: Path | None,
    output_path: Path,
    *,
    expected_resolution: tuple[int, int],
    bgm_path: Path | None = None,
    bgm_volume: float = 0.0,
    preset: str = "ultrafast",
    crf: int | None = None,
    subtitle_font_size: int = 12,
) -> None:
    """Burn subtitles and mux audio with FFmpeg using bounded server resources."""
    partial_output = output_path.with_name(
        f".{output_path.stem}.partial{output_path.suffix}"
    )
    command = [
        utils.get_ffmpeg_binary(),
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
    ]
    use_bgm = bool(bgm_path and bgm_path.is_file() and bgm_volume > 0)
    if use_bgm:
        command.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
    video_filter = "null"
    if subtitle_path and subtitle_path.is_file():
        escaped_subtitle = (
            subtitle_path.resolve().as_posix().replace(":", r"\:").replace("'", r"\'")
        )
        if subtitle_path.suffix.lower() == ".ass":  # styled in output pixels already
            video_filter = f"subtitles='{escaped_subtitle}'"
        else:
            outline = 1.5 if subtitle_font_size <= 12 else 2.2
            force_style = (
                f"FontName=Noto Sans CJK SC,FontSize={subtitle_font_size},"
                "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                f"BorderStyle=1,Outline={outline},Shadow=0,Alignment=2,MarginV=55"
            )
            video_filter = f"subtitles='{escaped_subtitle}':force_style='{force_style}'"
    audio_filter = "[1:a]anull[aout]"
    if use_bgm:
        # amix halves each input, so double the sum: voice stays at full level.
        audio_filter = (
            f"[2:a]volume={bgm_volume:.3f},afade=t=in:d=1.5[bgm];"
            "[1:a][bgm]amix=inputs=2:duration=first:dropout_transition=0,volume=2[aout]"
        )
    command.extend(
        [
            "-filter_complex",
            f"[0:v]{video_filter}[vout];{audio_filter}",
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            *(["-crf", str(crf)] if crf is not None else []),
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(partial_output),
        ]
    )
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if (
        result.returncode != 0
        or not partial_output.is_file()
        or partial_output.stat().st_size < 1024
    ):
        raise SceneRenderError(
            f"FFmpeg final composition failed: {result.stderr[-1500:]}",
            stage=STATUS_RENDERING,
            retryable=True,
        )
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise SceneRenderError(
            "ffprobe is required to validate the final video",
            stage=STATUS_RENDERING,
            retryable=False,
        )
    probe = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height",
            "-of",
            "json",
            str(partial_output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        streams = json.loads(probe.stdout).get("streams", [])
        video_stream = next(
            item for item in streams if item.get("codec_type") == "video"
        )
        has_audio = any(item.get("codec_type") == "audio" for item in streams)
    except (json.JSONDecodeError, StopIteration, TypeError) as exc:
        raise SceneRenderError(
            "final video stream validation failed",
            stage=STATUS_RENDERING,
            retryable=True,
        ) from exc
    actual_resolution = (video_stream.get("width"), video_stream.get("height"))
    if probe.returncode != 0 or not has_audio or actual_resolution != expected_resolution:
        raise SceneRenderError(
            "final video must contain valid audio/video streams at "
            f"{expected_resolution[0]}x{expected_resolution[1]}; got {actual_resolution}",
            stage=STATUS_RENDERING,
            retryable=True,
        )
    os.replace(partial_output, output_path)


def _valid_subtitle_file(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return "-->" in text and any(char.strip() for char in text)


def _parse_srt_time(value: str) -> float:
    hours, minutes, remainder = value.strip().replace(".", ",").split(":")
    seconds, milliseconds = remainder.split(",")
    return (
        int(hours) * 3600
        + int(minutes) * 60
        + int(seconds)
        + int(milliseconds) / 1000
    )


def _wrap_subtitle_file(
    path: Path, *, chars_per_line: int = 14, max_lines: int = 2
) -> None:
    """Wrap long Chinese SRT cues and split overflow into timed two-line cues."""
    content = path.read_text(encoding="utf-8-sig")
    entries: list[tuple[float, float, str]] = []
    for block in re.split(r"\r?\n\s*\r?\n", content.strip()):
        lines = block.splitlines()
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), -1)
        if timing_index < 0:
            continue
        start_text, end_text = lines[timing_index].split("-->", 1)
        text = "".join(line.strip() for line in lines[timing_index + 1 :]).strip()
        text = text.replace("警察", "JC")
        if text:
            entries.append((_parse_srt_time(start_text), _parse_srt_time(end_text), text))

    cue_limit = chars_per_line * max_lines
    output: list[str] = []
    cue_index = 1
    for start, end, text in entries:
        chunks = [text[i : i + cue_limit] for i in range(0, len(text), cue_limit)]
        total_chars = sum(len(chunk) for chunk in chunks)
        elapsed = start
        for chunk_index, chunk in enumerate(chunks):
            chunk_end = (
                end
                if chunk_index == len(chunks) - 1
                else elapsed + (end - start) * len(chunk) / total_chars
            )
            wrapped = "\n".join(
                chunk[i : i + chars_per_line]
                for i in range(0, len(chunk), chars_per_line)
            )
            output.append(
                utils.text_to_srt(cue_index, wrapped, elapsed, chunk_end).strip()
            )
            cue_index += 1
            elapsed = chunk_end
    if output:
        path.write_text("\n\n".join(output) + "\n", encoding="utf-8")


_LINE_END_PUNCT = "，。、；：,.;:"
_PUNCT = "，。！？、；：,.!?;:…”’）》"
_OPENERS = "“‘（《"
# A line may end after these function words without splitting a word in two.
_BREAK_AFTER = set("的了在和与是就都也还把被让给从到对要会能但而或及等着过吗呢吧又却才")
# Common words a line must not split (no word segmenter on the server).
_KEEP_WORDS = (
    "为什么", "为啥", "什么", "怎么", "为何", "因为", "所以", "但是", "而且", "不是", "就是",
    "还是", "可以", "没有", "已经", "一个", "这个", "那个", "我们", "他们", "你们", "自己",
    "现在", "时候", "大约", "左右", "以上", "以下", "百分之", "欧洲", "德国", "荷兰", "法国",
    "英国", "瑞士", "比利时", "西班牙", "意大利", "巴黎", "柏林", "火车", "晚点", "准点",
    "超市", "商店", "房租", "工资", "医生", "政府", "城市", "国家", "外卖", "快递", "银行",
    # cities and topic words that come up in the daily list
    "巴塞罗那", "阿姆斯特丹", "鹿特丹", "乌得勒支", "马斯特里赫特", "慕尼黑", "汉堡", "法兰克福",
    "科隆", "杜塞尔多夫", "伦敦", "罗马", "米兰", "维也纳", "布鲁塞尔", "斯德哥尔摩", "哥本哈根",
    "马德里", "里斯本", "雅典", "苏黎世", "日内瓦", "自行车", "游客", "养老金", "无家可归",
    "火车站", "公共交通", "空调", "现金", "网速", "租房", "居留", "电费", "暖气", "厕所", "机场",
    "铁路", "罢工", "电梯", "手机", "餐厅", "移动支付", "药店", "宿舍", "票价", "理发",
    "基础设施", "年轻人", "老龄化", "最低工资", "税后", "社保", "家庭医生", "专科",
)
# A new line reads naturally when it starts with a question word.
_QUESTION_WORDS = ("为什么", "为啥", "怎么", "为何")


def _units(text: str) -> float:
    """Rendered width in em: CJK and full-width marks are 1, ASCII about half."""
    return sum(0.55 if char.isascii() else 1.0 for char in text)


def _break_cost(text: str, index: int) -> float | None:
    """Cost of starting a new line at text[index]; None where a break is not allowed."""
    before, after = text[index - 1], text[index]
    if before.isascii() and before.isalnum() and after.isascii() and after.isalnum():
        return None  # inside a number or a Latin word
    if before.isdigit() or after in _PUNCT or before in _OPENERS:
        return None  # keep "1700欧", "3天", closing marks and opening quotes attached
    for word in _KEEP_WORDS:
        start = text.find(word, max(0, index - len(word) + 1))
        if 0 <= start < index < start + len(word):
            return None
    if before in _PUNCT:
        return 0.0
    if text.startswith(_QUESTION_WORDS, index):
        return 0.3
    if before in _BREAK_AFTER:
        return 0.6
    return 1.5


def _split_text(text: str, max_units: float) -> list[str]:
    """Split into the fewest pieces of at most ``max_units`` width, balanced and
    preferring punctuation and function words as break points."""
    text = text.strip()
    total = _units(text)
    if total <= max_units or len(text) < 2:
        return [text] if text else []
    count = math.ceil(total / max_units)
    offsets = [0.0]
    for char in text:
        offsets.append(offsets[-1] + _units(char))
    cuts: list[int] = []
    for k in range(1, count):
        target = total * k / count
        best, best_score = None, None
        for index in range(max(cuts[-1] + 1 if cuts else 1, 1), len(text)):
            cost = _break_cost(text, index)
            if cost is None:
                continue
            score = abs(offsets[index] - target) + cost * 1.5
            if best_score is None or score < best_score:
                best, best_score = index, score
        if best is not None:
            cuts.append(best)
    if not cuts:
        return [text]  # nothing breakable (one long number): better wide than garbled
    pieces = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)])]
    result: list[str] = []
    for piece in pieces:
        piece = piece.strip()
        if _units(piece) > max_units and len(pieces) > 1:
            result.extend(_split_text(piece, max_units))
        elif piece:
            result.append(piece)
    return result


def _read_srt(path: Path) -> list[tuple[float, float, str]]:
    entries = []
    for block in re.split(r"\r?\n\s*\r?\n", path.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        timing = next((i for i, line in enumerate(lines) if "-->" in line), -1)
        if timing < 0:
            continue
        start_text, end_text = lines[timing].split("-->", 1)
        text = "".join(line.strip() for line in lines[timing + 1 :]).strip().replace("警察", "JC")
        if text:
            entries.append((_parse_srt_time(start_text), _parse_srt_time(end_text), text))
    return entries


def _ass_time(seconds: float) -> str:
    centis = max(0, round(seconds * 100))
    return f"{centis // 360000}:{centis // 6000 % 60:02d}:{centis // 100 % 60:02d}.{centis % 100:02d}"


def subtitle_events(
    entries: list[tuple[float, float, str]], max_line: float
) -> list[tuple[float, float, list[str]]]:
    """Cues as on-screen events of at most two lines; longer cues become several
    events, each timed by its share of the text."""
    events = []
    for start, end, text in entries:
        pieces = _split_text(text, 2 * max_line)
        weights = [max(_units(piece), 1.0) for piece in pieces]
        elapsed = start
        for index, (piece, weight) in enumerate(zip(pieces, weights)):
            piece_end = end if index == len(pieces) - 1 else elapsed + (end - start) * weight / sum(weights)
            lines = [line.rstrip(_LINE_END_PUNCT) for line in _split_text(piece, max_line)]
            lines = [line for line in lines if line]
            if lines:
                events.append((elapsed, piece_end, lines))
            elapsed = piece_end
    return events


def write_ass_subtitles(
    srt: Path,
    ass: Path,
    *,
    size: tuple[int, int],
    settings: dict,
    skip_after: float | None = None,
    skip_text: str = "",
) -> int:
    """Burn-in subtitles laid out in real output pixels.

    The SRT + force_style route let libass scale the font from a 384x288 canvas,
    so a "14 characters per line" rule still overflowed a 1080-wide frame. Here
    the canvas is the output size, lines are measured against the usable width,
    and cues that repeat the ending card's text (``skip_text`` after
    ``skip_after`` seconds) are dropped. Returns the number of events written.
    """
    width, height = size
    # subtitle_px is the drawn size of one CJK character. libass sizes fonts by
    # line height (ascent + descent), which for Noto Sans CJK is ~1.45 em, so
    # the ASS Fontsize is scaled up to get characters that size on screen.
    glyph_px = float(settings.get("subtitle_px", 68))
    font_size = round(glyph_px * float(settings.get("subtitle_font_scale", 1.45)))
    outline = float(settings.get("subtitle_outline", 5))
    side = float(settings.get("subtitle_side_margin", 0.06))
    bottom = float(settings.get("subtitle_bottom_margin", 0.19))
    max_line = max(4.0, (width * (1 - 2 * side) - 2 * outline) / glyph_px)
    skip = _spoken_chars(skip_text)
    entries = [
        (start, end, text)
        for start, end, text in _read_srt(srt)
        if not (
            skip_after is not None
            and start >= skip_after - 0.5
            and _spoken_chars(text)
            and _spoken_chars(text) in skip
        )
    ]
    margin = round(width * side)
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{settings.get('subtitle_font', 'Noto Sans CJK SC')},{font_size},"
        "&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,"
        f"{outline:g},1,2,{margin},{margin},{round(height * bottom)},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    for start, end, text_lines in subtitle_events(entries, max_line):
        body = r"\N".join(line.replace("\\", "＼").replace("{", "（").replace("}", "）") for line in text_lines)
        lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{body}")
    ass.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


_SPOKEN = re.compile(r"[\w]", re.UNICODE)


def _spoken_chars(text: str) -> str:
    """Letters/digits/CJK only, so script text and subtitle text line up."""
    return "".join(_SPOKEN.findall(text.replace("警察", "JC")))


def _scene_durations_from_subtitles(
    plan: StoryboardPlan, subtitle_file: Path, audio_duration: float, *, lead: float = 0.15
) -> list[float] | None:
    """Shot lengths that cut exactly where the voice reaches each scene's text.

    Character-share estimates drift by a second or more over a minute; the
    subtitle cues carry real timings, so each cut is placed just before the
    first spoken character of the next scene. Returns None if the subtitles do
    not match the script closely enough to trust.
    """
    if not _valid_subtitle_file(subtitle_file):
        return None
    times: list[float] = []  # start time of every spoken character
    for block in re.split(r"\r?\n\s*\r?\n", subtitle_file.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        timing = next((i for i, line in enumerate(lines) if "-->" in line), -1)
        if timing < 0:
            continue
        start_text, end_text = lines[timing].split("-->", 1)
        start, end = _parse_srt_time(start_text), _parse_srt_time(end_text)
        chars = _spoken_chars("".join(lines[timing + 1 :]))
        for index in range(len(chars)):
            times.append(start + (end - start) * index / max(len(chars), 1))
    counts = [len(_spoken_chars(scene.voice_text)) for scene in plan.scenes]
    total = sum(counts)
    if not times or not total or abs(len(times) - total) > 0.1 * total:
        return None
    scale = len(times) / total  # absorb small differences between script and TTS text
    cuts = []
    cumulative = 0
    for count in counts[:-1]:
        cumulative += count
        index = min(len(times) - 1, round(cumulative * scale))
        cuts.append(max(0.0, times[index] - lead))
    edges = [0.0, *cuts, audio_duration]
    durations = [max(0.25, b - a) for a, b in zip(edges, edges[1:])]
    if any(b < a for a, b in zip(edges, edges[1:])):
        return None
    return durations


def _cover_scene(root: Path, plan: StoryboardPlan):
    """The shot the script picked for the cover, else the earliest of the
    sharpest pictures (remote worker images beat low-resolution fallback ones); never a
    drawn card or the ending."""
    pictures = [
        scene for scene in plan.scenes
        if scene.image_file
        and scene.image_source not in ("title_card", "info_card")
        and _valid_cached_image(root / scene.image_file)
    ]
    chosen = next((s for s in pictures if s.scene_id == plan.cover_scene), None)
    if chosen or not pictures:
        return chosen or plan.scenes[0]

    def pixels(scene) -> int:
        with Image.open(root / scene.image_file) as image:
            return image.width * image.height

    best = max(pixels(scene) for scene in pictures)
    return next(scene for scene in pictures if pixels(scene) == best)


def _make_cover(root: Path, plan: StoryboardPlan, aspect_ratio: str) -> Path:
    """Cover image: the chosen shot with the title written across the middle.

    Writes output/cover.png, a clean copy without text, and a small cover.jpg
    for the phone push.
    """
    scene = _cover_scene(root, plan)
    return make_cover_image(
        root / (scene.image_file or ""),
        plan.publish.title or plan.cover_text,
        root / "output" / "cover.png",
        aspect_ratio,
    )


def make_cover_image(source: Path, title: str, output: Path, aspect_ratio: str) -> Path:
    """``source`` cropped to the frame with ``title`` across the middle on a soft dark band.

    Writes ``output`` (PNG), a clean copy without text next to it, and a small JPG
    for the phone push. Shared by the storyboard and the animated (motion) pipeline.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    clean = output.with_name(f"{output.stem}-clean.png")
    width, height = {
        "9:16": (1080, 1920),
        "16:9": (1920, 1080),
        "1:1": (1080, 1080),
    }[aspect_ratio]
    with Image.open(source) as opened:
        image = opened.convert("RGB")
    scale = max(width / image.width, height / image.height)
    image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
    left = (image.width - width) // 2
    top = (image.height - height) // 2
    image = image.crop((left, top, left + width, top + height))
    image.save(clean, "PNG")

    text = title.strip()
    font_path = Path(utils.font_dir()) / "STHeitiMedium.ttc"
    max_width = width * 0.86
    # Fewest lines first (a slightly smaller title reads better than one split
    # mid-word), then the largest size that fits; three lines only for long titles.
    chosen = None
    for max_lines, min_size in ((1, width // 12), (2, width // 15), (3, width // 22)):
        for size in range(width // 9, min_size - 1, -4):
            lines = _split_text(text, max_width / size)
            if len(lines) <= max_lines and all(_units(line) <= max_width / size for line in lines):
                chosen = (size, lines)
                break
        if chosen:
            break
    size, lines = chosen or (width // 22, _split_text(text, max_width / (width // 22)))
    try:
        font = ImageFont.truetype(str(font_path), size)
    except OSError:
        font = ImageFont.load_default()
    rendered = "\n".join(lines)
    spacing = size // 4
    draw = ImageDraw.Draw(image, "RGBA")
    stroke = max(3, size // 22)
    box = draw.multiline_textbbox((0, 0), rendered, font=font, spacing=spacing, stroke_width=stroke, align="center")
    text_w, text_h = box[2] - box[0], box[3] - box[1]
    # A soft dark band across the middle keeps the title readable on any picture.
    band_top = (height - text_h) // 2 - size
    band_bottom = (height + text_h) // 2 + size
    band = Image.new("L", (1, band_bottom - band_top))
    for y in range(band.height):
        edge = min(y, band.height - 1 - y) / max(size * 0.5, 1)
        band.putpixel((0, y), round(170 * min(1.0, edge)))
    image.paste((0, 0, 0), (0, band_top, width, band_bottom), band.resize((width, band.height)))
    draw = ImageDraw.Draw(image, "RGBA")
    draw.multiline_text(
        ((width - text_w) // 2 - box[0], (height - text_h) // 2 - box[1]),
        rendered,
        font=font,
        fill=(255, 255, 255),
        stroke_width=stroke,
        stroke_fill=(0, 0, 0),
        spacing=spacing,
        align="center",
    )
    image.save(output, "PNG")
    image.save(output.with_suffix(".jpg"), "JPEG", quality=85)
    return output


def render_task(
    task_id: str,
    *,
    voice_name: str = "zh-CN-YunjianNeural-Male",
    voice_rate: float = 1.0,
    voice_volume: float = 1.0,
    subtitle_enabled: bool = True,
    force_regenerate: bool = False,
    bgm_choice: str | None = None,
) -> dict:
    # Kept in the signature for API compatibility; storyboard output always burns
    # subtitles regardless of a legacy caller passing False.
    # bgm_choice: None/"" = no music, "random", or a song file name.
    root = _task_root(task_id)
    plan = get_storyboard(task_id)
    data = StoryboardInput.model_validate(_read_json(root / "input.json"))
    missing_scene_ids = [
        scene.scene_id
        for scene in plan.scenes
        if not scene.image_file or not _valid_cached_image(root / scene.image_file)
    ]
    if missing_scene_ids:
        raise TaskStateError(
            "请先上传并确认所有分镜图片；缺少镜头："
            + ", ".join(str(scene_id) for scene_id in missing_scene_ids),
            task_id=task_id,
            stage=STATUS_IMAGES_REVIEW,
        )
    audio_file = root / "audio" / "full_voice.mp3"
    subtitle_file = root / "subtitles" / "final.srt"
    manifest = _manifest(task_id)
    usage = manifest["usage"]
    try:
        _update_manifest(
            task_id, status=STATUS_VOICE_GENERATING, tts=voice_name, error=None
        )
        sub_maker = None
        voice_changed = manifest.get("tts") != voice_name
        regenerate_voice_assets = force_regenerate or voice_changed
        if regenerate_voice_assets or not audio_file.is_file():
            sub_maker = voice.tts(
                plan.full_voiceover,
                voice_name,
                voice_rate,
                str(audio_file),
                voice_volume,
            )
            if sub_maker is None:
                raise SceneRenderError("existing TTS provider failed", stage=STATUS_VOICE_GENERATING)
            usage["tts_calls"] += 1
        else:
            usage["cache_hits"] += 1
        audio_duration = voice.get_audio_duration(str(audio_file))

        _update_manifest(task_id, status=STATUS_SUBTITLES_GENERATING, usage=usage)
        if regenerate_voice_assets or not _valid_subtitle_file(subtitle_file):
            if sub_maker is None:
                # Existing cached audio can be transcribed by the original subtitle service,
                # but a deterministic scene-timed SRT avoids a paid/network call here.
                elapsed = 0.0
                chunks = []
                weights = [max(1, len(scene.voice_text)) for scene in plan.scenes]
                for index, (scene, weight) in enumerate(zip(plan.scenes, weights), 1):
                    duration = audio_duration * weight / sum(weights)
                    chunks.append(utils.text_to_srt(index, scene.voice_text, elapsed, elapsed + duration))
                    elapsed += duration
                subtitle_file.write_text("\n".join(chunks), encoding="utf-8")
            else:
                voice.create_subtitle(sub_maker, plan.full_voiceover, str(subtitle_file))
                if not _valid_subtitle_file(subtitle_file):
                    raise SceneRenderError(
                        "existing subtitle generator failed",
                        stage=STATUS_SUBTITLES_GENERATING,
                    )

        settings = config.auto_video
        motion_renderer = str(settings.get("renderer", "motion")) == "motion"
        if not motion_renderer:  # the motion path lays subtitles out in pixels below
            _wrap_subtitle_file(subtitle_file)

        _update_manifest(task_id, status=STATUS_RENDERING)
        weights = [max(1, len(scene.voice_text)) for scene in plan.scenes]
        durations = _scene_durations_from_subtitles(
            plan, subtitle_file, audio_duration
        ) or [
            max(0.25, audio_duration * weight / sum(weights)) for weight in weights
        ]
        combined = root / "clips" / "storyboard.mp4"
        output_size = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}[data.aspect_ratio]
        burned_subtitles = subtitle_file
        if motion_renderer:
            storyboard_motion.render_motion_video(
                [
                    storyboard_motion.SceneShot(
                        image=root / scene.image_file,
                        duration=duration,
                        motion=scene.motion,
                        screen_text=scene.screen_text,
                        still=scene.image_source == "title_card",
                        card=scene.image_source == "info_card",
                    )
                    for scene, duration in zip(plan.scenes, durations)
                ],
                combined,
                aspect_ratio=data.aspect_ratio,
                settings=settings,
                seed=int(task_id.replace("-", "")[:8], 16),
            )
            burned_subtitles = root / "subtitles" / "final.ass"
            ending = plan.scenes[-1].image_source == "title_card"
            write_ass_subtitles(
                subtitle_file,
                burned_subtitles,
                size=output_size,
                settings=settings,
                skip_after=sum(durations[:-1]) if ending else None,
                skip_text=FIXED_VOICEOVER_ENDING if ending else "",
            )
        else:
            clips: list[Path] = []
            for scene, duration in zip(plan.scenes, durations):
                clip = root / "clips" / f"scene_{scene.scene_id:03d}.mp4"
                image = root / scene.image_file
                if (
                    regenerate_voice_assets
                    or not clip.is_file()
                    or clip.stat().st_size < 1024
                    or clip.stat().st_mtime < image.stat().st_mtime  # image replaced
                ):
                    _render_scene_clip(
                        image,
                        clip,
                        duration=duration,
                        aspect_ratio=data.aspect_ratio,
                        motion=scene.motion,
                    )
                clips.append(clip)
            _concat_clips(clips, combined)
        final_video = root / "output" / "final_video.mp4"
        _compose_storyboard_video(
            combined,
            audio_file,
            burned_subtitles,
            final_video,
            expected_resolution={
                "9:16": (1080, 1920),
                "16:9": (1920, 1080),
                "1:1": (1080, 1080),
            }[data.aspect_ratio],
            bgm_path=_pick_bgm(bgm_choice, task_id),
            bgm_volume=float(settings.get("bgm_volume", 0.12)),
            preset=str(settings.get("final_preset", "veryfast")),
            crf=settings.get("final_crf", 23),
            subtitle_font_size=int(settings.get("subtitle_font_size", 12)),
        )
        if not final_video.is_file():
            raise SceneRenderError("final video was not created", stage=STATUS_RENDERING)
        cover = _make_cover(root, plan, data.aspect_ratio)
        _write_json(root / "output" / "publish.json", plan.publish.model_dump())
        return _update_manifest(
            task_id,
            status=STATUS_COMPLETED,
            tts=voice_name,
            final_video=str(final_video.relative_to(root)).replace("\\", "/"),
            cover=str(cover.relative_to(root)).replace("\\", "/"),
            publish="output/publish.json",
            usage=usage,
            error=None,
        )
    except Exception as exc:
        _record_failure(
            task_id, getattr(exc, "stage", STATUS_RENDERING) or STATUS_RENDERING, exc
        )
        raise


def submit_render(
    task_id: str,
    *,
    voice_name: str,
    voice_rate: float = 1.0,
    voice_volume: float = 1.0,
    subtitle_enabled: bool = True,
    force_regenerate: bool = False,
) -> dict:
    """Run rendering in a background thread so browser reruns cannot interrupt it."""
    with _render_jobs_lock:
        if task_id in _render_jobs:
            raise TaskStateError(
                "视频正在后台生成，请勿重复提交",
                task_id=task_id,
                stage=STATUS_RENDERING,
            )
        _render_jobs.add(task_id)
    _update_manifest(task_id, status=STATUS_RENDERING, error=None)

    def worker() -> None:
        try:
            render_task(
                task_id,
                voice_name=voice_name,
                voice_rate=voice_rate,
                voice_volume=voice_volume,
                subtitle_enabled=subtitle_enabled,
                force_regenerate=force_regenerate,
            )
        except Exception:
            logger.exception(f"background storyboard render failed: {task_id}")
        finally:
            with _render_jobs_lock:
                _render_jobs.discard(task_id)

    threading.Thread(
        target=worker, name=f"storyboard-render-{task_id[:8]}", daemon=True
    ).start()
    return _manifest(task_id)


def is_render_active(task_id: str) -> bool:
    with _render_jobs_lock:
        return task_id in _render_jobs
