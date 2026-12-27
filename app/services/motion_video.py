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
import hashlib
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
    AINEWS_RULE,
    JOURNAL_RULE,
    PAPER_SCENE_GUIDE,
    STANCE_RULE,
    TOPIC_ENDING,
    TOPIC_REVIEW_GOAL,
    build_ainews_voiceover_prompt,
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
# Book-title marks make the voice pause and stress the name like a quotation (2026-11-01):
# the voice reads 《情绪》 as plain 情绪; captions keep the marks.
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


def _style(root: Path | None) -> str:
    """"academic" for the paper-figure style (2026-11-28; style.txt in the
    task, or [auto_video] journal_style), else "classic"."""
    path = root / "style.txt" if root is not None else None
    if path is not None and path.is_file():
        return path.read_text(encoding="utf-8").strip() or "classic"
    return str(settings().get("journal_style") or "classic") if root is not None and _journal(root) is not None else "classic"


def _lang(root: Path | None) -> str:
    """"en" for an English version made by english_version.py (lang.txt), else "zh"."""
    path = root / "lang.txt" if root is not None else None
    return path.read_text(encoding="utf-8").strip() if path is not None and path.is_file() else "zh"


def _ending(root: Path | None) -> str:
    """The fixed last sentence: journal videos close on "知识" (2026-10-27)."""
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
# Shots that are words and figures get a picture behind them, dimmed and slowly moving (2026-11-14:
# captions alone over a plain card were dull): their sd_prompt is that picture.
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
    """(voice, rate). Journal videos: a lighter voice, a little faster (2026-10-26)."""
    if _lang(root) == "en":  # English version for TikTok (2026-10-28)
        male = (str(cfg.get("english_voice_name") or "en-US-AndrewNeural-Male"), float(cfg.get("english_voice_rate", 1.0)))
        if not cfg.get("journal_voice_ab"):
            return male
        # the same side as its Chinese video, so TikTok alternates too (2026-11-24)
        side = "male"
        try:
            chinese = root.parent / (root / "english_of.txt").read_text("utf-8").strip()
            side = json.loads((chinese / "voice_pick.json").read_text("utf-8"))["side"]
        except (OSError, ValueError, KeyError):
            pass
        if side == "female":
            return str(cfg.get("english_female_voice_name") or "en-US-AvaMultilingualNeural-Female"), float(cfg.get("english_female_voice_rate", 1.08))
        return male
    if _journal(root) is not None:
        pick = _journal_voice(root, cfg)
        return pick["name"], pick["rate"]
    name = str(cfg.get("voice_name") or config.ui.get("voice_name") or "zh-CN-YunjianNeural-Male")
    return name, float(cfg.get("voice_rate", 1.0))


