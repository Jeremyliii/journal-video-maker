"""Real photos for journal videos: openly licensed images from Openverse (free, keyless,
adult content filtered). Wikimedia Commons is kept as code but not searched: it has no
adult-content filter. Photos show things, food and places, never people. Only licences that ask for nothing but a credit are used
(CC0, public domain, CC BY; no share-alike, non-commercial or no-derivatives), and the
credit is shown on screen. A picture is cropped to the frame (9:16) and saved where
the AI illustration would have gone; motion_video falls back to Z-Image without one.
"""

from __future__ import annotations

import io
import json
import re
import time
from pathlib import Path

import requests
from loguru import logger
from PIL import Image

UA = {"User-Agent": "MoneyPrinterTurbo-journal/1.0 (https://github.com/harry0703/MoneyPrinterTurbo; personal use)"}
SIZE = (720, 1280)
MIN_SIDE = 700
NOT_PHOTOS = re.compile(r"map|logo|diagram|chart|graph|flag|icon|poster|coat of arms|svg|screenshot|sign|text", re.I)
# No people at all: on 2026-10-26 a Commons search for a coffee drinker returned a half-dressed woman.
# Pictures show things, food and places; anything whose title mentions a person or a body is skipped.
UNSUITABLE = re.compile(
    r"nud|naked|lingerie|underwear|bikini|swimsuit|sexy|erotic|boudoir|topless|glamour|fetish|bed\b|bedroom|"
    r"woman|women|girl|lady|ladies|man\b|men\b|boy|guy|person|people|portrait|selfie|model|body|legs?\b|skin|"
    r"shirt|dress|pose|posing|beauty|fashion|wife|husband|couple|teen",
    re.I,
)
COMMONS_LICENSE = re.compile(r"^(CC BY \d(\.\d)?|CC0( \d\.\d)?|Public domain)$", re.I)


def _openverse(query: str) -> list[dict]:
    response = requests.get(
        "https://api.openverse.org/v1/images/",
        params={"q": query, "license": "by,cc0,pdm", "category": "photograph", "page_size": 20, "mature": "false"},
        headers=UA, timeout=30,
    )
    response.raise_for_status()
    found = []
    for item in response.json().get("results") or []:
        licence = f"CC {item['license'].upper()} {item.get('license_version') or ''}".strip()
        if item["license"] in ("cc0", "pdm"):
            licence = "CC0" if item["license"] == "cc0" else "公有领域"
        found.append({
            "url": item.get("url") or "", "width": item.get("width") or 0, "height": item.get("height") or 0,
            "title": item.get("title") or "", "page": item.get("foreign_landing_url") or "", "filtered": True,
            "tags": [str(t.get("name") or "") for t in item.get("tags") or [] if isinstance(t, dict)][:15],
            "credit": f"图：{(item.get('creator') or '佚名')[:30]} / {str(item.get('source') or '').title()} · {licence}",
        })
    return found


