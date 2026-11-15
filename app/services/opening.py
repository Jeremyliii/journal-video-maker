"""The title and the opening question of a Chinese video, written and tested on their own
(an opening such as "新婚时，真是沟通不好才容易离婚吗？" could not be understood even on a third reading).

The script writer was asked for a hook under two dozen rules at once and squeezed the sentence until it broke.
So the first line is no longer taken from that draft:

1. write   Claude (opus) reads the finished script, says in one plain statement what the video is asking, and
           writes six openings + titles as whole everyday sentences.
2. read    GPT (else Claude) gets the six sentences alone, with no script and no topic: is each a sound sentence,
           and what is it asking, in its own words? A reader who has never seen the paper is the viewer.
3. match   Claude compares each restatement with what the video is really asking. The first candidate that is a
           sound sentence, was understood as meant and keeps the script's figures becomes the opening and title.

Nothing passing leaves the draft's line in place and says so in opening.json (douyin.voice_problems then holds
the video back from posting).
"""

from __future__ import annotations

import json
import re

from loguru import logger

from app.services import script_review

WRITE_PROMPT = """下面是一条中文科普短视频的完整口播稿。请重新写它的“开场第一句”和“标题”。

先想清楚：这条视频到底在回答观众的哪个问题？用一句大白话的陈述句写出来（core）。

然后写 6 组不同的开场句 + 标题。要求：
- 开场句是一句完整、通顺的大白话问句，就像你当面问朋友的一句话。主语、谓语齐全，一遍就能听懂在问什么。
- 不要“状语 + 逗号 + 问句”的拼接（坏例子：“新婚时，真是沟通不好才容易离婚吗？”——读不出谁在什么时候怎么了）。
  要把人和事说完整（好例子：“夫妻最后离婚，真的是因为不会沟通吗？”“两口子吵架少，婚姻就一定稳吗？”）。
- 不要省字、不要压缩成新闻标题、不要“才……吗”“竟……”这类绕的句式，不要生造词，不要两个单字动词挤在一起。
- 问的是这项研究答得上的核心问题，不夸大，不出现稿子里没有的数字；最好不带数字。
- 不能有歧义：一句话只能有一种读法。特别小心会被读成不吉利或另一件事的词
  （“送走孩子”会被读成孩子去世，“孩子离家”会被读成离家出走——要说成“孩子长大搬出去住”）。标题同样如此。
- 以“？”结尾，12 到 24 个字。
- 标题可以和开场句相同，也可以更短，但同样必须是一句完整通顺的话，不超过 22 个字。
- 6 组之间角度或说法要真的不同，按你认为的好坏从好到坏排列。

只返回 JSON：{{"core": "……", "candidates": [{{"opening": "……？", "title": "……"}}]}}

口播稿：
{script}"""

READ_PROMPT = """下面有几句话，每一句都是某条短视频的第一句。你没看过视频，也不知道它讲什么——请就把自己当成刷到它的普通观众，而且是个对语言很挑剔的人。

对每一句打分并回答：
- clear（1–5）：只听一遍、不回头，能不能马上明白它在问什么。要停一下想、要读第二遍才懂的，最多 3 分。
- natural（1–5）：像不像一个人当面问朋友时真会说出口的一句完整的话。压缩过的标题腔、省了主语、语序别扭、绕口、硬拼起来的，最多 3 分。
- asks：用你自己的话，把“它在问什么”说成一句完整的话。看不懂就写“看不懂”。
- other：这句话有没有第二种读法（歧义）？尤其留意会不会被理解成另一件事、不吉利的事或吓人的事。有就写出那种理解，没有就写空字符串。
  例如“父母送走最后一个孩子以后身体会变差吗？”——“送走”可以理解成孩子去世；“孩子离家会拖垮父母的身体吗？”——“离家”可以理解成离家出走。
  这两句都应该写出 other。
- why：任何一项低于 4 分时，一句话说哪里不对。

评分要严。下面这些句子都应该判为不合格（3 分或更低），请按这个标准来：
- “新婚时，真是沟通不好才容易离婚吗？”——开头只有一个时间状语，看不出说的是谁；“真是……才……吗”绕。
- “你常喝含咖啡因的咖啡，得痴呆的风险会更低吗？”——“喝含咖啡因的咖啡”拗口。
- “你第一口觉得苦的咖啡，后来为什么会爱上？”——把宾语提到前面，语序别扭。
- “你每天那杯咖啡越喝越胖，真怪糖吗？”——省字，读着别扭。
- “靠墙静蹲把血压练下来后，少练能保住吗？”——两段式，前半句交代、后半句才问。
- “咖啡热量涨近40%，最大推手不是糖？”——新闻标题的缩写，不是人话。
下面这些是合格的（4 分以上）：
- “靠墙静蹲能降血压吗？” “每天喝点小酒，真的对身体好吗？” “夫妻最后离婚，真的是因为不会沟通吗？” “常喝咖啡的人，得痴呆的风险会更低吗？”

只返回 JSON 数组，顺序和下面一致：[{{"n": 1, "clear": 5, "natural": 5, "asks": "……", "other": "", "why": ""}}]

{numbered}"""

MATCH_PROMPT = """一条短视频讲的是：{core}

下面是几位没看过视频的观众，各自读了一句开场白之后，复述的“它在问什么”。请判断：这条视频的主要内容，能不能正面回答这位观众以为的那个问题？
- 能回答（哪怕答案是“基本不会，只有某种情况例外”），就是 same: true。问得比视频宽一点、说法不同都没关系。
- 问的对象、因果方向和视频不一样，或者视频根本没讲、答不上，才是 false。“看不懂”是 false。

只返回 JSON 数组：[{{"n": 1, "same": true}}]

{numbered}"""

FIGURE = re.compile(r"\d+(?:\.\d+)?")


def _numbered(lines: list[str]) -> str:
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))


def _ask_reader(prompt: str, topic: str, folder) -> tuple[list | None, str]:
    answer = script_review.ask(prompt, topic, folder=folder)
    for text, who in ((answer, "gpt"), (None, "claude")):
        if who == "claude":
            text = script_review.claude_text(prompt)
        try:
            found = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()))
            if isinstance(found, list):
                return found, who
        except ValueError:
            continue
    return None, ""


PASS = 4  # of 5, on both scores


def sound(verdict: dict) -> bool:
    try:
        return (int(verdict.get("clear") or 0) >= PASS and int(verdict.get("natural") or 0) >= PASS
                and "看不懂" not in str(verdict.get("asks")) and not str(verdict.get("other") or "").strip())
    except (TypeError, ValueError):
        return False


def read_blind(sentences: list[str], topic: str, folder=None) -> list[dict] | None:
    """The blind reader's verdict on each sentence (with "sound" worked out), or None."""
    read, _ = _ask_reader(READ_PROMPT.format(numbered=_numbered(sentences)), topic, folder)
    if not read or len(read) != len(sentences):
        return None
    return [{**v, "sound": sound(v)} for v in read]


def workshop(script: str, task_id: str, folder=None) -> dict:
    """The record of one round (for opening.json): core, the candidates with the reader's verdicts, and
    "chosen" ({"opening", "title"}) or None."""
    record: dict = {"chosen": None}
    try:
        text = script_review.claude_text(WRITE_PROMPT.format(script=script), timeout=600, model="opus") \
            or script_review.claude_text(WRITE_PROMPT.format(script=script))
        written = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()))
        core = str(written["core"]).strip()
        candidates = [{"opening": str(c["opening"]).strip(), "title": str(c.get("title") or c["opening"]).strip()}
                      for c in written["candidates"] if str(c.get("opening") or "").strip().endswith(("？", "?"))][:6]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"opening workshop: nothing written ({type(exc).__name__}: {exc})")
        return {**record, "error": f"没写出候选：{exc}"}
    record.update(core=core, candidates=candidates)
    if not candidates:
        return {**record, "error": "没有合格的候选"}
    # the openings, then the titles: a title is read by the same stranger, and a title can be ambiguous too
    lines = [c["opening"] for c in candidates] + [c["title"] for c in candidates]
    read, reader = _ask_reader(READ_PROMPT.format(numbered=_numbered(lines)), f"opening-{task_id[:8]}", folder)
    record["reader"] = reader
    if not read or len(read) != len(lines):
        return {**record, "error": "盲读没有做成"}
    for candidate, verdict, title in zip(candidates, read, read[len(candidates):]):
        candidate.update(sound=sound(verdict), clear=verdict.get("clear"), natural=verdict.get("natural"),
                         asks=str(verdict.get("asks") or ""), other=str(verdict.get("other") or ""),
                         why=str(verdict.get("why") or ""), title_sound=sound(title),
                         title_why=str(title.get("other") or title.get("why") or ""))
    match = script_review.claude_text(MATCH_PROMPT.format(core=core, numbered=_numbered([c["asks"] for c in candidates])))
    try:
        same = {int(m["n"]): bool(m["same"]) for m in json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (match or "").strip()))}
    except Exception as exc:  # noqa: BLE001
        return {**record, "error": f"比对没有做成：{exc}"}
    figures = set(FIGURE.findall(script))
    for n, candidate in enumerate(candidates, 1):
        candidate["same"] = same.get(n, False)
        candidate["ok"] = (candidate["sound"] and candidate["title_sound"] and candidate["same"] and set(FIGURE.findall(candidate["opening"] + candidate["title"])) <= figures
                           and 8 <= len(candidate["opening"]) <= 28 and len(candidate["title"]) <= 24)
    record["chosen"] = next(({"opening": c["opening"], "title": c["title"]} for c in candidates if c["ok"]), None)
    if record["chosen"] is None:
        record["error"] = "没有一句通过盲读"
    return record


def apply(voiceover: dict, chosen: dict) -> dict:
    """The script with its first question replaced by the chosen opening, and the title with it."""
    out = dict(voiceover)
    full = str(out.get("full_voiceover") or "")
    old = str(out.get("opening_hook") or "").strip() or re.split(r"(?<=[？?])", full)[0]
    if full.startswith(old):
        full = chosen["opening"] + full[len(old):]
    else:
        full = chosen["opening"] + re.split(r"(?<=[？?])", full, maxsplit=1)[-1]
    out.update(opening_hook=chosen["opening"], full_voiceover=full, title=chosen["title"])
    if len(chosen["title"]) <= 20:
        out["cover_text"] = chosen["title"]
    return out
