"""GPT on every script, through codex-ro (a read-only, rate-limited wrapper around the
Codex CLI, expected at ~/.local/bin/codex-ro).

It was added on 2026-10-26 after DeepSeek's lines kept reading awkwardly. A one-way fluency
pass then let a grammatical but vague opening through (2026-10-27), so the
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
import os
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
    return _json(claude_text(prompt, timeout=timeout, writer=False))   # the reviewer stays Claude: the writer is Gemini


def _claude_model() -> str:
    """[auto_video] claude_model: "sonnet" by default; "opus" writes better and is slower
    and uses more of the Claude plan's allowance (2026-10-28)."""
    from app.config import config

    return str(config.auto_video.get("claude_model") or "sonnet")


AGYP = Path("~/.local/bin/agyp").expanduser()


def _writer() -> str:
    """[auto_video] writer: "gemini" = titles and narration are written by Gemini (2026-12-14: Claude's titles and
    text were too poor; Gemini scored the last ten 5.0 and 3.1 out of 10). Anything else = Claude as before."""
    from app.config import config

    return str(config.auto_video.get("writer") or "claude")


GEMINI_WEB = Path.home() / "tools/gemini-web/ask.py"
BROWSER_PY = Path.home() / "tools/browser-venv/bin/python"


def _gemini_web(prompt: str, *, timeout: int = 600) -> str | None:
    """Gemini's answer through its chat page in the agent Chrome (~/tools/gemini-web/ask.py, one new chat per call).
    None when the page is unreachable, signed out, or declines ("超出了我的设计用途")."""
    if not (GEMINI_WEB.is_file() and BROWSER_PY.is_file()):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "PROMPT.md").write_text(
            prompt + "\n\n只输出要求的答案本身：不要解释，不要前言后语。", encoding="utf-8")
        try:
            result = subprocess.run([str(BROWSER_PY), str(GEMINI_WEB), str(Path(tmp) / "PROMPT.md")], capture_output=True,
                                    text=True, timeout=timeout + 60, env={**os.environ, "DISPLAY": ":99"})
        except subprocess.TimeoutExpired:
            return None
    answer = result.stdout.strip()
    if "Copy path" in answer:   # JSON shown as the page's tree view: keys and "Copy path" buttons, not JSON text
        logger.warning("Gemini chat page showed JSON as a tree view; asking the Gemini API instead")
        return None
    refusal = ("超出了我的设计用途", "超出了我的能力范围", "我只是一个语言模型", "我是一个文本 AI", "文本 AI", "语言模型，", "我只会生成文本", "超出了我的", "无法提供这方面的帮助",
               "没法帮上忙", "帮不上忙", "我只是一个语言模型")
    if len(answer) < 80 and any(r in answer for r in refusal):   # the chat page's stock refusals (2026-12-24)
        logger.warning(f"Gemini chat page refused ({answer[:40]}); asking the Gemini API instead")
        return None
    if result.returncode != 0 or not answer or "超出了我的设计用途" in answer or len(answer) < 2:
        logger.warning(f"Gemini chat page gave nothing usable: {(result.stderr or answer).strip()[-200:]}")
        return None
    return answer


def gemini_text(prompt: str, *, timeout: int = 600) -> str | None:
    """Gemini's answer as text, through the Antigravity CLI logged in on this machine, run in an empty folder.
    None when the CLI is missing, fails or says nothing."""
    from app.config import config

    web = _gemini_web(prompt, timeout=timeout)   # the chat page first: the CLI's quota runs out within hours (2026-12-15)
    if web:
        return web
    try:   # the Gemini API (key in config.toml, free tier) before the CLI, whose quota is tiny
        from app.services import llm
        api = llm._generate_response(prompt + "\n\n只输出要求的答案本身：不要解释，不要前言后语。")
        if api and not str(api).startswith("Error"):
            return str(api).strip()
        logger.warning(f"Gemini API gave nothing usable: {str(api)[:200]}")
    except Exception as e:
        logger.warning(f"Gemini API failed: {e}")
    if not AGYP.is_file():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "PROMPT.md").write_text(prompt, encoding="utf-8")
        try:
            result = subprocess.run(
                [str(AGYP), "--model", str(config.auto_video.get("gemini_model") or "gemini-4-neon-high"), "-p",
                 "PROMPT.md 里是完整的任务。读它，然后只输出它要求的答案本身：不要解释，不要前言后语，不要改动或新建任何文件，不要运行命令。"],
                capture_output=True, text=True, timeout=timeout, cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            logger.warning(f"Gemini gave no answer in {timeout}s")
            return None
    answer = result.stdout.strip()
    if result.returncode != 0 or not answer or answer.startswith("jetski:"):
        logger.warning(f"Gemini failed: {(result.stderr or result.stdout).strip()[-300:]}")
        return None
    return answer


def claude_text(prompt: str, *, timeout: int = 300, model: str | None = None, writer: bool = True) -> str | None:
    """Claude's answer as text, through the Claude CLI logged in on this machine: no tools,
    no MCP servers, no saved session. None when the CLI is missing or fails. ``model`` overrides
    [auto_video] claude_model for this one call (the opening line is written by opus)."""
    if writer and _writer() == "gemini":
        answer = gemini_text(prompt, timeout=max(timeout, 600))
        if answer:
            return answer
        logger.warning("Gemini wrote nothing; Claude stands in for this call")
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


def claude_look(prompt: str, folder: Path, *, timeout: int = 420) -> str | None:
    """Claude's answer about pictures: run in ``folder`` with only the Read tool, so it can open the image files
    the prompt names (and nothing outside that folder). None when the CLI is missing or fails."""
    if not CLAUDE.is_file():
        return None
    try:
        result = subprocess.run(
            [str(CLAUDE), "-p", "--model", _claude_model(), "--tools", "Read", "--no-session-persistence",
             "--strict-mcp-config", "--output-format", "text"],
            input=prompt, capture_output=True, text=True, timeout=timeout, cwd=str(folder),
        )
    except subprocess.TimeoutExpired:
        logger.warning(f"Claude looked at nothing in {timeout}s")
        return None
    if result.returncode != 0:
        logger.warning(f"Claude (pictures) failed: {(result.stderr or result.stdout).strip()[-300:]}")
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
