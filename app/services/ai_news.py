"""AI news videos, a second series beside the journal videos (2026-11-24).
Free feeds only (X/Twitter's API costs money and scraping it breaks its terms): official blogs, a tech site and
a Chinese AI site. One story is picked for ordinary viewers, its page is opened in headless Chromium (screenshot +
text, scripts/news_page.py), Claude takes the facts from that text alone, and the journal pipeline makes the video:
the screenshot stands where the paper's first page stands, the source where the journal stands (journal.json with
kind "ainews"), with its own writing rule (motion_prompts.AINEWS_RULE).

    python -m app.services.ai_news            # pick a story and make the video (no posting)
    python -m app.services.ai_news --list     # the candidates only
"""

from __future__ import annotations

import html as htmllib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from loguru import logger

from app.services import motion_video
from app.utils import utils

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
# (source as shown, feed); all free, checked 2026-11-24 (TechCrunch refuses, DeepMind's feed was empty)
FEEDS = [  # AI industry news (2026-11-24); all free, checked 2026-11-24
    ("OpenAI 官方博客", "https://openai.com/news/rss.xml"),
    ("科技媒体 The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("MIT 科技评论", "https://www.technologyreview.com/topic/artificial-intelligence/feed"),
    ("IT之家", "https://www.ithome.com/rss/"),
    ("量子位", "https://www.qbitai.com/feed"),
]
BROWSER_PYTHON = Path.home() / "tools" / "browser-venv" / "bin" / "python"
PAGE_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "news_page.py"
ATOM = "{http://www.w3.org/2005/Atom}"


def _used_path() -> Path:
    return Path(utils.storage_dir("ainews", create=True)) / "used.json"


def used() -> set[str]:
    try:
        return set(json.loads(_used_path().read_text("utf-8")))
    except (OSError, ValueError):
        return set()


def mark_used(link: str) -> None:
    _used_path().write_text(json.dumps(sorted(used() | {link}), ensure_ascii=False, indent=1), "utf-8")


def candidates(days: int = 3) -> list[dict]:
    """Stories of the last ``days`` days from every feed, newest first, not made yet."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    done, found = used(), []
    for source, feed in FEEDS:
        try:
            root = ET.fromstring(requests.get(feed, headers=UA, timeout=30).content)
        except (requests.RequestException, ET.ParseError) as exc:
            logger.warning(f"ai news feed failed: {feed}: {exc}")
            continue
        for item in root.findall(".//item"):
            entry = {"link": (item.findtext("link") or "").strip(), "title": item.findtext("title") or "",
                     "summary": item.findtext("description") or "", "when": item.findtext("pubDate") or ""}
            found.append((source, entry))
        for item in root.findall(f".//{ATOM}entry"):
            link = item.find(f"{ATOM}link")
            entry = {"link": (link.get("href") if link is not None else "") or "", "title": item.findtext(f"{ATOM}title") or "",
                     "summary": item.findtext(f"{ATOM}summary") or item.findtext(f"{ATOM}content") or "",
                     "when": item.findtext(f"{ATOM}updated") or item.findtext(f"{ATOM}published") or ""}
            found.append((source, entry))
    out, seen = [], set()
    for source, entry in found:
        try:
            when = parsedate_to_datetime(entry["when"]) if "," in entry["when"] else datetime.fromisoformat(entry["when"].replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        link = entry["link"]
        if not link or link in seen or link in done or when < since:
            continue
        seen.add(link)
        out.append({"source": source, "link": link, "title": htmllib.unescape(entry["title"]).strip(),
                    "summary": htmllib.unescape(re.sub(r"<[^>]+>", " ", entry["summary"]))[:400].strip(),
                    "date": when.date().isoformat()})
    return sorted(out, key=lambda c: c["date"], reverse=True)


CHOOSE_PROMPT = """你在给一个中文短视频账号挑 AI 产业新闻。这个板块讲的是 AI 这个行业里发生的大事，观众是对科技和商业感兴趣、但不写代码的普通人。
下面是最近两三天的新闻（标题、来源、摘要），里面混着和 AI 无关的科技新闻，那些不选。
挑出最适合做成半分钟到一分钟短视频的 3 条，按好坏排序。好新闻的标准：
1. 是 AI 产业的大事：大公司的重大动作（OpenAI、Anthropic、谷歌、Meta、微软、英伟达、苹果，国内的字节、阿里、腾讯、百度、
   DeepSeek、月之暗面、智谱、MiniMax 等）、重要新模型发布和谁领先谁落后、巨额融资和估值、芯片和算力、高管和核心人才变动、
   公司赚不赚钱、开源和闭源之争、收购合并、AI 抢了哪些工作；
2. 一句话就能讲清楚、有冲击力，最好有数字（多少钱、多少用户、多少倍）或者有反差（老大被超、巨头翻车、小公司逆袭）；
3. 来源是官方公告或可靠媒体的实报，不是活动报名、峰会通知、招聘、广告、软文；
4. 不碰政治、选举、军事、国际关系、某国政府（涉及政府的只讲公司和产业那一面，政治色彩重的不选），
   不选和色情、深度伪造色情、暴力、犯罪细节有关的；
5. 纯消费小产品（耳机、手表这类）、纯技术细节（训练方法、基准分数、开发者工具）往后排，除非它对行业格局有大影响。
每条先写出视频开头那句疑问句（大白话，不超过 16 个字），写不出让人想听的，就不选。

只返回 JSON 数组：[{{"index": 0, "question": "开头疑问句", "why": "一句话：为什么这是行业大事"}}]

新闻：
{listing}"""


def choose(found: list[dict], task_id: str) -> list[int]:
    from app.services import storyboard_workflow as workflow

    listing = "\n".join(f"[{i}] {c['date']} | {c['source']} | {c['title']} | {c['summary'][:200]}" for i, c in enumerate(found[:60]))
    answer = workflow._request_json(CHOOSE_PROMPT.format(listing=listing), task_id=task_id, stage="ainews-pick")
    picks = answer if isinstance(answer, list) else (answer or {}).get("items") or []
    out = []
    for p in picks:
        try:
            i = int(p["index"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= i < len(found) and i not in out:
            logger.info(f"ai news pick: {found[i]['title']} -> {p.get('question')} ({p.get('why')})")
            out.append(i)
    return out


def page(link: str, shot: Path) -> dict:
    """The article's text and a screenshot of its top (scripts/news_page.py in the browser venv)."""
    shot.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run([str(BROWSER_PYTHON), str(PAGE_SCRIPT), link, str(shot)], capture_output=True, text=True, timeout=180)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "why": (done.stderr or "no output")[-200:]}


