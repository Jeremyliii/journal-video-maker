"""Topic → animated explainer video: Remotion motion graphics + Z-Image illustrations.

Flow: brief (facts) → fact check → voiceover → animated storyboard → voice → pictures →
Remotion render → cover → ntfy. Every step writes its result into the task folder
(storage/motion/<task_id>), so a failed run resumes where it stopped.

The brief and voiceover prompts are the storyboard pipeline's own, so the content
rules (facts only, question opening, fixed ending) are unchanged. Figures in the facts
must be found on Wikipedia or are removed (fact_check); figures in the script must come
from the facts (one rewrite, then they are flagged in the delivery message); numbers
shown on screen must appear in the facts a scene cites, or the scene becomes a plain
statement instead of showing a made-up figure.

Enable for ntfy orders with ``[auto_video] renderer = "remotion"``. Run one by hand:
    .venv/bin/python -m app.services.motion_video "欧洲自行车为什么总被偷" --duration 90
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger
from PIL import Image

from app.config import config
from app.models.storyboard import StoryboardInput
from app.models.storyboard_exception import SceneRenderError, StoryboardValidationError
from app.services import fact_check, local_llm, pronounce, script_review, stock_photos
from app.services import storyboard_workflow as workflow
from app.services import voice
from app.services.image_providers import ZImageProvider
from app.services.motion_prompts import (
    BRIEF_FIGURES_RULE,
    HOOK_RULE,
    ICONS,
    JOURNAL_ENDING,
    JOURNAL_HOOK_RULE,
    JOURNAL_REVIEW_GOAL,
    JOURNAL_RULE,
    PAPER_SCENE_GUIDE,
    STANCE_RULE,
    TOPIC_ENDING,
    TOPIC_REVIEW_GOAL,
    build_journal_voiceover_prompt,
    build_length_fix_prompt,
    build_polish_prompt,
    build_motion_storyboard_prompt,
    ending_of,
)
from app.services.storyboard_prompts import build_voiceover_prompt
from app.utils import utils

FPS = 30
SCENE_LEAD = 0.1  # cut to the next scene this much before its first word
REMOTION_DIR = Path(__file__).resolve().parents[2] / "remotion"
PICTURE_TYPES = {"hook", "illustration"}
DATA_TYPES = {"number", "percent", "bars", "compare", "map"}
SCENE_TYPES = PICTURE_TYPES | DATA_TYPES | {"list", "statement", "icon", "ending", "paper"}
DEFAULT_STYLE = "editorial news illustration, soft cinematic light, muted natural colors, detailed, high quality"
PICTURE_SUFFIX = "no text, no watermark"
NUMBER = re.compile(r"\d+(?:\.\d+)?")
FACT_ID = re.compile(r"^F\d+[：:]\s*")
FIGURE = re.compile(r"\d+(?:\.\d+)?(?:%|万|亿|千|百)*")
PUNCTUATION = re.compile(r"[\s，。！？、,.!?：:；;“”\"'‘’（）()《》…—\-]")
# Book-title marks make the voice pause and stress the name like a quotation, which is
# not wanted: the voice reads 《情绪》 as plain 情绪; captions keep the marks.
VOICE_DROP = str.maketrans("", "", "《》")


def settings() -> dict:
    return config.auto_video


def task_root(task_id: str) -> Path:
    path = Path(utils.storage_dir("motion", create=True), task_id)
    for name in ("audio", "images", "public", "output"):
        (path / name).mkdir(parents=True, exist_ok=True)
    return path


def _write(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _journal(root: Path) -> dict | None:
    """The paper behind a journal video (journal_video.py), or None for a topic video."""
    path = root / "journal.json"
    return _read(path) if path.is_file() else None


def _lang(root: Path | None) -> str:
    """"en" for an English version made by english_version.py (lang.txt), else "zh"."""
    path = root / "lang.txt" if root is not None else None
    return path.read_text(encoding="utf-8").strip() if path is not None and path.is_file() else "zh"


def _ending(root: Path | None) -> str:
    """The fixed last sentence: journal videos close on "知识"."""
    return JOURNAL_ENDING if root is not None and _journal(root) is not None else TOPIC_ENDING


# ------------------------------------------------------------------ storyboard


def _numbers(text: str) -> set[str]:
    # "1,318 名参与者" in a fact is the 1318 on screen (2026-11-01: the jealousy video's "一共有1318人参加"
    # lost its number because the fact's 1,318 read as 1 and 318)
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text or "")
    return {n.rstrip("0").rstrip(".") if "." in n else n for n in NUMBER.findall(text)}


def _shown_numbers(scene: dict) -> set[str]:
    """Numbers the viewer will read on screen in this scene."""
    data = scene.get("data") or {}
    shown = _numbers(scene.get("headline", "")) | _numbers(scene.get("text", ""))
    kind = scene["type"]
    if kind == "number":
        shown |= _numbers(str(data.get("count_to", ""))) | _numbers(data.get("label", "")) | _numbers(data.get("note", ""))
    elif kind == "percent":
        shown |= _numbers(data.get("display", "")) | _numbers(data.get("label", ""))
        if not data.get("display"):
            shown |= _numbers(str(data.get("value", "")))
    elif kind == "bars":
        for item in data.get("items") or []:
            shown |= _numbers(str(item.get("display") or item.get("value", ""))) | _numbers(item.get("label", ""))
    elif kind == "compare":
        for side in (data.get("left") or {}, data.get("right") or {}):
            for key in ("label", "value", "note"):
                shown |= _numbers(str(side.get(key, "")))
    elif kind == "map":
        shown |= _numbers(str(data.get("value", ""))) | _numbers(data.get("label", ""))
    return shown


def _icon(name: Any) -> str:
    name = str(name or "").strip()
    return ICONS.get(name, name if name in ICONS.values() else "")


def _as_statement(scene: dict, reason: str) -> dict:
    logger.warning(f"scene {scene['scene_id']} ({scene['type']}) shown as statement: {reason}")
    text = scene.get("headline") or PUNCTUATION.sub("", scene["voice_text"])[:16]
    return {**scene, "type": "statement", "text": NUMBER.sub("", text)[:16] or "…", "data": {}, "source": ""}


MAX_JOURNAL_PICTURES = 5  # full-screen pictures in a journal video (4 until 2026-11-14), real photos first
MAX_PAPER_SCROLLS = 2     # paper shots in the body, the page scrolling under a short headline
# Shots that are words and figures get a picture behind them, dimmed and slowly moving (black cards
# with only captions popping up are dull to watch): their sd_prompt is that picture.
BACKGROUND_TYPES = {"statement", "icon", "list", "compare", "number", "percent", "bars"}
BACKGROUND_SIZE = "576x1024"  # behind text and dimmed: a quarter of the pixels, drawn about three times as fast


def sanitize_scenes(raw: Any, full_voiceover: str, facts: list[str], *, paper: bool = False) -> list[dict]:
    """Validated scenes. ``paper``: a journal video, which opens on the paper itself — the
    hook question over its first page, then the source — and uses few pictures."""
    if not isinstance(raw, list) or len(raw) < 3:
        raise StoryboardValidationError("storyboard needs at least 3 scenes", stage="storyboard", retryable=True)
    joined = "".join(str(item.get("voice_text", "")) for item in raw if isinstance(item, dict))
    if PUNCTUATION.sub("", joined) != PUNCTUATION.sub("", full_voiceover):
        raise StoryboardValidationError("scene voice_text does not add up to the voiceover", stage="storyboard", retryable=True)
    fact_texts = {}
    for index, fact in enumerate(facts, 1):
        label = re.match(r"^(F\d+)[：:]", fact)
        fact_texts[label.group(1) if label else f"F{index}"] = FACT_ID.sub("", fact)  # ids are labels, not figures
    scenes = []
    for index, item in enumerate((x for x in raw if isinstance(x, dict) and str(x.get("voice_text", "")).strip()), 1):
        kind = str(item.get("type") or "statement").strip()
        scene = {
            "scene_id": index,
            "voice_text": str(item["voice_text"]).strip(),
            "type": kind if kind in SCENE_TYPES else "statement",
            "headline": str(item.get("headline") or "").strip()[:26],  # 16 except the opening question, below
            "text": str(item.get("text") or "").strip()[:24],
            "icon": _icon(item.get("icon")),
            "sd_prompt": str(item.get("sd_prompt") or "").strip(),
            "photo_query": str(item.get("photo_query") or "").strip()[:80] if paper else "",
            "data": item.get("data") if isinstance(item.get("data"), dict) else {},
            "source": str(item.get("source") or "").strip()[:40],
            "fact_ids": [str(f).strip().upper() for f in item.get("fact_ids") or [] if str(f).strip()],
        }
        for side in ("left", "right"):
            if isinstance(scene["data"].get(side), dict):
                scene["data"][side] = {**scene["data"][side], "icon": _icon(scene["data"][side].get("icon"))}
        scenes.append(scene)
    scenes[0]["type"] = "hook"
    scenes[-1]["type"] = "ending"
    scrolls = 0
    for index, scene in enumerate(scenes[1:-1], 1):
        if scene["type"] == "paper":
            # besides the first two, the paper may come back twice in the body (scrolling), never twice in a row
            again = paper and index >= 3 and scrolls < MAX_PAPER_SCROLLS and scenes[index - 1]["type"] != "paper"
            if again:
                scrolls += 1
                scene["data"] = {"mode": "scroll"}
            else:
                scene["type"] = "statement"
    if paper and len(scenes) > 2:
        scenes[0].update(type="paper", data={"mode": "hook"})
        scenes[1].update(type="paper", data={"mode": "source"})
        pictures = [s for s in scenes[2:-1] if s["type"] == "illustration"]
        for extra in pictures[MAX_JOURNAL_PICTURES:]:
            extra["type"] = "statement"
    opening = scenes[0]
    # The big words of the first shot are the spoken question itself: shortened versions
    # read like broken sentences ("每天喝咖啡越喝越胖，真怪糖吗？").
    question = re.split(r"(?<=[？?])", opening["voice_text"])[0].strip()
    if question.endswith(("？", "?")) and len(question) <= 30:
        opening["headline"] = question
    elif not opening["headline"]:
        opening["headline"] = question[:26]
    for scene in scenes[1:]:
        scene["headline"] = scene["headline"][:16]
    all_figures = set().union(set(), *(_numbers(FACT_ID.sub("", f)) for f in facts))
    for i, scene in enumerate(scenes):
        if scene["type"] == "paper":
            if not _numbers(scene["headline"]) <= all_figures:
                scene["headline"] = ""  # the journal and the page still say where it is from
            continue
        if scene["type"] == "illustration" and not (scene["sd_prompt"] or scene["photo_query"]):
            scenes[i] = _as_statement(scene, "no picture prompt")
        problem = _number_problem(scenes[i], fact_texts)
        if problem:
            scenes[i] = _as_statement(scenes[i], problem)
    for scene in scenes:
        if scene["type"] == "statement" and not (scene["text"] or scene["headline"]):
            # the LLM left the big words empty: show the first clause of what is being said
            scene["text"] = re.split(r"[，。！？；：,.!?;:]", scene["voice_text"])[0][:16]
    return scenes


def _number_problem(scene: dict, fact_texts: dict[str, str]) -> str | None:
    """Why the numbers on screen are not backed by the facts the scene cites, or None.

    A scene without fact_ids is matched to the facts that hold all of its numbers.
    For a counter with a unit (万, 亿, %, 千) the fact must have the same number with
    the same unit, so 92.8 with suffix 万辆 never passes on a fact that says 92.8 亿.
    """
    shown = _shown_numbers(scene)
    if not shown:
        return None
    cited = [fact_texts[f] for f in scene.get("fact_ids", []) if f in fact_texts]
    if not cited:
        cited = [text for text in fact_texts.values() if shown <= _numbers(text)]
        scene["fact_ids"] = [f for f, text in fact_texts.items() if text in cited]
    unsupported = shown - set().union(set(), *(_numbers(text) for text in cited))
    if unsupported:
        return f"numbers not in the cited facts: {sorted(unsupported)}"
    if scene["type"] == "number":
        data = scene["data"]
        unit = next((u for u in ("万", "亿", "%", "千") if str(data.get("suffix") or "").startswith(u)), "")
        value = next(iter(_numbers(str(data.get("count_to", "")))), "")
        if unit and value:
            pattern = re.compile(rf"(?<![\d.]){re.escape(value)}(?:\.0+)?\s*{re.escape(unit)}")
            if not any(pattern.search(text) for text in cited):
                return f"{value}{unit} does not match the unit in the cited facts"
    return None


def _request_voiceover(prompt: str, data: StoryboardInput, task_id: str, stage: str, *,
                       ending: str = TOPIC_ENDING) -> dict:
    voiceover = workflow._request_json(prompt, task_id=task_id, stage=stage)
    if not isinstance(voiceover, dict) or not {"full_voiceover", "title"} <= set(voiceover):
        raise StoryboardValidationError("voiceover JSON is missing fields", stage=stage, retryable=True)
    return workflow._enforce_fixed_ending(workflow._enforce_question_opening(data, voiceover), ending)


def _stray_figures(voiceover: dict, data: StoryboardInput) -> list[str]:
    """Figures in the script, title or description that no known fact backs."""
    text = "\n".join(str(voiceover.get(key) or "") for key in ("full_voiceover", "title", "cover_text", "description"))
    return fact_check.unsourced(text, data.known_facts)


def write_script(prompt: str, data: StoryboardInput, task_id: str, *, ending: str = TOPIC_ENDING) -> dict:
    """The voiceover; one rewrite when it uses figures the facts don't have."""
    voiceover = _request_voiceover(prompt, data, task_id, "script", ending=ending)
    stray = _stray_figures(voiceover, data)
    if stray:
        logger.warning(f"script uses figures without a fact: {stray}; asking for one rewrite")
        retry = _request_voiceover(
            prompt + f"\n\n上一版口播用了 known_facts 里没有的数字：{'、'.join(stray)}。"
            "这些数字没有出处，必须删掉或改成不带数字的说法；只有 known_facts 里的数字可以用。",
            data, task_id, "script", ending=ending,
        )
        if len(_stray_figures(retry, data)) < len(stray):
            voiceover = retry
    return voiceover


