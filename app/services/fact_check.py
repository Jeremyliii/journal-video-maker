"""Check the figures in a topic brief against Wikipedia before they reach the script.

The brief's known_facts come from the LLM's memory; checking them with the same LLM
would only repeat its mistakes. Here every fact that contains a figure has to be found
in an outside text: the LLM suggests search terms, Wikipedia (en/nl/de/fr/zh, free and
keyless) supplies pages, plain code finds passages whose figures match the fact's
values (unit and scale converted, e.g. 92.8万 = 928,000 = 928.000), and the LLM only
judges whether such a passage says the same thing (metric, place, year).

A supported fact keeps its figure and gets its source appended; an unsupported one is
rewritten without figures, and so are rough_copy and core_conclusion, which the
voiceover prompt also reads. Facts the user gave in the order are kept as they are.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import requests
from loguru import logger

from app.models.storyboard import StoryboardInput
from app.services import storyboard_workflow as workflow

LANGS = ("en", "nl", "de", "fr", "zh")
# Wikimedia allows 10 requests a minute without contact details in the User-Agent and
# 200 with them (https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits);
# [auto_video] wikipedia_user_agent can add the operator's own contact.
USER_AGENT = "MoneyPrinterTurbo-fact-check/1.0 (https://github.com/harry0703/MoneyPrinterTurbo; personal use)"
PAUSE = 0.4  # seconds between requests, well under the limit
FACT_ID = re.compile(r"^F\d+[：:]\s*")
YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
TOLERANCE = 0.015  # rounding between sources, e.g. 92.8万 vs 928,300; 92万 still matches 92.8万
WINDOW = 300  # characters around a matching figure that count as one passage

# Scale words after a number, in the languages searched (lower-case).
SCALES = {
    "万": 1e4, "亿": 1e8, "千": 1e3, "百万": 1e6,
    "thousand": 1e3, "duizend": 1e3, "tausend": 1e3, "mille": 1e3,
    "million": 1e6, "millions": 1e6, "miljoen": 1e6, "mln": 1e6, "mio": 1e6, "millionen": 1e6,
    "billion": 1e9, "billions": 1e9, "miljard": 1e9, "mld": 1e9, "milliard": 1e9, "milliarden": 1e9,
    "milliarde": 1e9, "milliards": 1e9,
}
PERCENT = ("%", "％", "percent", "per cent", "pour cent")
NUMBER = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[ ,.  ]\d{3})+(?![\d])|\d+(?:[.,]\d+)?)\s*"
    r"(%|％|百万|万|亿|千|[a-zA-Zé]+(?: cent)?)?",
)


def plain(fact: str) -> str:
    return FACT_ID.sub("", str(fact)).strip()


def _value(digits: str, unit: str | None) -> tuple[float, bool] | None:
    """(absolute value, is a percentage), or None for a bare year."""
    raw = digits.replace(" ", " ").replace(" ", " ")
    if re.fullmatch(r"\d{1,3}(?:[ ,.]\d{3})+", raw):  # 928,000 / 928.000 / 928 000
        number = float(re.sub(r"[ ,.]", "", raw))
    else:
        number = float(raw.replace(",", "."))  # 92,8 is a decimal comma
    unit = (unit or "").lower().strip()
    if unit in PERCENT or unit.startswith(("procent", "prozent")):
        return number, True
    scale = SCALES.get(unit, 1.0)
    if scale == 1.0 and raw.isdigit() and 1900 <= number <= 2100:
        return None  # years are checked separately
    return number * scale, False


def _figures(text: str) -> list[tuple[str, tuple[float, bool]]]:
    out = []
    for match in NUMBER.finditer(text or ""):
        value = _value(match.group(1), match.group(2))
        if value is not None:
            out.append((match.group(0).strip(), value))
    return out


def figures(text: str) -> list[tuple[float, bool]]:
    return [value for _, value in _figures(text)]


def _matches(a: tuple[float, bool], b: tuple[float, bool]) -> bool:
    return a[1] == b[1] and a[0] > 0 and abs(a[0] - b[0]) / a[0] <= TOLERANCE


def unsourced(text: str, facts: list[str]) -> list[str]:
    """Figures in ``text`` that no fact backs. Single digits without a unit are left
    alone: in a script they are mostly counting words ("3个原因", "两把锁")."""
    allowed = [value for fact in facts for value in figures(plain(fact))]
    stray = []
    for shown, value in _figures(text):
        if not value[1] and value[0] < 10 and shown.rstrip("。，,.！？ ").isdigit():
            continue
        if not any(_matches(value, a) for a in allowed) and shown not in stray:
            stray.append(shown)
    return stray


# --------------------------------------------------------------------- Wikipedia


class Wikipedia:
    """Search and full-text fetch, with the pages cached for one check."""

    def __init__(self, user_agent: str | None = None) -> None:
        self.pages: dict[tuple[str, str], dict | None] = {}
        self.errors = 0
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent or USER_AGENT
        self.last = 0.0

    def _get(self, lang: str, params: dict) -> dict:
        for attempt in range(3):
            time.sleep(max(0.0, self.last + PAUSE - time.monotonic()))
            response = self.session.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"format": "json", "formatversion": 2, **params},
                timeout=20,
            )
            self.last = time.monotonic()
            if response.status_code in (429, 503) and attempt < 2:
                try:
                    wait = float(response.headers.get("Retry-After") or 5)
                except ValueError:
                    wait = 5.0
                logger.info(f"wikipedia asked to wait {wait:.0f}s")
                time.sleep(min(wait, 60.0))
                continue
            response.raise_for_status()
            return response.json()
        raise requests.HTTPError("unreachable")  # the loop returns or raises

    def search(self, lang: str, query: str, limit: int = 3) -> list[dict]:
        try:
            hits = self._get(lang, {"action": "query", "list": "search", "srsearch": query, "srlimit": limit})
        except (requests.RequestException, ValueError) as exc:
            self.errors += 1
            logger.warning(f"wikipedia search failed ({lang}: {query!r}): {exc}")
            return []
        pages = []
        for hit in hits.get("query", {}).get("search", []):
            page = self.page(lang, hit["title"])
            if page:
                pages.append(page)
        return pages

    def page(self, lang: str, title: str) -> dict | None:
        key = (lang, title)
        if key not in self.pages:
            try:
                data = self._get(lang, {"action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "redirects": 1})
                found = [p for p in data.get("query", {}).get("pages", []) if p.get("extract")]
                self.pages[key] = found and {
                    "title": found[0]["title"],
                    "url": f"https://{lang}.wikipedia.org/wiki/{found[0]['title'].replace(' ', '_')}",
                    "text": found[0]["extract"],
                } or None
            except (requests.RequestException, ValueError) as exc:
                self.errors += 1
                logger.warning(f"wikipedia page failed ({lang}: {title!r}): {exc}")
                self.pages[key] = None
        return self.pages[key]


def passages(fact: str, pages: list[dict], limit: int = 4) -> list[dict]:
    """At most one passage per page that holds every figure and year of the fact."""
    wanted = figures(fact)
    years = set(YEAR.findall(fact))
    found = []
    for page in pages:
        text = page["text"]
        for match in NUMBER.finditer(text):
            value = _value(match.group(1), match.group(2))
            if value is None or not any(_matches(w, value) for w in wanted):
                continue
            window = text[max(0, match.start() - WINDOW): match.end() + WINDOW].replace("\n", " ")
            near = figures(window)
            if all(any(_matches(w, v) for v in near) for w in wanted) and years <= set(YEAR.findall(window)):
                found.append({"title": page["title"], "url": page["url"], "text": window})
                break
        if len(found) >= limit:
            break
    return found


# ------------------------------------------------------------------------- check


def _as_in(fact: str, passage: str) -> bool:
    """Every figure of ``fact`` is written in ``passage`` (same value, no rounding)."""
    wanted, there = figures(fact), figures(passage)
    return bool(wanted) and all(any(w[1] == p[1] and abs(w[0] - p[0]) <= 1e-6 * max(1.0, w[0]) for p in there) for w in wanted)


def _int(value, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _ask(prompt: str, task_id: str):
    """The LLM's JSON answer, or None: a failed step must not stop the video, the
    facts it could not confirm simply lose their figures."""
    try:
        return workflow._request_json(prompt, task_id=task_id, stage="facts")
    except Exception as exc:
        logger.warning(f"fact check LLM step failed: {type(exc).__name__}: {exc}")
        return None


def check_brief(
    data: StoryboardInput, *, task_id: str, trusted: set[str] = frozenset(), user_agent: str | None = None
) -> tuple[StoryboardInput, dict]:
    """The brief with every figure either sourced on Wikipedia or removed, plus a report."""
    facts = [plain(f) for f in data.known_facts]
    numeric = [i for i, fact in enumerate(facts) if fact not in trusted and figures(fact)]
    wiki = Wikipedia(user_agent)

    plan = _ask(_query_prompt(data.topic, [facts[i] for i in numeric]), task_id) if numeric else []
    queries = {}
    for item in plan if isinstance(plan, list) else []:
        if isinstance(item, dict) and isinstance(item.get("queries"), list):
            queries[_int(item.get("index"))] = item["queries"]
    candidates: dict[int, list[dict]] = {}
    for n, i in enumerate(numeric):
        pages: list[dict] = []
        for query in queries.get(n, [])[:3]:
            lang, q = str((query or {}).get("lang") or "en"), str((query or {}).get("q") or "").strip()
            if lang in LANGS and q:
                pages += [p for p in wiki.search(lang, q) if p not in pages]
        found = passages(facts[i], pages)
        if found:
            candidates[i] = found

    sourced: dict[int, dict] = {}
    if candidates:
        verdicts = _ask(_judge_prompt(facts, candidates), task_id)
        for item in verdicts if isinstance(verdicts, list) else []:
            if isinstance(item, dict) and item.get("supported") is True:
                i, best = _int(item.get("index")), _int(item.get("passage"), 0)
                if i in candidates and 0 <= best < len(candidates[i]):
                    passage = candidates[i][best]
                    sourced[i] = {**passage, "reason": str(item.get("reason") or ""), "fact": facts[i]}
                    corrected = plain(item.get("corrected") or "")
                    if corrected and _as_in(corrected, passage["text"]):
                        sourced[i]["fact"] = corrected  # the source's own figures, not the brief's rounding

    original = list(facts)
    for i, source in sourced.items():
        facts[i] = source["fact"]
    allowed = [facts[i] for i in range(len(facts)) if i not in numeric or i in sourced]
    unsupported = [i for i in numeric if i not in sourced]
    rough, conclusion = data.rough_copy, data.core_conclusion
    rewrites: dict[int, str] = {}
    if unsupported or unsourced(rough + "\n" + conclusion, allowed):
        answer = _ask(_rewrite_prompt([facts[i] for i in unsupported], allowed, rough, conclusion), task_id)
        answer = answer if isinstance(answer, dict) else {}
        new_facts = answer.get("facts") if isinstance(answer.get("facts"), list) else []
        for n, i in enumerate(unsupported):
            text = plain(new_facts[n]) if n < len(new_facts) else ""
            rewrites[i] = text if text and not figures(text) else ""
        rough = str(answer.get("rough_copy") or "")
        conclusion = str(answer.get("core_conclusion") or "")
        if not rough or unsourced(rough, allowed):
            rough = data.topic
        if not conclusion or unsourced(conclusion, allowed):
            conclusion = data.topic

    checked, report = [], []
    for i, fact in enumerate(facts):
        if i in sourced:
            source = sourced[i]
            checked.append(f"{fact}（来源：维基百科《{source['title']}》）")
            report.append({"fact": fact, "original": original[i], "status": "sourced", "url": source["url"],
                           "passage": source["text"], "reason": source["reason"]})
        elif i in rewrites:
            if rewrites[i] and rewrites[i] not in checked:
                checked.append(rewrites[i])
            report.append({"fact": fact, "status": "figures_removed", "rewritten": rewrites[i]})
        else:
            checked.append(fact)
            report.append({"fact": fact, "status": "trusted" if fact in trusted else "no_figures"})
    checked = checked or [data.topic]
    logger.info(f"fact check: {len(sourced)} of {len(numeric)} facts with figures sourced on Wikipedia")
    new = data.model_copy(update={
        "known_facts": [f"F{index}：{fact}" for index, fact in enumerate(checked, 1)],
        "rough_copy": rough,
        "core_conclusion": conclusion,
    })
    return new, {"topic": data.topic, "wikipedia_errors": wiki.errors, "facts": report}


def summary(root: Path, script: str, facts: list[str]) -> str:
    """One line for the delivery message: what the check found, and figures in the
    final script that no fact backs. '' when no check ran."""
    path = root / "fact_check.json"
    if not path.is_file():
        return ""
    report = json.loads(path.read_text(encoding="utf-8"))
    sourced = sum(1 for f in report["facts"] if f["status"] == "sourced")
    removed = sum(1 for f in report["facts"] if f["status"] == "figures_removed")
    if any(f["status"] == "paper" for f in report["facts"]):  # journal video: facts from the paper itself
        line = "事实核对：所有数字都取自论文摘要和新闻稿原文" + (
            f"，{removed} 条原文里找不到的已去掉" if removed else "")
    elif sourced or removed:
        line = f"事实核对：{sourced} 条数字在维基百科找到出处，{removed} 条没找到、已去掉数字"
    else:
        line = "事实核对：资料里没有需要核对的数字"
    if report.get("wikipedia_errors"):
        line += f"（维基百科有 {report['wikipedia_errors']} 次请求失败）"
    stray = unsourced(script, facts)
    if stray:
        line += f"\n注意：口播里的 {'、'.join(stray[:5])} 没有出处，发布前请核实"
    return line


def sources_text(root: Path) -> str:
    """Plain-text list of what was checked, for the download folder."""
    report = json.loads((root / "fact_check.json").read_text(encoding="utf-8"))
    lines = [f"主题：{report['topic']}", ""]
    if report.get("source"):
        lines += [f"以下事实都取自这篇论文的摘要和新闻稿：{report['source']}", ""]
    for item in report["facts"]:
        if item["status"] == "paper":
            lines.append(f"✓ {item['fact']}")
        elif item["status"] == "sourced":
            lines.append(f"✓ {item['fact']}")
            if item.get("original") and item["original"] != item["fact"]:
                lines.append(f"  （AI 原来写的是：{item['original']}，已按原文改正）")
            lines += [f"  出处：{item['url']}", f"  原文：{item['passage'][:400]}", ""]
        elif item["status"] == "figures_removed":
            lines += [f"✗ {item['fact']}", f"  没找到出处，改成：{item['rewritten'] or '（删掉）'}", ""]
    return "\n".join(lines).strip() + "\n"


# ----------------------------------------------------------------------- prompts


def _query_prompt(topic: str, facts: list[str]) -> str:
    return f"""
