from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.services import auto_video, fact_check, journal_video, motion_video


@pytest.fixture(autouse=True)
def _own_photo_pause_file(monkeypatch, tmp_path):
    """The real pause file in /tmp belongs to the running service: tests never read or write it."""
    from app.services import stock_photos

    monkeypatch.setattr(stock_photos, "PAUSE_FILE", tmp_path / "photo-pause")

PAPER = {
    "doi": "10.15288/jsad.25-00435", "doi_url": "https://doi.org/10.15288/jsad.25-00435",
    "title": "Alcohol Intake and Health Study: No Protective Effect at Low Levels",
    "journal": "Journal of Studies on Alcohol and Drugs", "date": "2026-06-09",
    "authors": [f"Author {i}" for i in range(12)], "institution": "Centre for Addiction and Mental Health",
    "country": "CA", "abstract": "At 14 drinks per week for males the risk of an alcohol-caused death was 1:25 (4%). " * 8,
    "pdf_url": "", "pmid": "", "release": "Just two drinks a day may be riskier. 7 drinks a week.",
    "release_title": "Just two drinks a day may be far riskier than you think",
    "release_url": "https://www.sciencedaily.com/releases/2026/10/261024222030.htm",
}


@pytest.mark.parametrize(
    ("text", "hint"),
    [("期刊", ""), ("期刊 睡眠", "睡眠"), ("论文视频：社交", "社交"), ("期刊 https://doi.org/10.1/x", "https://doi.org/10.1/x")],
)
def test_order_words(text, hint):
    assert journal_video.ORDER.match(text).group(3).strip() == hint
    assert auto_video.JOURNAL_ORDER.match(text).group(3).strip() == hint


def test_topics_that_merely_mention_studies_stay_topic_videos():
    assert not auto_video.JOURNAL_ORDER.match("研究表明欧洲人更爱抱怨")


def test_daily_order_is_queued_once_with_the_day_theme(tmp_path: Path, monkeypatch):
    from datetime import date

    def work_dir(*parts: str) -> Path:
        path = tmp_path.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    monkeypatch.setattr(auto_video, "work_dir", work_dir)
    monday = date(2026, 10, 26)
    path = journal_video.enqueue_daily(monday)
    order = json.loads(path.read_text(encoding="utf-8"))
    theme = journal_video.theme_of(monday)  # an 8-day cycle since 2026-10-30, not the weekday
    assert (order["kind"], order["topic"], order["order_id"]) == ("journal", f"期刊 {theme}", "journal-2026-10-26")
    assert journal_video.enqueue_daily(monday) is None  # already queued today
    path.rename(work_dir("done") / path.name)
    assert journal_video.enqueue_daily(monday) is None  # already made today
    sunday = journal_video.enqueue_daily(date(2026, 11, 1))
    assert json.loads(sunday.read_text(encoding="utf-8"))["topic"] == "期刊 " + journal_video.theme_of(date(2026, 11, 1))


def test_abstract_from_openalex_inverted_index():
    assert journal_video._abstract({"risk": [1], "Alcohol": [0], "rises": [2]}) == "Alcohol risk rises"
    assert journal_video._abstract(None) == ""


def test_brief_keeps_only_facts_whose_figures_are_in_the_source(monkeypatch):
    monkeypatch.setattr(journal_video.workflow, "_request_json", lambda prompt, **kw: {
        "title_zh": "少量饮酒也没有保护作用", "journal_zh": "", "finding": "少量饮酒没有好处",
        "study": "美国人群建模", "limitations": "只是人群估计",
        "known_facts": ["男性每周14杯时，酒精致死风险为每25人中有1人（4%）", "每天喝3杯的人寿命缩短10年", "低量饮酒没有净保护作用"],
    })
    data, meta, dropped = journal_video.brief(PAPER, "t", 60)
    assert dropped == ["每天喝3杯的人寿命缩短10年"]  # 10 is not in the paper or the release
    assert data.known_facts[0] == "F1：这项研究于2026年6月发表在期刊 Journal of Studies on Alcohol and Drugs上"
    assert len(data.known_facts) == 3 and data.target_duration == 60
    assert meta["title_zh"] == "少量饮酒也没有保护作用" and meta["doi_url"] == PAPER["doi_url"]


def test_abstract_page_is_a_full_page(tmp_path: Path):
    out = journal_video.abstract_page(PAPER, tmp_path / "paper.png")
    assert Image.open(out).size == journal_video.PAGE


