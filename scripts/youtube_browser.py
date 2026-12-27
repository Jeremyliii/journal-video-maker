"""YouTube Shorts through YouTube Studio in the agent browser (Chrome with CDP on 127.0.0.1:9222, where the user is signed
in to their Google account; 2026-11-30). No API keys: the same pages a person
uses. Every step leaves a screenshot in <out dir>; result.json says what happened.

    python scripts/youtube_browser.py upload <video> <out dir> --title "..." --description "..." [--visibility public]
    python scripts/youtube_browser.py thumbnail <video id> <title> <out dir>     the title card as the cover
"""
import argparse
import os
import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

CDP = "http://127.0.0.1:9222"
STUDIO = "https://studio.youtube.com/"
VISIBILITY = {"public": "PUBLIC", "unlisted": "UNLISTED", "private": "PRIVATE"}


def upload(video: str, out_dir: str, title: str, description: str, visibility: str) -> int:
    """0 published (result.json has the link), 1 not signed in, 4 the page did not behave as expected."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def result(state: str, **extra) -> None:
        (out / "result.json").write_text(json.dumps({"state": state, **extra, "at": time.time()}, ensure_ascii=False), "utf-8")

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(CDP)
        page = browser.contexts[0].new_page()
        step = 0
        submitted = False

        def shot(name: str) -> None:
            nonlocal step
            step += 1
            page.screenshot(path=str(out / f"{step:02d}-{name}.png"))

        try:
            page.goto(STUDIO, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(6000)
            match = re.search(r"/channel/(UC[\w-]+)", page.url)
            if not match:
                shot("not-signed-in")
                result("login", note="YouTube Studio did not open a channel (signed out?)")
                return 1
            page.goto(f"{STUDIO}channel/{match.group(1)}/videos/upload?d=ud", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_selector("input[type=file]", state="attached", timeout=60000)
            # the browser runs on this machine: it is given the file's path (DOM.setFileInputFiles) and reads it itself;
            # Playwright would copy the file through the debugging connection and refuses more than 50 MB (2026-11-30)
            cdp = page.context.new_cdp_session(page)
            node = cdp.send("DOM.querySelector", {"nodeId": cdp.send("DOM.getDocument", {"depth": 0})["root"]["nodeId"],
                                                  "selector": "input[type=file]"})["nodeId"]
            cdp.send("DOM.setFileInputFiles", {"files": [str(Path(video).resolve())], "nodeId": node})
            page.wait_for_selector("#title-textarea #textbox", timeout=120000)
            page.wait_for_timeout(3000)
            shot("details")
            box = page.locator("#title-textarea #textbox")
            box.click()
            page.keyboard.press("Control+A")
            page.keyboard.type(title[:100], delay=10)
            desc = page.locator("#description-textarea #textbox")
            desc.click()
            page.keyboard.press("Control+A")
            page.keyboard.type(description[:4900], delay=2)
            thumb = os.environ.get("YT_THUMB")  # a long video's own thumbnail (history series); Shorts set theirs later
            if thumb:
                try:
                    for sel in ("ytcp-thumbnail-uploader input[type=file]", "input[type=file][accept*='image']"):
                        found = cdp.send("DOM.querySelector", {"nodeId": cdp.send("DOM.getDocument", {"depth": 0})["root"]["nodeId"], "selector": sel})["nodeId"]
                        if found:
                            cdp.send("DOM.setFileInputFiles", {"files": [str(Path(thumb).resolve())], "nodeId": found})
                            page.wait_for_timeout(6000)
                            break
                    shot("thumb")
                except Exception as exc:  # noqa: BLE001 (the video still goes up; the thumbnail is set afterwards)
                    print(f"thumbnail not set: {exc}", file=sys.stderr)
            page.locator("tp-yt-paper-radio-button[name=VIDEO_MADE_FOR_KIDS_NOT_MFK]").click()
            page.wait_for_timeout(800)
            more = page.locator("#toggle-button")
            if more.count() and more.first.is_visible():
                more.first.click()
                page.wait_for_timeout(1500)
            # altered or synthetic content: a narrated summary of a paper is no realistic depiction of a real person or event
            altered_no = page.locator("tp-yt-paper-radio-button[name=VIDEO_HAS_ALTERED_CONTENT_" + ("YES" if os.environ.get("YT_ALTERED") else "NO") + "]")
            if altered_no.count():
                altered_no.first.click()
            shot("filled")
            for _ in range(600):  # a long video: closing the page before the file is up interrupts the upload (2026-12-15)
                progress = page.locator("ytcp-video-upload-progress, .progress-label").first
                text = progress.inner_text() if progress.count() else ""
                if not any(x in text for x in ("正在上传", "Uploading", "已完成", "% ")):
                    break
                page.wait_for_timeout(3000)
            for _ in range(3):
                page.locator("#next-button").click()
                page.wait_for_timeout(2500)
            page.locator(f"tp-yt-paper-radio-button[name={VISIBILITY[visibility]}]").click()
            page.wait_for_timeout(1500)
            link = ""
            anchor = page.locator("a.style-scope.ytcp-video-info, ytcp-video-info a")
            if anchor.count():
                link = anchor.first.get_attribute("href") or ""
            shot("visibility")
            # the checks (copyright) may still run: publishing is allowed meanwhile
            page.locator("#done-button").click()
            submitted = True  # from here on an error is "maybe published": never uploaded again (audit 2026-12-05)
            for _ in range(60):
                page.wait_for_timeout(2000)
                body = page.inner_text("body")
                if any(x in body for x in ("视频已发布", "Video published", "已发布", "Video uploaded")) or page.locator("ytcp-video-share-dialog").count():
                    break
            shot("published")
            if not link:
                found = page.locator("ytcp-video-share-dialog a, a[href*='youtu.be'], a[href*='/shorts/']")
                link = found.first.get_attribute("href") if found.count() else ""
            result("posted", link=link)
            return 0
        except Exception as exc:  # noqa: BLE001
            try:
                shot("error")
            except Exception:  # noqa: BLE001
                pass
            if submitted:
                result("unknown", note=f"Done was clicked, then {type(exc).__name__}: {str(exc)[:200]}")
                return 0
            result("error", note=f"{type(exc).__name__}: {str(exc)[:300]}")
            return 4
        finally:
            page.close()


def thumbnail(video_id: str, title: str, out_dir: str) -> int:
    """The Short's cover set to the frame of its title card (2026-12-02):
    YouTube had picked a figure from the middle. A custom picture needs a phone-verified channel; the frames it offers
    do not, and its third offer is the title card (the video ends on its opening line). 0 set, 4 not."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(CDP)
        page = browser.contexts[0].new_page()
        try:
            page.bring_to_front()  # Studio does not draw in a background tab
            page.goto(STUDIO, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(6000)
            match = re.search(r"/channel/(UC[\w-]+)", page.url)
            if not match:
                return 1
            # the edit page opened by its address stays blank: it is reached from the channel's list of Shorts
            page.goto(f"{STUDIO}channel/{match.group(1)}/videos/short", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_selector("ytcp-video-row", timeout=60000)
            page.wait_for_timeout(2000)
            if len(video_id) != 11:
                raise RuntimeError(f"bad video id {video_id!r}")  # an empty one matched every link
            link = page.locator(f"a[href*='{video_id}']")
            (link.first if link.count() else page.get_by_text(title, exact=True).first).click()
            for _ in range(30):
                page.wait_for_timeout(2000)
                if page.locator("#title-textarea").count() and page.evaluate("document.body.innerText.length") > 500:
                    break
            if video_id not in page.url:
                raise RuntimeError(f"opened {page.url}, not {video_id}")
            pick = page.get_by_text("从视频中选择", exact=True).first
            for _ in range(10):
                if pick.is_visible():
                    break
                page.wait_for_timeout(1500)
            if not pick.is_visible():  # it was counted as "set already"; a changed page did the same (audit 2026-12-05)
                raise RuntimeError("no 从视频中选择 on the edit page")
            pick.click()
            page.wait_for_selector("ytcp-still-cell#still-2", timeout=30000)
            page.wait_for_timeout(3000)
            page.locator("ytcp-still-cell#still-2 button").first.click()
            page.wait_for_timeout(1000)
            done = page.get_by_role("button", name="完成").last
            if not done.is_enabled():
                page.get_by_role("button", name="取消").last.click()
                (out / "thumbnail.json").write_text(json.dumps({"state": "already", "at": time.time()}), "utf-8")
                return 0  # the title card was already its cover
            done.click()
            page.wait_for_timeout(2000)
            page.locator("#save").first.click()
            saved = False
            for _ in range(30):
                page.wait_for_timeout(1000)
                if page.get_by_text("更改已保存").count():
                    saved = True
                    break
            page.screenshot(path=str(out / "thumbnail.png"))
            if not saved:  # was recorded as set without it (audit 2026-12-05)
                raise RuntimeError("saved, but no 更改已保存")
            (out / "thumbnail.json").write_text(json.dumps({"state": "set", "at": time.time()}), "utf-8")
            return 0
        except Exception as exc:  # noqa: BLE001 (frames not made yet, the page changed): tried again next run
            try:
                page.screenshot(path=str(out / "thumbnail-error.png"))
            except Exception:  # noqa: BLE001
                pass
            (out / "thumbnail.json").write_text(json.dumps({"state": "error", "note": f"{type(exc).__name__}: {str(exc)[:300]}",
                                                            "at": time.time()}, ensure_ascii=False), "utf-8")
            return 4
        finally:
            page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("upload")
    one.add_argument("video")
    one.add_argument("out")
    one.add_argument("--title", required=True)
    one.add_argument("--description", default="")
    one.add_argument("--visibility", choices=sorted(VISIBILITY), default="public")
    two = commands.add_parser("thumbnail")
    two.add_argument("video_id")
    two.add_argument("title")
    two.add_argument("out")
    args = parser.parse_args()
    if args.command == "thumbnail":
        sys.exit(thumbnail(args.video_id, args.title, args.out))
    sys.exit(upload(args.video, args.out, args.title, args.description, args.visibility))
