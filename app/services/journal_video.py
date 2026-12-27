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
import shutil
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
    # 情感与人际关系 (2026-10-30): how people treat each other, and family life
    "https://www.sciencedaily.com/rss/mind_brain/social_psychology.xml",
    "https://www.sciencedaily.com/rss/mind_brain/parenting.xml",
    # pets, a little (2026-11-16)
    "https://www.sciencedaily.com/rss/plants_animals/dogs.xml",
    "https://www.sciencedaily.com/rss/plants_animals/cats.xml",
]
# 情感与人际关系 straight from the journals (2026-10-30): ScienceDaily's relationship feeds carry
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
# Pets from the journals (2026-11-18): ScienceDaily's dog and cat feeds carry a pet study every
# month or two, mixed with mosquitoes and dinosaurs, so no pet topic ever reached the morning list. These journals
# study dogs, cats and their owners; the MDPI "Animals" journal is left out (mostly veterinary disease).
PET_JOURNALS = {
    "Anthrozoös": "S179102905", "Applied Animal Behaviour Science": "S179500637", "Animal Cognition": "S173545869",
    "Animal Behavior and Cognition": "S2764552168", "Journal of Veterinary Behavior": "S2898579797",
    "People and Animals": "S4393918838", "Human-Animal Interactions": "S4387284991",
}
DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>&]+")
# Sex topics do not pass WeChat Channels review (2026-10-30):
# such candidates are dropped before the picker sees them.
# Titles only: a summary that mentions sex in passing (e.g. a jealousy study) is fine; "出轨" is fine too.
UNREVIEWABLE = re.compile(r"\bsex(?:ual(?:ity|ly)?|ting)?\b|intercourse|\bporn|erotic|orgasm|hook-?up|"
                          r"masturbat|\bcondom|\bkink|\bfetish|libido", re.I)
