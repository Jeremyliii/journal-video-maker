"""HyperFrames renderer for the animated explainers (2026-11-01).

motion_video.render builds the same props it gives Remotion (scenes with their timing, captions,
voice, music, sound effects); this module draws them as one HTML page animated with GSAP and has the
HyperFrames CLI (HeyGen, Apache 2.0, renders locally with headless Chrome + FFmpeg) turn it into
the MP4. A trial on the 2026-11-01 revenge video was preferred over the Remotion one.

What differs from the Remotion look: words pop in one by one, captions fill amber as they are
spoken, and the paper shot is a big page window that pushes into the key sentence of the abstract,
highlights it line by line and shows its Chinese meaning (the "literature highlighter" way paper
explainers show a study; cf. github.com/yinxin2049/literature-highlighter). Tesseract finds where
the sentence is on the page; the LLM picks it, word for word, with a faithful gloss.

If anything here fails, motion_video.render falls back to Remotion, so a video still goes out.
"""

from __future__ import annotations

import csv
import difflib
import html
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from loguru import logger

VERSION = "0.8.228"  # pinned: a project re-renders the same way until this is moved on purpose
FPS = 30
# HyperFrames plays the mono voice-over at full level on both channels, 3 dB above the Remotion mix
# (measured on the revenge video: -21.1 vs -24.1 LUFS, music alone equal). Music and sound effects
# go up as much, so they keep the place under the voice the user approved.
MONO_GAIN = 1.413
CARD_W, CARD_H, CARD_TOP, PAPER_TOP = 1000, 1240, 210, 96  # the big paper window (made larger)
FOCUS_AT = (500, 430)  # where the quoted lines land in the window
CJK_FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-{}.ttc"
EMOJI_FONT = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"


def esc(text) -> str:
    return html.escape(str(text or ""), quote=True)


def units(text: str) -> float:
    """Width in Chinese-character units (Latin letters, digits and spaces are about 0.6 of one)."""
    return sum(0.6 if ord(c) < 0x2E80 else 1 for c in str(text or ""))


def fit(text: str, size: int, width: float = 940, floor: int = 44) -> int:
    """The largest font size up to ``size`` that keeps ``text`` within ``width`` pixels."""
    return max(floor, min(size, int(width / max(1.0, units(text)))))


def fit_lines(text: str, size: int, width: float = 870, lines: int = 2, floor: int = 44) -> int:
    """Font size for text that may wrap: Chinese breaks after its comma (see pieces), so the longest
    part must fit one line; otherwise ``lines`` lines of ``width`` (English gets one more)."""
    text = str(text or "")
    if not latin(text) and len(text) > 8 and "，" in text:
        parts = [p + "，" for p in text.split("，")[:-1]] + [text.split("，")[-1]]
        return min(fit(p, size, width, floor) for p in parts if p)
    return fit(text, size, width * (lines + (1 if latin(text) else 0)), floor)


def latin(text: str) -> bool:
    """English (split into words) rather than Chinese (split into characters)."""
    chars = [c for c in str(text or "") if not c.isspace()]
    return bool(chars) and sum(ord(c) >= 0x2E80 for c in chars) <= 0.2 * len(chars)


FIG_BOX = (980, 1110)  # the room for a paper's figure under the top bar (fig-card, less a little for the slow zoom)


def _fig_size(size) -> str:
    """The figure as large as FIG_BOX allows, small ones scaled up (the white paper is the image's own padding)."""
    try:
        w, h = float(size[0]), float(size[1])
    except (TypeError, ValueError, IndexError):
        return ""
    pad = 48  # 24 px of white on each side
    scale = min((FIG_BOX[0] - pad) / w, (FIG_BOX[1] - pad) / h)
    return f"width:{round(w * scale + pad)}px;height:{round(h * scale + pad)}px;max-width:none;max-height:none"


WIDE_FIG = 2.0      # a figure this many times wider than tall is shown larger than the frame and panned across
WIDE_HEIGHT = 640   # its height then (a 3:1 path diagram fitted to the width was a strip a quarter of the screen high,
                    # its words unreadable: the visual check stopped "你越管着孩子……", 2026-12-02)


def _fig_wide(size) -> int:
    """How far (px) a wide figure is panned to each side; 0 for one that fits."""
    try:
        w, h = float(size[0]), float(size[1])
    except (TypeError, ValueError, IndexError):
        return 0
    if w / h < WIDE_FIG:
        return 0
    shown = w * (WIDE_HEIGHT - 48) / h + 48
    return max(0, round((shown - 1080) / 2 + 40))


def _wide_size(size) -> str:
    w, h = float(size[0]), float(size[1])
    return (f"width:{round(w * (WIDE_HEIGHT - 48) / h + 48)}px;height:{WIDE_HEIGHT}px;max-width:none;max-height:none")


def pieces(text: str, highlight: str = "") -> str:
    """One span per character (Chinese) or per word (English) so GSAP can stagger them; the
    highlighted phrase gets a marker. A long Chinese line breaks after its comma."""
    text = str(text or "")
    english = latin(text)

    def spans(part: str) -> str:
        if english:
            return " ".join(f"<span>{esc(w)}</span>" for w in part.split())
        cut = len(text) > 8
        # a Latin word or a number stays one span, so a line never breaks inside it ("Nothing Ear Not | e", 2026-11-24)
        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.'’\-]*|\s+|.", part)
        return "".join((f"<span>{esc(c)}</span><br />" if c == "，" and cut else f"<span>{esc(c)}</span>")
                       if c.strip() else " " for c in tokens)

    if not english and "，" not in text and len(text) > 11:
        # a long Chinese line without a comma breaks where its meaning allows, as the cover does
        # ("耳机的充电盒也 | 能用来录音吗？" read badly, 2026-11-24; with a highlight too: "刷 | 手机" split, 2026-11-29)
        try:
            from app.services import douyin

            lines = douyin._title_lines(text, douyin._font("Black", 84), 900)
            if len(lines) == 2 and (not highlight or highlight not in text or any(highlight in line for line in lines)):
                return "<br />".join(pieces(line, highlight if highlight in line else "") if len(line) <= 11 else spans(line)
                                     for line in lines)
        except Exception:  # noqa: BLE001 (the browser's own wrapping then)
            pass
    if highlight and highlight in text:
        before, after = text.split(highlight, 1)
        # English words are spaced, but not before the punctuation that follows ("A link, not a cause")
        left = " " if english and before[-1:].isspace() else ""
        right = " " if english and after[:1].isspace() else ""
        return (f'{spans(before)}{left}<span class="hl">{spans(highlight)}<i class="mark"></i></span>'
                f'{right}{spans(after)}')
    return spans(text)


# ----------------------------------------------------------------------------- paper focus


def ocr_words(image: Path) -> list[dict]:
    tsv = subprocess.run(["tesseract", str(image), "-", "-l", "eng", "--psm", "4", "tsv"],
                         capture_output=True, text=True, check=True, timeout=120).stdout
    words = []
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if r.get("level") == "5" and (r.get("text") or "").strip():
            x, y, w, h = (int(r[k]) for k in ("left", "top", "width", "height"))
            words.append({"text": r["text"], "line": (r["block_num"], r["par_num"], r["line_num"]),
                          "box": (x, y, x + w, y + h)})
    return words


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def locate(quote: str, words: list[dict]) -> list[list[int]] | None:
    """One rectangle per page line covered by ``quote``; None when it is not on the page."""
    page = [_norm(w["text"]) for w in words]
    want = [t for t in (_norm(x) for x in str(quote or "").split()) if t]
    if len(want) < 4:
        return None
    match = difflib.SequenceMatcher(a=page, b=want, autojunk=False)
    blocks = [b for b in match.get_matching_blocks() if b.size]
    if not blocks or sum(b.size for b in blocks) < 0.85 * len(want):
        return None
    start, end = blocks[0].a, blocks[-1].a + blocks[-1].size
    if end - start > 1.3 * len(want):  # matched pieces scattered over the page
        return None
    rects: dict[tuple, list[int]] = {}
    for w in words[start:end]:
        x0, y0, x1, y1 = w["box"]
        r = rects.setdefault(w["line"], [x0, y0, x1, y1])
        r[0], r[1], r[2], r[3] = min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1)
    return sorted(rects.values(), key=lambda r: r[1])


# 视频号 review (2026-10-30): sex-act wording must not reach the screen; 出轨/吃醋 are fine
UNREVIEWABLE = re.compile(r"性接触|性行为|性关系|性生活|性交|做爱|上床|\bsex(?:ual|ually)?\b|\bintercourse\b", re.I)

FOCUS_PROMPT = """这是一条中文科普短视频，讲一篇论文。下面是论文页面上 OCR 出来的英文（摘要），和视频的口播稿。
请从英文里挑出最能支撑视频核心结论的一句（或半句），视频里会把它在论文页上用荧光笔划出来，并在下面配中文意思。

要求：
- quote：从英文里原样摘取，一字不改、连续的一段，12 到 30 个英文词；优先选和口播开头那个问题的答案直接相关的结论句；
- zh：这段英文的中文意思，忠实、口语化，不超过 26 个字，不加原文没有的内容。
- 视频号审核：zh 里不能有和性行为有关的字眼（如“性接触”“性行为”“性关系”），也不要选含 sex、sexual 的英文句；
  “出轨”“吃醋”“伴侣”可以用。

论文页文字：
{page}

口播稿：
{script}

只返回 JSON：{{"quote": "...", "zh": "..."}}"""


