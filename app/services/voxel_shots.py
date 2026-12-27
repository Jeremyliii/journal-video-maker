"""Block-figure 3D animation for the body of an explainer video: instead of a still picture behind the words,
little box people act out what the narration says (a couple arguing in a kitchen, a grown child leaving
with a suitcase). The drawing is voxel/stage.js (three.js, rendered frame by frame in headless Chrome);
this module has an LLM "direct" each shot from a fixed kit of stages, figures, actions and props, checks
what it wrote against the kit, and renders one silent clip per shot into the task's public/ folder
(voxel_<scene id>.mp4). hyperframes_video plays the clip under the shot's captions.

A shot the director leaves out, or whose clip fails, keeps its ordinary picture: nothing here can stop a video.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from loguru import logger

from app.services import storyboard_workflow as workflow
from app.utils import utils

KIT = Path(utils.root_dir()) / "voxel"
ACTIONS = ("idle", "walk", "run", "leave", "sit", "sleep", "talk", "listen", "argue", "cry", "sad", "happy", "laugh", "wave", "think",
           "phone", "eat", "drink", "read", "work", "exercise", "hug", "nod", "shake", "shrug", "point", "surprised")
MOVES = ("walk", "run", "leave", "hug")
PROPS = ("suitcase", "cup", "wine", "book", "laptop", "phone", "plate", "dumbbell", "clock", "pills", "ball", "gift", "crib")
HELD = ("suitcase", "cup", "wine", "book", "phone", "plate", "dumbbell", "pills", "ball", "gift")
TIMES = ("day", "evening", "night")
# Shots whose screen is free for the figures. Lists, comparisons and charts keep a dimmed picture behind their
# cards: over the animation the cards sat on the figures' faces (final look, 2026-11-16).
DIRECTED = {"illustration", "statement", "icon", "list", "compare", "number", "percent", "bars"}
# Their text cards go to the top of the screen over an animation (hyperframes_video.SPLIT): figures framed low.
LOW = {"list", "compare", "number", "percent", "bars"}
MAX_CAST = 3


def _rig() -> bool:
    """[auto_video] voxel_rig: people drawn as ordinary low-poly humans with motion-captured movement (voxel/rig/,
    2026-11-19) instead of block figures. Pets stay block animals."""
    from app.config import config

    return bool(config.auto_video.get("voxel_rig", False))


def is_hook(scene: dict) -> bool:
    """The opening shot of a journal video (a paper shot in "hook" mode): acted out in 3D after the first page."""
    return scene["type"] == "paper" and (scene.get("data") or {}).get("mode") == "hook"


def catalog() -> dict:
    return json.loads((KIT / "catalog.json").read_text("utf-8"))


# ---------------------------------------------------------------- this video's own sets and models
# The fixed kit made every video look alike (2026-11-17).
# Before the shots are directed, Claude reads the whole script and builds, out of boxes, the places and things this
# video is about (a pharmacy shelf of supplement bottles, a wedding arch, a dog bed...), and dresses its people.
# Everything it writes is data that clean_design() clamps into range; the shot look below still throws out clips
# that come out wrong.
DESIGN_PROMPT = """你是一条中文科普短视频的三维美术。视频正文用“方块小人”动画演出来（类似治愈系方块动画）。
以前每期都用同一套固定场景（客厅、卧室、厨房、办公室、咖啡馆、公园、街道、实验室、教室、诊所、健身房）和固定道具，观众看着重复，也不够贴合内容。
请你读完这期的口播稿，专门为这一期用“方块”搭出新的场景和道具，让画面一看就和这期讲的东西有关。

坐标约定（单位约等于米）：x 左右（-3 到 3，画面中间是 0），y 向上（地面 y=0），z 前后（后墙在 z=-2.5，镜头在 z 正方向很远处，人物一般站在 z=-1.5 到 1.2）。
成年人身高约 1.8，椅子座面高约 0.5，桌面高约 0.75。
每个方块写成 [宽w, 高h, 深d, 中心x, 中心y, 中心z, "#颜色", 是否发光(可省略，0/1)]，注意 y 是方块中心的高度，所以放在地上的方块 y = h/2。

