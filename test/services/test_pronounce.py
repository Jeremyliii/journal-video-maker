"""2026-10-28: 降血压 was voiced as xiáng (降服). Polyphones get a one-reading stand-in for the voice."""
from app.services import pronounce


def test_polyphones_get_the_reading_the_sentence_needs():
    assert pronounce.for_voice("靠墙静蹲能降血压吗？") == "靠墙静蹲能匠血压吗？"   # jiàng
    assert pronounce.for_voice("最后投降了。") == "最后投详了。"                   # xiáng
    assert pronounce.for_voice("量血压时，剂量要对。") == "粮血压时，剂亮要对。"   # liáng / liàng
    assert pronounce.for_voice("重复测体重") == "虫复测体众"                       # chóng / zhòng


def test_voice_text_keeps_the_length_so_captions_stay_aligned():
    text = "到第8周，每周3次的人高压平均降了13.73毫米汞柱，GPT也同意。"
    voiced = pronounce.for_voice(text)
    assert len(voiced) == len(text) and voiced != text
    assert [r["char"] for r in pronounce.report(text)] == ["降"]


def test_listen_check_reports_only_another_reading_of_the_same_character(monkeypatch):
    import subprocess

    class Done:
        stdout = "靠墙竟都能想血压吗"  # whisper: 蹲 misheard as 都 (not a reading of 蹲), 降 heard as xiang

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    found = pronounce.listen_check("/tmp/none.mp3", "靠墙静蹲能降血压吗？", {})
    assert found == [{"char": "降", "meant": "jiang", "heard": "xiang", "heard_as": "想"}]


def test_listen_first_then_swap_only_what_was_misread(monkeypatch, tmp_path):
    """2026-10-28: voice it, listen, and only fix what came out wrong; remember it for next time."""
    monkeypatch.setattr(pronounce, "LEARNED", tmp_path / "learned.json")  # nothing learned yet: just 降
    voiced, heard = [], [[{"char": "量", "meant": "liang", "heard": "liang", "heard_as": "亮"}], []]
    made, swapped, left = pronounce.speak_checked(
        "量血压时，血压降了，体重也轻了。", lambda text: voiced.append(text) or len(voiced), lambda: heard.pop(0))
    assert voiced == ["量血压时，血压匠了，体重也轻了。",      # first pass: only the known 降 swapped, 重 left alone
                      "粮血压时，血压匠了，体重也轻了。"]      # 量 came out wrong: swapped, voiced again
    assert made == 2 and swapped == {"降", "量"} and left == []
    assert pronounce.learned() == {"降", "量"}                  # swapped from the start next time


def test_a_failed_listen_keeps_the_first_voice_over(monkeypatch, tmp_path):
    monkeypatch.setattr(pronounce, "LEARNED", tmp_path / "learned.json")

    def deaf():
        raise FileNotFoundError("whisper-cli")

    made, swapped, left = pronounce.speak_checked("能降血压吗", lambda text: text, deaf)
    assert made == "能匠血压吗" and left is None


def test_word_split_fix_is_a_zero_width_break_where_the_words_part():
    """2026-11-01: 有过分了又合 was voiced as 过分 (guòfèn); 有过\u200b分了又合 is voiced 有|过|分."""
    good = {"phrase": "有过分了又合", "voice": "有过|分了又合"}
    assert pronounce.fixed_phrase(good) == "有过\u200b分了又合"
    assert pronounce.fixed_phrase({**good, "voice": "有过|分了|又合"}) == "有过\u200b分了\u200b又合"
    for bad in ("有过分了又合", "有过|芬了又合", "|有过分了又合", "有|过|分|了又合", "有过|分了又合经历"):
        assert pronounce.fixed_phrase({**good, "voice": bad}) is None, bad
    assert pronounce.split_fixes([good, {"phrase": "的人区分开", "voice": "的人|区分开"}]) == {
        "有过分了又合": "有过\u200b分了又合", "的人区分开": "的人\u200b区分开"}
    # the break adds nothing to what the captions count
    from app.services import motion_video
    assert motion_video._spoken("有过\u200b分了又合") in ("有过分了又合", "有过\u200b分了又合")


def test_word_split_review_keeps_only_phrases_from_the_script(monkeypatch):
    from app.services import storyboard_workflow as workflow

    monkeypatch.setattr(workflow, "_request_json", lambda prompt, **kw: {"problems": [
        {"phrase": "有过分了又合", "voice": "有过|分了又合"}, {"phrase": "不在稿子里", "voice": "不在|稿子里"}]})
    found = pronounce.split_review("找了261个有过分了又合经历的人", ["有", "过分", "了"], "t")
    assert [p["phrase"] for p in found] == ["有过分了又合"]


