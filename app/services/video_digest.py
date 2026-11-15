"""Video link → transcript → Chinese digest: yt-dlp + whisper.cpp + the LLM.

A message in the video topic that contains a link becomes a digest order (Order.url).
It runs in the same queue as the videos, so the two never share the GPU:

1. yt-dlp reads the page (title, channel, length, subtitles). A playlist gives up to
   ``digest_playlist_max`` videos, one digest each.
2. Uploaded subtitles in the video's language are used as they are (automatic
   captions are worse than Whisper); otherwise the audio is downloaded and
   transcribed by whisper.cpp on the GPU (Vulkan).
3. The LLM turns the timed transcript into a digest: summary, key points with times,
   figures the video claims, an article in its own words, and video ideas for the
   channel. Long transcripts are noted chunk by chunk first.
4. digest.txt and transcript.txt go to the download server; ntfy gets the summary,
   the first key points and the links. Only the newest ``digest_keep`` are kept.

Run one by hand:
    .venv/bin/python -m app.services.video_digest "https://www.youtube.com/watch?v=…" --no-notify
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from loguru import logger

from app.config import config
from app.services import bilibili, url_guard
from app.services import storyboard_workflow as workflow
from app.utils import utils

URL = re.compile(r"https?://[^\s<>\"'，。、）)】]+")
CHUNK_CHARS = 40000  # transcript characters per LLM call when a video is long
SINGLE_CALL_CHARS = 60000
PARAGRAPH_SECONDS = 30  # one [mm:ss] mark per ~30 seconds of speech
SKIP_SUB_LANGS = ("live_chat", "danmaku", "comments")


def settings() -> dict:
    return config.auto_video


def _tool(cfg: dict, key: str, default: str) -> str:
    return str(Path(str(cfg.get(key) or default)).expanduser())


def _ytdlp_base(cfg: dict) -> list[str]:
    base = [_tool(cfg, "yt_dlp", "~/tools/yt-dlp-venv/bin/yt-dlp"), "--no-warnings", "--js-runtimes", "node"]
    cookies = str(cfg.get("yt_dlp_cookies") or "")
    if cookies and Path(cookies).expanduser().is_file():  # for sites that need a login (Douyin, members-only)
        base += ["--cookies", str(Path(cookies).expanduser())]
    return base


def _run(argv: list[str], *, timeout: float, what: str) -> subprocess.CompletedProcess:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{what} failed: {(result.stderr or result.stdout).strip()[-600:]}")
    return result


def _update_ytdlp(cfg: dict) -> None:
    """Sites change often and old yt-dlp versions break: update at most every 3 days."""
    binary = Path(_tool(cfg, "yt_dlp", "~/tools/yt-dlp-venv/bin/yt-dlp"))
    pip, stamp = binary.parent / "pip", binary.parent.parent / ".last-update"
    if not pip.is_file() or (stamp.is_file() and time.time() - stamp.stat().st_mtime < 3 * 86400):
        return
    result = subprocess.run([str(pip), "install", "-q", "-U", "yt-dlp[default]"], capture_output=True, text=True, timeout=300)
    if result.returncode == 0:
        stamp.touch()
    else:
        logger.warning(f"yt-dlp update failed: {result.stderr[-300:]}")


# ---------------------------------------------------------------------- download


def probe(url: str, cfg: dict) -> list[dict]:
    """Metadata of the video, or of the first videos of a playlist."""
    if bilibili.match(url):
        try:
            return [bilibili.probe(url)]
        except Exception as exc:  # e.g. the API changed: yt-dlp may still manage
            logger.warning(f"own Bilibili reader failed, trying yt-dlp: {exc}")
            try:
                return _probe_ytdlp(url, cfg)
            except RuntimeError as ytdlp_exc:
                raise RuntimeError(f"{exc}（yt-dlp 也失败：{str(ytdlp_exc)[-200:]}）") from ytdlp_exc
    return _probe_ytdlp(url, cfg)


def _probe_ytdlp(url: str, cfg: dict) -> list[dict]:
    out = _run([*_ytdlp_base(cfg), "-J", "--flat-playlist", url], timeout=180, what="reading the link")
    info = json.loads(out.stdout)
    if info.get("_type") != "playlist":
        return [info]
    videos = []
    for entry in (info.get("entries") or [])[: int(cfg.get("digest_playlist_max", 5))]:
        link = entry.get("webpage_url") or entry.get("url")
        if link:
            out = _run([*_ytdlp_base(cfg), "-J", "--no-playlist", link], timeout=180, what="reading a playlist video")
            videos.append(json.loads(out.stdout))
    return videos


def _language(info: dict) -> str:
    lang = str(info.get("language") or "").lower()
    if not lang and str(info.get("extractor_key", "")).lower().startswith("bilibili"):
        lang = "zh"
    return lang


def _srt(path: Path) -> list[tuple[float, str]]:
    segments = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="replace")):
        lines = [line.strip() for line in block.strip().splitlines()]
        stamp = next((line for line in lines if "-->" in line), "")
        match = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", stamp)
        if not match:
            continue
        h, m, s, _ = (int(x) for x in match.groups())
        text = " ".join(line for line in lines[lines.index(stamp) + 1:] if line)
        text = re.sub(r"<[^>]+>", "", text).strip()
        if text and (not segments or text != segments[-1][1]):  # rolling captions repeat lines
            segments.append((h * 3600 + m * 60 + s, text))
    return segments


def uploaded_subtitles(info: dict, folder: Path, cfg: dict) -> list[tuple[float, str]] | None:
    if "_bili" in info:
        try:
            return bilibili.subtitles(info)
        except Exception as exc:
            logger.warning(f"bilibili subtitles unavailable, transcribing instead: {exc}")
            return None
    subs ={k: v for k, v in (info.get("subtitles") or {}).items() if not k.startswith(SKIP_SUB_LANGS)}
    if not subs:
        return None
    lang = _language(info)
    wanted = [k for k in subs if lang and k.lower().startswith(lang[:2])] or [
        k for k in subs if k.lower().startswith(("zh", "en"))
    ]
    if not wanted:
        return None
    try:
        _run(
            [*_ytdlp_base(cfg), "--skip-download", "--write-subs", "--sub-langs", wanted[0], "--sub-format", "srt/vtt/best",
             "--convert-subs", "srt", "-o", str(folder / "subs.%(ext)s"), info["webpage_url"]],
            timeout=300, what="downloading subtitles",
        )
    except RuntimeError as exc:
        logger.warning(f"subtitles unavailable, transcribing instead: {exc}")
        return None
    found = sorted(folder.glob("subs*.srt"))
    segments = _srt(found[0]) if found else []
    return segments if len(segments) >= 5 else None


def transcribe(info: dict, folder: Path, cfg: dict) -> list[tuple[float, str]]:
    return whisper(info, download_audio(info, folder, cfg), folder, cfg)


def download_audio(info: dict, folder: Path, cfg: dict) -> Path:
    if "_bili" in info:
        return bilibili.download_audio(info, folder / "audio.m4s")
    # YouTube throttles a single DASH download to ~80 KB/s; its HLS audio in 8 parallel
    # fragments came down ~6x faster (2026-10-25). Other sites fall back to bestaudio.
    _run([*_ytdlp_base(cfg), "-f", "bestaudio[protocol^=m3u8]/bestaudio/best", "-N", "8", "--http-chunk-size", "10M",
          "-o", str(folder / "audio.%(ext)s"), info["webpage_url"]],
         timeout=3600, what="downloading the audio")
    return next(p for p in folder.glob("audio.*") if p.suffix != ".wav")


def whisper(info: dict, source: Path, folder: Path, cfg: dict) -> list[tuple[float, str]]:
    """whisper.cpp on the GPU; the audio files are deleted afterwards."""
    duration = float(info.get("duration") or 0)
    wav = folder / "audio.wav"
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(source), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
         timeout=1800, what="converting the audio")
    source.unlink()
    # Whisper detects the language itself: the site's language field is often wrong
    # (a Cantonese YouTube video was tagged "en"). A Chinese title gets a prompt that
    # keeps the transcript in simplified characters.
    argv = [
        _tool(cfg, "whisper_binary", "~/tools/whisper.cpp/build/bin/whisper-cli"),
        "-m", _tool(cfg, "whisper_model", "~/models/whisper/ggml-large-v3-turbo-q8_0.bin"),
        "-f", str(wav), "-t", str(cfg.get("whisper_threads", 8)), "-osrt", "-of", str(folder / "whisper"), "-np",
        "-l", "auto",
    ]
    if _language(info).startswith("zh") or re.search(r"[一-鿿]", str(info.get("title") or "")):
        argv += ["--prompt", "以下是普通话的句子，使用简体中文。"]
    vad = Path(_tool(cfg, "whisper_vad_model", "~/models/whisper/ggml-silero-v5.1.2.bin"))
    if vad.is_file():  # skips music and silence, where Whisper tends to invent text
        argv += ["--vad", "-vm", str(vad)]
    started = time.monotonic()
    _run(argv, timeout=max(1800.0, duration * 1.5), what="transcribing")
    logger.info(f"transcribed {duration / 60:.0f} min of audio in {(time.monotonic() - started) / 60:.1f} min")
    wav.unlink()
    return _srt(folder / "whisper.srt")


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60:02d}:{seconds % 60:02d}"


def timed_text(segments: list[tuple[float, str]]) -> str:
    """Paragraphs of ~30 seconds, each starting with its [mm:ss] mark."""
    paragraphs: list[tuple[float, list[str]]] = []
    for start, text in segments:
        if not paragraphs or start - paragraphs[-1][0] >= PARAGRAPH_SECONDS:
            paragraphs.append((start, []))
        paragraphs[-1][1].append(text)
    joiner = lambda parts: ("" if re.search(r"[一-鿿]", "".join(parts)) else " ").join(parts)  # noqa: E731
    return "\n".join(f"[{_clock(start)}] {joiner(parts)}" for start, parts in paragraphs)


# ------------------------------------------------------------------------ digest


def _about(info: dict, note: str) -> str:
    lines = [
        f"视频标题：{info.get('title', '')}",
        f"频道/作者：{info.get('uploader') or info.get('channel') or ''}",
        f"发布日期：{info.get('upload_date') or ''}",
        f"时长：{_clock(float(info.get('duration') or 0))}",
    ]
    if note:
        lines.append(f"用户附言（可能只是分享时带的文案）：{note}")
    return "\n".join(lines)


def _chunks(text: str) -> list[str]:
    chunks, current = [], ""
    for line in text.splitlines():
        if current and len(current) + len(line) > CHUNK_CHARS:
            chunks.append(current)
            current = ""
        current += line + "\n"
    return chunks + ([current] if current else [])


def make_digest(info: dict, text: str, note: str, task_id: str) -> dict:
    if len(text) > SINGLE_CALL_CHARS:
        notes = []
        parts = _chunks(text)
        for n, part in enumerate(parts, 1):
            logger.info(f"noting transcript part {n}/{len(parts)}")
            notes.append(workflow._request_json(_notes_prompt(info, part, n, len(parts)), task_id=task_id, stage="digest"))
        text = "（视频较长，下面是按顺序分段整理的笔记，不是逐字稿）\n" + json.dumps(notes, ensure_ascii=False)
    result = workflow._request_json(_digest_prompt(info, text, note), task_id=task_id, stage="digest")
    if not isinstance(result, dict) or not result.get("summary"):
        raise RuntimeError("the digest JSON is missing its summary")
    return result


def _notes_prompt(info: dict, part: str, n: int, total: int) -> str:
    return f"""