def _journal_voice(root: Path, cfg: dict) -> dict:
    """{name, rate, opening, side} of a journal video. With journal_voice_ab the female (journal_voice_*) and the male
    (journal_male_voice_*) voice take turns, one video each, to see which draws more (2026-11-22).
    The pick is kept in the task (voice_pick.json), so a re-voice
    keeps it."""
    female = {"side": "female", "name": str(cfg.get("journal_voice_name") or "zh-CN-YunxiNeural-Male"),
              "rate": float(cfg.get("journal_voice_rate", 1.1)), "opening": cfg.get("journal_opening_rate")}
    if not cfg.get("journal_voice_ab"):
        return female
    male = {"side": "male", "name": str(cfg.get("journal_male_voice_name") or "zh-CN-YunxiNeural-Male"),
            "rate": float(cfg.get("journal_male_voice_rate", 1.0)), "opening": cfg.get("journal_male_opening_rate")}
    kept = root / "voice_pick.json"
    voices = [str(v) for v in cfg.get("journal_female_voices") or [] if str(v).strip()]
    try:
        pick = json.loads(kept.read_text("utf-8"))
        side = pick["side"]
    except (OSError, ValueError, KeyError):
        turn = Path(utils.storage_dir("journal", create=True)) / "voice_ab.json"
        try:
            state = json.loads(turn.read_text("utf-8"))
        except (OSError, ValueError):
            state = {}
        side = state.get("next", "male")
        pick = {"side": side}
        if side == "female" and voices:  # the female voices take turns too (2026-11-29)
            index = int(state.get("female_next", 0)) % len(voices)
            pick["name"] = voices[index]
            state["female_next"] = (index + 1) % len(voices)
        state["next"] = "female" if side == "male" else "male"
        turn.write_text(json.dumps(state), "utf-8")
        kept.write_text(json.dumps(pick), "utf-8")
    if side == "male":
        return male
    name = pick.get("name") or female["name"]
    own = (cfg.get("journal_voice_rates") or {}).get(name)  # a voice's own pace: Emma reads 8% slower than Ava (2026-11-29)
    if own:
        return {**female, "name": name, "rate": float(own[0]), "opening": float(own[1]) if len(own) > 1 else female["opening"]}
    return {**female, "name": name}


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
    """2026-10-26/27: the sentences must read smoothly, and the models must really discuss the script.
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
    elif local_llm.available():  # the free model on this machine (no paid API calls for polishing)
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
    max_ratio: float | None = None, min_ratio: float | None = None,
) -> dict:
    """Speak the script; if it runs well short of or past the target, ask for a rewrite
    (same facts, same opening and ending) and keep whichever is closer. A rewrite still
    outside the range gets a second try (a 60 s journal video came out at 80 s, 2026-10-27)."""
    target = data.target_duration
    low = float(cfg.get("length_min_ratio", 0.85) if min_ratio is None else min_ratio) * target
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


LATIN_WORD = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'’.-]*")  # "Frostegård" was cut "Fros|tegård" (2026-11-28)


def _safe_cut(text: str, cut: int) -> int:
    """Move a cut out of a figure ("6.98亿"), a quoted name (《期刊》) or a Latin word (a researcher's name) so none
    splits across two captions."""
    for match in [*FIGURE.finditer(text), *QUOTED.finditer(text), *LATIN_WORD.finditer(text)]:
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
    """Captions split where the sense pauses, by the LLM (2026-11-12): the rule above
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
        split_word = any(re.search(r"[A-Za-zÀ-ÿ]$", a) and re.match(r"[A-Za-zÀ-ÿ]", b) for a, b in zip(lines, lines[1:]))
        if same and lines and not split_word and all(len(_spoken(line)) <= CAPTION_MAX for line in lines):
            good[scene["scene_id"]] = [line.rstrip("，。！？、；：,.!?;:") for line in lines]
        else:
            logger.warning(f"caption split of scene {scene['scene_id']} not usable, using the rule: {lines}")
    return good


def _caption_chunks_en(text: str, limit: int = 20) -> list[str]:  # 26 ran under the phone's buttons (2026-12-02)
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


REWORD_PROMPT = """下面是一段中文短视频配音稿，和其中几处配音引擎怎么都读不顺的地方（把不该连的字连在一起读了，或者在一个词中间停顿了）。
请把每一处换一个顺口的说法，让它不可能被读错：例如“喝含咖啡因的咖啡”改成“喝带咖啡因的咖啡”，“大脑里管动力”改成“大脑里负责动力”，
“能猜对它是什么心情”改成“能猜出它是什么心情”。
要求：意思完全不变；数字、人名、期刊名一个都不能动；只改这一小处，改后的字数和原来相差不超过 4 个字；必须是通顺的口语、不能是病句；不要加解释。
每一处给 3 种不同的说法，最稳妥的放前面（每种都会实际交给配音引擎试读，用第一个读对的）。
只返回 JSON 对象，键是原文里的那一小段（必须和配音稿里的写法一字不差），值是 3 种说法组成的数组。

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


def _reword(plan: dict, problems: list[dict], task_id: str, trial=None) -> dict[str, str]:
    """{phrase in the script: another way to say it} for the lines the voice cannot read right; only changes
    that keep every figure, stay within four characters of the old length and are really in the script.
    ``trial(text)`` voices a text and returns the TTS result: then each wording is tried on the voice and the
    first one the rules find no problem in is taken (2026-11-20: one untried rewording was not enough)."""
    script = plan["full_voiceover"]
    listing = "\n".join(f"- “{p.get('phrase')}”（读成了 {p.get('wrong')}，应该是 {p.get('right')}）" for p in problems)
    try:
        answer = workflow._request_json(REWORD_PROMPT.format(problems=listing, script=script), task_id=task_id, stage="reword")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"rewording skipped: {exc}")
        return {}
    good = {}
    for before, options in (answer.items() if isinstance(answer, dict) else []):
        before = str(before).strip()
        usable = []
        for after in options if isinstance(options, list) else [options]:
            after = str(after).strip()
            if (before and after and before != after and before in script and abs(len(after) - len(before)) <= 4
                    and re.findall(r"\d+(?:\.\d+)?", before) == re.findall(r"\d+(?:\.\d+)?", after)):
                usable.append(after)
            else:
                logger.warning(f"rewording not usable: {before!r} -> {after!r}")
        chosen = None
        for after in usable:
            if trial is None:
                chosen = after
                break
            text = script.replace(before, after)
            try:
                found = pronounce.rule_problems(text, trial(text))
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"rewording {after!r} not tried on the voice: {exc}")
                continue
            near = [f for f in found if f["phrase"] in after or after in f["phrase"]
                    or any(f["phrase"][k:k + 2] in after for k in range(len(f["phrase"]) - 1))]
            if not near:
                chosen = after
                break
            logger.info(f"rewording {after!r} still read wrong: {[f['wrong'] for f in near]}")
        if chosen:
            good[before] = chosen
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
    """The last look before a Chinese video is rendered and posted, by GPT (2026-11-13);
    Claude takes over when GPT cannot be reached. Returns the review with "fixes" already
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


PAUSE_KEEP = 0.18   # seconds of a pause at a full stop that stay as they are (Yunyang still left 0.32 s at 0.20+30%, 2026-11-29)
PAUSE_SHARE = 0.20  # of what a full stop's pause has beyond that, this share stays
# a comma is a breath, not a stop (2026-11-29, at 1.3x the pauses sounded very unnatural - every comma and full stop
# had been left at the same 0.25 s, 19 of them in 46 s)
COMMA_KEEP = 0.10
COMMA_SHARE = 0.20
SILENCE = re.compile(r"silence_(start|end): (-?[0-9.]+)")


PAUSE_INSIDE = 0.05  # what is left of a pause the voice makes where the script has no punctuation


OPENING_COMMA_KEEP = 0.3  # s, the beat at the comma of the opening claim (0.3 since 2026-12-27; 0.4 since 12-18)


def _tighten_pauses(audio: Path, stops: list | None = None, breath: list[tuple[float, float]] | None = None,
                    keeps: tuple[float, float] | None = None, hook_stay: float = 0.0) -> list[tuple[float, float]]:
    """Shorten the voice's pauses in place (2026-11-12): the TTS voice left 0.45 s
    at a comma and up to 0.85 s at a full stop, over a third of a video's length was silence. Every pause keeps
    its first PAUSE_KEEP seconds and PAUSE_SHARE of the rest, so a full stop is still longer than a comma.
    ``stops``: the moments the script has a comma or a full stop. A pause that is at none of them is one the
    voice made up in the middle of a clause ("孩子都长大 / 搬出去住了", 2026-11-14): it is
    cut down to PAUSE_INSIDE. Without stops every pause is treated as punctuation.
    ``keeps``: (full stop, comma) seconds kept for this voice instead of PAUSE_KEEP / COMMA_KEEP (journal_voice_pauses).
    ``hook_stay``: the pause right after the opening claim (the first ``breath``) keeps at least this long - a beat
    after the hook (2026-12-02).
    Returns the (start, end) stretches that were cut out, for moving the word timings; [] when nothing was done."""
    ffmpeg = utils.get_ffmpeg_binary()
    full_keep, comma_keep = keeps or (PAUSE_KEEP, COMMA_KEEP)
    shortest = min(0.12, comma_keep + 0.03)  # a pause shorter than this is the voice's own rhythm
    try:
        # ``breath``: stretches said in one breath (the opening claim): even a short pause the voice makes there is cut
        # 0.06 s always: Ava left ~17 breaks of 0.08-0.12 s inside clauses in a 28 s voice ("没有 / 一项", "地位 / 高"), under
        # the old 0.12 s floor, so they all stayed (2026-12-10: too many breaks made it choppy, the number of breaks, not their length)
        found = subprocess.run([ffmpeg, "-hide_banner", "-i", str(audio), "-af", "silencedetect=noise=-35dB:d=0.06",
                                "-f", "null", "-"], capture_output=True, text=True, timeout=300).stderr
        marks = [(kind, float(value)) for kind, value in SILENCE.findall(found)]
        cuts = []
        for (kind, start), (kind2, end) in zip(marks, marks[1:]):
            if kind == "start" and kind2 == "end" and breath and any(a - 0.05 <= start and end <= b + 0.05 for a, b in breath):
                at_comma = any(isinstance(stop, tuple) and not stop[1] and start - 0.2 <= stop[0] <= end + 0.2 for stop in stops or [])
                if at_comma:  # the claim's own comma gets a short beat (2026-12-18: the
                    stay = min(end - start, OPENING_COMMA_KEEP)  # two-clause title read in one breath)
                    if end - start - stay > 0.03:
                        cuts.append((round(start + stay / 2, 3), round(end - stay / 2, 3)))
                elif start > 0.05 and end - start > 0.06:  # inside the claim: about 30 ms of the pause stays
                    cuts.append((round(start + 0.015, 3), round(end - 0.015, 3)))
                continue
            near = [stop for stop in stops or [] if start - 0.2 <= (stop[0] if isinstance(stop, tuple) else stop) <= end + 0.2]
            inside = stops is not None and not near
            if kind == "start" and kind2 == "end" and end - start < shortest and not inside:
                continue  # short pauses at punctuation are the voice's own rhythm; inside a clause they go (see above)
            strong = stops is None or any(not isinstance(stop, tuple) or stop[1] for stop in near)  # (moment, full stop?)
            keep, share = (PAUSE_INSIDE, 0.0) if inside else (full_keep, PAUSE_SHARE) if strong else (comma_keep, COMMA_SHARE)
            if kind == "start" and kind2 == "end" and start > 0.05 and end - start > keep + 0.03:  # not the lead-in
                stay = keep + (end - start - keep) * share
                if hook_stay and breath and breath[0][1] - 0.1 <= start <= breath[0][1] + 0.4:
                    stay = max(stay, min(end - start, hook_stay))
                    if stay >= end - start - 0.03:
                        continue  # the whole pause stays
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


def _spoken_dates(plan: dict, today=None) -> dict:
    """“2026年11月” said as “今年11月” (“去年…” for last year) in a Chinese script: read as digits the voice breaks
    after the year (2026-11-21). Voice-over, shots and captions change together;
    the paper badge still shows the full date."""
    import datetime

    year = (today or datetime.date.today()).year
    names = {year: "今年", year - 1: "去年"}

    today_ = today or datetime.date.today()

    def say(match: re.Match) -> str:
        return names.get(int(match.group(1)), match.group(1) + "年")

    def ahead(match: re.Match) -> str:  # an issue dated after this month ("今年12月" in November reads as an error, 2026-11-21)
        return "最近" if int(match.group(1)) == year and int(match.group(2)) > today_.month else match.group(0)

    def spoken(text: str) -> str:
        text = re.sub(r"(20\d\d)年(\d{1,2})月", ahead, text)
        return re.sub(r"(20\d\d)年(?=\d{1,2}月)", say, text)

    changed = dict(plan)
    changed["full_voiceover"] = spoken(str(plan.get("full_voiceover") or ""))
    changed["scenes"] = [{**scene, **{k: spoken(str(scene.get(k) or "")) for k in ("voice_text", "headline", "text") if scene.get(k)}}
                         for scene in plan.get("scenes") or []]
    return changed


def _keep_highlight(highlight: str, headline: str) -> str:
    """The red words after the claim was reworded: the longest part of the old ones still in the new claim (at least two
    characters), else "" (the red had quietly gone from two title cards, audit 2026-12-04)."""
    if not highlight or highlight in headline:
        return highlight
    for size in range(len(highlight) - 1, 1, -1):
        for start in range(len(highlight) - size + 1):
            part = highlight[start:start + size]
            if part in headline and not re.search(r"[，,。]", part):
                return part
    return ""


def _sync_claim_cards(plan: dict) -> bool:
    """The academic title cards show the claim the voice says: after a rewording of the voice (GPT's fix matched the
    comma-less voice text, not the card's "想开心，别光顾着…", so card and voice differed, 2026-11-30) the card's text is
    the voice's again, with its comma where it was. True when something changed."""
    changed = False
    scenes = plan.get("scenes") or []
    for k, scene in enumerate(scenes):
        if not (scene.get("data") or {}).get("academic") or not scene.get("headline"):
            continue
        # the claim is the shot's first sentence: the shot may say the next lines too ("…轻信。看似相反？其实…"), and the
        # whole of it became the title card, the title and the cover (2026-12-03); the closing card's claim is its last
        # sentence ("当然，这只是相关。<claim>。" would have put the caveat on the card, audit 2026-12-04)
        parts = [x.strip() for x in re.split(r"[。！？!?]", scene["voice_text"].strip()) if x.strip()] or [""]
        said = parts[-1] if k == len(scenes) - 1 and k > 0 else parts[0]
        head = scene["headline"]
        if re.sub(r"[，,、]", "", head) == re.sub(r"[，,、]", "", said):
            continue
        # the comma goes where the words around it are the same: the voice's own comma first, else the card's comma
        # only when the words before it (or after it) were kept. Carried over by its position alone it cut the new
        # words "陌生人对视时间长，大脑也会同步" into "陌生人对视时间，长大脑也会同步" (title and cover on Douyin, 2026-12-02)
        bare = re.sub(r"[，,、]", "", said)
        cut = head.find("，")
        left = re.sub(r"[，,、]", "", head[:cut]) if cut > 0 else ""
        right = re.sub(r"[，,、]", "", head[cut + 1:]) if cut > 0 else ""
        if "，" in said or "," in said:
            scene["headline"] = said.replace(",", "，")
        elif left and bare.startswith(left) and len(left) < len(bare) - 1:
            scene["headline"] = bare[:len(left)] + "，" + bare[len(left):]
        elif right and bare.endswith(right) and len(right) < len(bare) - 1:
            scene["headline"] = bare[:len(bare) - len(right)] + "，" + right
        else:
            scene["headline"] = bare
        changed = True
    for scene in scenes:  # the red words follow the claim's new wording
        data = scene.get("data") or {}
        if data.get("academic") and scene.get("headline") and data.get("highlight"):
            kept = _keep_highlight(str(data["highlight"]), str(scene["headline"]))
            if kept != data["highlight"]:
                data["highlight"] = kept
                changed = True
    if changed and plan.get("scenes"):
        plan["title"] = plan["scenes"][0]["headline"].replace("，", "，")
        plan["cover_text"] = plan["title"][:20]
    return changed


def synthesize_voice(root: Path, plan: dict, cfg: dict) -> dict:
    """The whole voiceover in one TTS call, so it flows with the voice's own natural
    pauses; scene cuts and captions follow the word timings the TTS reports."""
    timing_path = root / "timing.json"
    if timing_path.is_file():
        return _read(timing_path)
    voice_name, rate = _voice(root, cfg)
    audio = root / "public" / "voice.mp3"
    english = _lang(root) == "en"
    if not english:
        dated = _spoken_dates(plan)
        if dated != plan:
            plan.update(dated)
            _write(root / "plan.json", plan)
    if not english and _journal(root) is not None:
        # "N个国家" of a list with Hong Kong or Taiwan in it is "N个国家和地区" before it is voiced, whatever the script
        # prompt was told (douyin.territory_problems; 2026-12-13)
        from app.services import douyin

        worded = douyin.territory_reworded(plan, bool(douyin.paper_territories(root)))
        if worded != plan:
            logger.info(f"territory wording put right before voicing: {root.name}")
            plan.update(worded)
            _write(root / "plan.json", plan)
            if (root / "voiceover.json").is_file():
                _write(root / "voiceover.json", douyin.territory_reworded(_read(root / "voiceover.json"), True))
    de = None if english else pronounce.de_readings(plan["full_voiceover"], root.name)
    if de:
        _write(root / "de_readings.json", de)

    opening_rate = None if english or _journal(root) is None else _journal_voice(root, cfg)["opening"]

    def voiced_once(spoken: str):
        """One TTS result for the whole text; with journal_opening_rate the opening question is voiced at its own
        pace and the rest after it (2026-11-21), joined with the word timings."""
        split = re.match(r"(.+?[？！。?!])(.+)", spoken, re.S)
        if not opening_rate or float(opening_rate) == rate or not split:
            return voice.tts(spoken, voice_name, rate, str(audio))
        import tempfile

        from datetime import timedelta

        from edge_tts.submaker import SubMaker, Subtitle

        with tempfile.TemporaryDirectory() as folder:
            first, rest = Path(folder) / "first.mp3", Path(folder) / "rest.mp3"
            # the voice runs straight over the comma of the opening (孩子容易听话，不是好事儿 in one breath,
            # 2026-12-18): each half voiced on its own, joined with a real pause
            halves = [h for h in re.split(r"(?<=[，,])", split.group(1)) if h.strip()]
            a = None
            if len(halves) == 2:
                h1, h2, gap = Path(folder) / "h1.mp3", Path(folder) / "h2.mp3", Path(folder) / "gap.mp3"
                a1 = voice.tts(halves[0], voice_name, float(opening_rate), str(h1))
                a2 = voice.tts(halves[1], voice_name, float(opening_rate), str(h2)) if a1 is not None else None
                if a1 is not None and a2 is not None:
                    pause = float(cfg.get("journal_opening_comma_pause", 0.45))
                    subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                                    "anullsrc=r=24000:cl=mono", "-t", str(pause), "-c:a", "libmp3lame", "-b:a", "48k",
                                    str(gap)], check=True, timeout=60)
                    (Path(folder) / "h.txt").write_text(f"file '{h1}'\nfile '{gap}'\nfile '{h2}'\n", "utf-8")
                    subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                                    "-i", str(Path(folder) / "h.txt"), "-c:a", "libmp3lame", "-b:a", "48k", str(first)],
                                   check=True, timeout=120)
                    shift = voice.get_audio_duration(str(h1)) + pause
                    a = SubMaker()
                    a.cues = list(a1.cues) + [Subtitle(index=len(a1.cues) + k + 1, start=c.start + timedelta(seconds=shift),
                                                       end=c.end + timedelta(seconds=shift), content=c.content)
                                              for k, c in enumerate(a2.cues)]
            if a is None:
                a = voice.tts(split.group(1), voice_name, float(opening_rate), str(first))
            b = voice.tts(split.group(2), voice_name, rate, str(rest)) if a is not None else None
            if a is None or b is None:
                return None
            offset = voice.get_audio_duration(str(first))
            (Path(folder) / "list.txt").write_text(f"file '{first}'\nfile '{rest}'\n", "utf-8")
            subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                            "-i", str(Path(folder) / "list.txt"), "-c", "copy", str(audio)], check=True, timeout=120)
        from datetime import timedelta

        joined = SubMaker()
        joined.cues = list(a.cues) + [Subtitle(index=len(a.cues) + k + 1, start=c.start + timedelta(seconds=offset),
                                               end=c.end + timedelta(seconds=offset), content=c.content) for k, c in enumerate(b.cues)]
        return voice.ensure_legacy_submaker_fields(joined)

    def speak(text: str):
        for wait in (60, 180, 300, None):  # the free voice service stalls for minutes at times (2026-11-20 09:01-09:07)
            made = voiced_once(pronounce.voice_de(text, de).translate(VOICE_DROP))
            if made is not None:
                return made
            if wait is None:
                raise SceneRenderError("TTS failed", stage="voice", retryable=True)
            logger.warning(f"voice-over failed, trying again in {wait} s")
            time.sleep(wait)

    def trial(text: str):  # a wording tried on the voice before it is used (_reword); the real voice-over is left alone
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            made = voice.tts(text.translate(VOICE_DROP), voice_name, rate, str(Path(folder) / "trial.mp3"))
        if made is None:
            raise RuntimeError("TTS failed")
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
            # The voice still joins words wrongly there and a break did not help: say it another way
            # (2026-11-12, after a video went out with such a line). The plan itself changes:
            # voice-over, the shots' voice text and what is written on screen.
            changes = _reword(plan, split["left"], root.name, trial)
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
                    changes = _reword(plan, again["left"], root.name, trial)
                    if changes:
                        for before, after in changes.items():
                            plan.update(_swap_text(plan, before, after))
                        _write(root / "plan.json", plan)
                        script = plan["full_voiceover"]
                        de = pronounce.de_readings(script, root.name)
                        (sub_maker, swapped, misread), again = voiced(script)
                split = {**again, "after_final_review": True, "before": split}
                if _sync_claim_cards(plan):
                    _write(root / "plan.json", plan)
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
        marks, said, breath = [], 0, []
        ends = (plan["scenes"][0]["scene_id"], plan["scenes"][-1]["scene_id"])
        for scene in plan["scenes"]:
            claim = scene["scene_id"] in ends  # the opening line (and its repeat at the end) said in one breath: its comma
            first_char = said                 # is no stop, the pause there is cut (2026-11-29)
            for ch in scene["voice_text"]:
                if _spoken(ch):
                    said += 1
                elif claim and ch not in "。！？!?，,":
                    continue
                elif claim and ch in "，,":  # the claim's comma: a short beat there (_tighten_pauses, OPENING_COMMA_KEEP)
                    marks.append((times[min(len(times) - 1, round((said - 1) * len(times) / max(1, expected)))][1], False))
                elif said and ch.strip() and ch != "\u200b":  # a zero-width break (split fix) is no punctuation
                    marks.append((times[min(len(times) - 1, round((said - 1) * len(times) / max(1, expected)))][1], ch in "。！？!?；;…"))
            if claim and said > first_char:  # the claim's own first and last sentence, from its first word to its full stop
                at = lambda k: times[min(len(times) - 1, round(k * len(times) / max(1, expected)))]  # noqa: E731
                body = re.split(r"[。！？!?]", scene["voice_text"])[0]
                breath.append((at(first_char)[0], at(first_char + max(1, len(_spoken(body))) - 1)[1]))
            if said:  # a new shot starts a new sentence
                marks.append((times[min(len(times) - 1, round((said - 1) * len(times) / max(1, expected)))][1], True))
        # shorter pauses for a fast voice (2026-12-02, Ava at 1.3x paused too long -
        # 0.21 s at each full stop, 0.13 s at each comma, 27 pauses in 36 s)
        keeps = (cfg.get("journal_voice_pauses") or {}).get(voice_name)
        cuts = _tighten_pauses(audio, marks, breath, tuple(float(x) for x in keeps) if keeps else None,
                               float(cfg.get("journal_hook_pause", 0.25)) if _journal(root) is not None else 0.0)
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
        if _clip(root, s["scene_id"]):  # an animated shot (voxel_shots) has its own moving picture
            return False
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