def test_first_page_falls_back_to_the_abstract_page(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(journal_video, "pdf_first_page", lambda url, out: None)
    assert journal_video.first_page({**PAPER, "pdf_url": "https://x/paper.pdf"}, tmp_path / "p.png") == "abstract"
    assert (tmp_path / "p.png").is_file()


def test_pdf_first_page_rejects_html(tmp_path: Path, monkeypatch):
    class Response:
        status_code, content = 200, b"<html>Just a moment...</html>"

    monkeypatch.setattr(journal_video.requests, "get", lambda *a, **k: Response())
    assert journal_video.pdf_first_page("https://x/paper.pdf", tmp_path / "p.png") is None


def _raw_scenes(types):
    return [{"voice_text": f"第{i}句。", "type": t, "headline": "标题", "sd_prompt": "x" if t in ("hook", "illustration") else ""}
            for i, t in enumerate(types, 1)]


def test_journal_videos_open_on_the_paper():
    raw = _raw_scenes(["hook", "illustration", "statement", "paper", "ending"])
    scenes = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：事实"], paper=True)
    # the paper may come back in the body, scrolling
    assert [s["type"] for s in scenes] == ["paper", "paper", "statement", "paper", "ending"]
    assert [s["data"].get("mode") for s in scenes] == ["hook", "source", None, "scroll", None]


def test_journal_videos_use_few_pictures_and_keep_photo_queries():
    raw = _raw_scenes(["hook", "statement"] + ["illustration"] * 6 + ["ending"])
    raw[2]["photo_query"] = "glass of red wine"
    scenes = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：事实"], paper=True)
    assert [s["type"] for s in scenes].count("illustration") == motion_video.MAX_JOURNAL_PICTURES
    assert scenes[2]["photo_query"] == "glass of red wine"
    topic = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：事实"])
    assert topic[2]["photo_query"] == "" and [s["type"] for s in topic].count("illustration") == 6


def test_first_shot_shows_the_whole_spoken_question():
    raw = _raw_scenes(["hook", "statement", "statement", "ending"])
    raw[0].update(headline="每天喝咖啡越喝越胖，真怪糖吗？", voice_text="你每天喝一杯咖啡却越来越胖，这真的怪糖吗？")
    scenes = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：事实"], paper=True)
    assert scenes[0]["headline"] == "你每天喝一杯咖啡却越来越胖，这真的怪糖吗？"


def _script(text: str, title: str = "标题") -> dict:
    return {"opening_hook": text.split("？")[0] + "？", "full_voiceover": text, "title": title,
            "cover_text": "封面", "description": "简介", "hashtags": ["a"]}


def test_polish_keeps_a_fluent_version_only_if_figures_are_unchanged(monkeypatch):
    from app.models.storyboard import StoryboardInput

    data = StoryboardInput(topic="t", rough_copy="r", core_conclusion="c", known_facts=["F1：40%"], target_duration=60)
    body = "研究人员分析了很多年的全国饮食调查，发现大家喝咖啡的量没怎么变，变的是往咖啡里加的东西。" * 3
    ending = "关注我，带你了解更多世界真相。"
    original = _script(f"你每天那杯咖啡越喝越胖，真怪糖吗？热量涨近40%。{body}{ending}")
    fluent = _script(f"你每天喝一杯咖啡却越来越胖，这真的怪糖吗？咖啡的热量涨了将近40%。{body}{ending}")
    changed = _script(f"你每天喝一杯咖啡却越来越胖，这真的怪糖吗？咖啡的热量涨了将近50%。{body}{ending}")
    dropped = _script(f"你每天喝一杯咖啡却越来越胖，这真的怪糖吗？咖啡的热量涨了不少。{body}{ending}")
    review = motion_video.script_review
    monkeypatch.setattr(motion_video.local_llm, "available", lambda: False)
    monkeypatch.setattr(review, "available", lambda: True)
    monkeypatch.setattr(motion_video, "_request_voiceover", lambda prompt, data, task_id, stage, **k: fluent)
    monkeypatch.setattr(review, "discuss", lambda *a, **k: (changed, {"rounds": []}))  # GPT turned 40% into 50%
    result = motion_video.polish_script("t", data, original, {"polish_with_api": True})
    assert result["full_voiceover"] == fluent["full_voiceover"] and result["polished"] == ["deepseek"]
    cfg = {"gpt_script_review": False, "polish_with_api": True}
    assert motion_video.polish_script("t", data, original, cfg)["polished"] == ["deepseek"]
    monkeypatch.setattr(motion_video, "_request_voiceover", lambda *a, **k: pytest.fail("the paid API must not be called"))
    monkeypatch.setattr(review, "discuss", lambda *a, **k: (fluent, {"rounds": []}))
    assert motion_video.polish_script("t", data, original, {})["polished"] == ["discussion"]  # default: no paid polish
    monkeypatch.setattr(review, "discuss", lambda *a, **k: (dropped, {"rounds": []}))
    assert motion_video.polish_script("t", data, original, {})["polished"] == []  # dropping a figure is a change too
    monkeypatch.setattr(review, "available", lambda: False)  # no Codex login: the local model alone
    monkeypatch.setattr(motion_video.local_llm, "available", lambda: True)
    monkeypatch.setattr(motion_video.local_llm, "chat_json", lambda prompt: {"full_voiceover": fluent["full_voiceover"]})
    local = motion_video.polish_script("t", data, original, {})
    assert local["polished"] == ["local"] and local["full_voiceover"] == fluent["full_voiceover"]
    assert local["title"] == original["title"]  # fields the model left out stay as they were


def test_gpt_is_skipped_without_a_codex_login(monkeypatch):
    from app.services import script_review

    monkeypatch.setattr(script_review, "available", lambda: False)
    monkeypatch.setattr(script_review.subprocess, "run", lambda *a, **k: pytest.fail("must not call codex"))
    assert script_review.ask("问题", "topic") is None
    assert script_review.discuss(_script("问？关注我，带你了解更多世界真相。"), [], "task", hook_rule="", goal="",
                                 reviewers=[("Claude", lambda p: pytest.fail("no round 2 without round 1"))])[0] is None


def test_gpt_and_claude_settle_the_opening_and_leave_the_rest_alone(monkeypatch, tmp_path: Path):
    """The models really discuss the script, and the opening matters most:
    three rounds on the opening, all on record; the body keeps every detail."""
    from app.models.storyboard import StoryboardInput
    from app.services import script_review

    ending = "关注我，带你了解更多世界真相。"
    body = "研究人员让志愿者服用压力激素或安慰剂，再看图片。第二天测试他们记住了多少，每人做2次。"
    original = _script(f"你有没有发现，越紧张的时候，有些画面越忘不掉？{body}{ending}")
    first = {"opening_hook": "压力激素会怎样影响你的记忆？", "title": "压力和记忆", "cover_text": "压力和记忆",
             "fixes": [{"old": "再看图片", "new": "然后看一组图片"},
                       {"old": "不在稿子里的句子", "new": "随便"},
                       {"old": "每人做2次", "new": "每人做3次"}]}  # changes a figure: skipped
    final = {**first, "opening_hook": "压力大的时候，为什么带情绪的事特别容易记住？"}
    answers = iter([
        json.dumps({"problems": ["开头的“有些画面”太空"], "proposal": first}, ensure_ascii=False),
        "```json\n" + json.dumps({"replies": ["第1条：同意"], "proposal": final}, ensure_ascii=False) + "\n```",
    ])
    topics, seen = [], []
    monkeypatch.setattr(script_review, "ask", lambda prompt, topic, **k: topics.append(topic) or next(answers))

    def second(prompt):
        seen.append(prompt)
        return {"problems": ["“压力激素”对普通人太陌生，建议问生活里的情况"]}

    broken = lambda prompt: (_ for _ in ()).throw(RuntimeError("CLI missing"))  # noqa: E731
    result, record = script_review.discuss(original, ["F1：事实"], "task-1234", hook_rule="规则", goal="目标",
                                           reviewers=[("Claude", broken), ("本地模型", second)])
    assert result["full_voiceover"] == (
        "压力大的时候，为什么带情绪的事特别容易记住？研究人员让志愿者服用压力激素或安慰剂，然后看一组图片。"
        f"第二天测试他们记住了多少，每人做2次。{ending}"
    )
    assert result["opening_hook"] == final["opening_hook"] and result["title"] == "压力和记忆"
    assert record["fixes"] == [{"old": "再看图片", "new": "然后看一组图片"}]
    assert len(set(topics)) == 1 and len(topics) == 2  # GPT's reply continues its own conversation
    assert "压力激素会怎样影响你的记忆" in seen[0]  # the second reviewer judges GPT's proposal
    assert [r["who"] for r in record["rounds"]] == ["GPT", "本地模型", "GPT"]  # Claude failed: the next reviewer
    record["applied"] = True
    text = script_review.summary(record)
    assert "本地模型复审提了 1 条意见" in text and "改通顺了 1 句" in text and "开头从“你有没有发现" in text
    assert "第 3 轮 · GPT" in script_review.as_text(record) and "再看图片 → 然后看一组图片" in script_review.as_text(record)

    data = StoryboardInput(topic="t", rough_copy="r", core_conclusion="c", known_facts=["F1：事实"], target_duration=60)
    monkeypatch.setattr(script_review, "available", lambda: True)
    monkeypatch.setattr(script_review, "discuss", lambda *a, **k: (result, {"rounds": [{"who": "GPT", "problems": []}]}))
    monkeypatch.setattr(motion_video.local_llm, "available", lambda: False)
    polished = motion_video.polish_script("t", data, original, {}, tmp_path)
    assert polished["opening_hook"] == final["opening_hook"]
    saved = json.loads((tmp_path / "review.json").read_text(encoding="utf-8"))
    assert saved["applied"] is True and saved["hook_after"] == final["opening_hook"]


def test_claude_answers_first_when_configured(monkeypatch):
    """Claude instead of DeepSeek; DeepSeek only when Claude cannot."""
    from app.config import config
    from app.services import script_review, storyboard_workflow

    monkeypatch.setitem(config.auto_video, "claude_first", True)
    monkeypatch.setattr(script_review, "claude_text", lambda prompt, **k: '{"a": 1}')
    monkeypatch.setattr(storyboard_workflow.llm, "_generate_response", lambda p: pytest.fail("Claude answered"))
    assert storyboard_workflow._request_json("分镜", task_id="t", stage="storyboard") == {"a": 1}
    monkeypatch.setattr(script_review, "claude_text", lambda prompt, **k: None)  # Claude CLI failed
    monkeypatch.setattr(storyboard_workflow.llm, "_generate_response", lambda p: '{"b": 2}')
    assert storyboard_workflow._request_json("分镜", task_id="t", stage="storyboard") == {"b": 2}
    refused = "Error: Error code: 402 - {'error': {'message': 'Insufficient Balance'}}"
    monkeypatch.setattr(storyboard_workflow.llm, "_generate_response", lambda p: refused)
    monkeypatch.setattr(script_review, "ask", lambda prompt, topic, **k: '{"c": 3}')  # GPT last, Claude not asked twice
    assert storyboard_workflow._request_json("分镜", task_id="t", stage="storyboard") == {"c": 3}


def test_gpt_stands_in_when_the_deepseek_account_has_no_credit(monkeypatch):
    from app.services import script_review, storyboard_workflow

    refused = "Error: Error code: 402 - {'error': {'message': 'Insufficient Balance', 'type': 'insufficient_balance_error'}}"
    monkeypatch.setattr(storyboard_workflow.llm, "_generate_response", lambda prompt: refused)
    monkeypatch.setattr(script_review, "claude_text", lambda prompt, **k: '[2, 0]')
    monkeypatch.setattr(script_review, "ask", lambda *a, **k: pytest.fail("GPT is kept for the script discussion"))
    assert storyboard_workflow._request_json("挑照片", task_id="t", stage="images") == [2, 0]
    monkeypatch.setattr(script_review, "claude_text", lambda prompt, **k: None)  # Claude CLI failed
    monkeypatch.setattr(script_review, "ask", lambda prompt, topic, **k: '[1]')
    assert storyboard_workflow._request_json("挑照片", task_id="t", stage="images") == [1]
    monkeypatch.setattr(storyboard_workflow.llm, "_generate_response", lambda prompt: "Error: timed out")
    monkeypatch.setattr(script_review, "ask", lambda *a, **k: pytest.fail("only account errors are handed on"))
    monkeypatch.setattr(script_review, "claude_text", lambda *a, **k: pytest.fail("only account errors are handed on"))
    with pytest.raises(storyboard_workflow.StoryboardGenerationError):
        storyboard_workflow._request_json("挑照片", task_id="t", stage="images")


def test_journal_cover_is_the_first_shot_of_the_video(tmp_path: Path):
    """Journal videos only: the cover is the video's first shot."""
    import subprocess

    from app.utils import utils

    (tmp_path / "journal.json").write_text("{}", encoding="utf-8")
    (tmp_path / "output").mkdir()
    subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=108x192:d=3",
                    "-pix_fmt", "yuv420p", str(tmp_path / "output" / "final_video.mp4")], check=True)
    cover = motion_video.make_cover(tmp_path, {"scenes": [], "title": "不该出现的标题"}, None)
    with Image.open(cover) as image:
        assert image.size == (108, 192) and image.getpixel((54, 96))[0] > 200  # the frame itself, no title band
    assert (tmp_path / "output" / "cover.jpg").is_file() and (tmp_path / "output" / "cover-clean.png").is_file()


