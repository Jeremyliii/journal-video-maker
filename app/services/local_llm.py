"""The open-source model running on this machine (llama.cpp's llama-server, deploy/local-llm.service).

Free per call, unlike the DeepSeek API: script polishing uses a local model instead of
paid API calls. The
server runs on the CPU with the weights memory-mapped, so the page cache they occupy is
given back whenever Z-Image needs the memory.
"""

from __future__ import annotations

import json
import re

import requests
from loguru import logger

from app.config import config

DEFAULT_URL = "http://127.0.0.1:8081"


def _url() -> str:
    return str(config.auto_video.get("local_llm_url") or DEFAULT_URL).rstrip("/")


def available() -> bool:
    try:
        return requests.get(f"{_url()}/health", timeout=5).ok
    except requests.RequestException:
        return False


# The model is Qwen3.6-35B-A3B IQ4_XS (since 2026-10-27; before it
# DeepSeek-R1-Distill-Qwen-14B). As second reviewer it raised real points where R1 always
# returned none; its polish keeps figures and length (R1 overran the 15% limit 3 times in 5)
# but only smooths small words. 15-30 s a call on the CPU instead of 2-5 minutes. Thinking
# stays off: on, it took 5-9 minutes and polished no better.
def chat_json(prompt: str, *, max_tokens: int = 6000, timeout: float = 900) -> dict | list | None:
    """The model's JSON answer to ``prompt``, or None when the server is down or the answer is not JSON."""
    try:
        response = requests.post(f"{_url()}/v1/chat/completions", timeout=timeout, json={
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3, "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},  # Qwen3: answer directly
        })
        response.raise_for_status()
        text = response.json()["choices"][0]["message"]["content"]
    except (requests.RequestException, KeyError, ValueError) as exc:
        logger.warning(f"local model call failed: {exc}")
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # reasoning models think aloud first
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        try:
            return json.loads(text[start:end + 1]) if start >= 0 else None
        except ValueError:
            logger.warning(f"local model gave no JSON: {text[:200]!r}")
            return None
