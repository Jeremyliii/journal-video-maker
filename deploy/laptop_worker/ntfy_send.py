"""Send a message (optionally with one file attached) to an ntfy topic.

    python ntfy_send.py TOPIC "title" "message" [file] [--priority 2]

Standard library only. Non-ASCII header values use RFC 2047, which ntfy decodes.
"""

import base64
import json
import sys
import urllib.request
from pathlib import Path

SERVER = "https://ntfy.sh"


def header(value: str) -> str:
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="


def send(topic: str, title: str, message: str, attachment: Path | None, priority: int) -> int:
    if attachment:
        request = urllib.request.Request(
            f"{SERVER}/{topic}",
            data=attachment.read_bytes(),
            method="PUT",
            headers={
                "Title": header(title),
                "Message": header(message),
                "Filename": attachment.name,
                "Priority": str(priority),
                "Tags": "art,mpt-bot",
            },
        )
    else:
        body = {"topic": topic, "title": title, "message": message, "priority": priority, "tags": ["art", "mpt-bot"]}
        request = urllib.request.Request(
            SERVER + "/",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.status


if __name__ == "__main__":
    args = sys.argv[1:]
    priority = 2
    if "--priority" in args:
        index = args.index("--priority")
        priority = int(args[index + 1])
        del args[index : index + 2]
    topic, title, message = args[0], args[1], args[2]
    if message.startswith("@"):  # @path: read a multi-line message from a UTF-8 file
        message = Path(message[1:]).read_text(encoding="utf-8")
    file = Path(args[3]) if len(args) > 3 else None
    print(send(topic, title, message, file, priority))
