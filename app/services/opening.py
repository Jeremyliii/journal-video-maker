"""The title and the opening question of a Chinese video, written and tested on their own (2026-11-13,
after "新婚时，真是沟通不好才容易离婚吗？" could not be understood even on a third reading).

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
- 要有钩子：别把研究问题平铺直叙复述一遍，挑研究里最反常识、最出乎意料、观众最想知道答案的那一点来问，
  让人一听就想知道答案（例如研究发现平时爱憋情绪的人夜里压力激素反而更低 →“越爱憋着的人，压力反而越小？”）。
  但必须是研究真的能回答的，不夸大。坏例子：
  “跟朋友聊心事的时候话到嘴边又咽回去，身体会有反应吗？”——太长，把研究设计念了一遍，没有悬念。
- 先保证是人话，再求吸引人：不要用“为啥……没……”“为什么……”这种先预设了结论、听着拗口的问法；不要“靠的是A还是B”这种抽象的二选一。
  坏例子：
  “越依恋宠物的人，为啥跟家人没更亲？”“情侣互相哄，靠的是临场反应还是老习惯？”
  好例子：“爱宠物的人，跟朋友会更亲吗？”“你安慰自己的办法，也会拿来安慰另一半吗？”“爱憋心事的人，压力真的更大吗？”
- 以“？”结尾，8 到 16 个字，越短越好，两三秒说完。
- 标题可以和开场句相同，也可以更短，但同样必须是一句完整通顺的话，不超过 18 个字。
- 6 组之间角度或说法要真的不同，按你认为的好坏从好到坏排列。

只返回 JSON：{{"core": "……", "candidates": [{{"opening": "……？", "title": "……"}}]}}

口播稿：
{script}"""