def test_journal_videos_get_the_lighter_faster_voice(tmp_path: Path):
    assert motion_video._voice(tmp_path, {"voice_name": "zh-CN-YunjianNeural-Male"}) == ("zh-CN-YunjianNeural-Male", 1.0)
    (tmp_path / "journal.json").write_text("{}", encoding="utf-8")
    assert motion_video._voice(tmp_path, {}) == ("zh-CN-YunxiNeural-Male", 1.1)


def test_journal_name_is_not_double_bracketed(monkeypatch):
    monkeypatch.setattr(journal_video.workflow, "_request_json", lambda prompt, **kw: {
        "title_zh": "t", "journal_zh": "《电子生物医学》", "finding": "f", "known_facts": ["低量饮酒没有净保护作用", "a", "b"]})
    data, meta, _ = journal_video.brief(PAPER, "t", 60)
    assert meta["journal_zh"] == "电子生物医学"
    assert motion_video._paper_card({**meta, "page": "abstract"})["journal"] == "《电子生物医学》"


def test_stock_photo_is_cropped_to_the_frame(tmp_path: Path, monkeypatch):
    import io

    from app.services import stock_photos

    buffer = io.BytesIO()
    Image.new("RGB", (1600, 1000), "red").save(buffer, format="JPEG")

    class Response:
        content = buffer.getvalue()

        def raise_for_status(self):
            pass

    monkeypatch.setattr(stock_photos, "search", lambda q: [{"url": "u", "credit": "图：A / Flickr · CC BY 2.0", "page": "p",
                                                            "width": 1600, "height": 1000, "title": "wine"}])
    monkeypatch.setattr(stock_photos.requests, "get", lambda *a, **k: Response())
    meta = stock_photos.fetch("wine", tmp_path / "scene_003.png")
    assert Image.open(tmp_path / "scene_003.png").size == stock_photos.SIZE
    assert stock_photos.credit(tmp_path / "scene_003.png") == meta["credit"] == "图：A / Flickr · CC BY 2.0"
    assert stock_photos.fetch("wine", tmp_path / "x.png", avoid={"u"}) is None


