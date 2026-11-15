"""Phone notifications through ntfy (https://ntfy.sh).

Messages the server publishes carry the ``BOT_TAG`` tag, so the order listener
can tell them apart from orders the user types into the same topic.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Iterator

import requests
from loguru import logger


BOT_TAG = "mpt-bot"


def _header(value: str) -> str:
    """ntfy decodes RFC 2047 words, which lets headers carry Chinese text."""
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="


def publish(
    server: str,
    topic: str,
    message: str,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    click: str | None = None,
    download_url: str | None = None,
    attachment: Path | None = None,
    priority: int | None = None,
    timeout: float = 120,
    cover_url: str | None = None,
) -> bool:
    """Send one message; with ``attachment`` the file is uploaded alongside it.

    ``priority`` 1-5 (ntfy's scale, 3 = default); 2 delivers without sound.
    ``download_url`` / ``cover_url`` add "download" buttons: the phone app only
    previews attached images, so the cover also gets a real download link.
    """
    if not server or not topic:
        return False
    if priority is None and os.environ.get("MPT_NTFY_PRIORITY", "").isdigit():
        priority = int(os.environ["MPT_NTFY_PRIORITY"])
    all_tags = [*(tags or []), BOT_TAG]
    buttons = [(label, url) for label, url in (("video", download_url), ("cover", cover_url)) if url]
    actions = [
        {"action": "view", "label": "下载视频" if label == "video" else "下载封面", "url": url, "clear": False}
        for label, url in buttons
    ]
    try:
        if attachment is not None:
            headers = {
                "Title": _header(title or ""),
                "Message": _header(message),
                "Tags": ",".join(all_tags),
                "Filename": attachment.name,
            }
            if click:
                headers["Click"] = click
            if priority:
                headers["Priority"] = str(priority)
            if buttons:
                # Plain ASCII: the action header grammar is comma-separated.
                headers["Actions"] = "; ".join(f"view, Download {label}, {url}" for label, url in buttons)
            with attachment.open("rb") as body:
                response = requests.put(
                    f"{server.rstrip('/')}/{topic}", data=body, headers=headers, timeout=timeout
                )
        else:
            payload = {"topic": topic, "message": message, "tags": all_tags}
            if title:
                payload["title"] = title
            if click:
                payload["click"] = click
            if actions:
                payload["actions"] = actions
            if priority:
                payload["priority"] = priority
            response = requests.post(
                server.rstrip("/") + "/",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
        if response.status_code >= 400:
            logger.warning(f"ntfy publish failed: HTTP {response.status_code} {response.text[:200]}")
            return False
        return True
    except (OSError, requests.RequestException) as exc:
        logger.warning(f"ntfy publish failed: {type(exc).__name__}: {exc}")
        return False


def stream(server: str, topic: str, *, since: str | None, timeout: float = 90) -> Iterator[dict]:
    """Yield events from the topic's JSON stream until the connection drops."""
    params = {"since": since} if since else {}
    with requests.get(
        f"{server.rstrip('/')}/{topic}/json",
        params=params,
        stream=True,
        timeout=(15, timeout),  # ntfy sends keepalives every ~45 s
    ) as response:
        response.raise_for_status()
        for line in response.iter_lines():  # bytes; json.loads decodes UTF-8 itself
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue
