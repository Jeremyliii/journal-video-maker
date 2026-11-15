import pytest


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch):
    """This machine's config.toml sends every LLM request to the Claude CLI first
    (claude_first); tests fake DeepSeek's _generate_response and must never reach Claude."""
    from app.config import config

    monkeypatch.setitem(config.auto_video, "claude_first", False)