def test_stock_photo_search_drops_small_images_and_non_photos(monkeypatch):
    from app.services import stock_photos

    found = [{"url": "a", "width": 500, "height": 900, "title": "small"},
             {"url": "b", "width": 1200, "height": 900, "title": "World map"},
             {"url": "c", "width": 1000, "height": 800, "title": "wine landscape"},
             {"url": "d", "width": 800, "height": 1200, "title": "wine bottle"},
             {"url": "e", "width": 900, "height": 1600, "title": "Woman in lingerie with coffee"},
             {"url": "f", "width": 900, "height": 1600, "title": "Girl drinking coffee"}]
    monkeypatch.setattr(stock_photos, "_openverse", lambda q: found)
    monkeypatch.setattr(stock_photos, "_commons", lambda q: pytest.fail("Commons has no adult filter: never searched"))
    assert [f["url"] for f in stock_photos.search("wine")] == ["d", "c"]


def test_photos_need_the_judges_approval_and_long_queries_are_shortened(tmp_path: Path, monkeypatch):
    from app.services import stock_photos

    searched = []
    found = [{"url": "ski", "width": 1000, "height": 1500, "title": "Sugar Bowl ski resort", "credit": "c", "page": "p"},
             {"url": "bowl", "width": 1000, "height": 1500, "title": "Sugar bowl on a table", "credit": "c", "page": "p"}]
    monkeypatch.setattr(stock_photos, "search", lambda q: searched.append(q) or (found if len(q.split()) == 2 else []))
    monkeypatch.setattr(stock_photos, "_fill", lambda image: Image.new("RGB", stock_photos.SIZE))

    class Response:
        content = b""

        def raise_for_status(self):
            pass

    monkeypatch.setattr(stock_photos.requests, "get", lambda *a, **k: Response())
    monkeypatch.setattr(stock_photos.Image, "open", lambda data: Image.new("RGB", (10, 10)))
    meta = stock_photos.fetch("sugar bowl milk pitcher", tmp_path / "p.png", judge=lambda q, c: [1])
    assert searched == ["sugar bowl milk pitcher", "sugar bowl milk", "sugar bowl"]
    assert meta["url"] == "bowl"
    assert stock_photos.fetch("sugar bowl", tmp_path / "q.png", judge=lambda q, c: []) is None


