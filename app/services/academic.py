"""The academic ("论文带读") style of the journal video (2026-11-28, after a reference video from another account):
the paper's own figures instead of animation, a firm claim for the first line,
the second line going one step deeper (not straight into the paper's background, which bores), then who published it where, the method in a sentence, the numbers in plain words, and the first line
again at the end so the video loops. The author's photo, the citation and the highlighted claim are on the title card.

prepare() writes what motion_video.run_order then takes as done: style.txt, the figures (images/scene_*.png),
voiceover.json, plan.json and opening.json. It returns False (and leaves nothing behind) when the paper has no free
PDF with figures, or no script passed the checks: the classic style makes that day's video instead.
"""
from __future__ import annotations

import hashlib
import json
import time
import re
import shutil
from pathlib import Path

import requests
from loguru import logger

from app.services import motion_video, opening, paper_figures
from app.services.motion_prompts import TERRITORY_RULE
from app.services import storyboard_workflow as workflow

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}
BRAND = "科普频道"  # the account name on the title card and in the script prompt; [auto_video] brand overrides it
REFERENCE = "一辆自行车，就能改变女孩的命运"

OPEN_PROMPT = """给一条科普视频写开头第一句：一句断言（陈述句，不是问句），说出这项研究最反常识、最戳人的结论。
要求：
- 语气坚定，不用“可能”“或许”“也许”这种含糊词；但也不能把相关说成因果（不用“原因”“导致”“让”“使”，可以用“主要”“跟……有关”“差在”）。
- 中国人平时的说法、爆款短视频标题的口气：短、顺口、一口气读完，不要翻译腔、书面腔。常用句式：“A越……，越……”“A，B”“……竟然……”“不是……是……”。
  好的：“学历越低，死得越早”“学历越高，越不容易痴呆”“越孤独，越不健康”“肥胖会传染”“多开车，不容易得老年痴呆”。
  差的（翻译腔，不像人话）：“多上几年学，老了更不容易痴呆”“又孤独又没人来往，男人少过近6年好日子”“越孤独，健康的日子越少”。
  越直白越好：不要复杂的定语和修饰，能用一个词说的不用一串（“健康的日子越少”就说“越不健康”，“死亡风险更高”就说“死得早”）；宁可说得粗一点，也不要绕。
  逗号前后要说的是同一件事，不要“前半句一个话题、后半句接一个不相干的问句”那种拼接。
- 最多两个小短句（最多一个逗号）。三个小短句太多，不像标题（反例：“离婚后，男人痛一阵，女人穷很久”“妈妈对娃一凶，娃就秒听话，不是好事”）。要简洁、明确、一眼能看懂；几个概念硬挤成一串也不行（反例：“大冷大热天，又穷又病风险高出十倍”）。
- 不用论文术语（“解释了方差”“预测”“显著”“相关性”），说出具体的人和事；不超过 16 个字；只用下面的事实，不夸大。
参考满分的例子：“{reference}”。
- {territory}
研究事实：{facts}
写 8 句不同的，只返回 JSON 数组：["……", …]"""

SCRIPT_PROMPT = """你是抖音科普账号“{brand}”的口播策划，要按“论文带读”的风格写一条 30 到 35 秒的视频口播。
结构（一句接一句，每句都带新信息，少说废话）：
1. 第一句一字不差地用这句：“{opening}”
2. 第二句不讲背景：顺着第一句的断言往深讲一步，让人想听下去（可以先抛一个问题再给答案和一个数字）。
3. 第三句才交代谁做的、发在哪：第一作者署名单位里那所大学/机构的常用中文名 + 第一作者的姓（英文原样）+ “团队”，期刊只说中文名（书名号），年份说“{year_said}”。
4. 怎么研究的，一两句话，说人话（多少人、做了什么）。
5. 结果：最关键的一两个数字，统计结果换成人话（R²=.49 说成“能解释将近一半”，.18 说成“不到两成”，0.3 倍说成“三成”）。
6. 结尾不要“作者认为……”“不过这只能说明……还不能证明……”这种几句话的总结和免责（最后那几句话都是废话）。研究只发现关联时，倒数第二句最多用一句很短的话带过（不超过 10 个字，例如“当然，这只是相关”）；没必要就不写。
7. {closing_rule}
规则：
- 只能用下面 known_facts 里的事实，不得补充研究里没有的数字、人群或结论。模拟、推算、估计出来的结果，口播里要说明是“推算”的，不能说成实测。
- 一定要讲到作者最核心的结论（known_facts 里“研究认为/作者认为”那条），它比细节数字更重要；用自己的话直接讲，不要说“作者认为”“研究者认为”，也不要放在最后三句（结尾规则见第 6 条）。
- 全稿大白话，像讲给朋友听：不出现论文术语（R2、方差、预测力、特质、变量、显著、模型、样本、被试这类词），口播里不许出现小数点和英文缩写；人数、年龄、个数这类整数照抄。
- 少用逗号：每个逗号配音都会停一下，逗号多了听着一卡一卡，停顿很不自然。能一口气说完的话不要用逗号切开，
  一句话最多一个逗号，宁可分成两句短句。
- 每句话主谓宾齐全、能单独听懂，不要压缩成半句话；不要“关注我”，不问观众问题（第二句的自问自答和规定的最后一句除外），不给观众提建议。
- 全稿 130 到 170 个汉字（配音约 30 到 35 秒）。
- 分镜：拆成 6 到 8 个镜头，每个镜头一两句话；第 1 个和最后 1 个镜头是标题卡（type: "card"），中间每个镜头配一张论文里的图
  （type: "figure"，image 从下面选：交代出处时配 page，讲方法时配方法图，讲结果时配结果图），同一张图可以用不止一次。
- highlight：第一句里最该标红的 2 到 6 个字（第一句里原样有的连续文字）。
- {territory}

论文信息：{info}
known_facts：
{facts}
可用的图：
{listing}

只返回 JSON：{{"highlight": "……", "description": "发布简介：两句话讲清发现，末尾注明“论文：期刊名，年份”", "hashtags": ["…", "…", "…", "…"],
"scenes": [{{"type": "card" 或 "figure", "image": "page/fig1/…（figure 才写）", "voice_text": "这个镜头的口播"}}]}}"""