def author_photos(root: Path, paper: dict | None = None) -> None:
    """The authors' photos for the first page and the cover (app/services/authors.py) into public/; none found: none
    shown. Called by run_order and by scripts/revoice.py (which skipped it: no photo in re-voiced videos, 2026-11-28)."""
    paper = paper if paper is not None else _journal(root)
    if not paper or paper.get("kind") == "ainews":  # English too: the academic title card shows the author (2026-11-28)
        return
    try:
        from app.services import authors

        found = authors.find(root)
        if not found and (root / "authors" / "authors.json").is_file() and not (root / "authors" / "authors.strict.json").is_file():
            # once per task: it was run again at every re-voice (audit 2026-12-05)
            # none that is surely the author: the likeliest one rather than an empty card (2026-12-04: an
            # uncertain photo is acceptable); a different given name is still turned down
            shutil.move(str(root / "authors" / "authors.json"), str(root / "authors" / "authors.strict.json"))
            found = authors.find(root, lenient=True)
            if not found:
                logger.info("author photos: none, strict or lenient")
        for i, person in enumerate(found):
            shutil.copy(root / "authors" / person["photo"], root / "public" / f"author_{i}.jpg")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"author photos skipped: {type(exc).__name__}: {exc}")


def _authors_shown(root: Path) -> list[dict]:
    """[{image, name, place}] of the authors whose photo passed authors.find()'s checks, for the first page."""
    try:
        people = json.loads((root / "authors" / "authors.json").read_text("utf-8"))
    except (OSError, ValueError):
        return []
    # the same list author_photos() numbered its files from (authors.find: a photo whose file is there): a missing file
    # shifted the numbers and put one author's name under another's face (audit 2026-12-04)
    shown = [p for p in people if p.get("photo") and (root / "authors" / p["photo"]).is_file()]

    def short(name: str) -> str:  # the box is ~18 letters wide: middle names left out of a long name ("Daniel Mills")
        name = name.replace("’", "'")  # the curly apostrophe drew as "O’ Dea" (2026-11-29)
        words = name.split()
        parts = words[:1] + [w for w in words[1:-1] if not re.fullmatch(r"[A-Z]\.?", w)] + words[-1:] if len(words) > 1 else words  # no middle initials
        return " ".join(parts if len(" ".join(parts)) <= 18 or len(parts) < 3 else [parts[0], parts[-1]])

    def place(name: str) -> str:  # one line under the photo (2026-11-21: "United States Department of…" was cut)
        for long, brief in (("United States", "US"), ("Department", "Dept."), ("University", "Univ."), ("Institute", "Inst."),
                            ("National", "Nat."), ("Hospital", "Hosp."), ("Research", "Res."), ("Center", "Ctr."), ("Centre", "Ctr.")):
            if len(name) <= 26:
                break
            name = name.replace(long, brief)
        return name

    return [{"image": f"author_{i}.jpg", "name": short(p["name"]), "place": place(p["institution"])} for i, p in enumerate(shown)
            if (root / "public" / f"author_{i}.jpg").is_file()]