READ_PROMPT = """下面有几句话，每一句都是某条短视频的第一句。你没看过视频，也不知道它讲什么——请就把自己当成刷到它的普通观众，而且是个对语言很挑剔的人。

对每一句打分并回答：
- clear（1–5）：只听一遍、不回头，能不能马上明白它在问什么。要停一下想、要读第二遍才懂的，最多 3 分。
- natural（1–5）：像不像一个人当面问朋友时真会说出口的一句完整的话。压缩过的标题腔、省了主语、语序别扭、绕口、硬拼起来的，最多 3 分。
- hook（1–5）：刷短视频刷到这一句，会不会想停下来听答案。平铺直叙、像在复述论文题目、没有反差或悬念、太长要听好几秒的，最多 3 分。
- asks：用你自己的话，把“它在问什么”说成一句完整的话。看不懂就写“看不懂”。
- other：这句话有没有第二种读法（歧义）？尤其留意会不会被理解成另一件事、不吉利的事或吓人的事。有就写出那种理解，没有就写空字符串。
  例如“父母送走最后一个孩子以后身体会变差吗？”——“送走”可以理解成孩子去世；“孩子离家会拖垮父母的身体吗？”——“离家”可以理解成离家出走。
  这两句都应该写出 other。
- why：任何一项低于 4 分时，一句话说哪里不对。

评分要严。下面是这位账号主人明确嫌弃过的句子，都应该判为不合格（3 分或更低），请按这个标准来：
- “新婚时，真是沟通不好才容易离婚吗？”——开头只有一个时间状语，看不出说的是谁；“真是……才……吗”绕。
- “你常喝含咖啡因的咖啡，得痴呆的风险会更低吗？”——“喝含咖啡因的咖啡”拗口。
- “你第一口觉得苦的咖啡，后来为什么会爱上？”——把宾语提到前面，语序别扭。
- “你每天那杯咖啡越喝越胖，真怪糖吗？”——省字，读着别扭。
- “靠墙静蹲把血压练下来后，少练能保住吗？”——两段式，前半句交代、后半句才问。
- “咖啡热量涨近40%，最大推手不是糖？”——新闻标题的缩写，不是人话。
- “跟朋友聊心事的时候话到嘴边又咽回去，身体会有反应吗？”——又臭又长，没有吸引力（hook 最多 2 分）。
- “越依恋宠物的人，为啥跟家人没更亲？”——“为啥……没更亲”不是人话，预设了结论又拗口（clear、natural 最多 2 分）。
- “情侣互相哄，靠的是临场反应还是老习惯？”——抽象的二选一，听不懂要表达什么（clear 最多 2 分）。
下面这些是合格的（4 分以上）：
- “靠墙静蹲能降血压吗？” “每天喝点小酒，真的对身体好吗？” “夫妻最后离婚，真的是因为不会沟通吗？” “常喝咖啡的人，得痴呆的风险会更低吗？”

只返回 JSON 数组，顺序和下面一致：[{{"n": 1, "clear": 5, "natural": 5, "hook": 5, "asks": "……", "other": "", "why": ""}}]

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
    # Claude opus reads first (2026-11-22: GPT passed "为啥跟家人没更亲"); GPT only if Claude fails
    for who in ("claude", "gpt"):
        text = script_review.claude_text(prompt, timeout=600, model="opus") if who == "claude" else script_review.ask(prompt, topic, folder=folder)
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


def _plain(candidate: dict) -> bool:
    """Understood at once and said the way people talk, both in full (5 of 5), and not dull (hook 3 or more):
    a hook score let "越依恋宠物的人，为啥跟家人没更亲？" through (2026-11-22)."""
    try:
        return int(candidate.get("clear") or 0) >= 5 and int(candidate.get("natural") or 0) >= 5 and int(candidate.get("hook") or 0) >= 3
    except (TypeError, ValueError):
        return False


# The academic style opens with a claim, not a question (2026-11-28, after a reference video whose first line is
# "一辆自行车，就能改变女孩的命运"): the same reader, told that a statement is what it should be.
STATEMENT_NOTE = """
注意：下面每一句都是一条科普视频开头的“断言”（陈述句），本来就不该是问句，不要因为它不是问句扣分。
按断言来评：clear 看听一遍能不能明白它说了一个什么结论；natural 看像不像人当面说出口的话；
hook 看这个结论够不够出人意料、够不够戳人（参考满分的例子：“一辆自行车，就能改变女孩的命运”）。
asks 写成“它说的是：……”。
短而顺口的爆款说法不算“压缩标题腔”，是满分的人话：“学历越低，死得越早”“学历越高，越不容易痴呆”
“越孤独，越不健康”“肥胖会传染”“男人不是没情绪，是不说”“一谈恋爱就安心，一分手就慌”。
绕、书面、翻译腔、定语和修饰一大串的，natural 最多 3 分（不是人话）：“多上几年学，老了更不容易痴呆”
“越孤独，健康的日子越少”“没被好好爱过的大学生，心理状态往往更差”“家和工作冲突得越凶，女教师对学术就越冷”
“分手后你先靠近别人，之后才一点点退开”“常见基因只占你性格差异的一小块”。
"""


def read_blind(sentences: list[str], topic: str, folder=None, *, statements: bool = False) -> list[dict] | None:
    """The blind reader's verdict on each sentence (with "sound" worked out), or None. ``statements``: the lines are
    claims (the academic style), judged as claims."""
    prompt = READ_PROMPT.format(numbered=_numbered(sentences))
    if statements:
        prompt = prompt.replace("只返回 JSON 数组", STATEMENT_NOTE + "\n只返回 JSON 数组", 1)
    read, _ = _ask_reader(prompt, topic, folder)
    if not read or len(read) != len(sentences):
        return None
    return [{**v, "sound": sound(v)} for v in read]


def workshop(script: str, task_id: str, folder=None) -> dict:
    """Up to two rounds: when no candidate passes, the writer is shown why each failed and writes again (the hook
    test made both of 2026-11-21's videos fail one round and go out held back)."""
    first = _round(script, task_id, folder)
    if first.get("chosen") or not first.get("candidates"):
        return first
    notes = "\n".join(f"- “{c['opening']}”：" + "；".join(filter(None, [
        c.get("why"), c.get("other") and f"有歧义：{c['other']}", not c.get("same") and "问的不是视频回答的那个问题",
        (c.get("clear") or 0) < 5 and "不够一听就懂", (c.get("natural") or 0) < 5 and "不像人话", (c.get("hook") or 0) < 3 and "太平淡", not 6 <= len(c["opening"]) <= 18 and "太长"])) for c in first["candidates"])
    second = _round(script, task_id, folder, retry=notes)
    second["first_round"] = first
    return second


def _round(script: str, task_id: str, folder=None, retry: str = "") -> dict:
    """The record of one round (for opening.json): core, the candidates with the reader's verdicts, and
    "chosen" ({"opening", "title"}) or None."""
    record: dict = {"chosen": None}
    try:
        prompt = WRITE_PROMPT.format(script=script) + (f"\n\n上一轮写的这些都没通过，原因如下，这一轮避开这些问题重新写 6 组：\n{retry}" if retry else "")
        text = script_review.claude_text(prompt, timeout=600, model="opus") or script_review.claude_text(prompt)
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
    # the openings, then the titles: a title is read by the same stranger (2026-11-14)
    lines = [c["opening"] for c in candidates] + [c["title"] for c in candidates]
    read, reader = _ask_reader(READ_PROMPT.format(numbered=_numbered(lines)), f"opening-{task_id[:8]}", folder)
    record["reader"] = reader
    if not read or len(read) != len(lines):
        return {**record, "error": "盲读没有做成"}
    for candidate, verdict, title in zip(candidates, read, read[len(candidates):]):
        candidate.update(sound=sound(verdict), clear=verdict.get("clear"), natural=verdict.get("natural"), hook=verdict.get("hook"),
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
        if not candidate["title_sound"] and candidate["sound"]:
            # a sound opening whose own title failed: the opening is the title (a failed title threw out
            # "不修图的照片，会不会反而更好看？" (5/5/4), 2026-11-26); the opening's bar stays where it is
            candidate.update(title=candidate["opening"], title_sound=True, title_from="opening")
        candidate["ok"] = (candidate["sound"] and candidate["title_sound"] and candidate["same"] and set(FIGURE.findall(candidate["opening"] + candidate["title"])) <= figures
                           and _plain(candidate) and 6 <= len(candidate["opening"]) <= 18 and len(candidate["title"]) <= 20)
    # plain speech first, then the strongest hook (2026-11-22)
    ranked = sorted((c for c in candidates if c["ok"]), key=lambda c: -int(c.get("hook") or 0))
    record["chosen"] = next(({"opening": c["opening"], "title": c["title"]} for c in ranked), None)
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


# The whole voice-over, read the way a viewer hears it: once, in order (the academic style, 2026-11-28). Judging each body
# line on its own as an opening ("作为开头没有吸引力") failed every method sentence, so here each line is judged in context.
SCRIPT_READ_PROMPT = """下面是一条抖音科普视频的完整口播，观众从头到尾只听一遍，不看字幕。请逐句判断（结合前文语境，不要把中间句子当开头来评）：
- clear（1-5）：听到这句时，结合前面听过的内容，能不能马上明白它在说什么；
- natural（1-5）：像不像一个人当面讲给朋友听的话（书面腔、论文术语、压缩成标题的半句话、拗口重复都扣分）；
- why：扣分的原因（满分留空）；
- fix：扣分时给一个更好的说法（意思和事实不变，不添新信息），满分留空。
口播：
{numbered}

只返回 JSON 数组：[{{"n": 1, "clear": 5, "natural": 5, "why": "", "fix": ""}}, …]"""


def read_script(sentences: list[str], topic: str, folder=None) -> list[dict] | None:
    """Each line's clarity and naturalness in the context of the lines before it, with a suggested fix, or None."""
    read, _ = _ask_reader(SCRIPT_READ_PROMPT.format(numbered=_numbered(sentences)), topic, folder)
    return read
