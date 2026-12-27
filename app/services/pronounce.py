"""Polyphone check for the voice-over (2026-10-28: 降血压 was read xiáng, as in 降服).

The free edge voice takes plain text only (no SSML phoneme tags), so its own guess decides how a
polyphone is read. Listen first, fix only what is wrong (decided 2026-10-28):

1. voice the script as written, except characters it has misread before (pronounce_learned.json);
2. whisper.cpp writes down what was said; a polyphone heard as another of its own readings is a
   misreading (listen_check);
3. those characters are swapped for a common character that has only the intended reading
   (pypinyin decides the reading from the sentence; 降 jiàng → 匠), remembered for next time, and
   the voice-over is made once more and listened to again.

A swap is one character for one, so the word timings still line up with the script; captions and
on-screen text keep the original characters. Correctly read text is never touched, so its
intonation stays natural.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pypinyin import Style, load_phrases_dict, pinyin

# words pypinyin gets wrong (补觉 came out bu jue and blocked a correct voice, 2026-12-25)
load_phrases_dict({"补觉": [["bǔ"], ["jiào"]], "午觉": [["wǔ"], ["jiào"]], "懒觉": [["lǎn"], ["jiào"]],
                   "回笼觉": [["huí"], ["lóng"], ["jiào"]], "觉少": [["jiào"], ["shǎo"]]})

# character -> {reading: stand-in with only that reading}. A reading missing here is left as written.
STAND_INS: dict[str, dict[str, str]] = {
    "降": {"jiàng": "匠", "xiáng": "详"},
    "觉": {"jiào": "叫", "jué": "绝"},   # 补觉 read as jue by the voice (2026-12-25)
    "量": {"liàng": "亮", "liáng": "粮"},
    "重": {"zhòng": "众", "chóng": "虫"},
    "长": {"cháng": "常", "zhǎng": "掌"},
    "行": {"xíng": "形", "háng": "杭"},
    "处": {"chù": "触", "chǔ": "楚"},
    "率": {"lǜ": "律", "shuài": "帅"},
    "冠": {"guān": "关", "guàn": "贯"},
    "塞": {"sāi": "腮", "sè": "涩", "sài": "赛"},
    "脏": {"zāng": "赃", "zàng": "葬"},
    "累": {"lèi": "泪", "lěi": "垒"},
    "薄": {"báo": "雹", "bó": "博"},
    "晕": {"yùn": "运"},
    "调": {"tiáo": "条", "diào": "掉"},
    "参": {"cān": "餐", "shēn": "身"},
    "数": {"shù": "树", "shǔ": "鼠"},
    "差": {"chà": "岔", "chā": "插", "chāi": "拆"},
    "应": {"yīng": "英", "yìng": "映"},
    "传": {"chuán": "船", "zhuàn": "赚"},
    "曾": {"céng": "层", "zēng": "增"},
    "肚": {"dù": "度", "dǔ": "赌"},
    "吐": {"tǔ": "土", "tù": "兔"},
    "屏": {"píng": "平", "bǐng": "丙"},
    "种": {"zhǒng": "肿", "zhòng": "众"},
    "供": {"gōng": "工", "gòng": "共"},
    "强": {"qiáng": "墙", "qiǎng": "抢", "jiàng": "匠"},
    "将": {"jiāng": "江", "jiàng": "匠"},
    "载": {"zǎi": "宰", "zài": "在"},
    "系": {"xì": "细", "jì": "记"},
    "似": {"sì": "四", "shì": "是"},
    "给": {"gěi": "给", "jǐ": "己"},
}


def readings(text: str) -> list[tuple[int, str, str]]:
    """(position, character, intended reading) for every listed polyphone in ``text``."""
    marks = pinyin(text, style=Style.TONE, errors=lambda chars: [[c] for c in chars])
    # pypinyin returns one entry per character (non-Chinese characters pass through one by one)
    if len(marks) != len(text):
        return []
    return [(i, ch, marks[i][0]) for i, ch in enumerate(text) if ch in STAND_INS]


def for_voice(text: str, only: set[str] | None = None) -> str:
    """``text`` with each listed polyphone (or only those in ``only``) replaced by a stand-in
    carrying its intended reading."""
    chars = list(text)
    for i, ch, reading in readings(text):
        if only is not None and ch not in only:
            continue
        stand_in = STAND_INS[ch].get(reading)
        if stand_in:
            chars[i] = stand_in
    return "".join(chars)


def report(text: str, only: set[str] | None = None) -> list[dict]:
    """What was swapped, for the task folder (pronounce.json)."""
    out = []
    for i, ch, reading in readings(text):
        if only is not None and ch not in only:
            continue
        out.append({"at": i, "char": ch, "reading": reading, "word": text[max(0, i - 2): i + 3],
                    "voiced_as": STAND_INS[ch].get(reading) or ch})
    return out


def _syllables(text: str) -> list[tuple[str, str]]:
    """(character, toneless syllable) for each Chinese character, in order."""
    han = [ch for ch in text if "一" <= ch <= "鿿"]
    marks = pinyin("".join(han), style=Style.NORMAL)
    return list(zip(han, (m[0] for m in marks))) if len(marks) == len(han) else []


def _other_readings(ch: str, meant: str) -> set[str]:
    """The character's other readings (empty for a character with only one)."""
    return {r for r in pinyin(ch, style=Style.NORMAL, heteronym=True)[0]} - {meant}