def test_a_failed_photo_search_pauses_searching(tmp_path: Path, monkeypatch):
    from app.services import stock_photos

    calls = []

    def down(query):
        calls.append(query)
        raise stock_photos.requests.ConnectTimeout("timed out")

    monkeypatch.setattr(stock_photos, "PAUSE_FILE", tmp_path / "paused")
    monkeypatch.setattr(stock_photos, "_openverse", down)
    assert stock_photos.search("dumbbells") == [] and stock_photos.search("yoga mat") == []
    assert calls == ["dumbbells"]  # the second search did not wait for another timeout


def test_photo_queries_about_people_are_not_searched(tmp_path: Path, monkeypatch):
    from app.services import stock_photos

    monkeypatch.setattr(stock_photos, "search", lambda q: pytest.fail("must not search"))
    for query in ("woman drinking coffee", "people in a cafe", "man running"):
        assert stock_photos.fetch(query, tmp_path / "p.png") is None


def test_topic_videos_never_show_a_paper():
    raw = _raw_scenes(["hook", "paper", "statement", "ending"])
    scenes = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：事实"])
    assert "paper" not in [s["type"] for s in scenes]


def test_paper_scene_drops_a_headline_with_figures_the_facts_lack():
    raw = _raw_scenes(["hook", "paper", "statement", "ending"])
    raw[1]["headline"] = "喝酒寿命少10年"
    scenes = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：每25人中有1人"], paper=True)
    assert scenes[1]["type"] == "paper" and scenes[1]["headline"] == ""


def test_empty_statements_show_the_first_clause():
    raw = _raw_scenes(["hook", "statement", "statement", "ending"])
    raw[1].update(headline="", text="", voice_text="它没观察到任何保护作用；低量也一样。")
    scenes = motion_video.sanitize_scenes(raw, "".join(s["voice_text"] for s in raw), ["F1：事实"])
    assert scenes[1]["text"] == "它没观察到任何保护作用"
    assert scenes[2]["text"] == "" and scenes[2]["headline"] == "标题"  # a headline is already shown


def test_captions_never_split_a_journal_name():
    chunks = motion_video._caption_chunks("这项2026年6月发表在《酒精与药物研究杂志》这本期刊上的研究")
    assert chunks == ["这项2026年6月发表在", "《酒精与药物研究杂志》", "这本期刊上的研究"]


def test_paper_card_text():
    card = motion_video._paper_card({"journal": "JAMA", "journal_zh": "美国医学会杂志", "date": "2026-06-09", "page": "pdf"})
    assert card == {"journal": "《美国医学会杂志》", "journal_en": "JAMA", "date": "2026年6月发表", "label": ""}
    # no "论文摘要页（据官方数据库排版）" caption under the page
    assert motion_video._paper_card({"journal": "X", "date": "", "page": "abstract"})["label"] == ""


def test_journal_word_queues_a_journal_order(monkeypatch):
    queued, sent = [], []
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(kw["title"]) or True)
    monkeypatch.setattr(auto_video, "enqueue", lambda order: queued.append(order))
    monkeypatch.setattr(auto_video, "queued", lambda: [])
    monkeypatch.setattr(auto_video, "_orders_today", lambda **kw: 0)
    auto_video.handle_message("期刊", "m1")
    auto_video.handle_message("期刊 https://doi.org/10.15288/jsad.25-00435", "m2")
    assert [(o.kind, o.url) for o in queued] == [("journal", ""), ("journal", "")]
    assert sent == ["收到，去找期刊文章", "收到，去找期刊文章"]


