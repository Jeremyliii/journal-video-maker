from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.parse
from pathlib import Path

import pytest

from app.services import auto_video, bilibili, motion_video, video_digest


@pytest.fixture
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        video_digest.utils, "storage_dir", lambda sub="", create=False: str(tmp_path / "storage" / sub)
    )
    (tmp_path / "storage" / "digest").mkdir(parents=True)
    monkeypatch.setitem(video_digest.config.auto_video, "share_dir", str(tmp_path / "share"))
    return tmp_path


@pytest.mark.parametrize(
    ("message", "url"),
    [
        ("【土豆革命：为什么改变世界的-哔哩哔哩】 https://b23.tv/AbCdEf1", "https://b23.tv/AbCdEf1"),
        ("7.43 复制打开抖音，看看【某某的作品】荷兰的自行车# 欧洲 https://v.douyin.com/iABCdEf/ X@m.Dh 11/03",
         "https://v.douyin.com/iABCdEf/"),
        ("https://vm.tiktok.com/ZMabc123/", "https://vm.tiktok.com/ZMabc123/"),
        ("看看这个https://youtu.be/EeYfnTZt320?si=abc，重点看施工", "https://youtu.be/EeYfnTZt320?si=abc"),
        ("（链接：https://www.bilibili.com/video/BV1xvH36eE1P/?p=2）", "https://www.bilibili.com/video/BV1xvH36eE1P/?p=2"),
    ],
)
def test_links_are_found_in_share_texts(message, url):
    assert video_digest.URL.search(message).group(0) == url


def test_srt_parsing_drops_tags_and_rolling_repeats(tmp_path: Path):
    srt = tmp_path / "a.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n<i>Hallo</i>\n\n"
        "2\n00:00:02,000 --> 00:00:03,000\nHallo\n\n"
        "3\n01:02:03.500 --> 01:02:05.000\nzwei\nZeilen\n",
        encoding="utf-8",
    )
    assert video_digest._srt(srt) == [(1, "Hallo"), (3723, "zwei Zeilen")]


def test_timed_text_groups_by_half_minute():
    assert video_digest.timed_text([(0, "你好"), (10, "世界"), (35, "第二段")]) == "[00:00] 你好世界\n[00:35] 第二段"
    assert video_digest.timed_text([(0, "Hello"), (10, "world"), (31, "next")]) == "[00:00] Hello world\n[00:31] next"
    assert video_digest._clock(3725) == "1:02:05"


def test_uploaded_subtitles_skip_danmaku_and_prefer_the_spoken_language(tmp_path, monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        lang = argv[argv.index("--sub-langs") + 1]
        (tmp_path / f"subs.{lang}.srt").write_text(
            "".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i},500\nline {i}\n\n" for i in range(1, 7)), encoding="utf-8"
        )

    monkeypatch.setattr(video_digest, "_run", fake_run)
    info = {"language": "de", "webpage_url": "u", "subtitles": {"danmaku": [{}], "en": [{}], "de": [{}]}}
    segments = video_digest.uploaded_subtitles(info, tmp_path, {})
    assert calls[0][calls[0].index("--sub-langs") + 1] == "de"
    assert len(segments) == 6
    assert video_digest.uploaded_subtitles({"subtitles": {"danmaku": [{}]}, "webpage_url": "u"}, tmp_path, {}) is None


def test_long_transcripts_are_noted_in_parts_first(monkeypatch):
    prompts = []

    def fake_json(prompt, **kwargs):
        prompts.append(prompt)
        if "第 " in prompt and "部分" in prompt:
            return {"points": [{"time": "00:00", "point": "p"}], "figures": []}
        return {"summary": "总结", "key_points": []}

    monkeypatch.setattr(video_digest.workflow, "_request_json", fake_json)
    line = "[00:00] " + "字" * 999
    text = "\n".join([line] * 70)  # ~70k characters: more than one call can take
    digest = video_digest.make_digest({"title": "t"}, text, "", "task")
    assert digest["summary"] == "总结"
    assert sum("部分" in p for p in prompts) == 2 and "分段整理的笔记" in prompts[-1]


def test_digest_text_has_every_section():
    info = {"title": "原标题", "uploader": "作者", "duration": 75, "webpage_url": "https://x"}
    digest = {"title": "中文标题", "summary": "总结", "key_points": [{"time": "00:10", "point": "要点"}],
              "figures": [{"time": "00:20", "claim": "52.4%"}], "article": "文章",
              "video_ideas": [{"topic": "选题", "why": "理由"}]}
    text = video_digest.digest_text(info, digest, "Whisper 语音识别")
    for part in ("中文标题", "时长：01:15", "[00:10] 要点", "未核实", "[00:20] 52.4%", "【文章】", "· 选题：理由"):
        assert part in text


def test_digest_prune_keeps_the_newest(storage: Path, monkeypatch):
    base = storage / "storage" / "digest"
    for i in range(5):
        folder = base / f"task{i}"
        folder.mkdir()
        os.utime(folder, (time.time() - 100 + i, time.time() - 100 + i))
    video_digest.prune({"digest_keep": 2, "share_dir": str(storage / "share")})
    assert sorted(p.name for p in base.iterdir()) == ["task3", "task4"]


def test_video_prune_leaves_the_digest_shares_alone(storage: Path, monkeypatch):
    share = storage / "share"
    (share / "digest" / "tok").mkdir(parents=True)
    for i in range(4):
        (share / f"video{i}").mkdir()
    monkeypatch.setattr(motion_video.utils, "storage_dir", lambda sub="", create=False: str(storage / "storage" / sub))
    (storage / "storage" / "motion").mkdir(parents=True)
    motion_video.prune({"keep_videos": 1, "share_dir": str(share)}, current="none")
    assert (share / "digest" / "tok").is_dir()
    assert len([p for p in share.iterdir() if p.name.startswith("video")]) == 1


