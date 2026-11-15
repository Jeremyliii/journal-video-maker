"""A hot, slightly counter-intuitive study → a ~60 s animated video that opens with its source.

Made every morning without asking (deploy/mpt-journal-daily.timer queues one order with
the weekday's theme), and on demand by sending "期刊" (optionally with a theme:
"期刊 睡眠") to the video topic.

1. Candidates: ScienceDaily's health, mind and relationship feeds (university press
   releases about new papers; free, keyless), newest first, minus the ones already used.
2. The LLM picks the most counter-intuitive one that matters for ordinary life and
   studied people (not cells or mice).
3. The press release gives the DOI; OpenAlex (free, keyless) the journal, date,
   authors, abstract and whether a free PDF exists.
4. The "first page" shown in the video: page 1 of the free PDF when there is one;
   otherwise an abstract page typeset from the official record (journal, title,
   authors, DOI, abstract) and labelled as such. Publisher sites sit behind bot
   checks, which this never tries to get past.
5. The facts the script may use come only from the press release and the abstract;
   a fact whose figures are not in that text is dropped (fact_check.unsourced).
6. motion_video makes the video, with a "paper" scene (journal + first page) as the
   second shot and the journal rules instead of the Europe stance.
"""

from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from loguru import logger
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.config import config
from app.models.storyboard import StoryboardInput
from app.services import fact_check, motion_video, url_guard
from app.services import storyboard_workflow as workflow
from app.utils import utils

UA = {"User-Agent": "MoneyPrinterTurbo-journal/1.0 (https://github.com/harry0703/MoneyPrinterTurbo; personal use)"}
FEEDS = [
    "https://www.sciencedaily.com/rss/health_medicine.xml",
    "https://www.sciencedaily.com/rss/mind_brain.xml",
    "https://www.sciencedaily.com/rss/mind_brain/relationships.xml",
    "https://www.sciencedaily.com/rss/mind_brain/psychology.xml",
    "https://www.sciencedaily.com/rss/health_medicine/nutrition.xml",
    "https://www.sciencedaily.com/rss/health_medicine/fitness.xml",
    "https://www.sciencedaily.com/rss/health_medicine/healthy_aging.xml",
    # 情感与人际关系: how people treat each other, and family life
    "https://www.sciencedaily.com/rss/mind_brain/social_psychology.xml",
    "https://www.sciencedaily.com/rss/mind_brain/parenting.xml",
]
# 情感与人际关系 straight from the journals: ScienceDaily's relationship feeds carry
# few such studies, and PsyPost / Medical Xpress / Phys.org articles are behind bot checks. OpenAlex
# lists the newest papers of these journals, with abstracts. Name -> OpenAlex source id:
RELATIONSHIP_JOURNALS = {
    "Journal of Personality and Social Psychology": "S29984966", "Personal Relationships": "S201186940",
    "Journal of Social and Personal Relationships": "S12430390", "Journal of Marriage and Family": "S146344",
    "Personality and Social Psychology Bulletin": "S187348256", "Social Psychological and Personality Science": "S138235560",
    "Psychological Science": "S58854535", "Emotion": "S118198609", "Journal of Family Psychology": "S50147421",
    "Evolution and Human Behavior": "S148068116", "Journal of Happiness Studies": "S202734349",
    "Computers in Human Behavior": "S204030396", "Cyberpsychology, Behavior, and Social Networking": "S118036144",
}
DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>&]+")
# Sex topics do not pass WeChat Channels review:
# such candidates are dropped before the picker sees them.
# Titles only: a summary that mentions sex in passing (e.g. a jealousy study) is fine; "出轨" is fine too.
UNREVIEWABLE = re.compile(r"\bsex(?:ual(?:ity|ly)?|ting)?\b|intercourse|\bporn|erotic|orgasm|hook-?up|"
                          r"masturbat|\bcondom|\bkink|\bfetish|libido", re.I)
ORDER = re.compile(r"^\s*(期刊|论文)(视频)?\s*[:：]?\s*(.*)$", re.S)
PAGE = (1080, 1920)  # the typeset abstract page fills the 9:16 frame edge to edge
PAGE_TOP = 260  # the video lays the journal badge over the top of the page
PAGE_MARGIN = 64  # narrow side margins: the page should fill the frame
# The daily video's theme, in an 8-day cycle so the days mix health, people and daily life.
# 情感与人际关系 comes twice a cycle.
THEMES = ["情感与人际关系", "健康", "情感与人际关系", "心理", "情感与人际关系", "生活习惯", "情感与人际关系", "饮食"]
# What a theme means to the topic picker (the order carries only the theme's name)
THEME_HINTS = {
    "情感与人际关系": "情感与人际关系：恋爱和婚姻里的相处、情绪价值、吵架与和好、信任和吃醋、友谊、孤独、和父母孩子的相处、"
                     "怎么说话让人舒服——研究的是普通人之间的相处，结论能用在自己身上；不碰性和亲热（出轨、吃醋可以）",
}


def theme_of(day: date) -> str:
    return THEMES[day.toordinal() % len(THEMES)]


def settings() -> dict:
    return config.auto_video


def _used_path() -> Path:
    return Path(utils.storage_dir("journal", create=True)) / "used.json"


