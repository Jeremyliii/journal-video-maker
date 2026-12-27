"""English version of a finished journal video, for TikTok (2026-10-28).

The Chinese video's shots and pictures are kept; the narration, on-screen words and captions are
rewritten in natural spoken English by the LLM (Claude first), with every number kept as it is.
Then a new English voice-over, the same render, a cover, and a separate ntfy message with the
TikTok title, caption and hashtags. Checks: same shots in the same order, numbers in the shot
data unchanged, no figure the Chinese script and facts don't have, the fixed English ending.

  python -m app.services.english_version <chinese task id> [--no-notify]
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import time
import uuid
from pathlib import Path

from loguru import logger

from app.models.storyboard import StoryboardInput
from app.services import motion_video as mv
from app.services import storyboard_workflow as workflow

ENDING = "Follow for more science."
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
TEXT_FIELDS = ("voice_text", "headline", "text", "source")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in NUMBER.findall(text or "")}


def _numeric_leaves(value, path=()) -> dict:
    """Every number inside a shot's data (count_to, value, decimals, …), keyed by its path."""
    out = {}
    if isinstance(value, dict):
        for key, item in value.items():
            out.update(_numeric_leaves(item, (*path, key)))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            out.update(_numeric_leaves(item, (*path, i)))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        out[path] = value
    return out


def _academic(plan: dict) -> bool:
    """The academic style (app/services/academic.py): a firm claim opens and closes the video (it loops)."""
    return bool(((plan.get("scenes") or [{}])[0].get("data") or {}).get("academic"))


def _closing(plan: dict) -> str:
    """The English last sentence when the Chinese video ends on the "what next? comment" line (2026-12-16), "" when
    it ends on its claim again. config [auto_video] journal_closing_lines / journal_closing_lines_en, same index."""
    from app.services import auto_video
    cfg = auto_video.settings()
    zh = [str(x).strip().rstrip("。") for x in (cfg.get("journal_closing_lines") or []) if str(x).strip()]
    en = [str(x).strip() for x in (cfg.get("journal_closing_lines_en") or []) if str(x).strip()]
    last = re.sub(r"[。！？\s]", "", str((plan.get("scenes") or [{}])[-1].get("voice_text") or ""))
    for i, line in enumerate(zh):
        if en and re.sub(r"[。！？\s]", "", line) == last:
            return en[i % len(en)]
    return ""


def _hook_rules(plan: dict) -> str:
    if _academic(plan):
        return ("- Shot 1's voice_text is the hook: ONE firm statement (not a question) saying the study's most surprising\n"
                "  finding, at most 12 words, plain and natural; it must not claim cause where the study found only a link.\n"
                "  Its headline is exactly the same sentence.\n"
                + (f"- The last shot's voice_text is exactly: \"{_closing(plan)}\" (its headline stays shot 1's sentence).\n" if _closing(plan) else
                   "- The last shot's voice_text repeats shot 1's voice_text word for word (the video loops). No \"follow\" line.\n") +
                "- In shot 1's data, \"highlight\" is 1 to 3 words copied exactly from shot 1's headline (the words shown in red).")
    return ("- Shot 1's voice_text is the hook: ONE question sentence, the core effect viewers care about,\n"
            "  ending with \"?\". Its headline is exactly the same question.\n"
            f"- The last shot's voice_text is exactly: \"{ENDING}\"")


