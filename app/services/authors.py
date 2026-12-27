"""Portraits of a study's lead and senior author for the cover and the first frame (2026-11-19, after a
cover with the researchers' photos: a face makes the paper look more authoritative); every topic since 2026-11-19.

A wrong face is worse than none, so a photo is used only when the page surely is about this author and Claude,
shown the picture, says it is a head-and-shoulders photo of one person. The search (scripts/author_photo.mjs, in
the agent browser) takes the author's own institution's site first (domain from ROR), and since 2026-11-20 (looser)
also other pages such as a lab site or an expert page, which must name the institution; on a page that is not the
author's profile only an image named or framed with first name and surname counts. A human check is never got
round: no photo then. Results are kept in <task>/authors/authors.json."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import requests
from loguru import logger

from app.utils import utils

UA = {"User-Agent": "MoneyPrinterTurbo-journal/1.0 (personal use)"}
NOT_OFFICIAL = {"wikipedia.org", "wikidata.org", "twitter.com", "x.com", "facebook.com", "linkedin.com", "instagram.com",
                "youtube.com", "researchgate.net", "google.com", "orcid.org"}
LIGHT_THEMES = ("宠物", "情感与人际关系", "婚姻", "恋爱", "朋友", "亲子", "家庭")


def theme(root: Path) -> str:
    """The morning list's theme for this task's study ("" when unknown)."""
    try:
        meta = json.loads((root / "journal.json").read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    keys = {str(meta.get(k) or "").lower() for k in ("doi", "doi_url", "release_url")} - {""}
    keys |= {k.removeprefix("https://doi.org/") for k in keys}
    for path in sorted((Path(utils.storage_dir("journal")) / "proposals").glob("*.json"), reverse=True)[:30]:
        try:
            items = json.loads(path.read_text("utf-8")).get("items") or []
        except (OSError, ValueError):
            continue
        for item in items:
            link = str(item.get("link") or "").lower()
            if link in keys or link.removeprefix("https://doi.org/") in keys or str(item.get("doi") or "").lower() in keys:
                return str(item.get("theme") or "")
    return ""


def serious(root: Path) -> bool:
    return theme(root) not in LIGHT_THEMES


def _domains(ror: str | None) -> list[str]:
    if not ror:
        return []
    try:
        data = requests.get(f"https://api.ror.org/v2/organizations/{ror.rsplit('/', 1)[-1]}", headers=UA, timeout=20).json()
    except (requests.RequestException, ValueError):
        return []
    hosts = [re.sub(r"^www\.", "", re.sub(r"^https?://", "", link.get("value", "")).split("/")[0]) for link in data.get("links") or []]
    hosts += data.get("domains") or []
    out = []
    for host in hosts:
        labels = host.lower().split(".")
        if len(labels) < 2:
            continue
        keep = 3 if len(labels) >= 3 and labels[-2] in ("ac", "edu", "co", "gov", "org", "com") and len(labels[-1]) == 2 else 2
        domain = ".".join(labels[-keep:])
        if domain in NOT_OFFICIAL:
            continue
        if domain not in out:
            out.append(domain)
    return out


def _people(doi: str, others: bool = False) -> list[dict]:
    """The first and the last author, with their institution and its domains; ``others``: the rest instead, the
    corresponding author first (asked for when neither of the two has a findable portrait)."""
    try:
        w = requests.get(f"https://api.openalex.org/works/doi:{doi}", params={"select": "authorships"}, headers=UA, timeout=30).json()
    except (requests.RequestException, ValueError):
        return []
    ships = [a for a in w.get("authorships") or [] if a.get("author") and a.get("institutions")]
    chosen = ships[:1] + (ships[-1:] if len(ships) > 1 else [])
    if len(chosen) == 2 and chosen[0]["author"]["display_name"].split() == chosen[1]["author"]["display_name"].split():
        chosen = chosen[1:]  # the same name first and last (one person twice, or two who cannot be told apart): the senior author once
    if others:
        rest = [a for a in ships if a not in chosen]
        chosen = sorted(rest, key=lambda a: not a.get("is_corresponding"))[:4]
    def domains(a: dict) -> list[str]:  # every institution the author lists (O'Dea: ANU first, her page at UNSW)
        out = []
        for inst in a["institutions"][:3]:
            out += [d for d in _domains(inst.get("ror")) if d not in out]
        return out

    return [{"name": a["author"]["display_name"], "institution": a["institutions"][0]["display_name"],
             "domains": domains(a), "places": [{"name": i["display_name"], "domains": _domains(i.get("ror"))} for i in a["institutions"][:3]]}
            for a in chosen]


LOOK = """图片文件 {file}。请用 Read 工具打开看：这是不是一张只有一个真人的头像或半身照（人像照片，脸清楚）？
logo、建筑、合影、插画、空白图都算不是。只回答 JSON：{{"portrait": true 或 false}}"""


def _original(src: str, out: Path) -> bool:
    """The portrait downloaded from its own address as an RGB JPEG (transparent PNGs on white), replacing the screenshot."""
    from io import BytesIO

    from PIL import Image

    try:
        r = requests.get(src, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        image = Image.open(BytesIO(r.content))
        if image.width < 120 or image.height < 120:
            return False
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            flat = Image.new("RGB", image.size, "white")
            flat.paste(image, mask=image.split()[-1])
            image = flat
        image = image.convert("RGB")
        image.thumbnail((900, 900))  # UNSW's original was 3840 x 5760
        image.save(out, "JPEG", quality=92)
        return True
    except Exception as exc:  # noqa: BLE001 (the screenshot is still there)
        logger.info(f"author photo: original not downloaded ({type(exc).__name__}: {exc}); keeping the screenshot")
        return False


def _people_until_found(doi: str, people: list[dict], found: list[dict]):
    """The first and last author, then (while ``found`` holds no photo yet) up to four more."""
    yield from people
    if not any(r.get("photo") for r in found):
        for person in _people(doi, others=True):
            if any(r.get("photo") for r in found):
                return
            yield person


def find(root: Path, lenient: bool = False) -> list[dict]:
    """[{name, institution, photo}] of the authors whose photo passed every check (cached)."""
    from app.services import script_review

    folder = root / "authors"
    done = folder / "authors.json"
    if done.is_file():
        return [a for a in json.loads(done.read_text("utf-8")) if a.get("photo") and (folder / a["photo"]).is_file()]
    folder.mkdir(exist_ok=True)
    try:
        meta = json.loads((root / "journal.json").read_text("utf-8"))
    except (OSError, ValueError):
        return []
    found = []
    # the first and last author; neither with a portrait: the corresponding author and the others, until one has one
    # (the title card stood half empty without a face and the post was deleted, 2026-12-04)
    people = _people(meta.get("doi") or "")
    for i, person in enumerate(_people_until_found(meta.get("doi") or "", people, found)):
        record = {**person, "photo": None}
        skip: list[str] = []
        for _ in range(3 if person["domains"] else 0):  # a picture turned down: the next page (Nakagawa with a baby, 2026-11-29)
            out = folder / f"{i}.jpg"
            try:
                result = subprocess.run(["node", str(Path(utils.root_dir()) / "scripts" / "author_photo.mjs"), json.dumps({**person, "skip": skip, "lenient": lenient}),
                                         str(out)], capture_output=True, text=True, timeout=150)
                answer = json.loads((result.stdout or "{}").strip().splitlines()[-1])
            except (subprocess.TimeoutExpired, ValueError, IndexError) as exc:
                answer = {"ok": False, "failed": True, "why": str(exc)[:200]}
            record["search"] = answer
            if not answer.get("ok"):
                break
            if answer.get("src"):
                _original(answer["src"], out)  # the picture itself: a screenshot caught KI's cookie bar over it (2026-11-28)
            if out.is_file():
                verdict = script_review._json(script_review.claude_look(LOOK.format(file=out.name), folder))
                if verdict and verdict.get("portrait") is True:
                    record["photo"] = out.name
                    host = re.sub(r"^https?://", "", str(answer.get("page") or "")).split("/")[0].lower()
                    for place in person.get("places") or []:  # the label under the photo: where its page is (UNSW, not ANU)
                        if any(host == d or host.endswith("." + d) for d in place["domains"]):
                            record["institution"] = place["name"]
                            break
                    break
                out.unlink(missing_ok=True)
                record["search"]["why"] = "not a single-person portrait"
            skip.append(answer.get("page") or "")
        found.append(record)
        logger.info(f"author photo {person['name']}: {'found' if record['photo'] else (record.get('search') or {}).get('why', 'no domain')}")
    if any((r.get("search") or {}).get("failed") for r in found) and not any(r.get("photo") for r in found):
        # the search itself failed (unreachable): not kept as "no photo", tried again next time (2026-12-04)
        logger.warning("author photos: the search failed; nothing cached, tried again next time")
        return []
    done.write_text(json.dumps(found, ensure_ascii=False, indent=1), "utf-8")
    return [a for a in found if a["photo"]]