def used() -> set[str]:
    try:
        return set(json.loads(_used_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def mark_used(*keys: str) -> None:
    _used_path().write_text(json.dumps(sorted(used() | {k for k in keys if k}), indent=1), encoding="utf-8")


# -------------------------------------------------------------------- finding


def candidates(cfg: dict) -> list[dict]:
    """Press releases from the last ``journal_max_age_days`` days, newest first, not used yet."""
    since = datetime.now(timezone.utc) - timedelta(days=int(cfg.get("journal_max_age_days", 21)))
    done = used()
    seen, found = set(), []
    for feed in FEEDS:
        try:
            items = ET.fromstring(requests.get(feed, headers=UA, timeout=20).content).findall(".//item")
        except (requests.RequestException, ET.ParseError) as exc:
            logger.warning(f"feed failed: {feed}: {exc}")
            continue
        for item in items:
            link = (item.findtext("link") or "").strip()
            try:
                published = parsedate_to_datetime(item.findtext("pubDate") or "")
            except (TypeError, ValueError):
                published = datetime.now(timezone.utc)
            if not link or link in seen or link in done or published < since:
                continue
            seen.add(link)
            found.append({
                "link": link,
                "title": htmllib.unescape(item.findtext("title") or "").strip(),
                "summary": htmllib.unescape(re.sub(r"<[^>]+>", "", item.findtext("description") or "")).strip(),
                "published": published.date().isoformat(),
            })
    found += [c for c in journal_candidates(cfg) if c["link"] not in seen and c["link"] not in done
              and c["link"].removeprefix("https://doi.org/") not in done]
    found = [c for c in found if not UNREVIEWABLE.search(c["title"])]
    return sorted(found, key=lambda c: c["published"], reverse=True)


def journal_candidates(cfg: dict) -> list[dict]:
    """The newest papers (with an abstract) of RELATIONSHIP_JOURNALS, as doi.org links: a "期刊 <link>"
    order makes exactly that study, with the abstract as its only text."""
    since = (date.today() - timedelta(days=int(cfg.get("journal_max_age_days_journals", 45)))).isoformat()
    try:
        r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
            "filter": f"primary_location.source.id:{'|'.join(RELATIONSHIP_JOURNALS.values())},"
                      f"from_publication_date:{since},has_abstract:true,type:article",
            "sort": "publication_date:desc", "per_page": 60,
            "select": "doi,title,publication_date,abstract_inverted_index"})
        r.raise_for_status()
    except requests.RequestException as exc:
        logger.warning(f"journal candidates failed: {exc}")
        return []
    return [{"link": w["doi"], "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
             "published": w.get("publication_date") or ""}
            for w in r.json().get("results") or [] if w.get("doi") and w.get("title")]


def choose_noted(found: list[dict], hint: str, task_id: str, count: int = 3, *,
                 spread: bool = False) -> list[tuple[int, str, str, str]]:
    """(index, opening question, why, theme) of the best candidates, best first (the LLM ranks; code
    keeps it valid). ``spread``: different themes, ranked by how much people will want to watch."""
    listing = [{"index": i, "title": c["title"], "summary": c["summary"][:300], "date": c["published"]}
               for i, c in enumerate(found[:140])]  # press releases and journal papers
    answer = workflow._request_json(_choose_prompt(listing, hint, count, spread=spread), task_id=task_id, stage="article")
    picks: list[tuple[int, str, str, str]] = []
    for item in answer if isinstance(answer, list) else []:
        try:
            index = int(item.get("index"))
        except (AttributeError, TypeError, ValueError):
            continue
        if 0 <= index < len(listing) and index not in [p[0] for p in picks]:
            picks.append((index, str(item.get("question") or "").strip(), str(item.get("why") or "").strip(),
                          str(item.get("theme") or "").strip()))
            logger.info(f"topic pick: {listing[index]['title'][:70]} — {item.get('question', '')}")
    return picks


def choose(found: list[dict], hint: str, task_id: str) -> list[int]:
    """Indexes of the best candidates, best first."""
    return [pick[0] for pick in choose_noted(found, hint, task_id)]


def _release(link: str) -> tuple[str, str | None]:
    """(press release text, DOI) of a ScienceDaily story."""
    page = url_guard.get(link, headers=UA, timeout=30).text  # the link may come from an ntfy order
    start = page.find('id="first"')
    end = page.find("Story Source", start if start >= 0 else 0)
    body = page[start:end] if start >= 0 and end > start else page
    text = htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body.split(">", 1)[-1]))).strip()
    reference = page[page.find("Journal Reference"):] if "Journal Reference" in page else page
    doi = DOI.search(reference)
    return text[:12000], doi.group(0).rstrip(".,;)") if doi else None


def _abstract(index: dict | None) -> str:
    if not index:
        return ""
    words = sorted((pos, word) for word, positions in index.items() for pos in positions)
    return " ".join(word for _, word in words)


def _pubmed_abstract(pmid: str) -> str:
    """The whole abstract from PubMed ("" if there is none). OpenAlex's copy can be cut short: for
    10.1037/emo0001757 it began mid-sentence at "= .06, [-.06, .17])", after the italic r's (2026-11-01)."""
    number = re.sub(r"\D", "", str(pmid or "").rsplit("/", 1)[-1])
    if not number:
        return ""
    try:
        response = requests.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                                params={"db": "pubmed", "id": number, "rettype": "abstract", "retmode": "xml"},
                                headers=UA, timeout=30)
        root = ET.fromstring(response.content) if response.status_code == 200 else None
    except (requests.RequestException, ET.ParseError) as exc:
        logger.info(f"PubMed abstract not available: {exc}")
        return ""
    parts = []
    for node in root.iter("AbstractText") if root is not None else []:
        text = re.sub(r"\s+", " ", "".join(node.itertext())).strip()
        label = node.get("Label")
        if text:
            parts.append(f"{label.capitalize()}: {text}" if label and label.upper() not in ("UNLABELLED", "UNASSIGNED") else text)
    return " ".join(parts)