def _prompt(plan: dict, facts: list[str], paper: dict, problem: str = "") -> str:
    shots = [{k: s.get(k) for k in ("scene_id", "type", *TEXT_FIELDS, "data")} for s in plan["scenes"]]
    payload = {k: plan.get(k) for k in ("title", "cover_text", "description", "hashtags")}
    return f"""
You adapt a Chinese short science video into English for TikTok. Keep every shot; rewrite its words.

Rules:
- Natural spoken American English, short sentences, like a friendly science creator talking to camera.
  Adapt, don't translate word by word; explain Chinese-only references briefly (e.g. "jian shou qing,
  a wild mushroom people in Yunnan, China love to eat").
{_hook_rules(plan)}
- Keep every fact and every number exactly as in the Chinese (same digits and units, e.g. 13.73 mmHg,
  5,000 to 7,500 steps). Never add a number, study, statistic or claim that is not in the Chinese
  script or the facts below. Chinese units may be written the usual English way (毫米汞柱 → mmHg).
- In "data", translate only the text values (label, note, display, prefix, suffix, title, items' label…);
  keep every number value and every key exactly as given.
- headline: at most 40 characters (shot 1: the full hook question). text: at most 40 characters.
  source: short English citation (e.g. "Nature Medicine, 2025").
- The whole narration (all voice_text joined) about 95-105 words, so it runs 30 to 35 seconds (the Chinese videos were cut
  to that length and kept viewers better; the English ones still ran a minute, 2026-12-03). Short sentences; leave out
  the less important details rather than speeding through them.
- The ending, as in the Chinese videos (2026-12-01: no filler at the end): no "the authors say…" and no long
  caveat; at most one short line of 6 words or fewer ("It's a link, not proof.") before the opening line comes back.
- title: one sentence, the hook question. cover_text: at most 45 characters. description: 1-2
  sentences plus the source (journal and year). hashtags: 4-6 English hashtags without "#",
  topic-specific first, then e.g. science, health.

Paper: {json.dumps({k: paper.get(k) for k in ("journal", "date", "title_en", "doi_url")}, ensure_ascii=False)}
Facts (Chinese): {json.dumps(facts, ensure_ascii=False)}
Video text: {json.dumps(payload, ensure_ascii=False)}
Shots: {json.dumps(shots, ensure_ascii=False)}
{problem}
Return only JSON, no Markdown:
{{"title": "...", "cover_text": "...", "description": "...", "hashtags": ["..."],
 "scenes": [{{"scene_id": 1, "voice_text": "...", "headline": "...", "text": "...", "source": "...", "data": {{}}}}]}}
""".strip()


def _check(zh: dict, answer: dict, allowed: set[str]) -> str:
    """What is wrong with the English answer ("" when it is usable)."""
    scenes = answer.get("scenes") if isinstance(answer, dict) else None
    if not isinstance(scenes, list) or [s.get("scene_id") for s in scenes] != [s["scene_id"] for s in zh["scenes"]]:
        return "The scenes must be the same, same scene_id values in the same order."
    for z, e in zip(zh["scenes"], scenes):
        if not str(e.get("voice_text") or "").strip():
            return f"Scene {z['scene_id']} has no voice_text."
        theirs = _numeric_leaves(e.get("data") or {})
        for path, value in _numeric_leaves(z.get("data") or {}).items():
            if path in theirs and theirs[path] != value:
                return f"Scene {z['scene_id']} changed the number {'.'.join(map(str, path))} ({value} -> {theirs[path]})."
    words = " ".join(str(s.get(f) or "") for s in scenes for f in TEXT_FIELDS) + " " + " ".join(
        str(answer.get(k) or "") for k in ("title", "cover_text", "description"))  # the description is posted too (audit 2026-12-05)
    stray = sorted(_numbers(words) - allowed)
    if stray:
        return f"These numbers are not in the Chinese script or the facts: {', '.join(stray)}. Remove them."
    first = str(scenes[0].get("voice_text") or "").strip()
    if _academic(zh):
        if first.endswith("?"):
            return "Shot 1's voice_text must be a firm statement, not a question."
        return ""
    if not first.endswith("?"):
        return "Shot 1's voice_text must be one question ending with '?'."
    return ""