def find_focus(root: Path) -> dict | None:
    """The key sentence on the paper page (paper_focus.json, made once per task; an English version
    gets a copy from its Chinese video). None when there is no page or it cannot be read."""
    cached = root / "paper_focus.json"
    if cached.is_file():
        return json.loads(cached.read_text("utf-8")) or None
    image = root / "images" / "paper.png"
    if not image.is_file() or not shutil.which("tesseract"):
        return None
    from PIL import Image

    from app.services import storyboard_workflow as workflow

    words = ocr_words(image)
    lines: dict[tuple, list[str]] = {}
    for w in words:
        lines.setdefault(w["line"], []).append(w["text"])
    page = "\n".join(" ".join(ws) for ws in lines.values())
    script = json.loads((root / "plan.json").read_text("utf-8"))["full_voiceover"]
    problem, result = "", None
    for _ in range(3):
        answer = workflow._request_json(FOCUS_PROMPT.format(page=page, script=script) + problem,
                                        task_id=root.name, stage="paper-focus")
        answer = answer if isinstance(answer, dict) else {}
        rects = locate(str(answer.get("quote") or ""), words)
        if rects and 0 < len(str(answer.get("zh") or "")) <= 30 and not UNREVIEWABLE.search(f"{answer.get('quote')} {answer.get('zh')}"):
            result = {"quote": answer["quote"], "zh": answer["zh"], "rects": rects, "size": list(Image.open(image).size)}
            break
        problem = (f"\n\n上次的回答不能用（quote 在页面上找不到原文、zh 太长，或含和性有关的字眼）："
                   f"{json.dumps(answer, ensure_ascii=False)}。请重选。")
    cached.write_text(json.dumps(result or {}, ensure_ascii=False, indent=2), "utf-8")
    return result


def paper_geometry(focus: dict | None, gloss: bool = True) -> dict | None:
    """Window-space geometry for the push-in: the quoted lines' boxes, the zoom and the offset that
    brings them to FOCUS_AT without showing past the page; the gloss goes below the lines, or above
    them when they sit low in the window."""
    if not focus or not focus.get("rects"):
        return None
    k = CARD_W / focus["size"][0]
    rects = [[r[0] * k - 10, r[1] * k - 8, r[2] * k + 10, r[3] * k + 8] for r in focus["rects"]]
    ux0, uy0 = min(r[0] for r in rects), min(r[1] for r in rects)
    ux1, uy1 = max(r[2] for r in rects), max(r[3] for r in rects)
    z = max(1.15, min(2.2, 920 / max(1, ux1 - ux0)))
    page_h = focus["size"][1] * k
    x = min(0, max(CARD_W - CARD_W * z, FOCUS_AT[0] - z * (ux0 + ux1) / 2))
    y = min(0, max(CARD_H - page_h * z, FOCUS_AT[1] - z * (uy0 + uy1) / 2))
    top, bottom = CARD_TOP + y + z * uy0, CARD_TOP + y + z * uy1
    gloss_top = bottom + 50 if CARD_TOP + CARD_H - bottom >= 260 else top - 50 - 200
    return {"rects": [[round(v, 1) for v in r] for r in rects], "z": round(z, 3), "x": round(x, 1), "y": round(y, 1),
            "gloss_top": round(gloss_top - PAPER_TOP), "zh": focus.get("zh", "") if gloss else ""}


# ----------------------------------------------------------------------------- markup


def _badge(d: dict) -> str:
    """Journal and date on one amber pill: the date never breaks ("2025年11月发" / "表" on the 2026-11-02 cover),
    a long journal name shrinks and may take two lines beside it."""
    if not d.get("journal"):
        return ""
    room = 920 - 60 - 18 - units(d.get("date")) * 30
    size = fit(d.get("journal"), 46, room, 34)
    if units(d.get("journal")) * size > room:
        size = fit(d.get("journal"), 46, 2 * room, 28)
    return (f'<div class="badge"><b style="font-size:{size}px;max-width:{room:.0f}px">{esc(d.get("journal"))}</b>'
            f'<em>{esc(d.get("date"))}</em></div>')


def _source(s: dict) -> str:
    return f'<p class="src">{esc(s.get("source"))}</p>' if s.get("source") else ""


def _icon(s: dict, size: int = 150) -> str:
    return f'<div class="icon" style="font-size:{size}px">{esc(s.get("icon"))}</div>' if s.get("icon") else ""


def _head(text: str, size: int = 76, cls: str = "head") -> str:
    return f'<h2 class="{cls} chars" style="font-size:{fit_lines(text, size)}px">{pieces(text)}</h2>' if text else ""


BACKED = ("statement", "icon", "list", "compare", "number", "percent", "bars")  # words and figures over a picture
SPLIT = ("list", "compare", "number", "percent", "bars")  # over an animation these go to the top of the screen


def scene_markup(s: dict) -> str:
    kind = s["type"]
    inner = _scene_markup(s)
    if kind in SPLIT and s.get("clip"):
        # lists, numbers and comparisons over an animation: the cards at the top, smaller, the figures below them
        # (voxel_shots frames these shots "low"); centred, the cards sat on the figures' faces (2026-11-16)
        return f"""
      <div class="shade-top"></div><div class="split-wrap">{inner}</div>"""
    if kind in BACKED and s.get("clip"):  # words and figures over the shot's animation (the clip is its own element)
        return f"""
      <div class="shade-back"></div>{inner}"""
    if kind in BACKED and s.get("image"):
        # the shot's own picture behind the words, dimmed, slowly moving (2026-11-14: black cards with
        # only captions popping up were dull)
        return f"""
      <div class="photo back"><img src="assets/{esc(s["image"])}" alt="" /></div><div class="shade-back"></div>{inner}"""
    return inner


