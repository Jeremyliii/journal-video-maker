"""Hourly watch over the posting (2026-12-01, after a morning with nothing on Douyin and 视频号's login lapsed
overnight). Problems are mended where they can be
and reported once where they cannot:

1. Douyin's coming posting times each have a video: when fewer videos wait than there are posting times before the
   next day's videos are made, a new one is made at once (repair.viable_links + the journal pipeline), so a time
   never passes empty.
2. The logins (Douyin, TikTok, 视频号, YouTube in the agent browser) still hold; a lapsed one is reported once, with
   what the user has to do.
3. A queue whose first video failed at its last posting time is reported.

    python -m app.services.watchdog            (mpt-watchdog.timer, hourly)
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

from app.utils import utils

STATE = Path(utils.storage_dir("watchdog", create=True))
LOCK = STATE / "making.lock"
READY_BY = (10, 45)  # the day's videos (made from 09:00) are queued by then


REMIND_HOURS = 12  # a problem still there is said again after this long (视频号 stayed logged out two days unnoticed, 2026-12-03)


def _say(notify, key: str, message: str, title: str) -> None:
    """Once per problem, and again every REMIND_HOURS while it lasts: the flag stays until the problem is gone (_clear)."""
    flag = STATE / f"{key}.flag"
    if flag.is_file() and time.time() - flag.stat().st_mtime < REMIND_HOURS * 3600:
        return
    if notify and not notify(message, title=title, tags=["warning"]):
        return  # not out (ntfy down, 2026-12-04): said again at the next run, not 12 hours later (audit 2026-12-05)
    flag.write_text(str(time.time()), "utf-8")


def _clear(key: str) -> None:
    (STATE / f"{key}.flag").unlink(missing_ok=True)


def _slots(timer: str) -> list[tuple[int, int]]:
    """The (hour, minute) posting times of a systemd timer (its OnCalendar lines), in this machine's local time (Douyin's
    are written in Asia/Shanghai)."""
    from zoneinfo import ZoneInfo

    try:
        text = Path(f"/etc/systemd/system/{timer}").read_text("utf-8")
    except OSError:
        return []
    out = []
    for h, m, zone in re.findall(r"OnCalendar=\*-\*-\* (\d{2}):(\d{2}):\d{2}(?: (\S+))?", text):
        at = datetime.now(ZoneInfo(zone)) if zone else datetime.now().astimezone()
        at = at.replace(hour=int(h), minute=int(m), second=0, microsecond=0).astimezone()
        out.append((at.hour, at.minute))
    return out


def needed(now: datetime, slots: list[tuple[int, int]]) -> tuple[int, datetime | None]:
    """How many posting times come before the next day's videos are ready, and the first of them."""
    ready = now.replace(hour=READY_BY[0], minute=READY_BY[1], second=0, microsecond=0)
    if ready <= now:
        ready += timedelta(days=1)
    times = []
    for day in (0, 1):
        for h, m in slots:
            at = (now + timedelta(days=day)).replace(hour=h, minute=m, second=0, microsecond=0)
            if now < at <= ready:
                times.append(at)
    times.sort()
    return len(times), (times[0] if times else None)


def _making() -> bool:
    """A video is being made now (the morning run, or one this watchdog started)."""
    if LOCK.is_file() and time.time() - LOCK.stat().st_mtime < 3600:
        return True
    from app.services import auto_video

    return any(auto_video.work_dir("queue").glob("*.json"))  # an order waits or is being made by the listener


def fill_douyin(cfg: dict, notify=None) -> int:
    """New videos for posting times that would pass empty; how many were made."""
    from app.services import auto_video, douyin, repair

    now = datetime.now()
    need, first = needed(now, _slots("mpt-douyin-post.timer"))
    have = douyin.ready_count()  # held videos are no stock
    if have >= need or first is None:
        _clear("douyin-empty")
        return 0
    if first - now > timedelta(hours=4):  # time enough; the morning run or the next check may still fill it
        return 0
    if now.hour == 9 or (now.hour == 10 and now.minute < 45):
        return 0  # the morning run is making the day's videos right now
    logger.warning(f"watchdog: {have} video(s) queued for {need} Douyin posting time(s) (first {first:%H:%M}); making more")
    made = 0
    LOCK.write_text(str(time.time()), "utf-8")
    try:
        for _ in range(need - have):
            task = repair._replacement(cfg)
            if not task:
                break
            made += 1
    finally:
        LOCK.unlink(missing_ok=True)
    if douyin.ready_count() < need:
        _say(notify, "douyin-empty", f"抖音接下来 {need} 个发布时间只有 {douyin.ready_count()} 条能发（第一个在 {first:%H:%M}），"
             "自动补做也没补够。告诉 Claude 处理。", "抖音排期不够")
    else:
        _clear("douyin-empty")
        if notify and made:
            notify(f"抖音接下来的发布时间差 {need - have} 条视频，已经自动补做了 {made} 条并排好，按时发。", title="已自动补齐抖音排期",
                   tags=["white_check_mark"])
    return made