def _clip(root: Path, scene_id: int) -> str | None:
    """The block-figure animation clip of a shot (voxel_shots), if one was rendered."""
    path = root / "public" / f"voxel_{scene_id:03d}.mp4"
    return path.name if path.is_file() and path.stat().st_size > 20_000 else None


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
    if paper.get("kind") == "ainews":  # a news page: the source as it is called, "发布" (ai_news.py)
        day = re.match(r"(\d{4})-(\d{2})-(\d{2})", date)
        return {"journal": paper.get("source", ""), "journal_en": "",
                "date": f"{int(day.group(2))}月{int(day.group(3))}日发布" if day else date, "label": ""}
    return {
        "journal": f"《{paper['journal_zh']}》" if paper.get("journal_zh") else paper.get("journal", ""),
        "journal_en": paper.get("journal", "") if paper.get("journal_zh") else "",
        "date": f"{match.group(1)}年{int(match.group(2))}月发表" if match else date,
        "label": "",  # 2026-10-28: no "论文摘要页（据官方数据库排版）" / "论文首页" caption under the page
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
    journal_bgm = _journal_bgm(cfg, root)[0] if paper else None  # one fixed track for journal videos (2026-10-29)
    picked = (_bgm_choice(root) or {}) if paper else {}
    if paper and lang != "en" and not picked.get("douyin_music"):
        # the Chinese videos carry track #44 and its Douyin label, nothing else: a missing pick fell back to config's
        # Deliberate Thought silently (audit 2026-12-04)
        raise SceneRenderError("配乐设置读不到（storage/journal/bgm_choice.json），不用别的曲子代替", stage="render", retryable=False)
    if picked.get("douyin_music") and journal_bgm and journal_bgm != "none":  # the post is labelled with the same song
        (root / "bgm.json").write_text(json.dumps({"douyin_music": picked["douyin_music"]}, ensure_ascii=False), encoding="utf-8")
    else:
        (root / "bgm.json").unlink(missing_ok=True)
    if journal_bgm == "none":  # 2026-10-31: journal videos without music for now
        bgm = None
    else:
        bgm = Path(utils.root_dir()) / journal_bgm if journal_bgm else workflow._pick_bgm(str(cfg.get("bgm", "random")), task_id)
    (public / "bgm.mp3").unlink(missing_ok=True)  # never an old track left from an earlier render
    if bgm and bgm.is_file():
        shutil.copy2(bgm, public / "bgm.mp3")
    elif paper and journal_bgm and journal_bgm != "none":
        raise SceneRenderError(f"配乐文件不在：{bgm}", stage="render", retryable=False)
    starts = {s["scene_id"]: s for s in timing["scenes"]}
    cover_picture = _picture(root, plan.get("cover_scene"))
    scenes = []
    for scene in plan["scenes"]:
        slot = starts[scene["scene_id"]]
        image = _picture(root, scene["scene_id"]) if scene["type"] in PICTURE_TYPES | BACKGROUND_TYPES else None
        hook_picture = _picture(root, scene["scene_id"]) if scene["type"] == "paper" else None  # pops over the first page
        is_hook = scene["type"] == "paper" and (scene.get("data") or {}).get("mode") == "hook"
        clip = _clip(root, scene["scene_id"]) if scene["type"] in PICTURE_TYPES | BACKGROUND_TYPES or is_hook else None
        if is_hook and clip:  # the opening acted out in 3D after the first page (2026-11-18): no picture over it
            hook_picture = None
        kind = scene["type"]
        if clip and kind in ("statement", "icon", "illustration"):
            # the figures act the sentence out: the animation fills the screen under a short headline, no word card
            kind, image = "illustration", None
        if kind == "illustration" and not image and not clip:
            kind = "statement"  # its picture failed: keep the words on screen instead
        data = scene["data"]
        if kind == "figure":  # a figure of the paper itself, cut from its PDF (paper_figures.py; the academic style)
            image = data.get("image")
            if not image or not (public / image).is_file():
                kind, image = "statement", None
            else:  # its own shape, so it is drawn as large as the frame allows (a 591 px chart sat small in the middle, 2026-11-30)
                with Image.open(public / image) as opened:
                    data = {**data, "size": list(opened.size)}
        if kind == "paper":
            if paper and (public / "paper.png").is_file():
                kept = {k: scene["data"][k] for k in ("academic", "citation", "brand", "highlight") if k in scene["data"]}
                image, data = "paper.png", {**_paper_card(paper, lang), **kept, "mode": scene["data"].get("mode", "source")}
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
            "clip": clip,
            "hook_image": hook_picture if kind == "paper" and data.get("mode") == "hook" else None,
            "authors": _authors_shown(root) if kind == "paper" and data.get("mode") == "hook" else [],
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
        "bgmVolume": _bgm_volume(cfg, root) if journal_bgm else float(cfg.get("bgm_volume", 0.12)),
        "sfx": _sound_effects(scenes, public) if cfg.get("sfx", True) else [],
    }
    props_path = root / "props.json"
    _write(props_path, props)
    if str(cfg.get("motion_engine", "remotion")) == "hyperframes":  # since 2026-11-01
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
    """Journal videos (2026-10-27):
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


FINAL_LOOK_PROMPT = """下面几张图是一条竖屏科普短视频成片的截图拼图：每一格是一个镜头，按从左到右、从上到下的顺序排列（第一格是视频的第一帧）。
请用 Read 工具把图片都打开看一遍，像发布前的质检员一样检查这条视频能不能发。

