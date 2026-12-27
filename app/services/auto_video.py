"""Topic in, finished video out: the unattended storyboard pipeline.

An order (a topic, optionally a target length and facts) runs through
facts → script → local images → voice → motion render → ntfy delivery without
any manual step. Orders come from the CLI or from the ntfy video topic, are
queued on disk and processed one at a time, each in its own resource-capped
process. Images are cached per task, so a failed order resumes where it stopped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from app.config import config
from app.models.storyboard import StoryboardInput
from app.models.storyboard_exception import (
    StoryboardGenerationError,
    StoryboardValidationError,
)
from app.services import auto_feedback, ntfy, resource_guard, voice
from app.services import bgm as bgm_service
from app.services import storyboard_workflow as workflow
from app.services.image_providers import (
    RemoteWorkerImageProvider,
    SdcppImageProvider,
    make_image_provider,
)
from app.services.storyboard_prompts import build_topic_brief_prompt
from app.utils import utils


STATUS_WORDS = {"状态", "进度", "status"}
CANCEL_WORDS = {"取消", "撤销", "cancel"}
RETRY_PATTERN = re.compile(r"^(重试|retry)\s+([0-9a-f]{8})", re.IGNORECASE)
JOURNAL_ORDER = re.compile(r"^\s*(期刊|论文)(视频)?\s*[:：]?\s*(.*)$", re.S)  # same as journal_video.ORDER
MIN_TOPIC_CHARS = 6  # shorter messages ("好的", "谢谢") are chat, not orders
HELP_TEXT = (
    "用法：\n"
    "· 发一个主题（至少 6 个字）开始做视频，可另起一行写“时长 90”、“事实：…”\n"
    "· 发一个视频链接（YouTube、B站等），自动转成文字并总结要点\n"
    "· 发“期刊”做一条研究的视频（新研究或经典研究）（可加方向，如“期刊 睡眠”，或加一篇新闻稿/DOI 链接）\n"
    "· 发“抖音登录”扫码登录抖音创作者中心（自动发抖音用）\n"
    "· 发“视频号登录”扫码登录视频号助手（自动发视频号用）\n"
    "· 发“状态”看进度，发“取消”撤销还在排队的订单"
)


@dataclass
class Order:
    topic: str
    duration: int = 60
    facts: list[str] = field(default_factory=list)
    aspect_ratio: str = "9:16"
    order_id: str = ""
    task_id: str | None = None  # set once the storyboard task exists (resume)
    feedback: str = ""  # revise the finished task_id instead of making a new video
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    # Sources of checked facts (from the daily fact library). With sources the
    # facts are the only ones the script may use.
    sources: list[str] = field(default_factory=list)
    # A video link to summarise (video_digest) instead of a video to make.
    url: str = ""
    # "journal": a video about a new study (journal_video); "" = a topic video.
    kind: str = ""


def settings() -> dict:
    return config.auto_video


def work_dir(*parts: str) -> Path:
    path = Path(utils.storage_dir("auto_video", create=True), *parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def parse_order_message(text: str) -> Order | None:
    """First line is the topic; optional "时长 90" and "事实：" lines follow."""
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    if not lines:
        return None
    topic_parts = [lines[0]]
    duration: int | None = None
    facts: list[str] = []
    in_facts = False
    for line in lines[1:]:
        length = re.match(r"^(时长|duration)\s*[:：]?\s*(\d+)\s*(秒|s)?$", line, re.IGNORECASE)
        if length:
            duration = int(length.group(2))
            continue
        heading = re.match(r"^(事实|facts)\s*[:：]?\s*(.*)$", line, re.IGNORECASE)
        if heading:
            in_facts = True
            if heading.group(2).strip():
                facts.append(heading.group(2).strip())
            continue
        if in_facts or line.startswith(("-", "•", "·")):
            facts.append(line.lstrip("-•· ").strip())
        else:
            topic_parts.append(line)
    topic = "，".join(topic_parts)[:500]
    default = int(settings().get("default_duration", 60))
    return Order(topic=topic, duration=min(180, max(20, duration or default)), facts=facts)


FACT_ID = re.compile(r"^F\d+[：:]\s*")


def build_input(order: Order, *, scene_seconds: float | None = None, brief_extra: str = "") -> StoryboardInput:
    """Expand a bare topic into the facts and brief the storyboard prompts need.

    Facts are numbered (F1, F2 …) so every shot can say which fact it uses.
    Orders from the checked fact library (``order.sources``) use exactly those
    facts; the brief may not add any. ``brief_extra`` is appended to the brief prompt.
    """
    verified = bool(order.facts and order.sources)
    prompt = build_topic_brief_prompt(order.topic, order.facts, verified=verified)
    if brief_extra and not verified:
        prompt += "\n\n" + brief_extra
    brief = workflow._request_json(prompt, task_id="brief", stage="brief")
    if not isinstance(brief, dict):
        raise StoryboardValidationError("topic brief must be a JSON object", stage="brief")
    facts: list[str] = []
    extra = [] if verified else list(brief.get("known_facts") or [])
    for fact in [*order.facts, *extra]:
        fact = FACT_ID.sub("", str(fact).strip())
        if fact and fact not in facts:
            facts.append(fact)
    if not facts:
        facts = [order.topic]
    return StoryboardInput(
        topic=order.topic,
        rough_copy=str(brief.get("rough_copy") or order.topic)[:8000],
        core_conclusion=str(brief.get("core_conclusion") or order.topic)[:1000],
        known_facts=[f"F{index}：{fact}" for index, fact in enumerate(facts[:50], 1)],
        content_constraints=[str(item) for item in brief.get("content_constraints") or []][:50],
        target_duration=order.duration,
        scene_seconds=scene_seconds,
        aspect_ratio=order.aspect_ratio,
    )


def _load_stats() -> dict[str, float]:
    path = work_dir() / "stats.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _update_stats(**values: float) -> None:
    stats = _load_stats()
    for key, value in values.items():
        previous = stats.get(key)
        stats[key] = value if previous is None else round(previous * 0.6 + value * 0.4, 2)
    (work_dir() / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")


def estimate_minutes(order: Order) -> int:
    if str(settings().get("renderer", "")) == "remotion":
        # motion_video: ~40% of the shots are Z-Image pictures (~110 s each); facts,
        # script, voice and the Remotion render take about 5 minutes together
        pictures = round(max(10, min(28, round(order.duration / 4.2))) * 0.4)
        return max(5, round((300 + pictures * 110 + order.duration * 2) / 60))
    stats = _load_stats()
    scenes = max(4, min(24, round(order.duration / 5)))
    seconds = (
        180
        + scenes * stats.get("seconds_per_image", 350)  # measured: ~5.7 min per image
        + order.duration * stats.get("render_seconds_per_video_second", 6)
    )
    return max(5, round(seconds / 60))


def _download_url(task_id: str) -> str | None:
    template = str(settings().get("download_url_template", "") or "").strip()
    return template.format(task_id=task_id) if template else None


def _notify(message: str, *, title: str, tags: list[str], **kwargs: Any) -> bool:
    cfg = settings()
    return ntfy.publish(
        str(cfg.get("ntfy_server", "https://ntfy.sh")),
        str(cfg.get("ntfy_topic", "")),
        message,
        title=title,
        tags=tags,
        **kwargs,
    )


def _probe_seconds(path: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=False, timeout=60,
        )
        return float(result.stdout.strip())
    except (ValueError, subprocess.TimeoutExpired):
        return 0.0


def make_phone_copy(video: Path, max_mb: float) -> Path | None:
    """720p copy sized to fit an ntfy attachment, so the video opens in the app."""
    seconds = _probe_seconds(video)
    if seconds <= 0:
        return None
    target = video.with_name("phone_video.mp4")
    budget_kbps = max_mb * 8 * 1024 * 1024 / 1000 * 0.9 / seconds  # 10% container headroom
    video_kbps = int(budget_kbps - 96)
    if video_kbps < 400:
        return None  # too long to look decent at this size; the download link still works
    command = [
        utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-i", str(video),
        "-vf", "scale=720:-2", "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", f"{video_kbps}k", "-maxrate", f"{int(video_kbps * 1.2)}k", "-bufsize", f"{video_kbps * 2}k",
        "-threads", str(settings().get("ffmpeg_threads", 2)),
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(target),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=1800)
    except subprocess.TimeoutExpired:
        logger.warning("phone copy took over 30 minutes, given up")
        return None
    if result.returncode != 0 or not target.is_file():
        logger.warning(f"phone copy failed: {result.stderr[-300:]}")
        return None
    if target.stat().st_size > max_mb * 1024 * 1024:
        logger.warning(f"phone copy is {target.stat().st_size / 1e6:.1f} MB, over {max_mb} MB")
        return None
    return target


def _render_choices(task_id: str) -> tuple[str, float]:
    """Background music file and voice speed, including feedback overrides."""
    cfg = settings()
    options = auto_feedback.load_options(task_id)
    choice = str(options.get("bgm", cfg.get("bgm", "random")))
    if choice == "random":
        songs = bgm_service.list_bgm_files()
        offset = int(options.get("bgm_offset", 0))
        choice = songs[(int(task_id.replace("-", "")[:8], 16) + offset) % len(songs)] if songs else ""
    rate = float(options.get("voice_rate") or cfg.get("voice_rate", 1.0))
    return choice, rate


def _task_sources(task_id: str) -> list[str]:
    try:
        return list(json.loads((Path(utils.task_dir()) / task_id / "sources.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return []


def scene_seconds_for(provider) -> float:
    """Shorter shots (more pictures) while the fast GPU worker is online."""
    cfg = settings()
    online = isinstance(provider, RemoteWorkerImageProvider) and provider.worker_online()
    return float(cfg.get("scene_seconds_online" if online else "scene_seconds_offline", 3.5 if online else 5.0))


def _worker_notifier(order: Order) -> Callable[[str, float], None]:
    """Phone messages while an order waits for the laptop image worker."""

    def notify(kind: str, seconds: float) -> None:
        hours = seconds / 3600
        if kind == "waiting":
            _notify(
                f"主题：{order.topic}\n笔记本出图服务没在线，最多等 {hours:.1f} 小时。"
                "笔记本开机并启动出图服务后会自动接着做；等不到就改用服务器的备用模型（画质差一些）。",
                title="等笔记本出图",
                tags=["hourglass"],
            )
        elif kind == "online":
            _notify(f"主题：{order.topic}\n笔记本出图服务上线了，继续出图。", title="继续出图", tags=["rocket"], priority=2)
        elif kind == "fallback":
            _notify(
                f"主题：{order.topic}\n等了 {hours:.1f} 小时笔记本还没上线，改用服务器备用模型出图，画质会差一些。",
                title="改用备用模型",
                tags=["warning"],
            )

    return notify


def last_delivered() -> str | None:
    try:
        return json.loads((work_dir() / "last_delivered.json").read_text(encoding="utf-8"))["task_id"]
    except (OSError, ValueError, KeyError):
        return None


def _notify_done(
    order: Order,
    task_id: str,
    elapsed: float,
    *,
    phone_copy: Path | None = None,
    changes: list[str] | None = None,
) -> None:
    root = Path(utils.task_dir()) / task_id
    plan = workflow.get_storyboard(task_id)
    data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text(encoding="utf-8")))
    version = int(workflow.get_task(task_id).get("version", 1))
    video = root / "output" / "final_video.mp4"
    size_mb = video.stat().st_size / 1024 / 1024
    try:
        seconds = voice.get_audio_duration(str(root / "audio" / "full_voice.mp3"))
    except Exception:
        seconds = 0.0
    facts = "\n".join(data.known_facts[:6])
    changed = f"【本次修改】{'；'.join(changes)}\n\n" if changes else ""
    sources = order.sources or _task_sources(task_id)
    if sources:
        facts_block = (
            f"【片中事实（已联网核实）】\n{facts}\n\n【来源，交作业时可附上】\n"
            + "\n".join(sources[:8])
        )
    else:
        facts_block = f"【片中用到的事实，发布前请核对】\n{facts}"
    message = (
        f"主题：{order.topic}\n"
        f"时长 {seconds:.0f} 秒 · {len(plan.scenes)} 个镜头 · 用时 {elapsed / 60:.0f} 分钟 · 高清版 {size_mb:.0f} MB\n\n"
        f"{changed}"
        f"【发布标题】{plan.publish.title}\n"
        f"【简介】{plan.publish.description}\n"
        f"【标签】{' '.join(plan.publish.hashtags)}\n\n"
        f"{facts_block}\n\n"
        "画面为 AI 生成的示意图。\n"
        f"要修改就发：反馈：……（编号 {task_id[:8]}）"
    )
    url = _download_url(task_id)
    title = (f"视频改好了（第{version}版）：" if version > 1 else "视频做好了：") + plan.publish.title
    attach_limit = float(settings().get("attach_max_mb", 14))
    attachment = video if size_mb <= attach_limit else phone_copy
    cover = root / "output" / "cover.jpg"
    if url and not settings().get("attach_when_link", False):
        # The permanent link is enough for the video; ntfy.sh attachments expire
        # after a few hours and count against a per-sender quota (HTTP 413 when
        # exceeded). The small cover image is attached instead.
        attachment = cover if cover.is_file() and settings().get("push_cover", True) else None
    # Same route as the video, served by nginx: the app only previews attachments.
    cover_url = url.replace("final_video.mp4", "cover.jpg") if url and cover.is_file() else None
    sent = False
    if attachment is not None:
        if attachment == cover:
            note = "\n\n附件是封面图（标题在中间）。点“Download cover”下载封面，“Download video”下载视频。"
        elif attachment == phone_copy and url:
            note = "\n\n附件是手机版（720p），高清版点“Download video”。"
        else:
            note = ""
        sent = _notify(
            message + note, title=title[:80], tags=["clapper"], click=url, download_url=url,
            cover_url=cover_url, attachment=attachment,
        )
    if not sent:
        if not url:
            message += f"\n\n视频超过 {attach_limit:.0f} MB 且没有配置下载链接，文件在服务器：{video}"
        _notify(message, title=title[:80], tags=["clapper"], click=url, download_url=url, cover_url=cover_url)
    (work_dir() / "last_delivered.json").write_text(
        json.dumps({"task_id": task_id, "title": plan.publish.title, "version": version}, ensure_ascii=False),
        encoding="utf-8",
    )


def _self_check(task_id: str) -> None:
    """Advisory: a failed check must never stop the video."""
    try:
        notes = workflow.self_check_storyboard(task_id)
        workflow._update_manifest(task_id, self_check=notes)
    except Exception as exc:
        logger.warning(f"storyboard self check skipped: {type(exc).__name__}: {exc}")


def apply_llm_settings(cfg: dict) -> None:
    """Unattended runs can wait for a reasoning model to finish; these overrides
    live only in this process (auto_video never saves the config file)."""
    config.app["deepseek_max_tokens"] = int(cfg.get("llm_max_tokens", 16384))
    config.app["deepseek_timeout"] = float(cfg.get("llm_timeout", 300))
    if cfg.get("llm_model"):
        provider = config.app.get("llm_provider", "")
        config.app[f"{provider}_model_name"] = str(cfg["llm_model"])


def run_order(order: Order, *, notify: bool = True, order_path: Path | None = None) -> str:
    """Run one order to a finished video; returns the storyboard task id."""
    cfg = settings()
    apply_llm_settings(cfg)
    if order.url:
        from app.services import video_digest  # a link to summarise, not a video to make

        return video_digest.run_order(order, notify=notify, order_path=order_path)
    if order.kind == "journal":
        from app.services import journal_video  # a new study, introduced with its source

        return journal_video.run_order(order, notify=notify, order_path=order_path)
    if str(cfg.get("renderer", "")) == "remotion" and not order.feedback:
        from app.services import motion_video  # animated explainer: Remotion + Z-Image

        return motion_video.run_order(order, notify=notify, order_path=order_path)
    started = time.monotonic()
    stage = "brief"
    task_id = order.task_id
    try:
        provider = make_image_provider(cfg)
        if task_id is None:
            data = build_input(order, scene_seconds=scene_seconds_for(provider))
            task_id, root = workflow._initialize_task(data)
            if order.sources:
                (root / "sources.json").write_text(json.dumps(order.sources, ensure_ascii=False), encoding="utf-8")
            order.task_id = task_id
            if order_path is not None:
                order_path.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
        root = Path(utils.task_dir()) / task_id
        new_script = False
        if not (root / "storyboard.json").is_file():  # new task, or resumed after a script failure
            stage = "script"
            data = StoryboardInput.model_validate(json.loads((root / "input.json").read_text(encoding="utf-8")))
            for attempt in range(1, 4):
                try:
                    workflow._generate_initialized_task(task_id, root, data)
                    workflow._update_manifest(task_id, error=None)  # clear earlier attempts
                    new_script = True
                    break
                except (StoryboardGenerationError, StoryboardValidationError) as exc:
                    logger.warning(f"storyboard attempt {attempt}/3 failed: {exc}")
                    if attempt == 3:
                        raise
        logger.info(f"order {order.order_id or '-'}: task {task_id}, topic {order.topic!r}")
        changes = None
        if order.feedback:
            stage = "feedback"
            changes = auto_feedback.apply_feedback(task_id, order.feedback)["changes"]
            order.feedback = ""  # applied: a retry must not apply it twice
            if order_path is not None:
                order_path.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
            new_script = True
        if new_script and cfg.get("self_check", True):
            stage = "check"
            _self_check(task_id)
        stage = "images"
        workflow.prepare_title_cards(task_id)
        before = workflow.get_task(task_id)["usage"]["image_generations"]
        images_started = time.monotonic()
        if isinstance(provider, RemoteWorkerImageProvider):
            # Wait for the laptop only as long as the order can still finish with
            # the slow fallback afterwards (pictures plus voice and render).
            pictures = sum(
                1 for scene in workflow.get_storyboard(task_id).scenes
                if scene.image_source not in ("title_card", "info_card")
            )
            reserve = pictures * float(cfg.get("fallback_seconds_per_image", 420)) + 2400
            budget = float(cfg.get("order_timeout", 25200)) - (time.monotonic() - started) - reserve
            provider.max_wait = max(0.0, budget)
            provider.on_event = _worker_notifier(order) if notify else None
        workflow.generate_images(task_id, provider=provider)
        generated = workflow.get_task(task_id)["usage"]["image_generations"] - before
        if generated:
            _update_stats(seconds_per_image=(time.monotonic() - images_started) / generated)
        workflow.prepare_title_cards(task_id)  # redraw the ending over the last real shot
        stage = "render"
        bgm_choice, voice_rate = _render_choices(task_id)
        phone_copy = None
        with resource_guard.heavy_job_lock(cfg, label="render"):
            resource_guard.wait_for_capacity(cfg, label="render")
            render_started = time.monotonic()
            workflow.render_task(
                task_id,
                voice_name=str(cfg.get("voice_name") or config.ui.get("voice_name") or "zh-CN-YunjianNeural-Male"),
                voice_rate=voice_rate,
                bgm_choice=bgm_choice,
            )
            final_video = root / "output" / "final_video.mp4"
            needs_attachment = not _download_url(task_id) or cfg.get("attach_when_link", False)
            if needs_attachment and final_video.stat().st_size > float(cfg.get("attach_max_mb", 14)) * 1024 * 1024:
                phone_copy = make_phone_copy(final_video, float(cfg.get("attach_max_mb", 14)))
        _update_stats(render_seconds_per_video_second=(time.monotonic() - render_started) / max(order.duration, 1))
        if notify:
            _notify_done(order, task_id, time.monotonic() - started, phone_copy=phone_copy, changes=changes)
        logger.info(f"order done: task {task_id} in {(time.monotonic() - started) / 60:.1f} min")
        return task_id
    except Exception as exc:
        logger.exception(f"order failed at {stage}: {exc}")
        if notify:
            retry = f"\n\n回复“重试 {task_id[:8]}”从断点继续，已生成的图片不会重做。" if task_id else ""
            _notify(
                f"主题：{order.topic}\n阶段：{stage}\n原因：{str(exc)[:400]}{retry}",
                title=f"视频失败：{order.topic[:24]}",
                tags=["warning"],
            )
        raise


# ---------------------------------------------------------------- order queue


def enqueue_daily(today: str | None = None) -> Order | None:
    """Queue the next unused topic from daily_topics.json, at most once per day."""
    path = work_dir() / "daily_topics.json"
    try:
        topics = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning(f"no daily topic list at {path}")
        return None
    today = today or datetime.now().strftime("%Y-%m-%d")
    if any(item.get("date") == today for item in topics):
        return None  # already queued today (cron re-run or manual run)
    max_age = int(settings().get("max_fact_age_days", 365))

    def usable(item: dict) -> bool:
        """Not used yet, not on hold, and its changing facts are not too old."""
        if item.get("date") or item.get("hold"):
            return False
        if item.get("volatile") and item.get("verified"):
            try:
                age = (datetime.fromisoformat(today) - datetime.fromisoformat(str(item["verified"]))).days
            except ValueError:
                return True
            if age > max_age:
                logger.info(f"daily topic skipped, facts {age} days old: {item.get('topic')}")
                return False
        return True

    upcoming = next((item for item in topics if usable(item)), None)
    if upcoming is None:
        _notify("每日视频的选题已经全部做完了，发新选题给我或者让 Claude 再列一批。", title="选题用完了", tags=["warning"])
        return None
    order = Order(
        topic=str(upcoming["topic"])[:500],
        duration=int(upcoming.get("duration") or settings().get("default_duration", 60)),
        facts=[str(fact) for fact in upcoming.get("facts") or []],
        order_id=f"daily-{today}",
        sources=[str(source) for source in upcoming.get("sources") or []],
    )
    enqueue(order)
    upcoming["date"] = today
    path.write_text(json.dumps(topics, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"daily topic queued: {order.topic}")
    return order


def enqueue(order: Order) -> Path:
    path = work_dir("queue") / f"{datetime.now():%Y%m%d-%H%M%S}-{order.order_id or 'cli'}.json"
    partial = path.with_suffix(".partial")  # the worker never sees a half-written order
    partial.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(partial, path)
    return path


def queued() -> list[Path]:
    return sorted(work_dir("queue").glob("*.json"))


def _orders_today(*, links: bool = False) -> int:
    """Today's video orders, or with ``links`` today's video links to summarise."""
    today = datetime.now().strftime("%Y%m%d")
    count = 0
    for folder in ("queue", "done", "failed"):
        for path in work_dir(folder).glob(f"{today}-*.json"):
            try:
                is_link = bool(json.loads(path.read_text(encoding="utf-8")).get("url"))
            except (OSError, ValueError):
                is_link = False
            count += is_link == links
    return count


def _motion_root(task_id: str) -> Path:
    """Where motion_video and journal_video keep a task (storyboard tasks are under utils.task_dir())."""
    return Path(utils.storage_dir("motion"), task_id)


def _find_task(prefix: str) -> str | None:
    for base in (Path(utils.task_dir()), _motion_root("")):
        for root in base.iterdir() if base.is_dir() else []:
            if root.is_dir() and root.name.startswith(prefix):
                return root.name
    return None


def _queue_retry(prefix: str, message_id: str) -> None:
    """"重试 1a2b3c4d": the task goes on from where it stopped. A journal video stays a journal
    order, so its English version is still made afterwards."""
    task_id = _find_task(prefix)
    motion = bool(task_id) and (_motion_root(task_id) / "input.json").is_file()
    root = _motion_root(task_id) if motion else Path(utils.task_dir()) / (task_id or "-")
    if not task_id or not (root / "input.json").is_file():
        _notify(f"没找到任务 {prefix}（或者它还没开始写稿，重新发一次主题就行）。", title="重试失败", tags=["warning"])
        return
    if motion and (root / "english_of.txt").is_file():  # an English version: made again from its Chinese video
        chinese = (root / "english_of.txt").read_text(encoding="utf-8").strip()
        _notify(f"{prefix} 是英文版，重做英文版请回复“重试 {chinese[:8]}”（中文版会再推送一次）。", title="重试失败", tags=["warning"])
        return
    topic = json.loads((root / "input.json").read_text(encoding="utf-8"))["topic"]
    journal = motion and (root / "journal.json").is_file()
    enqueue(Order(topic=f"期刊：{topic}" if journal else topic, order_id=message_id, task_id=task_id,
                  kind="journal" if journal else ""))
    _notify(f"从断点继续：{topic}", title="已加入队列", tags=["inbox_tray"])


_current: dict[str, Any] = {}


def _describe(order: dict) -> str:
    if order.get("url"):
        return f"视频总结：{order['url'][:60]}"
    if order.get("kind") == "journal":
        return f"期刊视频：{order['topic'][:60]}"
    return f"修改：{order['topic']}" if order.get("feedback") else order["topic"]


def _waiting() -> list[Path]:
    """Queued orders that are not the one currently running."""
    return [path for path in queued() if path.name != _current.get("file")]


def _status_text() -> str:
    lines = []
    if _current:
        minutes = (time.monotonic() - _current["started"]) / 60
        lines.append(f"正在做：{_current['label']}（已用 {minutes:.0f} 分钟）")
    waiting = [_describe(json.loads(path.read_text(encoding="utf-8"))) for path in _waiting()]
    lines.append(f"排队：{len(waiting)} 个" + ("".join(f"\n· {label}" for label in waiting[:5])))
    return "\n".join(lines)


def _cancel_latest() -> None:
    waiting = _waiting()
    if not waiting:
        _notify("没有排队中的订单可以取消（正在做的那条不能取消）。", title="取消", tags=["clipboard"])
        return
    path = waiting[-1]
    label = _describe(json.loads(path.read_text(encoding="utf-8")))
    os.replace(path, work_dir("cancelled") / path.name)
    _notify(f"已取消：{label}", title="已取消", tags=["wastebasket"])


def _queue_feedback(task_hint: str | None, instruction: str, message_id: str) -> None:
    task_id = _find_task(task_hint) if task_hint else last_delivered()
    if not task_id or not (Path(utils.task_dir()) / task_id / "storyboard.json").is_file():
        animated = (_motion_root(task_id).is_dir() if task_id
                    else not task_hint and str(settings().get("renderer", "")) == "remotion")
        if animated:  # auto_feedback only knows the storyboard pipeline's tasks
            _notify("动画视频和期刊视频还不能用“反馈”修改。想改就重新发主题（把要求写进去），或者直接告诉 Claude。",
                    title="反馈没有生效", tags=["warning"])
            return
        _notify(
            "没找到要修改的视频。" + ("" if task_hint else "还没有做好的视频；") + "\n" + HELP_TEXT,
            title="反馈没有生效",
            tags=["warning"],
        )
        return
    root = Path(utils.task_dir()) / task_id
    topic = json.loads((root / "input.json").read_text(encoding="utf-8"))["topic"]
    title = json.loads((root / "storyboard.json").read_text(encoding="utf-8"))["publish"]["title"]
    enqueue(Order(topic=topic, order_id=message_id, task_id=task_id, feedback=instruction))
    _notify(
        f"修改对象：{title}（编号 {task_id[:8]}）\n你的反馈：{instruction}\n\n"
        "只重画受影响的镜头，没改动的直接复用；改好后在这里推送新版本。",
        title="收到反馈，开始修改",
        tags=["pencil2"],
    )


def _queue_journal(text: str, message_id: str, cfg: dict) -> None:
    """"期刊" (optionally "期刊 睡眠" or "期刊 <link>"): a video about a new study."""
    if len(queued()) >= int(cfg.get("max_queue", 5)):
        _notify("队列已满，等前面的做完再发吧。发“状态”可以看进度。", title="没有接单", tags=["warning"])
        return
    if _orders_today() >= int(cfg.get("max_orders_per_day", 6)):
        _notify("今天的视频数量已到上限，明天再发吧。", title="没有接单", tags=["warning"])
        return
    order = Order(topic=text.strip()[:500], duration=int(cfg.get("journal_duration", 60)), order_id=message_id, kind="journal")
    position = len(_waiting()) + (1 if _current else 0) + 1
    enqueue(order)
    hint = JOURNAL_ORDER.match(text).group(3).strip()
    _notify(
        f"{'方向：' + hint if hint else '方向：不限（健康、人际、生活）'}\n"
        f"排在第 {position} 个，大约 {estimate_minutes(order) + 2} 分钟后做好（不含排队）。\n"
        "先挑一篇有点反常识的研究（新的或经典的），开头介绍期刊和论文首页，做好后推送下载链接。",
        title="收到，去找期刊文章",
        tags=["inbox_tray"],
    )


def _queue_link(text: str, message_id: str, cfg: dict) -> None:
    """A message with a link: summarise that video (video_digest) instead of making one."""
    from app.services.video_digest import URL

    url = URL.search(text).group(0)
    if len(queued()) >= int(cfg.get("max_queue", 5)):
        _notify("队列已满，等前面的做完再发吧。发“状态”可以看进度。", title="没有接单", tags=["warning"])
        return
    if _orders_today(links=True) >= int(cfg.get("max_digests_per_day", 20)):
        _notify("今天总结的视频数量已到上限，明天再发吧。", title="没有接单", tags=["warning"])
        return
    position = len(_waiting()) + (1 if _current else 0) + 1
    enqueue(Order(topic=text[:500], url=url, order_id=message_id))
    _notify(
        f"链接：{url}\n排在第 {position} 个。一般 5 到 15 分钟做好（长视频更久），"
        "做好后在这里推送总结和全文链接。",
        title="收到链接，开始总结",
        tags=["inbox_tray"],
    )


def handle_message(text: str, message_id: str) -> None:
    """React to one message the user typed into the video topic."""
    cfg = settings()
    text = (text or "").strip()
    if text.lower() in ("", "triggered"):  # ntfy's stand-in for a message sent empty: not an order (2026-11-10)
        return
    if text.lower() in STATUS_WORDS:
        _notify(_status_text(), title="视频队列", tags=["clipboard"])
        return
    if text.lower() in CANCEL_WORDS:
        _cancel_latest()
        return
    from app.services import douyin, journal_video

    if (text or "").strip() in {"视频号登录", "登录视频号", "视频号扫码"}:  # the QR code of 视频号助手 (2026-11-30)
        import threading

        from app.services import weixin

        threading.Thread(target=weixin.login, args=(_notify,), daemon=True).start()
        return True
    if douyin.handle_message(text, _notify):  # "抖音登录": the QR code comes back as a picture
        return
    from app.services import tiktok

    if tiktok.handle_message(text, _notify):  # "TikTok登录", the same for TikTok
        return
    if journal_video.handle_reply(text):  # "2" or "换一批" in answer to the morning list of topics
        return
    if journal_video.handle_music_reply(text):  # "音乐 3" / "音乐 不要" after the music preview
        return
    feedback = auto_feedback.parse_feedback(text)
    if feedback:  # only messages that start with 反馈 may change a finished video
        _queue_feedback(feedback[0], feedback[1], message_id)
        return
    if JOURNAL_ORDER.match(text):
        _queue_journal(text, message_id, cfg)
        return
    from app.services.video_digest import URL

    if URL.search(text):
        _queue_link(text, message_id, cfg)
        return
    if len(text.splitlines()[0].strip()) < MIN_TOPIC_CHARS:
        _notify(HELP_TEXT, title="没看懂这条", tags=["grey_question"])
        return
    retry = RETRY_PATTERN.match(text)
    if retry:
        _queue_retry(retry.group(2).lower(), message_id)
        return
    order = parse_order_message(text)
    if order is None:
        return
    order.order_id = message_id
    if len(queued()) >= int(cfg.get("max_queue", 5)):
        _notify("队列已满，等前面的做完再发吧。发“状态”可以看进度。", title="没有接单", tags=["warning"])
        return
    if _orders_today() >= int(cfg.get("max_orders_per_day", 6)):
        _notify("今天的视频数量已到上限，明天再发吧。", title="没有接单", tags=["warning"])
        return
    position = len(_waiting()) + (1 if _current else 0) + 1
    enqueue(order)
    _notify(
        f"主题：{order.topic}\n目标时长：{order.duration} 秒\n"
        f"排在第 {position} 个，大约 {estimate_minutes(order)} 分钟后做好（不含排队）。\n"
        "做好后会在这里推送下载链接。发“状态”随时看进度。",
        title="收到，开始排队",
        tags=["inbox_tray"],
    )


_held_locks: list = []


def _lock_path(path: Path) -> Path:
    return work_dir("locks") / f"{path.stem}.lock"


def _try_lock(path: Path, *, hold: bool):
    """Non-blocking exclusive lock on an order. Returns the open handle (kept
    open while ``hold``), True when free and released again, or None when another
    process holds it. Always "free" where fcntl is unavailable (Windows dev)."""
    try:
        import fcntl
    except ImportError:
        return True
    handle = open(_lock_path(path), "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    if hold:
        _held_locks.append(handle)  # released when the process exits
        return handle
    fcntl.flock(handle, fcntl.LOCK_UN)
    handle.close()
    return True


def finish_order(path: Path, *, ok: bool) -> None:
    if path.exists():
        os.replace(path, work_dir("done" if ok else "failed") / path.name)


def run_order_file(path: Path) -> int:
    """Run one queued order (inside its capped unit) and file it away itself.

    The lock and the self-filing make a listener restart harmless: a restarted
    listener sees the order is still locked and waits instead of starting a
    second copy, and the order is filed even if its listener is gone.
    """
    if _try_lock(path, hold=True) is None:
        logger.warning(f"order already running elsewhere: {path.name}")
        return 3
    order = Order(**json.loads(path.read_text(encoding="utf-8")))
    try:
        run_order(order, order_path=path)
    except Exception:
        finish_order(path, ok=False)
        return 1
    finish_order(path, ok=True)
    return 0


def _read_order(path: Path) -> dict | None:
    """The queued order as a dict, or None when the file is not a readable order. Read twice: the
    order process rewrites its own file (task id, topic) and a read can fall in the middle of that."""
    for attempt in (1, 2):
        try:
            order = json.loads(path.read_text(encoding="utf-8"))
            Order(**order)
            return order
        except (OSError, ValueError, TypeError):
            if attempt == 1:
                time.sleep(1)
    return None


def _run_queued(path: Path) -> None:
    """Run one queued order in its own capped process, then file it away."""
    cfg = settings()
    order = _read_order(path)
    if order is None:  # unreadable: set aside, or the worker would try this one file forever
        logger.error(f"queued order is not readable, moved to failed/: {path.name}")
        finish_order(path, ok=False)
        return
    _current.update(label=_describe(order), file=path.name, started=time.monotonic())
    if _try_lock(path, hold=False) is None:  # survivor of a listener restart
        logger.info(f"order still running from before a restart, waiting: {path.name}")
        while _try_lock(path, hold=False) is None:
            time.sleep(15)
        _current.clear()
        return  # it filed itself; if it crashed instead, the next loop retries it
    command = [sys.executable, str(Path(utils.root_dir()) / "auto_video.py"), "run-order", str(path)]
    unit = f"mpt-video-{int(time.time())}"
    argv, env = resource_guard.limited_command(
        command,
        cfg,
        memory=str(cfg.get("pipeline_memory", "1200M")),
        unit=unit,
    )
    try:
        result = subprocess.run(
            argv, env=env, cwd=utils.root_dir(), timeout=float(cfg.get("order_timeout", 7 * 3600)), check=False
        )
        ok = result.returncode == 0
        if result.returncode == 3:  # lost a race for the order's lock: whoever holds it files the order
            return
        if not ok and path.exists():
            # The order process files and reports its own failures; still in the queue means it was
            # killed (memory cap, a crash) before it could, and nobody has told the user.
            task_id = (_read_order(path) or {}).get("task_id") or ""
            retry = f"回复“重试 {task_id[:8]}”可以从断点继续。" if task_id else "可以重新发一次。"
            logger.error(f"order process died without filing its order (exit {result.returncode}): {path.name}")
            _notify(f"{_describe(order)}\n做到一半进程被中断了（退出码 {result.returncode}，多半是内存不够或被系统停掉）。{retry}",
                    title="视频失败", tags=["warning"])
    except subprocess.TimeoutExpired:
        ok = False
        # Killing the client does not stop the systemd unit doing the work: stop
        # it, or the "failed" order keeps running and competes with the next one.
        if argv[0] != command[0]:  # ran under the limited-run wrapper
            resource_guard.stop_unit(unit)
        try:
            task_id = json.loads(path.read_text(encoding="utf-8")).get("task_id") or ""
        except (OSError, ValueError):
            task_id = ""
        retry = f"回复“重试 {task_id[:8]}”可以从断点继续。" if task_id else ""
        _notify(f"主题：{order['topic']}\n超过时间上限被停止。{retry}", title="视频失败", tags=["warning"])
    finally:
        _current.clear()
    finish_order(path, ok=ok)  # normally already filed by the order process itself


def _worker(stop: threading.Event) -> None:
    while not stop.is_set():
        pending = queued()
        if not pending:
            stop.wait(10)
            continue
        try:
            _run_queued(pending[0])
        except Exception:
            logger.exception("queue worker error")
            stop.wait(30)


def listen() -> None:
    """Take orders from the ntfy video topic forever (run as a systemd service)."""
    cfg = settings()
    server = str(cfg.get("ntfy_server", "https://ntfy.sh"))
    topic = str(cfg.get("ntfy_topic", "")).strip()
    if not topic:
        raise SystemExit("[auto_video] ntfy_topic is not configured")
    state_path = work_dir() / "listener.json"
    try:
        last_id = json.loads(state_path.read_text(encoding="utf-8")).get("last_id")
    except (OSError, ValueError):
        last_id = None
    stop = threading.Event()
    threading.Thread(target=_worker, args=(stop,), name="video-queue", daemon=True).start()
    logger.info(f"listening for video orders on {server}/{topic[:6]}…")
    backoff = 5
    while True:
        try:
            for event in ntfy.stream(server, topic, since=last_id):
                backoff = 5
                if event.get("event") != "message":
                    continue
                last_id = event.get("id") or last_id
                state_path.write_text(json.dumps({"last_id": last_id}), encoding="utf-8")
                if ntfy.BOT_TAG in (event.get("tags") or []):
                    continue
                try:
                    handle_message(event.get("message", ""), event.get("id", ""))
                except Exception:
                    logger.exception("failed to handle order message")
        except Exception as exc:
            logger.warning(f"ntfy stream dropped ({type(exc).__name__}: {exc}); reconnecting in {backoff}s")
        time.sleep(backoff)
        backoff = min(backoff * 2, 120)
