"""The figures of a free paper PDF, cut out as pictures with their captions (2026-11-28, after a reference
video that walks through the paper's own figures). PyMuPDF finds each caption
("Fig. 2 | …", "Figure 2.", "图 2"); the figure is the drawings and images above it in the same column, down to the
caption. Tables are left out (rows of small print read badly on a phone).

    python -m app.services.paper_figures paper.pdf outdir
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import fitz  # PyMuPDF

CAPTION = re.compile(r"^(?:Fig(?:ure)?\.?\s*\d+|FIGURE\s*\d+|图\s*\d+)", re.I)
ZOOM = 3.0


def _caption_blocks(page) -> list[tuple[fitz.Rect, str]]:
    out = []
    for x0, y0, x1, y1, text, *_ in page.get_text("blocks"):
        text = " ".join(text.split())
        if CAPTION.match(text):
            out.append((fitz.Rect(x0, y0, x1, y1), text))
    return out


def _figure_rect(page, caption: fitz.Rect, above_limit: float) -> fitz.Rect | None:
    """The union of the drawings and images above ``caption`` (and below ``above_limit``) that share its columns."""
    margin = 30
    shapes = [d["rect"] for d in page.get_drawings() if d["rect"].width > 2 or d["rect"].height > 2]
    for info in page.get_image_info():
        shapes.append(fitz.Rect(info["bbox"]))
    found = None
    for r in shapes:
        if r.y1 > caption.y0 + 2 or r.y0 < above_limit or r.y0 < margin or r.y1 > page.rect.height - margin:
            continue
        if r.x1 < caption.x0 - 20 or r.x0 > caption.x1 + 20:  # another column
            continue
        found = r if found is None else found | r
    if found is None or found.height < 60 or found.width < 120:
        return None
    # the labels printed inside the figure are text, not drawings: take the text blocks inside the found area too
    for x0, y0, x1, y1, text, *_ in page.get_text("blocks"):
        block = fitz.Rect(x0, y0, x1, y1)
        if block.y1 <= caption.y0 + 1 and block.y0 >= found.y0 - 4 and found.intersects(block) and not CAPTION.match(" ".join(text.split())):
            found |= block
    return found + (-4, -4, 4, 4)


def _figure_below(page, caption: fitz.Rect, below_limit: float) -> fitz.Rect | None:
    """APA manuscripts put "Figure 1" and the figure's title above the figure and a "Note." under it: the drawings and
    images below the caption (down to ``below_limit``, the next caption) that share its columns, with the labels
    printed inside them (2026-12-01, an Emotion manuscript whose two figures were not found)."""
    margin = 30
    shapes = [d["rect"] for d in page.get_drawings() if d["rect"].width > 2 or d["rect"].height > 2]
    shapes += [fitz.Rect(info["bbox"]) for info in page.get_image_info()]
    found = None
    for r in shapes:
        if r.y0 < caption.y1 - 2 or r.y1 > below_limit or r.y0 < margin or r.y1 > page.rect.height - margin:
            continue
        found = r if found is None else found | r
    if found is None or found.height < 60 or found.width < 120:
        return None
    for x0, y0, x1, y1, text, *_ in page.get_text("blocks"):
        block = fitz.Rect(x0, y0, x1, y1)
        if block.y0 >= found.y0 - 4 and block.y1 <= found.y1 + 4 and found.intersects(block):
            found |= block
    return found + (-4, -4, 4, 4)


def _title_after(page, caption: fitz.Rect) -> str:
    """The text block right under a bare "Figure 1" (an APA figure's title)."""
    blocks = sorted((b for b in page.get_text("blocks") if b[1] >= caption.y1 - 1), key=lambda b: b[1])
    return " ".join(blocks[0][4].split()) if blocks else ""


def extract(pdf: Path, out: Path) -> list[dict]:
    """[{file, label, caption, page}] for each figure found, saved as PNG in ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(pdf)
    figures = []
    for number, page in enumerate(doc, 1):
        captions = sorted(_caption_blocks(page), key=lambda c: c[0].y0)
        last = 0.0
        for k, (rect, text) in enumerate(captions):
            area = _figure_rect(page, rect, last)
            last = rect.y1
            if area is None and len(text) < 15:  # a bare "Figure 1": the APA layout, figure below its title
                below = captions[k + 1][0].y0 if k + 1 < len(captions) else page.rect.height
                area = _figure_below(page, rect, below)
                if area is not None:
                    text = f"{text} {_title_after(page, rect)}".strip()
                    last = area.y1
            if area is None:
                continue
            label = re.match(r"\S+\s*\d+", text).group(0).replace(" ", "")
            name = f"figure_{len(figures) + 1}.png"
            page.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), clip=area & page.rect).save(out / name)
            figures.append({"file": name, "label": label, "caption": text[:600], "page": number})
    # the first page's top (title, authors, abstract) for the source shot; a repository's cover sheet is skipped
    # (eScholarship's "UC Riverside Previously Published Works" page was shown as the paper, 2026-11-30)
    first = doc[0]
    cover_words = re.compile(r"previously published works|escholarship|downloaded from|this version is available|"
                             r"terms of use|repository|copyright and reuse|open research online|white rose research", re.I)
    if len(doc) > 1 and cover_words.search(first.get_text()[:3000]) and len(first.get_text()) < 2500:
        first = doc[1]
    top = fitz.Rect(first.rect.x0 + 20, first.rect.y0 + 20, first.rect.x1 - 20, first.rect.y0 + first.rect.height * 0.62)
    first.get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), clip=top).save(out / "page_1_top.png")
    (out / "figures.json").write_text(json.dumps(figures, ensure_ascii=False, indent=1), "utf-8")
    return figures


if __name__ == "__main__":
    for f in extract(Path(sys.argv[1]), Path(sys.argv[2])):
        print(f["file"], f["label"], "p", f["page"], "|", f["caption"][:90])