def _numbers(text: str) -> set[str]:
    text = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", text)  # "17,409" is the same figure as "17409" (2026-11-29)
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def _allowed(facts: list[str], extra: str) -> set[str]:
    """Figures the script may say: the facts' own, their percent forms (.46 -> 46) and the year."""
    found = _numbers(" ".join(facts) + " " + extra)
    for n in list(found):
        try:
            value = float(n)
        except ValueError:
            continue
        if value < 1:
            found.add(str(round(value * 100)))
    return found


def _pdf(doi: str, root: Path) -> Path | None:
    """The paper's free PDF with the most figures among its open-access copies (an author manuscript has the captions
    but no figures, a repository may hold only a correction notice: PNAS / PLOS, 2026-11-28)."""
    best, best_n = None, -1
    copies: list[Path] = []
    for wait in (20, 60, None):  # a network hiccup is tried again: one failed fetch sent a picked paper to the classic
        try:                      # style although its PDF was there a minute later (2026-12-05)
            copies = _pdfs(doi, root) or []
        except RuntimeError:
            copies = []
        if copies or wait is None:
            break
        logger.info(f"academic: no PDF for {doi} yet; trying again in {wait} s")
        time.sleep(wait)
    for k, path in enumerate(copies):
        n = len(paper_figures.extract(path, root / f"figures_try{k}"))
        shutil.rmtree(root / f"figures_try{k}", ignore_errors=True)
        if n > best_n:
            best, best_n = path, n
    if best is None:
        return None
    final = root / "paper.pdf"
    shutil.move(str(best), final)
    for extra in root.glob("paper_try*.pdf"):
        extra.unlink(missing_ok=True)
    return final


def _pdfs(doi: str, root: Path) -> list[Path]:
    """Every free PDF copy of the paper (OpenAlex's open-access locations; Nature's and PLOS's own links too)."""
    try:
        w = requests.get(f"https://api.openalex.org/works/doi:{doi}", headers=UA, timeout=30).json()
    except (requests.RequestException, ValueError):
        raise RuntimeError(f"OpenAlex did not answer for {doi}")  # not "no PDF" (it was cached as such, audit 2026-12-04)
    urls = [loc.get("pdf_url") for loc in [w.get("best_oa_location") or {}, *(w.get("locations") or [])] if loc and loc.get("pdf_url")]
    if doi.startswith("10.1038/"):
        urls.append(f"https://www.nature.com/articles/{doi.split('/', 1)[1]}.pdf")
    if doi.startswith("10.1371/"):
        urls.append(f"https://journals.plos.org/plosone/article/file?id={doi}&type=printable")
    if doi.startswith("10.1073/"):
        urls.append(f"https://www.pnas.org/doi/pdf/{doi}")
    # PsyArXiv / OSF preprints: their "download" link is a page that sends a browser on; the file comes from OSF's API
    # (a JPSP paper's accepted manuscript was there and read as "no PDF", 2026-12-04)
    for loc in w.get("locations") or []:
        for link in (loc.get("landing_page_url"), loc.get("pdf_url")):
            found_id = re.search(r"osf\.io/(?:preprints/[a-z]+/)?(?!download\b|preprints\b)([a-z0-9]{5}(?:_v\d+)?)(?![a-z0-9])", str(link or ""))
            if not found_id:
                continue
            try:
                files = requests.get(f"https://api.osf.io/v2/preprints/{found_id.group(1)}/files/osfstorage/", headers=UA, timeout=30).json()
                urls += [f["links"]["download"] for f in files.get("data") or [] if (f.get("attributes") or {}).get("kind") == "file"]
            except (requests.RequestException, ValueError, KeyError):
                continue
    found, sizes = [], set()
    for url in dict.fromkeys(urls):
        try:
            r = requests.get(url, headers=UA, timeout=60)
        except requests.RequestException:
            continue
        if r.ok and r.content[:5] == b"%PDF-" and len(r.content) not in sizes:
            sizes.add(len(r.content))
            out = root / f"paper_try{len(found)}.pdf"
            out.write_bytes(r.content)
            found.append(out)
        if len(found) >= 4:
            break
    return found


def viable(doi: str) -> bool:
    """The paper can be made in this style: a free PDF that downloads, with at least two figures cut out of it
    (cached by DOI). The morning list said "PDF" for a paywalled paper and one with only tables, so both days' videos
    fell back to the classic style (2026-11-29)."""
    import tempfile

    from app.utils import utils

    path = Path(utils.storage_dir("journal", create=True)) / "viable.json"
    try:
        cache = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        cache = {}
    known = cache.get(doi)
    # a "no" is looked at again after three days (a download that timed out once marked a paper "no PDF" for good)
    if known is True or (isinstance(known, (int, float)) and not isinstance(known, bool) and time.time() - known < 3 * 86400):
        return known is True
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        try:
            pdf = _pdf(doi, root)
        except RuntimeError:
            return False  # not known now; not cached
        # a free PDF is enough: without figures the middle shots read the paper's own passages (2026-12-04); a copy of
        # under three pages is a correction notice or a cover sheet, not the paper (audit 2026-12-05)
        import fitz

        ok = bool(pdf) and len(fitz.open(pdf)) >= 3
    cache[doi] = True if ok else time.time()
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), "utf-8")
    return ok