# News sections, not papers: Nature news (d41586), Science news (science.z…), BMJ news (bmj.n/q…).
NEWS_DOI = re.compile(r"^10\.1038/d4158\d-|^10\.1126/science\.z|^10\.1136/bmj\.[nq]\d", re.I)


def _news_story(doi: str, w: dict) -> bool:
    """A news story about a study rather than the study. 2026-10-28: a ScienceDaily repost of The
    Conversation cited Nature's news piece (one reporter, no abstract), so the video credited
    《自然》 with a study published in Nature Medicine. No abstract alone is not enough: OpenAlex
    lacks abstracts for some real papers, which have many authors."""
    return bool(NEWS_DOI.match(doi)) or (not w.get("abstract_inverted_index") and len(w.get("authorships") or []) <= 2)


def _study_behind(w: dict) -> dict | None:
    """The research paper a news story cites: has an abstract, 3+ authors, published within
    half a year of the story."""
    told = str(w.get("publication_date") or "")
    for ref in (w.get("referenced_works") or [])[:8]:
        r = requests.get(f"https://api.openalex.org/works/{ref.rsplit('/', 1)[-1]}", headers=UA, timeout=30)
        if r.status_code != 200:
            continue
        study = r.json()
        when = str(study.get("publication_date") or "")
        close = bool(told and when) and abs((date.fromisoformat(told) - date.fromisoformat(when)).days) <= 183
        if study.get("abstract_inverted_index") and len(study.get("authorships") or []) >= 3 and close:
            return study
    return None