BRIEF_PROMPT = """下面是一篇 AI 新闻的原文（可能是英文）。要把它做成中文短视频，请只根据原文整理素材，不得补充原文里没有的任何信息、数字或评价。

只返回 JSON：
{{"title_zh": "这条新闻的中文标题（大白话，不超过 24 字）",
  "finding": "一句话说清发生了什么（主语、动作齐全）",
  "facts": ["事实 1", "事实 2", "……"],
  "unknowns": "原文里明确说了的限制或还不确定的地方（比如还没上线、只对部分用户开放、官方未公布价格）；原文没说就写空字符串"}}
facts 写 5 到 8 条，每条是一句完整的中文，能单独看懂；原文里的数字、日期、产品名照抄，不换算；
优先写产业层面的：谁做了什么、涉及多少钱/多少用户/多大规模、和对手比怎么样、对行业格局意味着什么（原文里说了才写）。

来源：{source}
标题：{title}
原文：
{text}"""


def brief(story: dict, text: str, task_id: str) -> dict:
    from app.services import storyboard_workflow as workflow

    answer = workflow._request_json(BRIEF_PROMPT.format(source=story["source"], title=story["title"], text=text[:12000]),
                                    task_id=task_id, stage="ainews-brief")
    facts = [str(f).strip() for f in (answer or {}).get("facts") or [] if str(f).strip()]
    if len(facts) < 3:
        raise RuntimeError("原文里整理不出足够的事实")
    return {"title_zh": str(answer.get("title_zh") or "").strip(), "finding": str(answer.get("finding") or "").strip(),
            "facts": facts[:8], "unknowns": str(answer.get("unknowns") or "").strip()}