def listen_check(audio, script: str, cfg: dict) -> list[dict]:
    """Have whisper.cpp write down what the voice actually said and compare it, syllable by
    syllable, with the script's intended readings. Returns the polyphones that were heard as
    another of their own readings (e.g. 降 meant jiang, heard xiang). Whisper also mishears ordinary words;
    those are ignored: only polyphones are reported, and only as a warning."""
    import difflib
    import subprocess
    import tempfile
    from pathlib import Path

    tool = lambda key, default: str(Path(str(cfg.get(key) or default)).expanduser())  # noqa: E731
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "voice.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(audio), "-ar", "16000", "-ac", "1", str(wav)],
                       check=True, timeout=120)
        result = subprocess.run(
            [tool("whisper_binary", "~/tools/whisper.cpp/build/bin/whisper-cli"),
             "-m", tool("whisper_model", "~/models/whisper/ggml-large-v3-turbo-q8_0.bin"),
             "-l", "zh", "-nt", "-np", "-t", str(cfg.get("whisper_threads", 8)), "-f", str(wav)],
            capture_output=True, text=True, timeout=600, check=True)
    meant, heard = _syllables(script), _syllables(result.stdout)
    if not meant or not heard:
        return []
    found = []
    matcher = difflib.SequenceMatcher(a=[s for _, s in meant], b=[s for _, s in heard], autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op != "replace" or i2 - i1 != j2 - j1:
            continue
        for (ch, want), (got_ch, got) in zip(meant[i1:i2], heard[j1:j2]):
            # only another reading of the same character counts (降 heard as xiang); anything else is
            # whisper mishearing (蹲 heard as dou) and not the voice's fault
            if want != got and got in _other_readings(ch, want):
                found.append({"char": ch, "meant": want, "heard": got, "heard_as": got_ch})
    return found


# Characters the voice has misread before: swapped from the start (seeded with 降, 2026-10-28)
LEARNED = Path(__file__).resolve().parents[2] / "storage" / "pronounce_learned.json"


def learned() -> set[str]:
    try:
        return set(json.loads(LEARNED.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {"降"}


def remember(chars: set[str]) -> None:
    LEARNED.parent.mkdir(parents=True, exist_ok=True)
    LEARNED.write_text(json.dumps(sorted(learned() | chars), ensure_ascii=False), encoding="utf-8")


def speak_checked(text: str, speak, listen) -> tuple[object, set[str], list[dict] | None]:
    """speak(voice_text) makes the voice-over, listen() returns its misread polyphones.
    Returns (speak's result, characters swapped, misreadings left; None if listening failed)."""
    from loguru import logger

    swapped = learned() & set(STAND_INS)
    made = speak(for_voice(text, swapped))
    try:
        misread = listen()
    except Exception as exc:  # a missing whisper must not stop the video
        logger.warning(f"listen-back check skipped: {type(exc).__name__}: {exc}")
        return made, swapped, None
    fixable = {m["char"] for m in misread if m["char"] in STAND_INS} - swapped
    if fixable:
        logger.info(f"voice misread {sorted(fixable)}: swapping them and voicing again")
        remember(fixable)
        swapped |= fixable
        made = speak(for_voice(text, swapped))
        try:
            misread = listen()
        except Exception as exc:
            logger.warning(f"second listen-back check skipped: {type(exc).__name__}: {exc}")
            return made, swapped, None
    return made, swapped, misread


# ------------------------------------------------------------------ word splits
# 2026-11-01: "有过分了又合经历的人" was voiced 有|过分|了|又|合 (过分, guòfèn) instead of
# 有过|分了又合. The voice, pypinyin and whisper all split text by dictionary, and 过分 is a word, so
# none of the checks above could see it (whisper writes back the same characters). Only a reader
# who follows the meaning can: the LLM reads the voice's own word boundaries (the TTS cues) against
# the script. The fix is a zero-width space where the words must part (有过\u200b分了又合): the voice
# then splits there (分 on its own is read fēn); it adds no character to the captions and a homophone
# swap alone did not help (有过芬了又合 was still voiced 有|过芬, measured 2026-11-01).
# 得: three readings, and no way to hear the difference back (the listening check gets the same character
# whichever was said), and pypinyin's guess is often wrong ("跑得快" as dé). So an LLM says how each 得 of the
# script is read, and the voice gets a character that can only be read that way (2026-11-12: "得痴呆"
# was voiced děi). děi has no such stand-in and stays 得.
DE_STAND_INS = {"dé": "德", "de": "的"}
DE_PROMPT = """下面是一段中文配音稿。稿子里一共有 {count} 个“得”字，请按出现顺序判断每一个该怎么读：
- dé：得到、获得、得病、得痴呆、得了感冒、取得、得分
- de：补语和词尾，如 跑得快、喝得最多、觉得、记得、值得、显得、来得及
- děi：必须、需要，如 你得去、还得等
只返回 JSON 数组，正好 {count} 项，每项形如 {{"context": "这个得字前后各三四个字", "reading": "dé"}}。

配音稿：
{script}"""


def de_readings(script: str, task_id: str) -> list[str] | None:
    """How each 得 of the script is read, in order; None when there is none or the LLM's answer cannot be used."""
    from loguru import logger

    count = script.count("得")
    if not count:
        return None
    try:
        from app.services import storyboard_workflow as workflow

        answer = workflow._request_json(DE_PROMPT.format(count=count, script=script), task_id=task_id, stage="readings")
        found = [str(item.get("reading", "")).strip() for item in answer] if isinstance(answer, list) else []
    except Exception as exc:  # noqa: BLE001 (the video is voiced as before)
        logger.warning(f"readings of 得 not resolved: {type(exc).__name__}: {exc}")
        return None
    if len(found) != count or any(reading not in ("dé", "de", "děi") for reading in found):
        logger.warning(f"readings of 得 not usable ({count} in the script): {found}")
        return None
    return found


def voice_de(text: str, found: list[str] | None) -> str:
    """``text`` with its n-th 得 replaced by the stand-in for the n-th reading (text may carry other stand-ins
    and breaks: the 得 are still the same ones in the same order)."""
    if not found or text.count("得") != len(found):
        return text
    it = iter(found)
    return "".join(DE_STAND_INS.get(next(it), ch) if ch == "得" else ch for ch in text)


BREAK = "\u200b"

SPLIT_PROMPT = """下面是一段中文短视频的配音稿，和配音引擎（微软 TTS）朗读时实际的分词（用 | 隔开）。
引擎按自己的分词决定在哪里停顿、多音字怎么读。请找出引擎分词和句子本意不符、会让听众听错或听着别扭的地方。

只报这两种：
1. 跨词连读：引擎把一个字和本意里属于旁边另一个词的字连成了一个词。例：“有过分了又合经历的人”被分成“有|过分|了|又|合”
   （本意是“有过”+“分了又合”，“分”还被读成了“过分”的 fèn）；“和没有这种经历的人区分开”被分成“人区|分开”（本意是“人”+“区分”）。
2. 多音字因此读错。
只是切成单字、没有跨词连读的不算错，不要报：如“有|过”“这|项”“第二|类”“拿|不准”“报复|完会|后悔”（“完”“会”本来就是两个词）、“留|不久”。拿不准的不报。

每处问题给出：
- phrase：原稿里出错的那一小段，必须能在原稿中原样找到（4 到 8 个字，包含连错的词和它前后的字）；
- wrong：引擎的切法；right：本意的切法；
- voice：phrase 原样，只在必须断开的地方（被错误连在一起的两个字之间）加一个 |，通常只加 1 个。
  例：有过分了又合 → 有过|分了又合；的人区分开 → 的人|区分开。

配音稿：
{script}

引擎分词：
{split}

只返回 JSON，不要 Markdown：{{"problems": [{{"phrase": "...", "wrong": "...", "right": "...", "voice": "..."}}]}}；没有问题就返回 {{"problems": []}}。"""


def words(made) -> list[str]:
    """The voice's own word split, from the TTS word-boundary cues."""
    return [c.content for c in getattr(made, "cues", None) or []]


def _unstand(split: list[str], script: str) -> list[str]:
    """The voice's words with stand-ins put back to the script's characters (补叫 → 补觉): a stand-in read as its
    own word made the split review call a right split wrong and reword 补觉 away (2026-12-25)."""
    back = {stand: ch for ch, readings in STAND_INS.items() for stand in readings.values()}
    out = []
    for w in split:
        if w and w not in script:
            fixed = "".join(back.get(c, c) for c in w)
            if fixed in script:
                w = fixed
        out.append(w)
    return out


def split_review(script: str, split: list[str], task_id: str) -> list[dict]:
    """The LLM's list of places where the voice split the script against its meaning."""
    from app.services import storyboard_workflow as workflow

    split = _unstand(split, script)

    answer = workflow._request_json(SPLIT_PROMPT.format(script=script, split=" | ".join(split)),
                                    task_id=task_id, stage="pronounce")
    problems = answer.get("problems") if isinstance(answer, dict) else None
    return [p for p in problems or [] if isinstance(p, dict) and str(p.get("phrase") or "") in script]


def fixed_phrase(problem: dict) -> str | None:
    """The phrase with a zero-width space at each "|" of the proposed ``voice``; None unless ``voice`` is
    the phrase itself with one or two breaks inside it."""
    phrase, marked = str(problem.get("phrase") or ""), str(problem.get("voice") or "")
    if marked.replace("|", "") != phrase or not 1 <= marked.count("|") <= 2 or marked[0] == "|" or marked[-1] == "|":
        return None
    return marked.replace("|", BREAK)


def split_fixes(problems: list[dict]) -> dict[str, str]:
    return {p["phrase"]: fixed for p in problems if (fixed := fixed_phrase(p))}


def apply_fixes(text: str, fixes: dict[str, str]) -> str:
    for phrase, fixed in fixes.items():
        text = text.replace(phrase, fixed)
    return text


# Verbs with the result complement 对 ("guessed right"). Split from the verb, 对 is heard as the preposition
# "towards": "能猜 | 对它是什么心情" (2026-11-20, a posted video taken down for it). The LLM review
# missed it, so this one is found by rule, not by the LLM.
RESULT_DUI_VERBS = set("猜做答说选找认看听押算写读蒙问叫排用穿走站学教弄搞填数记分投买判配")


def hard_splits(script: str, split: list[str]) -> list[dict]:
    """Places the voice's split is wrong by rule (a verb cut from its result complement 对), as split_review reports
    them; none can be mended with a break, so they go on to be reworded (motion_video._reword)."""
    found, pos = [], 0
    for piece in split:
        at = script.find(piece, pos)
        if at < 0:
            continue
        pos = at + len(piece)
        tag = script.startswith(("对不对", "对吧", "对么"), at)  # "说对不对" asks a question, it is split right
        if piece.startswith("对") and not tag and at > 0 and script[at - 1] in RESULT_DUI_VERBS:
            stop = r"[，。？！、；：,.?!;:\s]"
            phrase = re.split(stop, script[max(0, at - 3):at])[-1] + re.split(stop, script[at:at + 4])[0]  # within the clause
            found.append({"phrase": phrase, "wrong": f"{script[at - 1]}|{piece}", "right": f"{script[at - 1]}对|{script[at + 1:at + 3]}",
                          "voice": "", "by": "rule"})
    return found


# ------------------------------------------------------------------ prosody check by rule (2026-11-20)
# The LLM review of the voice's word split missed "能猜 | 对它是什么心情" and the video went out. Open-source
# models now judge where the script may break: PaddleSpeech's prosody predictor (scripts/rhy_predict.py, run in
# ~/tools/rhy-venv) and jieba's dictionary; the voice's own word timings say where it really pauses and which
# characters it reads as one word. Found by rule:
#   A  a pause of PAUSE_MIN or more where the script has no mark and the predictor sees no boundary at all
#      ("猜 | 对它", "你 | 家狗");
#   D  a word of the voice that is no dictionary word itself, runs into the next dictionary word and cuts it, where
#      the predictor also keeps the cut word whole ("听叫 | 声", "认难 | 受", "挑眉次 | 数").
# A D is first mended with a break before the cut word; an A, or a D still there, is said another way
# (motion_video._reword, each wording tried on the voice before it is used).
PAUSE_MIN = 0.08
RHY_PYTHON = Path.home() / "tools" / "rhy-venv" / "bin" / "python"
RHY_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "rhy_predict.py"
KEPT = re.compile(r"[A-Za-z0-9\u4e00-\u9fa5]")
_levels_cache: dict[str, list[int]] = {}


def prosody_levels(text: str) -> list[int]:
    """The predicted boundary after each kept character of ``text`` (0 none, 1 prosodic word … 4 sentence)."""
    import subprocess

    if text not in _levels_cache:
        done = subprocess.run([str(RHY_PYTHON), str(RHY_SCRIPT)], input=json.dumps(text, ensure_ascii=False) + "\n",
                              capture_output=True, text=True, timeout=300)
        answer = json.loads(done.stdout.strip().splitlines()[-1])
        if len(answer["levels"]) != len(answer["chars"]):
            raise RuntimeError("prosody predictor: labels and characters do not line up")
        _levels_cache[text] = answer["levels"]
    return _levels_cache[text]


def timed_words(made) -> list[tuple[str, float, float]]:
    return [(c.content, c.start.total_seconds(), c.end.total_seconds()) for c in getattr(made, "cues", None) or []]


def _clause(script: str, start: int, end: int) -> str:
    """script[start:end] widened by up to three characters each way, within the clause."""
    stop = r"[，。？！、；：,.?!;:\s“”《》（）]"
    return re.split(stop, script[max(0, start - 3):start])[-1] + script[start:end] + re.split(stop, script[end:end + 3])[0]


def prosody_problems(script: str, timed: list[tuple[str, float, float]]) -> list[dict]:
    """Rule A and D problems (see above), reported like split_review's."""
    import jieba

    jieba.setLogLevel(60)
    kept = [i for i, ch in enumerate(script) if KEPT.match(ch)]   # kept character k -> its place in the script
    levels = prosody_levels(script)
    spans, k = [], 0
    for text, start, end in timed:
        n = sum(1 for ch in text.lower() if KEPT.match(ch))
        if n:
            spans.append((k, k + n, start, end, text))
            k += n
    if k != len(kept) or len(levels) != len(kept):
        raise RuntimeError(f"voice words and script do not line up ({k} vs {len(kept)} characters)")
    word_of, at = {}, 0  # script place -> (dictionary word number, is a word of two or more Chinese characters)
    for n, word in enumerate(jieba.cut(script, HMM=False)):
        for d in range(len(word)):
            word_of[at + d] = (n, len(word) >= 2 and bool(re.fullmatch(r"[\u4e00-\u9fa5]+", word)))
        at += len(word)
    found = []
    for (a0, a1, _, end, t0), (b0, _, start, _, t1) in zip(spans, spans[1:]):
        i, j = kept[a1 - 1], kept[b0]
        if j - i == 1 and levels[a1 - 1] == 0 and start - end >= PAUSE_MIN:   # no mark between, no boundary predicted
            found.append({"phrase": _clause(script, i, j + 1), "wrong": f"{script[i]}|{script[j]}（停了 {start - end:.2f} 秒）",
                          "right": f"{script[i]}{script[j]}", "voice": "", "by": "prosody"})
    for a0, a1, _, _, text in spans:
        if a1 - a0 < 2 or re.search(r"\d", text) or jieba.dt.FREQ.get(text.strip()):
            continue  # numbers; a real word of its own ("不只是", "露出来") is a reading, the faults were not ("听叫", "认难")
        first, last = kept[a0], kept[a1 - 1]
        if len({word_of[q][0] for q in range(first, last + 1) if q in word_of}) < 2:
            continue  # the voice's word is within one dictionary word
        cuts = []
        if last + 1 < len(script) and word_of.get(last + 1, (None,))[0] == word_of[last][0] and word_of[last][1] and levels[a1 - 1] == 0:
            word = word_of[last][0]
            cuts.append(min(q for q in word_of if word_of[q][0] == word))   # break before the word it cuts into
        if a0 and word_of.get(first - 1, (None,))[0] == word_of[first][0] and word_of[first][1] and levels[a0 - 1] == 0:
            word = word_of[first][0]
            cuts.append(max(q for q in word_of if word_of[q][0] == word) + 1)  # break after the word it cuts
        for cut in cuts:
            phrase = _clause(script, cut - 1, cut + 1)
            offset = script.find(phrase, max(0, cut - len(phrase)))
            if offset < 0 or not 0 < cut - offset < len(phrase):
                continue
            found.append({"phrase": phrase, "wrong": f"读成了“{text}”", "right": f"{script[cut - 1]}|{script[cut]}",
                          "voice": phrase[:cut - offset] + "|" + phrase[cut - offset:], "by": "prosody"})
    return found


def rule_problems(script: str, made) -> list[dict]:
    """Every problem found by rule (hard_splits, prosody_problems); raises when the prosody check cannot run."""
    found = hard_splits(script, _unstand(words(made), script)) + prosody_problems(script, timed_words(made))
    seen, out = set(), []
    for problem in found:
        if problem["phrase"] not in seen:
            seen.add(problem["phrase"])
            out.append(problem)
    return out


def _merged(review: list[dict] | None, rules: list[dict]) -> list[dict] | None:
    if review is None:
        return None
    return review + [r for r in rules if r["phrase"] not in {p.get("phrase") for p in review}]


def split_checked(script: str, first, respeak, task_id: str) -> tuple[object, dict]:
    """``first`` is speak_checked's result for ``script``; ``respeak(text)`` voices ``text`` the same way.
    Reviews the voice's word split (the LLM, and the rules above), voices again with breaks at the wrong joins
    and reviews once more. Returns (the result in use, report for split_check.json with what is still wrong in
    "left"). When the rules cannot run, "rules" says so and the video is held back (douyin.voice_problems)."""
    from loguru import logger

    try:
        problems = split_review(script, words(first[0]), task_id)
    except Exception as exc:  # the review must not stop the video
        logger.warning(f"word-split review skipped: {type(exc).__name__}: {exc}")
        return first, {"skipped": str(exc)}
    report = {}
    try:
        problems = _merged(problems, rule_problems(script, first[0]))
        report["rules"] = "done"
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"prosody rules skipped: {type(exc).__name__}: {exc}")
        report["rules"] = f"skipped: {type(exc).__name__}: {str(exc)[:200]}"
    fixes = split_fixes(problems)
    report |= {"found": problems, "fixes": fixes}
    if not fixes:
        report["left"] = problems
        return first, report
    logger.info(f"voice split {sorted(fixes)} against the meaning: voicing again with breaks")
    voiced = apply_fixes(script, fixes)
    result = respeak(voiced)
    try:
        left = split_review(script, words(result[0]), task_id)  # the script as the viewer reads it
    except Exception as exc:
        logger.warning(f"second word-split review skipped: {type(exc).__name__}: {exc}")
        report["left"] = None
        return result, report
    try:
        report["left"] = _merged(left, rule_problems(script, result[0]))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"prosody rules skipped: {type(exc).__name__}: {exc}")
        report["rules"] = f"skipped: {type(exc).__name__}: {str(exc)[:200]}"
        report["left"] = left
    return result, report