def test_links_become_digest_orders_and_topics_stay_videos(monkeypatch):
    queued, sent = [], []
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(kw["title"]) or True)
    monkeypatch.setattr(auto_video, "enqueue", lambda order: queued.append(order))
    monkeypatch.setattr(auto_video, "queued", lambda: [])
    monkeypatch.setattr(auto_video, "_orders_today", lambda **kw: 0)

    auto_video.handle_message("【视频-哔哩哔哩】 https://b23.tv/AbCdEf1", "m1")
    auto_video.handle_message("德国的火车为什么总晚点", "m2")

    assert queued[0].url == "https://b23.tv/AbCdEf1" and "哔哩哔哩" in queued[0].topic
    assert queued[1].url == "" and queued[1].topic == "德国的火车为什么总晚点"
    assert sent == ["收到链接，开始总结", "收到，开始排队"]


def test_bilibili_links_and_ids():
    assert bilibili.match("https://b23.tv/x") and bilibili.match("https://www.bilibili.com/video/BV1xvH36eE1P")
    assert not bilibili.match("https://www.youtube.com/watch?v=x")
    client = object.__new__(bilibili.Client)
    assert client.resolve("https://www.bilibili.com/video/BV1xvH36eE1P/?p=3&spm=1") == ("BV1xvH36eE1P", 3)


def test_bilibili_wbi_signature(monkeypatch):
    nav = {"data": {"wbi_img": {"img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                                "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png"}}}

    class Session:
        def get(self, url, **kwargs):
            return type("R", (), {"json": lambda self: nav})()

    client = object.__new__(bilibili.Client)
    client.session, client._mixin = Session(), None
    monkeypatch.setattr(bilibili.time, "time", lambda: 1702204169)
    signed = client._sign({"foo": "114", "bar": "514", "zab": "1919810"})
    query = "bar=514&foo=114&wts=1702204169&zab=1919810"
    assert urllib.parse.urlencode({k: v for k, v in signed.items() if k != "w_rid"}) == query
    assert client._mixin == "ea1db124af3c7062474693fa704f4ff8"
    assert signed["w_rid"] == hashlib.md5((query + client._mixin).encode()).hexdigest()
    assert signed["w_rid"] == "8f6f2b5b3d485fe1886cec6a0be8c5d4"  # the example in bilibili-API-collect's docs


def test_digest_one_uses_subtitles_and_writes_the_files(storage: Path, monkeypatch):
    monkeypatch.setattr(video_digest, "uploaded_subtitles", lambda info, folder, cfg: [(0, "第一句"), (40, "第二句")])
    monkeypatch.setattr(video_digest, "transcribe", lambda *a: pytest.fail("subtitles were there"))
    monkeypatch.setattr(video_digest.workflow, "_request_json",
                        lambda prompt, **kw: {"title": "标题", "summary": "总结", "key_points": []})
    info = {"title": "t", "duration": 60, "webpage_url": "https://x", "uploader": "u"}
    folder = video_digest.digest_one(info, "", {"share_dir": str(storage / "share")}, notify=False)
    assert (folder / "transcript.txt").read_text(encoding="utf-8").endswith("[00:00] 第一句\n[00:40] 第二句\n")
    assert json.loads((folder / "digest.json").read_text(encoding="utf-8"))["summary"] == "总结"
    assert "视频自带字幕" in (folder / "digest.txt").read_text(encoding="utf-8")


def test_platform_check_alerts_once_a_day_and_on_recovery(tmp_path: Path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "platform_check", Path(__file__).resolve().parents[2] / "scripts" / "platform_check.py"
    )
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    sent = []
    monkeypatch.setattr(check, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(check.auto_video, "_notify", lambda message, **kw: sent.append(kw["title"]) or True)

    broken = {"YouTube": (True, "ok"), "B站": (False, "412")}
    check.report(broken)
    check.report(broken)  # same failure, same day: no second message
    check.report({"YouTube": (True, "ok"), "B站": (True, "ok")})
    check.report({"YouTube": (True, "ok"), "B站": (True, "ok")})
    assert sent == ["平台体检：有平台失效", "平台体检：已恢复"]


def test_too_long_videos_are_refused(storage: Path):
    with pytest.raises(RuntimeError, match="太长"):
        video_digest.digest_one({"title": "t", "duration": 5 * 3600, "webpage_url": "u"}, "",
                                {"digest_max_hours": 4}, notify=False)


def test_a_link_to_this_machine_or_the_home_network_is_not_handed_to_yt_dlp(monkeypatch):
    from app.services import url_guard

    probed, sent = [], []
    monkeypatch.setattr(url_guard.socket, "getaddrinfo", lambda host, port, **kw: [(2, 1, 6, "", (
        {"router.lan": "192.168.1.1", "www.youtube.com": "142.250.1.1"}.get(host, host), port))])
    monkeypatch.setattr(video_digest, "_update_ytdlp", lambda cfg: None)
    monkeypatch.setattr(video_digest, "probe", lambda url, cfg: probed.append(url) or [])
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: sent.append(message) or True)
    for link in ("http://router.lan/video.mp4", "http://127.0.0.1:8174/?v=bilibili.com", "http://100.64.0.2:8090/"):
        with pytest.raises(url_guard.BlockedUrl):
            video_digest.run_order(auto_video.Order(topic=link, url=link))
    assert probed == [] and len(sent) == 3 and all("本机或内网" in message for message in sent)
    with pytest.raises(RuntimeError, match="没有找到视频"):
        video_digest.run_order(auto_video.Order(topic="x", url="https://www.youtube.com/watch?v=abc"))
    assert probed == ["https://www.youtube.com/watch?v=abc"]