def translate(plan: dict, facts: list[str], paper: dict, task_id: str) -> dict:
    """The English plan: the Chinese plan with every spoken and shown word rewritten."""
    allowed = _numbers(json.dumps(plan, ensure_ascii=False)) | _numbers(" ".join(facts)) | _numbers(paper.get("date", ""))
    allowed |= _numbers(json.dumps({s["scene_id"]: s.get("data") for s in plan["scenes"]}))
    chinese = json.dumps(plan, ensure_ascii=False) + " ".join(facts)
    allowed |= {n for word, n in (("百", "100"), ("千", "1000"), ("万", "10000")) if word in chinese}  # 上千人 = over 1,000
    problem = ""
    for attempt in range(1, 4):
        answer = workflow._request_json(_prompt(plan, facts, paper, problem), task_id=task_id, stage="english")
        problem_text = _check(plan, answer, allowed)
        if not problem_text:
            break
        logger.warning(f"English version attempt {attempt}: {problem_text}")
        problem = f"\nYour previous answer had a problem: {problem_text} Fix it."
    else:
        raise RuntimeError(f"English version failed its checks: {problem_text}")
    en = copy.deepcopy(plan)
    for z, e in zip(en["scenes"], answer["scenes"]):
        for field in TEXT_FIELDS:
            z[field] = str(e.get(field) or "").strip()
        merged = e.get("data") if isinstance(e.get("data"), dict) else {}
        for path, value in _numeric_leaves(z.get("data") or {}).items():  # numbers always from the Chinese
            node = merged
            for key in path[:-1]:
                node = node.setdefault(key, {}) if isinstance(node, dict) else node[key]
            if isinstance(node, dict):
                node[path[-1]] = value
        z["data"] = {**(z.get("data") or {}), **merged}
    en["scenes"][0]["headline"] = en["scenes"][0]["voice_text"]  # the hook card shows the whole question
    if _academic(plan):  # the claim again at the end, on the same card: the video loops
        en["scenes"][-1]["voice_text"] = _closing(plan) or en["scenes"][0]["voice_text"]
        en["scenes"][-1]["headline"] = en["scenes"][0]["voice_text"]
        for card in (en["scenes"][0], en["scenes"][-1]):
            mark = str((card.get("data") or {}).get("highlight") or "")
            if mark not in card["headline"]:
                card["data"]["highlight"] = (en["scenes"][0].get("data") or {}).get("highlight", "") if card is en["scenes"][-1] else ""
            if card is en["scenes"][-1] and str(card["data"].get("highlight") or "") not in card["headline"]:
                card["data"]["highlight"] = ""
    else:
        en["scenes"][-1]["voice_text"] = ENDING
    en["full_voiceover"] = " ".join(s["voice_text"] for s in en["scenes"])
    en["opening_hook"] = en["scenes"][0]["voice_text"]
    for key in ("title", "cover_text", "description"):
        en[key] = str(answer.get(key) or "").strip()
    if _academic(plan):  # the title is the claim the video opens with, not a question (2026-11-30)
        en["title"] = en["scenes"][0]["voice_text"].strip()
        en["cover_text"] = en["title"][:45]
    en["hashtags"] = [str(h).lstrip("#").strip() for h in answer.get("hashtags") or [] if str(h).strip()][:6]
    return en


def deliver(root: Path, plan: dict, chinese_task: str, seconds: float, cfg: dict) -> None:
    from app.services import auto_video

    video = root / "output" / "final_video.mp4"
    link = mv.share(root, cfg)
    paper = mv._journal(root) or {}
    tags = " ".join(f"#{h}" for h in plan.get("hashtags") or [])
    message = (
        f"英文版（TikTok）· 时长 {auto_video._probe_seconds(video):.0f} 秒 · 用时 {seconds / 60:.0f} 分钟\n\n"
        f"【Title】{plan['title']}\n【Caption】{plan['description']}{mv.bgm_credit(root, cfg)}\n【Hashtags】{tags}\n\n"
        f"Paper: {paper.get('title_en', '')}\n{paper.get('journal', '')} · {paper.get('date', '')}\n{paper.get('doi_url', '')}\n"
        f"中文版任务：{chinese_task[:8]}"
    )
    if link:
        message += f"\n\n下载英文版：{link}/video.mp4\n封面：{link}/cover.png"
    title = f"英文版做好了：{plan['title']}"[:80]
    cover = root / "output" / "cover.jpg"
    extra = {"click": f"{link}/video.mp4", "download_url": f"{link}/video.mp4"} if link else {}
    mv.push(message, title=title, tags=["clapper", "gb"], cover=cover, **extra)