只挑“观众一眼会觉得做坏了”的毛病：
- 大片空白：整屏或大半屏是白的、黑的、纯色的，什么内容都没有（论文页镜头里一大块白纸也算）；
- 文字出了问题：字被画面边缘切掉、叠在一起看不清、压在人物脸上、明显溢出卡片；
- 三维小人镜头里：人被切掉一大半、几个人叠在一起、肢体断开、脸上没有眼睛、头顶图标挡住脸；
- 画面破损、乱码、明显没渲染完。
构图一般、配图不够好看、风格不统一都不算毛病。论文页镜头里，压在论文卡片下边缘的黄色小标题是设计如此（它会盖住卡片最后一两行字），
论文卡片底部的文字被卡片边框截断也是正常的；第一帧论文页上压着一两张作者照片（带名字和单位）、挡住部分摘要也是设计如此，这些都不算毛病。
但作者照片下面的名字或单位被截断、显示不全，算毛病。
论文插图镜头里，横向很宽的图是放大后从左往右平移的（观众随着平移会看完整张图）：截图里图的左边或右边被画面边缘切掉一截、
边上的字只剩半个，是设计如此，不算毛病。普通横图铺满画面宽度、占三成左右高，图例和坐标的小字看不太清，也是正常的，不算毛病；
只有图缩成很窄一条（不到画面高度的五分之一）、连图的主要内容（曲线、柱子、图形）都看不清，才算毛病。