def prepare(story: dict, task_id: str, root: Path, cfg: dict) -> None:
    """The task as the journal pipeline expects it: input.json, journal.json (kind ainews), images/paper.png."""
    from app.models.storyboard import StoryboardInput
    from app.services import fact_check

    shot = root / "images" / "paper.png"
    read = page(story["link"], shot)
    if not read.get("ok"):
        raise RuntimeError(f"原文打不开：{read.get('why')}")
    info = brief(story, read["text"], task_id)
    facts = [f"F{i + 1}：{f}" for i, f in enumerate(info["facts"])]
    duration = int(cfg.get("journal_duration", 45))
    data = StoryboardInput(
        topic=(info["title_zh"] or story["title"])[:200],
        rough_copy=f"{info['finding']}\n不确定的地方：{info['unknowns'] or '无'}"[:8000],
        core_conclusion=(info["finding"] or info["title_zh"] or story["title"])[:1000],
        known_facts=facts,
        content_constraints=["只讲这条新闻，不扩展到别的新闻", "不评价公司好坏、不给投资建议", "不碰政治"],
        target_duration=duration,
    )
    meta = {"kind": "ainews", "source": story["source"], "journal": story["source"], "journal_zh": story["source"],
            "date": story["date"], "title_en": story["title"], "title_zh": info["title_zh"], "doi": "", "doi_url": story["link"],
            "release_url": story["link"], "page": "screenshot", "unknowns": info["unknowns"], "study": "", "limitations": info["unknowns"]}
    motion_video._write(root / "input.json", data.model_dump())
    motion_video._write(root / "journal.json", meta)
    motion_video._write(root / "fact_check.json", {"topic": data.topic, "source": story["link"],
                                                    "facts": [{"fact": fact_check.plain(f), "status": "source"} for f in facts]})


def make(cfg: dict | None = None, *, notify: bool = False, index: int | None = None) -> str:
    """Pick a story and make its video (not posted); returns the task id."""
    from app.services import auto_video

    cfg = cfg or motion_video.settings()
    auto_video.apply_llm_settings(cfg)
    task_id = utils.get_uuid()
    root = motion_video.task_root(task_id)
    found = candidates()
    if not found:
        raise RuntimeError("最近三天没有新的 AI 新闻")
    order = [index] if index is not None else choose(found, task_id)[:3]
    for i in order:
        try:
            prepare(found[i], task_id, root, cfg)
            mark_used(found[i]["link"])
            break
        except Exception as exc:  # noqa: BLE001 (the next pick)
            logger.warning(f"ai news story skipped ({found[i]['title'][:40]}): {exc}")
    else:
        raise RuntimeError("挑出的新闻都没能整理成素材")
    meta = json.loads((root / "journal.json").read_text("utf-8"))
    run = auto_video.Order(topic=f"AI新闻：{meta['title_zh'] or meta['title_en']}", duration=int(cfg.get("journal_duration", 45)),
                           kind="ainews", task_id=task_id)
    return motion_video.run_order(run, notify=notify)


def main() -> None:
    if "--list" in sys.argv:
        for i, c in enumerate(candidates()):
            print(i, c["date"], c["source"], "|", c["title"][:80])
        return
    index = int(sys.argv[sys.argv.index("--index") + 1]) if "--index" in sys.argv else None
    print(make(index=index))


if __name__ == "__main__":
    main()
