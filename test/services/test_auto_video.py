from __future__ import annotations

import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.models.storyboard import PublishMetadata, StoryboardInput, StoryboardPlan, StoryboardScene
from app.services import auto_feedback, auto_video, image_providers, ntfy, resource_guard, storyboard_motion as motion
from app.services import storyboard_workflow as workflow
from app.services.image_providers import FakeImageProvider, SdcppImageProvider


FFPROBE = shutil.which("ffprobe") or "ffprobe"


def input_data() -> StoryboardInput:
    return StoryboardInput(
        topic="生活成本", rough_copy="草稿", core_conclusion="结论", known_facts=["事实A"], target_duration=20
    )


def plan_data() -> StoryboardPlan:
    scenes = [
        StoryboardScene(
            scene_id=index,
            voice_text=f"这是第{index}个镜头。",
            screen_text=f"镜头{index}",
            visual_description="城市生活插画",
            image_prompt=f"城市生活场景 {index}",
            motion=("zoom_in", "zoom_out", "pan_left", "static")[index - 1],
        )
        for index in range(1, 5)
    ]
    return StoryboardPlan(
        cover_text="生活的真相",
        opening_hook="你习惯的便利，并非处处都有？",
        full_voiceover="".join(scene.voice_text for scene in scenes),
        scenes=scenes,
        publish=PublishMetadata(title="生活的真相", description="看看差异。", hashtags=["生活"]),
    )


@pytest.fixture
def task_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    monkeypatch.setattr(workflow.utils, "task_dir", lambda: str(tasks))
    monkeypatch.setattr(
        auto_video.utils,
        "storage_dir",
        lambda sub="", create=False: str(tmp_path / "storage" / sub),
    )
    return tasks


def _probe(path: Path) -> dict:
    result = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,width,height,nb_frames",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("motion_name", sorted(motion.MOTION_SEGMENTS))
@pytest.mark.parametrize("aspect_ratio", ["9:16", "16:9", "1:1"])
def test_camera_paths_stay_inside_the_image(motion_name: str, aspect_ratio: str):
    out_w, out_h = motion.OUTPUT_SIZES[aspect_ratio]
    aspect = out_w / out_h
    image_size = {"9:16": (640, 960), "16:9": (960, 640), "1:1": (640, 640)}[aspect_ratio]
    path = motion.camera_path(motion_name, 6.0, image_size=image_size, aspect=aspect)
    width, height = image_size
    base_w, base_h = motion.base_view(width, height, aspect)
    for step in range(41):
        camera = motion.clamp_camera(motion.camera_at(path, step / 40), width, height, aspect)
        half_w = base_w / camera.zoom / 2
        half_h = base_h / camera.zoom / 2
        assert camera.cx * width - half_w >= -0.5
        assert camera.cx * width + half_w <= width + 0.5
        assert camera.cy * height - half_h >= -0.5
        assert camera.cy * height + half_h <= height + 0.5


def test_pans_and_zooms_actually_move():
    aspect = 1080 / 1920
    size = (512, 768)
    for name in ("pan_left", "pan_right", "pan_up", "zoom_in", "zoom_out", "drift"):
        path = motion.camera_path(name, 3.0, image_size=size, aspect=aspect)
        start, end = motion.camera_at(path, 0), motion.camera_at(path, 1)
        moved = abs(start.cx - end.cx) + abs(start.cy - end.cy) + abs(start.zoom - end.zoom)
        assert moved > 0.05, name


def test_long_shots_get_a_second_move():
    path = motion.camera_path("zoom_in", 6.0, image_size=(512, 768), aspect=0.5625)
    assert len(path) == 3
    short = motion.camera_path("zoom_in", 3.0, image_size=(512, 768), aspect=0.5625)
    assert len(short) == 2


@pytest.mark.parametrize("kind", motion.TRANSITIONS)
def test_transitions_start_on_a_and_end_on_b(kind: str):
    a = np.full((64, 36, 3), 20, dtype=np.uint8)
    b = np.full((64, 36, 3), 220, dtype=np.uint8)
    masks = motion._Masks((36, 64))
    start = motion.mix_frames(a, b, kind, 0.0, masks)
    end = motion.mix_frames(a, b, kind, 1.0, masks)
    middle = motion.mix_frames(a, b, kind, 0.5, masks)
    assert start.shape == end.shape == middle.shape == a.shape
    assert abs(float(start.mean()) - 20) < 2
    assert abs(float(end.mean()) - 220) < 2


@pytest.mark.parametrize("text", ["一居室月租常常超过1000欧元一个月", "税后约1700至2000欧，为什么还紧张呢", "abc 12345 测试一下这个标题"])
def test_caption_split_never_breaks_numbers(text: str):
    first, second = motion._split_caption(text)
    assert first and second
    assert not (first[-1].isdigit() and second[0].isdigit())


def test_short_caption_stays_on_one_line():
    card = motion._caption_card("一居室月租常超1000欧", (1080, 1920))
    assert card.shape[0] < 1080 // 15 * 2  # one line of text plus padding