图片文件：{files}

只返回 JSON：{{"ok": true 或 false, "problems": ["第 N 格：哪里不对"]}}，没有毛病就返回 ok true 和空数组。"""


FINAL_CONFIRM_PROMPT = """下面几张图是一条竖屏短视频的截图拼图（每一格一个镜头，从左到右，第一格是第一帧）。
另一位质检员看了这些图，报了下面这些毛病。请用 Read 工具打开图片，逐条亲眼核实：图上确实是这样、观众一眼会觉得做坏了的，才算成立；
看不出来、说得夸大、或者其实是设计如此（论文页上的作者照片、黄色小标题、论文卡片边缘截断、平移中的宽插图左右边缘被画面切掉）的，都不成立。

报的毛病：
{problems}

图片文件：{files}

只返回 JSON：{{"confirmed": ["成立的毛病，原样或改写成更准确的一句"], "rejected": ["不成立的毛病：为什么"]}}"""


def final_look(root: Path, timing: dict) -> dict:
    """The finished video looked at before it may be posted (2026-11-16):
    one frame of every shot, shown to Claude. The verdict is kept in visual_review.json; a video with
    problems is held back from posting (douyin.voice_problems)."""
    folder = root / "visual_review"
    folder.mkdir(exist_ok=True)
    video = root / "output" / "final_video.mp4"
    shots = timing["scenes"]
    moments = [0.03] + [s["start"] + s.get("seconds", 2) * .85 for s in shots]  # late in the shot: its entrance has settled
    frames = []
    for n, moment in enumerate(moments):
        frame = folder / f"f{n:02d}.jpg"
        subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-ss", f"{moment:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=360:-1", str(frame)], check=False, timeout=60)
        if frame.is_file():
            frames.append(frame)
    sheets = []
    for k in range(0, len(frames), 8):  # eight shots to a picture, so each stays readable
        part, sheet = frames[k:k + 8], folder / f"sheet{k // 8 + 1}.jpg"
        inputs = [x for f in part for x in ("-i", str(f))]
        graph = f"hstack=inputs={len(part)}" if len(part) > 1 else "null"
        subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", *inputs, "-filter_complex", graph, str(sheet)], check=False, timeout=60)
        if sheet.is_file():
            sheets.append(sheet.name)
    for frame in frames:
        frame.unlink(missing_ok=True)
    answer = script_review._json(script_review.claude_look(FINAL_LOOK_PROMPT.format(files="、".join(sheets)), folder)) if sheets else None
    verdict = {"looked": bool(answer), "ok": bool(answer.get("ok", True)) if answer else True,
               "problems": [str(p) for p in (answer or {}).get("problems") or []]}
    if verdict["problems"]:  # a second look at the same pictures confirms each one (2026-11-22: four different false alarms in a day)
        listing = "\n".join(f"- {p}" for p in verdict["problems"])
        again = script_review._json(script_review.claude_look(FINAL_CONFIRM_PROMPT.format(files="、".join(sheets), problems=listing), folder))
        if isinstance(again, dict) and isinstance(again.get("confirmed"), list):
            verdict["first_look"] = verdict["problems"]
            verdict["problems"] = [str(p) for p in again["confirmed"]]
            verdict["ok"] = not verdict["problems"]
    _write(root / "visual_review.json", verdict)
    if verdict["problems"]:
        logger.warning(f"final look found problems: {verdict['problems']}")
    return verdict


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
    from app.services import douyin, tiktok, weixin, youtube

    # a video still waiting to be posted (Douyin, TikTok, 视频号, YouTube; 视频号's and YouTube's queues were not counted
    # and a video waiting for 视频号 was deleted, 2026-11-30) or held on purpose (keep.json) is not old yet
    try:
        held = [str(t) for t in json.loads((base / "keep.json").read_text("utf-8"))]
    except (OSError, ValueError):
        held = []
    waiting = [*douyin.queued(), *tiktok.queued(), *weixin.queued(), *youtube.queued(), *held]
    # the Chinese video behind a queued English one (TikTok ranks by its Douyin plays), and anything posted in the last
    # 30 days (the post checks, the comment and the never-twice check read it): two such were deleted (audit 2026-12-05)
    for task in list(waiting):
        try:
            waiting.append((base / task / "english_of.txt").read_text("utf-8").strip())
        except OSError:
            pass
    month_ago = time.time() - 30 * 86400
    for task in tasks:
        for mark in ("douyin.json", "weixin.json", "tiktok.json", "youtube.json"):
            if (task / mark).is_file() and (task / mark).stat().st_mtime > month_ago:
                waiting.append(task.name)
                break
    keep_tasks = {*finished[:keep], base / current, *(base / task for task in waiting)}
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


def _bgm_choice(root: Path | None = None) -> dict | None:
    """The user's pick (journal_video.handle_music_reply). A song from Douyin's own library (douyin_only, 2026-11-28)
    is licensed on Douyin only: the English (TikTok) version takes the pick's fallback instead."""
    from app.services import journal_video

    choice = journal_video.bgm_choice()
    if choice and choice.get("douyin_only") and _lang(root) == "en":
        return choice.get("fallback") or None
    if choice and choice.get("variants") and root is not None:
        return {**choice, **_bgm_variant(root, choice)}
    return choice