def _voice(root: Path, cfg: dict) -> tuple[str, float]:
    """(voice, rate). Journal videos: a lighter voice, a little faster."""
    if _lang(root) == "en":  # English version for TikTok
        return str(cfg.get("english_voice_name") or "en-US-AndrewNeural-Male"), float(cfg.get("english_voice_rate", 1.0))
    if _journal(root) is not None:
        return str(cfg.get("journal_voice_name") or "zh-CN-YunxiNeural-Male"), float(cfg.get("journal_voice_rate", 1.1))
    name = str(cfg.get("voice_name") or config.ui.get("voice_name") or "zh-CN-YunjianNeural-Male")
    return name, float(cfg.get("voice_rate", 1.0))


def _figures_of(voiceover: dict) -> list:
    return sorted(fact_check.figures(f"{voiceover.get('full_voiceover', '')}\n{voiceover.get('title', '')}"))


def _discussion(root: Path | None, task_id: str, data: StoryboardInput, voiceover: dict,
                cfg: dict) -> tuple[dict | None, dict]:
    """GPT and a second reviewer (Claude, else the local model) discuss the script against its facts."""
    paper = _journal(root) if root else None
    facts = [*data.known_facts, f"核心结论：{data.core_conclusion}"]
    if paper:
        facts += [f"研究设计：{paper['study']}"] if paper.get("study") else []
        facts += [f"研究局限：{paper['limitations']}"] if paper.get("limitations") else []
    reviewers = [("Claude", script_review.ask_claude)]
    if local_llm.available():
        reviewers.append(("本地模型", local_llm.chat_json))
    return script_review.discuss(
        voiceover, facts, task_id, hook_rule=JOURNAL_HOOK_RULE if paper is not None else HOOK_RULE,
        goal=JOURNAL_REVIEW_GOAL if paper is not None else TOPIC_REVIEW_GOAL,
        reviewers=reviewers, folder=root / "review" if root else None,
    )


def polish_script(task_id: str, data: StoryboardInput, voiceover: dict, cfg: dict, root: Path | None = None) -> dict:
    """Make the script read fluently, by a real discussion between models rather than a one-way pass.
    GPT and Claude discuss the script (script_review.discuss: can an ordinary viewer follow
    it, opening first); without a Codex login the local model polishes it alone. The paid
    DeepSeek polish runs only with polish_with_api. A pass is kept only if every figure is
    unchanged and the length stays within 15%; the discussion goes to review.json."""
    record: dict = {}

    def discussion(v: dict) -> dict | None:
        final, found = _discussion(root, task_id, data, v, cfg)
        record.update(found)
        if final is None and local_llm.available():  # GPT dropped out: the local model polishes alone
            record["result"] = f"{found.get('result', 'GPT 没有给出改稿')}，改由本地模型单独润色"
            return local_llm.chat_json(build_polish_prompt(v))
        return final

    passes = []
    if cfg.get("polish_with_api", False):  # off by default: costs DeepSeek API money
        passes.append(("deepseek", lambda v: _request_voiceover(build_polish_prompt(v), data, task_id, "polish",
                                                                ending=ending_of(v))))
    if cfg.get("gpt_script_review", True) and script_review.available():
        passes.append(("discussion", discussion))
    elif local_llm.available():  # the free model on this machine (user: no paid API calls for polishing)
        passes.append(("local", lambda v: local_llm.chat_json(build_polish_prompt(v))))
    current, applied = dict(voiceover), []
    for name, ask in passes:
        try:
            candidate = ask(current)
        except Exception as exc:  # a failed polish leaves the script as it was
            logger.warning(f"{name} polish failed: {type(exc).__name__}: {exc}")
            continue
        if not isinstance(candidate, dict) or not str(candidate.get("full_voiceover") or "").strip():
            continue
        if not candidate.get("opening_hook"):  # the new text's own first question, not the old one
            candidate["opening_hook"] = re.split(r"(?<=[？?])", candidate["full_voiceover"])[0]
        candidate = workflow._enforce_fixed_ending(
            workflow._enforce_question_opening(data, {**current, **candidate}), ending_of(current)
        )
        old, new = len(current["full_voiceover"]), len(candidate["full_voiceover"])
        rejected = ""
        if _figures_of(candidate) != _figures_of(current):
            rejected = "改动了数字"
        elif not 0.85 <= new / max(old, 1) <= 1.15:
            rejected = f"字数从 {old} 变成了 {new}"
        if rejected:
            logger.warning(f"{name} polish ignored: {rejected}")
        else:
            current = {**current, **{k: candidate[k] for k in ("opening_hook", "full_voiceover", "title", "cover_text",
                                                               "description", "hashtags") if k in candidate}}
            applied.append(name)
        if name == "discussion":
            record.update(applied=not rejected, rejected=rejected, hook_after=current.get("opening_hook", ""))
    if record and root:
        _write(root / "review.json", record)
    logger.info(f"script polished by: {applied or 'nobody'}")
    return {**current, "polished": applied}