ORDER = re.compile(r"^\s*(期刊|论文)(视频)?\s*[:：]?\s*(.*)$", re.S)
PAGE = (1080, 1920)  # the typeset abstract page fills the 9:16 frame edge to edge
PAGE_TOP = 260  # the video lays the journal badge over the top of the page
PAGE_MARGIN = 64  # narrow side margins: the page should fill the frame (2026-10-27)
# The daily video's theme, in an 8-day cycle so the days mix health, people and daily life.
# 情感与人际关系 comes twice a cycle (2026-10-30).
THEMES = ["情感与人际关系", "健康", "情感与人际关系", "心理", "情感与人际关系", "生活习惯", "情感与人际关系", "饮食"]
# What a theme means to the topic picker (the order carries only the theme's name)
THEME_HINTS = {
    "恋爱": "恋爱：暧昧、约会、吸引力、一见钟情、吃醋、吵架和好、分手、前任、复合、异地恋、恋爱里的付出和安全感"
            "；只讲研究发现，不碰性和亲热，不贬低任何一方。",
    "男女差异": "研究发现男人和女人在恋爱、婚姻、情绪、吵架、花钱、社交、育儿分工上哪里不一样；"
              "只讲研究发现的差异，不贬低任何一方。",
    "社会": "社会话题：贫富和收入差距、阶层流动、教育竞争和内卷、婚恋市场、生育、加班和工作压力、城乡、"
            "房价和住房、代际观念、网络暴力——人人有感受、评论区愿意讨论的社会现象；不碰政治、政策评价、地域、民族、宗教。",
    "宠物": "宠物：只选和“人和人的关系”有关的——养宠物对人的感情、社交、恋爱、家庭、孤独有什么影响（例如“离不开宠物的人会疏远朋友吗”"
            "“情侣一起养狗会更稳吗”）；纯动物行为（踩奶、摇尾巴、听不听得懂人话、叫声）不选（纯宠物行为少做，"
            "宠物题目往人和人的关系上靠；数据：纯狗狗行为两期只有 97、158 播放）；不要兽医疾病、养殖、野生动物；"
            "绝对不要宠物死亡、去世、安乐死、丧宠、宠物生病离世这类",
    "原生家庭": "原生家庭与童年创伤：东亚式养育（打骂、羞辱、拿孩子和“别人家的孩子”比、学业高压、情感忽视、控制、孝道压力、"
               "不会表达爱）、童年经历怎么影响长大后的恋爱、情绪、自我评价、讨好别人、和父母的关系（东亚创伤"
               "在中国很普遍；数据：《童年受过创伤的人，共情反而更强》2340 播放，收藏率最高）；结论要能让人对照自己；"
               "不碰性侵、自残、自杀，不渲染虐待细节，不把一切都怪父母。",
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
    found = [c for c in found if not UNREVIEWABLE.search(c["title"]) and not pet_death(c)]
    found = sorted(found, key=lambda c: c["published"], reverse=True)
    try:  # classics after the new ones; choose_noted keeps room for them in the list the picker sees
        known = {c["link"] for c in found}
        found += [c for c in evergreen_candidates(cfg) if c["link"] not in known]
    except Exception as exc:  # noqa: BLE001 (the new studies still make a list)
        logger.warning(f"no evergreen candidates: {type(exc).__name__}: {exc}")
    return found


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
    found = [{"link": w["doi"], "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
              "published": w.get("publication_date") or ""}
             for w in r.json().get("results") or [] if w.get("doi") and w.get("title")]
    try:  # pet studies: dogs, cats and their owners, from PET_JOURNALS (60 days: they publish less)
        since_pets = (date.today() - timedelta(days=60)).isoformat()
        for attempt in range(3):  # straight after the query above OpenAlex can answer 429: wait and ask again
            import time as _time

            _time.sleep(3 + attempt * 10)
            r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                "filter": f"primary_location.source.id:{'|'.join(PET_JOURNALS.values())},from_publication_date:{since_pets},"
                          "has_abstract:true,type:article,title_and_abstract.search:dog OR dogs OR cat OR cats OR pet OR pets",
                "sort": "publication_date:desc", "per_page": 30,
                "select": "doi,title,publication_date,abstract_inverted_index"})
            if r.status_code != 429:
                break
        r.raise_for_status()
        found += [{"link": w["doi"], "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                   "published": w.get("publication_date") or "", "pet": True}
                  for w in r.json().get("results") or [] if w.get("doi") and w.get("title")]
    except requests.RequestException as exc:
        logger.warning(f"pet journal candidates failed: {exc}")
    try:  # men vs women: gender differences in psychology and relationships (2026-11-24)
        import time as _time

        since_gender = (date.today() - timedelta(days=60)).isoformat()
        for attempt in range(3):
            _time.sleep(3 + attempt * 10)
            r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                "filter": f"from_publication_date:{since_gender},has_abstract:true,type:article,"
                          "primary_topic.field.id:fields/32,"  # psychology
                          'title_and_abstract.search:"gender differences" OR "sex differences" OR "men and women" OR "women and men"',
                "sort": "publication_date:desc", "per_page": 40,
                "select": "doi,title,publication_date,abstract_inverted_index"})
            if r.status_code != 429:
                break
        r.raise_for_status()
        found += [{"link": w["doi"], "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                   "published": w.get("publication_date") or "", "gender": True}
                  for w in r.json().get("results") or [] if w.get("doi") and w.get("title")]
    except requests.RequestException as exc:
        logger.warning(f"gender candidates failed: {exc}")
    try:  # romance: dating, attraction, jealousy, breakups (2026-11-25)
        import time as _time

        since_love = (date.today() - timedelta(days=60)).isoformat()
        for attempt in range(3):
            _time.sleep(3 + attempt * 10)
            r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                "filter": f"from_publication_date:{since_love},has_abstract:true,type:article,primary_topic.field.id:fields/32,"
                          'title_and_abstract.search:"romantic relationship" OR "romantic partner" OR dating OR breakup OR '
                          '"romantic attraction" OR jealousy OR "ex-partner" OR "relationship satisfaction"',
                "sort": "publication_date:desc", "per_page": 40,
                "select": "doi,title,publication_date,abstract_inverted_index"})
            if r.status_code != 429:
                break
        r.raise_for_status()
        known = {c["link"] for c in found}
        found += [{"link": w["doi"], "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                   "published": w.get("publication_date") or "", "romance": True}
                  for w in r.json().get("results") or [] if w.get("doi") and w.get("title") and w["doi"] not in known]
    except requests.RequestException as exc:
        logger.warning(f"romance candidates failed: {exc}")
    try:  # childhood trauma, East Asian parenting, 原生家庭 (2026-12-01):
        # new studies from any psychology journal, and well-cited ones from the open-access journals (free PDF, figures)
        import time as _time

        known = {c["link"] for c in found}
        search = ('"childhood trauma" OR "adverse childhood experiences" OR "childhood maltreatment" OR "emotional neglect" OR '
                  '"parental control" OR "harsh parenting" OR "parenting style" OR "tiger parenting" OR "filial piety" OR '
                  '"parental pressure" OR "academic pressure" OR "corporal punishment" OR "family of origin" OR '
                  '"childhood adversity" OR "attachment style" OR "parental warmth"')
        journals = {**RELATIONSHIP_JOURNALS, **OA_JOURNALS, **TRAUMA_JOURNALS}
        for flt, sort in ((f"from_publication_date:{(date.today() - timedelta(days=365)).isoformat()},"
                           f"primary_location.source.id:{'|'.join(journals.values())}", "publication_date:desc"),
                          (f"from_publication_date:2012-01-01,cited_by_count:>30,is_oa:true,primary_topic.field.id:fields/32|fields/33,"
                           f"primary_location.source.id:{'|'.join(OA_JOURNALS.values())}", "cited_by_count:desc")):
            for attempt in range(3):
                _time.sleep(6 + attempt * 15)
                r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                    "filter": f"{flt},has_abstract:true,type:article,title_and_abstract.search:{search}",
                    "sort": sort, "per_page": 40, "select": "doi,title,publication_date,abstract_inverted_index,cited_by_count"})
                if r.status_code != 429:
                    break
            r.raise_for_status()
            for w in r.json().get("results") or []:
                c = {"link": w.get("doi") or "", "title": w.get("title") or "",
                     "summary": _abstract(w.get("abstract_inverted_index"))[:600], "published": w.get("publication_date") or "",
                     **({"oa": True} if "is_oa" in flt else {})}
                if c["link"] and c["title"] and c["link"] not in known and is_trauma(c) and not TIME_BOUND.search(c["title"]):
                    known.add(c["link"])
                    found.append({**c, "trauma": True})
    except requests.RequestException as exc:
        logger.warning(f"trauma candidates failed: {exc}")
    try:  # social topics (2026-12-04): sociology and economics papers on inequality, mobility,
        # education competition, fertility, marriage markets, work hours, cities and villages, housing, generations
        import time as _time

        known = {c["link"] for c in found}
        search = ('"income inequality" OR "social mobility" OR "intergenerational mobility" OR "educational competition" OR '
                  '"fertility intentions" OR "marriage market" OR "working hours" OR overwork OR "rural-urban" OR "housing prices" OR '
                  '"generational differences" OR cyberbullying OR "online harassment" OR "wealth inequality" OR "status anxiety"')
        for flt, sort in ((f"from_publication_date:{(date.today() - timedelta(days=365)).isoformat()},primary_topic.field.id:fields/33|fields/20,"
                           f"primary_location.source.id:{'|'.join({**OA_JOURNALS, **EVERGREEN_JOURNALS}.values())}", "publication_date:desc"),
                          ("from_publication_date:2012-01-01,cited_by_count:>40,is_oa:true,primary_topic.field.id:fields/33|fields/20,"
                           f"primary_location.source.id:{'|'.join(OA_JOURNALS.values())}", "cited_by_count:desc")):
            for attempt in range(3):
                _time.sleep(6 + attempt * 15)
                r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                    "filter": f"{flt},has_abstract:true,type:article,title_and_abstract.search:{search}",
                    "sort": sort, "per_page": 40, "select": "doi,title,publication_date,abstract_inverted_index,cited_by_count"})
                if r.status_code != 429:
                    break
            r.raise_for_status()
            for w in r.json().get("results") or []:
                c = {"link": w.get("doi") or "", "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                     "published": w.get("publication_date") or "", **({"oa": True} if "is_oa" in flt else {})}
                if c["link"] and c["title"] and c["link"] not in known and not TIME_BOUND.search(c["title"]) and not UNREVIEWABLE.search(c["title"]):
                    known.add(c["link"])
                    found.append({**c, "social": True})
    except requests.RequestException as exc:
        logger.warning(f"social candidates failed: {exc}")
    try:  # blunt, counter-intuitive findings on life and death from big journals (STRIKING_JOURNALS, 2026-12-05)
        import time as _time

        known = {c["link"] for c in found}
        names = {v: k for k, v in STRIKING_JOURNALS.items()}
        for attempt in range(3):
            _time.sleep(6 + attempt * 15)
            r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                "filter": f"from_publication_date:{(date.today() - timedelta(days=365)).isoformat()},has_abstract:true,type:article,"
                          f"primary_location.source.id:{'|'.join(STRIKING_JOURNALS.values())},title_and_abstract.search:{STRIKING_SEARCH}",
                "sort": "publication_date:desc", "per_page": 150,
                "select": "doi,title,publication_date,abstract_inverted_index,cited_by_count,primary_location"})
            if r.status_code != 429:
                break
        r.raise_for_status()
        for w in r.json().get("results") or []:
            source = str(((w.get("primary_location") or {}).get("source") or {}).get("id") or "").rsplit("/", 1)[-1]
            c = {"link": w.get("doi") or "", "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                 "published": w.get("publication_date") or "", "journal": names.get(source, "")}
            if (c["link"] and c["title"] and c["link"] not in known and not TIME_BOUND.search(c["title"])
                    and not UNREVIEWABLE.search(c["title"]) and not STRIKING_NOT.search(c["title"])):
                known.add(c["link"])
                found.append({**c, "striking": True})
    except requests.RequestException as exc:
        logger.warning(f"striking candidates failed: {exc}")
    try:  # two groups set against each other (2026-12-05): men and women, rich and
        # poor, married and single, parents and the childless, generations, city and village, only children and siblings
        import time as _time

        known = {c["link"] for c in found}
        for flt, sort in ((f"from_publication_date:{(date.today() - timedelta(days=365)).isoformat()},primary_topic.field.id:{EVERGREEN_FIELDS},"
                           f"primary_location.source.id:{'|'.join({**OA_JOURNALS, **EVERGREEN_JOURNALS, **STRIKING_JOURNALS}.values())}",
                           "publication_date:desc"),
                          (f"from_publication_date:2012-01-01,cited_by_count:>80,is_oa:true,primary_topic.field.id:{EVERGREEN_FIELDS},"
                           f"primary_location.source.id:{'|'.join({**OA_JOURNALS, **EVERGREEN_JOURNALS}.values())}", "cited_by_count:desc")):
            for attempt in range(3):
                _time.sleep(6 + attempt * 15)
                r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                    "filter": f"{flt},has_abstract:true,type:article,title.search:{VERSUS_SEARCH}",
                    "sort": sort, "per_page": 60, "select": "doi,title,publication_date,abstract_inverted_index,cited_by_count"})
                if r.status_code != 429:
                    break
            r.raise_for_status()
            for w in r.json().get("results") or []:
                c = {"link": w.get("doi") or "", "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                     "published": w.get("publication_date") or "", **({"oa": True} if "is_oa" in flt else {})}
                if (c["link"] and c["title"] and c["link"] not in known and not TIME_BOUND.search(c["title"])
                        and not UNREVIEWABLE.search(c["title"]) and not STRIKING_NOT.search(c["title"])):
                    known.add(c["link"])
                    found.append({**c, "versus": True})
    except requests.RequestException as exc:
        logger.warning(f"versus candidates failed: {exc}")
    try:  # open-access journals whose PDFs download with real figures (2026-11-30: a day's list had 1 paper of 10
        # the academic style could be made from, and nothing went out that day): recent ones and well-cited ones since 2015
        import time as _time

        known = {c["link"] for c in found}
        for flt, sort, n in ((f"from_publication_date:{(date.today() - timedelta(days=90)).isoformat()}", "publication_date:desc", 50),
                             ("from_publication_date:2015-01-01,cited_by_count:>60", "cited_by_count:desc", 50)):
            for attempt in range(3):
                _time.sleep(3 + attempt * 10)
                r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params={
                    "filter": f"{flt},has_abstract:true,type:article,is_oa:true,primary_topic.field.id:fields/32|fields/33,"
                              f"primary_location.source.id:{'|'.join(OA_JOURNALS.values())},title_and_abstract.search:{EVERGREEN_SEARCH}",
                    "sort": sort, "per_page": n, "select": "doi,title,publication_date,abstract_inverted_index,cited_by_count"})
                if r.status_code != 429:
                    break
            r.raise_for_status()
            for w in r.json().get("results") or []:
                if w.get("doi") and w.get("title") and w["doi"] not in known and not TIME_BOUND.search(w["title"]):
                    known.add(w["doi"])
                    found.append({"link": w["doi"], "title": w["title"], "summary": _abstract(w.get("abstract_inverted_index"))[:600],
                                  "published": w.get("publication_date") or "", "oa": True,
                                  **({"evergreen": True, "cited_by": w.get("cited_by_count")} if "cited_by" in flt else {})})
    except requests.RequestException as exc:
        logger.warning(f"open-access candidates failed: {exc}")
    return found


# where childhood trauma and parenting studies appear (a search of all psychology brought predatory journals, 2026-12-01)
TRAUMA_JOURNALS = {"Child Development": "S109723506", "Child Abuse & Neglect": "S53055215", "Journal of Family Psychology": "S50147421",
                   "Development and Psychopathology": "S6115874", "Developmental Psychology": "S126635229",
                   "Journal of Child Psychology and Psychiatry": "S177929781", "BMC Psychology": "S2764871139",
                   "Frontiers in Psychology": "S9692511", "Psychological Medicine": "S71144982",
                   "Journal of Affective Disorders": "S113871862"}


