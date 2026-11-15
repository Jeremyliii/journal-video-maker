from __future__ import annotations

import json

from app.models.storyboard import StoryboardInput, StoryboardPlan


CONTENT_GUARDRAILS = """
只能使用用户给出的 known_facts，不得补充具体数字、新闻、媒体报道、调查、采访或人物经历。
known_facts 前面的编号（F1、F2…）只用来标注出处，口播里不要念出来。
用事实时保留它的范围和条件（国家、城市、年份、哪类人），不要把“部分城市”说成“欧洲”，
也不要从两个事实推出没有依据的因果关系。
不得把欧洲描述为完全一致的整体，不用“所有欧洲人”“整个欧洲都”等绝对表达。
可以用“部分欧洲城市”“一些国家”“某些地区”，可以展示中国生活便利、基础设施、
公共服务和数字化生活的优势，可以有反差和轻微讽刺，但不得辱骂、歧视或仇恨普通外国人。
语言通俗直接，适合中文短视频口播；短句为主。
第一句必须是有冲突感、能激发好奇心的疑问句，并以“？”结尾。
优先使用“为什么……？”“你有没有发现……？”“你敢相信……吗？”等自然句式，
例如“欧洲人为什么宁愿热着也不开空调？”。不要用普通陈述句、问候或自我介绍开场。
opening_hook 必须就是这句疑问句，full_voiceover 必须从 opening_hook 原样开始，
并确保该问题能在开头 3 秒内完整说出。
结尾自然表达珍惜中国发展成果，不机械堆砌口号。
完整口播的最后一句必须固定为：“关注我，带你了解更多世界真相。”不得改写或省略。
""".strip()


MOTION_GUIDE = """
motion 是每个镜头的运镜，必须从以下取值中选择，并让相邻镜头尽量不同：
zoom_in（缓慢推近，强调重点）、zoom_out（缓慢拉远，交代全貌）、
pan_left / pan_right（横向摇镜，扫过场景）、pan_up / pan_down（纵向摇镜，展示高度或层次）、
zoom_in_left / zoom_in_right（边推近边斜移，聚焦画面一侧）、
drift（轻微旋转漂移，营造氛围）、punch_in（快速冲近，只用于开场钩子或反转，全片最多 2 次）、
static（几乎不动，只用于信息卡或需要观众静静看清的画面）。
""".strip()

SCENE_FIELDS_GUIDE = """
screen_text 是画面顶部的大字标题，不超过 12 个汉字，提炼重点，不要照抄口播。
只在开始讲一个新要点的镜头写 screen_text（全片 4 到 6 个），其他镜头写空字符串 ""。
key_visual：这一镜画面必须清楚呈现、且与口播相容的视觉线索，中文 15 字以内，
例如“卷帘门拉下的超市入口”。sd_prompt 必须用英文写出这个线索。画面不能和口播矛盾：
口播说关门，画面就不能是亮着灯、正在营业的店；口播说排队，画面就要有排队的人。
fact_ids：这一镜口播用到的 known_facts 编号，例如 ["F2"]；没用到事实写 []。
card：最多 2 个镜头可以用信息卡代替图片，只用于数字或对比（例如税前税后、两地对比），
卡片内容必须来自 known_facts，写清单位、年份、条件：
{"kind": "number", "title": "标题", "value": "大数字", "note": "单位/年份/条件"} 或
{"kind": "compare", "title": "标题", "left": "一边", "right": "另一边", "note": "口径说明"}；
没有合适的数字或对比就不要用。其他镜头 card 写 null。用信息卡的镜头也要写 sd_prompt（备用）。
""".strip()

SD_PROMPT_GUIDE = """
sd_prompt 是给本地英文绘图模型用的画面描述，必须是英文短语、逗号分隔、不超过 45 个英文单词。
画面要像纪录片或新闻插画里的一个瞬间：人物融入真实场景，在做和口播相关的具体事情。
这个绘图模型容易把人画成居中、正对镜头的大头照，必须避免：
- 大约一半的镜头有人：用 medium wide shot 或 wide shot，人物占画面一部分，
  侧面（side view）、3/4 侧面或背影，正在做具体动作，周围环境写清楚有哪些东西，
  并写 candid, not looking at camera。例如：
  wide shot of a supermarket checkout lane, a tired cashier in a blue uniform scanning groceries, customers waiting with baskets, side view, candid
  a young worker in a work jacket eating a sandwich alone in a small factory break room, lockers and vending machine behind him, medium wide shot, side view, candid
  people waiting at a tram stop on a rainy evening street, canal houses, bicycles, wet cobblestones, wide shot, candid
- 另一半镜头画能说明口播内容的物品和地方：
  euro coins and banknotes on a kitchen table、a cramped rental apartment interior、
  a restaurant plate with a small bill、rows of apartment buildings。
- 人物和场景要符合口播讲的国家和城市：讲欧洲就写 European / Dutch / German people、
  European supermarket、Amsterdam canal street、Munich apartment building 这类具体词。
- 人物的性别、年龄按场景自然搭配（例如收银员、路人、租客），不要刻意，也不要突兀。
- 不设固定主角，不要写 {character}，不要 close-up of face、不要 portrait。
写法顺序：场景先行（地点和环境），再写人物和动作，再写构图（wide shot, medium wide shot, overhead shot），最后光线。
不要写画风（画风统一写在 visual_style），不要出现任何文字、字母、数字、Logo。
""".strip()