def _youtube_signed_in() -> bool | None:
    """None when the agent browser could not be asked (not a lapsed login; a failed post is still reported by stuck)."""
    script = ("from playwright.sync_api import sync_playwright\n"
              "with sync_playwright() as p:\n"
              "    b = p.chromium.connect_over_cdp('http://127.0.0.1:9222'); pg = b.contexts[0].new_page()\n"
              "    pg.goto('https://studio.youtube.com/', wait_until='domcontentloaded', timeout=60000); pg.wait_for_timeout(6000)\n"
              "    ok = '/channel/' in pg.url; pg.close(); print('OK' if ok else 'OUT')\n")
    try:
        out = subprocess.run([str(Path.home() / "tools/browser-venv/bin/python"), "-c", script], capture_output=True, text=True,
                             timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return True if "OK" in out else False if "OUT" in out else None


def logins(notify=None) -> dict:
    from app.services import douyin, tiktok, weixin

    found = {"douyin": douyin.logged_in(), "tiktok": tiktok.logged_in(), "weixin": weixin.keepalive(None),
             "youtube": _youtube_signed_in()}
    fix = {"douyin": "发“抖音登录”扫码", "weixin": "发“视频号登录”扫码", "tiktok": "TikTok 要重新登录，告诉 Claude",
           "youtube": "在代理浏览器（noVNC）里重新登录谷歌账号，告诉 Claude"}
    names = {"douyin": "抖音", "tiktok": "TikTok", "weixin": "视频号", "youtube": "YouTube"}
    for key, ok in found.items():
        if ok is None:  # not looked at this hour (profile busy); no news
            continue
        if ok:
            _clear(f"login-{key}")
        else:
            _say(notify, f"login-{key}", f"{names[key]}的登录失效了，排队的视频发不出去。{fix[key]}。", f"{names[key]}需要重新登录")
    return found


def stuck(notify=None) -> None:
    """A queue whose first video failed at its last try (the failure note is left in its folder)."""
    from app.services import douyin, tiktok, weixin, youtube

    base = Path(utils.storage_dir("motion"))
    for key, name, queue, folder in (("douyin", "抖音", douyin.queued(), "douyin"), ("tiktok", "TikTok", tiktok.queued(), "tiktok"),
                                     ("weixin", "视频号", weixin.queued(), "weixin"), ("youtube", "YouTube", youtube.queued(), "youtube")):
        result = base / queue[0] / folder / "result.json" if queue else None
        try:
            state = json.loads(result.read_text("utf-8")) if result and result.is_file() else {}
        except (OSError, ValueError):
            state = {}
        if state.get("state") in ("error", "unknown", "blocked") and time.time() - float(state.get("at") or 0) < 6 * 3600:
            _say(notify, f"stuck-{key}", f"{name}队列第一条（{queue[0][:8]}）上次没发成：{str(state.get('note') or '')[:100]}。下一班会再试。",
                 f"{name}发布失败")
        else:
            _clear(f"stuck-{key}")


def main() -> None:
    from app.services import auto_video, motion_video

    cfg = motion_video.settings()
    auto_video.apply_llm_settings(cfg)
    notify = auto_video._notify
    if _making():
        logger.info("watchdog: a video is being made; queues checked next hour")
    else:
        try:  # a queued video held for naming a territory beside countries is mended where it waits (one an hour)
            from app.services import repair

            LOCK.write_text(str(time.time()), "utf-8")
            try:
                repair.mend_territory(1, notify)
            finally:
                LOCK.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"watchdog: mending a territory problem failed: {exc}")
        try:
            fill_douyin(cfg, notify)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"watchdog: filling Douyin's times failed: {exc}")
            _say(notify, "fill-failed", f"自动补齐抖音排期出错：{str(exc)[:150]}。告诉 Claude。", "看门程序出错")
    try:
        logins(notify)
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"watchdog: login check failed: {exc}")
    stuck(notify)


if __name__ == "__main__":
    main()