def _work(doi: str) -> dict:
    try:
        return requests.get(f"https://api.openalex.org/works/doi:{doi}", params={"select": "authorships,title,publication_year"},
                            headers=UA, timeout=30).json()
    except (requests.RequestException, ValueError):
        return {}


def _citation(w: dict, journal: str) -> str:
    names = [a["author"]["display_name"].replace("’", "'") for a in w.get("authorships") or [] if a.get("author")]

    def short(name: str) -> str:
        parts = name.split()
        return f"{parts[-1]}, " + " ".join(p[0] + "." for p in parts[:-1]) if len(parts) > 1 else name

    if not names:
        return f"{w.get('title', '')}. {journal}."
    who = short(names[0]) if len(names) == 1 else f"{', '.join(short(n) for n in names[:-1][:6])}{', ...' if len(names) > 7 else ''}, & {short(names[-1])}"
    return f"{who} ({w.get('publication_year')}). {w.get('title')}. {journal}."


def _year_said(date: str) -> str:
    from datetime import date as _date

    try:
        year = int(date[:4])
    except (TypeError, ValueError):
        return "近年"
    now = _date.today().year
    return "今年" if year == now else "去年" if year == now - 1 else f"{year}年"


ANGLE_NOTE = """
这期视频要回答的问题是：“{angle}”（选题时就是因为这个问题选的这篇）。每一句断言都必须正面回答这个问题：讲的就是它问的那件事，
用研究里回答这个问题的结论；论文里的其他发现（人群差异、次要结果、背景知识）一律不写进断言。"""

ON_TOPIC_PROMPT = """一条科普短视频要回答的问题是：“{angle}”。下面是几句候选的开头断言。逐句判断：它是不是在正面回答这个问题
（讲的是问题里那件事的答案，而不是同一篇论文里的别的发现或背景）？1 完全不是，5 正是。
{listing}
只返回 JSON 数组：[{{"index": 0, "answers": 5}}]"""


def _on_topic(lines: list[str], angle: str, task_id: str) -> list[int]:
    """How squarely each claim answers the topic's question (1-5); 0 for all when the judge does not answer (not
    checked is not on the topic)."""
    for _ in range(2):
        try:
            answer = workflow._request_json(ON_TOPIC_PROMPT.format(angle=angle, listing="\n".join(f"{i}. {x}" for i, x in enumerate(lines))),
                                            task_id=task_id, stage="academic-on-topic")
            got = {int(a.get("index")): int(a.get("answers") or 0) for a in answer if isinstance(a, dict)}
            if got:
                return [got.get(i, 0) for i in range(len(lines))]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"academic opening: on-topic check failed ({exc})")
    return [0] * len(lines)  # not checked is not on the topic (it let every claim through, audit 2026-12-04)


def _opening(facts: list[str], task_id: str, folder: Path, extra: list[str] | None = None, angle: str = "") -> str | None:
    """Eight claims at once, all read blind as claims; the best that is clear, natural and not dull (4/4/3: a claim
    rarely gets 5/5 from this reader, calibrated 2026-11-28 with the reference line at 5/5/5). With ``angle`` (the
    question the topic was picked for) only claims that answer it: "手机玩得越多，睡得越差吗" came out as "有钱没钱的人
    盯手机的时间差不多", another finding of the same paper; several runs went off the question like this (2026-12-04)."""
    notes = ANGLE_NOTE.format(angle=angle) if angle else ""
    for _ in range(3):
        try:
            lines = workflow._request_json(OPEN_PROMPT.format(reference=REFERENCE, territory=TERRITORY_RULE, facts=json.dumps(facts, ensure_ascii=False)) + notes,
                                           task_id=task_id, stage="academic-opening")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"academic opening: no answer ({exc})")
            continue
        lines = [str(x).strip() for x in lines if isinstance(x, str) and x.strip()][:8] if isinstance(lines, list) else []
        hand = set(extra or [])
        lines = list(dict.fromkeys([*(extra or []), *lines]))  # claims written by hand for this paper (claims.txt) are read too
        extra = []
        # one firm sentence: no hedging, no cause words (the prompt forbids them; the filter let "让/使/原因" through),
        # no question, no second sentence (audit 2026-12-04)
        lines = [x for x in lines if not re.search(r"可能|或许|也许|导致|让|使得|使人|原因|[？?]|[。！!].", x)
                 and len(re.findall(r"[一-鿿]", x)) <= 20
                 and len(re.findall(r"[，,、；;]", x)) <= 1]   # two short clauses at most: three is too many for a title (2026-12-18)
        if not lines:
            continue
        if angle:  # off-topic claims out before the reader sees them
            fit = _on_topic(lines, angle, task_id)
            for line, f in zip(lines, fit):
                if f < 4:
                    logger.info(f"academic opening off the topic ({f}/5, “{angle}”): {line}")
            lines = [x for x, f in zip(lines, fit) if f >= 4]
            if not lines:
                notes = ANGLE_NOTE.format(angle=angle) + "\n上一批断言都没有回答这个问题，重写。"
                continue
        verdicts = opening.read_blind(lines, f"acad-{task_id[:8]}", folder, statements=True) or []
        scored = []
        for line, v in zip(lines, verdicts):
            c, n, h = (int(v.get(k) or 0) for k in ("clear", "natural", "hook"))
            logger.info(f"academic opening {c}/{n}/{h}: {line}")
            if c >= 4 and n >= 4 and h >= 3:
                scored.append((c + n + h, h, line))
        if scored:  # a hand-written claim (the title the user picked from the list, 2026-12-08) wins when it passes
            return max([x for x in scored if x[2] in hand] or scored)[2]
        notes = (ANGLE_NOTE.format(angle=angle) if angle else "") + "\n上一批都不合格，读者的意见：" + "；".join(
            f"“{x}”：{(v.get('why') or '')[:60]}" for x, v in zip(lines, verdicts))
    return None


