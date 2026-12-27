"""A held-back video is mended and posted on time, not left lying (2026-11-30: a held-back
video used to wait for a hand fix and its posting slot was lost).

fix_and_queue(): first the video is voiced and rendered again with the current rules (scripts/revoice.py: the voice's
misreadings reworded, pauses and pictures by today's code) and checked again; when that passes it takes the video's
place in the Douyin queue. When it does not, a new video is made from another paper the academic style can be made
from (today's list, then the classics), checked the same way; that one is queued instead. The user hears only the
outcome.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

from loguru import logger

from app.utils import utils

ROOT = Path(utils.root_dir())


def _revoice(task_id: str) -> str | None:
    """The task voiced and rendered again as a new task (scripts/revoice.py); its id, or None."""
    try:
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "revoice.py"), task_id[:8]], cwd=str(ROOT),
                                capture_output=True, text=True, timeout=2400)
        line = [x for x in (result.stdout or "").strip().splitlines() if x.startswith("{")][-1]
        return json.loads(line).get("task")
    except (subprocess.SubprocessError, IndexError, ValueError, OSError) as exc:
        logger.warning(f"repair: re-voicing {task_id} failed: {exc}")
        return None


def mend_territory(limit: int = 1, notify=None) -> list[str]:
    """Queued videos (Douyin, 视频号) that douyin.territory_problems holds are mended where they wait, not left held
    (2026-12-13): voiced and rendered again by scripts/revoice.py, which
    first swaps the picture that names a territory for a clean one and puts the wording right (academic.fix_territory);
    the new video takes the old one's place in both queues when it passes every check. One try per video; the new ids."""
    from app.services import douyin, weixin

    base = Path(utils.storage_dir("motion"))
    done: list[str] = []
    for task_id in dict.fromkeys(douyin.queued() + weixin.queued()):
        if len(done) >= limit:
            break
        root, tried = base / task_id, base / task_id / "territory_mend.json"
        if not (root / "plan.json").is_file() or tried.is_file() or not douyin.territory_problems(task_id):
            continue
        problems = douyin.territory_problems(task_id)
        logger.info(f"repair: {task_id} held for a territory problem; mended and rendered again")
        fixed = _revoice(task_id)
        ok = bool(fixed) and not douyin.ready(fixed)
        tried.write_text(json.dumps({"at": date.today().isoformat(), "new": fixed, "ok": ok}, ensure_ascii=False), "utf-8")
        if ok:
            done.append(fixed)
        if notify:
            title = str(json.loads((root / "plan.json").read_text("utf-8")).get("title") or "")
            if ok:
                notify(f"{title}\n画面或文案把港澳台和国家并列（{problems[0][:40]}），已经自动换图改词重做好，留在原来的排队位置，按时发。",
                       title="领土表述问题已自动修好", tags=["white_check_mark"])
            else:
                notify(f"{title}\n画面或文案把港澳台和国家并列，自动重做没过检查，这条先不发。任务 {task_id[:8]}，告诉 Claude 处理。",
                       title="领土表述问题没能自动修好", tags=["warning"])
    return done


def viable_links(cfg: dict, want: int = 1, limit: int = 15) -> list[str]:
    """Links of papers the academic style can be made from, checked (a free PDF that downloads, with figures): today's
    list first, then the open-access journals' papers, then the classics. (The first try asked the morning's pick logic
    for a topic and got a paywalled paper: the replacement fell back to the classic style, 2026-11-30.)"""
    from app.services import journal_video

    today = journal_video.proposal(date.today()) or {}
    made = {today.get("chosen"), *(today.get("extra") or [])}
    pool = [{"link": i["link"], "title": i.get("title", ""), "summary": "", "published": ""}
            for i in today.get("items") or [] if i.get("n") not in made]
    try:
        oa = [c for c in journal_video.journal_candidates(cfg) if c.get("oa")]
        pool += [c for c in oa if not c.get("evergreen")][:20] + [c for c in oa if c.get("evergreen")][:20]
    except Exception as exc:  # noqa: BLE001
        logger.info(f"repair: no open-access candidates: {exc}")
    done, found, checked = journal_video.used(), [], 0
    for c in pool:
        link = c["link"]
        if link in done or link.removeprefix("https://doi.org/") in done or journal_video.UNREVIEWABLE.search(c.get("title", "")):
            continue
        try:
            paper = journal_video.article(c)
        except Exception:  # noqa: BLE001
            continue
        checked += 1
        if journal_video._viable(paper):
            found.append(paper["doi_url"])
            if len(found) >= want:
                break
        if checked >= limit:
            break
    logger.info(f"repair: {len(found)} paper(s) the academic style can be made from, of {checked} checked")
    return found


def _replacement(cfg: dict) -> str | None:
    """A new video from a paper the academic style can be made from; its task id when it passed the checks and is queued,
    else None. No repair of its own (no endless chain)."""
    from app.services import auto_video, douyin, journal_video

    questions = journal_video.list_questions()
    for link in viable_links(cfg, want=2):
        # the question the topic was picked for, when it is from a list: the opening answers it (2026-12-04)
        topic = f"期刊 {link}" + (f" 方向：{questions[link]}" if questions.get(link) else "")
        order = auto_video.Order(topic=topic, duration=int(cfg.get("journal_duration", 45)),
                                 order_id=f"journal-{date.today().isoformat()}-repair", kind="journal", feedback="no-repair")
        try:
            task_id = journal_video.run_order(order, notify=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"repair: replacement from {link} failed: {exc}")
            continue
        if task_id in douyin.queued():
            return task_id
    return None


def fix_and_queue(task_id: str, cfg: dict, notify=None) -> str | None:
    """Mend a held-back video and queue it, or queue a replacement; the id now queued, or None (the user is told)."""
    from app.services import douyin

    problems = douyin.ready(task_id)  # every check a post needs, not only the voice (audit 2026-12-05)
    say = notify or (lambda *a, **k: None)
    logger.info(f"repair: {task_id} held back ({len(problems)} problems); voiced and rendered again")
    root = Path(utils.storage_dir("motion")) / task_id
    classic = (root / "style.txt").is_file() and (root / "style.txt").read_text("utf-8").strip() == "classic" \
        and str(cfg.get("journal_style") or "") == "academic"
    # a classic-style video is not voiced again (it would stay classic, which the user no longer wants): replaced at once
    fixed = _revoice(task_id) if problems and not classic else None
    if fixed and not douyin.ready(fixed):
        douyin.enqueue(fixed)
        say(f"这期被检查拦下（{'；'.join(p[:40] for p in problems[:2])}），已经自动重做好并排进发布队列，按时发。",
            title="被拦的已自动修好", tags=["white_check_mark"])
        return fixed
    logger.info(f"repair: {task_id} still has problems after re-voicing; a replacement video is made")
    other = _replacement(cfg)
    if other:
        say(f"这期被检查拦下，自动重做也没过（{'；'.join(p[:40] for p in problems[:2])}），已经换了一篇论文重新做好，排进发布队列，按时发。",
            title="被拦的已换题重做", tags=["white_check_mark"])
        return other
    say(f"这期被检查拦下，自动重做和换题都没成功：\n" + "\n".join(f"· {p}" for p in problems[:5]) + f"\n任务 {task_id[:8]}，告诉 Claude 处理。",
        title="被拦的没能自动修好", tags=["warning"])
    return None