def existing(task_id: str) -> Path | None:
    """The English version already started for Chinese task ``task_id``, if any."""
    for marker in Path(mv.task_root(task_id)).parent.glob("*/english_of.txt"):
        if marker.read_text(encoding="utf-8").strip() == task_id:
            return marker.parent
    return None


def make(task_id: str, cfg: dict | None = None, *, notify: bool = True) -> str:
    """The English version of finished Chinese task ``task_id``; returns the new task id."""
    cfg = cfg or mv.settings()
    started = time.monotonic()
    src = mv.task_root(task_id)
    if not (src / "output" / "final_video.mp4").is_file():
        raise RuntimeError(f"Chinese video {task_id} is not finished")
    data = StoryboardInput.model_validate(mv._read(src / "input.json"))
    dst = existing(task_id)  # a rerun goes on from the earlier attempt (its translation is kept)
    if dst is None:
        dst = mv.task_root(str(uuid.uuid4()))
        # owner_approved.txt: the owner took the Chinese video as it is; the English one too (audit 2026-12-05)
        for name in ("input.json", "journal.json", "fact_check.json", "paper_focus.json", "style.txt", "owner_approved.txt"):
            if (src / name).is_file():
                shutil.copy2(src / name, dst / name)
        if (src / "authors").is_dir():  # the authors' photos found for the Chinese video (the academic title card shows them)
            shutil.copytree(src / "authors", dst / "authors", dirs_exist_ok=True)
        for image in (src / "images").glob("*"):
            shutil.copy2(image, dst / "images" / image.name)
        (dst / "lang.txt").write_text("en", encoding="utf-8")
        (dst / "english_of.txt").write_text(task_id, encoding="utf-8")
    en_id = dst.name
    if not (dst / "plan.json").is_file():
        plan = translate(mv._read(src / "plan.json"), data.known_facts, mv._journal(src) or {}, en_id)
        mv._write(dst / "plan.json", plan)
        mv._write(dst / "voiceover.json", {k: plan.get(k) for k in ("opening_hook", "full_voiceover", "title",
                                                                     "cover_text", "description", "hashtags")})
    plan = mv._read(dst / "plan.json")
    for wait in (60, 180, None):  # the free voice service sometimes stalls for minutes (2026-10-28; twice in a row 2026-11-19)
        try:
            timing = mv.synthesize_voice(dst, plan, cfg)
            break
        except Exception as exc:
            if wait is None:
                raise
            logger.warning(f"English voice-over failed ({exc}); trying again in {wait} s")
            time.sleep(wait)
    mv.author_photos(dst)
    if (src / "voxel_shots.json").is_file():  # the Chinese video's block-figure animation, at this voice's timing
        from app.services import voxel_shots

        voxel_shots.remake(dst, src, timing)
    mv.render(dst, plan, timing, en_id, cfg)
    if cfg.get("final_look", True) and not (dst / "visual_review.json").is_file():  # checked before TikTok too (2026-11-20)
        try:
            mv.final_look(dst, timing)
        except Exception as exc:  # noqa: BLE001 (the look must not stop a finished video)
            logger.warning(f"final look skipped: {type(exc).__name__}: {exc}")
    mv.make_cover(dst, plan, data)
    if notify:
        deliver(dst, plan, task_id, time.monotonic() - started, cfg)
    logger.info(f"English version done: {en_id} (of {task_id}) in {(time.monotonic() - started) / 60:.1f} min")
    return en_id


def main() -> None:
    parser = argparse.ArgumentParser(description="English (TikTok) version of a finished journal video.")
    parser.add_argument("task_id")
    parser.add_argument("--no-notify", action="store_true")
    args = parser.parse_args()
    print(make(args.task_id, notify=not args.no_notify))


if __name__ == "__main__":
    main()