SAYS = re.compile(r"^(?:所以|因此)?(?:研究者|研究人员|作者|研究团队|他们)(?:们)?认为[，,：:]?")
CAVEAT = re.compile(r"还不能证明|只能说明|不能证明|证明不了|因果|反过来|反向|也可能是")


def _auto_settings() -> dict:
    from app.services import auto_video  # late: auto_video's own imports reach this module
    return auto_video.settings()


def _brand() -> str:
    return str(_auto_settings().get("brand") or BRAND)


def closing_line(task_id: str) -> str:
    """The sentence a video ends on, "" = the opening claim again (how it was until 2026-12-16). Since
    2026-12-16 the last line asks viewers what they want to see next, in the comments. config [auto_video] journal_closing_lines: several
    wordings, one per video (picked by the task id, so a re-run says the same)."""
    lines = [str(x).strip().rstrip("。") for x in (_auto_settings().get("journal_closing_lines") or []) if str(x).strip()]
    if not lines:
        return ""
    return lines[int(hashlib.md5(task_id.encode()).hexdigest(), 16) % len(lines)]


def _trim_ending(scenes: list[dict], claim: str) -> list[dict]:
    """The last three shots without the filler at the end (2026-12-01): "研究者认为，X" said as
    X, and a caveat longer than ten characters left out. Four of five scripts failed on these two and the video fell
    back to the classic style (2026-12-03), although the prompt itself asks for the authors' conclusion."""
    gone = []
    for scene in scenes[-3:]:
        kept = []
        for part in re.findall(r"[^。！？!?]+[。！？!?]?", scene["voice_text"]):
            text = part.strip()
            if not text:
                continue
            if claim and claim in text:
                kept.append(text)
                continue
            text = SAYS.sub("", text)
            if CAVEAT.search(text) and len(re.findall(r"[一-鿿]", text)) > 10:
                continue
            kept.append(text)
        if kept:
            scene["voice_text"] = "".join(kept)
        else:  # the whole shot was a caveat (it stayed as it was, audit 2026-12-04): the shot goes
            gone.append(id(scene))
    return [x for i, x in enumerate(scenes) if id(x) not in gone or i in (0, len(scenes) - 1)]


def _caveat_left(scenes: list[dict], claim: str = "") -> bool:
    """A caveat sentence longer than ten characters still in the last three shots (the claim itself is none: a claim
    with "反过来" in it failed every script, audit 2026-12-05)."""
    bare = re.sub(r"[，,、]", "", claim)
    for scene in scenes[-3:]:
        for part in re.findall(r"[^。！？!?]+", scene["voice_text"]):
            if bare and bare in re.sub(r"[，,、]", "", part):
                continue
            if (CAVEAT.search(part) or SAYS.search(part.strip())) and len(re.findall(r"[一-鿿]", part)) > 10:
                return True
    return False


def _hard_problem(scenes: list[dict], first: str, allowed: set[str], highlight: str, closing: str = "") -> str:
    """What breaks the agreed shape, "" when nothing: run on the first draft and again after the reader's rewrites
    (those were taken unchecked, audit 2026-12-04)."""
    claim = first.rstrip("。！")
    full = "".join(s["voice_text"] for s in scenes)
    said = len(re.findall(r"[一-鿿]", full))
    if not scenes[0]["voice_text"].startswith(claim):
        return f"第一个镜头必须以“{first}”开始"
    if closing and re.sub(r"[。！？\s]", "", scenes[-1]["voice_text"]) != re.sub(r"[。！？\s]", "", closing):
        return f"最后一个镜头的口播必须一字不差就是“{closing}。”，不加别的话"
    if not closing and not scenes[-1]["voice_text"].rstrip("。！").endswith(claim):
        return f"最后一个镜头必须以原样重复的“{first}”结尾"
    if _numbers(full) - allowed:
        return f"出现了 known_facts 里没有的数字 {sorted(_numbers(full) - allowed)}"
    if re.search(r"\d\.\d|R2|R²|\bp\s*[<=]", full):
        return "口播里不许出现小数、R2 和 p 值，要换成人话"
    if not highlight or highlight not in first:
        return "highlight 必须是第一句里的原文"
    if not 115 <= said <= 180:
        return f"长度 {said} 字，不在 130 到 170 字"
    if _caveat_left(scenes, claim):
        return "结尾不要“作者认为”和长免责，最多一句不超过 10 个字的“当然，这只是相关”"
    return ""