def _commons(query: str) -> list[dict]:
    response = requests.get(
        "https://commons.wikimedia.org/w/api.php",
        params={"action": "query", "format": "json", "formatversion": 2, "generator": "search", "gsrnamespace": 6,
                "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": 20, "prop": "imageinfo",
                "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1280},
        headers=UA, timeout=30,
    )
    response.raise_for_status()
    found = []
    for page in (response.json().get("query") or {}).get("pages", []):
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        licence = str((meta.get("LicenseShortName") or {}).get("value") or "")
        if info.get("mime") != "image/jpeg" or not COMMONS_LICENSE.match(licence):
            continue
        artist = re.sub(r"<[^>]+>", "", str((meta.get("Artist") or {}).get("value") or "")).strip() or "佚名"
        found.append({
            "url": info.get("thumburl") or info.get("url") or "", "width": info.get("width") or 0,
            "height": info.get("height") or 0, "title": page.get("title") or "", "page": info.get("descriptionurl") or "",
            "credit": f"图：{artist[:30]} / Wikimedia Commons · {'公有领域' if licence.lower() == 'public domain' else licence}",
        })
    return found


PAUSE_FILE = Path("/tmp/stock_photos_paused_until")  # shared by every order process on the machine
PAUSE_SECONDS = 1800


def _paused() -> bool:
    try:
        return time.time() < float(PAUSE_FILE.read_text())
    except (OSError, ValueError):
        return False


def search(query: str) -> list[dict]:
    """Candidates, best first: real photos, big enough, portrait before landscape, then the bigger one.
    Only Openverse, which filters adult content; Commons has no such filter and is not searched.
    Anonymous Openverse searches get throttled (on 2026-10-26 every search from the home IP hung
    for 30 s): after one failure, no search for half an hour — the AI illustration is used instead."""
    if _paused():
        return []
    found = []
    for source in (_openverse,):
        try:
            found += source(query)
        except (requests.RequestException, ValueError) as exc:
            logger.warning(f"photo search failed ({source.__name__} {query!r}), pausing searches for 30 min: {exc}")
            PAUSE_FILE.write_text(str(time.time() + PAUSE_SECONDS))
            return []
    usable = [f for f in found if f["url"] and min(f["width"], f["height"]) >= MIN_SIDE
              and not NOT_PHOTOS.search(f["title"])
              and not UNSUITABLE.search(f"{f['title']} {' '.join(f.get('tags', []))}")]
    return sorted(usable, key=lambda f: (bool(f.get("filtered")), f["height"] >= f["width"], min(f["height"], 2400)),
                  reverse=True)


def _fill(image: Image.Image) -> Image.Image:
    """Crop to the 9:16 frame around the centre and scale to SIZE."""
    image = image.convert("RGB")
    w, h = image.size
    target = SIZE[0] / SIZE[1]
    if w / h > target:
        cut = int(h * target)
        image = image.crop(((w - cut) // 2, 0, (w - cut) // 2 + cut, h))
    else:
        cut = int(w / target)
        top = max(0, int((h - cut) * 0.4))  # people's faces sit in the upper half more often than not
        image = image.crop((0, top, w, top + cut))
    return image.resize(SIZE, Image.LANCZOS)


def _shorter(query: str) -> list[str]:
    """The query, then its first three and first two words: long queries often find nothing."""
    words = query.split()
    return list(dict.fromkeys(" ".join(words[:n]) for n in (len(words), 3, 2) if n <= len(words)))


def fetch(query: str, out: Path, *, avoid: set[str] = frozenset(), judge=None) -> dict | None:
    """Save the best photo for ``query`` at ``out`` (plus out.json with its credit); None if nothing fits.

    ``judge(query, candidates) -> indexes``: picks the candidates that really show the thing
    (titles and tags only; free photo search returns look-alikes such as a ski resort for
    "sugar bowl"). Without a judge, the search order is used.
    """
    if UNSUITABLE.search(query):  # a query about people: no photo search at all
        logger.info(f"photo query mentions people, not searched: {query!r}")
        return None
    candidates: list[dict] = []
    for attempt in _shorter(query):
        candidates = [c for c in search(attempt) if c["url"] not in avoid][:10]
        if candidates:
            break
    if judge and candidates:
        try:
            approved = [i for i in judge(query, candidates) if 0 <= i < len(candidates)]
        except Exception as exc:  # no verdict, no photo: the AI illustration is the safe fallback
            logger.warning(f"photo check failed: {exc}")
            approved = []
        candidates = [candidates[i] for i in approved]
    for candidate in candidates[:4]:
        try:
            response = requests.get(candidate["url"], headers=UA, timeout=60)
            response.raise_for_status()
            _fill(Image.open(io.BytesIO(response.content))).save(out)
        except (requests.RequestException, OSError) as exc:
            logger.info(f"photo download failed, trying the next: {exc}")
            continue
        meta = {"query": query, "credit": candidate["credit"], "url": candidate["url"], "page": candidate["page"]}
        out.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        return meta
    return None


def _sidecar(path: Path) -> dict:
    try:
        return json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def credit(picture: Path) -> str:
    """The on-screen credit of a picture saved by fetch(), or '' for an AI illustration."""
    return str(_sidecar(picture).get("credit") or "")


def credit_url(sidecar: Path) -> str:
    """The source URL recorded next to a fetched photo (to avoid using it twice)."""
    return str(_sidecar(sidecar).get("url") or "")
