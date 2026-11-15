"""GPT on every script, through codex-ro (a read-only, rate-limited wrapper around the
Codex CLI, expected at ~/.local/bin/codex-ro).

It was added after DeepSeek's lines kept reading awkwardly. A one-way fluency pass then
let a grammatical but vague opening through, so the
review is a discussion now (discuss), about the opening question above all: GPT reads as an ordinary viewer and proposes a new opening (and at most three
sentence fixes, word for word); a second reviewer judges it — Claude through the Claude
CLI on this machine, else the free local model, which on its
first try only said "没有意见"; GPT answers each point and settles it. The reviewers never
rewrite the script: whole rewrites cut or added lab details, so the agreed opening and
fixes are put into the text as exact replacements (apply). The rounds are kept in
review.json and summarised in the delivery message.

ask() is also the stand-in writer when the DeepSeek account cannot answer (no credit):
see storyboard_workflow._request_json. Everything is skipped, with a log line, when Codex
is not logged in or its quota is used up.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from loguru import logger

from app.services import fact_check
from app.services.motion_prompts import (
    build_review_prompt,
    build_review_reply_prompt,
    build_second_opinion_prompt,
)

CODEX_RO = Path("~/.local/bin/codex-ro").expanduser()
CLAUDE = Path("~/.local/bin/claude").expanduser()


def available() -> bool:
    codex = shutil.which("codex")
    if not codex or not CODEX_RO.is_file():
        return False
    status = subprocess.run([codex, "login", "status"], capture_output=True, text=True, timeout=30)
    return status.returncode == 0 and "not logged in" not in (status.stdout + status.stderr).lower()


def ask(prompt: str, topic: str, *, folder: Path | None = None, timeout: int = 420) -> str | None:
    """GPT's answer as text, or None (not logged in, quota used up, Codex error).
    The same topic continues the same conversation; ``folder`` keeps the prompts."""
    if not available():
        logger.info("GPT skipped: Codex is not logged in on this machine")
        return None
    with tempfile.TemporaryDirectory() as tmp:
        where = folder or Path(tmp)
        where.mkdir(parents=True, exist_ok=True)
        prompt_file = where / f"{topic}-{int(time.time() * 1000)}.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        try:
            result = subprocess.run([str(CODEX_RO), "-t", topic, "-C", str(where), "-f", str(prompt_file)],
                                    capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.warning(f"GPT ({topic}) gave no answer in {timeout}s")
            return None
    if result.returncode != 0:
        logger.warning(f"GPT ({topic}) failed: {(result.stderr or result.stdout).strip()[-300:]}")
        return None
    return result.stdout.strip()


def ask_claude(prompt: str, *, timeout: int = 300) -> dict | None:
    """Claude's JSON answer (see claude_text), or None."""
    return _json(claude_text(prompt, timeout=timeout))


def _claude_model() -> str:
    """[auto_video] claude_model: "sonnet" by default; "opus" writes better and is slower
    and uses more of the Claude plan's allowance."""
    from app.config import config

    return str(config.auto_video.get("claude_model") or "sonnet")