def _script(prompt: str, first: str, allowed: set[str], task_id: str, folder: Path, closing: str = "") -> dict | None:
    """The script that passes: starts and ends with the claim, no figure the facts lack, no decimals, and every line
    clear and natural in context (opening.read_script; the reader's own rewrites are tried once when lines fail)."""
    problem, best = "", None  # best: (lines still unclear, answer) of the attempts that passed every hard check
    for attempt in range(5):
        try:
            answer = workflow._request_json(prompt + (f"\n上一版不合格：{problem}，请重写。" if problem else ""),
                                            task_id=task_id, stage="academic-script")
        except Exception as exc:  # noqa: BLE001
            problem = f"没返回 JSON（{exc}）"
            continue
        scenes = [s for s in (answer.get("scenes") or []) if isinstance(s, dict) and str(s.get("voice_text") or "").strip()]
        if len(scenes) < 5:
            problem = "镜头太少"
            continue
        claim = first.rstrip("。！")
        scenes[0]["voice_text"] = scenes[0]["voice_text"].strip()
        scenes = _trim_ending(scenes, claim)
        highlight = str(answer.get("highlight") or "")
        problem = _hard_problem(scenes, first, allowed, highlight, closing)
        if problem:
            logger.info(f"academic script attempt {attempt}: {problem}")
            continue
        before_rewrite = None
        for round_ in range(2):  # the whole script read in order, as heard once
            lines = [s["voice_text"] for s in scenes]
            verdicts = opening.read_script(lines, f"acad-{task_id[:8]}", folder) or []
            if len(verdicts) < len(lines):  # no reading is no pass (it was taken as "all clear", audit 2026-12-04)
                bad = [(i, {"why": "读稿没有结果"}) for i in range(1, len(lines) - 1)]
                logger.info(f"academic script attempt {attempt}: the reader gave {len(verdicts)} verdicts for {len(lines)} lines")
                break
            # the line saying who did the study and where it came out is required: the reader frowned at its names every
            # time and its rewrites made the script too long (12-05: a picked paper fell back to the classic style)
            bad = [(i, v) for i, v in enumerate(verdicts[:len(lines)])
                   if (int(v.get("clear") or 0) < 4 or int(v.get("natural") or 0) < 4) and 0 < i < len(lines) - 1
                   and not re.search(r"《.+》|团队|大学|学院|研究所|研究中心", lines[i])]
            scenes = _trim_ending(scenes, claim)  # the reader's rewrites may have brought a caveat back
            again = _hard_problem(scenes, first, allowed, highlight, closing)
            if again:  # a rewrite broke the shape: back to the version before it, kept as a candidate (it was thrown
                # away, and with it every attempt, 2026-12-05)
                logger.info(f"academic script attempt {attempt}, read {round_}: after the reader's rewrites: {again}; the version before kept")
                if before_rewrite is not None and (best is None or before_rewrite[0] < best[0]):
                    best = before_rewrite
                break
            if not bad:
                answer["scenes"] = scenes
                return answer
            if best is None or len(bad) < best[0]:
                best = (len(bad), {**answer, "scenes": [dict(x) for x in scenes]})
            before_rewrite = (len(bad), {**answer, "scenes": [dict(x) for x in scenes]})
            fixed = 0
            for i, v in bad:  # the reader's rewrite, when it keeps every figure and the claim is not touched
                fix = str(v.get("fix") or "").strip()
                if fix and not (_numbers(fix) - allowed) and _numbers(fix) >= _numbers(lines[i]) and not re.search(r"\d\.\d", fix):
                    scenes[i]["voice_text"] = fix
                    fixed += 1
            logger.info(f"academic script attempt {attempt}, read {round_}: {len(bad)} lines unclear, {fixed} rewritten by the reader: "
                        + " | ".join(f"{lines[i]}（{str(v.get('why') or '')[:40]}）" for i, v in bad))
            if not fixed:
                break
        problem = "这些句子听一遍听不懂或不像人话，改成大白话：" + "；".join(
            f"“{scenes[i]['voice_text'] if i < len(scenes) else ''}”（{(v.get('why') or '')[:60]}）" for i, v in bad)
    # two lines the strict reader still frowns at (it finds new ones after its own rewrites) are better than the classic
    # style, which is no longer wanted: a sleep-and-phones paper fell back three times, 2026-12-03
    if best and best[0] <= 2:
        logger.info(f"academic script: taking the best attempt ({best[0]} line(s) not quite natural)")
        return best[1]
    return None


LOOKALIKE = 8.0  # mean grey difference under which two figures read as the same picture (a paper's figures 1 and 2: 1.8;
                 # different figures of the papers checked: 9 and more, 2026-12-04)


def lookalike(a: Path, b: Path) -> bool:
    from PIL import Image, ImageChops, ImageStat

    try:
        with Image.open(a) as x, Image.open(b) as y:
            return ImageStat.Stat(ImageChops.difference(x.convert("L").resize((96, 64)), y.convert("L").resize((96, 64)))).mean[0] < LOOKALIKE
    except OSError:
        return False


def distinct_pictures(folder: Path, names: list[str]) -> list[str]:
    """``names`` without the figures that look like one kept before them (three near-identical path diagrams in a row
    read as "every picture repeated", 2026-12-04)."""
    kept: list[str] = []
    for name in names:
        if not any(lookalike(folder / name, folder / k) for k in kept):
            kept.append(name)
    return kept


def spread_pictures(wanted: list[str], available: list[str]) -> list[str]:
    """One picture per middle shot: the one asked for while it is new and not the previous shot's, else the next one not
    shown yet, and once all were shown the least used that is not the previous shot's. Four of six shots showed one
    figure of four and that passed unnoticed (2026-12-04)."""
    used = {p: 0 for p in available}
    out: list[str] = []
    for want in wanted:
        last = out[-1] if out else None
        if want in used and used[want] == 0 and want != last:
            pick = want
        else:
            fresh = [p for p in available if used[p] == 0 and p != last]
            pick = fresh[0] if fresh else min((p for p in available if p != last), key=lambda p: used[p], default=last or available[0])
        used[pick] = used.get(pick, 0) + 1
        out.append(pick)
    return out


PASSAGE_PROMPT = """下面是一篇英文论文的正文（按页标了页码），和一条中文短视频中间几个镜头的口播。给每个镜头从论文原文里找一句最能支撑它的英文原话：
必须一字不差地照抄论文里连续的 8 到 25 个英文单词（不改大小写、不加省略号、不跨段落），优先方法、结果和讨论部分里带具体数字或结论的句子；
每句原话要来自不同的段落，摘要里最多用一句（同一段的几句截出来是几乎一样的画面）；
找不到能支撑这句口播的原话就写空字符串。
不要选提到 Hong Kong、Taiwan、Macau、Tibet 的句子（画面上不能把它们和国家并列）。
口播：
{lines}

论文正文：
{text}

只返回 JSON 数组：[{{"index": 0, "quote": "……"}}]"""


