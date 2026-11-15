from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

from loguru import logger
from PIL import Image, ImageDraw

from app.config import config
from app.models.storyboard_exception import (
    ImageGenerationError,
    ImageProviderConfigurationError,
)


ASPECT_SIZES = {
    "9:16": (1024, 1536),
    "16:9": (1536, 1024),
    "1:1": (1024, 1024),
}


def free_webui(settings: dict) -> None:
    """Ask a separate sd-server web UI on this machine to drop its model first: its weights
    plus ours plus the local LLM would overflow the iGPU and reset it. The server refuses
    (409) while it is generating, so this never cuts off a picture it is making."""
    import urllib.request

    url = str(settings.get("webui_unload_url") or "")
    if not url:
        return
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=b"", method="POST"), timeout=5).close()
    except Exception:
        pass


class BaseImageProvider(ABC):
    def prompt_for(self, scene, plan) -> str:
        """Prompt text this provider should receive for a storyboard scene."""
        return scene.image_prompt

    def negative_prompt_for(self, scene, plan) -> str | None:
        return scene.negative_prompt

    @abstractmethod
    def generate(
        self,
        prompt: str,
        output_path: Path,
        *,
        negative_prompt: str | None = None,
        aspect_ratio: str = "9:16",
    ) -> Path:
        raise NotImplementedError