def test_fact_summary_for_journal_videos(tmp_path: Path):
    report = {"topic": "t", "source": "https://doi.org/x",
              "facts": [{"fact": "A 4%", "status": "paper"}, {"fact": "B 10年", "status": "figures_removed", "rewritten": ""}]}
    (tmp_path / "fact_check.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    assert fact_check.summary(tmp_path, "口播 4%", ["F1：A 4%"]) == "事实核对：所有数字都取自论文摘要和新闻稿原文，1 条原文里找不到的已去掉"
    assert "https://doi.org/x" in fact_check.sources_text(tmp_path)


def test_journal_videos_close_on_knowledge(tmp_path):
    """Journal videos end on "带你了解更多知识", topic videos keep "世界真相"."""
    from app.services import motion_prompts
    from app.services import storyboard_workflow as workflow

    (tmp_path / "journal.json").write_text("{}", encoding="utf-8")
    assert motion_video._ending(tmp_path) == "关注我，带你了解更多知识"
    assert motion_video._ending(None) == workflow.FIXED_VOICEOVER_ENDING
    ending = motion_video._ending(tmp_path)
    assert workflow._enforce_fixed_ending({"full_voiceover": "问？正文。"}, ending)["full_voiceover"] == "问？正文。关注我，带你了解更多知识。"
    # a rewrite that fell back to the usual sign-off gets it swapped, not doubled
    swapped = workflow._enforce_fixed_ending({"full_voiceover": "问？正文。关注我，带你了解更多世界真相。"}, ending)
    assert swapped["full_voiceover"] == "问？正文。关注我，带你了解更多知识。"
    script = _script("问？正文。关注我，带你了解更多知识。")
    assert "关注我，带你了解更多知识。”原样保留" in motion_prompts.build_polish_prompt(script)
    assert "世界真相" not in motion_prompts.build_polish_prompt(script)


def test_a_pdf_page_fills_the_frame_width():
    """The page should fill the frame: the page's white margins are trimmed."""
    from PIL import Image, ImageDraw

    from app.services import journal_video

    page = Image.new("RGB", (1000, 1414), "white")  # an A4 page with wide margins
    ImageDraw.Draw(page).rectangle((150, 120, 850, 1300), fill="black")
    filled = journal_video.fill_page(page)
    assert filled.size == journal_video.PAGE
    box = Image.eval(filled.convert("L"), lambda v: 255 - v).point(lambda v: 255 if v > 40 else 0).getbbox()
    assert box[1] >= journal_video.PAGE_TOP  # the journal badge sits above the page
    assert box[2] - box[0] > 0.9 * journal_video.PAGE[0]  # the text block now runs nearly edge to edge



def test_a_news_story_is_traced_to_the_study_it_reports(monkeypatch):
    """2026-10-28: a release cited Nature's news piece (one reporter, no abstract); the video then
    credited 《自然》 with a Nature Medicine study. The study the news piece cites is used instead."""
    from app.services import journal_video

    class Resp:
        def __init__(self, data):
            self.status_code, self._data = 200, data

        def json(self):
            return self._data

    news = {"type": "article", "publication_date": "2025-11-03", "authorships": [{"author": {"display_name": "Reporter"}}],
            "abstract_inverted_index": None, "referenced_works": ["https://openalex.org/W1"],
            "primary_location": {"source": {"display_name": "Nature"}}}
    study = {"doi": "https://doi.org/10.1038/s41591-025-03955-6", "publication_date": "2025-11-03", "title": "Study",
             "authorships": [{"author": {"display_name": f"A{i}"}, "institutions": []} for i in range(5)],
             "abstract_inverted_index": {"Walking": [0]}, "primary_location": {"source": {"display_name": "Nature Medicine"}}}
    monkeypatch.setattr(journal_video, "_release", lambda link: ("release text", "10.1038/d41586-025-03596-2"))
    monkeypatch.setattr(journal_video.requests, "get",
                        lambda url, **k: Resp(study if url.endswith("/W1") else news))
    paper = journal_video.article({"link": "https://www.sciencedaily.com/x.htm", "title": "t"})
    assert paper["doi"] == "10.1038/s41591-025-03955-6" and paper["journal"] == "Nature Medicine"
    news["referenced_works"] = []  # nothing to follow: the story is skipped, not credited to Nature
    with pytest.raises(RuntimeError):
        journal_video.article({"link": "https://www.sciencedaily.com/x.htm", "title": "t"})


def test_feelings_and_relationships_come_twice_a_cycle():
    """Topics should also cover 情感与人际关系."""
    from datetime import date, timedelta

    from app.services import journal_video

    days = [journal_video.theme_of(date(2026, 11, 1) + timedelta(days=i)) for i in range(8)]
    # half of the cycle since 2026-11-14 ("情感跟人际类可以多做一些比例")
    assert days.count("情感与人际关系") == 4 and set(days) >= {"健康", "心理", "饮食", "生活习惯"}
    prompt = journal_video._choose_prompt([], "情感与人际关系")
    assert "情绪价值" in prompt and "恋爱" in prompt


def test_the_morning_list_takes_a_number_and_falls_back_to_the_first(tmp_path: Path, monkeypatch):
    """A list of topics early in the day; a reply picks one, no reply means the first."""
    from datetime import date

    def work_dir(*parts: str) -> Path:
        path = tmp_path.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    sent = []
    monkeypatch.setattr(auto_video, "work_dir", work_dir)
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(kw.get("title")) or True)
    monkeypatch.setattr(journal_video, "_proposal_path", lambda day: tmp_path / f"{day}.json")
    monkeypatch.setattr(journal_video, "date", type("D", (date,), {"today": staticmethod(lambda: date(2026, 11, 1))}))
    items = [{"n": n, "link": f"https://www.sciencedaily.com/r{n}.htm", "title": "t", "question": f"问题{n}？", "why": "",
              "journal": "J", "date": "2026-10-01", "doi": "10.1/x"} for n in (1, 2, 3)]
    record = {"date": "2026-11-01", "theme": "情感与人际关系", "items": items, "status": "pending", "chosen": None}
    journal_video._save_proposal(record)
    assert journal_video.handle_reply("帮我做个视频") is False        # not a reply: the listener carries on
    assert journal_video.handle_reply("9") is True and sent[-1] == "没有这个编号"
    assert journal_video.handle_reply("选 2") is True and sent[-1] == "收到，做第 2 个"
    order = json.loads(next(work_dir("queue").glob("*.json")).read_text(encoding="utf-8"))
    assert order["topic"] == "期刊 https://www.sciencedaily.com/r2.htm" and order["order_id"] == "journal-2026-11-01"
    assert journal_video.proposal(date(2026, 11, 1))["chosen"] == 2
    assert journal_video.enqueue_daily(date(2026, 11, 1)) is None    # 09:00: the pick is already in the queue
    # another day, no reply: the first item at 09:00
    journal_video._save_proposal({**record, "date": "2026-11-02"})
    path = journal_video.enqueue_daily(date(2026, 11, 2))
    assert json.loads(path.read_text(encoding="utf-8"))["topic"] == "期刊 https://www.sciencedaily.com/r1.htm"
    assert journal_video.proposal(date(2026, 11, 2))["status"] == "auto" and "没收到选择，做第 1 个" in sent


def test_sex_topics_never_reach_the_list():
    """Sex topics do not pass review - such studies are dropped before the picker sees them."""
    assert journal_video.UNREVIEWABLE.search("How Do the Frequency of Sexual Intercourse and Housework Relate to Happiness")
    assert journal_video.UNREVIEWABLE.search("Sexting and well-being in young adults")
    assert not journal_video.UNREVIEWABLE.search("Jealousy decreases as rival number increases")
    assert not journal_video.UNREVIEWABLE.search("An Essex county study of diet")
    assert not journal_video.UNREVIEWABLE.search("Infidelity and jealousy: more affair partners, less jealousy")  # 出轨 is fine
    assert "视频号审核过不了" in journal_video._choose_prompt([], "")


