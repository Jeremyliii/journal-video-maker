"""Smooth camera moves, transitions and caption cards for still storyboard images.

Frames are drawn with PIL affine transforms, which are sub-pixel accurate, so
zooms and pans glide instead of jittering the way ffmpeg's zoompan does. Frames
are piped to ffmpeg as raw RGB, so memory stays at a few frames whatever the
video length.
"""

from __future__ import annotations

import bisect
import math
import random
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from loguru import logger
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.models.storyboard_exception import SceneRenderError
from app.utils import utils


OUTPUT_SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
TRANSITIONS = (
    "cut",
    "fade",
    "slide_left",
    "circle_open",
    "zoom_blend",
    "wipe_left",
    "slide_up",
    "fade_black",
)
# What pick_transitions actually uses: mostly hard cuts, a few short dissolves.
# The sliding/wiping kinds stay available but read as glitches between stills.
SOFT_TRANSITIONS = ("fade", "fade", "zoom_blend")
FOCUS_Y = 0.42  # subjects usually sit slightly above the centre of the picture


@dataclass(frozen=True)
class Camera:
    zoom: float = 1.0  # 1.0 = widest view of the output aspect that fits the image
    cx: float = 0.5  # view centre as a fraction of image width
    cy: float = 0.5  # view centre as a fraction of image height
    angle: float = 0.0  # degrees


@dataclass
class SceneShot:
    image: Path
    duration: float
    motion: str
    screen_text: str = ""
    still: bool = False  # title cards: no camera move and no caption overlay
    card: bool = False  # drawn info cards: gentle move, no grade, no caption overlay


# (start, end) of each motion. Pans name the extremes (0 or 1); they are resolved
# against the real image bounds before interpolation. Pushes stay around 1.15-1.2:
# the source is 720 px wide, so every extra 10% of zoom costs visible sharpness;
# punch_in (hooks, reversals) is the one strong move.
MOTION_SEGMENTS: dict[str, tuple[Camera, Camera]] = {
    "zoom_in": (Camera(1.0), Camera(1.18, 0.5, FOCUS_Y)),
    "zoom_out": (Camera(1.18, 0.5, FOCUS_Y), Camera(1.0)),
    "pan_left": (Camera(1.15, 1.0), Camera(1.15, 0.0)),
    "pan_right": (Camera(1.15, 0.0), Camera(1.15, 1.0)),
    "pan_up": (Camera(1.16, 0.5, 1.0), Camera(1.16, 0.5, 0.0)),
    "pan_down": (Camera(1.16, 0.5, 0.0), Camera(1.16, 0.5, 1.0)),
    "zoom_in_left": (Camera(1.0), Camera(1.2, 0.0, FOCUS_Y)),
    "zoom_in_right": (Camera(1.0), Camera(1.2, 1.0, FOCUS_Y)),
    "drift": (Camera(1.1, 0.46, 0.5, -1.4), Camera(1.16, 0.54, 0.47, 1.4)),
    "punch_in": (Camera(1.0), Camera(1.28, 0.5, FOCUS_Y)),
    "static": (Camera(1.02), Camera(1.06, 0.5, 0.48)),
}
# Second move on the same image for long shots, chosen to continue naturally.
FOLLOW_UPS = {
    "zoom_in": "pan_right",
    "zoom_out": "pan_left",
    "pan_left": "zoom_in",
    "pan_right": "zoom_in",
    "pan_up": "zoom_in",
    "pan_down": "zoom_out",
    "zoom_in_left": "pan_right",
    "zoom_in_right": "pan_left",
    "drift": "zoom_in",
    "punch_in": "drift",
}


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, value))


def ease_in_out(p: float) -> float:
    return (1 - math.cos(math.pi * _clamp01(p))) / 2


def ease_out(p: float) -> float:
    return 1 - (1 - _clamp01(p)) ** 3


def base_view(width: int, height: int, aspect: float) -> tuple[float, float]:
    """Largest rectangle of the output aspect that fits inside the image."""
    if width / height > aspect:
        return height * aspect, float(height)
    return float(width), width / aspect


