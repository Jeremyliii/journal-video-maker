"""A fresh 视频号助手 login from the PC WeChat (Xvfb :101) into the posting profile, no QR.

The PC WeChat opens 视频号助手 logged in from 视频号 → 我 (top right) → 发表视频; its built-in browser is restarted
first so the clicks land on known places. Exit 0 the posting profile is logged in, 1 not, 2 the PC WeChat is not
running or not logged in (then only a phone can help: scan its QR on :101).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = dict(os.environ, DISPLAY=":101")
COOKIES = ROOT / "storage" / "weixin" / "pc_cookies.json"
PROFILE = Path.home() / ".config" / "mpt-weixin" / "profile"
BROWSER_PYTHON = Path.home() / "tools" / "browser-venv" / "bin" / "python"


def xdo(*args: str) -> str:
    return subprocess.run(["xdotool", *args], env=ENV, capture_output=True, text=True, timeout=30).stdout.strip()


def windows() -> list[tuple[str, int, int, int, int]]:
    """(id, x, y, width, height) of each window titled 微信."""
    found = []
    for w in xdo("search", "--name", "^微信$").split():
        geo = dict(line.split("=", 1) for line in xdo("getwindowgeometry", "--shell", w).splitlines() if "=" in line)
        found.append((w, int(geo["X"]), int(geo["Y"]), int(geo["WIDTH"]), int(geo["HEIGHT"])))
    return found


def click(x: int, y: int) -> None:
    xdo("mousemove", str(x), str(y), "sleep", "0.3", "mousedown", "1", "sleep", "0.15", "mouseup", "1")


def session() -> str:
    try:
        return next(c["value"] for c in json.loads(COOKIES.read_text("utf-8")) if c["name"] == "sessionid")
    except (OSError, ValueError, StopIteration):
        return ""


def main() -> int:
    subprocess.run(["pkill", "-f", "RadiumWMPF/runtime/WeChatAppEx"], check=False)
    time.sleep(4)
    main_window = next((w for w in windows() if w[3] < 1000 and w[4] < 700), None)  # the chat window, 914x666
    if not main_window:
        print("PC WeChat not running or not logged in", file=sys.stderr)
        return 2
    w, x, y, _, _ = main_window
    xdo("windowactivate", w)
    time.sleep(1)
    click(x + 32, y + 319)  # 视频号 in the left bar
    browser = None
    for _ in range(30):
        time.sleep(1)
        browser = next((b for b in windows() if b[0] != w and b[4] > 700), None)
        if browser:
            break
    if not browser:
        print("视频号 window did not open", file=sys.stderr)
        return 1
    time.sleep(10)
    _, bx, by, bw, _ = browser
    click(bx + bw - 28, by + 69)  # 我 (top right)
    time.sleep(8)
    click(bx + 65, by + 253)  # 发表视频 → 视频号助手, logged in
    time.sleep(15)
    before = session()
    subprocess.run([sys.executable, str(ROOT / "scripts" / "weixin_pc_cookies.py"), str(COOKIES)], check=False)
    print("session", "renewed" if session() != before else "unchanged")
    return subprocess.run([str(BROWSER_PYTHON), str(ROOT / "scripts" / "weixin_browser.py"), "import-cookies", str(PROFILE),
                           str(COOKIES)]).returncode


if __name__ == "__main__":
    sys.exit(main())