def _spoken_seconds(root: Path, text: str, cfg: dict) -> float:
    path = root / "audio" / "measure.mp3"
    voice_name, rate = _voice(root, cfg)
    if voice.tts(pronounce.for_voice(text, pronounce.learned()).translate(VOICE_DROP), voice_name, rate, str(path)) is None:
        raise SceneRenderError("TTS failed while measuring the script", stage="length", retryable=True)
    if _lang(root) != "en" and cfg.get("tighten_pauses", True):  # measured as it will be voiced: pauses shortened
        _tighten_pauses(path)
    return voice.get_audio_duration(str(path))


def fit_length(
    root: Path, task_id: str, data: StoryboardInput, voiceover: dict, cfg: dict, *, rules: str = STANCE_RULE,
    max_ratio: float | None = None,
) -> dict:
    """Speak the script; if it runs well short of or past the target, ask for a rewrite
    (same facts, same opening and ending) and keep whichever is closer. A rewrite still
    outside the range gets a second try (a 60 s journal video came out at 80 s, 2026-10-27)."""
    target = data.target_duration
    low = float(cfg.get("length_min_ratio", 0.85)) * target
    high = float(max_ratio or cfg.get("length_max_ratio", 1.35)) * target
    measured = _spoken_seconds(root, voiceover["full_voiceover"], cfg)
    for _ in range(2):
        if low <= measured <= high:
            break
        logger.info(f"script speaks {measured:.0f}s for a {target}s target: asking for a rewrite")
        try:
            prompt = build_length_fix_prompt(data, voiceover, measured=measured, target=target, rules=rules)
            fixed = _request_voiceover(prompt, data, task_id, "length", ending=ending_of(voiceover))
            fixed_seconds = _spoken_seconds(root, fixed["full_voiceover"], cfg)
            logger.info(f"rewritten script speaks {fixed_seconds:.0f}s")
            if len(_stray_figures(fixed, data)) > len(_stray_figures(voiceover, data)):
                logger.warning("length rewrite added figures without a fact: kept the original")
            elif abs(fixed_seconds - target) < abs(measured - target):
                voiceover, measured = fixed, fixed_seconds
                continue
        except Exception as exc:  # the original script is still usable
            logger.warning(f"length rewrite skipped: {type(exc).__name__}: {exc}")
        break  # a rewrite that didn't get closer: another one won't either
    return {**voiceover, "measured_seconds": round(measured, 1)}


def make_plan(task_id: str, data: StoryboardInput, voiceover: dict, *, paper: bool = False) -> dict:
    target = max(10, min(28, round(data.target_duration / 4.2)))
    prompt = build_motion_storyboard_prompt(data, voiceover, scene_target=target, extra=PAPER_SCENE_GUIDE if paper else "")
    last_error: Exception | None = None
    for attempt in range(1, 4):
        raw = workflow._request_json(prompt, task_id=task_id, stage="storyboard")
        try:
            scenes = sanitize_scenes(raw.get("scenes") if isinstance(raw, dict) else None, voiceover["full_voiceover"],
                                     data.known_facts, paper=paper)
            break
        except StoryboardValidationError as exc:
            last_error = exc
            logger.warning(f"motion storyboard attempt {attempt}/3 rejected: {exc}")
            prompt += f"\n上次输出不合格：{exc}。请严格按要求重新输出。"
    else:
        raise last_error  # type: ignore[misc]
    cover_scene = raw.get("cover_scene")
    pictures = [s["scene_id"] for s in scenes if s["type"] in PICTURE_TYPES]
    return {
        "title": str(voiceover["title"]).strip(),
        "cover_text": str(voiceover.get("cover_text") or "").strip()[:20],
        "description": str(voiceover.get("description") or ""),
        "hashtags": [str(tag) for tag in voiceover.get("hashtags") or []],
        "full_voiceover": voiceover["full_voiceover"],
        "visual_style": str(raw.get("visual_style") or DEFAULT_STYLE),
        "cover_scene": cover_scene if cover_scene in pictures else (pictures[0] if pictures else None),
        "scenes": scenes,
    }


# ------------------------------------------------------------ voice & captions


QUOTED = re.compile(r"《[^》]{1,30}》|“[^”]{1,20}”")
BREAK_AFTER = "》”的了是在和与就都也"  # a caption may end after these without splitting a word


def _soft_cut(text: str, cut: int) -> int:
    """Pull a hard cut back (by up to 5 characters) to just after a natural break."""
    for i in range(cut, max(4, cut - 5) - 1, -1):
        if text[i - 1] in BREAK_AFTER:
            return i
    return cut


def _safe_cut(text: str, cut: int) -> int:
    """Move a cut out of a figure ("6.98亿") or a quoted name (《期刊》) so neither splits across two captions."""
    for match in [*FIGURE.finditer(text), *QUOTED.finditer(text)]:
        if match.start() < cut < match.end():
            return match.start() if match.start() >= 4 else match.end()
    return cut


def _caption_chunks(text: str, limit: int = 14) -> list[str]:
    """Captions by rule (the fallback when the LLM's split is not usable): a new caption at every comma or
    full stop, long clauses cut near a natural break, and no two- or three-character caption left alone."""
    parts = [p for p in re.split(r"(?<=[，。！？；：,!?;:])", text) if p.strip()]  # not at 、: a list stays together
    chunks: list[str] = []
    for part in parts:
        part = part.strip()
        while len(part) > limit + 4:  # long clause: cut it, but never leave a tiny tail
            cut = _safe_cut(part, _soft_cut(part, limit if len(part) - limit >= 4 else len(part) - 4))
            chunks.append(part[:cut])
            part = part[cut:]
        short = len(_spoken(part)) < 4 and chunks and len(chunks[-1]) + len(part) <= limit + 4  # "量出来" alone
        if chunks and (len(chunks[-1]) + len(part) <= limit or short):
            chunks[-1] += part
        else:
            chunks.append(part)
    return [c.rstrip("，。！？、；：,.!?;:") for c in chunks if c.rstrip("，。！？、；：,.!?;:")]


CAPTION_PROMPT = """你在给竖屏短视频切中文字幕。把下面每一句口播切成几条字幕，观众是边听边看的，断在哪里要和说话的自然停顿一致。

规则：
1. 只在意思自然停顿的地方断。主语和谓语、动词和宾语、修饰语和中心词不要拆到两条里；“发表在”“分清楚”“才哭出来”这类连着说的词更不能拆。
2. 每条一般 6 到 14 个字，最多 16 个字，最少 4 个字。不要留下两三个字的尾巴，宁可并到前一条。
3. 逗号、句号、问号处优先断。两个都很短的分句（加起来不超过 12 个字）意思连着的可以合成一条；意思不连着的不要硬凑。
4. 顿号连接的并列词尽量留在同一条。数字和它的单位、书名号里的名字不能拆。
5. 一个字都不能改、不能增删、不能调换顺序；标点照原样留在字幕里（我会自己去掉行尾标点）。

只返回 JSON，键是句子编号，值是这句切出来的字幕列表，例如 {{"1": ["……", "……"], "2": ["……"]}}。

句子：
{sentences}"""
CAPTION_MAX = 16


def _llm_captions(scenes: list[dict], task_id: str) -> dict[int, list[str]]:
    """Captions split where the sense pauses, by the LLM, because the rule above
    cuts by length and broke "发表｜在《人际关系》" and left "量出来" on its own. A scene is taken only when its
    captions are the scene's own characters in order and none is too long; the rest fall back to the rule."""
    listing = "\n".join(f"{scene['scene_id']}. {scene['voice_text']}" for scene in scenes if scene.get("voice_text"))
    try:
        answer = workflow._request_json(CAPTION_PROMPT.format(sentences=listing), task_id=task_id, stage="captions")
    except Exception as exc:  # noqa: BLE001 (captions by rule are still captions)
        logger.warning(f"caption split by LLM failed, using the rule: {exc}")
        return {}
    good: dict[int, list[str]] = {}
    for scene in scenes:
        lines = answer.get(str(scene["scene_id"])) if isinstance(answer, dict) else None
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            continue
        lines = [line.strip() for line in lines if _spoken(line)]
        same = "".join(_spoken(line) for line in lines) == _spoken(scene["voice_text"])
        if same and lines and all(len(_spoken(line)) <= CAPTION_MAX for line in lines):
            good[scene["scene_id"]] = [line.rstrip("，。！？、；：,.!?;:") for line in lines]
        else:
            logger.warning(f"caption split of scene {scene['scene_id']} not usable, using the rule: {lines}")
    return good