def test_split_checked_voices_again_with_the_fixes(monkeypatch):
    script = "找了261个有过分了又合经历的人"
    reviews = iter([[{"phrase": "有过分了又合", "wrong": "有|过分", "voice": "有过|分了又合"}], []])
    reviewed = []
    monkeypatch.setattr(pronounce, "split_review", lambda text, split, task_id: reviewed.append(text) or next(reviews))
    voiced = []
    first = ("first", set(), [])
    result, report = pronounce.split_checked(script, first, lambda text: voiced.append(text) or ("second", set(), []), "t")
    assert voiced == ["找了261个有过\u200b分了又合经历的人"] and result[0] == "second"
    assert report["fixes"] == {"有过分了又合": "有过\u200b分了又合"} and report["left"] == []
    assert reviewed == [script, script]  # the second review compares against the script as written


def test_split_checked_keeps_the_first_voice_when_nothing_is_wrong(monkeypatch):
    monkeypatch.setattr(pronounce, "split_review", lambda text, split, task_id: [])
    monkeypatch.setattr(pronounce, "rule_problems", lambda text, made: [])
    first = ("first", set(), [])
    assert pronounce.split_checked("一句话", first, lambda text: 1 / 0, "t") == (first, {"rules": "done", "found": [], "fixes": {}, "left": []})


def test_split_checked_says_when_the_rules_could_not_run(monkeypatch):
    monkeypatch.setattr(pronounce, "split_review", lambda text, split, task_id: [])
    first = ("first", set(), [])  # no word timings: the rules cannot line the voice up with the script
    report = pronounce.split_checked("一句话", first, lambda text: 1 / 0, "t")[1]
    assert report["rules"].startswith("skipped") and report["left"] == []


def test_hard_splits_verb_cut_from_dui():
    # 2026-11-20: "能猜 | 对它是什么心情" went out; a verb split from its complement 对 is wrong by rule
    found = pronounce.hard_splits("我们光听狗狗的叫声，能猜对它是什么心情吗？", "我们 光 听 狗狗 的 叫声 能 猜 对 它 是 什么 心情 吗".split())
    assert [f["wrong"] for f in found] == ["猜|对"] and "能猜对它" in found[0]["phrase"]
    assert pronounce.hard_splits("能猜出它是什么心情吗", "能 猜出 它 是 什么 心情 吗".split()) == []
    assert pronounce.hard_splits("你答对了吗？对他来说很难，说对不对？", "你 答对 了 吗 对 他 来说 很 难 说 对不对".split()) == []


def _levels(script: str, joined: set[int]) -> list[int]:
    """1 after every kept character except those in ``joined`` (0: the next character belongs to the same word)."""
    kept = [c for c in script if pronounce.KEPT.match(c)]
    return [0 if k in joined else 1 for k in range(len(kept))]


def test_prosody_pause_inside_a_word(monkeypatch):
    script = "能猜对它吗"
    monkeypatch.setattr(pronounce, "prosody_levels", lambda text: _levels(text, {0, 1, 2}))  # 能猜对它 together
    timed = [("能", 0.0, 0.2), ("猜", 0.2, 0.4), ("对", 0.6, 0.8), ("它", 0.8, 1.0), ("吗", 1.0, 1.2)]  # 0.2 s after 猜
    found = pronounce.prosody_problems(script, timed)
    assert [f["wrong"][:3] for f in found] == ["猜|对"] and found[0]["voice"] == ""


def test_prosody_voice_word_cuts_a_dictionary_word(monkeypatch):
    script = "很多人认为听叫声就够了"
    monkeypatch.setattr(pronounce, "prosody_levels", lambda text: _levels(text, {6}))  # 叫声 kept whole
    timed = [(w, i * 0.2, i * 0.2 + 0.2) for i, w in enumerate(["很多", "人", "认为", "听叫", "声", "就", "够", "了"])]
    found = pronounce.prosody_problems(script, timed)
    assert len(found) == 1 and found[0]["voice"].replace("|", "") == found[0]["phrase"] and "听|叫声" in found[0]["voice"]
    assert pronounce.split_fixes(found)  # mended with a break first


def test_prosody_clean_line(monkeypatch):
    script = "能猜出它吗"
    monkeypatch.setattr(pronounce, "prosody_levels", lambda text: _levels(text, {0, 1, 2}))
    timed = [("能", 0.0, 0.2), ("猜出", 0.2, 0.5), ("它", 0.5, 0.7), ("吗", 0.7, 0.9)]
    assert pronounce.prosody_problems(script, timed) == []