def _scene_markup(s: dict) -> str:
    kind, d = s["type"], s.get("data") or {}
    head, text = s.get("headline") or "", s.get("text") or ""
    if kind == "paper" and d.get("mode") == "hook" and d.get("academic"):
        # The academic style (2026-11-28, after a reference video): the claim in big type with its key words in
        # red, the researchers' portraits, the full citation under them; the paper's page dim behind. The last shot
        # is this card again, so the video runs on into its own start.
        # long names in smaller type ("Alexandra DiFeliceantonio" was cut and the video held back, 2026-12-03)
        faces = "".join(f'<div class="author"><img src="assets/{esc(a["image"])}" alt="" />'
                        f'<b style="font-size:{min(30, fit(a["name"], 30, 330, 18))}px">{esc(a["name"])}</b>'
                        f'<i style="font-size:{min(20, fit(a["place"], 20, 330, 14))}px">{esc(a["place"])}</i></div>'
                        for a in s.get("authors") or [])
        if s.get("lang") == "en":
            faces = "".join(f'<div class="author"><img src="assets/{esc(a["image"])}" alt="" />'
                            f'<b style="font-size:{min(28, fit(a["name"], 28, 256, 18))}px">{esc(a["name"])}</b>'
                            f'<i style="font-size:{min(19, fit(a["place"], 19, 256, 14))}px">{esc(a["place"])}</i></div>'
                            for a in s.get("authors") or [])  # the narrower portraits cut "Tyler VanderWeel" (2026-12-03)
            # YouTube Shorts: 92% swiped past (2026-12-03) a first frame of small print: the claim alone in very big type,
            # smaller portraits, no citation, the page darker behind
            return f"""
      <div class="acad-bg dim"><img src="assets/{esc(s.get('image') or 'paper.png')}" alt="" /></div>
      <div class="acad-shade"></div>
      <div class="acad-hook en">
        <p class="acad-journal">{esc(d.get("journal"))} · {esc(d.get("date"))}</p>
        <h1 class="acad-title chars" style="font-size:{fit_lines(head, 132, 980, 2, 84)}px">{pieces(head, d.get("highlight", ""))}</h1>
        <div class="acad-faces">{faces}</div>
      </div>"""
        return f"""
      <div class="acad-bg"><img src="assets/{esc(s.get('image') or 'paper.png')}" alt="" /></div>
      <div class="acad-shade"></div>
      <div class="acad-hook">
        <p class="acad-journal">{esc(d.get("journal"))} · {esc(d.get("date"))}</p>
        <h1 class="acad-title chars" style="font-size:{fit_lines(head, 100, 940, 2, 64)}px">{pieces(head, d.get("highlight", ""))}</h1>
        <div class="acad-faces">{faces}</div>
        <p class="acad-cite">{esc(d.get("citation"))}</p>
      </div>"""
    if kind == "figure":
        def _fig_card(s: dict, d: dict) -> str:
            pan = _fig_wide(d.get("size"))
            if pan:  # wide: larger than the frame, panned from its left to its right while it is talked about
                return (f'<div class="fig-card wide"><img src="assets/{esc(s.get("image"))}" alt="" data-pan="{pan}" '
                        f'style="{_wide_size(d.get("size"))}" /></div>')
            return f'<div class="fig-card"><img src="assets/{esc(s.get("image"))}" alt="" style="{_fig_size(d.get("size"))}" /></div>'

        return f"""
      <div class="acad-bg dim"><img src="assets/paper.png" alt="" /></div>
      <div class="acad-shade"></div>
      <div class="acad-top"><b>{esc(d.get("brand"))}</b><span>{esc(d.get("label") or "文章简介")}</span></div>
      {_fig_card(s, d)}"""
    if kind == "paper" and d.get("mode") == "hook":
        # The first frame is the paper's page, bright and readable; within a second the shot's picture
        # pops in over it and the page dims behind the question (2026-11-14: an eye-catching
        # picture in the first seconds, but the very first frame is the paper's page).
        faces = "".join(f'<div class="author"><img src="assets/{esc(a["image"])}" alt="" /><b>{esc(a["name"])}</b><i>{esc(a["place"])}</i></div>'
                        for a in s.get("authors") or [])
        faces = f'<div class="authors">{faces}</div>' if faces else ""
        if s.get("clip"):
            # the first frame is still the page; after half a second it gives way to the opening in 3D (the clip
            # plays under the shot), the question at the top over it (2026-11-18)
            return f"""
      <div class="page-bg"><img src="assets/{esc(s.get('image') or 'paper.png')}" alt="" />{faces}</div>
      <div class="shade-top hook-shade"></div>
      <div class="in hook-top">
        {_badge(d)}
        <h1 class="hook chars" style="font-size:{fit_lines(head, 92)}px">{pieces(head)}</h1>
        <div class="bar"></div>
      </div>"""
        card = (f'<div class="hook-photo"><img src="assets/{esc(s["hook_image"])}" alt="" /></div>' if s.get("hook_image") else "")
        return f"""
      <div class="page-bg"><img src="assets/{esc(s.get('image') or 'paper.png')}" alt="" />{faces}</div>
      <div class="shade"></div>
      <div class="in{' with-photo' if card else ''}">
        {_badge(d)}
        {card}
        <h1 class="hook chars" style="font-size:{fit_lines(head, 92 if card else 104)}px">{pieces(head)}</h1>
        <div class="bar"></div>
      </div>"""
    if kind == "paper":
        f = s.get("focus")
        lifts = bars = gloss = ""
        if f:
            lifts = "".join(
                f'<div class="lift" style="left:{r[0]}px;top:{r[1]}px;width:{r[2] - r[0]:.1f}px;height:{r[3] - r[1]:.1f}px;'
                f'background-image:url(assets/{esc(s.get("image") or "paper.png")});background-position:{-r[0]}px {-r[1]}px"></div>'
                for r in f["rects"])
            bars = "".join(
                f'<div class="hlbar" style="left:{r[0]}px;top:{r[1] + (r[3] - r[1]) * 0.12:.1f}px;width:{r[2] - r[0]:.1f}px;'
                f'height:{(r[3] - r[1]) * 0.8:.1f}px"></div>' for r in f["rects"])
            if f.get("zh"):
                gloss = f'<div class="gloss" style="top:{f["gloss_top"]}px"><span>{esc(f["zh"])}</span></div>'
        chip = "" if f else (f'<div class="chip low" style="font-size:{fit(head, 56, 860)}px">{esc(head)}</div>' if head else "")
        return f"""
      <div class="in paper-big">
        {_badge(d)}
        <div class="window"><div class="stage"><img src="assets/{esc(s.get('image') or 'paper.png')}" alt="" /><div class="veil"></div>{lifts}{bars}</div></div>
        {gloss}{chip}
      </div>"""
    if kind == "hook":
        photo = f'<div class="photo"><img src="assets/{esc(s["image"])}" alt="" /></div><div class="shade-hook"></div>' if s.get("image") else ""
        line = head or text
        return f"""
      {photo}
      <div class="in">
        <h1 class="hook chars" style="font-size:{fit_lines(line, 112)}px">{pieces(line)}</h1>
        <div class="bar"></div>
      </div>"""
    if kind == "statement":
        line = text or head
        return f"""
      <div class="in">{_icon(s)}<p class="stmt chars" style="font-size:{fit_lines(line, 110, 900, 2, 60)}px">{pieces(line, d.get('highlight', ''))}</p></div>"""
    if kind == "compare":
        def card(side: str, c: dict) -> str:
            value = str(c.get("value") or "")
            return (f'<div class="side {side}"><div class="ic">{esc(c.get("icon"))}</div>'
                    f'<div class="lb" style="font-size:{fit(c.get("label"), 46, 370)}px">{esc(c.get("label"))}</div>'
                    f'<div class="val" style="font-size:{fit(value, 64, 700)}px">{esc(value)}</div>'
                    f'<div class="nt">{esc(c.get("note"))}</div></div>')
        return f"""
      <div class="in">
        {_head(head)}
        <div class="cmp">{card('l', d.get('left') or {})}<div class="vs">VS</div>{card('r', d.get('right') or {})}</div>
        {_source(s)}
      </div>"""
    if kind == "list":
        marker = d.get("marker") or "✓"
        items = "".join(f'<li style="font-size:{fit(i, 70, 800)}px"><span class="mk{" no" if marker == "✗" else ""}">{esc(marker)}</span>'
                        f'<span>{esc(i)}</span></li>' for i in (d.get("items") or [])[:5])
        return f"""
      <div class="in">{_icon(s, 130)}{_head(head)}<ul class="list">{items}</ul></div>"""
    if kind in ("illustration", "ending") and (s.get("image") or s.get("clip")):
        photo = (f'<div class="photo"><img src="assets/{esc(s["image"])}" alt="" /></div><div class="shade-photo"></div>' if s.get("image")
                 else '<div class="shade-clip"></div>')
        credit = f'<div class="credit">{esc(s.get("credit"))}</div>' if s.get("credit") else ""
        if kind == "ending":
            return f"""
      {photo}
      <div class="in end-wrap">
        <h1 class="follow chars" style="font-size:{fit(d.get('title') or '关注我', 150, 940)}px">{pieces(d.get('title') or '关注我')}</h1>
        <p class="tagline">{esc(d.get('tagline') or '')}</p>
        <div class="btn">{esc(d.get('button') or '+ 关注')}</div>
      </div>"""
        chip = (f'<div class="chip" style="font-size:{fit((s.get("icon") or "") + head, 68, 860)}px">'
                f'{esc(s.get("icon"))} {esc(head)}</div>') if head else ""
        return f"""
      {photo}{credit}
      <div class="in ill-wrap">{chip}</div>"""
    if kind == "ending":
        return f"""
      <div class="in end-wrap">
        <h1 class="follow chars" style="font-size:{fit(d.get('title') or '关注我', 150, 940)}px">{pieces(d.get('title') or '关注我')}</h1>
        <p class="tagline">{esc(d.get('tagline') or '')}</p>
        <div class="btn">{esc(d.get('button') or '+ 关注')}</div>
      </div>"""
    if kind == "icon":
        return f"""
      <div class="in">
        <div class="emoji">{esc(s.get('icon') or '💡')}</div>
        {_head(head, 90, "head big")}
        <p class="sub" style="font-size:{fit(text, 52, 940)}px">{esc(text)}</p>
      </div>"""
    if kind == "number":
        tone = d.get("tone") if d.get("tone") in ("up", "down") else "neutral"
        arrow = {"down": "↓", "up": "↑"}.get(tone, "")
        target = d.get("count_to") or 0
        decimals = int(d.get("decimals") if d.get("decimals") is not None else (0 if float(target) == int(float(target)) else 1))
        shown = f"{d.get('prefix') or ''}{float(target):,.{decimals}f}{d.get('suffix') or ''}{arrow}"
        size = fit(shown, 230, 940)
        return f"""
      <div class="in">
        {_icon(s)}{_head(head)}
        <p class="label">{esc(d.get('label'))}</p>
        <div class="num {tone}" style="font-size:{size}px"><span class="unit">{esc(d.get('prefix'))}</span><span class="count">0</span><span class="unit">{esc(d.get('suffix'))}</span><span class="arrow">{arrow}</span></div>
        <p class="note">{esc(d.get('note'))}</p>
        {_source(s)}
      </div>"""
    if kind == "percent":
        tone = d.get("tone") if d.get("tone") in ("up", "down") else "neutral"
        display = d.get("display") or f"{round(float(d.get('value') or 0))}%"
        return f"""
      <div class="in">
        {_head(head)}
        <div class="ring {tone}"><svg width="460" height="460" viewBox="0 0 460 460">
          <circle cx="230" cy="230" r="170" fill="none" stroke="rgba(255,255,255,.12)" stroke-width="56"></circle>
          <circle class="arc" cx="230" cy="230" r="170" fill="none" stroke-width="56" transform="rotate(-90 230 230)"></circle></svg>
          <div class="ring-text"><b style="font-size:{fit(display, 96, 240)}px">{esc(display)}</b></div>
        </div>
        <p class="ring-label" style="font-size:{fit_lines(d.get('label'), 52, 900)}px">{esc(d.get('label'))}</p>
        {_source(s)}
      </div>"""
    if kind == "bars":
        items = (d.get("items") or [])[:5]
        top = max([abs(float(i.get("value") or 0)) for i in items] + [1e-9])
        width = 130 if len(items) > 3 else 170
        cols = "".join(
            f'<div class="col"><div class="disp c{n}" style="font-size:{fit(i.get("display") or i.get("value"), 58, 240)}px">'
            f'{esc(i.get("display") or i.get("value"))}</div>'
            f'<div class="bar-v c{n}" style="width:{width}px;height:{abs(float(i.get("value") or 0)) / top * 500:.0f}px"></div>'
            f'<div class="bl" style="font-size:{fit(i.get("label"), 48, 220)}px;max-width:{width + 60}px">{esc(i.get("label"))}</div></div>'
            for n, i in enumerate(items))
        return f"""
      <div class="in">{_head(head)}<div class="bars" style="gap:{40 if len(items) > 3 else 70}px">{cols}</div>{_source(s)}</div>"""
    if kind == "map":
        return f"""
      <div class="in">
        {_head(head)}
        <div class="pin-wrap"><div class="pulse"></div><svg class="pin" viewBox="0 0 60 80" width="180" height="240">
          <path d="M30,78 C30,78 4,46 4,28 A26,26 0 0 1 56,28 C56,46 30,78 30,78 Z" fill="#FF4D4F"></path><circle cx="30" cy="28" r="10" fill="#fff"></circle></svg></div>
        <div class="place" style="font-size:{fit(d.get('place'), 90)}px">{esc(d.get('place'))}</div>
        <p class="label" style="font-size:{fit(d.get('label'), 56)}px">{esc(d.get('label'))}</p>
        <div class="mapval" style="font-size:{fit(d.get('value'), 130)}px">{esc(d.get('value'))}</div>
        {_source(s)}
      </div>"""
    line = text or head
    return f"""
      <div class="in"><p class="stmt chars" style="font-size:{fit_lines(line, 110, 900, 2, 60)}px">{pieces(line)}</p></div>"""