下面是一个视频逐字稿的第 {n}/{total} 部分（每段开头的 [分:秒] 是时间点）。请按顺序整理这部分的笔记，用中文。
不要加入逐字稿里没有的信息。

{_about(info, "")}

逐字稿：
{part}

仅返回 JSON，不要 Markdown：
{{"points": [{{"time": "12:30", "point": "这一段讲了什么（一两句话）"}}],
 "figures": [{{"time": "13:05", "claim": "视频里说的具体数字或事实"}}]}}
""".strip()


def _digest_prompt(info: dict, text: str, note: str) -> str:
    return f"""
你在帮用户快速看懂一个视频。下面是视频信息和带时间点的逐字稿（每段开头的 [分:秒] 是时间点；
逐字稿由语音识别生成，可能有错别字和同音字，请按上下文理解）。请用简体中文整理：

1. title：简洁的中文标题（原标题是中文就沿用）。
2. summary：3 到 5 句话讲清视频的核心内容和结论。
3. key_points：按视频顺序列出 8 到 25 条最有价值的信息、观点或论据，每条带开始的时间点，
   写成具体的信息，不要写“作者介绍了……”这种空话。
4. figures：视频里提到的具体数字、统计或可以核实的事实，每条带时间点；这些都是视频作者的说法，没有核实过。
5. article：一篇 600 到 1200 字的中文文章，用自己的话把视频内容讲清楚，分几段，不要逐句照搬原话；
   作者的观点要写成“视频作者认为……”，不要说成定论。