def claude_text(prompt: str, *, timeout: int = 300, model: str | None = None) -> str | None:
    """Claude's answer as text, through the Claude CLI logged in on this machine: no tools,
    no MCP servers, no saved session. None when the CLI is missing or fails. ``model`` overrides
    [auto_video] claude_model for this one call (the opening line is written by opus)."""
    if not CLAUDE.is_file():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        try:
            result = subprocess.run(
                [str(CLAUDE), "-p", "--model", model or _claude_model(), "--tools", "", "--no-session-persistence",
                 "--strict-mcp-config", "--output-format", "text"],
                input=prompt, capture_output=True, text=True, timeout=timeout, cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            logger.warning(f"Claude gave no answer in {timeout}s")
            return None
    if result.returncode != 0:
        logger.warning(f"Claude failed: {(result.stderr or result.stdout).strip()[-300:]}")
        return None
    return result.stdout.strip()


def _json(text: str | None) -> dict | None:
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        answer = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except ValueError:
        logger.warning(f"GPT returned no JSON: {text[:200]!r}")
        return None
    return answer if isinstance(answer, dict) else None


def _proposal(answer: dict | None) -> dict | None:
    proposal = (answer or {}).get("proposal")
    hook = str((proposal or {}).get("opening_hook") or "").strip() if isinstance(proposal, dict) else ""
    return proposal if hook.endswith(("？", "?")) else None


def _points(answer: dict | None, key: str) -> list[str]:
    return [str(p) for p in (answer or {}).get(key) or [] if str(p).strip()]


def apply(voiceover: dict, proposal: dict) -> tuple[dict, list[dict]]:
    """The script with the new opening and the sentence fixes put in word for word; the rest
    of the text is untouched. Returns (script, fixes applied). A fix whose original is not in
    the text, or that changes a figure, is skipped."""
    text, hook = voiceover["full_voiceover"], voiceover.get("opening_hook", "")
    new_hook = str(proposal["opening_hook"]).strip()
    if hook and text.startswith(hook):
        text = new_hook + text[len(hook):]
    else:  # no recorded opening: the first question of the text
        first = re.split(r"(?<=[？?])", text, maxsplit=1)
        text = new_hook + (first[1] if len(first) > 1 else text)
    applied = []
    for fix in proposal.get("fixes") or []:
        old, new = str((fix or {}).get("old") or "").strip(), str((fix or {}).get("new") or "").strip()
        if not old or not new or old == new or old not in text[len(new_hook):]:
            continue
        if fact_check.figures(old) != fact_check.figures(new):
            logger.warning(f"sentence fix changes a figure, skipped: {old!r} → {new!r}")
            continue
        text = new_hook + text[len(new_hook):].replace(old, new, 1)
        applied.append({"old": old, "new": new})
    script = {**voiceover, "opening_hook": new_hook, "full_voiceover": text}
    for key in ("title", "cover_text"):
        if str(proposal.get(key) or "").strip():
            script[key] = str(proposal[key]).strip()
    return script, applied


def discuss(voiceover: dict, facts: list[str], task_id: str, *, hook_rule: str, goal: str,
            reviewers: list, folder: Path | None = None) -> tuple[dict | None, dict]:
    """(the script with the agreed opening and fixes, or None; the record of the discussion).

    ``reviewers``: [(name, ask(prompt) -> dict | None)], tried in order for the second
    opinion; when none answers or none objects, GPT's first proposal stands."""
    record: dict = {"hook_before": voiceover.get("opening_hook", ""), "rounds": []}
    topic = f"script-{task_id[:8]}-{int(time.time())}"  # a fresh conversation for each discussion
    first = _json(ask(build_review_prompt(voiceover, facts, hook_rule=hook_rule, goal=goal), topic, folder=folder))
    proposal = _proposal(first)
    if proposal is None:
        record["result"] = "GPT 没有给出方案"
        return None, record
    record["rounds"].append({"who": "GPT", "problems": _points(first, "problems"),
                             "proposal": proposal["opening_hook"]})
    prompt = build_second_opinion_prompt(voiceover, proposal, facts, _points(first, "problems"), goal=goal)
    second, name = None, ""
    for name, second_opinion in reviewers:
        try:
            second = second_opinion(prompt)
        except Exception as exc:  # try the next reviewer
            logger.warning(f"second reviewer {name} failed: {type(exc).__name__}: {exc}")
            continue
        if isinstance(second, dict):
            break
    if isinstance(second, dict):
        objections = _points(second, "problems")
        record["rounds"].append({"who": name, "problems": objections})
        if objections:
            reply = _json(ask(build_review_reply_prompt(objections, name), topic, folder=folder))
            final = _proposal(reply)
            record["rounds"].append({"who": "GPT", "replies": _points(reply, "replies"),
                                     "proposal": (final or proposal)["opening_hook"]})
            proposal = final or proposal
    script, fixes = apply(voiceover, proposal)
    record.update(hook_after=script["opening_hook"], fixes=fixes)
    return script, record


def summary(record: dict) -> str:
    """One paragraph for the delivery message."""
    rounds = record.get("rounds") or []
    if not rounds:
        return ""
    text = "审稿讨论：GPT 先提了新开头"
    if len(rounds) > 1:
        objections = len(rounds[1].get("problems", []))
        text += f"，{rounds[1]['who']}复审提了 {objections} 条意见" if objections else f"，{rounds[1]['who']}复审认可"
    text += "，GPT 逐条回应后定稿" if len(rounds) > 2 else ""
    fixes = len(record.get("fixes") or [])
    text += f"；另外改通顺了 {fixes} 句。" if fixes else "；正文没动。"
    if record.get("applied") is False:
        text += f"（结果没通过数字或长度检查，用的是原稿：{record.get('rejected', '')}）"
    elif record.get("hook_before") != record.get("hook_after"):
        text += f"\n开头从“{record['hook_before']}”改成“{record['hook_after']}”。"
    return text


def as_text(record: dict) -> str:
    """The whole discussion, readable on the phone (review.txt next to the video)."""
    lines = [f"开头（原稿）：{record.get('hook_before', '')}", f"开头（定稿）：{record.get('hook_after', '')}", ""]
    for number, item in enumerate(record.get("rounds") or [], 1):
        lines.append(f"第 {number} 轮 · {item['who']}：")
        lines += [f"- {p}" for p in item.get("problems", []) + item.get("replies", [])] or ["- 没有意见"]
        if item.get("proposal"):
            lines.append(f"→ 提的开头：{item['proposal']}")
        lines.append("")
    if record.get("fixes"):
        lines.append("改通顺的句子：")
        lines += [f"- {f['old']} → {f['new']}" for f in record["fixes"]]
        lines.append("")
    if record.get("result"):
        lines.append(record["result"])
    return "\n".join(lines).strip() + "\n"