def _caption_chunks_en(text: str, limit: int = 26) -> list[str]:
    """English captions: whole words, at most ``limit`` characters, a new caption after a
    sentence ends (14 characters, as for Chinese, would leave two or three words a line)."""
    chunks: list[str] = []
    line = ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > limit:
            chunks.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
        if line.endswith((".", "?", "!")) and len(line) >= limit // 2:
            chunks.append(line)
            line = ""
    if line:
        chunks.append(line)
    return [c.rstrip(",.;:") for c in chunks if c.rstrip(",.;:")]


def _spoken(text: str) -> str:
    return PUNCTUATION.sub("", text or "")


def _char_times(sub_maker, seconds: float, expected: int) -> list[tuple[float, float]]:
    """(start, end) of every spoken character, from the TTS word boundaries.

    Falls back to spreading the characters evenly when the provider gives no
    word timings (non-edge voices).
    """
    words: list[tuple[str, float, float]] = []
    for cue in getattr(sub_maker, "cues", None) or []:
        words.append((cue.content, cue.start.total_seconds(), cue.end.total_seconds()))
    if not words:
        for text, (start, end) in zip(getattr(sub_maker, "subs", []), getattr(sub_maker, "offset", [])):
            words.append((text, start / 1e7, end / 1e7))
    times: list[tuple[float, float]] = []
    for text, start, end in words:
        chars = _spoken(text)
        for k in range(len(chars)):
            times.append((start + (end - start) * k / len(chars), start + (end - start) * (k + 1) / len(chars)))
    if not times:
        step = seconds / max(1, expected)
        times = [(i * step, (i + 1) * step) for i in range(expected)]
    return times


REWORD_PROMPT = """下面是一段中文短视频配音稿，和其中几处配音引擎怎么都读不顺的地方（它把不该连的字连在一起读了）。
请把每一处换一个顺口的说法，让它不可能被读错：例如“喝含咖啡因的咖啡”改成“喝带咖啡因的咖啡”，“大脑里管动力”改成“大脑里负责动力”，“研究却说”改成“研究却认为”。
要求：意思完全不变；数字、人名、期刊名一个都不能动；只改这一小处，改后的字数和原来相差不超过 4 个字；不要加解释。
只返回 JSON 对象，键是原文里的那一小段（必须和配音稿里的写法一字不差），值是改写后的说法。

读不顺的地方：
{problems}

配音稿：
{script}"""


def _swap_text(value, old: str, new: str):
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_swap_text(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _swap_text(item, old, new) for key, item in value.items()}
    return value


def _reword(plan: dict, problems: list[dict], task_id: str) -> dict[str, str]:
    """{phrase in the script: another way to say it} for the lines the voice cannot read right; only changes
    that keep every figure, stay within four characters of the old length and are really in the script."""
    script = plan["full_voiceover"]
    listing = "\n".join(f"- “{p.get('phrase')}”（读成了 {p.get('wrong')}，应该是 {p.get('right')}）" for p in problems)
    try:
        answer = workflow._request_json(REWORD_PROMPT.format(problems=listing, script=script), task_id=task_id, stage="reword")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"rewording skipped: {exc}")
        return {}
    good = {}
    for before, after in (answer.items() if isinstance(answer, dict) else []):
        before, after = str(before).strip(), str(after).strip()
        if (before and after and before != after and before in script and abs(len(after) - len(before)) <= 4
                and re.findall(r"\d+(?:\.\d+)?", before) == re.findall(r"\d+(?:\.\d+)?", after)):
            good[before] = after
        else:
            logger.warning(f"rewording not usable: {before!r} -> {after!r}")
    return good


FINAL_REVIEW_PROMPT = """你是短视频的配音导演兼审片人。下面这条中文科普短视频马上要公开发到抖音，请你在发之前做最后一遍审查。
你要挑的是观众一听一看就觉得不对劲的地方，不是润色文风。

逐项检查：
1. 配音稿念出来顺不顺：有没有拗口、绕口、单字挤在一起（如“喝含咖啡因的咖啡”）、一句话太长一口气念不完、同一个词在一句里绕着重复。
2. 对照“配音引擎的实际分词”（用 | 隔开）：有没有把不该连的字连在一起读、把一个词从中间读断，导致意思听错。
3. 多音字和容易读错的字：按上下文它该读什么，引擎是否可能读错（如 得 dé/de/děi、长、重、行、还、都、为、便、种、了 liǎo、着）。
4. 病句、语序别扭、口语里没人这么说的书面词。
5. 标题、简介和正文是否一致，有没有前后矛盾、夸大、和正文数字对不上的地方。

输出要求：只返回 JSON：
{{"verdict": "pass 或 fix 或 block",
  "fixes": [{{"phrase": "配音稿里的原文一小段（必须一字不差地出现在配音稿里，尽量短）", "problem": "哪里不对", "rewrite": "改成什么"}}],
  "blockers": ["不能靠改一小处解决、应该先别发的严重问题"],
  "notes": ["可改可不改的小意见"]}}
规则：
- fixes 只收第 1 到 4 项这类“念法”问题（拗口、断句、读音、病句），会被直接替换进稿子重新配音，所以改写必须意思和事实完全不变：
  研究说了什么、没说什么、确定程度都不能动（例如不能把“研究里没提到”改成“研究没有发现”），数字、人名、期刊名一个不能动，改后字数和原来相差不超过 6 个字。
- 第 5 项这类内容问题（前后矛盾、夸大、对不上）不要放进 fixes：严重到不该发的放 blockers，其余放 notes。
- 只是“还可以更好”的不算问题。没有问题就返回 verdict "pass" 和空数组，不要为了显得认真而硬挑。

标题：{title}
简介：{description}

配音稿：
{script}

配音引擎的实际分词：
{words}"""


def final_review(root: Path, plan: dict, spoken_words: list[str]) -> dict:
    """The last look before a Chinese video is rendered and posted, by GPT (a second
    model reads the script before it goes out); Claude takes over when GPT cannot be reached. Returns the review with "fixes" already
    narrowed to those that are safe to apply (really in the script, figures unchanged, about as long)."""
    script = plan["full_voiceover"]
    prompt = FINAL_REVIEW_PROMPT.format(title=plan.get("title", ""), description=plan.get("description", ""), script=script,
                                        words="|".join(spoken_words))
    answer, by = script_review._json(script_review.ask(prompt, f"final-{root.name[:8]}", folder=root / "review")), "gpt"
    if answer is None:
        answer, by = script_review.ask_claude(prompt), "claude"
    if not isinstance(answer, dict):
        return {"by": None, "skipped": True}
    fixes = []
    for item in answer.get("fixes") or []:
        # quoted from the word split now and then, bars and all
        before, after = (str((item or {}).get(key) or "").replace("|", "").strip() for key in ("phrase", "rewrite"))
        item = {**(item or {}), "phrase": before, "rewrite": after}
        usable = (before and after and before != after and before in script and abs(len(after) - len(before)) <= 6
                  and re.findall(r"\d+(?:\.\d+)?", before) == re.findall(r"\d+(?:\.\d+)?", after))
        fixes.append({**item, "applied": bool(usable)})
    return {"by": by, "verdict": str(answer.get("verdict") or ""), "fixes": fixes,
            "blockers": [str(b) for b in answer.get("blockers") or [] if str(b).strip()],
            "notes": [str(n) for n in answer.get("notes") or []]}


PAUSE_KEEP = 0.22   # seconds of a pause that stay as they are
PAUSE_SHARE = 0.35  # of what a pause has beyond that, this share stays (0.46 s -> 0.30 s, 0.84 s -> 0.44 s)
SILENCE = re.compile(r"silence_(start|end): (-?[0-9.]+)")


PAUSE_INSIDE = 0.05  # what is left of a pause the voice makes where the script has no punctuation