def clamp_camera(camera: Camera, width: int, height: int, aspect: float) -> Camera:
    """Keep the (possibly rotated) view inside the image."""
    base_w, base_h = base_view(width, height, aspect)
    zoom = max(1.0, camera.zoom)
    rad = math.radians(abs(camera.angle))
    half_w = (base_w * math.cos(rad) + base_h * math.sin(rad)) / zoom / 2
    half_h = (base_w * math.sin(rad) + base_h * math.cos(rad)) / zoom / 2
    grow = max(half_w * 2 / width, half_h * 2 / height, 1.0)
    if grow > 1.0:  # a rotated view needs a little more zoom to stay inside
        zoom *= grow
        half_w /= grow
        half_h /= grow
    cx = min(max(camera.cx * width, half_w), width - half_w) / width
    cy = min(max(camera.cy * height, half_h), height - half_h) / height
    return Camera(zoom, cx, cy, camera.angle)


def _lerp_camera(start: Camera, end: Camera, p: float) -> Camera:
    return Camera(
        zoom=math.exp(math.log(start.zoom) + (math.log(end.zoom) - math.log(start.zoom)) * p),
        cx=start.cx + (end.cx - start.cx) * p,
        cy=start.cy + (end.cy - start.cy) * p,
        angle=start.angle + (end.angle - start.angle) * p,
    )


def _follow_up(end: Camera, move: str) -> Camera:
    if move == "zoom_in":
        return Camera(min(end.zoom * 1.12, 1.35), (end.cx + 0.5) / 2, (end.cy + FOCUS_Y) / 2, end.angle)
    if move == "zoom_out":
        return Camera(max(end.zoom / 1.15, 1.0), 0.5, 0.5, end.angle)
    if move in {"pan_left", "pan_right"}:
        return Camera(max(end.zoom, 1.15), 0.0 if move == "pan_left" else 1.0, end.cy, end.angle)
    if move == "drift":
        return Camera(end.zoom * 1.05, end.cx + 0.03, end.cy - 0.01, end.angle + 1.4)
    return end


def camera_path(
    motion: str,
    duration: float,
    *,
    image_size: tuple[int, int],
    aspect: float,
    two_moves_after: float = 6.0,
    still: bool = False,
) -> list[tuple[float, Camera, str]]:
    """Keyframes as (time fraction, camera, easing used to arrive there)."""
    width, height = image_size
    if still:
        flat = clamp_camera(Camera(), width, height, aspect)
        return [(0.0, flat, "ease"), (1.0, flat, "ease")]
    start, end = MOTION_SEGMENTS.get(motion, MOTION_SEGMENTS["static"])
    start = clamp_camera(start, width, height, aspect)
    end = clamp_camera(end, width, height, aspect)
    if motion == "punch_in":
        settle = clamp_camera(_follow_up(end, "drift"), width, height, aspect)
        return [(0.0, start, "ease"), (0.3, end, "out"), (1.0, settle, "ease")]
    follow = FOLLOW_UPS.get(motion)
    if follow and duration >= two_moves_after:
        second = clamp_camera(_follow_up(end, follow), width, height, aspect)
        return [(0.0, start, "ease"), (0.55, end, "ease"), (1.0, second, "ease")]
    return [(0.0, start, "ease"), (1.0, end, "ease")]


def camera_at(path: list[tuple[float, Camera, str]], u: float) -> Camera:
    u = _clamp01(u)
    for (t0, c0, _), (t1, c1, easing) in zip(path, path[1:]):
        if u <= t1 or t1 >= 1.0:
            span = max(t1 - t0, 1e-6)
            p = (u - t0) / span
            return _lerp_camera(c0, c1, ease_out(p) if easing == "out" else ease_in_out(p))
    return path[-1][1]