请返回 JSON：
{{
 "sets": {{   // 2 到 4 个这一期专用的场景，名字用英文小写加下划线
   "pharmacy": {{
     "base": "",           // 可以留空（空房间，自己搭全部家具），也可以写一个固定场景名在它上面加东西：{stages}
     "wall": "#f4efe6", "floor": "#d9c4a3", "outdoor": 0,   // base 留空时才用；outdoor=1 是室外（没有后墙，天空色用 wall）
     "windows": [[1.8, 2.0]],   // 后墙上的窗户 [x, y]，可省略
     "boxes": [[2.4, 1.8, 0.4, -1.2, 0.9, -2.2, "#c9a77c"], ...],   // 家具和摆设，最多 50 个方块
     "spots": {{"counter_front": [-1.0, -0.8], "stool": [1.2, -0.6, "sit", 0.5, -40], "shelf_top": [-1.2, -2.2, "top", 1.8]}}
       // 人能站的位置 [x, z]；能坐的 [x, z, "sit", 座面高, 朝向角度(0 朝镜头，正数朝右转)]，那里必须真有一个座面高度合适的方块；
       // 放道具的台面 [x, z, "top", 台面高]。base 留空时一定要给 center、left、right 三个站位，再加你需要的。
   }}
 }},
 "models": {{   // 3 到 8 个这一期专用的道具/物件，模型底部在 y=0，中心在 x=0,z=0
   "supplement_bottle": {{"hand": 1, "boxes": [[0.12, 0.2, 0.12, 0, 0.1, 0, "#f2a541"], [0.13, 0.05, 0.13, 0, 0.225, 0, "#ffffff"]]}}
       // hand=1 表示小到能拿在手里（整体不超过 0.35）；大件（比如一个巨大的心形、一张婚礼拱门、一个狗窝）写 hand=0，最多 30 个方块
 }},
 "people": {{   // 这期主要人物的衣着，id 以后分镜要用；kind 从 {kinds} 里选
   "mom": {{"kind": "woman", "top": "#e57373", "bottom": "#5c6b8a", "hair": "#4a3020"}}
 }}
}}

要求：
1. 场景和道具要服务于这期的内容：讲保健品就搭药房货架、药瓶；讲婚姻就搭婚礼、两个人的家；讲狗就搭狗窝、狗盆、牵引绳。不要做和内容无关的东西。
2. 东西要像：用好几个方块拼出可辨认的轮廓和颜色（瓶子要有瓶盖，书架要有一格格的书，树要有树干和树冠），不要一个方块了事。
3. 家具放在后半场（z 小于 -0.8）或两侧，中间前方留空给人物站，不要挡住人物的脸；后墙前的东西 z 不要小于 -2.4。
4. 颜色温暖柔和，和治愈系风格一致；不要做吓人、暴力、不雅的东西。
   道具和家具上不要画眼睛、嘴巴（方块加脸会像一个怪头）；“想法气泡”“心情”这类抽象东西不要做成道具，头顶表情 emote 已经能表达。
5. 最近几期已经用过的场景是：{recent}。尽量换新的地方。
{hint}
只返回 JSON，不要注释。

口播稿：
{script}"""

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
NAME = re.compile(r"^[a-z][a-z0-9_]{1,23}$")


def _num(v, lo: float, hi: float, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return round(min(hi, max(lo, x)), 3)


def _boxes(raw, limit: int, *, span: float, height: float) -> list:
    out = []
    for b in raw or []:
        if not isinstance(b, (list, tuple)) or len(b) < 7 or not HEX.match(str(b[6])):
            continue
        w, h, d = (_num(v, .02, span * 2, .2) for v in b[:3])
        x, z = _num(b[3], -span, span), _num(b[5], -span, span)
        y = _num(b[4], -.1, height)
        out.append([w, h, d, x, y, z, str(b[6])] + ([1] if len(b) > 7 and b[7] else []))
        if len(out) >= limit:
            break
    return out


def clean_design(raw: dict, kit: dict) -> dict:
    """This video's sets, models and people, clamped into what stage.js can draw sensibly."""
    design: dict = {"sets": {}, "models": {}, "people": {}}
    if not isinstance(raw, dict):
        return design
    for name, st in list((raw.get("sets") or {}).items())[:4]:
        if not isinstance(st, dict) or not NAME.match(str(name)) or name in kit["stages"]:
            continue
        base = st.get("base") if st.get("base") in kit["stages"] else ""
        spots = {}
        for spot, v in (st.get("spots") or {}).items():
            if not NAME.match(str(spot)) or not isinstance(v, (list, tuple)) or len(v) < 2:
                continue
            x, z = _num(v[0], -3.4, 3.4), _num(v[1], -2.3, 1.4)
            mode = v[2] if len(v) > 2 and v[2] in ("sit", "top", "lie") else None
            spots[spot] = [x, z] if not mode else [x, z, mode, _num(v[3] if len(v) > 3 else .5, 0, 2.2, .5)] + (
                [_num(v[4], -90, 90)] if mode == "sit" and len(v) > 4 else [])
        if not base:
            for need, at in (("center", [0, .6]), ("left", [-1.8, .6]), ("right", [1.8, .6])):
                spots.setdefault(need, at)
        entry = {"base": base, "boxes": _boxes(st.get("boxes"), 50, span=3.6, height=4),
                 "windows": [[_num(w[0], -2.8, 2.8), _num(w[1], 1.2, 2.6, 2.0)] for w in (st.get("windows") or [])[:2]
                             if isinstance(w, (list, tuple)) and len(w) >= 2] if not st.get("outdoor") else [],
                 "spots": spots}
        if not base:
            entry.update(wall=st.get("wall") if HEX.match(str(st.get("wall"))) else "#efe8de",
                         floor=st.get("floor") if HEX.match(str(st.get("floor"))) else "#d8c3a5", outdoor=1 if st.get("outdoor") else 0)
        design["sets"][name] = entry
    for name, m in list((raw.get("models") or {}).items())[:8]:
        if not isinstance(m, dict) or not NAME.match(str(name)):
            continue
        hand = bool(m.get("hand"))
        boxes = _boxes(m.get("boxes"), 30, span=.3 if hand else 1.6, height=.5 if hand else 3)
        if boxes:
            design["models"][name] = {"hand": hand, "boxes": boxes}
    for who, p in list((raw.get("people") or {}).items())[:5]:
        if isinstance(p, dict) and p.get("kind") in kit["kinds"] and p["kind"] not in ("cat", "dog"):
            design["people"][str(who)[:20]] = {"kind": p["kind"], **{k: p[k] for k in ("top", "bottom", "hair") if HEX.match(str(p.get(k)))}}
    return design