def passage_pictures(root: Path, lines: list[str], task_id: str) -> dict[int, str]:
    """For the middle shots, the paper's own passage behind what is said, cut from the PDF with the sentence marked in
    yellow (2026-12-04, about a paper whose four figures were near copies, so the same two showed again and again): {line index:
    picture name in images/ and public/}. Lines without a quote found verbatim keep a figure."""
    import fitz
    from PIL import Image, ImageDraw

    from app.services import douyin

    pdf = root / "paper.pdf"
    if not pdf.is_file():
        return {}
    doc = fitz.open(pdf)
    text = "\n".join(f"[第{i + 1}页] " + page.get_text()[:5000] for i, page in enumerate(doc) if i < 10)[:30000]
    try:
        answer = workflow._request_json(PASSAGE_PROMPT.format(lines="\n".join(f"{i}. {x}" for i, x in enumerate(lines)), text=text),
                                        task_id=task_id, stage="academic-passages")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"academic passages: no answer ({exc})")
        return {}
    out: dict[int, str] = {}
    cuts: list[tuple[int, object]] = []  # (page, clip) of the pictures made
    for item in answer if isinstance(answer, list) else []:
        try:
            index, quote = int(item.get("index")), " ".join(str(item.get("quote") or "").split())
        except (TypeError, ValueError, AttributeError):
            continue
        if not 0 <= index < len(lines) or len(quote.split()) < 6:
            continue
        if douyin.territory_names(quote):  # never on screen beside countries (douyin.territory_problems): the line keeps a figure
            logger.info(f"academic passage for line {index}: names {sorted(douyin.territory_names(quote))}; not used")
            continue
        for number, page in enumerate(doc):
            hits = page.search_for(quote)
            if not hits:  # a line break or hyphen inside: the quote's first and last words found on the page
                words = quote.split()
                head, tail = page.search_for(" ".join(words[:5])), page.search_for(" ".join(words[-4:]))
                hits = [r for r in head[:1] + tail[:1]] if head and tail and tail[0].y0 >= head[0].y0 - 2 else []
                if hits:
                    hits = [fitz.Rect(min(r.x0 for r in hits), hits[0].y0, max(r.x1 for r in hits), hits[-1].y1)]
            if not hits:
                continue
            block = next((fitz.Rect(b[:4]) for b in page.get_text("blocks") if fitz.Rect(b[:4]).intersects(hits[0])), hits[0])
            marked = fitz.Rect(hits[0])
            for r in page.search_for(quote) or hits:
                marked |= r
            # the column of the paragraph, a few lines above and below the marked sentence: the sentence large enough to
            # read, not a whole abstract in small print (2026-12-04)
            width = block.width + 28
            height = max(marked.height + 70, width / 1.5)
            mid = (marked.y0 + marked.y1) / 2
            # inside the page's printed text: near the foot of a page the cut took a third of blank paper (2026-12-04)
            text = fitz.Rect()
            for b_ in page.get_text("blocks"):
                text |= fitz.Rect(b_[:4])
            top, bottom = mid - height / 2, mid + height / 2
            if bottom > text.y1 + 10:
                top, bottom = top - (bottom - text.y1 - 10), text.y1 + 10
            if top < text.y0 - 10:
                top, bottom = text.y0 - 10, min(text.y1 + 10, bottom + (text.y0 - 10 - top))
            clip = fitz.Rect(block.x0 - 14, top, block.x1 + 14, bottom) & page.rect
            same = [c for n, c in cuts if n == number and (c & clip).height > 0.4 * min(c.height, clip.height)]
            if douyin.territory_names(page.get_text("text", clip=clip)):  # the lines around the sentence are on screen too
                logger.info(f"academic passage for line {index}: page {number + 1}: a territory is named around it; not used")
                break
            if same:  # mostly the lines of a shot before (three cuts of one abstract, 2026-12-05): this line keeps a figure
                logger.info(f"academic passage for line {index}: page {number + 1} overlaps an earlier cut; not used")
                break
            cuts.append((number, clip))
            zoom = 3
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip)
            name = f"scene_text{index + 1}.png"  # by line: a repeated index overwrote another shot's picture
            path = root / "images" / name
            pix.save(path)
            with Image.open(path) as im:
                im = im.convert("RGBA")
                mark = Image.new("RGBA", im.size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(mark)
                for r in page.search_for(quote, clip=clip) or hits:
                    draw.rectangle([(r.x0 - clip.x0) * zoom - 2, (r.y0 - clip.y0) * zoom - 1, (r.x1 - clip.x0) * zoom + 2,
                                    (r.y1 - clip.y0) * zoom + 1], fill=(255, 214, 0, 110))
                Image.alpha_composite(im, mark).convert("RGB").save(path)
            shutil.copy2(path, root / "public" / name)
            out[index] = name
            logger.info(f"academic passage for line {index}: page {number + 1}: {quote[:60]}")
            break
    return out


def clean_pictures(folder: Path, names: list[str]) -> list[str]:
    """``names`` without the pictures that print Hong Kong, Taiwan, Macau or Tibet as an entry (a forest plot's list of
    "countries" on screen got a video cut to friends-only on Douyin, 2026-12-13; such a video should still be posted, just without the problem).
    All of them when none is clean: the shots need a picture, and the posting check then holds the video for repair."""
    from app.services import douyin

    kept = [n for n in names if not douyin.picture_territories(folder / n)]
    for n in names:
        if n not in kept:
            logger.info(f"academic: {n} names a territory beside countries; not shown")
    return kept or names


def fix_territory(root: Path) -> bool:
    """A made video's plan mended for douyin.territory_problems: every shot whose picture names a territory gets a
    clean one (a passage or figure not shown yet, else the least shown clean one that is not its neighbour's), and the
    words are put right (N个国家和地区). True when the plan changed: voice and render again (scripts/revoice.py does)."""
    from app.services import douyin

    plan = json.loads((root / "plan.json").read_text("utf-8"))
    images = root / "images"
    scenes = plan.get("scenes") or []
    now = [str((x.get("data") or {}).get("image") or "") for x in scenes]
    bad = {n for n in set(now) if n and douyin.picture_territories(images / n)}
    have = sorted(q.name for q in images.glob("scene_*.png") if re.fullmatch(r"scene_(?:text\d+|fig\d+|page)\.png", q.name))
    have = [x for x in have if x.startswith("scene_text")] + [x for x in have if x.startswith("scene_fig")] + [x for x in have if x == "scene_page.png"]
    clean = [n for n in have if n not in bad and not douyin.picture_territories(images / n)]
    for i, name in enumerate(now):
        if name not in bad:
            continue
        near = {now[j] for j in (i - 1, i + 1) if 0 <= j < len(now)}
        fresh = [c for c in clean if c not in now and not any(lookalike(images / c, images / k) for k in now if k and k not in bad)]
        pick = fresh[0] if fresh else min((c for c in clean if c not in near), key=now.count, default=None)
        if pick is None:
            logger.warning(f"academic: {root.name} has no clean picture for shot {i + 1} ({name})")
            continue
        logger.info(f"academic: {root.name} shot {i + 1}: {name} names a territory; {pick} shown instead")
        scenes[i].setdefault("data", {})["image"] = pick
        now[i] = pick
    fixed = douyin.territory_reworded(plan, bool(bad or douyin.paper_territories(root)))
    if fixed == json.loads((root / "plan.json").read_text("utf-8")):
        return False
    motion_video._write(root / "plan.json", fixed)
    if (root / "voiceover.json").is_file():
        motion_video._write(root / "voiceover.json", douyin.territory_reworded(json.loads((root / "voiceover.json").read_text("utf-8")), True))
    (root / "territory_check.json").unlink(missing_ok=True)
    return True


def respread(root: Path, plan: dict) -> bool:
    """The middle shots' pictures of a made plan spread again (look-alikes counted as one); True when one changed."""
    pub = root / "public"
    have = sorted(q.name for q in pub.glob("scene_*.png"))
    have = [x for x in have if x == "scene_page.png"] + [x for x in have if x != "scene_page.png"]
    shown = clean_pictures(pub, distinct_pictures(pub, have))
    alike = {name: next((k for k in shown if lookalike(pub / name, pub / k)), name) for name in have}
    middle = (plan.get("scenes") or [])[1:-1]
    now = [str((x.get("data") or {}).get("image") or "") for x in middle]
    new = spread_pictures([alike.get(x, x) for x in now], shown)
    for x, img in zip(middle, new):
        x.setdefault("data", {})["image"] = img
    return new != now


def prepare(root: Path, task_id: str, cfg: dict) -> bool:
    """The academic version of the task's script and plan (see the module docstring); False: use the classic style."""
    meta = json.loads((root / "journal.json").read_text("utf-8"))
    data = json.loads((root / "input.json").read_text("utf-8"))
    facts = [str(f) for f in data.get("known_facts") or []]
    pdf = _pdf(meta["doi"], root)
    if pdf is None:
        logger.info(f"academic: no free PDF for {meta['doi']}; classic style")
        return False
    figs = paper_figures.extract(pdf, root / "figures")
    # no figures is no reason to stop: the shots show the paper's own passages (2026-12-04: reading
    # through the article itself is enough)
    logger.info(f"academic: {len(figs)} figure(s) in the PDF")
    from app.services import douyin

    # a figure that lists Hong Kong, Taiwan, Macau or Tibet beside countries is never shown (Douyin cut such a video to
    # friends-only, 2026-12-13): left out here, so the script is not offered it; with none left the shots read the
    # paper's passages, as for a paper without figures
    named = {f["file"]: douyin.picture_territories(root / "figures" / f["file"]) for f in figs}
    for f in figs:
        if named[f["file"]]:
            logger.info(f"academic: {f['label']} names {sorted(named[f['file']])} beside countries; left out")
    figs = [f for f in figs if not named[f["file"]]]
    listed = bool(douyin.paper_territories(root)) or any(named.values())  # the sample is "N个国家和地区" in every line
    images = root / "images"
    images.mkdir(exist_ok=True)
    shutil.copy(root / "figures" / "page_1_top.png", images / "scene_page.png")
    pictures = {"page": "scene_page.png"}
    for i, f in enumerate(figs[:8], 1):
        pictures[f"fig{i}"] = f"scene_fig{i}.png"
        shutil.copy(root / "figures" / f["file"], images / f"scene_fig{i}.png")
    listing = "\n".join(["- page：论文首页（标题、作者、摘要）"] + [f"- fig{i}：{f['label']} {f['caption'][:300]}" for i, f in enumerate(figs[:8], 1)])
    w = _work(meta["doi"])
    citation = _citation(w, meta.get("journal", ""))
    ships = [a for a in w.get("authorships") or [] if a.get("author")]
    first_author = ships[0]["author"]["display_name"] if ships else ""
    institution = ""
    if ships:  # what the paper itself prints (OpenAlex listed ANU before UNSW for O'Dea, whose paper says UNSW, 2026-11-29)
        printed = (ships[0].get("raw_affiliation_strings") or [""])[0]
        names = [i.get("display_name", "") for i in ships[0].get("institutions") or []]
        institution = printed or (names[0] if names else "")
    review = root / "review"
    review.mkdir(exist_ok=True)

    claims = root / "claims.txt"  # optional: candidate opening claims written by hand for this paper
    angle = (root / "angle.txt").read_text("utf-8").strip() if (root / "angle.txt").is_file() else ""
    first = _opening(facts, task_id, review, [x.strip() for x in claims.read_text("utf-8").splitlines() if x.strip()] if claims.is_file() else None,
                     angle=angle)
    if not first:
        logger.info("academic: no opening claim passed the blind read; classic style")
        return False
    first = douyin.territory_wording(first if first.endswith(("。", "！")) else first + "。", listed)
    info = {"期刊": meta.get("journal"), "期刊中文名": meta.get("journal_zh"), "发表日期": meta.get("date"), "第一作者": first_author,
            "第一作者署名单位（论文原文）": institution, "研究设计": meta.get("study")}  # "局限" left out: the script ended on it every time (2026-12-03)
    closing = closing_line(task_id)
    closing_rule = (f"最后一句（最后一个镜头的全部口播）一字不差地用这句：“{closing}。”前面的内容讲完就接它，不要再重复第一句。"
                    if closing else "最后一句一字不差地重复第一句。")
    prompt = SCRIPT_PROMPT.format(brand=_brand(), opening=first, closing_rule=closing_rule, territory=TERRITORY_RULE, year_said=_year_said(meta.get("date", "")),
                                  info=json.dumps(info, ensure_ascii=False), facts=json.dumps(facts, ensure_ascii=False, indent=1),
                                  listing=listing)
    # the figures of what the script was given: the facts, and the study's design and limits shown to it in ``info``
    # (653 adults stood in the design only: five scripts failed on it and the video fell back to the classic style,
    # 2026-12-03)
    shown = " ".join(str(meta.get(k) or "") for k in ("date", "study", "limitations"))
    answer = _script(prompt, first, _allowed(facts, shown), task_id, review, closing)
    if not answer:
        logger.info("academic: no script passed the checks; classic style")
        return False

    hook = first.rstrip("。！")
    plan_scenes = []
    for sc in answer["scenes"]:  # the safety net behind the prompt's rule, before anything is voiced
        sc["voice_text"] = douyin.territory_wording(str(sc["voice_text"]), listed)
    answer["description"] = douyin.territory_wording(str(answer.get("description") or ""), listed)
    answer["highlight"] = douyin.territory_wording(str(answer.get("highlight") or ""), False)
    middle = answer["scenes"][1:-1]
    shown = clean_pictures(images, distinct_pictures(images, list(pictures.values())))
    alike = {name: next((k for k in shown if lookalike(images / name, images / k)), name) for name in pictures.values()}
    # the paper's own sentence behind each line, marked in yellow (2026-12-04); a passage shown
    # once, the other lines keep the figures, spread
    (root / "public").mkdir(exist_ok=True)
    passages = passage_pictures(root, [str(sc.get("voice_text") or "") for sc in middle], task_id)
    kept: list[str] = []
    for i in sorted(passages):
        if any(lookalike(images / passages[i], images / k) for k in kept):
            del passages[i]
        else:
            kept.append(passages[i])
    figures = iter(spread_pictures([alike.get(pictures.get(str(sc.get("image") or ""), ""), "")
                                    for i, sc in enumerate(middle) if i not in passages], shown))
    spread = {i + 2: passages.get(i) or next(figures) for i in range(len(middle))}
    for n, sc in enumerate(answer["scenes"], 1):
        card = n in (1, len(answer["scenes"]))  # title cards first and last only (a middle "card" became one, audit 2026-12-04)
        # the claim keeps its commas in the voice too: read in one breath, "妈妈对娃一凶娃就秒听话" ran together and
        # was hard to follow (2026-12-18)
        plan_scenes.append({
            "scene_id": n, "voice_text": sc["voice_text"].strip(), "type": "paper" if card else "figure",
            "headline": hook if card else "", "text": "", "icon": "", "sd_prompt": "", "photo_query": "",
            "data": ({"mode": "hook", "academic": True, "citation": citation, "highlight": answer["highlight"]} if card
                     else {"image": spread[n], "brand": _brand(), "label": "文章简介"}),
            "source": "", "fact_ids": []})
    full = "".join(s["voice_text"] for s in plan_scenes)
    description = re.sub(r"^(?:发布)?简介[:：]\s*", "", str(answer.get("description") or hook).strip())
    hashtags = [str(t).strip("# ") for t in answer.get("hashtags") or [] if str(t).strip("# ")][:5]
    vo = {"opening_hook": plan_scenes[0]["voice_text"], "full_voiceover": full, "title": hook, "cover_text": hook[:20],
          "description": description, "hashtags": hashtags, "measured_seconds": 0, "polished": True, "opening_by": "academic"}
    (root / "style.txt").write_text("academic", "utf-8")
    motion_video._write(root / "voiceover.json", vo)
    motion_video._write(root / "plan.json", {**{k: vo[k] for k in ("title", "cover_text", "description", "hashtags", "full_voiceover")},
                                             "visual_style": "", "cover_scene": 1, "scenes": plan_scenes})
    motion_video._write(root / "opening.json", {"chosen": {"opening": hook, "title": hook}, "by": "academic: claims read blind (4/4/3)"})
    logger.info(f"academic script ready ({len(re.findall(r'[一-鿿]', full))} chars, {len(plan_scenes)} shots): {hook}")
    return True