def test_music_reply_sets_the_journal_track(tmp_path: Path, monkeypatch):
    """Background music candidates - a reply "音乐 3" picks track 3, "音乐 不要" turns music off."""
    from app.services import motion_video

    monkeypatch.setattr(journal_video.utils, "storage_dir", lambda sub="", create=False: str(tmp_path / sub))
    (tmp_path / "journal" / "bgm_candidates").mkdir(parents=True)
    (tmp_path / "journal" / "bgm_candidates" / "info.json").write_text(json.dumps(
        [{"n": 1, "mood": "悬疑探究", "title": "Investigations"}, {"n": 3, "mood": "沉静思考", "title": "Clear Waters"}]))
    sent = []
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(kw.get("title")) or True)
    assert journal_video.handle_music_reply("你好") is False
    assert journal_video.handle_music_reply("音乐 3") and sent[-1] == "背景音乐：第 3 首"
    path, credit, credit_en = motion_video._journal_bgm({"journal_bgm": "none"})
    assert path.endswith("Clear_Waters.mp3") and "Clear Waters" in credit and "CC BY 4.0" in credit_en
    assert journal_video.handle_music_reply("音乐 9") and sent[-1] == "没有这首"
    assert journal_video.handle_music_reply("音乐 不要") and motion_video._journal_bgm({})[0] == "none"


def test_picked_track_volume_matches_the_reference_loudness(tmp_path: Path):
    """A louder track gets a lower volume, so it sits as far under the voice as Investigations did."""
    quiet, loud = tmp_path / "quiet.mp3", tmp_path / "loud.mp3"
    for path, gain in ((quiet, "0.05"), (loud, "0.2")):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=5",
                        "-af", f"volume={gain}", str(path)], check=True)
    q, l = journal_video.matched_volume(quiet, 0.23), journal_video.matched_volume(loud, 0.23)
    assert q and l and q > l and abs(20 * math.log10(q / l) - 12.0) < 0.5  # 4x louder -> 12 dB lower
    assert journal_video.matched_volume(tmp_path / "missing.mp3", 0.23) is None


def test_book_title_marks_are_not_voiced(tmp_path: Path, monkeypatch):
    """No pause at book-title marks - the voice reads 《情绪》 as plain 情绪."""
    from app.services import motion_video

    spoken = []
    monkeypatch.setattr(motion_video.voice, "tts", lambda text, *a, **kw: spoken.append(text) or object())
    monkeypatch.setattr(motion_video.voice, "get_audio_duration", lambda path: 3.0)
    (tmp_path / "audio").mkdir()
    motion_video._spoken_seconds(tmp_path, "心理学期刊《情绪》发表了一项研究", {})
    assert spoken == ["心理学期刊情绪发表了一项研究"]


def test_abstract_comes_whole_from_pubmed(monkeypatch):
    """OpenAlex's copy of 10.1037/emo0001757 began mid-sentence ("= .06, [-.06, .17])"); PubMed's is whole."""
    xml = (b"<PubmedArticleSet><PubmedArticle><Abstract>"
           b"<AbstractText Label='BACKGROUND'>We located 54 reports (<i>k</i> = 99).</AbstractText>"
           b"<AbstractText Label='RESULTS'>Revenge felt good (<i>r</i> = .19).</AbstractText>"
           b"</Abstract></PubmedArticle></PubmedArticleSet>")

    class Response:
        status_code, content = 200, xml

    asked = []
    monkeypatch.setattr(journal_video.requests, "get", lambda url, params=None, **kw: asked.append(params) or Response())
    text = journal_video._pubmed_abstract("https://pubmed.ncbi.nlm.nih.gov/42956249")
    assert text == "Background: We located 54 reports (k = 99). Results: Revenge felt good (r = .19)."
    assert asked[0]["id"] == "42956249"
    assert journal_video._pubmed_abstract("") == ""


def test_thousands_separators_in_facts_match_the_number_on_screen():
    """The jealousy video's "一共有1318人参加" lost its number: the fact said "1,318 名参与者"."""
    assert motion_video._numbers("研究共有 1,318 名参与者，于 2023 年进行。") == {"1318", "2023"}
    assert motion_video._numbers("13.73 毫米汞柱，5,000 到 7,500 步") == {"13.73", "5000", "7500"}
    assert motion_video._numbers("1,2,3") == {"1", "2", "3"}