HYPE_PROMPT = """下面是一条中文科普短视频的标题和口播。判断它的题材是不是很需要“热血”背景音乐：比赛、拼搏、逆袭、奋斗、对抗冲突、
勇气、极限挑战、生死关头这类让人热血沸腾的内容才算；恋爱、男女差异、情绪、家庭、健康、日常习惯这类平常题材不算。
标题：{title}
口播：{text}
只返回 JSON：{{"hype": true 或 false}}"""


def _bgm_variant(root: Path, choice: dict) -> dict:
    """Which of the picked tracks this video gets (2026-11-28: a main track, a hype one for
    stirring topics, an occasional one): the hype track when the LLM finds the topic stirring, the occasional one every ``every``-th video
    (by the task id), else the main one. Kept in bgm_pick.json so the render, the volume and the post agree."""
    kept = root / "bgm_pick.json"
    try:
        name = json.loads(kept.read_text(encoding="utf-8"))["variant"]
    except (OSError, ValueError, KeyError):
        name = "main"
        variants = choice.get("variants") or {}
        try:
            plan = _read(root / "plan.json") if (root / "plan.json").is_file() else _read(root / "voiceover.json")
            answer = workflow._request_json(HYPE_PROMPT.format(title=plan.get("title", ""), text=plan.get("full_voiceover", "")[:800]),
                                            task_id=root.name, stage="bgm")
            if "hype" in variants and isinstance(answer, dict) and answer.get("hype") is True:
                name = "hype"
        except Exception as exc:  # noqa: BLE001 (the main track is never wrong)
            logger.warning(f"bgm: topic not judged ({type(exc).__name__}: {exc}); main track")
        sometimes = variants.get("sometimes") or {}
        if name == "main" and sometimes and int(hashlib.md5(root.name.encode()).hexdigest(), 16) % int(sometimes.get("every", 6)) == 0:
            name = "sometimes"
        kept.write_text(json.dumps({"variant": name}), encoding="utf-8")
        logger.info(f"bgm for {root.name}: {name}")
    if name == "main":
        return {}
    return {k: v for k, v in (choice.get("variants") or {}).get(name, {}).items() if k != "every"}


