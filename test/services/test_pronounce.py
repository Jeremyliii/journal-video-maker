"""降血压 was voiced as xiáng (降服). Polyphones get a one-reading stand-in for the voice."""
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
    """Voice it, listen, and only fix what came out wrong; remember it for next time."""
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
    """有过分了又合 was voiced as 过分 (guòfèn); 有过\u200b分了又合 is voiced 有|过|分."""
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
    first = ("first", set(), [])
    assert pronounce.split_checked("一句话", first, lambda text: 1 / 0, "t") == (first, {"found": [], "fixes": {}, "left": []})