你在帮短视频核实事实。下面每条事实都含有具体数字，请为每条写 2 到 3 个维基百科搜索词，
优先用最可能有这个统计数字的语言（荷兰的事写荷兰语或英语，德国的写德语或英语，欧盟整体写英语），
搜索词写主题词（例如 "fietsdiefstal Nederland"、"Ladenschlussgesetz"），不要把数字本身写进搜索词。
lang 只能是 en、nl、de、fr、zh。

主题：{topic}
事实（编号从 0 开始）：
{json.dumps(facts, ensure_ascii=False, indent=2)}

仅返回 JSON 数组，不要 Markdown：
[{{"index": 0, "queries": [{{"lang": "nl", "q": "..."}}, {{"lang": "en", "q": "..."}}]}}]
""".strip()


def _judge_prompt(facts: list[str], candidates: dict[int, list[dict]]) -> str:
    items = [{"index": i, "fact": facts[i], "passages": [p["text"] for p in found]} for i, found in candidates.items()]
    return f"""
你是事实核查员。每条事实下面有几段维基百科原文，原文里的数字已经和事实里的数字对上了。
请判断有没有一段原文真正支持这条事实：同一个指标、同一个国家或城市、同一年份、同样的口径
（例如“被偷的自行车数量”不能用“报案数量”来支持；全国的数字不能用一个城市的数字来支持；
原文说“约”“超过”，事实也不能说成确切数字）。只差四舍五入（例如事实写 64.1%、原文写 64%）算支持。
不确定就判 false。