def test_a_number_sent_twice_makes_one_video_and_picks_have_no_cap(tmp_path: Path, monkeypatch):
    from datetime import date

    def work_dir(*parts: str) -> Path:
        path = tmp_path.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    sent, limits = [], {"max_queue": 5, "max_orders_per_day": 3}
    monkeypatch.setattr(auto_video, "work_dir", work_dir)
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(kw.get("title")) or True)
    monkeypatch.setattr(auto_video, "_orders_today", lambda **kw: len(list(work_dir("queue").glob("*.json"))))
    monkeypatch.setattr(journal_video, "settings", lambda: limits)
    monkeypatch.setattr(journal_video, "_proposal_path", lambda day: tmp_path / f"{day}.json")
    monkeypatch.setattr(journal_video, "date", type("D", (date,), {"today": staticmethod(lambda: date(2026, 11, 1))}))
    items = [{"n": n, "link": f"https://www.sciencedaily.com/r{n}.htm", "title": "t", "question": f"问题{n}？", "why": "",
              "journal": "J", "date": "2026-10-01", "doi": "10.1/x"} for n in (1, 2, 3, 4)]
    journal_video._save_proposal({"date": "2026-11-01", "theme": "", "items": items, "status": "pending", "chosen": None})
    queue = lambda: sorted(work_dir("queue").glob("*.json"))  # noqa: E731
    assert journal_video.handle_reply("2") and sent[-1] == "收到，做第 2 个"
    assert journal_video.handle_reply("2") and sent[-1] == "第 2 个已经在做了" and len(queue()) == 1
    assert journal_video.handle_reply("3") and sent[-1] == "收到，做第 3 个"      # an extra one
    assert journal_video.handle_reply("3") and sent[-1] == "第 3 个已经在做了" and len(queue()) == 2
    extra = next(p for p in queue() if "extra-3" in p.name)
    extra.rename(work_dir("failed") / extra.name)                                # it failed: the number may be sent again
    assert journal_video.handle_reply("3") and sent[-1] == "收到，做第 3 个" and len(queue()) == 2
    done = work_dir("done") / queue()[0].name
    queue()[0].rename(done)                                                      # made: still not made twice
    assert journal_video.handle_reply("2") and sent[-1] == "第 2 个已经在做了"
    limits.update(max_queue=1, max_orders_per_day=1)
    assert journal_video.handle_reply("4") and sent[-1] == "收到，做第 4 个" and len(queue()) == 2  # the operator's pick is never capped
    # 09:00 with nothing picked is not held back by the limits: the day's video is always made
    journal_video._save_proposal({"date": "2026-11-02", "theme": "", "items": items, "status": "pending", "chosen": None})
    assert journal_video.enqueue_daily(date(2026, 11, 2)) is not None


def test_the_morning_list_says_so_when_it_cannot_be_made(tmp_path: Path, monkeypatch):
    sent = []
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(message) or True)
    monkeypatch.setattr(journal_video, "proposal", lambda day=None: None)
    monkeypatch.setattr(journal_video, "propose", lambda: (_ for _ in ()).throw(RuntimeError("LLM returned invalid JSON")))
    monkeypatch.setattr("sys.argv", ["journal_video", "--propose"])
    with pytest.raises(RuntimeError):
        journal_video.main()
    assert len(sent) == 1 and "09:00" in sent[0] and "invalid JSON" in sent[0]


def test_a_link_from_an_order_is_only_fetched_from_a_public_host(monkeypatch):
    from app.services import url_guard

    fetched = []
    addresses = {"www.sciencedaily.com": "23.1.2.3", "evil.example": "23.9.9.9", "nas.lan": "192.168.1.2",
                 "box.tail1234.ts.net": "100.64.0.2", "mixed.example": "23.1.2.3,10.0.0.5", "six.example": "fd7a:115c:a1e0::1", "localhost.": "127.0.0.1"}

    def getaddrinfo(host, port, **kw):
        if host not in addresses:
            return [(2, 1, 6, "", (host, port))]  # an IP literal resolves to itself
        return [(2, 1, 6, "", (address, port)) for address in addresses[host].split(",")]

    class Response:
        def __init__(self, location=""):
            self.headers, self.is_redirect, self.text = ({"Location": location} if location else {}), bool(location), "page"

    def get(url, **kw):
        fetched.append(url)
        assert kw["allow_redirects"] is False
        return Response("http://127.0.0.1:8174/props" if "evil.example" in url else "")

    monkeypatch.setattr(url_guard.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(url_guard.requests, "get", get)
    assert url_guard.get("https://www.sciencedaily.com/r1.htm").text == "page"
    for link in ("http://127.0.0.1:8174/", "http://localhost.:80/", "http://[::1]/", "http://169.254.169.254/latest",
                 "http://nas.lan/", "https://box.tail1234.ts.net/x", "http://100.64.0.1/", "http://mixed.example/",
                 "http://six.example/", "http://[::ffff:10.0.0.1]/", "http://0.0.0.0/", "ftp://www.sciencedaily.com/x", "期刊"):
        with pytest.raises(url_guard.BlockedUrl):
            url_guard.check(link)
    with pytest.raises(url_guard.BlockedUrl):  # a public page that redirects inwards
        url_guard.get("https://evil.example/go")
    assert fetched == ["https://www.sciencedaily.com/r1.htm", "https://evil.example/go"]
    with pytest.raises(url_guard.BlockedUrl):  # "期刊 <link>": the press release is read through the same check
        journal_video._release("http://nas.lan/release.htm")


def test_captions_split_by_the_llm_are_used_only_when_they_are_the_scene_s_own_words(monkeypatch):
    """Captions split by the LLM. A split that changes a character or is too long falls back to the rule."""
    scenes = [{"scene_id": 1, "voice_text": "这项研究2026年11月发表在《人际关系》这本期刊上。"},
              {"scene_id": 2, "voice_text": "不过这项研究只是把五种哭分清楚、量出来。"}]
    answer = {"1": ["这项研究2026年11月", "发表在《人际关系》这本期刊上。"], "2": ["不过这个研究只是", "把五种哭分清楚、量出来。"]}
    monkeypatch.setattr(motion_video.workflow, "_request_json", lambda prompt, **kw: answer)
    got = motion_video._llm_captions(scenes, "t")
    assert got == {1: ["这项研究2026年11月", "发表在《人际关系》这本期刊上"]}      # scene 2 changed 项 to 个
    assert motion_video._caption_chunks(scenes[1]["voice_text"])[-1].endswith("量出来")  # the rule keeps the tail on
    monkeypatch.setattr(motion_video.workflow, "_request_json", lambda prompt, **kw: (_ for _ in ()).throw(RuntimeError("down")))
    assert motion_video._llm_captions(scenes, "t") == {}