class FakeImageProvider(BaseImageProvider):
    """Deterministic local provider for tests and workflow previews."""

    def generate(
        self,
        prompt: str,
        output_path: Path,
        *,
        negative_prompt: str | None = None,
        aspect_ratio: str = "9:16",
    ) -> Path:
        width, height = ASPECT_SIZES.get(aspect_ratio, ASPECT_SIZES["9:16"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        seed = sum(prompt.encode("utf-8")) % 180
        image = Image.new("RGB", (width, height), (40 + seed, 70, 160))
        draw = ImageDraw.Draw(image)
        draw.rectangle(
            (width // 12, height // 3, width * 11 // 12, height * 2 // 3),
            outline=(255, 255, 255),
            width=max(3, width // 200),
        )
        image.save(output_path, "PNG")
        return output_path


class OpenAIImageProvider(BaseImageProvider):
    def __init__(self) -> None:
        from openai import OpenAI

        image_cfg = config.app
        api_key = (
            image_cfg.get("image_api_key")
            or os.getenv("MPT_IMAGE_API_KEY")
            or image_cfg.get("openai_api_key")
            or os.getenv("OPENAI_API_KEY")
        )
        if not api_key:
            raise ImageProviderConfigurationError(
                "OpenAI image provider requires image_api_key, "
                "MPT_IMAGE_API_KEY, openai_api_key, or OPENAI_API_KEY",
                stage="images_generating",
            )
        base_url = image_cfg.get("image_base_url") or image_cfg.get("openai_base_url")
        timeout = float(image_cfg.get("image_timeout", 120))
        self.client = OpenAI(api_key=api_key, base_url=base_url or None, timeout=timeout)
        self.model = image_cfg.get("image_model", "gpt-image-2")
        self.quality = image_cfg.get("image_quality", "medium")
        self.output_format = image_cfg.get("image_output_format", "png")
        self.retry_count = max(1, int(image_cfg.get("image_retry_count", 3)))

    def generate(
        self,
        prompt: str,
        output_path: Path,
        *,
        negative_prompt: str | None = None,
        aspect_ratio: str = "9:16",
    ) -> Path:
        width, height = ASPECT_SIZES.get(aspect_ratio, ASPECT_SIZES["9:16"])
        configured_size = str(config.app.get("image_size", "")).strip()
        size = configured_size or f"{width}x{height}"
        complete_prompt = prompt
        if negative_prompt:
            complete_prompt += f"\nAvoid: {negative_prompt}"

        last_error: Exception | None = None
        for attempt in range(1, self.retry_count + 1):
            try:
                response = self.client.images.generate(
                    model=self.model,
                    prompt=complete_prompt,
                    size=size,
                    quality=self.quality,
                    output_format=self.output_format,
                )
                encoded = response.data[0].b64_json
                if not encoded:
                    raise ValueError("provider returned no base64 image data")
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(base64.b64decode(encoded))
                return output_path
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "image generation attempt failed: "
                    f"attempt={attempt}/{self.retry_count}, error={type(exc).__name__}"
                )
                if attempt < self.retry_count:
                    time.sleep(min(2 ** (attempt - 1), 8))
        raise ImageGenerationError(
            f"OpenAI image generation failed after {self.retry_count} attempts: "
            f"{type(last_error).__name__}: {last_error}",
            stage="images_generating",
            retryable=True,
        ) from last_error


class SdcppImageProvider(BaseImageProvider):
    """Local CPU text-to-image through a stable-diffusion.cpp binary.

    Every image runs as its own resource-capped job (see resource_guard), so a slow
    or oversized generation can only kill itself, never the services sharing the
    server. Images are written atomically, so an interrupted run leaves no
    half-written file behind and the next run resumes from the cache.
    """

    SIZES = {"9:16": (512, 768), "16:9": (768, 512), "1:1": (512, 512)}
    QUALITY_SUFFIX = "storytelling scene, detailed environment, best quality, sharp focus"
    PERSON = re.compile(
        r"\b(woman|women|man|men|person|people|girl|boy|child|children|worker|employee|"
        r"customer|shopper|cashier|family|couple|mother|father|student|resident|tenant|"
        r"waiter|waitress|clerk|cook|chef|driver|rider|courier|commuter|passenger|"
        r"pensioner|elderly|barber|hairdresser|nurse|cleaner|renter|technician|repairman|"
        r"plumber|electrician|mechanic|pedestrian|neighbo(u)?r|figure)s?\b"
        r"(?! (chair|shop|tools?|desk|counter|uniform))",
        re.IGNORECASE,
    )
    TO_MALE = [
        (re.compile(r"\bwomen\b", re.IGNORECASE), "men"),
        (re.compile(r"\bwoman\b", re.IGNORECASE), "man"),
        (re.compile(r"\b(girls|ladies)\b", re.IGNORECASE), "young men"),
        (re.compile(r"\b(girl|lady)\b", re.IGNORECASE), "young man"),
        (re.compile(r"\bwaitress\b", re.IGNORECASE), "waiter"),
        (re.compile(r"\b(mother|mom)\b", re.IGNORECASE), "father"),
        (re.compile(r"\b(she|her)\b", re.IGNORECASE), "he"),
        (re.compile(r"\bperson\b", re.IGNORECASE), "man"),
        (re.compile(r"\bpeople\b", re.IGNORECASE), "men"),
    ]
    FRAMED = re.compile(
        r"wide shot|full body|from behind|back view|side view|over[- ]the[- ]shoulder|"
        r"close-up of hands|hands? only|in the distance|crowd|overhead",
        re.IGNORECASE,
    )
    NEGATIVE_BASE = (
        "headshot, close-up of face, portrait, posing, fashion photo, model, looking at viewer, "
        "looking at camera, centered face, "
        "text, letters, words, watermark, logo, signature, lowres, blurry, "
        "jpeg artifacts, deformed, bad anatomy, bad hands, extra fingers, "
        "extra limbs, ugly, duplicate"
    )

    def __init__(self, settings: dict | None = None) -> None:
        self.settings = settings if settings is not None else config.auto_video
        self.binary = str(self.settings.get("sdcpp_binary", "")).strip()
        self.model = str(self.settings.get("sdcpp_model", "")).strip()
        for label, path in (("sdcpp_binary", self.binary), ("sdcpp_model", self.model)):
            if not path or not Path(path).is_file():
                raise ImageProviderConfigurationError(
                    f"[auto_video] {label} is not set or missing: {path!r}",
                    stage="images_generating",
                )
        self.taesd = str(self.settings.get("sdcpp_taesd", "")).strip()
        self.retry_count = max(1, int(self.settings.get("sdcpp_retry_count", 2)))
        self.timeout = float(self.settings.get("sdcpp_timeout", 1800))
        self.last_seconds: float | None = None

    def prompt_for(self, scene, plan) -> str:
        subject = (scene.sd_prompt or "").strip()
        if not subject:
            logger.warning(
                f"scene {scene.scene_id} has no English sd_prompt; "
                "falling back to visual_description"
            )
            subject = scene.visual_description
        style = (getattr(plan, "visual_style", "") or "").strip()
        # This model turns a person into a centred, face-on headshot unless the
        # prompt frames them inside a scene. Make sure every shot with people
        # is an environmental shot, even if the storyboard forgot to say so.
        subject = subject.replace("{character}", "a person")
        if str(self.settings.get("people_gender", "")).lower() == "male":
            for pattern, replacement in self.TO_MALE:
                subject = pattern.sub(replacement, subject)
        if self.PERSON.search(subject):
            if not self.FRAMED.search(subject):
                subject += ", medium wide shot, side view"
            if "candid" not in subject.lower():
                subject += ", candid, not looking at camera"
        mood = str(self.settings.get("image_mood", "") or "").strip()  # shared look, e.g. faded
        parts = [subject, style, mood, self.QUALITY_SUFFIX]
        return ", ".join(part.strip(" ,") for part in parts if part.strip(" ,"))

    def negative_prompt_for(self, scene, plan) -> str | None:
        base = self.NEGATIVE_BASE
        if str(self.settings.get("people_gender", "")).lower() == "male":
            base = f"woman, women, female, girl, {base}"
        extra = (scene.negative_prompt or "").strip(" ,")
        return f"{base}, {extra}" if extra else base

    def command(
        self, prompt: str, negative_prompt: str | None, output_path: Path, aspect_ratio: str
    ) -> list[str]:
        width, height = self.SIZES.get(aspect_ratio, self.SIZES["9:16"])
        command = [
            self.binary,
            "-m", self.model,
            "-p", prompt,
            "-n", negative_prompt or self.NEGATIVE_BASE,
            "--steps", str(int(self.settings.get("sdcpp_steps", 6))),
            "--cfg-scale", str(float(self.settings.get("sdcpp_cfg_scale", 1.5))),
            "--sampling-method", str(self.settings.get("sdcpp_sampler", "lcm")),
            "-W", str(width),
            "-H", str(height),
            "-s", str(int(self.settings.get("sdcpp_seed", 42))),
            "-t", str(int(self.settings.get("sdcpp_threads", 2))),
            "-o", str(output_path),
        ]
        if self.taesd and Path(self.taesd).is_file():
            command[3:3] = ["--taesd", self.taesd]
        command.extend(str(arg) for arg in self.settings.get("sdcpp_extra_args", []))
        return command

    def generate(
        self,
        prompt: str,
        output_path: Path,
        *,
        negative_prompt: str | None = None,
        aspect_ratio: str = "9:16",
    ) -> Path:
        from app.services import resource_guard

        output_path.parent.mkdir(parents=True, exist_ok=True)
        partial = output_path.with_name(f".{output_path.stem}.partial.png")
        last_error: Exception | None = None
        for attempt in range(1, self.retry_count + 1):
            unit = f"mpt-sd-{os.getpid()}-{int(time.time())}"
            argv, env = resource_guard.limited_command(
                self.command(prompt, negative_prompt, partial, aspect_ratio),
                self.settings,
                memory=str(self.settings.get("sdcpp_memory", "2G")),
                unit=unit,
            )
            started = time.monotonic()
            try:
                with resource_guard.heavy_job_lock(self.settings, label=f"image {output_path.name}"):
                    free_webui(self.settings)
                    resource_guard.wait_for_capacity(self.settings, label=f"image {output_path.name}")
                    started = time.monotonic()
                    result = subprocess.run(
                        argv, env=env, capture_output=True, text=True,
                        timeout=self.timeout, check=False,
                    )
                if result.returncode != 0 or not partial.is_file():
                    raise ImageGenerationError(
                        f"stable-diffusion.cpp exited with {result.returncode}: "
                        f"{(result.stderr or result.stdout)[-800:]}",
                        stage="images_generating",
                        retryable=True,
                    )
                with Image.open(partial) as image:
                    image.verify()
                os.replace(partial, output_path)
                self.last_seconds = time.monotonic() - started
                logger.info(
                    f"sdcpp image done: {output_path.name}, {self.last_seconds:.0f}s, "
                    f"attempt {attempt}/{self.retry_count}"
                )
                return output_path
            except subprocess.TimeoutExpired as exc:
                resource_guard.stop_unit(unit)
                last_error = exc
            except Exception as exc:
                last_error = exc
            finally:
                partial.unlink(missing_ok=True)
            logger.warning(
                f"sdcpp attempt {attempt}/{self.retry_count} failed for "
                f"{output_path.name}: {type(last_error).__name__}: {last_error}"
            )
        raise ImageGenerationError(
            f"local image generation failed after {self.retry_count} attempts: "
            f"{type(last_error).__name__}: {last_error}",
            stage="images_generating",
            retryable=True,
        ) from last_error


class ZImageProvider(SdcppImageProvider):
    """Z-Image-Turbo through stable-diffusion.cpp: far sharper, more coherent pictures
    than the SD1.5 default, in 8 steps without CFG (so no negative prompt).

    Settings: zimage_model / zimage_vae / zimage_llm (text encoder), zimage_steps,
    zimage_size_9x16 (e.g. "720x1280"), zimage_threads, zimage_memory, zimage_cpu;
    the binary is zimage_binary or sdcpp_binary (it needs a recent sd.cpp build).
    """

    SIZES = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (1024, 1024)}

    def __init__(self, settings: dict | None = None) -> None:
        settings = dict(settings if settings is not None else config.auto_video)
        settings["sdcpp_binary"] = settings.get("zimage_binary") or settings.get("sdcpp_binary", "")
        settings["sdcpp_model"] = settings.get("zimage_model", "")
        settings["sdcpp_taesd"] = ""
        # The SD1.5 caps were sized for a 3 GB server; this model needs far more room.
        settings["sdcpp_memory"] = str(settings.get("zimage_memory", "20G"))
        settings["limit_cpu"] = str(settings.get("zimage_cpu", "1600%"))
        settings["limit_swap"] = str(settings.get("zimage_swap", "4G"))
        super().__init__(settings)
        self.vae = str(settings.get("zimage_vae", "")).strip()
        self.llm = str(settings.get("zimage_llm", "")).strip()
        for label, path in (("zimage_vae", self.vae), ("zimage_llm", self.llm)):
            if not path or not Path(path).is_file():
                raise ImageProviderConfigurationError(
                    f"[auto_video] {label} is not set or missing: {path!r}", stage="images_generating"
                )
        self.timeout = float(settings.get("zimage_timeout", 1800))

    def command(
        self, prompt: str, negative_prompt: str | None, output_path: Path, aspect_ratio: str
    ) -> list[str]:
        size = self.settings.get(f"zimage_size_{aspect_ratio.replace(':', 'x')}")
        width, height = (
            [int(v) for v in str(size).split("x")] if size else self.SIZES.get(aspect_ratio, self.SIZES["9:16"])
        )
        command = [
            self.binary,
            "--diffusion-model", self.model,
            "--vae", self.vae,
            "--llm", self.llm,
            "-p", prompt,
            "--cfg-scale", str(float(self.settings.get("zimage_cfg_scale", 1.0))),
            "--steps", str(int(self.settings.get("zimage_steps", 8))),
            "-W", str(width),
            "-H", str(height),
            "-s", str(int(self.settings.get("zimage_seed", 42))),
            "-t", str(int(self.settings.get("zimage_threads", 8))),
            "-o", str(output_path),
        ]
        command.extend(str(arg) for arg in self.settings.get("zimage_extra_args", []))
        return command


class RemoteWorkerImageProvider(SdcppImageProvider):
    """Hand image jobs to an external GPU worker (e.g. a laptop running Z-Image).

    Jobs are JSON files in ``remote_jobs/``; the worker polls over SSH, renders,
    uploads the PNG to the job's target path and deletes the job. The worker
    touches ``remote_worker_heartbeat`` on every poll. When the heartbeat is
    stale (worker offline) or a job times out, generation falls back to the
    local stable-diffusion.cpp provider, so an order never hangs forever.
    """

    def __init__(self, settings: dict | None = None) -> None:
        super().__init__(settings)
        from app.utils import utils

        self.jobs_dir = Path(utils.storage_dir("auto_video", create=True)) / "remote_jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.heartbeat = self.jobs_dir.parent / "remote_worker_heartbeat"
        self.wait_seconds = float(self.settings.get("remote_worker_timeout", 1200))
        self.stale_seconds = float(self.settings.get("remote_worker_stale_seconds", 180))
        size = str(self.settings.get("remote_worker_size", "720x1280"))
        self.width, self.height = (int(v) for v in size.lower().split("x"))
        # One provider serves one order. It waits for an offline worker at most
        # once; after that it uses the worker only when it is already online.
        self.waited = False
        self.max_wait: float | None = None  # the order's remaining time budget
        self.on_event: Callable[[str, float], None] | None = None  # "waiting"/"online"/"fallback"

    def worker_online(self) -> bool:
        try:
            return time.time() - self.heartbeat.stat().st_mtime < self.stale_seconds
        except OSError:
            return False

    def _event(self, kind: str, seconds: float) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, seconds)
            except Exception as exc:  # a failed notification must not fail the order
                logger.warning(f"worker event callback failed: {exc}")

    def wait_for_worker(self) -> bool:
        """Wait (up to remote_worker_wait_offline seconds, and never past the
        order's budget) for the worker to come online; quality matters more than
        speed, so the local fallback is last. Only the first call waits."""
        if self.waited:
            return False
        self.waited = True
        limit = float(self.settings.get("remote_worker_wait_offline", 0))
        if self.max_wait is not None:
            limit = min(limit, self.max_wait)
        if limit <= 0:
            return False
        logger.info(f"remote image worker offline; waiting up to {limit / 3600:.1f} h for it")
        self._event("waiting", limit)
        started = time.monotonic()
        while time.monotonic() - started < limit:
            time.sleep(min(30.0, limit))
            if self.worker_online():
                self._event("online", time.monotonic() - started)
                return True
        self._event("fallback", limit)
        return False

    def generate(
        self,
        prompt: str,
        output_path: Path,
        *,
        negative_prompt: str | None = None,
        aspect_ratio: str = "9:16",
    ) -> Path:
        if not self.worker_online() and not self.wait_for_worker():
            logger.warning("remote image worker offline; using local stable-diffusion.cpp")
            return super().generate(prompt, output_path, negative_prompt=negative_prompt, aspect_ratio=aspect_ratio)
        width, height = (self.width, self.height) if aspect_ratio == "9:16" else (
            (self.height, self.width) if aspect_ratio == "16:9" else (self.width, self.width)
        )
        job_id = f"{int(time.time() * 1000)}-{output_path.stem}"
        job = self.jobs_dir / f"{job_id}.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.unlink(missing_ok=True)
        job.write_text(
            json.dumps(
                {
                    "prompt": prompt,
                    "width": width,
                    "height": height,
                    "steps": int(self.settings.get("remote_worker_steps", 8)),
                    "seed": int(self.settings.get("sdcpp_seed", 42)),
                    "target": str(output_path.resolve()),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        started = time.monotonic()
        while time.monotonic() - started < self.wait_seconds:
            if output_path.is_file() and not job.exists():
                try:
                    with Image.open(output_path) as image:
                        image.verify()
                    self.last_seconds = time.monotonic() - started
                    logger.info(f"remote worker image done: {output_path.name}, {self.last_seconds:.0f}s")
                    return output_path
                except (OSError, ValueError):
                    pass
            if not self.worker_online():
                break
            time.sleep(3)
        job.unlink(missing_ok=True)
        logger.warning(f"remote worker did not deliver {output_path.name}; using local stable-diffusion.cpp")
        return super().generate(prompt, output_path, negative_prompt=negative_prompt, aspect_ratio=aspect_ratio)


def make_image_provider(settings: dict) -> BaseImageProvider:
    """The auto pipeline's image backend: "remote_worker" or "sdcpp" (default)."""
    if str(settings.get("image_backend", "sdcpp")) == "remote_worker":
        return RemoteWorkerImageProvider(settings)
    return SdcppImageProvider(settings)


def get_image_provider(name: str | None = None) -> BaseImageProvider:
    provider_name = (
        name or config.app.get("image_provider") or "openai"
    ).strip().lower()
    if provider_name == "fake":
        return FakeImageProvider()
    if provider_name == "manual":
        raise ImageProviderConfigurationError(
            "manual image mode does not call an image provider; "
            "prepare prompts and upload images for each scene",
            stage="images_review",
        )
    if provider_name == "openai":
        return OpenAIImageProvider()
    if provider_name == "sdcpp":
        return SdcppImageProvider()
    raise ImageProviderConfigurationError(
        f"unsupported image provider: {provider_name}",
        stage="images_generating",
    )