def test_ending_card_uses_previous_shot_as_backdrop(task_storage: Path):
    created = workflow.create_task(input_data(), plan=plan_data())
    task_id = created["task_id"]
    root = task_storage / task_id
    Image.new("RGB", (512, 768), (200, 120, 40)).save(root / "images" / "scene_003.png")
    plan = workflow.get_storyboard(task_id)
    card = workflow._make_ending_title_card(root, plan.scenes[3], "9:16")
    with Image.open(card) as image:
        corner = image.getpixel((10, 10))
    assert corner != (0, 0, 0) and corner[0] > corner[2]  # tinted by the orange shot, not flat black


def test_scene_cuts_follow_subtitle_timing(tmp_path: Path):
    plan = plan_data()  # four scenes: "这是第N个镜头。"
    srt = tmp_path / "final.srt"
    # the voice lingers on scene 1 and rushes scene 3: char shares would be wrong
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:04,000\n这是第1个镜头\n\n"
        "2\n00:00:04,500 --> 00:00:06,000\n这是第2个镜头\n\n"
        "3\n00:00:06,200 --> 00:00:07,000\n这是第3个镜头\n\n"
        "4\n00:00:07,500 --> 00:00:09,000\n这是第4个镜头\n",
        encoding="utf-8",
    )
    durations = workflow._scene_durations_from_subtitles(plan, srt, 9.0, lead=0.0)
    assert durations is not None
    cuts = [round(sum(durations[: i + 1]), 2) for i in range(3)]
    assert cuts == [4.5, 6.2, 7.5]


def test_scene_cuts_fall_back_when_subtitles_do_not_match(tmp_path: Path):
    srt = tmp_path / "final.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n完全不同的一句话\n", encoding="utf-8")
    assert workflow._scene_durations_from_subtitles(plan_data(), srt, 9.0) is None


def test_transitions_are_mostly_cuts_and_end_on_black():
    kinds = motion.pick_transitions(16, seed=7, final_into_still=True, soft_candidates=[2, 3, 5, 9, 12, 14])
    assert kinds[-1] == "fade_black"
    soft = [i for i, kind in enumerate(kinds[:-1]) if kind != "cut"]
    assert 1 <= len(soft) <= round(16 * 0.2)
    assert set(soft) <= {2, 3, 5, 9, 12}  # only where a new point starts, never next to the ending
    assert all(b - a >= 2 for a, b in zip(soft, soft[1:]))
    assert sum(kind == "zoom_blend" for kind in kinds) <= 1
    assert set(kinds) <= {"cut", "fade", "zoom_blend", "fade_black"}


def test_motion_render_matches_total_duration(tmp_path: Path):
    shots = []
    for index, name in enumerate(("punch_in", "pan_left", "zoom_out")):
        image = FakeImageProvider().generate(f"shot {index}", tmp_path / f"{index}.png")
        shots.append(motion.SceneShot(image=image, duration=1.2, motion=name, screen_text=f"镜头{index}"))
    output = tmp_path / "out.mp4"
    motion.render_motion_video(shots, output, aspect_ratio="9:16", settings={"fps": 10}, seed=1)
    probe = _probe(output)
    stream = probe["streams"][0]
    assert (stream["width"], stream["height"]) == (1080, 1920)
    assert abs(float(probe["format"]["duration"]) - 3.6) < 0.25


def test_quiet_windows_including_midnight():
    windows = ["15:25-15:40", "23:50-00:10"]
    assert resource_guard.in_quiet_window(datetime(2026, 1, 1, 15, 30), windows) == "15:25-15:40"
    assert resource_guard.in_quiet_window(datetime(2026, 1, 1, 0, 5), windows) == "23:50-00:10"
    assert resource_guard.in_quiet_window(datetime(2026, 1, 1, 12, 0), windows) is None


def test_capacity_checks_memory_and_swap():
    ok = {"MemAvailable": 1800, "SwapFree": 2000}
    assert resource_guard.capacity_problem(
        min_available_mb=1200, min_available_with_swap_mb=2600, quiet_windows=[],
        now=datetime(2026, 1, 1, 12), meminfo=ok,
    ) is None
    low = {"MemAvailable": 600, "SwapFree": 2000}
    assert "RAM" in resource_guard.capacity_problem(
        min_available_mb=1200, min_available_with_swap_mb=2600, quiet_windows=[],
        now=datetime(2026, 1, 1, 12), meminfo=low,
    )