# big journals where blunt findings about life and death appear (2026-12-05, after another account's grid — "NH：学历越低，
# 死的越早", "NEJM：肥胖会传染", "BMJ：多开车不容易得老年痴呆"): everyday traits and
# circumstances against hard outcomes (death, lifespan, dementia, ageing, disease)
STRIKING_JOURNALS = {"Nature Health": "S5407053741", "Nature Human Behaviour": "S2764866340", "Nature Medicine": "S203256638",
                     "Nature Aging": "S4210214063", "Nature Communications": "S64187185", "PNAS": "S125754415",
                     "Science Advances": "S2737427234", "Science": "S3880285", "BMJ": "S4393917726", "JAMA Network Open": "S4210217848",
                     "JAMA": "S172573765", "New England Journal of Medicine": "S62468778", "The Lancet": "S49861241",
                     "The Lancet Public Health": "S2764808104", "PLoS Medicine": "S197939330", "Nature Mental Health": "S4387286578"}
# lab and clinic work the picker would only skip (mice, cells, drugs, trials, costs): 60 results were half of it
STRIKING_NOT = re.compile(r"\bmice\b|\bmouse\b|\brats?\b|\bcells?\b|protein|\bgenes?\b|genetic|antibod|vaccin|therap|trial|cost-effective|toolkit|treatment|patients|surgery|surgical|biomarker|\breview\b|implement|screening|diagnos|neonat|pregnan|gestation|perovskite|dna|tuberculosis|hiv\b|cancer|carcinoma|opioid|statin|sepsis", re.I)
VERSUS_SEARCH = ('"gender differences" OR "sex differences" OR "men and women" OR "women and men" OR "gender gap" OR "socioeconomic status" OR "rich and poor" OR "social class" OR "married and unmarried" OR "single people" OR childless OR "only children" OR "only child" OR generational OR "older and younger" OR "rural and urban" OR "urban-rural" OR "first-born" OR "birth order" OR introverts OR extraverts OR "attractive people" OR "physical attractiveness"')
STRIKING_SEARCH = ('(mortality OR "premature death" OR "life expectancy" OR lifespan OR longevity OR dementia OR "biological aging" OR '
                   '"cardiovascular disease" OR "risk of death") AND (education OR income OR wealth OR marriage OR divorce OR loneliness OR '
                   'friends OR personality OR optimism OR religion OR height OR "body weight" OR occupation OR job OR retirement OR '
                   'driving OR commute OR sleep OR "social media" OR smartphone OR "screen time" OR weather OR heat OR noise OR '
                   '"green space" OR coffee OR tea OR alcohol OR walking OR steps OR sitting OR birth OR siblings OR "only child" OR '
                   'grandparents OR pets OR music OR reading OR volunteering OR politics OR "political" OR neighborhood OR city)')


# open-access journals with figures in their PDFs (the academic style shows them)
OA_JOURNALS = {"Scientific Reports": "S196734849", "PLoS ONE": "S202381698", "Nature Communications": "S64187185",
               "Nature Human Behaviour": "S2764866340", "Communications Psychology": "S4387291379",
               "Royal Society Open Science": "S2737558550", "Evolutionary Psychology": "S69210698", "Collabra Psychology": "S4210175756",
               "Personality Science": "S4210224341", "Humanities and Social Sciences Communications": "S4210206302"}


# Classic studies (2026-11-28, after the reference account's 自行车/女孩 video: a topic need not be recent,
# some older studies keep their worth, so there is a judge for that). Well-cited papers
# from years ago about everyday life, a different random sample each day, judged one by one for lasting worth
# (judge_evergreen); the ones that pass join the morning list next to the new studies, age not counted against them.
EVERGREEN_FIELDS = "fields/32|fields/33|fields/20"  # psychology, social sciences, economics
# journals where punchy findings about everyday life appear (a random sample of all social science brought dividend
# studies and remote-teaching reports; 1 of 39 passed): the general ones only with the fields above
EVERGREEN_JOURNALS = {**RELATIONSHIP_JOURNALS, "PNAS": "S125754415", "Science": "S3880285", "Nature Human Behaviour": "S2764866340",
                      "AEJ: Applied Economics": "S42893225", "Quarterly Journal of Economics": "S203860005",
                      "Journal of Experimental Social Psychology": "S12410666", "Nature Communications": "S64187185",
                      "Scientific Reports": "S196734849", "PLoS ONE": "S202381698"}
TIME_BOUND = re.compile(r"covid|coronavirus|pandemic|lockdown|sars-cov|\b20(?:08|09) (?:financial )?crisis", re.I)
EVERGREEN_SEARCH = ('"gender differences" OR "sex differences" OR "men and women" OR romantic OR dating OR attraction OR '
                    'marriage OR jealousy OR breakup OR friendship OR loneliness OR happiness OR kindness OR money OR '
                    'spending OR "social media" OR parenting OR siblings OR "first impressions" OR beauty OR attractiveness')

EVERGREEN_PROMPT = """你在给一个中文抖音科普账号（论文带读风格）挑“经典研究”：几年前甚至十几年前发表、但到现在讲出来依然让人想听、想转述、想争论的研究。
参考满分的例子：一项研究发现，给印度农村女孩发一辆自行车，女孩上中学的比例明显上升（视频开头“一辆自行车，就能改变女孩的命运”）。
请逐篇打分（1-5）：
- popular：普通中国网友关不关心这个话题（恋爱、男女差异、朋友、家庭、钱、外貌、幸福这类日常事最高；专业、小众、只关乎某国制度的低）；
  而且是不是“大问题”：结论能套到一大群人身上、关乎一辈子的大事（性格、幸福、成绩、健康、婚姻）的高，只关于一个小场景、
  小动作、量表、某个大脑指标或很窄人群的低；
- surprise：结论够不够具体、反常识、戳人（有明确的数字或对比最好；“X 与 Y 有关”这种平淡结论低）；
- lasting：放到今天、再过十年讲，还有没有价值（结论不依赖当年的特定技术、产品、事件）；
- debate：会不会让一部分人说“就是我”、另一部分人想反驳；
- clear：能不能用一句大白话讲清楚结论。
另外判断 stale（true/false）：结论是否已被推翻、大规模重复实验失败或争议很大（例如“权力姿势”“自我损耗”“微笑让人开心”这类），
或研究对象、时代背景已明显过时；拿不准就写 true。以及 sex（true/false）：是否以性行为为主题（视频号审核过不了）。
hook：用一句不超过 16 个字的中文大白话断言说出结论（像“一辆自行车，就能改变女孩的命运”）。

{listing}

只返回 JSON 数组：[{{"index": 0, "popular": 5, "surprise": 4, "lasting": 5, "debate": 3, "clear": 5, "stale": false, "sex": false, "hook": "……", "why": "一句话"}}]"""


def _evergreen_path() -> Path:
    return Path(utils.storage_dir("journal", create=True)) / "evergreen.json"


def evergreen_passes(v: dict) -> bool:
    """A classic worth a video: people care, the finding surprises and is said in a sentence, it still holds today."""
    try:
        scores = [int(v.get(k) or 0) for k in ("popular", "surprise", "lasting", "debate", "clear")]
    except (TypeError, ValueError):
        return False
    popular, surprise, lasting, _debate, clear = scores
    return (not v.get("stale") and not v.get("sex") and popular >= 4 and surprise >= 4 and lasting >= 4 and clear >= 4
            and sum(scores) >= 20)


def judge_evergreen(found: list[dict]) -> list[dict]:
    """The verdict on each classic (cached by DOI: one judgment per paper, ever); Claude judges, the configured LLM if not."""
    from app.services import script_review

    path = _evergreen_path()
    try:
        cache = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        cache = {}
    todo = [c for c in found if c["link"] not in cache]
    for start in range(0, len(todo), 20):
        batch = todo[start:start + 20]
        listing = json.dumps([{"index": i, "title": c["title"], "year": c["published"][:4], "cited_by": c.get("cited_by"),
                               "abstract": c["summary"][:600]} for i, c in enumerate(batch)], ensure_ascii=False, indent=1)
        prompt = EVERGREEN_PROMPT.format(listing=listing)
        answer = None
        text = script_review.claude_text(prompt, timeout=600, model="opus")
        try:
            answer = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()))
        except ValueError:
            answer = None
        if not isinstance(answer, list):
            try:
                answer = workflow._request_json(prompt, task_id="evergreen", stage="evergreen")
            except Exception as exc:  # noqa: BLE001 (no classics today; the new studies still make a list)
                logger.warning(f"evergreen judging failed: {exc}")
                continue
        for v in answer if isinstance(answer, list) else []:
            try:
                c = batch[int(v.get("index"))]
            except (AttributeError, TypeError, ValueError, IndexError):
                continue
            cache[c["link"]] = {k: v.get(k) for k in ("popular", "surprise", "lasting", "debate", "clear", "stale", "sex", "hook", "why")}
            cache[c["link"]].update(title=c["title"], summary=c["summary"], published=c["published"], cited_by=c.get("cited_by"))
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), "utf-8")
    return [{**c, "verdict": cache[c["link"]]} for c in found if c["link"] in cache]