class SourceImage:
    """A storyboard image prepared for repeated sub-pixel camera sampling."""

    def __init__(self, path: Path, out_size: tuple[int, int]) -> None:
        self.out_w, self.out_h = out_size
        self.aspect = self.out_w / self.out_h
        with Image.open(path) as opened:
            image = opened.convert("RGB")
        base_w, _ = base_view(image.width, image.height, self.aspect)
        # Upscale once (Lanczos + light sharpening) so the widest view is a bit
        # larger than the output; per-frame sampling then only downsamples.
        scale = self.out_w * 1.25 / base_w
        if scale > 1.0:
            image = image.resize(
                (round(image.width * scale), round(image.height * scale)),
                Image.Resampling.LANCZOS,
            ).filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=2))
        self.image = image

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    def render(self, camera: Camera) -> Image.Image:
        width, height = self.image.size
        camera = clamp_camera(camera, width, height, self.aspect)
        base_w, _ = base_view(width, height, self.aspect)
        scale = base_w / camera.zoom / self.out_w  # source pixels per output pixel
        rad = math.radians(camera.angle)
        a, b = scale * math.cos(rad), -scale * math.sin(rad)
        d, e = scale * math.sin(rad), scale * math.cos(rad)
        cx, cy = camera.cx * width, camera.cy * height
        c = cx - a * self.out_w / 2 - b * self.out_h / 2
        f = cy - d * self.out_w / 2 - e * self.out_h / 2
        return self.image.transform(
            (self.out_w, self.out_h),
            Image.Transform.AFFINE,
            (a, b, c, d, e, f),
            resample=Image.Resampling.BICUBIC,
        )


def _split_caption(text: str) -> list[str]:
    """Two balanced lines, breaking after punctuation or between non-digits."""
    middle = len(text) / 2
    candidates = [
        i for i in range(1, len(text))
        if not (text[i - 1].isascii() and text[i - 1].isalnum() and text[i].isascii() and text[i].isalnum())
    ]
    punctuated = [i for i in candidates if text[i - 1] in "，、；：,;:｜|！？"]
    pool = punctuated or candidates or [round(middle)]
    cut = min(pool, key=lambda i: abs(i - middle))
    return [text[:cut].rstrip("，、；：,;: "), text[cut:].lstrip()]