支持时，在 corrected 里把这条事实按原文的数字和说法重写一遍（数字照原文写，例如原文 64% 就写 64%，
原文 928.000 就写 92.8万），出处写原文里的机构，原文没写机构就不要写机构。

{json.dumps(items, ensure_ascii=False, indent=2)}

每条事实返回一项，passage 是支持它的那段原文的编号（从 0 开始）。仅返回 JSON 数组，不要 Markdown：
[{{"index": 0, "supported": true, "passage": 0, "corrected": "按原文重写的事实", "reason": "一句话"}}]
""".strip()


def _rewrite_prompt(unsupported: list[str], allowed: list[str], rough_copy: str, core_conclusion: str) -> str:
    return f"""
你在帮短视频去掉没有出处的数字。

1. facts：下面每条事实的数字都没找到可靠出处。把每条改写成不含任何具体数字、年份和百分比的定性说法，
   意思不要说大（例如“2023年约92.8万辆自行车被偷”改成“每年都有大量自行车被偷”）；
   改不出站得住的说法、或者去掉数字后没有信息量（例如“荷兰人口不少”），就写空字符串；
   也不要保留“荷兰统计局：”这类出处，因为数字已经不在了。返回的数组和输入等长、顺序相同。
2. rough_copy 和 core_conclusion：意思和长度尽量不变，但其中的数字只能是“可用事实”里出现过的，
   其他数字一律改成定性说法。

没有出处的事实：
{json.dumps(unsupported, ensure_ascii=False, indent=2)}

可用事实（这里的数字可以保留）：
{json.dumps(allowed, ensure_ascii=False, indent=2)}

rough_copy：{rough_copy}
core_conclusion：{core_conclusion}

仅返回 JSON 对象，不要 Markdown：
{{"facts": ["..."], "rough_copy": "...", "core_conclusion": "..."}}
""".strip()