RECENT = Path(utils.storage_dir("motion")) / "voxel_recent.json"


def _recent() -> list[str]:
    try:
        return json.loads(RECENT.read_text("utf-8"))[-12:]
    except (OSError, ValueError):
        return []


def design(plan: dict, task_id: str, root: Path) -> dict:
    """This video's own sets/models/people (cached in voxel_design.json); empty parts when Claude has no answer."""
    from app.services import script_review

    done = root / "voxel_design.json"
    if done.is_file():
        return json.loads(done.read_text("utf-8"))
    kit = catalog()
    script = "\n".join(f"{s['scene_id']}. {s['voice_text']}" for s in plan["scenes"])
    hint = "这期讲的是猫狗，人物可以少，动物（kind 用 cat / dog）可以多。" if re.search("猫|狗|宠物", script) else ""
    prompt = DESIGN_PROMPT.format(stages="、".join(kit["stages"]), kinds="、".join(k for k in kit["kinds"] if k not in ("cat", "dog")),
                                  recent="、".join(_recent()) or "无", hint=hint, script=script)
    raw = script_review._json(script_review.claude_text(prompt, timeout=900, model="opus"))
    if raw is None:
        try:
            raw = workflow._request_json(prompt, task_id=task_id, stage="voxel_design")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"voxel design failed: {exc}")
            raw = {}
    result = clean_design(raw, kit)
    try:
        for name, problem in check_models(root, result).items():
            logger.warning(f"voxel model {name} not used: {problem}")
            result["models"].pop(name, None)
            result.setdefault("rejected", {})[name] = problem
    except Exception as exc:  # noqa: BLE001 (unchecked models are not trusted)
        logger.warning(f"voxel models not checked, none used: {type(exc).__name__}: {exc}")
        result["models"] = {}
    done.write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")
    logger.info(f"voxel design: sets {list(result['sets'])}, models {list(result['models'])}")
    return result


MODEL_PROMPT = """下面每个图片文件是一条科普短视频里要用的一个三维方块道具，单独摆在地上拍的。文件名就是这个道具应该是的东西（英文名）。
请用 Read 工具逐个打开看，像质检员一样判断每个道具能不能用。

不能用（ok: false）的情况：
- 看不出是文件名说的那个东西，像一堆随便摆的方块；
- 道具上画了眼睛、嘴巴或者像一张脸（方块加脸会被当成一个怪头）；
- 形状怪异、让人不舒服。
只是简单、方块感强，但一眼能认出来的，算能用。

文件：{files}

只返回 JSON 对象，键是文件名（不带 .jpg），值形如 {{"ok": true, "problem": ""}}，problem 用一句中文说明。"""


