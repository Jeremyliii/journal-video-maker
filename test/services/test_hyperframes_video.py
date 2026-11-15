"""HyperFrames renderer."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.services import hyperframes_video as hv


def test_text_sizes_keep_each_line_inside_the_frame():
    # Chinese breaks after its comma, so the longer half decides (the "？" had dropped to a third line)
    size = hv.fit_lines("吃没炒熟的见手青，为什么会看见一群小人？", 104)
    assert size * hv.units("为什么会看见一群小人？") <= 870
    assert "<br />" in hv.pieces("吃没炒熟的见手青，为什么会看见一群小人？")
    # English is split into words, never inside one, and may take a third line
    assert hv.latin("Does eating lots of sweetener make your memory decline faster?")
    assert not hv.latin("2026年10月，期刊《情绪》")
    assert hv.pieces("Hello big world") == "<span>Hello</span> <span>big</span> <span>world</span>"
    assert hv.fit_lines("Does eating lots of sweetener make your memory decline faster?", 104) >= 70


def test_highlight_wraps_the_phrase_with_a_marker():
    out = hv.pieces("报复完未必会后悔", "未必会后悔")
    assert out.startswith("<span>报</span><span>复</span><span>完</span><span class=\"hl\">")
    assert '<i class="mark"></i>' in out


def _words(lines: list[str]) -> list[dict]:
    words = []
    for n, line in enumerate(lines):
        x = 60
        for w in line.split():
            words.append({"text": w, "line": ("1", "1", str(n)), "box": (x, 100 + 50 * n, x + 20 * len(w), 130 + 50 * n)})
            x += 20 * len(w) + 12
    return words


def test_quote_is_found_line_by_line_on_the_page():
    words = _words(["Overall, revenge was significantly", "associated with pleasant feelings (r = .19),",
                    "but not with unpleasant ones."])
    rects = hv.locate("revenge was significantly associated with pleasant feelings", words)
    assert len(rects) == 2 and rects[0][0] > 60 and rects[1][0] == 60
    assert hv.locate("a sentence that is not on this page at all", words) is None


def test_push_in_never_shows_past_the_page_and_the_gloss_avoids_the_lines():
    low = hv.paper_geometry({"rects": [[65, 1582, 1008, 1713]], "size": [1080, 1920], "zh": "报复时最痛快"})
    assert low["x"] <= 0 and low["y"] >= hv.CARD_H - 1920 * hv.CARD_W / 1080 * low["z"]
    lines_top = hv.CARD_TOP + low["y"] + low["z"] * low["rects"][0][1]
    assert low["gloss_top"] + hv.PAPER_TOP + 200 <= lines_top  # above the lines when they sit low
    high = hv.paper_geometry({"rects": [[65, 932, 1015, 1063]], "size": [1080, 1920], "zh": "x"})
    lines_bottom = hv.CARD_TOP + high["y"] + high["z"] * high["rects"][0][3]
    assert high["gloss_top"] + hv.PAPER_TOP >= lines_bottom  # below them otherwise
    assert hv.paper_geometry({"rects": [[65, 932, 1015, 1063]], "size": [1080, 1920], "zh": "x"}, gloss=False)["zh"] == ""
    assert hv.paper_geometry(None) is None


def _props(tmp_path: Path) -> dict:
    public = tmp_path / "public"
    public.mkdir(parents=True)
    for name in ("voice.mp3", "bgm.mp3", "sfx_pop.mp3", "scene_002.png", "paper.png"):
        (public / name).write_bytes(b"x")
    kinds = [
        ("paper", "开场问题是什么？", "", {"mode": "hook", "journal": "《情绪》", "date": "2026年10月发表"}),
        ("paper", "元分析", "", {"mode": "source", "journal": "《情绪》", "date": "2026年10月发表"}),
        ("hook", "报复真的痛快吗？", "", {}), ("illustration", "当下最痛快", "", {}),
        ("number", "关系不稳定", "", {"count_to": 14612, "suffix": "人", "label": "参与者", "tone": "down"}),
        ("percent", "九成", "", {"value": 90, "display": "约90%", "label": "像精灵"}),
        ("bars", "对比", "", {"items": [{"label": "甲", "value": 3, "display": "3万"}, {"label": "乙", "value": 1}]}),
        ("compare", "都愉快", "", {"left": {"label": "真去", "value": "愉快", "icon": "😠"}, "right": {"label": "想象", "value": "愉快"}}),
        ("list", "做法", "", {"items": ["先停", "再想"], "marker": "✓"}), ("statement", "", "先停一停", {"highlight": "停一停"}),
        ("icon", "痛快会退", "事后更弱", {}), ("map", "地点", "", {"place": "昆明", "value": "1万+"}),
        ("ending", "", "", {"tagline": "带你了解更多知识"}),
    ]
    scenes = [{"id": i, "type": k, "from": (i - 1) * 60, "frames": 60, "headline": h, "text": t,
               "image": "scene_002.png" if k in ("hook", "illustration", "ending") else ("paper.png" if k == "paper" else None),
               "icon": "📉" if k == "icon" else "", "source": "来源：测试" if k == "number" else "", "data": d, "credit": ""}
              for i, (k, h, t, d) in enumerate(kinds, 1)]
    return {"fps": 30, "durationInFrames": 60 * len(kinds) + 15, "scenes": scenes, "voice": "voice.mp3", "bgm": "bgm.mp3",
            "bgmVolume": 0.25, "sfx": [{"from": 60, "file": "sfx_pop.mp3", "volume": 0.25}],
            "captions": [{"start": 0.1, "end": 1.9, "text": "你报复别人的时候"}, {"start": 2.0, "end": 3.5, "text": "期刊《情绪》发表了"}]}


def test_project_has_every_scene_type_fonts_and_the_mix(tmp_path: Path):
    props = _props(tmp_path)
    focus = {"rects": [[65, 932, 1015, 1063]], "size": [1080, 1920], "zh": "报复和愉快感受显著相关"}
    page = (hv.build(tmp_path, props, focus) / "index.html").read_text("utf-8")
    for s in props["scenes"]:
        assert f'id="s{s["id"]}" class="clip scene t-{s["type"]}"' in page
    script = page.split("<script>")[-1]
    assert "${" not in script and "`" not in script  # the HyperFrames bundler cannot parse template literals
    assert '@font-face { font-family: "HF Sans"; font-weight: 900' in page
    assert (tmp_path / "hyperframes" / "assets" / "fonts" / "sans-900.woff2").stat().st_size > 1000
    assert 'class="hlbar"' in page and "报复和愉快感受显著相关" in page
    bgm = re.search(r'id="bgm"[^>]*data-volume="([0-9.]+)"', page)
    assert bgm and float(bgm.group(1)) == pytest.approx(0.25 * hv.MONO_GAIN, abs=0.002)
    assert 'id="fx0"' in page and 'data-track-index="5"' in page
    assert page.count('class="clip cap"') == 2


def test_english_paper_shot_keeps_the_highlight_without_a_chinese_gloss(tmp_path: Path):
    props = _props(tmp_path)
    focus = {"rects": [[65, 932, 1015, 1063]], "size": [1080, 1920], "zh": "报复和愉快感受显著相关"}
    page = (hv.build(tmp_path, props, focus, lang="en") / "index.html").read_text("utf-8")
    assert 'class="hlbar"' in page and "报复和愉快感受显著相关" not in page


def test_music_ducks_under_the_words():
    lane = hv.duck_lane([{"start": 1.0, "end": 3.0}], 5.0)
    assert lane[0] == {"t": 0.0, "v": 1.4} and min(p["v"] for p in lane) == 0.6 and len(lane) <= 512


def test_a_failed_hyperframes_render_falls_back_to_remotion(tmp_path: Path, monkeypatch):
    from app.services import motion_video as mv
    from app.services import storyboard_workflow as workflow

    root = tmp_path / "task"
    for name in ("images", "public", "output", "audio"):
        (root / name).mkdir(parents=True)
    (root / "public" / "voice.mp3").write_bytes(b"x")
    plan = {"scenes": [{"scene_id": 1, "type": "statement", "headline": "", "text": "先停一停", "icon": "", "source": "",
                        "data": {}}, {"scene_id": 2, "type": "ending", "headline": "", "text": "", "icon": "", "source": "",
                                      "data": {}}], "full_voiceover": "先停一停。关注我，带你了解更多知识。"}
    timing = {"scenes": [{"scene_id": 1, "start": 0, "seconds": 2}, {"scene_id": 2, "start": 2, "seconds": 2}],
              "captions": [{"start": 0.1, "end": 1.5, "text": "先停一停"}], "seconds": 4}
    monkeypatch.setattr(workflow, "_pick_bgm", lambda *a, **k: None)
    monkeypatch.setattr(hv, "render", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("chrome crashed")))

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def remotion(command, **kwargs):
        Path(command[5]).write_bytes(b"0" * 200_000)
        return Done()

    monkeypatch.setattr(mv.subprocess, "run", remotion)
    out = mv.render(root, plan, timing, "task", {"motion_engine": "hyperframes", "sfx": False})
    assert out.is_file() and (root / "renderer.txt").read_text("utf-8").startswith("remotion (HyperFrames failed: chrome crashed")
    assert json.loads((root / "props.json").read_text("utf-8"))["scenes"][0]["type"] == "statement"


def test_gloss_and_quote_keep_sex_wording_off_the_screen():
    """视频号 review: the jealousy video's gloss said 性接触."""
    assert hv.UNREVIEWABLE.search("尽管性接触总次数不变，对象人数越多，吃醋似乎反而越少")
    assert hv.UNREVIEWABLE.search("the total number of sexual encounters remaining constant")
    assert not hv.UNREVIEWABLE.search("伴侣出轨对象越多，吃醋反而越少 jealousy decreased as affair partners increased")


def test_badge_keeps_the_date_whole_and_shrinks_long_journal_names():
    zh = hv._badge({"journal": "《恶病质、肌少症与肌肉杂志》", "date": "2025年11月发表"})
    size = int(re.search(r"font-size:(\d+)px", zh).group(1))
    assert size * hv.units("《恶病质、肌少症与肌肉杂志》") <= 920 - 78 - hv.units("2025年11月发表") * 30
    en = hv._badge({"journal": "Journal of Cachexia Sarcopenia and Muscle", "date": "Published Nov 2025"})
    assert int(re.search(r"font-size:(\d+)px", en).group(1)) >= 28
    assert hv._badge({}) == ""


def test_no_space_before_punctuation_after_an_english_highlight():
    out = hv.pieces("A link, not a cause", "link")
    assert '<i class="mark"></i></span><span>,</span>' in out and out.startswith("<span>A</span> <span class=\"hl\">")