def _tighten_pauses(audio: Path, stops: list[float] | None = None) -> list[tuple[float, float]]:
    """Shorten the voice's pauses in place (the pauses were too long): the TTS voice left 0.45 s
    at a comma and up to 0.85 s at a full stop, over a third of a video's length was silence. Every pause keeps
    its first PAUSE_KEEP seconds and PAUSE_SHARE of the rest, so a full stop is still longer than a comma.
    ``stops``: the moments the script has a comma or a full stop. A pause that is at none of them is one the
    voice made up in the middle of a clause ("孩子都长大 / 搬出去住了", which sounds unnatural): it is
    cut down to PAUSE_INSIDE. Without stops every pause is treated as punctuation.
    Returns the (start, end) stretches that were cut out, for moving the word timings; [] when nothing was done."""
    ffmpeg = utils.get_ffmpeg_binary()
    try:
        found = subprocess.run([ffmpeg, "-hide_banner", "-i", str(audio), "-af", "silencedetect=noise=-35dB:d=0.12", "-f", "null", "-"],
                               capture_output=True, text=True, timeout=300).stderr
        marks = [(kind, float(value)) for kind, value in SILENCE.findall(found)]
        cuts = []
        for (kind, start), (kind2, end) in zip(marks, marks[1:]):
            inside = stops is not None and not any(start - 0.2 <= stop <= end + 0.2 for stop in stops)
            if kind == "start" and kind2 == "end" and start > 0.05 and end - start > (PAUSE_INSIDE if inside else PAUSE_KEEP) + 0.03:  # not the lead-in
                stay = PAUSE_INSIDE if inside else PAUSE_KEEP + (end - start - PAUSE_KEEP) * PAUSE_SHARE
                edge = stay / 2  # keep the same quiet on both sides of the cut
                cuts.append((round(start + edge, 3), round(end - edge, 3)))
        if not cuts:
            return []
        # the stretches that stay, each trimmed out and joined again
        edges = [0.0, *(x for cut in cuts for x in cut), None]
        stays = list(zip(edges[::2], edges[1::2]))
        graph = "".join(f"[0:a]atrim=start={a}" + (f":end={b}" if b is not None else "") + f",asetpts=PTS-STARTPTS[p{i}];"
                        for i, (a, b) in enumerate(stays))
        graph += "".join(f"[p{i}]" for i in range(len(stays))) + f"concat=n={len(stays)}:v=0:a=1[out]"
        tight = audio.with_suffix(".tight.mp3")
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(audio), "-filter_complex", graph, "-map", "[out]",
                        "-c:a", "libmp3lame", "-q:a", "2", str(tight)], check=True, timeout=300)
        tight.replace(audio)
        return cuts
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.warning(f"pauses not shortened, the voice stays as it is: {exc}")
        return []


def _after_cuts(t: float, cuts: list[tuple[float, float]]) -> float:
    """Where second ``t`` of the original voice is once the cuts are out."""
    gone = 0.0
    for start, end in cuts:
        if t >= end:
            gone += end - start
        elif t > start:
            gone += t - start
    return t - gone


def synthesize_voice(root: Path, plan: dict, cfg: dict) -> dict:
    """The whole voiceover in one TTS call, so it flows with the voice's own natural
    pauses; scene cuts and captions follow the word timings the TTS reports."""
    timing_path = root / "timing.json"
    if timing_path.is_file():
        return _read(timing_path)
    voice_name, rate = _voice(root, cfg)
    audio = root / "public" / "voice.mp3"
    english = _lang(root) == "en"
    de = None if english else pronounce.de_readings(plan["full_voiceover"], root.name)
    if de:
        _write(root / "de_readings.json", de)

    def speak(text: str):
        made = voice.tts(pronounce.voice_de(text, de).translate(VOICE_DROP), voice_name, rate, str(audio))
        if made is None:
            raise SceneRenderError("TTS failed", stage="voice", retryable=True)
        return made

    if english:  # no Chinese polyphones to check
        sub_maker = speak(plan["full_voiceover"])
    else:
        # Listen back for misread polyphones (降血压 read as 降服) and voice again with those swapped
        # for one-reading stand-ins (pronounce.py); captions below still use the script's characters.
        def voiced(script: str):
            listen = lambda: pronounce.listen_check(audio, script, cfg)  # noqa: E731
            first = pronounce.speak_checked(script, speak, listen)
            # then the voice's own word split, read for meaning (有过分了又合 voiced as 过分, 2026-11-01)
            return pronounce.split_checked(script, first, lambda text: pronounce.speak_checked(text, speak, listen), root.name)

        script = plan["full_voiceover"]
        (sub_maker, swapped, misread), split = voiced(script)
        if split.get("left"):
            # The voice still joins words wrongly there and a break did not help: say it another way (user,
            # 2026-11-12, about a video sent out with such a line: "断句极其错误"). The plan itself changes:
            # voice-over, the shots' voice text and what is written on screen.
            changes = _reword(plan, split["left"], root.name)
            if changes:
                for before, after in changes.items():
                    plan.update(_swap_text(plan, before, after))
                _write(root / "plan.json", plan)
                script = plan["full_voiceover"]
                de = pronounce.de_readings(script, root.name)
                (sub_maker, swapped, misread), again = voiced(script)
                split = {**again, "reworded": changes, "before_rewording": split}
        if cfg.get("gpt_final_review", True) and not (root / "gpt_review.json").is_file():
            review = final_review(root, plan, pronounce.words(sub_maker))
            wanted = {f["phrase"]: f["rewrite"] for f in review.get("fixes") or [] if f.get("applied")}
            if wanted:  # said another way, voiced and checked once more (no second round with the reviewer)
                for before, after in wanted.items():
                    plan.update(_swap_text(plan, before, after))
                _write(root / "plan.json", plan)
                script = plan["full_voiceover"]
                de = pronounce.de_readings(script, root.name)
                (sub_maker, swapped, misread), again = voiced(script)
                if again.get("left"):
                    changes = _reword(plan, again["left"], root.name)
                    if changes:
                        for before, after in changes.items():
                            plan.update(_swap_text(plan, before, after))
                        _write(root / "plan.json", plan)
                        script = plan["full_voiceover"]
                        de = pronounce.de_readings(script, root.name)
                        (sub_maker, swapped, misread), again = voiced(script)
                split = {**again, "after_final_review": True, "before": split}
            _write(root / "gpt_review.json", review)
        _write(root / "split_check.json", split)
        _write(root / "pronounce.json", pronounce.report(script, swapped))
        _write(root / "pronounce_check.json", misread or [])
        if misread:
            logger.warning(f"voice may still misread: {misread}")
    expected = sum(len(_spoken(s["voice_text"])) for s in plan["scenes"])
    raw_seconds = voice.get_audio_duration(str(audio))
    times = _char_times(sub_maker, raw_seconds, expected)
    cuts = []
    if not english and cfg.get("tighten_pauses", True):
        # when each comma and full stop of the script is said: the end of the character before it
        marks, said = [], 0
        for scene in plan["scenes"]:
            for ch in scene["voice_text"]:
                if _spoken(ch):
                    said += 1
                elif said and ch.strip():
                    marks.append(times[min(len(times) - 1, round((said - 1) * len(times) / max(1, expected)))][1])
            if said:  # a new shot starts a new sentence
                marks.append(times[min(len(times) - 1, round((said - 1) * len(times) / max(1, expected)))][1])
        cuts = _tighten_pauses(audio, marks)
    seconds = voice.get_audio_duration(str(audio))
    if seconds <= 0:
        raise SceneRenderError("voice audio is empty", stage="voice", retryable=True)
    times = [(_after_cuts(a, cuts), _after_cuts(b, cuts)) for a, b in times]

    def at(index: int) -> tuple[float, float]:
        # Scale scene character positions onto the spoken ones (they match unless the
        # TTS read a symbol out, e.g. "%" as 百分之).
        return times[min(len(times) - 1, round(index * len(times) / max(1, expected)))]

    smart = {} if english or not cfg.get("smart_captions", True) else _llm_captions(plan["scenes"], root.name)
    scenes, captions, position = [], [], 0
    for scene in plan["scenes"]:
        start = 0.0 if position == 0 else max(0.0, at(position)[0] - SCENE_LEAD)
        scenes.append({"scene_id": scene["scene_id"], "start": round(start, 3)})
        for chunk in smart.get(scene["scene_id"]) or (_caption_chunks_en if english else _caption_chunks)(scene["voice_text"]):
            size = len(_spoken(chunk))
            if size:
                captions.append({"start": round(at(position)[0], 3), "end": round(at(position + size - 1)[1], 3), "text": chunk})
            position += size
        position = sum(len(_spoken(s["voice_text"])) for s in plan["scenes"][: len(scenes)])
    for current, following in zip(scenes, scenes[1:]):
        current["seconds"] = round(following["start"] - current["start"], 3)
    scenes[-1]["seconds"] = round(seconds - scenes[-1]["start"], 3)
    # Keep each caption up until the next one starts (no blank flicker in short pauses).
    for current, following in zip(captions, captions[1:]):
        if following["start"] - current["end"] < 0.6:
            current["end"] = following["start"]
    timing = {"scenes": scenes, "captions": captions, "seconds": round(seconds, 3)}
    _write(timing_path, timing)
    return timing


# -------------------------------------------------------------------- pictures


def _judge_photos(query: str, found: list[dict], scene: dict, root: Path) -> list[int]:
    """The LLM keeps only photos whose title and tags show exactly the thing, with nobody in them."""
    listing = [{"index": i, "title": f["title"], "tags": f.get("tags", [])} for i, f in enumerate(found)]
    answer = workflow._request_json(f"""
你在给一条健康科普短视频挑配图。这一镜口播：{scene['voice_text']}
要找的照片：{query}
下面是图库搜到的照片（只有标题和标签）。只选标题和标签明确说明拍的就是这个东西的照片；
同名的地名、商店、活动、艺术品、广告不选；标题或标签里提到人、人体、服装的不选；不确定就不选。
{json.dumps(listing, ensure_ascii=False)}
仅返回 JSON 数组，最合适的在前，例如 [3, 0]；一张都不合适就返回 []。
""".strip(), task_id=root.name, stage="images")
    return [int(i) for i in answer if isinstance(i, int) or str(i).isdigit()] if isinstance(answer, list) else []