def evergreen_candidates(cfg: dict, day: date | None = None) -> list[dict]:
    """Well-cited older papers about everyday life that passed judge_evergreen, best first."""
    if not cfg.get("journal_evergreen", True):
        return []
    day = day or date.today()
    until = (day - timedelta(days=365 * int(cfg.get("journal_evergreen_min_age_years", 2)))).isoformat()
    import time as _time

    params = {
            "filter": f"from_publication_date:1990-01-01,to_publication_date:{until},has_abstract:true,type:article,is_oa:true,"
                      f"cited_by_count:>{int(cfg.get('journal_evergreen_min_cited', 150))},"
                      f"primary_location.source.id:{'|'.join(EVERGREEN_JOURNALS.values())},"
                      f"primary_topic.field.id:{EVERGREEN_FIELDS},title_and_abstract.search:{EVERGREEN_SEARCH}",
            "sample": int(cfg.get("journal_evergreen_sample", 40)), "seed": day.toordinal(), "per_page": 50,
            "select": "doi,title,publication_date,abstract_inverted_index,cited_by_count"}
    done = used()
    results = None
    for attempt in range(4):  # straight after the other OpenAlex queries it answers 429: wait and ask again
        _time.sleep(3 + attempt * 15)
        try:
            r = requests.get("https://api.openalex.org/works", headers=UA, timeout=60, params=params)
            if r.status_code == 429:
                continue
            r.raise_for_status()
            results = r.json().get("results") or []
            break
        except requests.RequestException as exc:
            logger.warning(f"evergreen candidates failed: {exc}")
    if results is None:  # OpenAlex not answering: the classics judged before that passed and are still unused
        try:
            cache = json.loads(_evergreen_path().read_text("utf-8"))
        except (OSError, ValueError):
            return []
        kept = [(link, v) for link, v in cache.items() if evergreen_passes(v) and v.get("summary")
                and link not in done and link.removeprefix("https://doi.org/") not in done]
        logger.info(f"evergreen: OpenAlex not answering, {len(kept)} classics from earlier judgments")
        return [{"link": link, "title": v["title"], "summary": v["summary"], "published": v.get("published", ""),
                 "cited_by": v.get("cited_by"), "evergreen": True, "verdict": v} for link, v in kept[:20]]
    found = [{"link": w["doi"], "title": w.get("title") or "", "summary": _abstract(w.get("abstract_inverted_index"))[:900],
              "published": w.get("publication_date") or "", "cited_by": w.get("cited_by_count"), "evergreen": True}
             for w in results if w.get("doi") and w.get("title")]
    found = [c for c in found if c["link"] not in done and c["link"].removeprefix("https://doi.org/") not in done
             and not UNREVIEWABLE.search(c["title"]) and not pet_death(c) and not TIME_BOUND.search(c["title"])]
    judged = [c for c in judge_evergreen(found) if evergreen_passes(c["verdict"])]
    score = lambda c: sum(int(c["verdict"].get(k) or 0) for k in ("popular", "surprise", "lasting", "debate", "clear"))  # noqa: E731
    judged.sort(key=score, reverse=True)
    logger.info(f"evergreen: {len(judged)} of {len(found)} classics passed")
    return judged


# no pet deaths, ever (2026-11-26, after "宠物死后最难过的是哪种人" went out and was found distasteful)
PET_WORDS = re.compile(r"\bpets?\b|\bdogs?\b|\bcats?\b|\bpupp|\bkitten|\bcanine|\bfeline|companion animal|宠物|猫|狗", re.I)
DEATH_WORDS = re.compile(r"\bdeath|\bdies\b|\bdied\b|\bdying\b|\bdead\b|\bdeceased|\bgrie[fv]|\bbereave|\beuthan|\bmourn|"
                         r"\bend[- ]of[- ]life|\bloss of (?:a |their |the )?(?:pet|dog|cat|companion)|\bpet loss|去世|死|安乐死|离世|丧", re.I)


def pet_death(c: dict) -> bool:
    text = f"{c.get('title', '')} {c.get('summary', '')}"
    return bool((c.get("pet") or PET_WORDS.search(text)) and DEATH_WORDS.search(text))


GENDER_WORDS = re.compile(r"gender differ|sex differ|\bmen and women\b|\bwomen and men\b|\bmen than women\b|\bwomen than men\b|"
                          r"\bhusbands?\b.*\bwives\b|\bboys and girls\b|\bmale and female\b", re.I)


ROMANCE_WORDS = re.compile(r"romantic|dating|\bdate\b|breakup|break-up|\bex-partner|jealous|attraction|\bcouples?\b|"
                           r"\bpartners?\b|\blove\b|infidelity|relationship satisfaction", re.I)


TRAUMA_WORDS = re.compile(r"childhood (?:trauma|adversit|maltreatment|abuse|neglect|experience)|adverse childhood|"
                          r"emotional neglect|parental (?:psychological )?control|harsh parenting|parenting style|tiger parent|"
                          r"authoritarian parent|filial piety|parental (?:criticism|pressure|expectation|warmth|rejection)|"
                          r"corporal punishment|spanking|family of origin|early life (?:stress|adversit)|attachment style|"
                          r"emotion(?:al)? suppression|(?-i:\bACEs?\b)|insecure attachment|parentification|academic pressure|childhood emotional", re.I)
# too heavy for the account and for Douyin's review (2026-12-01: trauma topics, but people should want to watch)
TRAUMA_AVOID = re.compile(r"suicid|self-?harm|self-?injur|sexual|\brape\b|incest|homicid|murder|psychos|schizophren|"
                          r"\bPTSD\b.*\b(?:veteran|soldier|war|refugee)|refugee|\bwar\b|genocide|torture", re.I)


def is_trauma(c: dict) -> bool:
    text = f"{c.get('title', '')} {c.get('summary', '')}"
    return (bool(c.get("trauma")) or bool(TRAUMA_WORDS.search(text))) and not TRAUMA_AVOID.search(text)


def is_romance(c: dict) -> bool:
    return bool(c.get("romance")) or bool(ROMANCE_WORDS.search(f"{c.get('title', '')} {c.get('summary', '')}"))


def is_gender(c: dict) -> bool:
    return bool(c.get("gender")) or bool(GENDER_WORDS.search(f"{c.get('title', '')} {c.get('summary', '')}"))


def choose_noted(found: list[dict], hint: str, task_id: str, count: int = 3, *,
                 spread: bool = False) -> list[tuple[int, str, str, str, str]]:
    """(index, opening question, why, theme, headline) of the best candidates, best first (the LLM ranks; code
    keeps it valid). ``spread``: different themes, ranked by how much people will want to watch."""
    pets = [c for c in found if c.get("pet")][:15]  # older than the cut below, but there are few of them
    classics = [c for c in found if c.get("evergreen") and not c.get("pet")][:20]  # the same: at the end, kept in view
    trauma = [c for c in found if c.get("trauma") and not c.get("pet") and not c.get("evergreen")][:20]
    social = [c for c in found if c.get("social") and c not in trauma and not c.get("evergreen")][:20]
    striking = [c for c in found if c.get("striking") and c not in trauma + social and not c.get("evergreen")][:25]
    versus = [c for c in found if c.get("versus") and c not in trauma + social + striking and not c.get("evergreen")][:25]
    reserved = pets + classics + trauma + social + striking + versus
    flagged = ("pet", "evergreen", "trauma", "social", "striking", "versus")
    others = [c for c in found if c not in reserved]
    found[:] = [c for c in others if not any(c.get(k) for k in flagged)][:140 - len(reserved)] + \
        reserved + [c for c in others if any(c.get(k) for k in flagged)]
    listing = [{"index": i, "title": c["title"], "summary": c["summary"][:300], "date": c["published"],
                **({"journal": c["journal"]} if c.get("journal") else {}),
                **({"classic": f"{c['published'][:4]} 年的经典研究，被引 {c.get('cited_by')} 次；"
                               f"一句话：{(c.get('verdict') or {}).get('hook', '')}"} if c.get("evergreen") else {})}
               for i, c in enumerate(found[:140])]  # press releases, journal papers and classics
    answer = workflow._request_json(_choose_prompt(listing, hint, count, spread=spread), task_id=task_id, stage="article")
    picks: list[tuple[int, str, str, str, str]] = []
    for item in answer if isinstance(answer, list) else []:
        try:
            index = int(item.get("index"))
        except (AttributeError, TypeError, ValueError):
            continue
        if 0 <= index < len(listing) and index not in [p[0] for p in picks]:
            picks.append((index, str(item.get("question") or "").strip(), str(item.get("why") or "").strip(),
                          str(item.get("theme") or "").strip(), str(item.get("headline") or "").strip()))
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
    draw.rectangle((0, h - 100, w, h), fill="white")  # no "typeset from the official record" footer (2026-10-28)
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
    quarter of the frame empty below it (2026-10-27)."""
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


def thin_page(image: Path) -> bool:
    """A page picture with hardly any text on it: fewer than a fifth of its rows carry ink. Publishers' "online
    first" cover sheets look like this, and on screen the paper shots were white paper (final look, 2026-11-16)."""
    with Image.open(image) as opened:
        rows = opened.convert("L").resize((270, 480)).point(lambda v: 255 if v < 140 else 0)
    inked = sum(1 for y in range(rows.height) if sum(rows.crop((0, y, rows.width, y + 1)).getdata()) / 255 >= rows.width * .01)
    return inked / rows.height < .2