def check_models(root: Path, design: dict) -> dict[str, str]:
    """{model name: what is wrong} for this video's own models, each rendered alone and shown to Claude
    (2026-11-17: a "laugh bubble" with a face and a sun sign with a face went into posted shots).
    A model nobody could look at counts as wrong."""
    from app.services import script_review

    models = design.get("models") or {}
    if not models:
        return {}
    folder = root / "voxel_models"
    folder.mkdir(exist_ok=True)
    shots = [{"id": name, "stage": "custom", "dur": 2, "camera": "wide", "cast": [], "still": .5,
              "set": {"base": "", "wall": "#eeeae4", "floor": "#d9cdb8", "boxes": [], "spots": {"center": [0, -.2], "left": [-1.8, .6], "right": [1.8, .6]}},
              "models": {name: m["boxes"]}, "props": [{"kind": name, "at": "center", "scale": 3.5 if m["hand"] else 1.2}]}
             for name, m in models.items()]
    spec = folder / "models.json"
    spec.write_text(json.dumps(shots), "utf-8")
    subprocess.run(["node", str(KIT / "render.mjs"), str(spec), str(folder), "--stills"], capture_output=True, text=True, timeout=600)
    stills = [f"{n}.jpg" for n in models if (folder / f"{n}.jpg").is_file()]
    answer = script_review._json(script_review.claude_look(MODEL_PROMPT.format(files="、".join(stills)), folder)) if stills else None
    bad = {}
    for name in models:
        verdict = (answer or {}).get(name)
        if not isinstance(verdict, dict):
            bad[name] = "没有检查结果"
        elif verdict.get("ok") is not True:
            bad[name] = str(verdict.get("problem") or "不能用")
    return bad


def _with_design(kit: dict, design: dict) -> dict:
    """The kit plus this video's sets (with their spots) and models."""
    stages = dict(kit["stages"])
    for name, st in design.get("sets", {}).items():
        base = list(kit["stages"].get(st.get("base"), [])) if st.get("base") else []
        stages[name] = base + [s for s in st["spots"] if s not in base]
    return {**kit, "stages": stages, "own_sets": list(design.get("sets", {})), "models": design.get("models", {})}


PROMPT = """你是一条中文科普短视频的动画导演。视频正文的每个镜头，都要用“方块小人”的三维小场景把这句口播演出来——像《猫为什么踩奶》那类治愈系方块动画：
画面里的人在做这句话说的事，观众不听声音也大致看得懂。

你只能用下面这套现成的积木，不能发明新的名字：

场景 stage（括号里是这个场景里能站/能坐的位置 at）：
{stages}
时间 time：day / evening / night
角色 kind：{kinds}
动作 action：{actions}
  其中 walk / run / leave / hug 需要写 to（走到哪个位置）；hug、talk、argue、point、wave 可以写 target（对着哪个角色的 id）。
  坐着的动作（sit、read、eat、drink、phone、work、talk、listen 等）请把 at 选在能坐的位置（sofa、chair、seat、bench、bed_edge、desk_chair）。
  sleep 请把 at 选在 bed。
头顶表情 emote（可不写）：{emotes}
手里拿的东西 holds（可不写）：{held}
摆在场景里的道具 props：kind 从 {props} 里选，at 选一个位置（table、desk、nightstand、bench、center 等）
镜头 camera：wide（全景）/ medium（中景，最常用）/ close:角色id（特写某个人）
{own}
要求：
1. 每个镜头只表达这一句口播里最核心的一个画面，1 到 3 个角色，动作要具体、一眼能懂。不要为了热闹乱加人和道具。
2. 同一个人在不同镜头里要用同一个 id 和同一个 kind（比如妈妈一直是 id "mom"、kind "woman"），这样形象才一致。全片主要人物不超过 4 个。
3. 镜头要有变化：相邻两个镜头尽量换场景或换景别；全片多用 medium 和 close，wide 最多用两三次。
4. 这句话讲的是研究方法、数字、抽象概念的，也要尽量演：演这个数字/结论落在人身上是什么样子（比如“睡得多的老人”就演老人在椅子上打盹），
   或者用研究者（kind "doctor"）在本期专用的研究场景里讲解、看电脑、惊讶。观众喜欢看动画，写 null 只用于真的完全演不出来的句子。
   标了【开场，上方有问题字幕】的是全片第一个动画画面，观众在这一秒决定划不划走：演这期最有戏、一眼能看懂的那个场景
   （比如讲吵架就演两个人正在吵，讲午睡就演老人在摇椅上打盹），人物要有明显的动作和表情，不要只是站着；1 到 2 个人，medium 镜头。
   标了【上方有字卡】的镜头，屏幕上半部分会有文字卡片，人物会被放在下半部分：这种镜头只用 1 到 2 个人，镜头用 medium 或 wide，不要用 close。
5. 不要出现任何不雅、暴力、吓人的画面。吵架用 argue 就够了。
6. 大件道具（不带“可手拿”的）只能放在台面（table、desk、*_top 这类位置）或这个镜头里没人站的位置，绝不能和人放在同一个位置，也不要挡在人前面。
7. 这期专门搭的场景和道具（上面标了“本期专用”的）是为这期内容做的，优先用它们，大部分镜头应该发生在本期专用场景里；固定场景只在确实更合适时用。

只返回 JSON 对象，键是镜头编号，值是这个镜头的设计或 null：
{{"3": {{"stage": "living_room", "time": "evening", "camera": "medium",
        "cast": [{{"id": "mom", "kind": "woman", "at": "sofa_left", "action": "sad", "emote": "tear"}},
                 {{"id": "kid", "kind": "student", "at": "center", "to": "door", "action": "leave", "holds": "suitcase"}}],
        "props": [{{"kind": "cup", "at": "table"}}]}},
  "4": null}}

要设计的镜头（编号. 时长 口播）：
{shots}"""