def generate_pictures(root: Path, plan: dict, data: StoryboardInput, cfg: dict) -> None:
    """Z-Image illustrations; a scene with a photo_query (journal videos) gets a real,
    openly licensed photo instead when one is found."""
    journal = _journal(root) is not None
    def pictured(s: dict) -> bool:  # full-screen pictures; in a journal video also the hook's and the backgrounds
        if s["type"] in PICTURE_TYPES:
            return bool(s["sd_prompt"] or s.get("photo_query"))
        hook = s["type"] == "paper" and (s.get("data") or {}).get("mode") == "hook"
        return journal and bool(s["sd_prompt"]) and (hook or s["type"] in BACKGROUND_TYPES) and cfg.get("scene_backgrounds", True)
    wanted = [s for s in plan["scenes"] if pictured(s)]
    missing = [s for s in wanted if not workflow._valid_cached_image(root / "images" / f"scene_{s['scene_id']:03d}.png")]
    if not missing:
        return
    provider = None
    used_photos = {stock_photos.credit_url(p) for p in (root / "images").glob("scene_*.json")}
    failed = 0
    for number, scene in enumerate(missing, 1):
        target = root / "images" / f"scene_{scene['scene_id']:03d}.png"
        if scene.get("photo_query"):
            photo = stock_photos.fetch(scene["photo_query"], target, avoid=used_photos,
                                       judge=lambda query, found, s=scene: _judge_photos(query, found, s, root))
            if photo:
                used_photos.add(photo["url"])
                logger.info(f"photo for scene {scene['scene_id']}: {photo['credit']}")
                continue
            if not scene["sd_prompt"]:
                failed += 1
                continue
        provider = provider or ZImageProvider(cfg)
        prompt = f"{scene['sd_prompt']}, {plan['visual_style']}, {PICTURE_SUFFIX}"
        logger.info(f"z-image {number}/{len(missing)}: scene {scene['scene_id']}")
        try:
            if scene["type"] in BACKGROUND_TYPES:
                _background_picture(cfg, prompt, target, data.aspect_ratio)
            else:
                provider.generate(prompt, target, aspect_ratio=data.aspect_ratio)
        except Exception as exc:  # one bad picture should not sink the video
            failed += 1
            logger.warning(f"picture for scene {scene['scene_id']} failed: {exc}")
    if failed > len(wanted) / 2:
        raise SceneRenderError(f"{failed} of {len(wanted)} pictures failed", stage="images", retryable=True)


def _background_picture(cfg: dict, prompt: str, target: Path, aspect_ratio: str) -> None:
    """A picture that only goes behind text: drawn small (BACKGROUND_SIZE) to save most of the time."""
    key = f"zimage_size_{aspect_ratio.replace(':', 'x')}"
    ZImageProvider({**cfg, key: BACKGROUND_SIZE if aspect_ratio == "9:16" else cfg.get(key)}).generate(prompt, target, aspect_ratio=aspect_ratio)


# ---------------------------------------------------------------------- render


def _picture(root: Path, scene_id: int | None) -> str | None:
    if scene_id is None:
        return None
    path = root / "images" / f"scene_{scene_id:03d}.png"
    return path.name if workflow._valid_cached_image(path) else None


# Synthesised once with ffmpeg (no sample files, nothing to license): a soft whoosh and a short pop.
SOUNDS = {
    "sfx_whoosh.mp3": "anoisesrc=d=0.45:c=pink:a=0.6,highpass=f=500,lowpass=f=5000,"
                      "afade=t=in:d=0.2,afade=t=out:st=0.2:d=0.25",
    "sfx_pop.mp3": "sine=f=1046:d=0.09,afade=t=out:st=0.015:d=0.075",
}
MAX_POPS = 6


def _sound_effects(scenes: list[dict], public: Path) -> list[dict]:
    """A few accents only: a pop as each figure appears, a whoosh out of the hook and into the ending."""
    folder = REMOTION_DIR / "sfx"
    folder.mkdir(exist_ok=True)
    for name, graph in SOUNDS.items():
        if not (folder / name).is_file():
            subprocess.run(
                [utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", graph,
                 "-ac", "2", "-ar", "44100", "-b:a", "128k", str(folder / name)],
                check=True, timeout=120,
            )
        shutil.copy2(folder / name, public / name)
    effects: list[dict] = []
    pops = 0
    for previous, scene in zip([None, *scenes[:-1]], scenes):
        if scene["type"] in DATA_TYPES and pops < MAX_POPS:
            effects.append({"from": scene["from"] + 3, "file": "sfx_pop.mp3", "volume": 0.25})
            pops += 1
        elif previous is not None and (previous["type"] == "hook" or scene["type"] == "ending"):
            effects.append({"from": max(0, scene["from"] - 8), "file": "sfx_whoosh.mp3", "volume": 0.2})
    return effects


def _paper_card(paper: dict, lang: str = "zh") -> dict:
    """What the "paper" scene writes next to the first page: journal, date, how the page was made."""
    date = str(paper.get("date") or "")
    match = re.match(r"(\d{4})-(\d{2})", date)
    if lang == "en":
        month = datetime.strptime(match.group(0), "%Y-%m").strftime("%b %Y") if match else date
        return {"journal": paper.get("journal", ""), "journal_en": "", "date": f"Published {month}", "label": ""}
    return {
        "journal": f"《{paper['journal_zh']}》" if paper.get("journal_zh") else paper.get("journal", ""),
        "journal_en": paper.get("journal", "") if paper.get("journal_zh") else "",
        "date": f"{match.group(1)}年{int(match.group(2))}月发表" if match else date,
        "label": "",  # no "论文摘要页（据官方数据库排版）" / "论文首页" caption under the page
    }


def render(root: Path, plan: dict, timing: dict, task_id: str, cfg: dict) -> Path:
    output = root / "output" / "final_video.mp4"
    if output.is_file() and output.stat().st_size > 100_000:
        return output
    lang = _lang(root)
    public = root / "public"
    for image in [*(root / "images").glob("scene_*.png"), *(root / "images").glob("paper.png")]:
        shutil.copy2(image, public / image.name)
    paper = _journal(root)
    if paper and not paper.get("journal_zh") and lang != "en":
        # a chat order's record may lack the Chinese name (the jealousy video showed "Emotion", 2026-11-01);
        # the voice-over names the journal in book-title marks
        named = re.search(r"《([^》]{2,24})》", plan.get("full_voiceover") or "")
        paper = {**paper, "journal_zh": named.group(1)} if named else paper
    journal_bgm = _journal_bgm(cfg)[0] if paper else None  # one fixed track for journal videos
    if journal_bgm == "none":  # "none": journal videos without music
        bgm = None
    else:
        bgm = Path(utils.root_dir()) / journal_bgm if journal_bgm else workflow._pick_bgm(str(cfg.get("bgm", "random")), task_id)
    if bgm and bgm.is_file():
        shutil.copy2(bgm, public / "bgm.mp3")
    starts = {s["scene_id"]: s for s in timing["scenes"]}
    cover_picture = _picture(root, plan.get("cover_scene"))
    scenes = []
    for scene in plan["scenes"]:
        slot = starts[scene["scene_id"]]
        image = _picture(root, scene["scene_id"]) if scene["type"] in PICTURE_TYPES | BACKGROUND_TYPES else None
        hook_picture = _picture(root, scene["scene_id"]) if scene["type"] == "paper" else None  # pops over the first page
        kind = scene["type"]
        if kind == "illustration" and not image:
            kind = "statement"  # its picture failed: keep the words on screen instead
        data = scene["data"]
        if kind == "paper":
            if paper and (public / "paper.png").is_file():
                image, data = "paper.png", {**_paper_card(paper, lang), "mode": scene["data"].get("mode", "source")}
            else:
                kind = "hook" if scene["data"].get("mode") == "hook" else "statement"
        image = image or (cover_picture if kind == "ending" else None)
        if kind == "ending" and lang == "en":
            data = {**data, "title": "Follow", "tagline": "for more science", "button": "+ Follow"}
        elif kind == "ending":  # the card repeats the spoken last sentence: "关注我" over its second half
            data = {**data, "tagline": ending_of(plan).split("，", 1)[-1]}
        scenes.append({
            "id": scene["scene_id"],
            "type": kind,
            "from": round(slot["start"] * FPS),
            "frames": max(1, round(slot["seconds"] * FPS)),
            "headline": scene["headline"],
            "text": scene["text"] or (scene["headline"] if kind == "statement" else ""),
            "image": image,
            "hook_image": hook_picture if kind == "paper" and data.get("mode") == "hook" else None,
            "icon": scene["icon"],
            "source": (("Source: " if lang == "en" else "来源：") + scene["source"]) if scene["source"] else "",
            "data": data,
            # real photos carry their licence credit on screen
            "credit": stock_photos.credit(root / "images" / image) if image and image.startswith("scene_") else "",
        })
    # Close the gaps rounding left so every frame belongs to a scene.
    for current, following in zip(scenes, scenes[1:]):
        current["frames"] = following["from"] - current["from"]
    duration = scenes[-1]["from"] + scenes[-1]["frames"] + FPS // 2
    scenes[-1]["frames"] = duration - scenes[-1]["from"]
    props = {
        "fps": FPS,
        "durationInFrames": duration,
        "scenes": scenes,
        "captions": timing["captions"],
        "voice": "voice.mp3",
        "bgm": "bgm.mp3" if (public / "bgm.mp3").is_file() else None,
        "bgmVolume": _bgm_volume(cfg) if journal_bgm else float(cfg.get("bgm_volume", 0.12)),
        "sfx": _sound_effects(scenes, public) if cfg.get("sfx", True) else [],
    }
    props_path = root / "props.json"
    _write(props_path, props)
    if str(cfg.get("motion_engine", "remotion")) == "hyperframes":  # the HyperFrames renderer instead of Remotion
        from app.services import hyperframes_video

        try:
            return hyperframes_video.render(root, props, cfg)
        except Exception as exc:  # the Remotion render below still makes the video
            logger.warning(f"HyperFrames render failed, using Remotion: {type(exc).__name__}: {str(exc)[:600]}")
            (root / "renderer.txt").write_text(f"remotion (HyperFrames failed: {str(exc)[:300]})\n", "utf-8")
    npx = shutil.which("npx")
    if not npx or not (REMOTION_DIR / "node_modules").is_dir():
        raise SceneRenderError("Remotion is not installed: run `npm install` in remotion/", stage="render")
    partial = root / "output" / ".final_video.partial.mp4"
    command = [
        npx, "remotion", "render", "src/index.ts", "Explainer", str(partial),
        f"--props={props_path}", f"--public-dir={public}",
        f"--concurrency={int(cfg.get('remotion_concurrency', 6))}", f"--crf={int(cfg.get('final_crf', 20))}",
    ]
    started = time.monotonic()
    result = subprocess.run(command, cwd=REMOTION_DIR, capture_output=True, text=True,
                            timeout=float(cfg.get("remotion_timeout", 3600)), check=False)
    if result.returncode != 0 or not partial.is_file():
        raise SceneRenderError(f"Remotion render failed: {(result.stderr or result.stdout)[-1200:]}", stage="render", retryable=True)
    partial.replace(output)
    logger.info(f"remotion render done in {time.monotonic() - started:.0f}s: {output}")
    return output