def first_page(paper: dict, out: Path) -> str:
    """Writes the page shown in the video; returns how it was made ("pdf" or "abstract")."""
    if paper.get("pdf_url") and pdf_first_page(paper["pdf_url"], out):
        if not thin_page(out):
            return "pdf"
        logger.info("the PDF's first page is almost empty (a cover sheet): using the typeset abstract page")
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
    # asked for one exact paper: known before the topic below is rewritten to the paper's Chinese title (the link was
    # gone by the time it was asked, and "手机玩得越多，睡得越差吗" was swapped for a food study, 2026-12-03)
    exact = order_is_link(order)
    topic_before = str(getattr(order, "topic", "") or "")
    angle = re.search(r"方向[：:]\s*(.+)$", topic_before)  # the topic's question, before the rewrite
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
    if str(cfg.get("journal_style") or "classic") == "academic" and not (root / "style.txt").is_file() \
            and not (root / "voiceover.json").is_file():
        # the paper's own figures and a firm claim (app/services/academic.py, 2026-11-28); no free PDF with
        # figures, or no script that passed: the classic style makes the video
        from app.services import academic

        if angle and not (root / "angle.txt").is_file():
            (root / "angle.txt").write_text(angle.group(1).strip(), "utf-8")
        headline = re.search(r"标题[：:]\s*(.+?)\s+方向[：:]", topic_before)
        if headline and not (root / "claims.txt").is_file():  # the list's title, read with the generated claims
            (root / "claims.txt").write_text(headline.group(1).strip() + "\n", "utf-8")
        try:
            made = academic.prepare(root, task_id, cfg)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"academic style failed: {exc}")
            made = False
        if not made and not exact:
            # the picked paper cannot be made in this style: another one that can (2026-11-30, after a day whose
            # extra videos fell back to the classic style and were held back, so nothing went out that day)
            made = _swap_for_academic(root, task_id, cfg, order)
            if made and notify:  # never silently (audit 2026-12-04)
                auto_video._notify(f"原定的论文做不成论文带读，换成了：{motion_video._read(root / 'journal.json').get('title_zh') or ''}"
                                   f"（{motion_video._read(root / 'journal.json').get('journal') or ''}）", title="期刊视频换了论文", tags=["warning"])
        if not made:
            (root / "style.txt").write_text("classic", "utf-8")
            # held back from posting by douyin.voice_problems (style) and mended by repair; the owner is told
            auto_video._notify(f"{order.topic}\n这篇做不成论文带读格式（开头断言、稿子或读稿检查没过），先不发，系统会换一篇补上。"
                               f"日志里有原因：academic opening/script。", title="期刊视频没做成新格式", tags=["warning"])
    if order_path is not None:
        order_path.write_text(json.dumps(asdict(order), ensure_ascii=False, indent=2), encoding="utf-8")
    task_id = motion_video.run_order(order, notify=notify, order_path=order_path)
    if cfg.get("douyin_auto_post", False):  # the Chinese video waits its turn for Douyin (2026-11-10)
        from app.services import douyin

        # posted by mpt-douyin-post.timer; a video whose checks still show a problem is held back, then mended or
        # replaced and queued after all (app/services/repair.py; 2026-11-30)
        if douyin.enqueue_checked(task_id, None) is False and getattr(order, "feedback", "") != "no-repair":
            from app.services import repair

            fixed = repair.fix_and_queue(task_id, cfg, auto_video._notify if notify else None)
            if fixed and fixed != task_id:
                task_id = fixed
    if cfg.get("english_version", True):  # an English version for TikTok (2026-10-28)
        from app.services import english_version

        try:
            english_task = english_version.make(task_id, cfg, notify=notify)
            if cfg.get("tiktok_auto_post", False):  # the English video waits its turn for TikTok (2026-11-11)
                from app.services import tiktok

                # posted by mpt-tiktok-post.timer; held back when the look at the finished picture found a problem
                tiktok.enqueue_checked(english_task, auto_video._notify if notify else None)
        except Exception as exc:  # the Chinese video is already out; only the English one is missing
            logger.exception(f"English version failed: {exc}")
            if notify:
                auto_video._notify(f"中文版做好了（已排队），英文版没做成。\n原因：{str(exc)[:300]}\n"
                                   f"重做：python -m app.services.english_version {task_id}",
                                   title="英文版失败", tags=["warning"])
    return task_id


def order_is_link(order) -> bool:
    """An order for one exact paper ("期刊 <link>" typed by the user): it is made as asked, never swapped."""
    topic = str(getattr(order, "topic", "") or "")
    return bool(re.search(r"https?://", topic)) and ("[指定]" in topic or not str(getattr(order, "order_id", "") or "").startswith("journal-"))


def list_questions(days: int = 3) -> dict[str, str]:
    """link -> the question a topic was picked for, from the last ``days`` days' lists."""
    out: dict[str, str] = {}
    for back in range(days):
        for item in (proposal(date.today() - timedelta(days=back)) or {}).get("items") or []:
            if item.get("link") and item.get("question"):
                out.setdefault(item["link"], item["question"])
                doi = str(item.get("doi") or "").removeprefix("https://doi.org/")
                if doi:  # viable_links gives doi.org links, the list often a press release's (audit 2026-12-04)
                    out.setdefault(doi, item["question"])
                    out.setdefault(f"https://doi.org/{doi}", item["question"])
    return out


def _swap_for_academic(root: Path, task_id: str, cfg: dict, order) -> bool:
    """Another paper for this video that the academic style can be made from: today's list first (not made yet), then
    the classics. The task's paper files are replaced; True when its academic script is ready."""
    from app.services import academic

    from app.services import repair

    pool = [{"link": link, "title": "", "summary": "", "published": ""} for link in repair.viable_links(cfg, want=3)]
    done = used()
    tried = 0
    for c in pool:
        if tried >= 4:
            break
        if c["link"] in done or c["link"].removeprefix("https://doi.org/") in done:
            continue
        try:
            paper = article(c)
            if not _viable(paper):
                continue
            tried += 1
            data, meta, dropped = brief(paper, task_id, int(cfg.get("journal_duration", 60)))
            meta["page"] = first_page(paper, root / "images" / "paper.png")
        except Exception as exc:  # noqa: BLE001
            logger.info(f"swap skips {c['link']}: {exc}")
            continue
        for name in ("figures", "review", "authors"):
            shutil.rmtree(root / name, ignore_errors=True)
        for old in (root / "images").glob("scene_*.png"):
            old.unlink()
        # the first paper's question does not fit this one: its own question from today's list, else none (2026-12-04)
        question = list_questions().get(c["link"], "")
        (root / "angle.txt").unlink(missing_ok=True)
        (root / "claims.txt").unlink(missing_ok=True)  # written by hand for the first paper
        if question:
            (root / "angle.txt").write_text(question, "utf-8")
        motion_video._write(root / "input.json", data.model_dump())
        motion_video._write(root / "journal.json", meta)
        motion_video._write(root / "fact_check.json", {
            "topic": data.topic, "source": meta["doi_url"],
            "facts": [{"fact": fact_check.plain(f), "status": "paper"} for f in data.known_facts]
            + [{"fact": f, "status": "figures_removed", "rewritten": ""} for f in dropped]})
        logger.info(f"academic: the picked paper could not be made in this style; trying {paper['doi']}")
        try:
            if academic.prepare(root, task_id, cfg):
                # marked used only once it is made: a candidate that failed was burnt for good (audit 2026-12-05)
                mark_used(paper["release_url"], paper["doi"])
                order.topic = f"期刊：{meta['title_zh'] or paper['release_title']}"
                return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"academic style failed on the swapped paper: {exc}")
    return False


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
# 2026-10-30: a list of topics early each day to pick from, the first one made when none is picked;
# ten topics over different themes, most appealing first.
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
    items, per_theme, no_pdf = [], {}, []
    academic = str(cfg.get("journal_style") or "classic") == "academic"
    for index, question, why, label, headline in choose_noted(found, "", f"propose-{day}", count=count + 8, spread=True):
        if per_theme.get(label, 0) >= 2 and label:  # the picker was told: two a theme at most
            continue
        c = found[index]
        try:
            paper = article(c)
        except Exception as exc:  # no DOI, a news story with no study behind it, not in OpenAlex
            logger.info(f"proposal skips {c['link']}: {exc}")
            continue
        ok = _viable(paper)
        entry = {"link": c["link"], "title": c["title"], "question": question, "headline": headline, "why": why,
                 "theme": label, "journal": paper["journal"], "date": paper["date"], "doi": paper["doi"],
                 **({"classic": True} if c.get("evergreen") else {}), **({"pdf": True} if ok else {})}
        if academic and not ok:  # the academic style shows the paper's figures: papers it can be made from first
            no_pdf.append(entry)
            continue
        per_theme[label] = per_theme.get(label, 0) + 1
        items.append({"n": len(items) + 1, **entry})
        if len(items) == count:
            break
    for entry in no_pdf:  # only to fill the list
        if len(items) == count:
            break
        if per_theme.get(entry["theme"], 0) < 2 or not entry["theme"]:
            per_theme[entry["theme"]] = per_theme.get(entry["theme"], 0) + 1
            items.append({"n": len(items) + 1, **entry})
    if not items:
        if notify:
            auto_video._notify(f"这次没挑出能用的选题（候选都不是能查到的研究论文）。{NO_LIST_NOTE}", title="今天没有选题", tags=["warning"])
        return None
    if cfg.get("journal_force_pet", False):  # off (2026-12-01: a pet topic only when it really draws attention)
        try:
            items = _with_pet(items, found, day, count)
        except Exception as exc:  # noqa: BLE001 (the list goes out without one)
            logger.warning(f"no pet topic added: {type(exc).__name__}: {exc}")
    # the day's two videos: one feelings topic, its kind taking turns, and one big question of another kind
    # (2026-12-03, at two a day the feed had become all feelings topics: men-and-women, family and romance were all fixed
    # in the first three places)
    kind = EMOTION_TURNS[day.toordinal() % len(EMOTION_TURNS)]
    adders = {"男女差异": _with_gender, "原生家庭": _with_trauma, "恋爱": _with_romance}
    try:
        items = adders[kind](items, found, day, count)
    except Exception as exc:  # noqa: BLE001 (the list goes out without one)
        logger.warning(f"no {kind} topic added: {type(exc).__name__}: {exc}")
    items = _daily_pair(items, kind)
    made = any(any(auto_video.work_dir(folder).glob(f"*journal-{day.isoformat()}.json")) for folder in ("queue", "done", "failed"))
    # the day's video already made (e.g. a list asked for later in the day): every pick is an extra one
    record = {"date": day.isoformat(), "theme": theme, "items": items, "status": "made" if made else "pending", "chosen": None,
              "sent_at": datetime.now(timezone.utc).isoformat(), "choose_by": str(cfg.get("journal_choose_by", "09:00"))}
    _save_proposal(record)
    if notify:
        lines = [f"{i['n']}. 【{i['theme'] or '其他'}】{i.get('headline') or i['question']}\n   {i['journal']} · {i['date'][:7]}{' · 经典研究' if i.get('classic') else ''}"
                 for i in items]
        head = ("今天那期已经做了，回复数字就再加做一期。" if made else
                f"按吸引人程度排好了。回复数字选一个，马上开做；{record['choose_by']} 前没选，我就做第 1 个。回复“换一批”重新挑。")
        if len(items) >= 2 and not (is_feelings(items[0]) and not is_feelings(items[1])):  # said, not silently (audit 2026-12-04)
            head += "\n⚠ 今天的列表凑不齐“一条情感 + 一条非情感”，前两个是同一类。"
        auto_video._notify(
            head + "\n\n" + "\n".join(lines),
            title="今天的 10 个选题", tags=["bulb"])
    return record


