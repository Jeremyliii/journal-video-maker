"""Smoke test of the video-link platforms the digest supports (and of Whisper and the photo library).

Sites change often and silently break downloads, so this runs every morning
(deploy/mpt-platform-check.timer) and tells ntfy when a platform stops working and
when it works again. No LLM calls, a few MB of downloads.

    .venv/bin/python scripts/platform_check.py            # print the results
    .venv/bin/python scripts/platform_check.py --notify   # and report changes to ntfy
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from app.services import auto_video, bilibili, video_digest  # noqa: E402
from app.utils import utils  # noqa: E402

YOUTUBE = "https://www.youtube.com/watch?v=jNQXAC9IVRw"  # "Me at the zoo": 19 s, up since 2005
TIKTOK_ACCOUNT = "https://www.tiktok.com/@nasa"
STATE = Path(utils.storage_dir("digest", create=True)) / "platform_check.json"


def _folder(parent: Path, name: str) -> Path:
    path = parent / name
    path.mkdir()
    return path


def check_youtube(folder: Path, cfg: dict) -> str:
    info = video_digest._probe_ytdlp(YOUTUBE, cfg)[0]
    audio = video_digest.download_audio(info, _folder(folder, "youtube"), cfg)
    return f"{info['title']} · 音频 {audio.stat().st_size // 1024} KB"


def check_whisper(folder: Path, cfg: dict) -> str:
    """Transcribes the YouTube clip downloaded by check_youtube."""
    audio = next((folder / "youtube").glob("audio.*"))
    info = {"title": "Me at the zoo", "duration": 19, "webpage_url": YOUTUBE}
    text = " ".join(t for _, t in video_digest.whisper(info, audio, _folder(folder, "whisper"), cfg))
    if "elephant" not in text.lower():
        raise RuntimeError(f"转写结果不对：{text[:80]}")
    return f"转写正常：{text[:40]}"


def check_bilibili(folder: Path, cfg: dict) -> str:
    popular = requests.get(
        "https://api.bilibili.com/x/web-interface/popular", params={"ps": 20}, timeout=20,
        headers={"User-Agent": bilibili.UA, "Referer": "https://www.bilibili.com/"},
    ).json()["data"]["list"]
    video = min(popular, key=lambda v: v["duration"])  # the shortest current hit
    info = video_digest.probe(f"https://b23.tv/{video['bvid']}", cfg)[0]  # short link: also tests the redirect
    audio = video_digest.download_audio(info, _folder(folder, "bilibili"), cfg)
    return f"{info['title'][:20]} · 音频 {audio.stat().st_size // 1024} KB"


def check_tiktok(folder: Path, cfg: dict) -> str:
    out = video_digest._run([*video_digest._ytdlp_base(cfg), "--flat-playlist", "--playlist-end", "1",
                             "--print", "url", TIKTOK_ACCOUNT], timeout=180, what="listing")
    info = video_digest.probe(out.stdout.strip().splitlines()[0], cfg)[0]
    audio = video_digest.download_audio(info, _folder(folder, "tiktok"), cfg)
    return f"{info.get('title', '')[:20]} · 音频 {audio.stat().st_size // 1024} KB"


def check_photos(folder: Path, cfg: dict) -> str:
    """The real-photo library of the journal videos (Openverse, anonymous: throttled when overused)."""
    from app.services import stock_photos

    found = stock_photos._openverse("cup of coffee")  # direct call: a failure here must not pause the videos' searches
    usable = [f for f in found if min(f["width"], f["height"]) >= stock_photos.MIN_SIDE]
    if not usable:
        raise RuntimeError("搜不到可用照片")
    return f"{len(usable)} 张可用照片"


LOW_BALANCE = 3.0  # yuan: a few days of videos and digests


def check_deepseek(folder: Path, cfg: dict) -> str:
    """The DeepSeek account that writes the videos and digests (on 2026-10-27 it ran dry
    unnoticed; GPT stands in meanwhile, see storyboard_workflow._stand_in)."""
    from app.config import config

    info = requests.get("https://api.deepseek.com/user/balance", timeout=20,
                        headers={"Authorization": f"Bearer {config.app.get('deepseek_api_key', '')}"}).json()
    cny = next((b for b in info.get("balance_infos") or [] if b.get("currency") == "CNY"), {})
    total = float(cny.get("total_balance") or 0)
    if not info.get("is_available") or total < LOW_BALANCE:
        state = "已经用完，账户停用" if not info.get("is_available") else "快用完了"
        raise RuntimeError(f"余额 {total:.2f} 元，{state}。需要你去 platform.deepseek.com 充值；没充值前由 GPT 代写")
    return f"余额 {total:.2f} 元"


def check_claude(folder: Path, cfg: dict) -> str:
    """With claude_first the Claude CLI writes the videos and digests:
    it has to be logged in and answering."""
    from app.services import script_review

    answer = script_review.claude_text("只回复两个字母：OK", timeout=180)
    if not answer or "OK" not in answer.upper():
        raise RuntimeError(f"Claude 命令行没有正常回答（{(answer or '没有输出')[:80]}），可能是登录过期，"
                           "需要在运行本系统的机器上重新登录；恢复前由 DeepSeek / GPT 代写")
    return "正常回答"


CHECKS = [("YouTube", check_youtube), ("Whisper", check_whisper), ("B站", check_bilibili), ("TikTok", check_tiktok),
          ("照片图库", check_photos)]
WRITERS = {"Claude 写稿", "DeepSeek 余额"}  # not platforms: a broken one doesn't break links


def checks() -> list:
    """The platforms, then whichever model writes first: a DeepSeek balance only matters
    while DeepSeek is the first writer."""
    from app.config import config

    claude = bool(config.auto_video.get("claude_first", False))
    return CHECKS + [("Claude 写稿", check_claude) if claude else ("DeepSeek 余额", check_deepseek)]


def run() -> dict[str, tuple[bool, str]]:
    cfg = video_digest.settings()
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name, check in checks():
            started = time.monotonic()
            try:
                detail = check(folder, cfg)
                results[name] = (True, f"{detail}（{time.monotonic() - started:.0f} 秒）")
            except Exception as exc:
                results[name] = (False, f"{type(exc).__name__}: {str(exc)[:300]}")
    return results


def report(results: dict[str, tuple[bool, str]]) -> None:
    """ntfy only on a change: a platform broke (again each day it stays broken) or works again."""
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    today = date.today().isoformat()
    broken = {name: detail for name, (ok, detail) in results.items() if not ok}
    fixed = [name for name, (ok, _) in results.items() if ok and name in state.get("broken", {})]
    lines = []
    if broken and (set(broken) != set(state.get("broken", {})) or state.get("alerted") != today):
        lines += [f"✗ {name}：{detail}" for name, detail in broken.items()]
        state["alerted"] = today
    if fixed:
        lines += [f"✓ {name} 已恢复" for name in fixed]
    if lines:
        auto_video._notify("视频和链接总结的每日体检：\n" + "\n".join(lines)
                           + ("\n\n坏掉的平台发链接会失败，我会尽快修。" if set(broken) - WRITERS else ""),
                           title="平台体检：有平台失效" if broken else "平台体检：已恢复", tags=["stethoscope"])
    state["broken"] = broken
    state["last_run"] = time.strftime("%Y-%m-%d %H:%M")
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--notify", action="store_true")
    args = parser.parse_args()
    results = run()
    for name, (ok, detail) in results.items():
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
    if args.notify:
        report(results)
    return 0 if all(ok for ok, _ in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