def build_voiceover_prompt(data: StoryboardInput) -> str:
    payload = data.model_dump()
    return f"""
你是微信视频号中文口播策划。请严格遵守：
{CONTENT_GUARDRAILS}

用户输入：
{json.dumps(payload, ensure_ascii=False, indent=2)}

目标时长约 {data.target_duration} 秒。仅返回 JSON，不要 Markdown：
{{
  "opening_hook": "开场钩子",
  "full_voiceover": "完整口播稿",
  "title": "视频标题",
  "cover_text": "不超过20字",
  "description": "发布简介",
  "hashtags": ["标签1", "标签2"]
}}
""".strip()


def build_storyboard_prompt(data: StoryboardInput, voiceover: dict) -> str:
    seconds = data.scene_seconds or 5.0
    automatic_scene_target = max(4, min(24, round(data.target_duration / seconds)))
    scene_target = data.scene_count or automatic_scene_target
    scene_count_instruction = (
        f"必须生成正好 {scene_target} 个镜头和 {scene_target} 条图片提示词。"
        if data.scene_count is not None
        else f"根据口播节奏生成约 {scene_target} 个镜头，不要死板固定镜头数量。"
    )
    return f"""
你是短视频分镜师。{scene_count_instruction}
每镜头约 {seconds:g} 秒，按口播语义在 2 至 6 秒之间浮动，不要在数字、否定或因果的关键处切开一句话。
每个镜头要有一个新的可见细节，但不需要每镜都讲一个新事实：同一个论点可以用连续几个镜头展开
（例如：走到超市门口 → 拉下的卷帘门 → 转身去加油站买水）。不得添加口播稿之外的事实。
AI 图片必须是插画/创作画面，不能伪装成真实新闻照片；图片内不生成任何文字、Logo 或水印。
不要画钞票、票据、文件、手机屏幕这类需要看清文字或数字的东西，数字用信息卡表达。
画面不要无关地出现灾难、战争、贫民窟或极端贫困。

比例：{data.aspect_ratio}
风格：{data.image_style}
完整口播：{voiceover["full_voiceover"]}
可用事实（带编号）：
{json.dumps(data.known_facts, ensure_ascii=False, indent=2)}

{MOTION_GUIDE}

{SD_PROMPT_GUIDE}

{SCENE_FIELDS_GUIDE}

仅返回 JSON 对象，不要 Markdown：
{{
  "visual_style": "全片统一的英文画风，例如 digital illustration, soft cinematic lighting, muted colors",
  "character_design": "",
  "cover_scene": 最适合做封面的镜头编号（画面主体清楚、一眼能看出主题，有没有人物都可以；标题会横着写在画面正中间，所以中间不要是关键细节；不能选信息卡和结尾）,
  "scenes": [每个镜头一项]
}}
scenes 每项字段：scene_id, voice_text, screen_text, visual_description, image_prompt,
sd_prompt, key_visual, fact_ids, card, motion, estimated_duration。
visual_description 不超过 20 个汉字，image_prompt 不超过 40 个汉字（画面细节写在 sd_prompt 里），
不要写 negative_prompt（系统统一处理）。JSON 要紧凑，不要缩进和换行。
scene_id 从 1 连续递增；所有 voice_text 按顺序拼接必须等于完整口播。
""".strip()


def build_storyboard_revision_prompt(
    data: StoryboardInput, current: StoryboardPlan, instruction: str
) -> str:
    return f"""
你是微信视频号脚本编辑。请根据用户的调整要求修改现有口播稿和结构化分镜。
只修改用户要求涉及的内容，其余标题、口播和分镜尽量保持不变。
必须继续严格遵守以下内容规则：
{CONTENT_GUARDRAILS}

尤其注意：只能使用“用户原始输入”里的 known_facts，不得因为调整要求而编造或补充事实。
full_voiceover 必须与 scenes 中按顺序拼接的 voice_text 内容一致。
scene_id 必须从 1 连续递增。
{MOTION_GUIDE}
{SD_PROMPT_GUIDE}
{SCENE_FIELDS_GUIDE}
保留 visual_style 和 character_design，除非用户要求修改画风或主角。
图片提示词不得包含文字、字幕、Logo、水印或新闻媒体标识。

用户原始输入：
{json.dumps(data.model_dump(), ensure_ascii=False, indent=2)}

当前脚本和分镜：
{json.dumps(current.model_dump(), ensure_ascii=False, indent=2)}

用户调整要求：
{instruction}

仅返回完整 StoryboardPlan JSON，不要 Markdown 或解释。必须包含：
cover_text, opening_hook, full_voiceover, scenes, publish, visual_style, character_design。
""".strip()