def _pet_made_lately(day: date, days: int = 2) -> bool:
    """A pet topic was made (chosen or added) on one of the ``days`` days before ``day``."""
    for back in range(1, days + 1):
        record = proposal(day - timedelta(days=back))
        if record:
            made = {record.get("chosen"), *(record.get("extra") or [])}
            if any(i.get("theme") == "宠物" and i["n"] in made for i in record.get("items") or []):
                return True
    return False


def _viable(paper: dict) -> bool:
    """A free PDF that downloads and has figures (academic.viable): checked, not just a pdf_url in OpenAlex."""
    if not paper.get("doi"):
        return False
    from app.services import academic

    try:
        return academic.viable(paper["doi"])
    except Exception as exc:  # noqa: BLE001
        logger.info(f"viability not checked for {paper.get('doi')}: {exc}")
        return False


def _academic_style() -> bool:
    return str(settings().get("journal_style") or "classic") == "academic"


def _with_romance(items: list[dict], found: list[dict], day: date, count: int) -> list[dict]:
    """A dating / couples study among the first three (the three videos made a day): third place when none is there
    (2026-11-25). First (men and women) and second (原生家庭) stay."""
    if any(i.get("theme") == "恋爱" for i in items[:3]):
        return items
    have = [i for i in items[3:] if i.get("theme") == "恋爱"][:1]
    if not have:
        taken = {i.get("link") for i in items}
        pool = [c for c in found if is_romance(c) and not c.get("pet") and c["link"] not in taken]
        spare: list[dict] = []
        for index, question, why, _, headline in choose_noted(pool, "恋爱", f"romance-{day}", count=5) if pool else []:
            c = pool[index]
            try:
                paper = article(c)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"romance topic skips {c['link']}: {exc}")
                continue
            entry = [{"link": c["link"], "title": c["title"], "question": question, "headline": headline, "why": why, "theme": "恋爱",
                     "journal": paper["journal"], "date": paper["date"], "doi": paper["doi"]}]
            if _academic_style() and not _viable(paper):  # the academic style needs a free PDF's figures
                spare = spare or entry
                continue
            have = entry
            break
        have = have or spare  # none with a free PDF: the best pick all the same
    if not have:
        return items
    rest = [i for i in items if i.get("link") != have[0]["link"]]
    items = (rest[:2] + [have[0]] + rest[2:])[:count]
    return [{**i, "n": n} for n, i in enumerate(items, 1)]


EMOTION_TURNS = ["男女差异", "原生家庭", "男女差异", "恋爱"]  # men and women drew most, so twice in four days
FEELINGS = {"男女差异", "原生家庭", "恋爱", "情感与人际关系", "情感", "婚姻", "朋友", "孤独", "亲子", "宠物", "家庭", "人际"}


def is_feelings(item: dict) -> bool:
    return str(item.get("theme") or "") in FEELINGS


def _daily_pair(items: list[dict], kind: str) -> list[dict]:
    """First the day's feelings topic (``kind``, else any feelings topic), second the best of another kind, so the two
    videos made a day differ; then the rest, feelings and others taking turns."""
    if not items:
        return items
    first = next((i for i in items if i.get("theme") == kind), None) or next((i for i in items if is_feelings(i)), items[0])
    rest = [i for i in items if i is not first]
    other = next((i for i in rest if not is_feelings(i)), None)
    feel = [i for i in rest if is_feelings(i)]
    others = [i for i in rest if not is_feelings(i) and i is not other]
    mixed = [first] + ([other] if other else [])
    while feel or others:  # the rest alternate, so the extra videos of a day do not all go one way either
        for pool in (feel, others) if mixed and not is_feelings(mixed[-1]) else (others, feel):
            if pool:
                mixed.append(pool.pop(0))
    return [{**i, "n": n} for n, i in enumerate(mixed, 1)]


def _with_trauma(items: list[dict], found: list[dict], day: date, count: int) -> list[dict]:
    """A childhood trauma / East Asian parenting study second on the list, so it is the day's second video
    (2026-12-01). The first (men and women) stays."""
    have = [i for i in items if i.get("theme") == "原生家庭"][:1]
    if not have:
        taken = {i.get("link") for i in items}
        pool = [c for c in found if is_trauma(c) and not c.get("pet") and c["link"] not in taken]
        spare: list[dict] = []
        for index, question, why, _, headline in choose_noted(pool, "原生家庭", f"trauma-{day}", count=5) if pool else []:
            c = pool[index]
            try:
                paper = article(c)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"family-of-origin topic skips {c['link']}: {exc}")
                continue
            entry = [{"link": c["link"], "title": c["title"], "question": question, "headline": headline, "why": why, "theme": "原生家庭",
                     "journal": paper["journal"], "date": paper["date"], "doi": paper["doi"]}]
            if _academic_style() and not _viable(paper):  # the academic style needs a free PDF's figures
                spare = spare or entry
                continue
            have = entry
            break
        have = have or spare  # none with a free PDF: the best pick all the same
    if not have:
        return items
    rest = [i for i in items if i.get("link") != have[0]["link"]]
    items = (rest[:1] + [have[0]] + rest[1:])[:count]
    return [{**i, "n": n} for n, i in enumerate(items, 1)]


def _with_gender(items: list[dict], found: list[dict], day: date, count: int) -> list[dict]:
    """The list with a men-vs-women study first, so it is the day's first video (2026-11-24).
    Douyin punishes "挑动性别对立", so the topic is a difference a study found, said without belittling either."""
    have = [i for i in items if i.get("theme") == "男女差异"]
    if not have:
        pool = [c for c in found if is_gender(c) and not c.get("pet")]
        spare: list[dict] = []
        for index, question, why, _, headline in choose_noted(pool, "男女差异", f"gender-{day}", count=5) if pool else []:
            c = pool[index]
            try:
                paper = article(c)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"gender topic skips {c['link']}: {exc}")
                continue
            entry = [{"link": c["link"], "title": c["title"], "question": question, "headline": headline, "why": why, "theme": "男女差异",
                     "journal": paper["journal"], "date": paper["date"], "doi": paper["doi"]}]
            if _academic_style() and not _viable(paper):  # the academic style needs a free PDF's figures
                spare = spare or entry
                continue
            have = entry
            break
        have = have or spare  # none with a free PDF: the best pick all the same
    if not have:
        return items
    rest = [i for i in items if i is not have[0] and i.get("link") != have[0]["link"]]
    pets = [i for i in rest if i.get("theme") == "宠物"][:1]  # the pet topic keeps second place (一天一期宠物)
    rest = [i for i in rest if i not in pets]
    items = ([have[0]] + pets + rest)[:count]
    return [{**i, "n": n} for n, i in enumerate(items, 1)]