def article(candidate: dict) -> dict:
    """Everything the video needs about one study; raises when it is not a journal paper.
    The link is a press release, or a doi.org link (then the abstract is the only text)."""
    direct = DOI.search(candidate["link"]) if "doi.org/" in candidate["link"] else None
    text, doi = ("", direct.group(0)) if direct else _release(candidate["link"])
    if not doi:
        raise RuntimeError("新闻稿里没有 DOI")
    work = requests.get(f"https://api.openalex.org/works/doi:{doi}", headers=UA, timeout=30)
    if work.status_code != 200:
        raise RuntimeError(f"OpenAlex 查不到 {doi}")
    w = work.json()
    if _news_story(doi, w):
        study = _study_behind(w)
        if study is None or not study.get("doi"):
            raise RuntimeError(f"{doi} 是新闻报道，不是研究论文，也找不到它报道的原始研究")
        logger.info(f"{doi} is a news story; using the study it cites: {study['doi']}")
        w, doi = study, study["doi"].removeprefix("https://doi.org/")
    source = ((w.get("primary_location") or {}).get("source") or {})
    authors = [a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")]
    first_institutions = ((w.get("authorships") or [{}])[0].get("institutions") or [])
    oa = w.get("best_oa_location") or {}
    return {
        "doi": doi,
        "doi_url": f"https://doi.org/{doi}",
        "title": w.get("title") or candidate["title"],
        "journal": source.get("display_name") or "",
        "date": w.get("publication_date") or "",
        "authors": authors,
        "institution": first_institutions[0].get("display_name", "") if first_institutions else "",
        "country": first_institutions[0].get("country_code", "") if first_institutions else "",
        "abstract": _pubmed_abstract((w.get("ids") or {}).get("pmid", "")) or _abstract(w.get("abstract_inverted_index")),
        "pdf_url": oa.get("pdf_url") or "",
        "pmid": (w.get("ids") or {}).get("pmid", ""),
        "release": text,
        "release_title": candidate["title"],
        "release_url": candidate["link"],
    }


# ------------------------------------------------------------------ first page


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        path = subprocess.run(["fc-match", "-f", "%{file}", name], capture_output=True, text=True, timeout=30).stdout.strip()
        return ImageFont.truetype(path, size)
    except (OSError, subprocess.SubprocessError):
        return ImageFont.load_default(size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return lines + ([line] if line else [])


def abstract_page(paper: dict, out: Path) -> Path:
    """A journal-style abstract page typeset from the official record (not a screenshot)."""
    w, h = PAGE
    margin = PAGE_MARGIN
    img = Image.new("RGB", PAGE, "white")
    draw = ImageDraw.Draw(img)
    serif, serif_bold = _font("Liberation Serif", 35), _font("Liberation Serif:bold", 58)
    sans, sans_small = _font("Liberation Sans", 30), _font("Liberation Sans", 25)
    y = PAGE_TOP
    draw.text((margin, y), paper["journal"], font=_font("Liberation Serif:bold:italic", 44), fill="#1b3a6b")
    y += 66
    draw.text((margin, y), f"{paper['date']}   ·   doi: {paper['doi']}", font=sans_small, fill="#666666")
    y += 50
    draw.line((margin, y, w - margin, y), fill="#1b3a6b", width=3)
    y += 40
    for line in _wrap(draw, paper["title"], serif_bold, w - 2 * margin)[:5]:
        draw.text((margin, y), line, font=serif_bold, fill="#111111")
        y += 72
    y += 16
    names = paper["authors"][:8]
    authors = ", ".join(names) + (", et al." if len(paper["authors"]) > 8 else "")
    for line in _wrap(draw, authors, sans, w - 2 * margin)[:3]:
        draw.text((margin, y), line, font=sans, fill="#1f5fa8")
        y += 42
    if paper.get("institution"):
        draw.text((margin, y + 4), paper["institution"][:80], font=sans_small, fill="#666666")
        y += 40
    y += 30
    draw.text((margin, y), "Abstract", font=_font("Liberation Serif:bold", 42), fill="#111111")
    y += 64
    for line in _wrap(draw, paper["abstract"] or paper["release"][:1500], serif, w - 2 * margin):
        if y > h - 170:
            break
        draw.text((margin, y), line, font=serif, fill="#222222")
        y += 50
    _fade_bottom(img)
    draw.rectangle((0, h - 100, w, h), fill="white")  # no "typeset from the official record" footer
    img.save(out)
    return out


def _fade_bottom(img: Image.Image) -> None:
    """Fade whatever runs off the bottom of the page into white."""
    w, h = img.size
    fade = Image.new("L", (1, 160))
    for i in range(160):
        fade.putpixel((0, i), int(255 * i / 159))
    img.paste(Image.new("RGB", (w, 160), "white"), (0, h - 260), fade.resize((w, 160)))


def fill_page(page: Image.Image) -> Image.Image:
    """A PDF page laid on the 9:16 page: its white margins trimmed so the text runs the full
    width, starting under the journal badge. An A4 page scaled to the frame width left a
    quarter of the frame empty below it (user: "铺满一些，少留点空隙", 2026-10-27)."""
    page = page.convert("RGB")
    ink = ImageOps.invert(page.convert("L")).point(lambda v: 255 if v > 40 else 0).getbbox()
    if ink:
        pad = round(page.width * 0.015)
        page = page.crop((max(0, ink[0] - pad), max(0, ink[1] - pad),
                          min(page.width, ink[2] + pad), min(page.height, ink[3] + pad)))
    width = PAGE[0] - 2 * (PAGE_MARGIN // 2)  # the page's own padding is margin enough
    page = page.resize((width, round(page.height * width / page.width)), Image.LANCZOS)
    canvas = Image.new("RGB", PAGE, "white")
    canvas.paste(page.crop((0, 0, width, min(page.height, PAGE[1] - PAGE_TOP))), (PAGE_MARGIN // 2, PAGE_TOP))
    if page.height > PAGE[1] - PAGE_TOP:
        _fade_bottom(canvas)
    return canvas


def pdf_first_page(url: str, out: Path) -> Path | None:
    """Page 1 of a free PDF, or None (not a PDF, behind a bot check, or a failed download)."""
    try:
        response = requests.get(url, headers=UA, timeout=60)
    except requests.RequestException as exc:
        logger.info(f"free PDF not downloadable: {exc}")
        return None
    if response.status_code != 200 or not response.content.startswith(b"%PDF"):
        logger.info(f"free PDF not available as a PDF ({response.status_code}): {url}")
        return None
    pdf = out.with_suffix(".pdf")
    pdf.write_bytes(response.content)
    stem = out.with_suffix("")
    result = subprocess.run(["pdftoppm", "-png", "-f", "1", "-l", "1", "-scale-to-x", str(2 * PAGE[0]), "-scale-to-y", "-1",
                             "-singlefile", str(pdf), str(stem)], capture_output=True, text=True, timeout=120)
    pdf.unlink(missing_ok=True)
    if result.returncode != 0 or not out.is_file():
        logger.info(f"pdftoppm failed: {result.stderr[-200:]}")
        return None
    with Image.open(out) as page:
        filled = fill_page(page)
    filled.save(out)
    return out


def first_page(paper: dict, out: Path) -> str:
    """Writes the page shown in the video; returns how it was made ("pdf" or "abstract")."""
    if paper.get("pdf_url") and pdf_first_page(paper["pdf_url"], out):
        return "pdf"
    abstract_page(paper, out)
    return "abstract"


# ---------------------------------------------------------------------- brief


def brief(paper: dict, task_id: str, duration: int) -> tuple[StoryboardInput, dict, list[str]]:
    """The storyboard input, the paper meta for the video, and the facts dropped as unsourced."""
    answer = workflow._request_json(_brief_prompt(paper), task_id=task_id, stage="article")
    if not isinstance(answer, dict):
        raise RuntimeError("the article brief is not a JSON object")
    source_text = f"{paper['release']}\n{paper['abstract']}\n{paper['title']}"
    facts, dropped = [], []
    for fact in answer.get("known_facts") or []:
        fact = fact_check.plain(str(fact))
        if not fact:
            continue
        if fact_check.unsourced(fact, [source_text]):  # a figure the paper and release don't have
            dropped.append(fact)
        elif fact not in facts:
            facts.append(fact)
    journal_zh = re.sub(r"[《》]", "", str(answer.get("journal_zh") or "")).strip()  # the brackets are added on screen
    journal_name = f"《{journal_zh}》（{paper['journal']}）" if journal_zh else f"期刊 {paper['journal']}"
    month = re.match(r"(\d{4})-(\d{2})", paper["date"] or "")
    when = f"{month.group(1)}年{int(month.group(2))}月" if month else paper["date"]
    facts.insert(0, f"这项研究于{when}发表在{journal_name}上")
    if len(facts) < 3:
        raise RuntimeError("从论文里整理出的可用事实太少")
    meta = {
        "doi": paper["doi"], "doi_url": paper["doi_url"], "journal": paper["journal"], "journal_zh": journal_zh,
        "date": paper["date"], "title_en": paper["title"], "title_zh": str(answer.get("title_zh") or "").strip(),
        "study": str(answer.get("study") or ""), "limitations": str(answer.get("limitations") or ""),
        "release_url": paper["release_url"], "pmid": paper.get("pmid", ""),
    }
    data = StoryboardInput(
        topic=meta["title_zh"] or paper["release_title"][:200],
        rough_copy=f"{answer.get('finding', '')}\n{meta['study']}\n局限：{meta['limitations']}"[:8000],
        core_conclusion=str(answer.get("finding") or meta["title_zh"])[:1000],
        known_facts=[f"F{i}：{fact}" for i, fact in enumerate(facts[:20], 1)],
        content_constraints=["只讲这项研究，不扩展到其他研究", "不给具体的用药、剂量或治疗建议"],
        target_duration=duration,
    )
    return data, meta, dropped


# ---------------------------------------------------------------------- order


def run_order(order, *, notify: bool = True, order_path: Path | None = None) -> str:
    """Pick a study, prepare the task (facts, first page, paper meta), then make the video."""
    from dataclasses import asdict

    from app.services import auto_video

    cfg = settings()
    auto_video.apply_llm_settings(cfg)
    task_id = order.task_id or utils.get_uuid()
    root = motion_video.task_root(task_id)
    if not (root / "journal.json").is_file():
        hint = (ORDER.match(order.topic or "") or [None] * 4)[3] or ""
        try:
            paper, meta, data, dropped = _prepare(hint.strip(), task_id, root, cfg)
        except Exception as exc:
            logger.exception(f"journal video failed while picking a study: {exc}")
            if notify:
                auto_video._notify(f"要求：{order.topic}\n原因：{str(exc)[:400]}", title="期刊视频失败", tags=["warning"])
            raise
        motion_video._write(root / "input.json", data.model_dump())
        motion_video._write(root / "journal.json", meta)
        motion_video._write(root / "fact_check.json", {
            "topic": data.topic, "source": meta["doi_url"],
            "facts": [{"fact": fact_check.plain(f), "status": "paper"} for f in data.known_facts]
            + [{"fact": f, "status": "figures_removed", "rewritten": ""} for f in dropped],
        })
        mark_used(paper["release_url"], paper["doi"])
        order.topic = f"期刊：{meta['title_zh'] or paper['release_title']}"
    order.task_id = task_id
    if order_path is not None:
        order_path.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
    task_id = motion_video.run_order(order, notify=notify, order_path=order_path)
    if cfg.get("douyin_auto_post", False):  # the Chinese video waits its turn for Douyin
        from app.services import douyin

        # posted by mpt-douyin-post.timer; a video whose voice checks still show a problem is held back
        douyin.enqueue_checked(task_id, auto_video._notify if notify else None)
    if cfg.get("english_version", True):  # an English version for TikTok
        from app.services import english_version

        try:
            english_task = english_version.make(task_id, cfg, notify=notify)
            if cfg.get("tiktok_auto_post", False):  # the English video waits its turn for TikTok
                from app.services import tiktok

                tiktok.enqueue(english_task)  # posted by mpt-tiktok-post.timer
        except Exception as exc:  # the Chinese video is already out; only the English one is missing
            logger.exception(f"English version failed: {exc}")
            if notify:
                auto_video._notify(f"中文版已发出，英文版没做成。\n原因：{str(exc)[:300]}\n"
                                   f"重做：python -m app.services.english_version {task_id}",
                                   title="英文版失败", tags=["warning"])
    return task_id


def _prepare(hint: str, task_id: str, root: Path, cfg: dict):
    duration = int(cfg.get("journal_duration", 60))
    link = re.search(r"https?://\S+", hint)
    if link:  # "期刊 <press release or doi.org link>": exactly that study
        paper = article({"link": link.group(0), "title": "", "summary": "", "published": ""})
        picks = [(paper, link.group(0))]
    else:
        found = candidates(cfg)
        if not found:
            raise RuntimeError("最近没有新的研究新闻稿（或都做过了）")
        picks = [(None, found[i]) for i in choose(found, hint, task_id)[:4]]
    for paper, candidate in picks:
        try:
            paper = paper or article(candidate)
            data, meta, dropped = brief(paper, task_id, duration)
        except Exception as exc:  # no DOI, not in OpenAlex, too few facts: try the next pick
            logger.warning(f"skipping {candidate if isinstance(candidate, str) else candidate['link']}: {exc}")
            continue
        meta["page"] = first_page(paper, root / "images" / "paper.png")
        logger.info(f"journal video: {paper['journal']} · {paper['title'][:80]} ({meta['page']})")
        return paper, meta, data, dropped
    raise RuntimeError("挑出的文章都缺少论文信息（DOI 或摘要），这次没做成")


# ------------------------------------------------------------ morning proposals
# A list of topics goes out early every day and the operator picks one; without a reply the first is
# made. Ten topics over different themes, most appealing first.
# 07:00 (mpt-journal-propose.timer) a numbered list goes out; a reply with a number starts that video
# at once; at 09:00 (mpt-journal-daily.timer) no reply means the first one.
NO_LIST_NOTE = "到点（09:00）我会自己挑一篇来做；想指定就发“期刊 方向”或“期刊 链接”。"
PICK = re.compile(r"^\s*(?:选题?|要|做|第)?\s*(\d{1,2})\s*(?:个|号|篇)?\s*$")
CHANGE_WORDS = {"换", "换一批", "换一换", "都不要", "都不行", "再来几个"}


def _proposal_path(day: date) -> Path:
    return Path(utils.storage_dir("journal/proposals", create=True)) / f"{day.isoformat()}.json"


def proposal(day: date | None = None) -> dict | None:
    path = _proposal_path(day or date.today())
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_proposal(record: dict) -> None:
    _proposal_path(date.fromisoformat(record["date"])).write_text(json.dumps(record, ensure_ascii=False, indent=1),
                                                                   encoding="utf-8")


def propose(today: date | None = None, *, notify: bool = True, exclude: set[str] | None = None) -> dict | None:
    """Rank today's candidates for the day's theme and send the list. Every item is checked to be a
    research paper (DOI, not a news story) first, so a pick never fails on that."""
    from app.services import auto_video

    day = today or date.today()
    cfg = settings()
    auto_video.apply_llm_settings(cfg)
    count = int(cfg.get("journal_propose_count", 10))
    theme = "不同主题"
    found = [c for c in candidates(cfg) if c["link"] not in (exclude or set())]
    if not found:
        if notify:
            auto_video._notify("最近没有新的研究新闻稿（或都做过了），今天先不发选题。", title="今天没有选题", tags=["warning"])
        return None
    items, per_theme = [], {}
    for index, question, why, label in choose_noted(found, "", f"propose-{day}", count=count + 5, spread=True):
        if per_theme.get(label, 0) >= 2 and label:  # the picker was told: two a theme at most
            continue
        c = found[index]
        try:
            paper = article(c)
        except Exception as exc:  # no DOI, a news story with no study behind it, not in OpenAlex
            logger.info(f"proposal skips {c['link']}: {exc}")
            continue
        per_theme[label] = per_theme.get(label, 0) + 1
        items.append({"n": len(items) + 1, "link": c["link"], "title": c["title"], "question": question, "why": why,
                      "theme": label, "journal": paper["journal"], "date": paper["date"], "doi": paper["doi"]})
        if len(items) == count:
            break
    if not items:
        if notify:
            auto_video._notify(f"这次没挑出能用的选题（候选都不是能查到的研究论文）。{NO_LIST_NOTE}", title="今天没有选题", tags=["warning"])
        return None
    made = any(any(auto_video.work_dir(folder).glob(f"*journal-{day.isoformat()}.json")) for folder in ("queue", "done", "failed"))
    # the day's video already made (e.g. a list asked for later in the day): every pick is an extra one
    record = {"date": day.isoformat(), "theme": theme, "items": items, "status": "made" if made else "pending", "chosen": None,
              "sent_at": datetime.now(timezone.utc).isoformat(), "choose_by": str(cfg.get("journal_choose_by", "09:00"))}
    _save_proposal(record)
    if notify:
        lines = [f"{i['n']}. 【{i['theme'] or '其他'}】{i['question']}\n   {i['journal']} · {i['date'][:7]}" for i in items]
        head = ("今天那期已经做了，回复数字就再加做一期。" if made else
                f"按吸引人程度排好了。回复数字选一个，马上开做；{record['choose_by']} 前没选，我就做第 1 个。回复“换一批”重新挑。")
        auto_video._notify(
            head + "\n\n" + "\n".join(lines),
            title="今天的 10 个选题", tags=["bulb"])
    return record


def pick(n: int, day: date | None = None, *, by: str = "user") -> Path | None:
    """Queue item ``n`` of the day's list as the day's journal video (or an extra one if the day's is done)."""
    from app.services import auto_video

    day = day or date.today()
    record = proposal(day)
    if not record or not 1 <= n <= len(record["items"]):
        return None
    item = record["items"][n - 1]
    first = record["status"] == "pending"
    order_id = f"journal-{day.isoformat()}" if first else f"journal-{day.isoformat()}-extra-{n}"
    order = auto_video.Order(topic=f"期刊 {item['link']}", duration=int(settings().get("journal_duration", 60)),
                             order_id=order_id, kind="journal")
    path = auto_video.enqueue(order)
    if first:
        record.update(status=by, chosen=n)
    record.setdefault("extra", [])
    if not first:
        record["extra"].append(n)
    _save_proposal(record)
    return path


def _picked(record: dict, n: int) -> bool:
    """Item ``n`` of the day's list is already waiting, being made or made. A failed or cancelled
    order does not count: the number can be sent again."""
    from app.services import auto_video

    day = record["date"]
    ids = [f"journal-{day}-extra-{n}"] + ([f"journal-{day}"] if record.get("chosen") == n else [])
    return any(any(auto_video.work_dir(folder).glob(f"*-{order_id}.json")) for folder in ("queue", "done") for order_id in ids)


def handle_reply(text: str) -> bool:
    """A reply to the morning list ("2", "选 3", "换一批"); False when the text is something else."""
    from app.services import auto_video

    record = proposal()
    if record is None:
        return False
    text = text.strip()
    if text in CHANGE_WORDS:
        if record["status"] != "pending":
            auto_video._notify("今天的视频已经在做了。想再加一期就回复列表里的数字。", title="选题", tags=["bulb"])
            return True
        seen = {i["link"] for i in record["items"]} | set(record.get("shown", []))
        new = propose(exclude=seen, notify=True)
        if new:
            new["shown"] = sorted(seen)
            _save_proposal(new)
        return True
    match = PICK.match(text)
    if not match:
        return False
    n = int(match.group(1))
    if not 1 <= n <= len(record["items"]):
        auto_video._notify(f"列表里只有 1 到 {len(record['items'])}。", title="没有这个编号", tags=["grey_question"])
        return True
    first = record["status"] == "pending"
    item = record["items"][n - 1]
    if _picked(record, n):  # the same number twice: one video, not two
        auto_video._notify(f"{item['question']}\n这个今天已经在做或者做过了，不再重复做。", title=f"第 {n} 个已经在做了",
                           tags=["grey_question"])
        return True
    # no daily or queue cap on the operator's own pick
    if pick(n) is None:
        return True
    note = "开做，大约 10 分钟后推送（英文版随后）。" if first else "今天的那期已经做了，这个当作加做一期。"
    auto_video._notify(f"{item['question']}\n{item['journal']} · {item['date'][:7]}\n\n{note}",
                       title=f"收到，做第 {n} 个", tags=["inbox_tray"])
    return True


# ---------------------------------------------------------- background music pick
# Background music candidates: twelve Kevin MacLeod tracks (CC BY 4.0) are sent as a preview;
# a reply "音乐 3" makes track 3 the journal videos' music, "音乐 不要" turns it off. The choice is kept in
# storage/journal/bgm_choice.json and wins over config.toml's journal_bgm.
MUSIC = re.compile(r"^\s*(?:音乐|背景音乐|bgm|BGM)\s*[:：]?\s*(\d{1,2}|不要|关掉|没有)\s*$")


def bgm_choice() -> dict | None:
    try:
        return json.loads((Path(utils.storage_dir("journal")) / "bgm_choice.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# journal_bgm_volume is set for a track whose first 70 s measure -18.9 LUFS (Investigations: 0.23 put it about 19 dB
# under the voice, as in the reference video; raised 2 dB on 2026-11-01). Other picks are scaled to the same level.
REFERENCE_LUFS = -18.9


def matched_volume(track: Path, volume: float) -> float | None:
    """``volume`` for ``track`` so its first 70 s (a video's length) are as loud as the reference's."""
    try:
        out = subprocess.run(["ffmpeg", "-nostdin", "-t", "70", "-i", str(track), "-af", "ebur128", "-f", "null", "-"],
                             capture_output=True, text=True, timeout=120).stderr
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.findall(r"I:\s*(-?\d+(?:\.\d+)?) LUFS", out)
    return round(volume * 10 ** ((REFERENCE_LUFS - float(found[-1])) / 20), 3) if found else None


def handle_music_reply(text: str) -> bool:
    from app.services import auto_video

    match = MUSIC.match(text or "")
    if not match:
        return False
    folder = Path(utils.storage_dir("journal/bgm_candidates", create=True))
    target = Path(utils.storage_dir("journal")) / "bgm_choice.json"
    if not match.group(1).isdigit():
        target.write_text(json.dumps({"path": "none"}), encoding="utf-8")
        auto_video._notify("以后的期刊视频不放背景音乐。", title="背景音乐：不要", tags=["musical_note"])
        return True
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    pick = next((i for i in info if i["n"] == int(match.group(1))), None)
    if pick is None:
        auto_video._notify(f"候选只有 1 到 {len(info)}。", title="没有这首", tags=["grey_question"])
        return True
    title = pick["title"]
    track = folder / f"{title.replace(' ', '_')}.mp3"
    volume = matched_volume(track, float(config.auto_video.get("journal_bgm_volume", 0.23)))
    target.write_text(json.dumps({
        "path": str(track),
        **({"volume": volume} if volume else {}),
        "credit": f"背景音乐：{title} — Kevin MacLeod (incompetech.com)，CC BY 4.0",
        "credit_en": f"Music: {title} by Kevin MacLeod (incompetech.com), licensed under CC BY 4.0",
    }, ensure_ascii=False), encoding="utf-8")
    auto_video._notify(f"以后的期刊视频（中英文）都用第 {pick['n']} 首：{title}（{pick['mood']}），简介里自动带出处。",
                       title=f"背景音乐：第 {pick['n']} 首", tags=["musical_note"])
    return True


def enqueue_extras(day: date) -> list[Path]:
    """More videos for the day, the next topics of the morning list, so that the posting queue can feed
    ``journal_per_day`` posts a day. While older
    videos are still waiting they cover the day's posts; each one that is missing is made new: with nothing
    waiting that is per_day - 1 on top of the day's own video."""
    from app.services import auto_video, douyin

    cfg = settings()
    per_day = int(cfg.get("journal_per_day", 3))
    record = proposal(day)
    if per_day < 2 or not cfg.get("douyin_auto_post", False) or not record or record.get("status") == "pending":
        return []
    wanted = per_day - 1 - len(douyin.queued()) - len(record.get("extra") or [])  # extras the user asked for count too
    made = []
    for _ in range(max(0, wanted)):
        record = proposal(day)
        taken = {record.get("chosen"), *(record.get("extra") or [])}
        n = next((i for i in range(1, len(record["items"]) + 1) if i not in taken), None)
        if n is None:
            break
        path = pick(n, day, by="auto")
        if not path:
            break
        made.append(path)
        item = record["items"][n - 1]
        auto_video._notify(f"{item['question']}\n{item['journal']} · {item['date'][:7]}", title=f"今天加做一期：第 {n} 个", tags=["inbox_tray"])
    return made


def enqueue_daily(today: date | None = None) -> Path | None:
    """Queue today's journal video (once a day; the listener's worker makes it), and more when the posting
    queue would otherwise run short (enqueue_extras)."""
    day = today or date.today()
    first = _enqueue_first(day)
    try:
        enqueue_extras(day)
    except Exception as exc:  # noqa: BLE001 (the day's first video must not depend on the others)
        logger.exception(f"extra videos of the day not queued: {exc}")
    return first


def _enqueue_first(day: date) -> Path | None:
    from app.services import auto_video

    order_id = f"journal-{day.isoformat()}"
    for folder in ("queue", "done", "failed", "cancelled"):
        if any(auto_video.work_dir(folder).glob(f"*{order_id}.json")):
            logger.info(f"today's journal video is already queued or made: {order_id}")
            return None
    record = proposal(day)
    if record and record["status"] == "pending" and record["items"]:  # no reply by the deadline: the first one
        path = pick(1, day, by="auto")
        item = record["items"][0]
        auto_video._notify(f"{item['question']}\n{item['journal']} · {item['date'][:7]}", title="没收到选择，做第 1 个",
                           tags=["inbox_tray"])
        return path
    order = auto_video.Order(topic=f"期刊 {theme_of(day)}", duration=int(settings().get("journal_duration", 60)),
                             order_id=order_id, kind="journal")
    return auto_video.enqueue(order)


def main() -> None:
    parser = argparse.ArgumentParser(description="Journal videos: queue today's (run daily by a timer).")
    parser.add_argument("--daily", action="store_true", help="queue today's journal video if not done yet")
    parser.add_argument("--propose", action="store_true", help="send this morning's list of topics to pick from")
    args = parser.parse_args()
    if args.propose:
        try:
            record = proposal() or propose()
        except Exception as exc:  # every LLM down, the feeds unreachable: the user would wait for a list that never comes
            from app.services import auto_video

            logger.exception(f"morning topic list failed: {exc}")
            auto_video._notify(f"今天的选题列表没做出来（{str(exc)[:200]}）。{NO_LIST_NOTE}", title="今天没有选题", tags=["warning"])
            raise
        print(f"{len(record['items'])} topics sent" if record else "no topics")
    if args.daily:
        print(enqueue_daily() or "already queued today")


# -------------------------------------------------------------------- prompts


def _choose_prompt(listing: list[dict], hint: str, count: int = 3, *, spread: bool = False) -> str:
    want = f"用户这次想看的方向：{THEME_HINTS.get(hint, hint)}（优先选相关的）。" if hint else ""
    if spread:  # the morning list: ten topics over different themes, most appealing first
        # relationship videos got the most likes in the first week's numbers, so they take a larger share
        want = ("这 {n} 篇里，情感与人际关系类（恋爱、婚姻、家庭、亲子、朋友、同事相处、孤独、信任）要占一半左右，至少 4 篇，"
                "而且前 3 名里至少有 2 篇是这一类；其余分给健康、心理、生活习惯、饮食、睡眠、运动、衰老等，这些主题每个最多 2 篇。"
                "排序看吸引人程度：普通人刷到最想点开看的排前面。"
                "每篇标出主题（theme，用上面的主题名之一）。").format(n=count)
    return f"""
你在给一个中文短视频账号挑选题。下面是最近的科研新闻稿（英文）。请挑出最适合做成一分钟视频的 {count} 篇，按好坏排序。{want}
好选题的标准（按重要性排序）：
1. 通俗：普通人一看标题就懂，讲的是每天都会遇到的事——睡觉、吃饭喝水、喝咖啡喝酒、走路运动、刷手机、
   上班、朋友、夫妻、父母孩子、孤独、情绪、衰老等。标题里需要先解释才能懂的专业名词、缩写、药名、
   营养素名、基因名、病名（例如 DHA、APOE、某某受体、某某综合征）的，一律不选；
2. 引人入胜：一说出来就让人想知道答案——结论出人意料、和大多数人以为的相反，或者戳中很多人自己的习惯和困扰
   （例如“周末补觉反而更累”“吵架后先道歉的人更吃亏吗”这类）；听完能转述给朋友的“冷知识”最好；
3. 研究对象是人（不是细胞、小鼠），最好是大样本或长期追踪；
4. 不要疾病机制、药物研发、基因技术、手术治疗；不要政治、宗教话题；
   不要以性行为为主题的（性生活、亲热、色情等），视频号审核过不了；疑问句里也不用性行为相关的字眼（“出轨”“吃醋”可以用）。
宁可选一篇普通但人人都懂的，也不要选一篇专业但难懂的；结论平淡（“压力影响记忆”“运动有益健康”这类大家早就知道的）的不选。
每篇都先写出视频开头会用的那句疑问句：普通人听一遍就懂、马上想知道答案，问的正是这项研究回答的问题。
写不出这样一句话的，说明不够吸引人，不要选。

{json.dumps(listing, ensure_ascii=False, indent=1)}

仅返回 JSON 数组，不要 Markdown：[{{"index": 0, "question": "开头疑问句", "why": "一句话：为什么吸引人", "theme": "主题"}}]
""".strip()


def _brief_prompt(paper: dict) -> str:
    return f"""
你在为中文短视频整理一项研究的素材。只能使用下面的新闻稿和论文摘要，不得补充任何外部信息。

期刊：{paper['journal']}　发表日期：{paper['date']}
论文标题：{paper['title']}
第一作者单位：{paper['institution']}（{paper['country']}）
新闻稿标题：{paper['release_title']}
新闻稿：{paper['release'][:6000]}
论文摘要：{paper['abstract'][:4000]}

请返回：
- title_zh：论文结论的中文短标题（不超过 16 个字），用大白话，不用专业名词和缩写；
  研究对象有中国人熟悉的俗名（例如 Jian shou qing 就是“见手青”）就直接用俗名，不要用学名或“某种蘑菇”这类说法
- journal_zh：期刊的通行中文名（例如 JAMA 是《美国医学会杂志》）；没有通行中文名就写空字符串
- finding：一句话说清研究发现，突出和常识不一样的地方
- study：研究设计（研究了哪国、什么人、多少人、多长时间；原文没有的就不写）
- limitations：原文提到的局限；原文没提时，如果是观察性研究就写“只发现了关联，不能证明因果”
- known_facts：5 到 8 条中文事实，每条一句。数字必须和原文完全一致（例如原文 70% 就写 70%，原文 1 in 25 就写“每 25 人中有 1 人”），
  不要换算、不要估算；原文的“may”“linked to”要译成“可能”“与……有关”，不要说成定论。
  研究对象如果是大家平时吃的、用的东西，原文写了平时怎么吃（用）、在什么情况下才出问题（例如没炒熟），必须单列一条，
  免得观众以为它本身就有害。

仅返回 JSON 对象，不要 Markdown：
{{"title_zh": "...", "journal_zh": "...", "finding": "...", "study": "...", "limitations": "...", "known_facts": ["..."]}}
""".strip()


if __name__ == "__main__":
    main()