# ----------------------------------------------------------------------------- audio, fonts


def duck_lane(captions: list[dict], total: float) -> list[dict]:
    """Remotion's ducking as a volume lane: music at 60% while words are spoken, 140% in pauses."""
    points, last = [], None
    for k in range(int(total / 0.2) + 1):
        t = round(k * 0.2, 2)
        speaking = sum(any(c["start"] - 0.1 <= t + j * 0.08 < c["end"] + 0.1 for c in captions) for j in range(-3, 4))
        v = round(1.4 - 0.8 * speaking / 7, 3)
        if v != last:
            if points and last is not None and points[-1]["t"] != round(t - 0.2, 2):
                points.append({"t": round(t - 0.2, 2), "v": last})  # hold, then move
            points.append({"t": t, "v": v})
            last = v
    return points[:512]


def font_faces(folder: Path, text: str) -> str:
    """Noto Sans CJK SC (Medium/Bold/Black) and Noto Color Emoji cut down to ``text``, as @font-face
    rules (HyperFrames only uses fonts the project declares)."""
    from fontTools import subset
    from fontTools.ttLib import TTFont

    folder.mkdir(parents=True, exist_ok=True)
    used = "".join(sorted(set(text) | set("0123456789+-.,%↓↑ VS")))
    rules = []
    for weight, name in ((500, "Medium"), (700, "Bold"), (900, "Black")):
        options = subset.Options()
        options.flavor = "woff2"
        options.layout_features = ["*"]
        font = TTFont(CJK_FONT.format(name), fontNumber=2)  # 2 = the SC face of the collection
        sub = subset.Subsetter(options)
        sub.populate(text=used)
        sub.subset(font)
        font.flavor = "woff2"
        font.save(folder / f"sans-{weight}.woff2")
        rules.append(f'      @font-face {{ font-family: "HF Sans"; font-weight: {weight}; '
                     f'src: url("assets/fonts/sans-{weight}.woff2") format("woff2"); }}')
    emoji = {c for c in text if ord(c) > 0x2100 and not 0x2E80 <= ord(c) <= 0xFFEF}
    if emoji and Path(EMOJI_FONT).is_file():
        font = TTFont(EMOJI_FONT)
        sub = subset.Subsetter(subset.Options())
        sub.populate(text="".join(emoji) + "️")
        sub.subset(font)
        font.save(folder / "emoji.ttf")
        rules.append('      @font-face { font-family: "HF Emoji"; src: url("assets/fonts/emoji.ttf") format("truetype"); }')
    return "\n".join(rules)


# ----------------------------------------------------------------------------- project


def build(root: Path, props: dict, focus: dict | None = None, lang: str = "zh") -> Path:
    """Write the HyperFrames project for ``props`` into root/hyperframes; returns its folder."""
    out = root / "hyperframes"
    assets = out / "assets"
    if assets.exists():
        shutil.rmtree(assets)
    assets.mkdir(parents=True)
    for f in (root / "public").glob("*"):
        if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".mp3", ".wav", ".mp4"):
            shutil.copy2(f, assets / f.name)
    total = props["durationInFrames"] / FPS
    geometry = paper_geometry(focus, gloss=lang != "en")
    scenes = [{**s, "start": s["from"] / FPS, "dur": s["frames"] / FPS,
               "focus": geometry if s["type"] == "paper" and (s.get("data") or {}).get("mode") not in ("hook", "scroll") else None}
              for s in props["scenes"]]
    captions = props["captions"]

    sections = "\n".join(
        f'    <section id="s{s["id"]}" class="clip scene t-{s["type"]}" data-start="{s["start"]:.3f}" '
        f'data-duration="{s["dur"]:.3f}" data-track-index="1">{scene_markup({**s, "lang": lang})}\n    </section>' for s in scenes)
    # a shot's block-figure animation plays under it, silent, as its own timed element
    clips = "\n".join(
        f'    <video id="v{s["id"]}" class="clip vclip" muted playsinline src="assets/{esc(s["clip"])}" data-start="{s["start"]:.3f}" '
        f'data-duration="{s["dur"]:.3f}" data-track-index="21"></video>' for s in scenes if s.get("clip"))
    caps = []
    # English (YouTube Shorts, TikTok): higher and narrower, left of the like/comment/share column and above the channel
    # row - at 1530 px the phone page covered them (2026-12-02)
    cap_style, cap_width = ("top:1330px;right:120px;", 760) if lang == "en" else ("", 960)
    for i, c in enumerate(captions):
        end = captions[i + 1]["start"] if i + 1 < len(captions) else max(c["end"], min(total, c["end"] + 0.4))
        caps.append(f'    <div id="c{i}" class="clip cap" data-start="{c["start"]:.3f}" data-duration="{max(0.1, end - c["start"]):.3f}" '
                    f'data-track-index="2"><div class="cap-in" style="{cap_style}font-size:{fit(c["text"], 62, cap_width)}px">'
                    f'<span class="txt">{esc(c["text"])}</span></div></div>')
    lane = json.dumps({"version": 1, "lanes": [{"target": "volume", "points": duck_lane(captions, total)}]})
    audio = [f'    <audio id="voice" src="assets/{esc(props["voice"])}" data-start="0" data-track-index="3" data-volume="1"></audio>']
    if props.get("bgm"):
        audio.append(f'    <audio id="bgm" src="assets/{esc(props["bgm"])}" data-start="0" data-duration="{total:.3f}" '
                     f'data-track-index="4" data-volume="{MONO_GAIN * float(props.get("bgmVolume") or 0.12):.3f}" data-fade-out="1.2" '
                     f'data-automation="{esc(lane)}"></audio>')
    for i, fx in enumerate(props.get("sfx") or []):
        start = fx["from"] / FPS
        length = _seconds(assets / fx["file"]) or 1.0
        audio.append(f'    <audio id="fx{i}" src="assets/{esc(fx["file"])}" data-start="{start:.3f}" '
                     f'data-duration="{max(0.1, min(length, total - start)):.3f}" data-track-index="{5 + i}" '
                     f'data-volume="{MONO_GAIN * float(fx["volume"]):.3f}"></audio>')

    data = {"total": total, "captions": [{"start": c["start"], "end": c["end"]} for c in captions],
            "scenes": [{"id": s["id"], "type": s["type"], "start": s["start"], "dur": s["dur"], "n": n,
                        "backed": s["type"] in BACKED and bool(s.get("image")) and not s.get("clip"), "photo": bool(s.get("hook_image")), "clip": bool(s.get("clip")),
                        "mode": (s.get("data") or {}).get("mode", ""), "focus": s.get("focus"),
                        "academic": bool((s.get("data") or {}).get("academic")),
                        "count": float((s.get("data") or {}).get("count_to") or 0),
                        "decimals": _decimals(s), "share": _share(s)} for n, s in enumerate(scenes)]}
    page = (TEMPLATE.replace("%TOTAL%", f"{total:.3f}").replace("%SECTIONS%", clips + "\n" + sections)
            .replace("%CAPTIONS%", "\n".join(caps)).replace("%AUDIO%", "\n".join(audio))
            .replace("%DATA%", json.dumps(data, ensure_ascii=False))
            .replace("%CARD_W%", str(CARD_W)).replace("%CARD_H%", str(CARD_H)).replace("%PAPER_TOP%", str(PAPER_TOP)))
    shown = re.sub(r"<[^>]+>", "", page.split("<body>", 1)[1].split("<script>", 1)[0])
    page = page.replace("%FONTFACES%", font_faces(assets / "fonts", html.unescape(shown)))
    (out / "index.html").write_text(page, "utf-8")
    (out / "hyperframes.json").write_text(json.dumps({"paths": {"assets": "assets"}, "media": {"autoProxy": True}}, indent=2), "utf-8")
    (out / "meta.json").write_text(json.dumps({"id": root.name, "name": root.name}, indent=2), "utf-8")
    return out