def test_wait_for_capacity_gives_up(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(resource_guard, "read_meminfo_mb", lambda: {"MemAvailable": 10, "SwapFree": 0})
    with pytest.raises(TimeoutError):
        resource_guard.wait_for_capacity(
            {"capacity_max_wait": 60, "capacity_poll_seconds": 30}, label="x", sleep=lambda s: None
        )


def test_heavy_job_lock_is_exclusive(tmp_path: Path):
    fcntl = pytest.importorskip("fcntl")
    settings = {"heavy_lock_file": str(tmp_path / "locks" / "heavy.lock")}
    with resource_guard.heavy_job_lock(settings, label="a"):
        with open(settings["heavy_lock_file"], "a") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open(settings["heavy_lock_file"], "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released afterwards


def _sdcpp(tmp_path: Path) -> SdcppImageProvider:
    binary = tmp_path / "sd-cli"
    model = tmp_path / "model.gguf"
    binary.write_text("")
    model.write_text("")
    return SdcppImageProvider(
        {"sdcpp_binary": str(binary), "sdcpp_model": str(model), "limit_wrapper": "",
         "capacity_max_wait": 0, "sdcpp_seed": 7}
    )


def test_sdcpp_prompt_uses_style_and_character(tmp_path: Path):
    plan = plan_data()
    plan.visual_style = "flat illustration, warm light"
    plan.character_design = "a young woman with short black hair, red coat"
    scene = plan.scenes[0]
    scene.sd_prompt = "{character} waiting at a tram stop, wide shot"
    provider = _sdcpp(tmp_path)
    prompt = provider.prompt_for(scene, plan)
    # people are always framed inside a scene: this model defaults to headshots
    assert prompt.startswith("a person waiting at a tram stop, wide shot, candid, not looking at camera")
    assert "flat illustration" in prompt and "{character}" not in prompt
    scene.sd_prompt = "a cashier scanning groceries at a supermarket checkout"
    assert "medium wide shot, side view, candid" in provider.prompt_for(scene, plan)
    scene.sd_prompt = "close-up of hands counting euro coins on a table"
    assert "candid" not in provider.prompt_for(scene, plan)
    scene.sd_prompt = "euro coins on a kitchen table, overhead shot"
    assert provider.prompt_for(scene, plan).startswith("euro coins on a kitchen table, overhead shot, flat")


def test_faded_grade_is_subtle():
    frame = np.full((4, 4, 3), (200, 60, 30), dtype=np.uint8)
    graded = motion._grade(frame, None, 0.3).astype(int)
    original = frame.astype(int)
    assert (graded != original).any()
    assert np.abs(graded - original).max() < 40  # light touch, not a filter look
    assert (graded[..., 0] - graded[..., 2]).mean() < (original[..., 0] - original[..., 2]).mean()


def test_image_mood_is_appended(tmp_path: Path):
    provider = _sdcpp(tmp_path)
    provider.settings["image_mood"] = "slightly faded and worn look"
    scene = plan_data().scenes[0]
    scene.sd_prompt = "euro coins on a kitchen table"
    assert "slightly faded and worn look" in provider.prompt_for(scene, plan_data())


def _remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.utils.utils.storage_dir", lambda sub="", create=False: str(tmp_path / "storage" / sub)
    )
    base = _sdcpp(tmp_path)
    settings = dict(base.settings, remote_worker_timeout=5, remote_worker_stale_seconds=60)
    return image_providers.RemoteWorkerImageProvider(settings)


def test_remote_worker_offline_falls_back_to_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    provider = _remote(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(SdcppImageProvider, "generate", lambda self, *a, **k: called.append(a) or a[1])
    provider.generate("a street", tmp_path / "img" / "scene_001.png")
    assert called and not list(provider.jobs_dir.glob("*.json"))


def test_remote_worker_delivers_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    provider = _remote(tmp_path, monkeypatch)
    provider.heartbeat.parent.mkdir(parents=True, exist_ok=True)
    provider.heartbeat.touch()
    target = tmp_path / "img" / "scene_002.png"
    real_sleep = time.sleep

    def fake_worker():
        for _ in range(100):
            jobs = list(provider.jobs_dir.glob("*.json"))
            if jobs:
                job = json.loads(jobs[0].read_text(encoding="utf-8"))
                assert job["width"] == 720 and job["height"] == 1280 and "a market" in job["prompt"]
                Image.new("RGB", (720, 1280), "green").save(job["target"])
                jobs[0].unlink()
                return
            real_sleep(0.05)

    import threading

    worker = threading.Thread(target=fake_worker)
    worker.start()
    monkeypatch.setattr(image_providers.time, "sleep", lambda s: real_sleep(0.05))
    assert provider.generate("a market", target) == target
    worker.join()
    assert target.is_file()


def test_sdcpp_male_only_rule(tmp_path: Path):
    provider = _sdcpp(tmp_path)
    provider.settings["people_gender"] = "male"
    plan = plan_data()
    scene = plan.scenes[0]
    scene.sd_prompt = "a young woman sorting envelopes at a kitchen table, medium wide shot, side view"
    prompt = provider.prompt_for(scene, plan)
    assert "a young man sorting envelopes" in prompt and "woman" not in prompt
    assert provider.negative_prompt_for(scene, plan).startswith("woman, women, female")


def test_sdcpp_generate_runs_binary_and_writes_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    provider = _sdcpp(tmp_path)
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        output = Path(argv[argv.index("-o") + 1])
        Image.new("RGB", (512, 768), "blue").save(output)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("app.services.image_providers.subprocess.run", fake_run)
    monkeypatch.setattr(resource_guard, "read_meminfo_mb", lambda: {})
    target = tmp_path / "images" / "scene_001.png"
    provider.generate("a cat", target, negative_prompt="dog", aspect_ratio="9:16")
    assert target.is_file()
    assert not list(target.parent.glob(".*partial*"))
    argv = seen["argv"]
    assert argv[argv.index("-W") + 1] == "512" and argv[argv.index("-H") + 1] == "768"
    assert argv[argv.index("-s") + 1] == "7"


def test_order_message_parsing():
    order = auto_video.parse_order_message("在德国拿最低工资的人过得怎么样\n时长 90秒\n事实：\n- 事实一\n- 事实二")
    assert order.topic == "在德国拿最低工资的人过得怎么样"
    assert order.duration == 90
    assert order.facts == ["事实一", "事实二"]
    assert auto_video.parse_order_message("  ") is None
    assert auto_video.parse_order_message("主题\n时长 999").duration == 180


@pytest.mark.parametrize(
    "text, expected",
    [
        ("反馈：第3个镜头换成超市", (None, "第3个镜头换成超市")),
        ("反馈: 不要背景音乐", (None, "不要背景音乐")),
        ("反馈 3fa56d6c：语速快一点", ("3fa56d6c", "语速快一点")),
        ("反馈 画风改成漫画", (None, "画风改成漫画")),
        ("为什么德国房租这么贵", None),
        ("反馈：", None),
    ],
)
def test_feedback_messages_need_the_prefix(text, expected):
    assert auto_feedback.parse_feedback(text) == expected


def test_feedback_render_options():
    options, notes = auto_feedback.render_option_changes("不要背景音乐，语速快一点", {})
    assert options["bgm"] == "" and options["voice_rate"] == 1.1 and len(notes) == 2
    options, _ = auto_feedback.render_option_changes("换一首音乐", {"bgm_offset": 2})
    assert options["bgm"] == "random" and options["bgm_offset"] == 3


def test_apply_feedback_only_redraws_changed_shots(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    plan = plan_data()
    for scene in plan.scenes:
        scene.sd_prompt = f"shot {scene.scene_id}"
    # generated scripts always end with the fixed CTA; mirror that so the
    # revision does not count the enforced ending as a voiceover change
    plan.scenes[-1].voice_text += f"{workflow.FIXED_VOICEOVER_ENDING}。"
    plan.full_voiceover = plan.opening_hook + "".join(scene.voice_text for scene in plan.scenes)
    created = workflow.create_task(input_data(), plan=plan)
    task_id = created["task_id"]
    workflow.generate_images(task_id, provider=FakeImageProvider())
    root = task_storage / task_id
    (root / "audio" / "full_voice.mp3").write_bytes(b"x")
    revised = workflow.get_storyboard(task_id).model_dump()
    revised["scenes"][1]["sd_prompt"] = "a supermarket shelf, wide shot"
    monkeypatch.setattr(workflow.llm, "_generate_response", lambda prompt: json.dumps(revised, ensure_ascii=False))

    result = auto_feedback.apply_feedback(task_id, "第2个镜头换成超市货架")

    assert result["version"] == 2
    assert result["redrawn"] == [2]
    assert not (root / "images" / "scene_002.png").exists()
    assert (root / "history" / "v1" / "images" / "scene_002.png").is_file()
    assert (root / "images" / "scene_001.png").is_file()
    assert (root / "audio" / "full_voice.mp3").is_file()  # voiceover unchanged: no new TTS
    stored = workflow.get_storyboard(task_id)
    assert stored.scenes[0].image_file and not stored.scenes[1].image_file


def test_short_messages_are_not_orders(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda *a, **k: sent.append(k["title"]) or True)
    auto_video.handle_message("好的", "m1")
    auto_video.handle_message("反馈：换个画风", "m2")  # nothing delivered yet
    assert sent == ["没看懂这条", "反馈没有生效"]
    assert auto_video.queued() == []


def test_daily_topic_queued_once_per_day(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda *a, **k: sent.append(k["title"]) or True)
    topics = auto_video.work_dir() / "daily_topics.json"
    topics.write_text(json.dumps([{"topic": "话题一"}, {"topic": "话题二"}], ensure_ascii=False), encoding="utf-8")
    assert auto_video.enqueue_daily("2026-10-19").topic == "话题一"
    assert auto_video.enqueue_daily("2026-10-19") is None  # second run the same day
    assert auto_video.enqueue_daily("2026-10-20").topic == "话题二"
    assert auto_video.enqueue_daily("2026-10-21") is None and sent == ["选题用完了"]
    assert len(auto_video.queued()) == 2


def test_remote_worker_waits_for_worker_before_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    provider = _remote(tmp_path, monkeypatch)
    provider.settings["remote_worker_wait_offline"] = 60
    clock = iter(range(0, 1000, 30))
    monkeypatch.setattr(image_providers.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(image_providers.time, "sleep", lambda s: provider.heartbeat.touch())
    provider.heartbeat.parent.mkdir(parents=True, exist_ok=True)
    assert provider.wait_for_worker() is True  # came online during the wait


def test_order_runs_once_and_files_itself(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    fcntl = pytest.importorskip("fcntl")
    ran = []
    monkeypatch.setattr(auto_video, "run_order", lambda order, order_path=None: ran.append(order.topic) or "t")
    path = auto_video.enqueue(auto_video.Order(topic="德国周日商店关门"))
    # another process (e.g. a run that outlived a listener restart) holds the order
    with open(auto_video._lock_path(path), "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert auto_video._try_lock(path, hold=False) is None
        assert auto_video.run_order_file(path) == 3 and ran == []
    assert auto_video._try_lock(path, hold=False) is True
    auto_video._held_locks.clear()
    assert auto_video.run_order_file(path) == 0 and ran == ["德国周日商店关门"]
    assert not path.exists() and (auto_video.work_dir("done") / path.name).exists()
    for handle in auto_video._held_locks:
        handle.close()
    auto_video._held_locks.clear()


def test_cancel_removes_the_latest_waiting_order(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda *a, **k: sent.append(k["title"]) or True)
    monkeypatch.setattr(auto_video, "estimate_minutes", lambda order: 60)
    auto_video.handle_message("德国人为什么爱租房", "m1")
    auto_video.handle_message("荷兰人为什么爱骑车", "m2")
    auto_video.handle_message("取消", "m3")
    topics = [json.loads(p.read_text(encoding="utf-8"))["topic"] for p in auto_video.queued()]
    assert topics == ["德国人为什么爱租房"]
    assert sent[-1] == "已取消"


def test_phone_copy_fits_the_attachment_limit(tmp_path: Path):
    source = tmp_path / "final_video.mp4"
    subprocess.run(
        [workflow.utils.get_ffmpeg_binary(), "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=4",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-c:a", "aac", "-shortest", str(source)],
        check=True,
    )
    copy = auto_video.make_phone_copy(source, max_mb=1.0)
    assert copy is not None and copy.stat().st_size <= 1024 * 1024
    assert _probe(copy)["streams"][0]["width"] == 720


def test_ntfy_headers_carry_chinese():
    encoded = ntfy._header("视频做好了")
    assert encoded.startswith("=?UTF-8?B?") and encoded.isascii()
    assert ntfy._header("plain") == "plain"


def test_full_auto_order_with_fakes(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    plan = plan_data()
    responses = iter(
        [
            json.dumps({"rough_copy": "草稿", "core_conclusion": "结论", "known_facts": ["事实A"], "content_constraints": []}),
            json.dumps({"opening_hook": plan.opening_hook, "full_voiceover": plan.full_voiceover,
                        "title": "标题", "cover_text": "封面", "description": "简介", "hashtags": ["标签"]}),
            json.dumps({"visual_style": "flat illustration", "character_design": "a man in a blue coat",
                        "scenes": [dict(s.model_dump(), sd_prompt="{character} walking") for s in plan.scenes]}),
            json.dumps({"issues": []}),  # storyboard self check
        ]
    )
    monkeypatch.setattr(workflow.llm, "_generate_response", lambda prompt: next(responses))
    monkeypatch.setattr(auto_video, "SdcppImageProvider", lambda settings: FakeImageProvider())
    monkeypatch.setattr(auto_video, "make_image_provider", lambda settings: FakeImageProvider())  # not the host config
    monkeypatch.setattr(workflow, "refresh_news_candidates", lambda *a, **k: {})
    monkeypatch.setitem(workflow.config.auto_video, "fps", 10)
    monkeypatch.setitem(workflow.config.auto_video, "voice_name", "no-voice")
    monkeypatch.setitem(workflow.config.auto_video, "bgm", "")
    monkeypatch.setitem(workflow.config.auto_video, "limit_wrapper", "")
    monkeypatch.setitem(workflow.config.auto_video, "renderer", "motion")  # this test covers the classic pipeline
    monkeypatch.setattr(resource_guard, "read_meminfo_mb", lambda: {})
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda *a, **k: sent.append((a, k)) or True)

    order = auto_video.Order(topic="测试主题", duration=20)
    task_id = auto_video.run_order(order)
    root = task_storage / task_id
    assert (root / "output" / "final_video.mp4").is_file()
    stored = workflow.get_storyboard(task_id)
    assert stored.character_design == "a man in a blue coat"
    assert stored.scenes[-1].image_source == "title_card"
    assert sent and "视频做好了" in sent[-1][1]["title"]


# ------------------------------------------------------------ review round fixes


def test_subtitle_lines_fit_the_frame_and_keep_numbers_whole():
    text = "德国法律原则上把周日和法定节假日设为商店休息日，税后月薪大约1700欧"
    lines = workflow._split_text(text, 13)
    assert all(workflow._units(line) <= 13 for line in lines)
    assert "".join(lines).replace("，", "") == text.replace("，", "")
    assert any("1700欧" in line for line in lines)
    assert all(len(line) >= 3 for line in lines)  # no orphaned single characters
    assert workflow._split_text("为什么有人总说欧洲没有美食文化", 13)[-1] != "化"
    assert workflow._split_text("德国长途火车为什么经常晚点？", 9) == ["德国长途火车", "为什么经常晚点？"]


def test_ass_subtitles_use_pixels_and_skip_the_ending(tmp_path: Path):
    srt = tmp_path / "final.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:04,000\n德国法律原则上把周日和法定节假日设为商店休息日\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\n所以周六要提前采购\n\n"
        "3\n00:00:06,500 --> 00:00:08,000\n关注我\n\n"
        "4\n00:00:08,000 --> 00:00:10,000\n带你了解更多世界真相\n",
        encoding="utf-8",
    )
    ass = tmp_path / "final.ass"
    count = workflow.write_ass_subtitles(
        srt, ass, size=(1080, 1920), settings={}, skip_after=6.2, skip_text=workflow.FIXED_VOICEOVER_ENDING
    )
    content = ass.read_text(encoding="utf-8")
    assert "PlayResX: 1080" in content and "PlayResY: 1920" in content
    assert "世界真相" not in content and "关注我" not in content
    assert count == 2 and r"\N" in content  # the long cue became two lines


def test_captions_only_where_a_new_point_starts(tmp_path: Path):
    shots = [
        motion.SceneShot(image=tmp_path / "x.png", duration=3.0, motion="zoom_in", screen_text=text)
        for text in ("周日不开门", "周日不开门", "", "法律规定", "例外", "各州不同")
    ]
    shots.append(motion.SceneShot(image=tmp_path / "x.png", duration=3.0, motion="static", still=True))
    starts = [3.0 * i for i in range(len(shots))]
    schedule = motion.caption_schedule(shots, starts, hold=2.6, min_gap=4.0)
    assert [text for _, _, text in schedule] == ["周日不开门", "法律规定", "各州不同"]
    assert all(end <= 18.0 for _, end, _ in schedule)  # never over the ending card
    assert all(b[0] >= a[1] for a, b in zip(schedule, schedule[1:]))


def test_remote_worker_waits_only_once_per_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    provider = _remote(tmp_path, monkeypatch)
    provider.settings["remote_worker_wait_offline"] = 60
    clock = iter(range(0, 100000, 30))
    monkeypatch.setattr(image_providers.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(image_providers.time, "sleep", lambda s: None)
    events = []
    provider.on_event = lambda kind, seconds: events.append(kind)
    fallback = []
    monkeypatch.setattr(SdcppImageProvider, "generate", lambda self, *a, **k: fallback.append(a) or a[1])
    provider.generate("a street", tmp_path / "img" / "scene_001.png")
    provider.generate("a shop", tmp_path / "img" / "scene_002.png")
    assert events == ["waiting", "fallback"]  # one wait, then straight to the fallback
    assert len(fallback) == 2


def test_remote_worker_wait_respects_the_order_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    provider = _remote(tmp_path, monkeypatch)
    provider.settings["remote_worker_wait_offline"] = 14400
    provider.max_wait = 0
    assert provider.wait_for_worker() is False and provider.waited


def test_info_cards_are_drawn_not_generated(task_storage: Path):
    plan = plan_data()
    plan.scenes[1].card = {"kind": "number", "title": "税后月薪", "value": "约1700欧", "note": "荷兰 2026 年 全职最低工资"}
    plan = StoryboardPlan.model_validate(plan.model_dump())
    task_id = workflow.create_task(input_data(), plan=plan)["task_id"]
    workflow.prepare_title_cards(task_id)
    stored = workflow.get_storyboard(task_id)
    assert stored.scenes[1].image_source == "info_card" and stored.scenes[1].motion == "static"
    provider = FakeImageProvider()
    calls = []
    original = provider.generate
    provider.generate = lambda prompt, target, **k: calls.append(target.name) or original(prompt, target, **k)
    workflow.generate_images(task_id, provider=provider)
    assert "scene_002.png" not in calls and len(calls) == 3


def test_self_check_fixes_contradictions(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    plan = plan_data()
    plan.scenes[2].card = {"kind": "compare", "title": "营业时间", "left": "德国：周日关门", "right": "中国：全天"}
    plan = StoryboardPlan.model_validate(plan.model_dump())
    task_id = workflow.create_task(input_data(), plan=plan)["task_id"]
    issues = {
        "issues": [
            {"scene_id": 2, "problem": "口播说关门，画面却在营业", "sd_prompt": "closed supermarket, shutters down",
             "key_visual": "卷帘门拉下", "voice_text": "这是第二个镜头，范围更窄。"},
            {"scene_id": 3, "problem": "卡片没有依据", "drop_card": True},
            {"scene_id": 1, "problem": "开头", "voice_text": "改开头"},
        ]
    }
    monkeypatch.setattr(workflow.llm, "_generate_response", lambda prompt: json.dumps(issues, ensure_ascii=False))
    notes = workflow.self_check_storyboard(task_id)
    stored = workflow.get_storyboard(task_id)
    assert stored.scenes[1].sd_prompt == "closed supermarket, shutters down"
    assert stored.scenes[1].voice_text == "这是第二个镜头，范围更窄。"
    assert "范围更窄" in stored.full_voiceover and stored.scenes[2].card is None
    assert stored.scenes[0].voice_text == "这是第1个镜头。"  # the opening is never rewritten
    assert len(notes) == 2


def test_daily_topics_use_checked_facts_and_skip_holds(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda *a, **k: True)
    topics = auto_video.work_dir() / "daily_topics.json"
    topics.write_text(
        json.dumps(
            [
                {"topic": "没依据的话题", "hold": True},
                {"topic": "过期的价格", "facts": ["价格"], "volatile": True, "verified": "2020-01-01"},
                {"topic": "德国周日关门", "facts": ["德国多数州周日商店不营业"], "sources": ["DW https://dw.com/x"],
                 "volatile": False, "verified": "2026-10-21"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    order = auto_video.enqueue_daily("2026-10-22")
    assert order.topic == "德国周日关门"
    assert order.facts == ["德国多数州周日商店不营业"] and order.sources == ["DW https://dw.com/x"]


def test_cover_uses_the_chosen_shot_with_the_title_in_the_middle(task_storage: Path):
    plan = plan_data()
    plan.cover_scene = 3
    plan.scenes[1].card = {"kind": "number", "title": "准点率", "value": "60.1%"}
    plan = StoryboardPlan.model_validate(plan.model_dump())
    task_id = workflow.create_task(input_data(), plan=plan)["task_id"]
    workflow.prepare_title_cards(task_id)
    workflow.generate_images(task_id, provider=FakeImageProvider())
    root = task_storage / task_id
    stored = workflow.get_storyboard(task_id)
    assert workflow._cover_scene(root, stored).scene_id == 3
    stored.cover_scene = 2  # an info card is never the cover
    assert workflow._cover_scene(root, stored).scene_id == 1
    stored.publish.title = "德国长途火车为什么经常晚点？"
    cover = workflow._make_cover(root, stored, "9:16")
    assert cover.is_file() and cover.with_suffix(".jpg").is_file()
    with Image.open(cover) as image, Image.open(root / "output" / "cover-clean.png") as clean:
        middle = (540, 960)
        assert image.size == (1080, 1920) and image.getpixel(middle) != clean.getpixel(middle)
    assert StoryboardPlan.model_validate({**plan.model_dump(), "cover_scene": "x"}).cover_scene is None


def test_push_has_video_and_cover_download_buttons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sent = {}

    class Response:
        status_code = 200
        text = ""

    def fake_put(url, data=None, headers=None, timeout=None):
        sent.update(headers)
        return Response()

    monkeypatch.setattr(ntfy.requests, "put", fake_put)
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg")
    assert ntfy.publish("https://ntfy.sh", "t", "消息", title="标题", attachment=cover,
                        download_url="http://x/v.mp4", cover_url="http://x/cover.jpg")
    assert sent["Actions"] == "view, Download video, http://x/v.mp4; view, Download cover, http://x/cover.jpg"


def test_checked_facts_are_the_only_facts(monkeypatch: pytest.MonkeyPatch):
    brief = {"rough_copy": "草稿", "core_conclusion": "结论", "known_facts": ["模型自己加的事实"], "content_constraints": []}
    monkeypatch.setattr(auto_video.workflow, "_request_json", lambda *a, **k: brief)
    order = auto_video.Order(topic="德国周日关门", facts=["事实一", "事实二"], sources=["来源"])
    data = auto_video.build_input(order, scene_seconds=3.5)
    assert data.known_facts == ["F1：事实一", "F2：事实二"] and data.scene_seconds == 3.5
    loose = auto_video.build_input(auto_video.Order(topic="德国周日关门"))
    assert loose.known_facts == ["F1：模型自己加的事实"]


def _motion_task(task_storage: Path, task_id: str, *, journal: bool = False, english_of: str = "") -> Path:
    root = task_storage.parent / "storage" / "motion" / task_id
    root.mkdir(parents=True)
    (root / "input.json").write_text(json.dumps({"topic": "久坐伤身吗"}, ensure_ascii=False), encoding="utf-8")
    if journal:
        (root / "journal.json").write_text("{}", encoding="utf-8")
    if english_of:
        (root / "english_of.txt").write_text(english_of, encoding="utf-8")
    return root


def test_retry_finds_animated_and_journal_tasks(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    """The failure message of an animated video says "回复重试 <编号>": its task is under storage/motion."""
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda *a, **k: sent.append(k["title"]) or True)
    _motion_task(task_storage, "aaaa1111-0000")
    _motion_task(task_storage, "bbbb2222-0000", journal=True)
    _motion_task(task_storage, "cccc3333-0000", journal=True, english_of="bbbb2222-0000")
    auto_video.handle_message("重试 aaaa1111", "m1")
    auto_video.handle_message("重试 bbbb2222", "m2")
    orders = [json.loads(path.read_text(encoding="utf-8")) for path in auto_video.queued()]
    by_task = {order["task_id"]: order for order in orders}
    assert by_task["aaaa1111-0000"]["kind"] == "" and by_task["aaaa1111-0000"]["topic"] == "久坐伤身吗"
    assert by_task["bbbb2222-0000"]["kind"] == "journal"  # journal_video runs it: the English version follows
    assert sent == ["已加入队列", "已加入队列"]
    auto_video.handle_message("重试 cccc3333", "m3")  # an English version is redone from its Chinese video
    auto_video.handle_message("重试 dddd4444", "m4")
    assert sent[2:] == ["重试失败", "重试失败"] and len(auto_video.queued()) == 2


def test_feedback_on_an_animated_video_says_it_cannot(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda server, topic, message, **k: sent.append(message) or True)
    _motion_task(task_storage, "aaaa1111-0000")
    auto_video.handle_message("反馈 aaaa1111：第3个镜头换成超市", "m1")
    assert "还不能用“反馈”修改" in sent[-1] and auto_video.queued() == []
    assert "反馈" not in auto_video.HELP_TEXT


def _fake_order_process(monkeypatch: pytest.MonkeyPatch, returncode: int, effect=lambda path: None) -> list:
    sent = []
    monkeypatch.setattr(auto_video.ntfy, "publish", lambda server, topic, message, **k: sent.append((k["title"], message)) or True)
    monkeypatch.setattr(resource_guard, "limited_command", lambda command, cfg, **kw: (command, {}))

    def run(argv, **kw):
        effect(Path(argv[-1]))
        return subprocess.CompletedProcess(argv, returncode)

    monkeypatch.setattr(auto_video.subprocess, "run", run)
    return sent


def test_unreadable_order_is_set_aside(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    """A broken file at the head of the queue must not keep every later order waiting."""
    sent = _fake_order_process(monkeypatch, 0, effect=lambda path: auto_video.finish_order(path, ok=True))
    monkeypatch.setattr(auto_video.time, "sleep", lambda seconds: None)
    broken = auto_video.work_dir("queue") / "20261101-000000-broken.json"
    broken.write_text('{"topic": "半截', encoding="utf-8")
    good = auto_video.enqueue(auto_video.Order(topic="德国周日商店关门"))
    assert not list(auto_video.work_dir("queue").glob("*.partial"))
    auto_video._run_queued(auto_video.queued()[0])
    assert (auto_video.work_dir("failed") / broken.name).exists() and auto_video.queued() == [good]
    auto_video._run_queued(good)
    assert (auto_video.work_dir("done") / good.name).exists() and sent == [] and auto_video._current == {}


def test_killed_order_process_is_reported_once(task_storage: Path, monkeypatch: pytest.MonkeyPatch):
    """Killed by the memory cap, the order process can neither file its order nor tell the user."""
    sent = _fake_order_process(monkeypatch, 137)
    path = auto_video.enqueue(auto_video.Order(topic="德国周日商店关门", task_id="1a2b3c4d-0000"))
    auto_video._run_queued(path)
    assert [title for title, _ in sent] == ["视频失败"] and "重试 1a2b3c4d" in sent[0][1]
    assert (auto_video.work_dir("failed") / path.name).exists()
    # a failure the order process reported and filed itself is not reported again
    sent.clear()
    monkeypatch.setattr(auto_video.subprocess, "run", lambda argv, **kw: (
        auto_video.finish_order(Path(argv[-1]), ok=False), subprocess.CompletedProcess(argv, 1))[1])
    auto_video._run_queued(auto_video.enqueue(auto_video.Order(topic="荷兰人为什么不拉窗帘")))
    assert sent == []


def test_delivery_message_is_tried_again_when_ntfy_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services import motion_video

    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg")
    calls, answers = [], iter([False, False, False, True])
    monkeypatch.setattr(motion_video, "PUSH_WAITS", (0, 0, 0))
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: calls.append("attachment" in kw) or next(answers))
    assert motion_video.push("做好了", title="视频做好了", tags=["clapper"], cover=cover) is True
    assert calls == [True, False, True, False]  # with the cover, then the text alone, and both once more
    calls.clear()
    monkeypatch.setattr(auto_video, "_notify", lambda message, **kw: calls.append(1) and False)
    assert motion_video.push("做好了", title="视频做好了", tags=["clapper"], cover=cover) is False and len(calls) == 6
