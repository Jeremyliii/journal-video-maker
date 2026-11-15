"""Bilibili without yt-dlp: video info, audio and subtitles from the web player's own APIs.

yt-dlp's Bilibili extractor reads the video page, and a page redesign in October 2026
broke it (yt-dlp issue #17894). The JSON APIs the page itself calls still work without
a login, as long as the request looks like the web player: a visitor cookie (buvid3
from finger/spi), a Referer, and a WBI signature on the /wbi/ endpoints.

video_digest uses this first for Bilibili links and falls back to yt-dlp.
"""

from __future__ import annotations

import hashlib
import re
import time
import urllib.parse
from datetime import datetime
from functools import reduce
from pathlib import Path

import requests

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
LINK = re.compile(r"(?:bilibili\.com|b23\.tv|bili2233\.cn)", re.IGNORECASE)
BVID = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")
AVID = re.compile(r"\bav(\d+)\b", re.IGNORECASE)
# Character order of the WBI mixin key (the web player's own table).
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39,
    12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63,
    57, 62, 11, 36, 20, 34, 44, 52,
]


def match(url: str) -> bool:
    return bool(LINK.search(url or ""))


class Client:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        })
        self._mixin: str | None = None
        spi = self.session.get("https://api.bilibili.com/x/frontend/finger/spi", timeout=20).json().get("data") or {}
        for name, key in (("buvid3", "b_3"), ("buvid4", "b_4")):
            if spi.get(key):
                self.session.cookies.set(name, spi[key], domain=".bilibili.com")

    def _json(self, url: str, params: dict, *, signed: bool = False) -> dict:
        if signed:
            params = self._sign(params)
        data = self.session.get(url, params=params, timeout=30).json()
        code = data.get("code")
        if code != 0:
            why = {-404: "视频不存在、已删除，或要大会员/付费才能看", -10403: "这个视频在当前地区不能播放",
                   -403: "没有权限（可能要登录或是充电专属）", -412: "请求被 B 站风控拦截"}.get(code, "")
            raise RuntimeError(f"B站接口 {url.rsplit('/', 1)[-1]} 返回 {code} {data.get('message')}" + (f"：{why}" if why else ""))
        return data.get("data") or {}

    def _sign(self, params: dict) -> dict:
        if self._mixin is None:
            nav = self.session.get("https://api.bilibili.com/x/web-interface/nav", timeout=20).json()["data"]["wbi_img"]
            raw = "".join(Path(urllib.parse.urlparse(nav[k]).path).stem for k in ("img_url", "sub_url"))
            self._mixin = reduce(lambda s, i: s + raw[i], MIXIN_KEY_ENC_TAB, "")[:32]
        params = {**params, "wts": int(time.time())}
        clean = {k: re.sub(r"[!'()*]", "", str(v)) for k, v in sorted(params.items())}
        query = urllib.parse.urlencode(clean)
        return {**clean, "w_rid": hashlib.md5((query + self._mixin).encode()).hexdigest()}

    def resolve(self, url: str) -> tuple[str, int]:
        """(bvid, page number) of a video link; short links are followed first."""
        if re.search(r"b23\.tv|bili2233\.cn", url, re.IGNORECASE):
            url = self.session.get(url, timeout=20, allow_redirects=True).url
        page = int((urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("p") or ["1"])[0] or 1)
        bvid = BVID.search(url)
        if bvid:
            return bvid.group(1), page
        avid = AVID.search(url)
        if avid:
            info = self._json("https://api.bilibili.com/x/web-interface/wbi/view", {"aid": avid.group(1)}, signed=True)
            return info["bvid"], page
        raise RuntimeError(f"no Bilibili video id in {url}")


def probe(url: str) -> dict:
    """yt-dlp-shaped info for one Bilibili video (the page given by ?p=, else the first)."""
    client = Client()
    bvid, page = client.resolve(url)
    view = client._json("https://api.bilibili.com/x/web-interface/wbi/view", {"bvid": bvid}, signed=True)
    pages = view.get("pages") or [{"cid": view["cid"], "duration": view.get("duration"), "part": ""}]
    part = pages[min(max(page, 1), len(pages)) - 1]
    title = view.get("title", "")
    if len(pages) > 1 and part.get("part"):
        title = f"{title}（P{page} {part['part']}）"
    return {
        "id": bvid,
        "title": title,
        "uploader": (view.get("owner") or {}).get("name", ""),
        "upload_date": datetime.fromtimestamp(view.get("pubdate") or 0).strftime("%Y%m%d"),
        "duration": part.get("duration") or view.get("duration"),
        "webpage_url": f"https://www.bilibili.com/video/{bvid}/" + (f"?p={page}" if page > 1 else ""),
        "language": "zh",
        "extractor_key": "BiliBili",
        "description": view.get("desc", ""),
        "_bili": {"bvid": bvid, "cid": part["cid"]},
        "_client": client,
    }


def subtitles(info: dict) -> list[tuple[float, str]] | None:
    """Uploaded (or AI) subtitles the player offers without a login, if any."""
    client: Client = info["_client"]
    bili = info["_bili"]
    player = client._json("https://api.bilibili.com/x/player/wbi/v2", {"bvid": bili["bvid"], "cid": bili["cid"]}, signed=True)
    tracks = (player.get("subtitle") or {}).get("subtitles") or []
    tracks = sorted(tracks, key=lambda t: (not str(t.get("lan", "")).startswith("zh"), str(t.get("lan", "")).startswith("ai")))
    for track in tracks:
        url = track.get("subtitle_url") or ""
        if not url:
            continue
        body = client.session.get(urllib.parse.urljoin("https:", url), timeout=30).json().get("body") or []
        segments = [(float(line["from"]), str(line["content"]).strip()) for line in body if line.get("content")]
        if len(segments) >= 5:
            return segments
    return None


def download_audio(info: dict, path: Path) -> Path:
    """The best audio stream of the video (DASH .m4s); returns the written file."""
    client: Client = info["_client"]
    bili = info["_bili"]
    play = client._json(
        "https://api.bilibili.com/x/player/wbi/playurl",
        {"bvid": bili["bvid"], "cid": bili["cid"], "fnval": 16, "fnver": 0, "fourk": 1},
        signed=True,
    )
    audios = sorted((play.get("dash") or {}).get("audio") or [], key=lambda a: a.get("bandwidth", 0), reverse=True)
    if not audios:  # old videos without DASH: the whole (small) mp4
        durl = play.get("durl") or []
        if not durl:
            raise RuntimeError("bilibili returned no audio stream")
        urls = [durl[0]["url"], *(durl[0].get("backup_url") or [])]
    else:
        urls = [audios[0].get("base_url") or audios[0]["baseUrl"], *(audios[0].get("backup_url") or [])]
    last: Exception | None = None
    for url in urls:
        try:
            with client.session.get(url, stream=True, timeout=60) as response:
                response.raise_for_status()
                with open(path, "wb") as out:
                    for chunk in response.iter_content(1 << 20):
                        out.write(chunk)
            return path
        except requests.RequestException as exc:  # try the mirror
            last = exc
    raise RuntimeError(f"bilibili audio download failed: {last}")