COVER_FRAME_SECONDS = 1.5  # the first shot has settled (its entrance spring takes about a second)


def _first_frame_cover(root: Path, cover: Path) -> Path:
    """Journal videos only (topic videos keep their own cover):
    the cover is the first shot as the viewer sees it — the paper page with the opening
    question — taken from the video itself, with no title added."""
    frame = root / "output" / "frame.png"
    subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-ss", str(COVER_FRAME_SECONDS), "-i",
                    str(root / "output" / "final_video.mp4"), "-frames:v", "1", str(frame)], check=True, timeout=300)
    with Image.open(frame) as opened:
        image = opened.convert("RGB")
    image.save(cover, "PNG")
    image.save(cover.with_name(f"{cover.stem}-clean.png"), "PNG")
    image.save(cover.with_suffix(".jpg"), "JPEG", quality=85)
    return cover


def make_cover(root: Path, plan: dict, data: StoryboardInput) -> Path:
    cover = root / "output" / "cover.png"
    if cover.is_file():
        return cover
    if _journal(root) is not None:
        return _first_frame_cover(root, cover)
    pictures = [plan.get("cover_scene")] + [s["scene_id"] for s in plan["scenes"] if s["type"] in PICTURE_TYPES]
    source = next((root / "images" / name for name in (_picture(root, sid) for sid in pictures) if name), None)
    if source is None:  # no illustration at all: use a frame of the video
        source = root / "output" / "frame.png"
        subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-ss", "1.5", "-i",
                        str(root / "output" / "final_video.mp4"), "-frames:v", "1", str(source)], check=True, timeout=300)
    return workflow.make_cover_image(source, plan["title"] or plan["cover_text"], cover, data.aspect_ratio)


# --------------------------------------------------------------------- orders


def _share_dir(cfg: dict) -> Path:
    path = Path(str(cfg.get("share_dir") or Path(utils.storage_dir("share", create=True))))
    path.mkdir(parents=True, exist_ok=True)
    return path