def build_topic_brief_prompt(topic: str, extra_facts: list[str], *, verified: bool = False) -> str:
    """Turn a one-line topic into the inputs the storyboard prompts expect.

    ``verified``: the facts come from a checked fact library; the brief may only
    build on them and must not add any fact of its own.
    """
    if verified:
        facts_hint = (
            "下面是已经人工核实过的事实，是这条视频唯一可用的事实来源：\n"
            + "\n".join(f"- {fact}" for fact in extra_facts)
            + "\nrough_copy 和 core_conclusion 只能基于这些事实，不得新增事实，"
            "不得扩大范围（“部分城市”不能写成“欧洲”），也不能从两个事实推出没有依据的因果关系。"
            "known_facts 原样返回这些事实。"
        )
    elif extra_facts:
        facts_hint = "用户已确认的事实（必须全部保留在 known_facts 里）：\n" + "\n".join(
            f"- {fact}" for fact in extra_facts
        )
    else:
        facts_hint = "用户没有提供事实，请你整理。"
    return f"""
你是微信视频号的选题研究员。用户只给了一个主题，请整理成后续写口播用的素材。
这个账号的视频讲的是主题里提到的问题和不足，立场跟着主题走，不要做成反驳主题的视频。
如果主题的说法太绝对（例如“欧洲没有美食文化”），就找出其中真实、站得住的部分来讲
（例如日常饮食简单重复、外出吃饭贵、很多地方晚上和周末买吃的不方便），
core_conclusion 也围绕这些真实存在的不足，不夸张、不说“完全没有”“所有人都”。
known_facts 只写广为人知、可以公开核实的一般性事实，3 到 8 条，优先写能说明这些不足的事实；
不确定的具体数字、日期、新闻报道、人物言论一律不要写，宁可写得概括一些。

主题：{topic}
{facts_hint}

仅返回 JSON，不要 Markdown：
{{
  "rough_copy": "200 字以内的口播思路草稿",
  "core_conclusion": "一句话核心结论",
  "known_facts": ["事实1", "事实2"],
  "content_constraints": []
}}
""".strip()


def build_storyboard_check_prompt(data: StoryboardInput, plan: StoryboardPlan) -> str:
    """Ask the LLM to find picture/voice contradictions and unsupported claims."""
    scenes = [
        {
            "scene_id": scene.scene_id,
            "voice_text": scene.voice_text,
            "screen_text": scene.screen_text,
            "key_visual": scene.key_visual or "",
            "sd_prompt": scene.sd_prompt or "",
            "fact_ids": scene.fact_ids,
            "card": scene.card.model_dump() if scene.card else None,
        }
        for scene in plan.scenes
    ]
    return f"""
你是短视频的审片编辑，在出图之前检查分镜。逐个镜头检查：
1. 画面和口播是否矛盾：sd_prompt / key_visual 描述的画面，是否会让观众误解口播
   （例如口播说商店关门，画面却是亮灯营业、顾客进出的店；口播说排队，画面却空无一人）。
   sd_prompt 里是否同时写了互相冲突的描述。key_visual 是否真的写进了 sd_prompt。
2. 口播、顶部标题、信息卡里的事实性说法，是否都能在下面的 known_facts 里找到依据；
   是否把事实的范围说大了（“部分城市”说成“欧洲”、“一些人”说成“所有人”），
   或者从事实推出了没有依据的因果关系。观点、感受、提问不算事实。
3. 信息卡的数字是否有单位、年份或条件，是否和 known_facts 一致。

known_facts：
{json.dumps(data.known_facts, ensure_ascii=False, indent=2)}

分镜：
{json.dumps(scenes, ensure_ascii=False, indent=2)}

只报告真正的问题，没有问题就返回空列表。修改时只改有问题的字段：
- 画面问题：给出新的英文 sd_prompt（规则同原来：英文短语、不超过 45 个词、场景先行、不出现文字）
  和新的 key_visual。
- 口播说过头：给出改写后的 voice_text（意思不变，只收窄范围或删掉没依据的部分，长度相近）。
  第一个和最后一个镜头的 voice_text 不要改。
- 标题说过头：给出新的 screen_text（不超过 12 个汉字）。
- 信息卡没依据：drop_card 写 true。

仅返回 JSON，不要 Markdown：
{{
  "issues": [
    {{"scene_id": 3, "problem": "一句话说明问题",
      "sd_prompt": "可选", "key_visual": "可选", "voice_text": "可选",
      "screen_text": "可选", "drop_card": false}}
  ]
}}
""".strip()
