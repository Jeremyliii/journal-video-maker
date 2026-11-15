from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests


BING_IMAGE_SEARCH_URL = "https://cn.bing.com/images/search"
ALLOWED_PREVIEW_HOST_SUFFIXES = (".bing.com", ".bing.net")
GENERIC_NEWS_BIGRAMS = {
    "万人",
    "人游",
    "游泳",
    "欧洲",
    "危机",
    "新闻",
    "事件",
    "世界",
    "真实",
    "发生",
    "为什",
    "什么",
}


@dataclass(frozen=True)
class RealImageCandidate:
    candidate_id: str
    title: str
    thumbnail_url: str
    image_url: str
    original_image_url: str
    source_page: str
    source_name: str
    author: str = "未知"
    license: str = "版权未核验，使用前请人工确认"

    def model_dump(self) -> dict[str, str]:
        return asdict(self)


class _BingResultParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        values = dict(attrs)
        if "iusc" not in (values.get("class") or "").split():
            return
        raw = values.get("m")
        if not raw:
            return
        try:
            item = json.loads(html.unescape(raw))
        except (TypeError, json.JSONDecodeError):
            return
        if isinstance(item, dict):
            self.items.append(item)


def _is_allowed_preview_url(url: str) -> bool:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(
        hostname == suffix[1:] or hostname.endswith(suffix)
        for suffix in ALLOWED_PREVIEW_HOST_SUFFIXES
    )


def search_news_images(query: str, *, limit: int = 8) -> list[dict[str, str]]:
    """Search ordinary/news images as unverified candidates.

    Only Bing-hosted previews are importable. The original publisher URL is kept
    for human source/copyright review and is never fetched by the application.
    """
    query = query.strip()
    if not query:
        raise ValueError("search query cannot be empty")
    response = requests.get(
        BING_IMAGE_SEARCH_URL,
        params={"q": query, "form": "HDRSC2", "first": 1},
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
            )
        },
        timeout=(10, 20),
    )
    response.raise_for_status()
    parser = _BingResultParser()
    parser.feed(response.text)
    candidates: list[RealImageCandidate] = []
    for item in parser.items:
        preview_url = str(item.get("turl") or "").strip()
        source_page = str(item.get("purl") or "").strip()
        if not _is_allowed_preview_url(preview_url) or not source_page:
            continue
        title = str(item.get("t") or item.get("desc") or query).strip()
        candidate_id = hashlib.sha256(
            f"{preview_url}\n{source_page}".encode("utf-8")
        ).hexdigest()[:20]
        candidates.append(
            RealImageCandidate(
                candidate_id=candidate_id,
                title=title,
                thumbnail_url=preview_url,
                image_url=preview_url,
                original_image_url=str(item.get("murl") or "").strip(),
                source_page=source_page,
                source_name=(urlparse(source_page).hostname or "未知来源"),
            )
        )
        if len(candidates) >= max(1, min(limit, 12)):
            break
    return [candidate.model_dump() for candidate in candidates]


def _chinese_bigrams(text: str) -> set[str]:
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", text))
    return {chinese[index : index + 2] for index in range(len(chinese) - 1)}


def search_topic_news_images(topic: str, *, limit: int = 6) -> list[dict[str, str]]:
    """Return deduplicated candidates whose article titles match the topic.

    This intentionally searches the topic once instead of searching every
    narration sentence, which previously produced keyword-only stock images.
    """
    topic = topic.strip()
    if not topic:
        raise ValueError("topic cannot be empty")
    topic_bigrams = _chinese_bigrams(topic)
    raw_candidates = search_news_images(f"{topic} 新闻", limit=12)
    ranked: list[tuple[int, dict[str, str]]] = []
    seen_pages: set[str] = set()
    seen_titles: set[str] = set()
    for candidate in raw_candidates:
        source_page = candidate["source_page"]
        normalized_title = re.split(r"[|_\-]", candidate["title"], maxsplit=1)[0].strip()
        if source_page in seen_pages or normalized_title in seen_titles:
            continue
        seen_pages.add(source_page)
        seen_titles.add(normalized_title)
        shared_bigrams = topic_bigrams & _chinese_bigrams(candidate["title"])
        overlap = len(shared_bigrams)
        distinctive_overlap = shared_bigrams - GENERIC_NEWS_BIGRAMS
        if overlap < 4 or len(distinctive_overlap) < 2:
            continue
        candidate["relevance_score"] = str(overlap)
        ranked.append((overlap, candidate))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [candidate for _, candidate in ranked[: max(1, min(limit, 8))]]


def download_search_preview(url: str, output_path: Path, *, max_bytes: int) -> None:
    if not _is_allowed_preview_url(url):
        raise ValueError("image URL must be a Bing-hosted search preview")
    with requests.get(
        url,
        stream=True,
        timeout=(10, 30),
        headers={"User-Agent": "MoneyPrinterTurbo/1.3 storyboard-image-import"},
    ) as response:
        response.raise_for_status()
        if not response.headers.get("Content-Type", "").lower().startswith("image/"):
            raise ValueError("remote resource is not an image")
        total = 0
        with output_path.open("wb") as handle:
            for chunk in response.iter_content(64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("remote image exceeds 20 MB")
                handle.write(chunk)