def direct(plan: dict, timing: dict, task_id: str, own: dict | None = None, redo: dict[int, str] | None = None) -> dict[int, dict]:
    """{scene id: shot spec} for the body shots the director could stage; every spec is valid for the kit
    (plus this video's own sets and models, ``own`` = design())."""
    own = own or {"sets": {}, "models": {}, "people": {}}
    kit = _with_design(catalog(), own)
    seconds = {s["scene_id"]: s.get("seconds", 4) for s in timing["scenes"]}
    wanted = [s for s in plan["scenes"] if (s["type"] in DIRECTED or is_hook(s)) and (not redo or s["scene_id"] in redo)]
    if not wanted:
        return {}
    listing = "\n".join(f"{s['scene_id']}. {seconds.get(s['scene_id'], 4):.1f}秒 "
                        f"{'【开场，上方有问题字幕】' if is_hook(s) else '【上方有字卡】' if s['type'] in LOW else ''}{s['voice_text']}"
                        + (f"（上一版的问题：{redo[s['scene_id']]}，请换一种摆法）" if redo and s["scene_id"] in redo else "") for s in wanted)
    models = kit["models"]
    held = list(HELD) + [m for m, v in models.items() if v["hand"]]
    people = "；".join(f"{who}（kind {p['kind']}）" for who, p in own.get("people", {}).items())
    extra = []
    if models:
        extra.append(f"本期专用道具（props 和 holds 都能用，带“可手拿”的才能写进 holds）：" +
                     "、".join(f"{m}{'（可手拿）' if v['hand'] else ''}" for m, v in models.items()))
    if people:
        extra.append(f"本期主要人物已经定好了，请直接用这些 id 和 kind：{people}")
    prompt = PROMPT.format(
        stages="\n".join(f"  {name}{'【本期专用】' if name in kit['own_sets'] else ''}（{'、'.join(spots)}）" for name, spots in kit["stages"].items()),
        kinds="、".join(kit["kinds"]), actions="、".join(ACTIONS), emotes="、".join(kit["emotes"]),
        held="、".join(held), props="、".join(list(PROPS) + list(models)), shots=listing, own="\n".join(extra) + ("\n" if extra else ""))
    answer = workflow._request_json(prompt, task_id=task_id, stage="voxel")
    shots = {}
    for scene in wanted:
        raw = answer.get(str(scene["scene_id"])) if isinstance(answer, dict) else None
        spec = clean(raw, kit) if isinstance(raw, dict) else None
        if spec:
            if spec["stage"] in own["sets"]:  # stage.js draws it from the set itself
                spec["set"] = own["sets"][spec["stage"]]
            used = {p["kind"] for p in spec["props"]} | {c.get("holds") for c in spec["cast"]}
            if used & set(models):
                spec["models"] = {m: models[m]["boxes"] for m in used if m in models}
            for c in spec["cast"]:
                p = own.get("people", {}).get(c["id"])
                if p and p["kind"] == c["kind"]:
                    c["outfit"] = {k: p[k] for k in ("top", "bottom", "hair") if k in p}
            shots[scene["scene_id"]] = {**spec, "id": f"voxel_{scene['scene_id']:03d}", "dur": round(float(seconds.get(scene["scene_id"], 4)), 3),
                                        "seed": scene["scene_id"]}
            if _rig():  # ordinary humans instead of block figures (voxel/rig/people.js)
                shots[scene["scene_id"]]["rig"] = True
            if scene["type"] in LOW or is_hook(scene):
                shots[scene["scene_id"]]["frame"] = "low"
                if spec["camera"].startswith("close:"):
                    shots[scene["scene_id"]]["camera"] = "medium"
    return shots