def _decimals(s: dict) -> int:
    d = s.get("data") or {}
    if d.get("decimals") is not None:
        return int(d["decimals"])
    target = float(d.get("count_to") or 0)
    return 0 if target == int(target) else 1


def _share(s: dict) -> float:
    try:
        return min(1.0, max(0.0, float((s.get("data") or {}).get("value") or 50) / 100))
    except (TypeError, ValueError):
        return 0.5


def _seconds(path: Path) -> float:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=30).stdout
        return float(out.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def render(root: Path, props: dict, cfg: dict) -> Path:
    """The MP4 for ``props`` at root/output/final_video.mp4, drawn by HyperFrames."""
    lang = "en" if (root / "lang.txt").is_file() else "zh"
    focus = None
    if any(s["type"] == "paper" and (s.get("data") or {}).get("mode") != "hook" for s in props["scenes"]):
        try:
            focus = find_focus(root)
        except Exception as exc:  # the plain paper window still works
            logger.warning(f"paper focus skipped: {type(exc).__name__}: {exc}")
    project = build(root, props, focus, lang)
    output = root / "output" / "final_video.mp4"
    partial = root / "output" / ".final_video.partial.mp4"
    partial.unlink(missing_ok=True)
    npx = shutil.which("npx") or "/usr/bin/npx"
    env = {**os.environ, "DO_NOT_TRACK": "1", "HYPERFRAMES_SKIP_SKILLS": "1", "CI": "1"}
    command = [npx, "--yes", f"hyperframes@{VERSION}", "render", "--output", str(partial)]
    # 2026-11-01: one render failed with "Parallel worker cancelled" and passed when simply run again;
    # the second try uses fewer Chrome workers
    for workers in ("auto", "2"):
        partial.unlink(missing_ok=True)
        result = subprocess.run([*command, "--workers", workers], cwd=project, env=env, capture_output=True, text=True,
                                timeout=int(cfg.get("hyperframes_timeout", 1800)))
        if result.returncode == 0 and partial.is_file() and partial.stat().st_size >= 100_000:
            break
        tail = (result.stderr or result.stdout or "")[-800:]
        logger.warning(f"hyperframes render failed with {workers} workers ({result.returncode}): {tail[-300:]}")
    else:
        raise RuntimeError(f"hyperframes render failed ({result.returncode}): {tail}")
    partial.replace(output)
    shutil.rmtree(project / ".hyperframes", ignore_errors=True)  # its check/snapshot artifacts
    shutil.rmtree(project / "assets", ignore_errors=True)  # copies of public/; build() makes them again
    (root / "renderer.txt").write_text(f"hyperframes {VERSION}\n", "utf-8")
    logger.info(f"hyperframes render done: {output}")
    return output


TEMPLATE = r"""<!doctype html>
<html lang="zh-CN" data-resolution="portrait">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1080, height=1920" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
%FONTFACES%
      :root {
        --ground: #0a0e1a; --ink: #f6f3ec; --muted: #a9b3c6; --amber: #ffc53d; --coral: #ff6b5b; --blue: #5aa9ff;
        --green: #2ecc71; --red: #ff4d4f; --purple: #b07cff;
        --font: "HF Sans", "HF Emoji", sans-serif;
      }
      * { margin: 0; padding: 0; box-sizing: border-box; }
      html, body { width: 1080px; height: 1920px; overflow: hidden; background: var(--ground); }
      #root { position: relative; width: 1080px; height: 1920px; overflow: hidden; font-family: var(--font); color: var(--ink); }
      .clip { position: absolute; inset: 0; }

      #bg { position: absolute; inset: 0; z-index: 0; background: radial-gradient(120% 80% at 50% 0%, #16213d 0%, var(--ground) 60%); }
      .orb { position: absolute; width: 900px; height: 900px; border-radius: 50%; filter: blur(120px); opacity: .55; }
      #orb1 { left: -300px; top: 100px; background: #2b3f8f; }
      #orb2 { right: -350px; top: 900px; background: #6a3b1f; }
      #grid { position: absolute; inset: 0; opacity: .07;
        background-image: linear-gradient(#fff 1px, transparent 1px), linear-gradient(90deg, #fff 1px, transparent 1px);
        background-size: 90px 90px; }
      #progress { position: absolute; left: 0; top: 0; width: 1080px; height: 10px; background: var(--amber); transform-origin: 0 50%; z-index: 50; }

      .scene { display: flex; align-items: center; justify-content: center; z-index: 5; }
      .in { position: relative; width: 100%; padding: 0 80px 420px; display: flex; flex-direction: column; align-items: center; text-align: center; }
      .chars > span, .hl > span { display: inline-block; }
      .hl { position: relative; display: inline-block; color: var(--amber); isolation: isolate; }
      .mark { position: absolute; left: -4px; right: -4px; bottom: 6px; height: 22px; background: rgba(255,197,61,.28); border-radius: 6px; transform-origin: 0 50%; z-index: -1; }
      .icon { line-height: 1; margin-bottom: 26px; }

      .acad-bg { position: absolute; inset: 0; overflow: hidden; }
      .acad-bg img { width: 100%; height: 100%; object-fit: cover; filter: blur(6px) brightness(.38) saturate(.6); transform: scale(1.08); }
      .acad-bg.dim img { filter: blur(10px) brightness(.25) saturate(.4); }
      .acad-shade { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(8,12,24,.35), rgba(8,12,24,.7)); }
      .acad-hook { position: absolute; left: 0; right: 0; top: 150px; padding: 0 64px; display: flex; flex-direction: column; align-items: center; text-align: center; }
      .acad-journal { font-size: 34px; font-weight: 700; color: #fcc436; margin: 0 0 26px; letter-spacing: .02em; }
      .acad-title { font-weight: 900; line-height: 1.22; color: #fff; margin: 0; text-shadow: 0 6px 30px rgba(0,0,0,.7); text-wrap: balance; }
      .acad-title .hl { color: #ff4b4b; }
      .acad-title .hl .mark { display: none; }
      .acad-faces { display: flex; justify-content: center; gap: 36px; margin-top: 70px; }
      .acad-faces .author { width: 360px; background: #fff; padding: 8px; box-shadow: 0 18px 50px rgba(0,0,0,.45); }
      .acad-faces .author img { width: 344px; height: 420px; object-fit: cover; object-position: 50% 15%; display: block; }
      .acad-hook.en { bottom: 640px; justify-content: center; }  /* centred above the English captions (top 1330) */
      .acad-hook.en .acad-journal { font-size: 36px; margin-bottom: 34px; }
      .acad-hook.en .acad-faces { margin-top: 56px; }
      .acad-hook.en .acad-faces .author { width: 290px; }
      .acad-hook.en .acad-faces .author img { width: 274px; height: 330px; }
      .acad-faces .author b { display: block; background: #0d101c; color: #fff; font-size: 30px; font-weight: 900; padding: 10px 6px 2px; }
      .acad-faces .author i { display: block; background: #0d101c; color: #fcc436; font-style: normal; font-size: 20px; font-weight: 700; padding: 0 8px 10px; }
      .acad-cite { margin-top: 48px; font-size: 24px; line-height: 1.45; color: rgba(255,255,255,.82); text-align: left; max-width: 950px; }
      .acad-top { position: absolute; top: 110px; left: 60px; right: 60px; display: flex; justify-content: space-between; align-items: baseline; color: #fff; }
      .acad-top b { font-size: 40px; font-weight: 900; }
      .acad-top span { font-size: 44px; font-weight: 900; color: #fcc436; }
      .fig-card { position: absolute; left: 50px; right: 50px; top: 220px; height: 1180px;
                  display: flex; align-items: center; justify-content: center; }
      /* the white paper only as big as the figure (a wide figure in a tall white card left half of it blank, 2026-11-28) */
      .fig-card img { max-width: 100%; max-height: 94%; object-fit: contain; display: block; box-sizing: border-box;
                      background: #fff; padding: 24px; border-radius: 16px; box-shadow: 0 24px 70px rgba(0,0,0,.5); }
      .fig-card.wide { left: 0; right: 0; overflow: visible; }
      .page-bg { position: absolute; inset: 0; overflow: hidden; }
      .page-bg img { width: 100%; height: 100%; object-fit: cover; }
      .shade { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(10,14,26,.55) 0%, rgba(10,14,26,.88) 30%, rgba(10,14,26,.9) 60%, rgba(10,14,26,.96) 100%); }
      .in.with-photo { padding-bottom: 300px; }
      .in.with-photo .badge { margin-bottom: 34px; }
      .hook-photo { width: 820px; height: 700px; border-radius: 44px; overflow: hidden; margin-bottom: 44px; border: 8px solid #fff;
        box-shadow: 0 40px 110px rgba(0,0,0,.7); transform-origin: 50% 60%; }
      .hook-photo img { width: 100%; height: 100%; object-fit: cover; }
      .vclip { z-index: 3; width: 1080px; height: 1920px; object-fit: cover; }
      .shade-clip { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(10,14,26,.38) 0%, rgba(10,14,26,0) 22%, rgba(10,14,26,0) 70%, rgba(10,14,26,.5) 100%); }
      .photo.back img { filter: saturate(.95) brightness(.82); }
      .shade-back { position: absolute; inset: 0; background:
        radial-gradient(85% 46% at 50% 40%, rgba(8,11,22,.66) 0%, rgba(8,11,22,.40) 60%, rgba(8,11,22,.12) 100%),
        linear-gradient(180deg, rgba(8,11,22,.30) 0%, rgba(8,11,22,0) 26%, rgba(8,11,22,0) 62%, rgba(8,11,22,.72) 100%); }
      .scene .photo.back + .shade-back + .in { text-shadow: 0 4px 26px rgba(0,0,0,.85); }
      .shade-top { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(8,11,22,.82) 0%, rgba(8,11,22,.62) 34%, rgba(8,11,22,0) 50%, rgba(8,11,22,0) 76%, rgba(8,11,22,.5) 100%); }
      .authors { position: absolute; left: 0; right: 0; top: 820px; display: flex; justify-content: center; gap: 40px; }
      .author { width: 330px; background: #fff; padding: 8px; box-shadow: 0 18px 50px rgba(0,0,0,.35); }
      .author img { width: 314px; height: 380px; object-fit: cover; object-position: 50% 15%; display: block; }
      .author b { display: block; background: #0d101c; color: #fff; font-size: 30px; font-weight: 900; text-align: center; padding: 10px 6px 2px; white-space: nowrap; overflow: hidden; }
      .author i { display: block; background: #0d101c; color: #fcc436; font-style: normal; font-size: 20px; line-height: 1.2; font-weight: 700; text-align: center; padding: 2px 8px 10px; white-space: normal; overflow: hidden; max-height: 58px; }
      .hook-top { position: absolute; top: 130px; left: 0; padding: 0 70px; }
      .hook-top .hook { text-shadow: 0 6px 30px rgba(0,0,0,.85); }
      .split-wrap { position: absolute; left: 0; right: 0; top: 110px; transform: scale(.74); transform-origin: 50% 0; }
      .split-wrap .in { padding: 0 60px; text-shadow: 0 4px 26px rgba(0,0,0,.85); }
      .shade-hook { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(5,7,15,.25) 20%, rgba(5,7,15,.88) 75%); }
      .badge { display: inline-flex; align-items: center; gap: 18px; max-width: 920px; padding: 14px 30px; border-radius: 999px; background: var(--amber); color: #1b1300; margin-bottom: 48px; }
      .badge b { font-size: 46px; font-weight: 900; line-height: 1.15; text-wrap: balance; text-align: left; }
      .badge em { font-style: normal; font-size: 30px; font-weight: 700; opacity: .8; white-space: nowrap; }
      .hook { font-weight: 900; line-height: 1.2; letter-spacing: .01em; text-wrap: balance; text-shadow: 0 6px 30px rgba(0,0,0,.6); }
      .bar { width: 220px; height: 14px; border-radius: 7px; background: var(--amber); margin-top: 46px; }

      .paper-big { position: absolute; top: %PAPER_TOP%px; left: 0; padding: 0; perspective: 1800px; }
      .paper-big .badge { margin-bottom: 26px; }
      .window { position: relative; width: %CARD_W%px; height: %CARD_H%px; overflow: hidden; border-radius: 24px; background: #fff;
        box-shadow: 0 40px 100px rgba(0,0,0,.6); transform-origin: 50% 100%; }
      .stage { position: absolute; left: 0; top: 0; width: %CARD_W%px; transform-origin: 0 0; }
      .stage img { width: %CARD_W%px; display: block; }
      .veil { position: absolute; inset: 0; background: #fff; opacity: 0; }
      .lift { position: absolute; background-size: %CARD_W%px auto; background-repeat: no-repeat; }
      .hlbar { position: absolute; background: rgba(255, 197, 61, .62); mix-blend-mode: multiply; transform-origin: 0 50%; border-radius: 6px; }
      .gloss { position: absolute; left: 0; right: 0; display: flex; justify-content: center; padding: 0 60px; }
      .gloss span { display: inline-block; padding: 22px 34px; border-radius: 22px; background: rgba(10,14,26,.92); border: 3px solid var(--amber);
        color: #fff; font-size: 52px; font-weight: 900; line-height: 1.35; text-wrap: balance; box-shadow: 0 18px 50px rgba(0,0,0,.5); }
      .chip { display: inline-block; padding: 16px 36px; border-radius: 18px; background: var(--amber); color: #1b1300; font-weight: 900; box-shadow: 0 16px 40px rgba(0,0,0,.4); }
      .chip.low { margin-top: -70px; position: relative; }  /* on the card's bottom edge; lower, it met the captions (2026-11-16) */

      .stmt { font-weight: 900; line-height: 1.3; text-wrap: balance; }
      .head { font-weight: 900; line-height: 1.25; margin-bottom: 50px; text-wrap: balance; }
      .head.big { margin: 40px 0 26px; }
      .sub { color: var(--muted); font-weight: 500; }

      .cmp { display: flex; align-items: stretch; position: relative; }
      .side { width: 420px; min-height: 470px; padding: 40px 26px; border-radius: 30px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 18px;
        background: rgba(255,255,255,.06); border: 4px solid var(--blue); }
      .side.r { border-color: var(--amber); margin-left: 40px; }
      .side .ic { font-size: 110px; line-height: 1; }
      .side .lb { font-weight: 900; color: var(--blue); }
      .side.r .lb { color: var(--amber); }
      .side .val { font-weight: 900; line-height: 1.2; text-wrap: balance; }
      .side .nt { font-size: 34px; color: var(--muted); }
      .vs { position: absolute; left: 50%; top: 50%; width: 120px; height: 120px; margin: -60px 0 0 -60px; border-radius: 50%; background: #d93f3f; color: #fff;
        display: grid; place-items: center; font-size: 48px; font-weight: 900; box-shadow: 0 10px 30px rgba(0,0,0,.5); z-index: 2; }

      .list { list-style: none; display: flex; flex-direction: column; gap: 34px; align-items: flex-start; text-align: left; }
      .list li { font-weight: 800; display: flex; align-items: center; gap: 26px; }
      .list .mk { flex: none; display: inline-grid; place-items: center; width: 84px; height: 84px; border-radius: 50%; background: var(--green); color: #06210f; font-size: 50px; font-weight: 900; }
      .list .mk.no { background: var(--red); color: #fff; }

      .photo { position: absolute; inset: 0; overflow: hidden; }
      .photo img { width: 100%; height: 100%; object-fit: cover; }
      .shade-photo { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(10,14,26,.55) 0%, rgba(10,14,26,0) 28%, rgba(10,14,26,0) 62%, rgba(10,14,26,.85) 100%); }
      .ill-wrap { position: absolute; top: 170px; padding: 0; }
      .credit { position: absolute; right: 30px; top: 40px; max-width: 640px; text-align: right; font-size: 22px; color: rgba(255,255,255,.8); z-index: 3; }

      .emoji { font-size: 230px; line-height: 1; }
      .label { font-size: 46px; color: var(--muted); font-weight: 500; }
      .num { display: flex; align-items: baseline; justify-content: center; font-weight: 900; line-height: 1.1; margin: 10px 0; color: var(--amber); white-space: nowrap; }
      .num.down { color: var(--red); }
      .num.up { color: var(--green); }
      .num .unit { font-size: .52em; }
      .num .arrow { font-size: .65em; margin-left: 16px; }
      .note { font-size: 48px; font-weight: 700; }
      .src { margin-top: 40px; font-size: 28px; color: var(--muted); }

      .ring { position: relative; width: 460px; height: 460px; }
      .ring .arc { stroke: var(--amber); stroke-dasharray: 1068.14; stroke-dashoffset: 1068.14; }
      .ring.down .arc { stroke: var(--red); }
      .ring.up .arc { stroke: var(--green); }
      .ring-text { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; }
      .ring-text b { font-weight: 900; color: var(--amber); }
      .ring.down .ring-text b { color: var(--red); }
      .ring.up .ring-text b { color: var(--green); }
      .ring-label { margin-top: 30px; color: var(--muted); font-weight: 700; max-width: 920px; text-wrap: balance; }

      .bars { display: flex; align-items: flex-end; height: 720px; }
      .col { display: flex; flex-direction: column; align-items: center; }
      .disp { font-weight: 900; margin-bottom: 14px; }
      .bar-v { border-radius: 16px 16px 0 0; transform-origin: 50% 100%; }
      .bl { color: #fff; margin-top: 18px; text-align: center; }
      .c0 { color: var(--amber); } .bar-v.c0 { background: var(--amber); }
      .c1 { color: var(--blue); } .bar-v.c1 { background: var(--blue); }
      .c2 { color: var(--purple); } .bar-v.c2 { background: var(--purple); }
      .c3 { color: var(--green); } .bar-v.c3 { background: var(--green); }
      .c4 { color: var(--red); } .bar-v.c4 { background: var(--red); }

      .pin-wrap { position: relative; width: 300px; height: 300px; display: flex; justify-content: center; align-items: flex-end; }
      .pulse { position: absolute; bottom: -10px; width: 200px; height: 60px; border-radius: 50%; border: 6px solid rgba(255,77,79,.6); }
      .place { font-weight: 900; margin-top: 40px; }
      .mapval { font-weight: 900; color: var(--amber); margin-top: 10px; }

      .end-wrap .follow { font-weight: 900; text-shadow: 0 8px 40px rgba(0,0,0,.7); }
      .tagline { font-size: 58px; font-weight: 700; margin: 24px 0 56px; text-shadow: 0 4px 20px rgba(0,0,0,.8); }
      .btn { padding: 24px 70px; border-radius: 999px; background: var(--amber); color: #1b1300; font-size: 64px; font-weight: 900; box-shadow: 0 16px 50px rgba(255,197,61,.45); }

      /* captions: a dark pill, the words fill amber as they are spoken */
      .cap { z-index: 20; }
      .cap-in { position: absolute; left: 0; right: 0; margin: 0 auto; width: fit-content; top: 1530px; white-space: nowrap;
        padding: 16px 34px; border-radius: 22px; background: rgba(6,9,18,.72); font-weight: 900; letter-spacing: .02em; }
      .cap-in .txt { background: linear-gradient(90deg, var(--amber) 0 50%, #fff 50% 100%); background-size: 200% 100%;
        background-position: 100% 0; -webkit-background-clip: text; background-clip: text; color: transparent; }
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="%TOTAL%" data-width="1080" data-height="1920">
    <div id="bg" class="clip" data-start="0" data-duration="%TOTAL%" data-track-index="0"><div id="orb1" class="orb"></div><div id="orb2" class="orb"></div><div id="grid"></div></div>
%SECTIONS%
%CAPTIONS%
    <div id="progress" class="clip" data-start="0" data-duration="%TOTAL%" data-track-index="20"></div>
%AUDIO%
    </div>
    <script>
      const D = %DATA%;
      const tl = gsap.timeline({ paused: true });
      const q = (s) => Array.from(document.querySelectorAll(s));
      function T(target, from, to, at) {
        const els = typeof target === "string" ? q(target) : Array.isArray(target) ? target : (target ? [target] : []);
        if (els.length) tl.fromTo(els, from, to, at);
      }

      T("#orb1", { x: -120, y: -80 }, { x: 260, y: 420, duration: D.total, ease: "sine.inOut" }, 0);
      T("#orb2", { x: 120, y: 160 }, { x: -260, y: -260, duration: D.total, ease: "sine.inOut" }, 0);
      T("#progress", { scaleX: 0 }, { scaleX: 1, duration: D.total, ease: "none" }, 0);

      function pop(sel, at, opts) {
        const els = q(sel);
        if (!els.length) return at;
        const step = Math.min(0.045, 0.7 / els.length);
        T(els, { opacity: 0, y: 46, scale: 0.86 },
          Object.assign({ opacity: 1, y: 0, scale: 1, duration: 0.42, ease: "back.out(2)", stagger: step }, opts || {}), at);
        return at + step * els.length;
      }
      function fade(sel, at, from) {
        if (q(sel).length) T(sel, Object.assign({ opacity: 0, y: 30 }, from || {}), { opacity: 1, y: 0, scale: 1, duration: 0.4, ease: "power2.out" }, at);
      }

      for (const s of D.scenes) {
        const S = "#s" + s.id, t = s.start, d = s.dur;
        if (t > 0 && !(s.type === "paper" && s.mode !== "hook")) T(S + " .in", { opacity: 0 }, { opacity: 1, duration: 0.25, ease: "power1.out" }, t);
        if (s.backed) {  // the picture behind the words keeps moving, a different way each shot
          const moves = [[{ scale: 1.22, x: -40 }, { scale: 1.06, x: 40 }], [{ scale: 1.05, y: 30 }, { scale: 1.22, y: -40 }],
                         [{ scale: 1.2, x: 50 }, { scale: 1.08, x: -40 }], [{ scale: 1.08, y: -30 }, { scale: 1.24, y: 30 }]][s.n % 4];
          T(S + " .photo.back img", moves[0], Object.assign({ duration: d, ease: "none" }, moves[1]), t);
          T(S + " .photo.back", { opacity: 0 }, { opacity: 1, duration: 0.35, ease: "power1.out" }, t);
        }
        if (s.type === "paper" && s.mode === "hook" && s.academic) {
          T(S + " .acad-bg img", { scale: 1.08 }, { scale: 1.16, duration: d, ease: "none" }, t);
          if (t < 0.05) {
            // the very first frame is the cover and the preview: the whole card is there at once (the English version
            // was held back for a first frame with half a title, 2026-11-28); only a slow settle
            T(S + " .acad-title, " + S + " .acad-faces, " + S + " .acad-cite, " + S + " .acad-journal", { scale: 1.03 }, { scale: 1, duration: 0.8, ease: "power2.out" }, t);
          } else {
            fade(S + " .acad-journal", t + 0.05, { y: -30 });
            pop(S + " .acad-title > span", t + 0.1);
            T(S + " .acad-faces .author", { scale: 0.6, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.45, ease: "back.out(1.6)", stagger: 0.12 }, t + 0.35);
            fade(S + " .acad-cite", t + 0.6);
          }
        } else if (s.type === "figure") {
          fade(S + " .acad-top", t + 0.02, { y: -30 });
          T(S + " .fig-card", { y: 80, opacity: 0, scale: 0.96 }, { y: 0, opacity: 1, scale: 1, duration: 0.45, ease: "power3.out" }, t + 0.05);
          // small moves: the figure carries its own white paper now, and a 1.12 zoom pushed a tall one over the top bar (2026-11-29)
          const pan = [[{ scale: 1.0 }, { scale: 1.05 }], [{ scale: 1.05, y: -12 }, { scale: 1.0, y: 0 }], [{ scale: 1.0, x: -14 }, { scale: 1.04, x: 14 }]][s.n % 3];
          const wide = document.querySelector(S + " .fig-card.wide img");
          if (wide) {  // a wide figure: from its left part to its right part
            const px = Number(wide.dataset.pan) || 0;
            T(S + " .fig-card img", { x: px }, { x: -px, duration: Math.max(0.5, d - 0.3), ease: "sine.inOut" }, t + 0.3);
          } else {
            T(S + " .fig-card img", pan[0], Object.assign({ duration: d, ease: "sine.inOut" }, pan[1]), t);
          }
        } else if (s.type === "paper" && s.mode === "hook" && s.clip) {
          // the page, bright, for half a second; then it fades and the 3D opening under it shows, the question on top
          T(S + " .page-bg img", { scale: 1.0 }, { scale: 1.04, duration: 0.6, ease: "power1.out" }, t);
          T(S + " .page-bg", { opacity: 1 }, { opacity: 0, duration: 0.3, ease: "power1.in" }, t + 0.5);
          T(S + " .hook-shade", { opacity: 0 }, { opacity: 1, duration: 0.3, ease: "power1.out" }, t + 0.5);
          T(S + " .badge", { y: -50, opacity: 0 }, { y: 0, opacity: 1, duration: 0.35, ease: "power3.out" }, t + 0.1);
          const done = pop(S + " .hook > span", t + 0.6);
          T(S + " .bar", { scaleX: 0 }, { scaleX: 1, duration: 0.5, ease: "power3.out" }, done + 0.2);
        } else if (s.type === "paper" && s.mode === "hook") {
          // from the whole page inwards: starting zoomed in cut the journal name off at the left edge of the first frame
          T(S + " .page-bg img", { scale: 1.0 }, { scale: 1.06, duration: d, ease: "power1.out" }, t);
          // bright page first; it dims as the picture and the question arrive
          T(S + " .page-bg img", { filter: "saturate(1) brightness(1)" }, { filter: "saturate(.5) brightness(.42)", duration: 0.5, ease: "power1.inOut" }, t + (s.photo ? 0.55 : 0.05));
          T(S + " .shade", { opacity: 0 }, { opacity: 1, duration: 0.5, ease: "power1.inOut" }, t + (s.photo ? 0.55 : 0.05));
          T(S + " .badge", { y: -50, opacity: 0 }, { y: 0, opacity: 1, duration: 0.35, ease: "power3.out" }, t + 0.1);
          if (s.photo) {
            T(S + " .hook-photo", { scale: 0.2, rotation: -8, opacity: 0 }, { scale: 1, rotation: 0, opacity: 1, duration: 0.55, ease: "back.out(1.7)" }, t + 0.6);
            T(S + " .hook-photo img", { scale: 1.25 }, { scale: 1.03, duration: Math.max(1, d - 0.6), ease: "power1.out" }, t + 0.6);
          }
          const done = pop(S + " .hook > span", t + (s.photo ? 0.95 : 0.1));
          T(S + " .bar", { scaleX: 0 }, { scaleX: 1, duration: 0.5, ease: "power3.out" }, done + 0.2);
        } else if (s.type === "paper") {
          const f = s.focus;
          T(S + " .badge", { y: -60, opacity: 0 }, { y: 0, opacity: 1, duration: 0.45, ease: "power3.out" }, t + 0.05);
          T(S + " .window", { y: 700, rotationX: 32, opacity: 0 }, { y: 0, rotationX: 0, opacity: 1, duration: 0.85, ease: "power3.out" }, t + 0.1);
          if (f) {
            const bars = q(S + " .hlbar");
            T(S + " .stage", { x: 0, y: 0, scale: 1 }, { x: f.x, y: f.y, scale: f.z, duration: 1.3, ease: "power2.inOut" }, t + 1.0);
            T(S + " .veil", { opacity: 0 }, { opacity: 0.66, duration: 0.5, ease: "power1.out" }, t + 1.9);
            const step = Math.min(0.32, 1.4 / Math.max(1, bars.length));
            bars.forEach((bar, i) => T(bar, { scaleX: 0 }, { scaleX: 1, duration: step + 0.08, ease: "power1.inOut" }, t + 2.2 + i * step));
            fade(S + " .gloss span", t + 2.3 + bars.length * step, { y: 40, scale: 0.85 });
          } else {
            // no sentence to push into: the page scrolls on; a later shot starts further down the page
            // (not far: a page whose text ends early would scroll into blank paper, 2026-11-16)
            const from = s.mode === "scroll" ? -40 - 60 * (s.n % 2) : 0;
            T(S + " .stage", { y: from }, { y: from - Math.min(260, 70 * d), duration: Math.max(1, d - 0.6), ease: "sine.inOut" }, t + 0.5);
            fade(S + " .chip", t + 0.6, { scale: 0.6 });
          }
          T(S + " .window", { scale: 1 }, { scale: 1.025, duration: Math.max(0.5, d - 2.4), ease: "none" }, t + 2.4);
        } else if (s.type === "hook") {
          T(S + " .photo img", { scale: 1.18 }, { scale: 1.02, duration: d, ease: "power1.out" }, t);
          const done = pop(S + " .hook > span", t + 0.05);
          T(S + " .bar", { scaleX: 0 }, { scaleX: 1, duration: 0.5, ease: "power3.out" }, done + 0.2);
        } else if (s.type === "statement") {
          fade(S + " .icon", t + 0.05, { scale: 0.5 });
          const done = pop(S + " .stmt span:not(.hl)", t + 0.05);
          T(S + " .mark", { scaleX: 0 }, { scaleX: 1, duration: 0.45, ease: "power2.out" }, done + 0.1);
          T(S + " .stmt", { scale: 1 }, { scale: 1.05, duration: d, ease: "none" }, t);
        } else if (s.type === "compare") {
          pop(S + " .head > span", t + 0.05);
          T(S + " .side.l", { x: -420, rotation: -10, opacity: 0 }, { x: 0, rotation: 0, opacity: 1, duration: 0.6, ease: "back.out(1.4)" }, t + 0.3);
          T(S + " .side.r", { x: 420, rotation: 10, opacity: 0 }, { x: 0, rotation: 0, opacity: 1, duration: 0.6, ease: "back.out(1.4)" }, t + 0.5);
          T(S + " .vs", { scale: 0, rotation: -180 }, { scale: 1, rotation: 0, duration: 0.5, ease: "back.out(2.5)" }, t + 0.85);
          T(S + " .side .ic", { scale: 0.3 }, { scale: 1, duration: 0.5, ease: "elastic.out(1, 0.5)", stagger: 0.2 }, t + 0.6);
          fade(S + " .src", t + 1.0);
        } else if (s.type === "list") {
          fade(S + " .icon", t + 0.05, { scale: 0.5 });
          pop(S + " .head > span", t + 0.05);
          const items = q(S + " .list li");
          items.forEach((li, i) => {
            const at = t + 0.45 + i * Math.min(0.5, (d - 1) / Math.max(1, items.length));
            T(li, { x: -120, opacity: 0 }, { x: 0, opacity: 1, duration: 0.4, ease: "power3.out" }, at);
            T(li.querySelector(".mk"), { scale: 0, rotation: -90 }, { scale: 1, rotation: 0, duration: 0.45, ease: "back.out(3)" }, at + 0.1);
          });
        } else if (s.type === "illustration") {
          T(S + " .photo img", { scale: 1.2, x: -30 }, { scale: 1.02, x: 30, duration: d, ease: "none" }, t);
          T(S + " .chip", { y: -40, scale: 0.6, opacity: 0 }, { y: 0, scale: 1, opacity: 1, duration: 0.5, ease: "back.out(2.2)" }, t + 0.25);
        } else if (s.type === "icon") {
          T(S + " .emoji", { y: -260, opacity: 0 }, { y: 0, opacity: 1, duration: 0.8, ease: "bounce.out" }, t + 0.05);
          T(S + " .emoji", { rotation: 0 }, { rotation: 6, duration: 0.6, ease: "sine.inOut", yoyo: true, repeat: Math.max(1, Math.floor((d - 1) / 0.6)) }, t + 0.9);
          pop(S + " .head > span", t + 0.35);
          fade(S + " .sub", t + 0.8);
        } else if (s.type === "number") {
          fade(S + " .icon", t + 0.05, { scale: 0.5 });
          pop(S + " .head > span", t + 0.05);
          fade(S + " .label", t + 0.3);
          T(S + " .num", { scale: 0.6, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.5, ease: "back.out(2)" }, t + 0.4);
          // a year (2017) is shown as is: no "2,017", no counting up from 0 (2026-12-25)
          const isYear = !s.decimals && Number.isInteger(s.count) && s.count >= 1800 && s.count <= 2100;
          const v0 = isYear ? s.count : 0;
          const counter = { v: v0 }, el = document.querySelector(S + " .count"), dur = Math.max(0.6, Math.min(1.6, d - 1));
          const fmt = (v) => v.toLocaleString("en-US", { minimumFractionDigits: s.decimals, maximumFractionDigits: s.decimals, useGrouping: !isYear });
          el.textContent = fmt(v0);
          T(counter, { v: v0 }, { v: s.count, duration: dur, ease: "power2.out", onUpdate: () => { el.textContent = fmt(counter.v); } }, t + 0.45);
          T(S + " .arrow", { y: -60, opacity: 0 }, { y: 0, opacity: 1, duration: 0.4, ease: "bounce.out" }, t + 0.45 + dur);
          fade(S + " .note", t + 0.7);
          fade(S + " .src", t + 0.85);
        } else if (s.type === "percent") {
          pop(S + " .head > span", t + 0.05);
          T(S + " .ring", { scale: 0.7, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.5, ease: "back.out(1.8)" }, t + 0.2);
          T(S + " .arc", { strokeDashoffset: 1068.14 }, { strokeDashoffset: 1068.14 * (1 - s.share), duration: Math.max(0.6, Math.min(1.8, d * 0.6)), ease: "power2.out" }, t + 0.35);
          fade(S + " .ring-text b", t + 0.6, { scale: 0.6 });
          fade(S + " .ring-label", t + 0.8);
          fade(S + " .src", t + 1.0);
        } else if (s.type === "bars") {
          pop(S + " .head > span", t + 0.05);
          q(S + " .col").forEach((col, i) => {
            const at = t + 0.3 + i * 0.18;
            T(col.querySelector(".bar-v"), { scaleY: 0 }, { scaleY: 1, duration: 0.7, ease: "power3.out" }, at);
            T(col.querySelector(".disp"), { opacity: 0, y: 20 }, { opacity: 1, y: 0, duration: 0.35 }, at + 0.45);
            T(col.querySelector(".bl"), { opacity: 0 }, { opacity: 1, duration: 0.3 }, at + 0.1);
          });
          fade(S + " .src", t + 1.2);
        } else if (s.type === "map") {
          pop(S + " .head > span", t + 0.05);
          T(S + " .pin", { y: -420, opacity: 0 }, { y: 0, opacity: 1, duration: 0.8, ease: "bounce.out" }, t + 0.15);
          T(S + " .pulse", { scale: 0.4, opacity: 1 }, { scale: 1.4, opacity: 0, duration: 1.2, ease: "power1.out", repeat: Math.max(0, Math.floor((d - 1.2) / 1.2)) }, t + 0.9);
          fade(S + " .place", t + 0.6);
          fade(S + " .label", t + 0.8);
          fade(S + " .mapval", t + 1.0, { scale: 0.6 });
          fade(S + " .src", t + 1.2);
        } else if (s.type === "ending") {
          if (q(S + " .photo img").length) T(S + " .photo img", { scale: 1.15 }, { scale: 1.0, duration: d, ease: "power1.out" }, t);
          pop(S + " .follow > span", t + 0.05, { ease: "back.out(3)" });
          fade(S + " .tagline", t + 0.35);
          T(S + " .btn", { scale: 0, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.5, ease: "back.out(2.5)" }, t + 0.55);
          T(S + " .btn", { scale: 1 }, { scale: 1.08, duration: 0.35, ease: "sine.inOut", yoyo: true, repeat: 3 }, t + 1.1);
        } else {
          pop(S + " .stmt > span", t + 0.05);
        }
        if (!(s.type === "paper" && s.mode !== "hook")) T(S + " .in", { y: 0 }, { y: -40, duration: 0.2, ease: "power2.in" }, t + d - 0.2);
      }

      D.captions.forEach((c, i) => {
        T("#c" + i + " .cap-in", { opacity: 0, scale: 0.9 }, { opacity: 1, scale: 1, duration: 0.16, ease: "back.out(2)" }, c.start);
        T("#c" + i + " .txt", { backgroundPosition: "100% 0%" }, { backgroundPosition: "0% 0%", duration: Math.max(0.2, c.end - c.start), ease: "none" }, c.start);
      });

      window.__timelines = window.__timelines || {};
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""