def prune(cfg: dict, current: str) -> None:
    """Keep only the newest ``keep_videos`` finished videos: older task folders and their
    download links are deleted. An unfinished task is kept for a day so it can be retried."""
    keep = int(cfg.get("keep_videos", 3))
    base = Path(utils.storage_dir("motion", create=True))

    def finished_at(task: Path) -> float:
        video = task / "output" / "final_video.mp4"
        return video.stat().st_mtime if video.is_file() else 0.0

    tasks = [p for p in base.iterdir() if p.is_dir()]
    finished = sorted((p for p in tasks if finished_at(p)), key=finished_at, reverse=True)
    from app.services import douyin, tiktok

    # a video still waiting to be posted on Douyin or TikTok is not old yet, however many came after it
    keep_tasks = {*finished[:keep], base / current, *(base / task for task in [*douyin.queued(), *tiktok.queued()])}
    day_ago = time.time() - 86400
    for task in tasks:
        if task in keep_tasks or (not finished_at(task) and task.stat().st_mtime > day_ago):
            continue
        logger.info(f"pruning old video task {task.name}")
        shutil.rmtree(task, ignore_errors=True)
    shares = sorted(
        (p for p in _share_dir(cfg).iterdir() if p.is_dir() and p.name != "digest"),  # video_digest keeps its own
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in [p for p in shares if not p.name.startswith(".")][keep:] + [
        p for p in shares if p.name.startswith(".") and p.stat().st_mtime < day_ago  # abandoned half-copies
    ]:
        shutil.rmtree(old, ignore_errors=True)


def share(root: Path, cfg: dict) -> str | None:
    """Publish the video and cover under an unguessable path for the download server.

    ``share_base_url`` points at the static server in deploy/ (it listens on the tailnet
    address; Tailscale Funnel can publish it as an https URL so the phone needs no VPN).
    prune() keeps only the newest few shares.
    """
    base = str(cfg.get("share_base_url") or "").rstrip("/")
    if not base:
        return None
    share_dir = _share_dir(cfg)
    (share_dir / "index.html").touch()  # no directory listing of the tokens
    token = secrets.token_urlsafe(18)
    staging = share_dir / f".{token}"
    staging.mkdir()
    shutil.copy2(root / "output" / "final_video.mp4", staging / "video.mp4")
    for name in ("cover.png", "cover.jpg"):
        if (root / "output" / name).is_file():
            shutil.copy2(root / "output" / name, staging / name)
    if (root / "fact_check.json").is_file():
        (staging / "facts.txt").write_text(fact_check.sources_text(root), encoding="utf-8")
    if (root / "review.json").is_file():
        (staging / "review.txt").write_text(script_review.as_text(_read(root / "review.json")), encoding="utf-8")
    (staging / "index.html").touch()
    staging.rename(share_dir / token)  # appears complete or not at all
    (root / "output" / "share.json").write_text(json.dumps({"url": f"{base}/{token}/video.mp4"}), encoding="utf-8")
    return f"{base}/{token}"


def _journal_bgm(cfg: dict) -> tuple[str | None, str, str]:
    """(track path or "none" or None, credit, English credit): the pick made from the preview
    (journal_video.handle_music_reply) wins over config.toml's journal_bgm."""
    from app.services import journal_video

    choice = journal_video.bgm_choice()
    if choice:
        return choice.get("path"), choice.get("credit", ""), choice.get("credit_en", "")
    return cfg.get("journal_bgm"), str(cfg.get("journal_bgm_credit") or ""), str(cfg.get("journal_bgm_credit_en") or "")


def _bgm_volume(cfg: dict) -> float:
    """The picked track's own loudness-matched volume (journal_video.matched_volume), else config's."""
    from app.services import journal_video

    choice = journal_video.bgm_choice() or {}
    return float(choice.get("volume") or cfg.get("journal_bgm_volume", 0.23))


def bgm_credit(root: Path, cfg: dict) -> str:
    """The attribution the journal track's CC BY licence asks for, appended to the description."""
    path, credit, credit_en = _journal_bgm(cfg)
    if _journal(root) is None or not path or path == "none":
        return ""
    text = credit_en if _lang(root) == "en" else credit
    return f"\n{text}" if text else ""


PUSH_WAITS = (0, 20, 60)  # seconds before each try of the delivery message


def push(message: str, *, title: str, tags: list[str], cover: Path, **extra: Any) -> bool:
    """The delivery message, with the cover attached when ntfy takes it (its attachment quota can be
    used up), else the text and link alone. ntfy refusing everything (rate limit, outage) is tried
    again after a pause: the video is finished and this message is the only way the user hears of it."""
    from app.services import auto_video

    for wait in PUSH_WAITS:
        time.sleep(wait)
        if cover.is_file() and auto_video._notify(message, title=title, tags=tags, attachment=cover, **extra):
            return True
        if auto_video._notify(message, title=title, tags=tags, **extra):
            return True
    logger.error(f"DELIVERY MESSAGE NOT SENT after {len(PUSH_WAITS)} tries (ntfy refused it): {title} — "
                 f"the video is finished: {extra.get('download_url') or cover.parent}")
    return False


def deliver(root: Path, plan: dict, order, seconds: float, cfg: dict) -> None:
    """ntfy carries the notice, the cover and a download link; ntfy.sh's free attachment
    quota is too small to carry the video itself every day."""
    from app.services import auto_video

    video = root / "output" / "final_video.mp4"
    link = share(root, cfg)
    size_mb = video.stat().st_size / 1e6
    message = (
        f"主题：{order.topic}\n用时 {seconds / 60:.0f} 分钟 · 时长 {auto_video._probe_seconds(video):.0f} 秒 · {size_mb:.0f} MB\n\n"
        f"【发布标题】{plan['title']}\n【简介】{plan['description']}{bgm_credit(root, cfg)}\n【标签】{' '.join(plan['hashtags'])}"
    )
    paper = _journal(root)
    if paper:
        message += (f"\n\n来源论文：{paper.get('title_en', '')}\n{paper.get('journal', '')} · {paper.get('date', '')}\n"
                    f"{paper.get('doi_url', '')}\n新闻稿：{paper.get('release_url', '')}")
    checked = fact_check.summary(root, plan["full_voiceover"], _read(root / "input.json")["known_facts"])
    if checked:
        message += f"\n\n{checked}"
    misread = _read(root / "pronounce_check.json") if (root / "pronounce_check.json").is_file() else []
    if misread:  # heard back by whisper as another syllable (pronounce.listen_check)
        message += "\n\n⚠ 配音可能读错：" + "；".join(
            f"“{m['char']}”应读 {m['meant']}，听着像 {m['heard']}" for m in misread[:5])
    split = _read(root / "split_check.json") if (root / "split_check.json").is_file() else {}
    if split.get("fixes"):
        message += "\n\n配音断句已修正：" + "；".join(f"“{a}”" for a in split["fixes"])
    if split.get("left"):  # still split against the meaning after the fix (pronounce.split_checked)
        message += "\n\n⚠ 配音可能断错：" + "；".join(
            f"“{p.get('phrase')}”被读成 {p.get('wrong')}" for p in split["left"][:5])
    renderer = (root / "renderer.txt").read_text("utf-8") if (root / "renderer.txt").is_file() else ""
    if renderer.startswith("remotion (HyperFrames failed"):
        message += "\n\n⚠ HyperFrames 出错，这条用备用的 Remotion 做的（老样式）"
    reviewed = script_review.summary(_read(root / "review.json")) if (root / "review.json").is_file() else ""
    if reviewed:
        message += f"\n\n{reviewed}"
    if link:
        note = str(cfg.get("share_note") or "")  # e.g. "（手机要开着 Tailscale）" for a tailnet-only server
        message += f"\n\n下载视频{note}：{link}/video.mp4\n封面原图：{link}/cover.png"
        if (root / "fact_check.json").is_file():
            message += f"\n核对明细：{link}/facts.txt"
        if reviewed:
            message += f"\n审稿讨论：{link}/review.txt"
    else:
        message += f"\n\n视频在本机：{video}"
    title = f"视频做好了：{plan['title']}"[:80]
    cover = root / "output" / "cover.jpg"
    extra = {"click": f"{link}/video.mp4", "download_url": f"{link}/video.mp4"} if link else {}
    push(message, title=title, tags=["clapper"], cover=cover, **extra)


def run_order(order, *, notify: bool = True, order_path: Path | None = None) -> str:
    """One order to a finished animated video; returns the task id (resumes order.task_id)."""
    from dataclasses import asdict

    from app.services import auto_video

    cfg = settings()
    auto_video.apply_llm_settings(cfg)
    started = time.monotonic()
    task_id = order.task_id or utils.get_uuid()
    order.task_id = task_id
    if order_path is not None:
        order_path.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
    root = task_root(task_id)
    stage = "brief"
    try:
        if not (root / "input.json").is_file():
            extra = BRIEF_FIGURES_RULE if cfg.get("fact_check", True) else ""
            _write(root / "input.json", auto_video.build_input(order, brief_extra=extra).model_dump())
        data = StoryboardInput.model_validate(_read(root / "input.json"))
        stage = "facts"
        fresh = not (root / "voiceover.json").is_file()  # a resumed script keeps the facts it was written from
        if fresh and cfg.get("fact_check", True) and not (root / "fact_check.json").is_file():
            trusted = {fact_check.plain(fact) for fact in order.facts}  # given in the order: kept as they are
            data, report = fact_check.check_brief(
                data, task_id=task_id, trusted=trusted, user_agent=cfg.get("wikipedia_user_agent")
            )
            _write(root / "input.json", data.model_dump())
            _write(root / "fact_check.json", report)
        stage = "script"
        paper = _journal(root)  # a journal video: its own rules instead of the Europe stance
        rules = JOURNAL_RULE if paper else STANCE_RULE
        if fresh:
            # The edge voice reads ~5.5 characters a second; "about N seconds" alone gets
            # scripts that run short, so ask for the length in characters too.
            base = build_journal_voiceover_prompt(data, paper) if paper else build_voiceover_prompt(data) + f"\n{rules}"
            chars = round(data.target_duration * 5 * _voice(root, cfg)[1])  # a faster voice says more per second
            prompt = base + (
                f"\n{JOURNAL_HOOK_RULE if paper else HOOK_RULE}\n"
                f"full_voiceover 约 {chars} 个汉字（按这个语速每秒约 {chars / data.target_duration:.1f} 个字估算），不要明显少于这个字数。"
            )
            _write(root / "voiceover.json", write_script(prompt, data, task_id, ending=_ending(root)))
        voiceover = _read(root / "voiceover.json")
        stage = "length"
        if "measured_seconds" not in voiceover:
            # journal videos are asked for "about a minute": allow less overrun than topic videos
            limit = float(cfg.get("journal_length_max_ratio", 1.15)) if paper else None
            voiceover = fit_length(root, task_id, data, voiceover, cfg, rules=rules, max_ratio=limit)
            _write(root / "voiceover.json", voiceover)
        stage = "polish"
        if "polished" not in voiceover:
            voiceover = polish_script(task_id, data, voiceover, cfg, root)
            _write(root / "voiceover.json", voiceover)
        stage = "opening"
        if _lang(root) != "en" and cfg.get("opening_workshop", True) and "opening_by" not in voiceover:
            # the first line and the title, written again on their own and read by someone who has not seen
            # the script (app/services/opening.py); the draft's line stays only when nothing passes
            from app.services import opening

            record = opening.workshop(voiceover["full_voiceover"], task_id, root / "review")
            _write(root / "opening.json", record)
            if record.get("chosen"):
                voiceover = {**opening.apply(voiceover, record["chosen"]), "opening_by": "workshop"}
            else:
                voiceover = {**voiceover, "opening_by": "draft"}
            _write(root / "voiceover.json", voiceover)
        stage = "storyboard"
        if not (root / "plan.json").is_file():
            _write(root / "plan.json", make_plan(task_id, data, voiceover, paper=bool(paper)))
        plan = _read(root / "plan.json")
        stage = "voice"
        timing = synthesize_voice(root, plan, cfg)
        stage = "images"
        generate_pictures(root, plan, data, cfg)
        stage = "render"
        render(root, plan, timing, task_id, cfg)
        stage = "cover"
        make_cover(root, plan, data)
        if notify:
            stage = "deliver"
            deliver(root, plan, order, time.monotonic() - started, cfg)
        try:
            prune(cfg, task_id)
        except OSError as exc:  # cleanup must never fail a finished video
            logger.warning(f"pruning old videos failed: {exc}")
        logger.info(f"motion video done: {task_id} in {(time.monotonic() - started) / 60:.1f} min")
        return task_id
    except Exception as exc:
        logger.exception(f"motion video failed at {stage}: {exc}")
        if notify:
            auto_video._notify(
                f"主题：{order.topic}\n阶段：{stage}\n原因：{str(exc)[:400]}\n\n回复“重试 {task_id[:8]}”从断点继续。",
                title=f"视频失败：{order.topic[:24]}",
                tags=["warning"],
            )
        raise


def main() -> None:
    from app.services import auto_video

    parser = argparse.ArgumentParser(description="Make one animated explainer video from a topic.")
    parser.add_argument("topic", nargs="?", default="")
    parser.add_argument("--duration", type=int, default=int(settings().get("default_duration", 90)))
    parser.add_argument("--resume", help="task id to continue")
    parser.add_argument("--no-notify", action="store_true")
    args = parser.parse_args()
    if args.resume:
        data = _read(task_root(args.resume) / "input.json")
        order = auto_video.Order(topic=data["topic"], duration=data["target_duration"], task_id=args.resume)
    else:
        order = auto_video.Order(topic=args.topic, duration=args.duration)
    print(run_order(order, notify=not args.no_notify))


if __name__ == "__main__":
    main()
