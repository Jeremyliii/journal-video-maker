"""Every journal episode also gets an English version for TikTok."""
import pytest

from app.services import english_version, motion_video

ZH = {"title": "每天走路，老年痴呆的迹象会少吗？", "cover_text": "走路", "description": "简介", "hashtags": ["走路"],
      "full_voiceover": "每天走路，老年痴呆的迹象会少吗？走得多的人少了近一半。关注我，带你了解更多知识。",
      "scenes": [
          {"scene_id": 1, "type": "paper", "voice_text": "每天走路，老年痴呆的迹象会少吗？", "headline": "每天走路，老年痴呆的迹象会少吗？",
           "text": "", "source": "", "data": {"mode": "hook"}},
          {"scene_id": 2, "type": "number", "voice_text": "每天3000步就开始有好处。", "headline": "", "text": "",
           "source": "《自然·医学》2025年", "data": {"count_to": 3000, "decimals": 0, "label": "开始有好处"}},
          {"scene_id": 3, "type": "ending", "voice_text": "关注我，带你了解更多知识。", "headline": "", "text": "",
           "source": "", "data": {}}]}


def answer(**override):
    base = {"title": "Can walking every day slow dementia?", "cover_text": "Walk more?", "description": "A study.",
            "hashtags": ["#walking", "science"],
            "scenes": [{"scene_id": 1, "voice_text": "Can walking every day slow dementia?", "headline": "x", "text": "", "source": "", "data": {"mode": "hook"}},
                       {"scene_id": 2, "voice_text": "Just 3,000 steps a day starts to help.", "headline": "", "text": "",
                        "source": "Nature Medicine, 2025", "data": {"count_to": 3000, "decimals": 0, "label": "Benefits start"}},
                       {"scene_id": 3, "voice_text": "Follow!", "headline": "", "text": "", "source": "", "data": {}}]}
    base.update(override)
    return base


def test_the_english_plan_keeps_shots_and_numbers(monkeypatch):
    monkeypatch.setattr(english_version.workflow, "_request_json", lambda prompt, **k: answer())
    en = english_version.translate(ZH, ["F1：每天约3000步开始有好处"], {"date": "2025-11-03"}, "t")
    assert [s["type"] for s in en["scenes"]] == ["paper", "number", "ending"]
    assert en["scenes"][1]["data"] == {"count_to": 3000, "decimals": 0, "label": "Benefits start"}
    assert en["scenes"][0]["headline"] == "Can walking every day slow dementia?"   # the hook card shows the question
    assert en["scenes"][-1]["voice_text"] == english_version.ENDING
    assert en["full_voiceover"].endswith(english_version.ENDING) and en["hashtags"] == ["walking", "science"]


def test_an_invented_number_is_sent_back(monkeypatch):
    bad = answer()
    bad["scenes"][1]["voice_text"] = "Just 3,000 steps a day cut risk by 40%."
    replies = [bad, answer()]
    monkeypatch.setattr(english_version.workflow, "_request_json", lambda prompt, **k: replies.pop(0))
    english_version.translate(ZH, [], {"date": "2025-11-03"}, "t")
    assert not replies  # the 40% answer was rejected and asked again
    changed = answer()
    changed["scenes"][1]["data"]["count_to"] = 300
    monkeypatch.setattr(english_version.workflow, "_request_json", lambda prompt, **k: changed)
    with pytest.raises(RuntimeError):
        english_version.translate(ZH, [], {"date": "2025-11-03"}, "t")


def test_english_captions_break_between_words():
    chunks = motion_video._caption_chunks_en("Can walking every day slow down Alzheimer's? A new study followed 300 people.")
    assert all(len(c) <= 26 for c in chunks) and "Alzheimer's?" in " ".join(chunks)
    assert " ".join(chunks).split() == "Can walking every day slow down Alzheimer's? A new study followed 300 people".split()