def clean(raw: dict, kit: dict) -> dict | None:
    """The shot with everything outside the kit dropped or defaulted; None when no usable figure is left."""
    stage = raw.get("stage") if raw.get("stage") in kit["stages"] else None
    if not stage:
        return None
    spots = kit["stages"][stage]
    fallback = "center" if "center" in spots else spots[0]
    cast, ids = [], set()
    for item in raw.get("cast") or []:
        if not isinstance(item, dict) or item.get("kind") not in kit["kinds"] or len(cast) >= MAX_CAST:
            continue
        who = str(item.get("id") or f"p{len(cast)}")[:20]
        if who in ids:
            continue
        ids.add(who)
        action = item.get("action") if item.get("action") in ACTIONS else "idle"
        figure = {"id": who, "kind": item["kind"], "at": item.get("at") if item.get("at") in spots else fallback, "action": action}
        if action in MOVES and item.get("to") in spots and item.get("to") != figure["at"]:
            figure["to"] = item["to"]
        elif action in ("walk", "run", "leave"):  # nowhere to go: stand there
            figure["action"] = "idle"
        if item.get("emote") in kit["emotes"]:
            figure["emote"] = item["emote"]
        held = set(HELD) | {m for m, v in kit.get("models", {}).items() if v["hand"]}
        if item.get("holds") in held and item["kind"] not in ("cat", "dog", "baby"):
            figure["holds"] = item["holds"]
        if item.get("target"):
            figure["target"] = str(item["target"])[:20]
        cast.append(figure)
    if not cast:
        return None
    for figure in cast:  # a target must be someone else in the shot
        if figure.get("target") not in ids or figure.get("target") == figure["id"]:
            figure.pop("target", None)
        if figure["action"] == "hug" and "target" not in figure:
            figure["action"] = "happy"
            figure.pop("to", None)
    taken: dict[str, int] = {}
    for figure in cast:  # two figures on one spot would stand inside each other
        taken[figure["at"]] = taken.get(figure["at"], 0) + 1
        if taken[figure["at"]] > 1:
            free = [s for s in spots if s not in taken and not s.startswith(("table", "desk", "nightstand", "bench", "counter")) or s in ("bench_left", "bench_right")]
            free = [s for s in free if s not in taken]
            if free:
                figure["at"] = free[0]
                taken[free[0]] = 1
    # a big prop on a spot where someone stands or ends up sits on their face (2026-11-17: 4 of 8 shots of one
    # video thrown out for charts and hearts over faces); only table tops and free spots take one
    occupied = {f["at"] for f in cast} | {f["to"] for f in cast if f.get("to")}
    big = {m for m, v in kit.get("models", {}).items() if not v["hand"]} | {"crib", "suitcase"}
    props = [{"kind": p["kind"], "at": p["at"]} for p in raw.get("props") or []
             if isinstance(p, dict) and (p.get("kind") in PROPS or p.get("kind") in kit.get("models", {})) and p.get("at") in spots
             and not (p["kind"] in big and p["at"] in occupied)][:3]
    camera = str(raw.get("camera") or "medium")
    if camera.startswith("close:"):
        camera = camera if camera[6:] in ids else f"close:{cast[0]['id']}"
    elif camera not in ("wide", "medium"):
        camera = "medium"
    return {"stage": stage, "time": raw.get("time") if raw.get("time") in TIMES else "day", "camera": camera, "cast": cast, "props": props}