6. video_ideas：如果视频里有适合做成短视频的选题（这个账号讲欧洲生活里的问题和不便），给 0 到 3 个，
   每个写一句主题和理由；不相关就给空数组。

只能使用逐字稿里的内容，不要补充逐字稿之外的信息。

{_about(info, note)}

逐字稿：
{text}

仅返回 JSON，不要 Markdown：
{{"title": "...", "summary": "...",
 "key_points": [{{"time": "03:15", "point": "..."}}],
 "figures": [{{"time": "05:40", "claim": "..."}}],
 "article": "...",
 "video_ideas": [{{"topic": "...", "why": "..."}}]}}
""".strip()


def digest_text(info: dict, digest: dict, source: str) -> str:
    lines = [
        digest.get("title") or info.get("title", ""),
        "",
        f"原视频：{info.get('title', '')}",
        f"作者：{info.get('uploader') or info.get('channel') or ''}　时长：{_clock(float(info.get('duration') or 0))}　"
        f"文字来源：{source}",
        f"链接：{info.get('webpage_url', '')}",
        "",
        "【总结】",
        str(digest.get("summary", "")),
        "",
        "【要点】",
        *[f"[{p.get('time', '')}] {p.get('point', '')}" for p in digest.get("key_points") or [] if isinstance(p, dict)],
    ]
    figures = [f for f in digest.get("figures") or [] if isinstance(f, dict)]
    if figures:
        lines += ["", "【视频里提到的数字和事实（作者的说法，未核实）】",
                  *[f"[{f.get('time', '')}] {f.get('claim', '')}" for f in figures]]
    lines += ["", "【文章】", str(digest.get("article", ""))]
    ideas = [i for i in digest.get("video_ideas") or [] if isinstance(i, dict) and i.get("topic")]
    if ideas:
        lines += ["", "【可以做的视频选题】（把主题发到这个频道就能直接做视频）",
                  *[f"· {i['topic']}：{i.get('why', '')}" for i in ideas]]
    return "\n".join(lines).strip() + "\n"


# ------------------------------------------------------------------ share & keep


def _share_root(cfg: dict) -> Path:
    from app.services import motion_video

    path = motion_video._share_dir(cfg) / "digest"  # motion_video.prune leaves this folder alone
    path.mkdir(parents=True, exist_ok=True)
    (path / "index.html").touch()
    return path


def share(folder: Path, cfg: dict) -> str | None:
    base = str(cfg.get("share_base_url") or "").rstrip("/")
    if not base:
        return None
    root = _share_root(cfg)
    token = secrets.token_urlsafe(18)
    staging = root / f".{token}"
    staging.mkdir()
    for name in ("digest.txt", "transcript.txt"):
        shutil.copy2(folder / name, staging / name)
    (staging / "index.html").touch()
    staging.rename(root / token)
    return f"{base}/digest/{token}"


def prune(cfg: dict) -> None:
    keep = int(cfg.get("digest_keep", 20))
    for base in (Path(utils.storage_dir("digest", create=True)), _share_root(cfg)):
        folders = sorted((p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        stale = [p for p in base.iterdir() if p.is_dir() and p.name.startswith(".") and p.stat().st_mtime < time.time() - 86400]
        for old in folders[keep:] + stale:
            shutil.rmtree(old, ignore_errors=True)


# ------------------------------------------------------------------------- order


def _notify(message: str, *, title: str, tags: list[str], **kwargs: Any) -> bool:
    from app.services import auto_video

    return auto_video._notify(message[:3500], title=title[:80], tags=tags, **kwargs)


def digest_one(info: dict, note: str, cfg: dict, *, notify: bool) -> Path:
    started = time.monotonic()
    task_id = utils.get_uuid()
    folder = Path(utils.storage_dir("digest", create=True), task_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "info.json").write_text(json.dumps({k: info.get(k) for k in (
        "id", "title", "uploader", "channel", "upload_date", "duration", "webpage_url", "language", "extractor_key")},
        ensure_ascii=False, indent=2), encoding="utf-8")
    hours = float(cfg.get("digest_max_hours", 4))
    if info.get("is_live"):
        raise RuntimeError("这是直播，等直播结束有回放后再发")
    if float(info.get("duration") or 0) > hours * 3600:
        raise RuntimeError(f"视频超过 {hours:g} 小时，太长了")
    segments = uploaded_subtitles(info, folder, cfg)
    source = "视频自带字幕"
    if not segments:
        segments, source = transcribe(info, folder, cfg), "Whisper 语音识别"
    if not segments:
        raise RuntimeError("没有识别出任何语音")
    text = timed_text(segments)
    (folder / "transcript.txt").write_text(f"{info.get('title', '')}\n{info.get('webpage_url', '')}\n\n{text}\n", encoding="utf-8")
    digest = make_digest(info, text, note, task_id)
    (folder / "digest.json").write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "digest.txt").write_text(digest_text(info, digest, source), encoding="utf-8")
    if notify:
        link = share(folder, cfg)
        points = [p for p in digest.get("key_points") or [] if isinstance(p, dict)]
        message = (
            f"{info.get('uploader') or ''} · 时长 {_clock(float(info.get('duration') or 0))} · {source} · "
            f"用时 {(time.monotonic() - started) / 60:.0f} 分钟\n\n{digest['summary']}\n\n要点：\n"
            + "\n".join(f"· [{p.get('time', '')}] {p.get('point', '')}" for p in points[:8])
        )
        ideas = [i["topic"] for i in digest.get("video_ideas") or [] if isinstance(i, dict) and i.get("topic")]
        if ideas:
            message += "\n\n可做的选题：" + "；".join(ideas)
        if link:
            message = message[:3000] + f"\n\n全部要点和文章：{link}/digest.txt\n逐字稿：{link}/transcript.txt"
        _notify(message, title=f"视频总结：{digest.get('title') or info.get('title', '')}", tags=["memo"])
    logger.info(f"digest done: {info.get('title')} in {(time.monotonic() - started) / 60:.1f} min")
    return folder


def run_order(order, *, notify: bool = True, order_path: Path | None = None) -> str:
    """One link (a video or a playlist) to digests; returns the last digest's folder name."""
    from app.services import auto_video

    cfg = settings()
    auto_video.apply_llm_settings(cfg)
    note = URL.sub("", order.topic).strip()
    _update_ytdlp(cfg)
    try:
        url_guard.check(order.url)  # typed into the ntfy topic: public hosts only
        videos = probe(order.url, cfg)
        if not videos:
            raise RuntimeError("链接里没有找到视频")
    except Exception as exc:
        logger.exception(f"digest failed while reading {order.url}: {exc}")
        if notify:
            _notify(f"链接：{order.url}\n原因：{str(exc)[:400]}", title="视频总结失败", tags=["warning"])
        raise
    last, failed = "", 0
    for info in videos:
        try:
            last = digest_one(info, note, cfg, notify=notify).name
        except Exception as exc:
            failed += 1
            logger.exception(f"digest failed: {info.get('webpage_url')}: {exc}")
            if notify:
                _notify(f"视频：{info.get('title', '')}\n{info.get('webpage_url', '')}\n原因：{str(exc)[:400]}",
                        title="视频总结失败", tags=["warning"])
    try:
        prune(cfg)
    except OSError as exc:
        logger.warning(f"pruning old digests failed: {exc}")
    if failed == len(videos):
        raise RuntimeError("every video of the order failed")
    return last


def main() -> None:
    from app.services import auto_video

    parser = argparse.ArgumentParser(description="Summarise a video link (yt-dlp + whisper.cpp + LLM).")
    parser.add_argument("url", help="a link, or a whole share text that contains one")
    parser.add_argument("note", nargs="?", default="")
    parser.add_argument("--no-notify", action="store_true")
    args = parser.parse_args()
    link = URL.search(args.url)
    if not link:
        parser.error("no http(s) link found")
    order = auto_video.Order(topic=f"{args.url} {args.note}".strip(), url=link.group(0))
    print(run_order(order, notify=not args.no_notify))


if __name__ == "__main__":
    main()