PEOPLE_WORDS = re.compile(r"\bowners?\b|\bguardians?\b|\bhumans?\b|\bpeople\b|\bfamil|\bfriend|\bsocial\b|\blonel|\bcouple|"
                          r"\bpartner|\bwell-?being\b|\bmental health\b|\bchildren\b|\badolescen|\bstudents?\b|\bworkplace\b", re.I)


def _with_pet(items: list[dict], found: list[dict], day: date, count: int) -> list[dict]:
    """The list with a pet topic in it (2026-11-19, after three days of lists without one although asked
    for on 11-16). Asking the picker to "add one if a good one
    exists" was not enough, so: one pet study is always on the list, and when no pet video was made in the last two
    days it goes in second place, which the day's extra video takes (enqueue_extras)."""
    pets = [i for i in items if i.get("theme") == "宠物"]
    if not pets:
        # only studies about people with their pets (owners, families, friends): pure animal behaviour drew the least
        # (2026-11-25)
        pool = [c for c in found if c.get("pet") and PEOPLE_WORDS.search(f"{c.get('title', '')} {c.get('summary', '')}")]
        spare: list[dict] = []
        for index, question, why, _, headline in choose_noted(pool, "宠物", f"pets-{day}", count=5) if pool else []:
            c = pool[index]
            try:
                paper = article(c)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"pet topic skips {c['link']}: {exc}")
                continue
            entry = [{"link": c["link"], "title": c["title"], "question": question, "headline": headline, "why": why, "theme": "宠物",
                     "journal": paper["journal"], "date": paper["date"], "doi": paper["doi"]}]
            if _academic_style() and not _viable(paper):  # the academic style needs a free PDF's figures
                spare = spare or entry
                continue
            pets = entry
            break
        pets = pets or spare  # none with a free PDF: the best pick all the same
    if not pets:
        return items
    rest = [i for i in items if i is not pets[0]]
    place = 1   # second place every day, so the day's extra video is the pet one (2026-11-20: one pet video a day)
    items = (rest[:place] + [pets[0]] + rest[place:])[:count]
    return [{**i, "n": n} for n, i in enumerate(items, 1)]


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
    # the question the topic was picked for travels with it: the opening must answer it (2026-12-04)
    # the owner's own pick ("3") is made as picked, never swapped for another paper (audit 2026-12-04: list picks have
    # "journal-" ids, so order_is_link let them be swapped); the 09:00 pick without a reply may be swapped, with notice
    mark = " [指定]" if by == "user" else ""
    question = str(item.get("question") or "").strip()
    headline = str(item.get("headline") or "").strip()  # the title the user saw and picked: tried first as the claim
    order = auto_video.Order(topic=f"期刊 {item['link']}{mark}" + (f" 标题：{headline}" if headline else "")
                             + (f" 方向：{question}" if question else ""),
                             duration=int(settings().get("journal_duration", 60)),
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
    # no daily or queue cap on the user's own pick (2026-11-10: added by a review without being asked, taken out)
    if pick(n) is None:
        return True
    note = "开做，大约 10 分钟后推送（英文版随后）。" if first else "今天的那期已经做了，这个当作加做一期。"
    auto_video._notify(f"{item['question']}\n{item['journal']} · {item['date'][:7]}\n\n{note}",
                       title=f"收到，做第 {n} 个", tags=["inbox_tray"])
    return True


# ---------------------------------------------------------- background music pick
# 2026-10-31: twelve Kevin MacLeod tracks (CC BY 4.0) were sent as a preview;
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
    track = folder / (pick.get("file") or f"{title.replace(' ', '_')}.mp3")  # NCS / Douyin tracks (2026-11-28) carry file and credit
    volume = matched_volume(track, float(config.auto_video.get("journal_bgm_volume", 0.23)))
    record = {
        "path": str(track),
        **({"volume": volume} if volume else {}),
        "credit": pick["credit"] if "credit" in pick else f"背景音乐：{title} — Kevin MacLeod (incompetech.com)，CC BY 4.0",
        "credit_en": pick["credit_en"] if "credit_en" in pick else f"Music: {title} by Kevin MacLeod (incompetech.com), licensed under CC BY 4.0",
    }
    if pick.get("douyin_only"):  # a song of Douyin's library: Douyin only; TikTok keeps the last free track
        before = bgm_choice() or {}
        record.update(douyin_only=True, douyin_music=pick["douyin_music"],
                      fallback=before.get("fallback") if before.get("douyin_only") else {k: v for k, v in before.items() if k != "note"} or None)
    target.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    if pick.get("douyin_only"):
        fallback = (record.get("fallback") or {}).get("path") or "config 里的默认曲"
        message = (f"以后抖音版都用第 {pick['n']} 首：{title}（{pick['mood']}），发布时自动挂上这首抖音音乐。"
                   f"TikTok 英文版还用 {Path(fallback).stem.replace('_', ' ')}（抖音曲库的歌只能在抖音用）。")
    else:
        message = f"以后的期刊视频（中英文）都用第 {pick['n']} 首：{title}（{pick['mood']}），简介里自动带出处。"
    auto_video._notify(message, title=f"背景音乐：第 {pick['n']} 首", tags=["musical_note"])
    return True


def enqueue_extras(day: date) -> list[Path]:
    """More videos for the day, the next topics of the morning list, so that the posting queue can feed
    ``journal_per_day`` posts a day (2026-11-12). While older
    videos are still waiting they cover the day's posts; each one that is missing is made new: with nothing
    waiting that is per_day - 1 on top of the day's own video."""
    from app.services import auto_video, douyin

    cfg = settings()
    per_day = int(cfg.get("journal_per_day", 3))
    record = proposal(day)
    if per_day < 2 or not cfg.get("douyin_auto_post", False) or not record or record.get("status") == "pending":
        return []
    wanted = per_day - 1 - douyin.ready_count() - len(record.get("extra") or [])  # held videos are no stock (audit 2026-12-05)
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


def _track_record() -> str:
    """How the account's recent Douyin videos did (storage/douyin/works.json, refreshed by every douyin check), for
    the morning list: more of what drew views and likes (2026-11-18). Empty when unknown."""
    import time as _time

    try:
        works = json.loads((Path(utils.storage_dir("douyin")) / "works.json").read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    rows = [w for w in works if isinstance(w, dict) and w.get("plays") is not None and not w.get("deleted") and not w.get("private")
            and _time.time() - float(w.get("created") or 0) > 20 * 3600]  # a day to settle
    if len(rows) < 5:
        return ""
    rows.sort(key=lambda w: w["plays"], reverse=True)
    lines = "\n".join(f"- {str(w.get('text') or '').split(' ')[0][:30]}：播放 {w['plays']}，点赞 {w.get('likes') or 0}" for w in rows[:24])
    return ("\n\n这个账号最近发过的视频和它们的表现（播放多的在前）：\n" + lines +
            "\n挑选和排序时参考这份数据：多选和播放、点赞高的视频同一类的话题（同样的人群、同样的生活场景、同样的反差），"
            "少选和播放低的视频同一类的；和已经做过的选题重复的不要选。")


def _choose_prompt(listing: list[dict], hint: str, count: int = 3, *, spread: bool = False) -> str:
    want = f"用户这次想看的方向：{THEME_HINTS.get(hint, hint)}（优先选相关的）。" if hint else ""
    if spread:  # the morning list (2026-10-30)
        # 2026-11-14 (after the first week's numbers: relationship videos got the likes): more of them
        want = ("这 {n} 篇里，情感类（男女差异、恋爱、原生家庭和童年、婚姻、朋友、孤独、亲子）和非情感类各占一半左右"
                "（一天两期曾经只剩“男女+原生家庭”，全是情感）。"
                "非情感类至少 5 篇，从这些方向挑大问题，每个方向最多 1 篇：健康和疾病风险、钱和消费、工作和收入、学习和成绩、"
                "饮食、睡眠、运动、衰老和寿命、手机和网络、性格和能力、社会现象；主题标这些方向的名字（健康、钱、工作、学习、饮食、"
                "睡眠、运动、衰老、手机、性格、社会）。前两名必须一篇情感类、一篇非情感类。"
                "非情感类里社会话题至少 2 篇，主题标“社会”：贫富和收入差距、阶层能不能往上走、"
                "教育竞争和内卷、婚恋市场、生不生孩子、加班和工作压力、城市和农村、房价和住房、两代人观念差异、网络暴力和网络舆论这类"
                "大家都有切身感受、愿意在评论区讨论的社会现象；不碰政治、政策评价、地域、民族、宗教，不拿某个国家的制度说事。"
                "情感类里：男女差异至少 1 篇，主题标“男女差异”；恋爱（暧昧、约会、吸引力、吃醋、分手、前任、复合）1 到 2 篇，主题标“恋爱”；"
                "原生家庭和童年（东亚式养育：打骂、羞辱、比较、学业高压、情感忽视、控制、孝道压力；童年经历怎么影响长大后的人生）1 到 2 篇，"
                "主题标“原生家庭”（数据：《童年家境困难的人，成年后感恩更少》14 万播放，22 国大样本、哈佛）；不碰性侵、自残、自杀，不渲染虐待细节。"
                "宠物题只有特别吸引人时才选（和人与人的关系直接相关、结论反常识，像“离不开宠物的人会疏远朋友吗”），最多 1 篇，主题标“宠物”，"
                "没有这样的就一篇都不选（数据：宠物题播放中位数 225，男女题 1481）；"
                "纯动物行为（踩奶、摇尾巴、叫声、听不听得懂人话）不选，宠物死亡、去世、安乐死、丧宠一律不选，没有合适的就不放，不要硬凑。"
                "到 2026-11-25 为止的数据：男女差异（“长得有男人味更招人喜欢吗”3950 播放）、朋友和社交、情侣相处播放最好，"
                "纯狗狗行为最差（97、158 播放）；常见的吃喝和保健品误区也不错；"
                "育儿、老年人的话题播放最差，这两类最多各选 1 篇、不排进前 3。"
                "要有 2 到 3 篇“对立”题，不要多：两群人摆在一起比，研究给出谁更怎样，"
                "评论区会自动站队吵起来——男人和女人、穷人和富人、学历高和学历低、结婚和单身、生娃和丁克、独生子女和有兄弟姐妹、"
                "老大和老二、年轻人和父母那代、城里人和农村人、内向和外向、长得好看和普通；开头直接把两边摆出来"
                "（像“女人比男人更记仇吗”“穷人家的孩子更懂事吗”“单身的人比结了婚的更快乐吗”）。对立题必须是“谁比谁更强/更好/更怎样”的比较，让两边的人都想替自己那方说话；只描述一方“原来是这样”的不算对立（2026-12-08 数据：《女生的平均成绩，其实比男生还高》1252 条评论；《男人不是没情绪，只是不说》只讲男人一方，0 评论）。只讲研究真的发现的差别，"
                "不骂任何一方、不说“男的都……”“女的都……”（抖音会按挑动性别对立处罚，限流封号），不碰地域、民族、政治、宗教。"
                "对立题和情感/非情感、炸裂结论可以重叠（男女差异本身就是对立题）。"
                "要有 3 篇以上“炸裂结论”，主题照常标（多半是健康、衰老、社会）：大刊（标了 journal 的 Nature 系列、PNAS、BMJ、柳叶刀、JAMA、"
                "NEJM 等）里，一个人人都有的日常特征或处境，和死亡、寿命、痴呆、衰老、得病这类硬结局挂钩，结论直白、反常识、让人一惊，"
                "一句话就能说完（例如别的账号的“学历越低，死的越早”“肥胖会传染”“多开车不容易得老年痴呆”"
                "“天气预报不准可能害死人”“政治立场不同，健康差距也在拉大”）；这类排在前面。人人每天都在做的事（刷手机、睡觉、用 AI、吃喝）配一个明确结论，最稳（2026-12-08 数据：睡前刷手机 5453、孩子刷手机 4761、学生觉得 ChatGPT 比老师讲得好 4940、读不懂别人心思 5500 播放），每天至少 1 篇。"
                "结论必须是论文真的发现的，不夸大成因果；不碰自杀、性。"
                "排序看吸引人程度：普通人刷到最想点开看的排前面。"
                "每篇标出主题（theme，用上面的主题名之一）。").format(n=count) + _track_record()
    return f"""
你在给一个中文短视频账号挑选题。下面是科研新闻稿和论文（英文）。请挑出最适合做成一分钟视频的 {count} 篇，按好坏排序。{want}
标了 classic 的是几年前发表、到现在都值得讲的经典研究（已经按长期价值和吸引力筛过一遍）：发表得早不扣分，和新研究放在一起，只按吸引人程度排。
好选题的标准（按重要性排序）：
0. 大问题，不是小问题（最重要，效果好的题不是针对某一个小问题，是一个大问题）：
   结论能套到一大群人身上（男人和女人、小时候穷的人、被严厉管教长大的人、所有父母、所有人），讲的是一辈子的大事
   （性格、感恩、幸福、成绩、健康、婚姻、能不能成功、会不会快乐），观众听完会对照自己、对照自己家（“说的就是我”）。
   数据：《童年家境困难的人，成年后感恩更少》50870 播放、《女生的平均成绩其实比男生还高》27534 播放；
   而《猜别人在想什么，男女其实不分高下》683、《哭得特别凶别人就会信吗》439、《发消息分手真的更省事吗》251。
   不选：一个具体小场景或小动作（发消息分手、假哭、模仿动作、对视）、量表和测量工具、某个大脑指标或机制、
   很窄的人群（某国几十个大学生、住院病人、某个省几所学校几百个大学生的问卷——2026-12-08 数据：《小时候缺爱，长大心理更差》福建 705 名大学生，赞率最高但只有 1198 播放，平台不推）、只对少数人有用的结论。同一项研究，开头句也要往大处问
   （“小时候穷，长大后会少点感恩吗”比“童年经济困难与成年感恩水平的关联”好）。
1. 通俗：普通人一看标题就懂，讲的是每天都会遇到的事——睡觉、吃饭喝水、喝咖啡喝酒、走路运动、刷手机、
   上班、朋友、夫妻、父母孩子、孤独、情绪、衰老等。标题里需要先解释才能懂的专业名词、缩写、药名、
   营养素名、基因名、病名（例如 DHA、APOE、某某受体、某某综合征）的，一律不选；
2. 引人入胜：一说出来就让人想知道答案——结论出人意料、和大多数人以为的相反，或者戳中很多人自己的习惯和困扰
   （例如“周末补觉反而更累”“吵架后先道歉的人更吃亏吗”这类）；听完能转述给朋友的“冷知识”最好；
3. 有争议、让人想站队（男女差异类优先：研究发现男人和女人在恋爱、婚姻、情绪、花钱、社交上哪里不一样，这类每天都要有；
   但只讲研究发现的差异，不贬低任何一方，不说“男的都……”“女的都……”，抖音会处罚挑动性别对立）：结论会让一部分人觉得“说的就是我”、另一部分人想反驳，或者涉及男女差异、两代人观念、
   “该不该”“谁更……”这类大家各有看法的事（例如“男人比女人更难放下前任吗”“父母该不该看孩子手机”），评论区容易吵起来的优先；
   但必须是研究真的得出的结论，不夸大、不拉偏架，不碰政治、地域、民族、宗教这类引战话题（评论太少时，可以有一点争议）；
4. 研究对象是人（不是细胞、小鼠），最好是大样本或长期追踪；宠物话题例外，研究对象可以是家养的猫、狗和它们的主人；
5. 不要疾病机制、药物研发、基因技术、手术治疗；不要政治、宗教话题；
   不要以性行为为主题的（性生活、亲热、色情等），视频号审核过不了；疑问句里也不用性行为相关的字眼（“出轨”“吃醋”可以用）。
宁可选一篇普通但人人都懂的，也不要选一篇专业但难懂的；结论平淡（“压力影响记忆”“运动有益健康”这类大家早就知道的）的不选。
每篇都先写出视频开头会用的那句疑问句：普通人听一遍就懂、马上想知道答案，问的正是这项研究回答的问题。
这句话要是中国人平时的说法、爆款标题的口气，短、顺口，不要翻译腔：好的像“学历越低，死得越早吗”“学历越高，越不容易痴呆吗”“肥胖会传染吗”；差的像“多上几年学，老了更不容易痴呆吗”。越直白越好，不要复杂的定语和修饰：“越孤独，越不健康吗”，不说“越孤独，健康的日子越少吗”。
写不出这样一句话的，说明不够吸引人，不要选。

{json.dumps(listing, ensure_ascii=False, indent=1)}

再给每篇写一个标题（headline）：研究的结论本身，一句陈述句，不是问句，不超过 14 个字，中国人刷抖音时的大白话，像
“学历越低，死得越早”“越孤独，越不健康”“肥胖会传染”“孩子刷手机，大多没坏处”“越穷，越容易患心脏病”。
不要“谁更……”“会……吗”的问法，不要专业词（“物化”“代际流动”“主观幸福感”“昼夜节律”），不要一串定语；
必须是论文真的发现的，不夸大、不把相关说成因果；只对一部分人成立的就把那部分人说出来（“又穷又有病的人……”）。
（反例：“把另一半当工具人，男人女人谁更受伤”“说的语言越分男女，男女性格差别越大吗”这种标题很差。）

仅返回 JSON 数组，不要 Markdown：[{{"index": 0, "question": "开头疑问句", "headline": "结论标题", "why": "一句话：为什么吸引人", "theme": "主题"}}]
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
- title_zh：论文结论的中文短标题（不超过 16 个字），用大白话，不用专业名词和缩写；像爆款标题那样短、直白、顺口（“学历越低，死得越早”“越孤独，越不健康”），不要定语和修饰一大串；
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