def _caption_card(text: str, out_size: tuple[int, int]) -> np.ndarray | None:
    """RGBA caption box drawn once per scene; animated per frame."""
    text = text.strip()
    if not text:
        return None
    width, _ = out_size
    font_path = Path(utils.font_dir()) / "STHeitiMedium.ttc"
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    def load(size: int):
        try:
            return ImageFont.truetype(str(font_path), size)
        except OSError:
            return ImageFont.load_default()

    # One line whenever it fits (shrinking the font a little); otherwise two
    # lines split at punctuation or the middle, never inside a number.
    max_width = width * 0.86
    size = max(44, width // 15)
    font = load(size)
    rendered = text
    while probe.textlength(rendered, font=font) > max_width and size > max(36, width // 24):
        size -= 2
        font = load(size)
    if probe.textlength(rendered, font=font) > max_width:
        size = max(44, width // 15)
        font = load(size)
        rendered = "\n".join(_split_caption(text))
    box = probe.multiline_textbbox((0, 0), rendered, font=font, stroke_width=3, spacing=12)
    pad_x, pad_y = size // 2, size // 3
    card_w = box[2] - box[0] + pad_x * 2
    card_h = box[3] - box[1] + pad_y * 2
    card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle((0, 0, card_w - 1, card_h - 1), radius=size // 2, fill=(0, 0, 0, 150))
    draw.multiline_text(
        (pad_x - box[0], pad_y - box[1]),
        rendered,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=3,
        stroke_fill=(0, 0, 0, 255),
        spacing=12,
        align="center",
    )
    return np.asarray(card, dtype=np.uint8)


def _composite_caption(frame: np.ndarray, card: np.ndarray, alpha: float, lift: int) -> None:
    height, width, _ = frame.shape
    card_h, card_w, _ = card.shape
    x = max(0, (width - card_w) // 2)
    y = int(height * 0.1) + lift
    y2, x2 = min(height, y + card_h), min(width, x + card_w)
    if alpha <= 0 or y >= y2 or x >= x2:
        return
    patch = card[: y2 - y, : x2 - x].astype(np.float32)
    weight = patch[..., 3:4] / 255.0 * alpha
    region = frame[y:y2, x:x2].astype(np.float32)
    frame[y:y2, x:x2] = (region + (patch[..., :3] - region) * weight).astype(np.uint8)


class _Masks:
    """Per-size gradients for wipes, irises and the vignette, built lazily."""

    def __init__(self, out_size: tuple[int, int]) -> None:
        self.width, self.height = out_size
        self._from_right: np.ndarray | None = None
        self._radius: np.ndarray | None = None

    @property
    def from_right(self) -> np.ndarray:
        if self._from_right is None:
            u = np.linspace(1.0, 0.0, self.width, dtype=np.float32)
            self._from_right = np.broadcast_to(u, (self.height, self.width))
        return self._from_right

    @property
    def radius(self) -> np.ndarray:
        if self._radius is None:
            ys = np.linspace(-1.0, 1.0, self.height, dtype=np.float32)[:, None]
            xs = np.linspace(-1.0, 1.0, self.width, dtype=np.float32)[None, :]
            self._radius = np.sqrt(xs**2 + ys**2) / math.sqrt(2)
        return self._radius

    def vignette(self, strength: float) -> np.ndarray:
        return (1.0 - strength * self.radius**2)[..., None].astype(np.float32)


def _grade(frame: np.ndarray, vignette: np.ndarray | None, fade: float) -> np.ndarray:
    """Vignette plus an optional light "faded film" look (0 = off, 1 = strong).

    The fade desaturates a little, lifts the blacks and warms the image slightly,
    which gives a worn, past-its-best mood without looking filtered.
    """
    f = frame.astype(np.float32)
    if fade > 0:
        gray = f.mean(axis=2, keepdims=True)
        f += (gray - f) * (0.3 * fade)  # up to 30% less saturated
        f = f * (1 - 0.14 * fade) + 255 * 0.07 * fade  # softer contrast, lifted shadows
        f[..., 0] += 6 * fade  # a touch warmer
        f[..., 2] -= 6 * fade
    if vignette is not None:
        f *= vignette
    return np.clip(f, 0, 255).astype(np.uint8)


def mix_frames(a: np.ndarray, b: np.ndarray, kind: str, p: float, masks: _Masks) -> np.ndarray:
    """Blend outgoing frame ``a`` into incoming frame ``b`` at progress ``p``."""
    e = ease_in_out(p)
    height, width, _ = a.shape
    if kind == "cut":
        return a if p < 0.5 else b
    if kind == "fade_black":
        if p < 0.5:
            return (a.astype(np.float32) * (1 - 2 * p)).astype(np.uint8)
        return (b.astype(np.float32) * (2 * p - 1)).astype(np.uint8)
    if kind == "slide_left":
        offset = int(round(width * e))
        out = np.empty_like(a)
        out[:, : width - offset] = a[:, offset:]
        out[:, width - offset :] = b[:, :offset]
        return out
    if kind == "slide_up":
        offset = int(round(height * e))
        out = np.empty_like(a)
        out[: height - offset] = a[offset:]
        out[height - offset :] = b[:offset]
        return out
    soft = 0.08
    if kind == "wipe_left":
        mask = np.clip((e * (1 + soft) - masks.from_right) / soft, 0.0, 1.0)[..., None]
    elif kind == "circle_open":
        mask = np.clip((e * (1 + soft) - masks.radius) / soft, 0.0, 1.0)[..., None]
    else:  # fade and zoom_blend (the zoom itself is applied to the outgoing camera)
        mask = np.float32(e)
    af = a.astype(np.float32)
    return (af + (b.astype(np.float32) - af) * mask).astype(np.uint8)


def pick_transitions(
    count: int,
    seed: int,
    *,
    final_into_still: bool,
    soft_candidates: list[int] | None = None,
    soft_share: float = 0.2,
) -> list[str]:
    """Hard cuts by default; a short dissolve at a few boundaries.

    ``soft_candidates`` are the boundaries where a new point starts (a new
    caption or an info card); dissolves go only there, never on two
    neighbouring boundaries, and zoom_blend at most once. The cut into the
    ending card fades through black.
    """
    rng = random.Random(seed)
    chosen = ["cut"] * count
    last = count - 1 if final_into_still and count else None
    if last is not None:
        chosen[last] = "fade_black"
    pool = [i for i in (soft_candidates or []) if 0 <= i < count and i != last]
    rng.shuffle(pool)
    budget = round(count * soft_share)
    picked: list[int] = []
    for index in pool:
        if len(picked) >= budget:
            break
        if any(abs(index - other) < 2 for other in picked) or (last is not None and index == last - 1):
            continue
        picked.append(index)
    used_zoom = False
    for index in sorted(picked):
        kind = rng.choice(SOFT_TRANSITIONS)
        if kind == "zoom_blend":
            if used_zoom:
                kind = "fade"
            used_zoom = True
        chosen[index] = kind
    return chosen


def caption_schedule(
    shots: list[SceneShot],
    starts: list[float],
    *,
    hold: float = 2.6,
    min_gap: float = 4.0,
) -> list[tuple[float, float, str]]:
    """When each top caption is on screen: (start, end, text).

    A caption appears when a shot brings new screen_text, stays ``hold``
    seconds (longer for numbers and long text) across the following shots,
    and never runs into the next caption or the ending card. Captions starting
    within ``min_gap`` of the previous one are skipped, so the top of the frame
    is not a ticker when the script labels every shot.
    """
    ends = [start + shot.duration for start, shot in zip(starts, shots)]
    stop_all = next((starts[i] for i, shot in enumerate(shots) if shot.still), ends[-1] if ends else 0.0)
    items: list[list] = []
    previous = None
    for index, shot in enumerate(shots):
        text = (shot.screen_text or "").strip()
        if shot.still or shot.card or not text or text == previous:
            continue
        if items and starts[index] - items[-1][0] < min_gap:
            continue
        previous = text
        extra = 0.12 * max(0, len(text) - 6) + (0.8 if any(char.isdigit() for char in text) else 0.0)
        items.append([starts[index], starts[index] + hold + extra, text])
    for item, following in zip(items, items[1:] + [None]):
        limit = following[0] - 0.1 if following else stop_all
        item[1] = min(item[1], limit, stop_all)
    return [tuple(item) for item in items if item[1] - item[0] >= 1.0]


def render_motion_video(
    shots: list[SceneShot],
    output: Path,
    *,
    aspect_ratio: str,
    settings: dict | None = None,
    seed: int = 0,
) -> None:
    """Render all shots, their camera moves and transitions to one silent MP4."""
    if not shots:
        raise SceneRenderError("no scenes to render", stage="rendering")
    settings = settings or {}
    fps = int(settings.get("fps", 30))
    transition_seconds = float(settings.get("transition_seconds", 0.3))
    two_moves_after = float(settings.get("two_moves_after_seconds", 6.0))
    captions = bool(settings.get("captions", True))
    vignette_strength = float(settings.get("vignette", 0.18))
    out_size = OUTPUT_SIZES[aspect_ratio]
    out_w, out_h = out_size
    aspect = out_w / out_h

    durations = [max(0.25, float(shot.duration)) for shot in shots]
    starts = [0.0]
    for duration in durations[:-1]:
        starts.append(starts[-1] + duration)
    ends = [start + duration for start, duration in zip(starts, durations)]
    total = ends[-1]
    schedule = (
        caption_schedule(
            shots,
            starts,
            hold=float(settings.get("caption_seconds", 2.6)),
            min_gap=float(settings.get("caption_min_gap", 4.0)),
        )
        if captions
        else []
    )
    caption_starts = {start for start, _, _ in schedule}
    soft_candidates = [
        i for i in range(len(shots) - 1)
        if starts[i + 1] in caption_starts or shots[i + 1].card or shots[i].card
    ]
    kinds = pick_transitions(
        len(shots) - 1,
        seed,
        final_into_still=shots[-1].still,
        soft_candidates=soft_candidates,
        soft_share=float(settings.get("soft_transition_share", 0.2)),
    )
    # Half-length of the transition at each boundary (0 for hard cuts), shortened
    # for very short shots; the fade into the ending card is a little longer.
    halves = [
        0.0
        if kind == "cut"
        else min(
            (transition_seconds * 1.6 if kind == "fade_black" else transition_seconds) / 2,
            0.4 * min(durations[i], durations[i + 1]),
        )
        for i, kind in enumerate(kinds)
    ]
    masks = _Masks(out_size)
    vignette = masks.vignette(vignette_strength) if vignette_strength > 0 else None
    fade = min(1.0, max(0.0, float(settings.get("grade_faded", 0.0))))

    sources: dict[int, SourceImage] = {}
    paths: dict[int, list[tuple[float, Camera, str]]] = {}
    cards: dict[str, np.ndarray | None] = {}

    def caption_layer(frame: np.ndarray, t: float) -> np.ndarray:
        """Top captions sit above the pictures: transitions never dim them."""
        for start, end, text in schedule:
            if start <= t < end:
                if text not in cards:
                    cards[text] = _caption_card(text, out_size)
                card = cards[text]
                if card is not None:
                    fade_in = _clamp01((t - start) / 0.3)
                    alpha = min(fade_in, _clamp01((end - t) / 0.3))
                    frame = frame.copy() if not frame.flags.writeable else frame
                    _composite_caption(frame, card, alpha, lift=int((1 - ease_out(fade_in)) * 30))
                break
        return frame

    def prepare(index: int) -> None:
        if index in sources:
            return
        for stale in [key for key in sources if key < index - 1]:
            sources.pop(stale, None)  # keep at most the outgoing and incoming images
        shot = shots[index]
        sources[index] = SourceImage(shot.image, out_size)
        ext = durations[index] + (halves[index - 1] if index > 0 else 0) + (
            halves[index] if index < len(halves) else 0
        )
        paths[index] = camera_path(
            shot.motion,
            ext,
            image_size=sources[index].size,
            aspect=aspect,
            two_moves_after=two_moves_after,
            still=shot.still,
        )

    def scene_frame(index: int, t: float, zoom_boost: float = 1.0) -> np.ndarray:
        prepare(index)
        ext_start = starts[index] - (halves[index - 1] if index > 0 else 0.0)
        ext_end = ends[index] + (halves[index] if index < len(halves) else 0.0)
        camera = camera_at(paths[index], (t - ext_start) / max(ext_end - ext_start, 1e-6))
        if zoom_boost != 1.0:
            camera = Camera(camera.zoom * zoom_boost, camera.cx, camera.cy, camera.angle)
        frame = np.asarray(sources[index].render(camera), dtype=np.uint8).copy()
        shot = shots[index]
        if not (shot.still or shot.card) and (vignette is not None or fade > 0):
            frame = _grade(frame, vignette, fade)
        return frame

    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        utils.get_ffmpeg_binary(), "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{out_w}x{out_h}", "-r", str(fps),
        "-i", "-", "-an",
        "-c:v", "libx264", "-preset", str(settings.get("motion_preset", "veryfast")),
        "-crf", str(settings.get("motion_crf", 18)), "-threads", str(settings.get("ffmpeg_threads", 2)),
        "-pix_fmt", "yuv420p", str(output),
    ]
    frame_count = max(1, round(total * fps))
    logger.info(
        f"motion render: {len(shots)} scenes, {total:.1f}s, {frame_count} frames, "
        f"transitions={kinds}"
    )
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors)
        try:
            for k in range(frame_count):
                t = (k + 0.5) / fps
                i = max(0, bisect.bisect_right(starts, t) - 1)
                if i < len(halves) and t >= ends[i] - halves[i]:
                    a_index, b_index, half = i, i + 1, halves[i]
                    p = (t - (ends[i] - half)) / (2 * half)
                elif i > 0 and t < starts[i] + halves[i - 1]:
                    a_index, b_index, half = i - 1, i, halves[i - 1]
                    p = (t - (starts[i] - half)) / (2 * half)
                else:
                    a_index = b_index = i
                    p = 0.0
                if a_index == b_index:
                    frame = scene_frame(i, t)
                else:
                    kind = kinds[a_index]
                    boost = 1.0 + 0.2 * ease_in_out(p) if kind == "zoom_blend" else 1.0
                    frame = mix_frames(
                        scene_frame(a_index, t, boost), scene_frame(b_index, t), kind, p, masks
                    )
                frame = caption_layer(frame, t)
                if t < 0.3:  # open from black
                    frame = (frame.astype(np.float32) * (t / 0.3)).astype(np.uint8)
                process.stdin.write(frame.tobytes())
            process.stdin.close()
        except BrokenPipeError:
            pass  # ffmpeg died; its stderr explains why
        except BaseException:
            process.kill()
            raise
        finally:
            returncode = process.wait()
        if returncode != 0 or not output.is_file():
            errors.seek(0)
            raise SceneRenderError(
                f"motion render failed: {errors.read().decode('utf-8', 'replace')[-1000:]}",
                stage="rendering",
                retryable=True,
            )