def render(root: Path, shots: dict[int, dict], *, timeout: int = 1500) -> dict[int, str]:
    """Clips for ``shots`` in root/public; {scene id: file name} for those that were made."""
    if not shots:
        return {}
    public = root / "public"
    public.mkdir(parents=True, exist_ok=True)
    spec = root / "voxel_shots.json"
    spec.write_text(json.dumps(list(shots.values()), ensure_ascii=False, indent=1), "utf-8")
    result = subprocess.run(["node", str(KIT / "render.mjs"), str(spec), str(public)], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        logger.warning(f"voxel render stopped early ({result.returncode}): {(result.stderr or result.stdout)[-300:]}")
    made = {}
    for scene_id, shot in shots.items():
        clip = public / f"{shot['id']}.mp4"
        if clip.is_file() and clip.stat().st_size > 20_000:
            made[scene_id] = clip.name
    return made


def measured(root: Path, clips: dict[int, str]) -> dict[int, str]:
    """{scene id: what is wrong} from stage.js checkFrame, written next to each clip by render.mjs: a face covered
    or a head inside a prop, a body hidden behind a prop, a head out of the picture, a face turned away. Measured,
    so it does not depend on how well a model looks at small frames (2026-11-17: props over faces got through)."""
    bad = {}
    for scene_id, name in clips.items():
        check = root / "public" / name.replace(".mp4", ".check.json")
        try:
            problems = json.loads(check.read_text("utf-8"))
        except (OSError, ValueError):
            problems = ["没有几何检查记录"]
        if problems:
            bad[scene_id] = "；".join(sorted({p.split(": ", 1)[-1] for p in problems}))
    return bad


def drop(root: Path, clips: dict[int, str], bad: dict[int, str], why: str) -> None:
    for scene_id, problem in bad.items():
        if scene_id in clips:
            logger.warning(f"voxel shot {scene_id} thrown out ({why}): {problem}")
            (root / "public" / clips.pop(scene_id)).unlink(missing_ok=True)


LOOK_PROMPT = """下面每个图片文件是一条科普短视频里一个三维动画镜头（人物是方块小人或低多边形的普通人）的三帧截图（从左到右是开头、中间、结尾）。
请用 Read 工具把这些图片逐个打开看，像质检员一样检查每个镜头能不能用。

只有出现下面这类“一眼就觉得不对”的毛病，才判为不能用（ok: false）：
- 画面里没有人，或者主要人物有一大半被画面边缘切掉；
- 两个人叠在一起、穿过彼此，或者人陷进了家具、地面里；
- 肢体看起来断了、缺了，或者姿势扭曲得不像人；
- 脸上没有眼睛、五官错位；
- 头顶的表情图标挡住了脸，或者大得离谱；
- 画面演的和这句口播明显不是一回事，会让观众误解；
- 这期专门搭的道具/家具看不出是什么，像一堆乱方块，或者家具挡住了人物的脸、人站进了家具里。
小瑕疵（人物偏小、构图一般、表情图标不够贴切）不算毛病，判为可用。

镜头清单（文件名：这一镜的口播；设计的画面）：
{listing}

只返回 JSON 对象，键是文件名里的编号（如 "003"），值形如 {{"ok": true, "problem": ""}}，problem 用一句中文说明毛病。"""


def look(root: Path, plan: dict, shots: dict[int, dict], clips: dict[int, str]) -> dict[int, str]:
    """The clips looked at before they go into the video (2026-11-16: figures without pupils, twitching,
    arms like stumps): three frames of each, shown to Claude. Returns
    {scene id: what is wrong} for the clips that should not be used. No answer means nothing is thrown out."""
    from app.services import script_review

    folder = root / "voxel_review"
    folder.mkdir(exist_ok=True)
    voice = {s["scene_id"]: s["voice_text"] for s in plan["scenes"]}
    lines = []
    for scene_id, name in clips.items():
        clip, sheet, dur = root / "public" / name, folder / f"{scene_id:03d}.jpg", float(shots[scene_id].get("dur") or 4)
        frames = []
        for k, share in enumerate((.2, .55, .9)):
            frame = folder / f"{scene_id:03d}_{k}.jpg"
            subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-ss", f"{dur * share:.2f}", "-i", str(clip), "-frames:v", "1",
                            "-vf", "scale=405:-1", str(frame)], check=False, timeout=60)
            if frame.is_file():
                frames.append(frame)
        if len(frames) == 3:
            subprocess.run([utils.get_ffmpeg_binary(), "-y", "-loglevel", "error", "-i", str(frames[0]), "-i", str(frames[1]), "-i", str(frames[2]),
                            "-filter_complex", "hstack=inputs=3", str(sheet)], check=False, timeout=60)
        for frame in frames:
            frame.unlink(missing_ok=True)
        if sheet.is_file():
            cast = "；".join(f"{c['kind']} 在 {c['at']} {c['action']}" + (f" 拿着 {c['holds']}" if c.get("holds") else "") for c in shots[scene_id]["cast"])
            things = "、".join(p["kind"] for p in shots[scene_id].get("props", []))
            lines.append(f"{sheet.name}：{voice.get(scene_id, '')}（{shots[scene_id]['stage']}，{cast}{'；道具 ' + things if things else ''}）")
    if not lines:
        return {}
    answer = script_review._json(script_review.claude_look(LOOK_PROMPT.format(listing="\n".join(lines)), folder))
    bad = {}
    for key, verdict in (answer or {}).items():
        if isinstance(verdict, dict) and verdict.get("ok") is False and str(key).lstrip("0").isdigit() and int(key) in clips:
            bad[int(key)] = str(verdict.get("problem") or "画面有问题")
    (root / "voxel_review.json").write_text(json.dumps({"looked": bool(answer), "bad": bad}, ensure_ascii=False, indent=1), "utf-8")
    return bad