def _journal_bgm(cfg: dict, root: Path | None = None) -> tuple[str | None, str, str]:
    """(track path or "none" or None, credit, English credit): the user's pick from the preview
    (journal_video.handle_music_reply) wins over config.toml's journal_bgm."""
    choice = _bgm_choice(root)
    if choice:
        return choice.get("path"), choice.get("credit", ""), choice.get("credit_en", "")
    return cfg.get("journal_bgm"), str(cfg.get("journal_bgm_credit") or ""), str(cfg.get("journal_bgm_credit_en") or "")


def _bgm_volume(cfg: dict, root: Path | None = None) -> float:
    """The picked track's own loudness-matched volume (journal_video.matched_volume), else config's."""
    choice = _bgm_choice(root) or {}
    return float(choice.get("volume") or cfg.get("journal_bgm_volume", 0.23))


def bgm_credit(root: Path, cfg: dict) -> str:
    """The attribution the journal track's CC BY licence asks for, appended to the description."""
    path, credit, credit_en = _journal_bgm(cfg, root)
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
        message += f"\n\n视频在小主机：{video}"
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
        news = bool(paper and paper.get("kind") == "ainews")  # an AI news video (ai_news.py) rides the journal pipeline
        rules = AINEWS_RULE if news else JOURNAL_RULE if paper else STANCE_RULE
        if fresh:
            # The edge voice reads ~5.5 characters a second; "about N seconds" alone gets
            # scripts that run short, so ask for the length in characters too.
            base = (build_ainews_voiceover_prompt(data, paper) if news else build_journal_voiceover_prompt(data, paper)) if paper \
                else build_voiceover_prompt(data) + f"\n{rules}"
            chars = round(data.target_duration * 5 * _voice(root, cfg)[1])  # a faster voice says more per second
            if paper:  # measured on the journal voice itself (Ava at 1.40: ~6 a second, 2026-11-21)
                chars = round(data.target_duration * float(cfg.get("journal_chars_per_second", 6)))
            prompt = base + (
                f"\n{JOURNAL_HOOK_RULE if paper else HOOK_RULE}\n" +
                (f"full_voiceover 不超过 {chars} 个汉字（这个声音每秒约读 {cfg.get('journal_chars_per_second', 6)} 个字），"
                 f"约 {data.target_duration} 秒，宁可短一点也不要凑字数。" if paper else
                 f"full_voiceover 约 {chars} 个汉字（按这个语速每秒约 {chars / data.target_duration:.1f} 个字估算），不要明显少于这个字数。")
            )
            _write(root / "voiceover.json", write_script(prompt, data, task_id, ending=_ending(root)))
        voiceover = _read(root / "voiceover.json")
        stage = "length"
        if "measured_seconds" not in voiceover:
            # journal videos are asked for "about a minute": allow less overrun than topic videos
            limit = float(cfg.get("journal_length_max_ratio", 1.15)) if paper else None
            floor = float(cfg.get("journal_length_min_ratio", 0.85)) if paper else None
            voiceover = fit_length(root, task_id, data, voiceover, cfg, rules=rules, max_ratio=limit, min_ratio=floor)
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
        if paper and cfg.get("voxel_shots", False) and _style(root) != "academic":  # the academic style has no animation
            # block-figure 3D animation for the body shots (app/services/voxel_shots.py); a shot it covers
            # needs no picture
            stage = "animation"
            from app.services import voxel_shots

            voxel_shots.make(root, plan, timing, task_id)
        if paper:
            author_photos(root, paper)
        stage = "images"
        generate_pictures(root, plan, data, cfg)
        stage = "render"
        render(root, plan, timing, task_id, cfg)
        if _lang(root) != "en" and cfg.get("final_look", True) and not (root / "visual_review.json").is_file():
            try:
                final_look(root, timing)
            except Exception as exc:  # noqa: BLE001 (the look must not stop a finished video)
                logger.warning(f"final look skipped: {type(exc).__name__}: {exc}")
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