def _record(root: Path, found: dict, seen: dict) -> None:
    review = root / "voxel_review.json"
    data = json.loads(review.read_text("utf-8")) if review.is_file() else {"looked": False, "bad": {}}
    data["measured"] = {str(k): v for k, v in found.items()}
    review.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")


def remake(root: Path, source: Path, timing: dict) -> dict[int, str]:
    """The same shots as ``source`` (the Chinese video) at this video's own timing: its English version."""
    done = root / "voxel.json"
    if done.is_file():
        return {int(k): v for k, v in json.loads(done.read_text("utf-8")).items()}
    clips: dict[int, str] = {}
    try:
        seconds = {s["scene_id"]: s.get("seconds", 4) for s in timing["scenes"]}
        # only the shots the Chinese video kept after its look: a second look can pass a shot the first threw out
        kept = json.loads((source / "voxel.json").read_text("utf-8")) if (source / "voxel.json").is_file() else None
        shots = {}
        for shot in json.loads((source / "voxel_shots.json").read_text("utf-8")):
            scene_id = int(shot["id"].rsplit("_", 1)[1])
            if scene_id in seconds and (kept is None or str(scene_id) in kept):
                shots[scene_id] = {**shot, "dur": round(float(seconds[scene_id]), 3)}
        clips = render(root, shots)
        drop(root, clips, measured(root, clips), "measured")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"voxel shots not remade: {type(exc).__name__}: {exc}")
    done.write_text(json.dumps(clips), "utf-8")
    return clips


def make(root: Path, plan: dict, timing: dict, task_id: str) -> dict[int, str]:
    """Direct and render the body shots of one video (cached in voxel.json); {} when anything goes wrong."""
    done = root / "voxel.json"
    if done.is_file():
        clips = {int(k): v for k, v in json.loads(done.read_text("utf-8")).items()}
        return {k: v for k, v in clips.items() if (root / "public" / v).is_file()}
    try:
        own = {}
        try:
            own = design(plan, task_id, root)
        except Exception as exc:  # noqa: BLE001 (the fixed kit alone still works)
            logger.warning(f"voxel design skipped: {type(exc).__name__}: {exc}")
        shots = direct(plan, timing, task_id, own)
        if own.get("sets"):
            RECENT.write_text(json.dumps((_recent() + list(own["sets"]))[-12:], ensure_ascii=False), "utf-8")
        clips = render(root, shots)
        found = measured(root, clips)  # measured first, then looked at: a clip either finds wrong is not used
        drop(root, clips, found, "measured")
        seen = look(root, plan, shots, clips)
        drop(root, clips, seen, "look")
        _record(root, found, seen)
        # one more try for the shots thrown out, told what was wrong (2026-11-17: more animation, it draws
        # people in far better than the pictures); what still fails keeps its picture
        failed = {k: v for k, v in {**found, **seen}.items() if k in shots}
        if failed:
            again = direct(plan, timing, task_id, own, redo=failed)
            if again:
                more = render(root, again)
                review = root / "voxel_review.json"
                data = json.loads(review.read_text("utf-8")) if review.is_file() else {}
                found2 = measured(root, more)
                drop(root, more, found2, "measured, second try")
                seen2 = look(root, plan, again, more)
                drop(root, more, seen2, "look, second try")
                shots.update({k: again[k] for k in more})
                clips.update(more)
                data["second_try"] = {"made": sorted(more), "measured": {str(k): v for k, v in found2.items()}, "bad": {str(k): v for k, v in seen2.items()}}
                review.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
            (root / "voxel_shots.json").write_text(json.dumps(list(shots.values()), ensure_ascii=False, indent=1), "utf-8")
    except Exception as exc:  # noqa: BLE001 (the video goes out with its ordinary pictures)
        logger.warning(f"voxel shots skipped: {type(exc).__name__}: {exc}")
        clips = {}
    done.write_text(json.dumps(clips), "utf-8")
    logger.info(f"voxel shots: {len(clips)} clips for task {task_id}")
    return clips
