"""Prompt for the animated (Remotion) storyboard: split the voiceover into shots and pick a visual for each."""

from __future__ import annotations

import json

from app.models.storyboard import StoryboardInput

# The fixed last sentence. Topic videos: storyboard_workflow.FIXED_VOICEOVER_ENDING;
# journal videos close on "知识", which suits papers better (2026-10-27).
TOPIC_ENDING = "关注我，带你了解更多世界真相"
JOURNAL_ENDING = "关注我，带你了解更多知识"


def ending_of(voiceover: dict) -> str:
    """The fixed last sentence this script was written with (rewrites keep it)."""
    return JOURNAL_ENDING if JOURNAL_ENDING in str(voiceover.get("full_voiceover") or "") else TOPIC_ENDING


# Icon names the LLM may use; motion_video maps them to emoji.
ICONS = {
    "bike": "🚲", "lock": "🔒", "euro": "💶", "dollar": "💵", "yuan": "💴", "money": "💰", "house": "🏠",
    "building": "🏢", "car": "🚗", "train": "🚆", "plane": "✈️", "phone": "📱", "shop": "🏪", "cart": "🛒",
    "food": "🍽️", "coffee": "☕", "clock": "⏰", "calendar": "📅", "person": "🧍", "people": "👥",
    "family": "👨‍👩‍👧", "chart_up": "📈", "chart_down": "📉", "warning": "⚠️", "shield": "🛡️", "check": "✅",
    "cross": "❌", "question": "❓", "globe": "🌍", "tax": "🧾", "heat": "🔥", "cold": "❄️", "rain": "🌧️",
    "sun": "☀️", "doctor": "🩺", "hospital": "🏥", "school": "🏫", "factory": "🏭", "police": "👮",
    "thief": "🦹", "light": "💡", "battery": "🔋", "water": "💧", "work": "💼", "sleep": "😴", "angry": "😠",
    "shock": "😱", "china": "🇨🇳", "eu": "🇪🇺", "netherlands": "🇳🇱", "germany": "🇩🇪", "france": "🇫🇷",
    "uk": "🇬🇧", "usa": "🇺🇸",
}

SCENE_TYPES_GUIDE = """
每个镜头选一个 type，并按下面写 data（没有的字段不要写）：
- hook：开场钩子（第一镜必须用它）。headline 原样写开场疑问句，不要缩短，要写 sd_prompt（做背景插画）。
- illustration：一张插画，配顶部短标题。要写 sd_prompt；headline 可以为空。
- number：一个大数字滚动。data = {"count_to": 92.8, "decimals": 1, "prefix": "", "suffix": "万辆",
  "label": "数字上方的说明（含年份、地区）", "note": "数字下方的补充", "tone": "up|down|neutral"}。
- percent：圆环比例，只用于“一部分占全体的比例”（例如 40% 的人去报警）。
  data = {"value": 40, "display": "约40%", "label": "去报警", "tone": "up|down|neutral"}；
  只知道“不到一半”这类说法时写 "value": 45, "display": "不到一半"。
  涨幅、降幅、同比（“比去年多30%”）不是占比，用 number（count_to 30、suffix "%"、prefix "+"）。
- bars：2 到 5 根柱子对比。data = {"items": [{"label": "荷兰", "value": 92.8, "display": "92.8万"}]}。
- compare：左右两边对比。data = {"left": {"label": "欧洲", "value": "晚上6点", "note": "", "icon": "shop"},
  "right": {"label": "中国", "value": "24小时", "note": "", "icon": "shop"}}（value 可以是文字）。
  两边都必须是口播里实际讲到的具体内容（数字或明确的状态）；不要用“案例”“对照”“远方”“身边”这类空词，
  口播没有真正的两方对比就不要用 compare。
- list：2 到 4 条要点。data = {"items": ["用两把好锁", "锁在固定车架上"], "marker": "✓" 或 "✗"}，每条不超过 10 个字。
- statement：大字金句，逐字弹出。text 不超过 16 个字，data = {"highlight": "text 里要高亮的词"}。
- icon：一个大图标 + 标题。写 icon、headline，text 可写一句不超过 14 字的副标题。
- map：地点定位。data = {"place": "阿姆斯特丹", "label": "2024年报案", "value": "1万+"}。
- ending：最后一镜固定用它（口播就是固定结尾句）。

数字规则（最重要）：number / percent / bars / compare / map 里出现的每个数字，都必须原样出现在
known_facts 里（同样的数字和单位，例如 92.8万 就写 count_to 92.8、suffix "万辆"），
不得换算、估算或编造；没有可靠数字的地方用 statement、icon、list 或 illustration 表达。
画面上有数字的镜头必须在 fact_ids 里写出用到的事实编号（例如 ["F1"]），画面上的每个数字都要出现在这些编号的事实里。
有数字的镜头在 source 里写出处（例如“荷兰统计局 2023 调查”），出处必须来自 known_facts，不知道就留空。
""".strip()

# The channel's stance (2026-10-25): call out Europe's problems plainly within the facts.
STANCE_RULE = """
立场：这个账号讲欧洲生活里的问题和不便。在 known_facts 的范围内，可以直接、明确地讲欧洲的缺点
（例如贵、慢、不方便、服务时间短、效率低、治安差），语气可以带吐槽和轻微讽刺，让观众有共鸣。
不要每讲一个问题就替欧洲辩解、打圆场或讲“其实也有道理”，也不要反复强调“不是所有地方都这样”——
必要的范围限定在说到时带一句即可（例如“不少城市”“荷兰”），不必单独开一句免责声明。
底线：不编造、不夸大事实，不用“欧洲人都懒”“欧洲完了”这类绝对化、侮辱性的说法，不攻击普通人。
""".strip()

# Added to the topic brief when fact_check runs: the animated scenes need figures, and
# every figure is now checked on Wikipedia, so the brief may offer the ones it is sure of.
BRIEF_FIGURES_RULE = """
补充要求（优先于上面“不确定的具体数字不要写”）：这条视频会把数字做成动画，known_facts 里最好有
3 到 5 条带具体统计数字的事实，每条写清年份、国家或城市和出处机构（例如“荷兰统计局：2023年……约XX万辆”）。
这些数字之后会逐条去维基百科核对，查不到的会被删掉，所以只写你确实记得、维基百科上很可能查得到的统计数字，
绝不编造；没有把握的数字不写，其余事实照常写定性说法。
""".strip()

# Journal videos' opening question (2026-10-26).
JOURNAL_HOOK_RULE = """
开场疑问句要像真人跟朋友聊天时会说的话，从观众自己的生活切入（多用“你”），一听就懂、想听答案，
句子完整通顺，不省字。问的事要说具体，不用“有些画面”“某些事情”“这种现象”这类说不清是什么的说法；
问的是观众最关心、这项研究也答得上的核心效果，不是论文里更细的子问题：例如研究的是“靠墙静蹲降了血压后，
减到每周一两次还能不能保住”，开头就问“靠墙静蹲能降血压吗？”，减练能不能保住放到正文后面当后续讲。
开场疑问句尽量只用一句话，不要“前半句交代、后半句再问”的两段式。好的例子：
“靠墙静蹲能降血压吗？”“你每天喝一杯咖啡却越来越胖，这真的怪糖吗？”“每天喝点小酒，真的对身体好吗？”
不好的例子：“咖啡热量涨近40%，最大推手不是糖？”（像新闻标题的缩写）；
“你每天那杯咖啡越喝越胖，真怪糖吗？”（省了字，读着别扭）；
“你有没有发现，越紧张的时候，有些画面越忘不掉？”（“有些画面”太空，听不出说的是什么事）；
“靠墙静蹲把血压练下来后，少练能保住吗？”（两段式，而且问的是后续细节，不是主题）。
开场疑问句里最好不放数字，不用“涨近”“推手”“研究发现”这类书面词；以“？”结尾，不超过 16 个字，两三秒说完；要挑研究里最反常识、最想让人知道答案的那一点来问，不要把研究问题平铺直叙念一遍。
开场疑问句和整篇口播都是要念出来的，必须顺口（例如“你常喝含咖啡因的咖啡，得痴呆的风险会更低吗”念出来断句全错）：
不要把两个单字动词或单字词挤在一起（“喝含咖啡因的咖啡”“吃含糖的”这类，改成“常喝咖啡”“带咖啡因的咖啡”“加了糖的”）；
不要一长串“的”套“的”；一口气念不完的句子拆成两句；同一个词不要在一句里绕着重复（“喝含咖啡因咖啡的人”）。写完在心里念一遍，拗口就改写。
视频标题（title）也要像人说的话，不要堆数字；尽量一句话，主题就是开头问的那个核心效果。
研究对象有观众熟悉的叫法（例如“见手青”这类常见食物、常见的饮料或药），标题、封面字和开场疑问句都直接写这个名字，
不要为了制造悬念换成“有一种蘑菇”“某种食物”——认得的名字最能让人停下来看。
""".strip()

HOOK_RULE = """
开场疑问句（opening_hook）要带一个具体的反差、数字或悬念，让人想听答案，例如
“荷兰一年丢92万辆自行车，为什么很多人连警都不报？”；里面的数字必须来自 known_facts。
它仍然必须是疑问句、以“？”结尾，不超过 26 个字，3 秒左右能说完。
要像人说话，不要写成新闻标题式的缩写（例如别写“咖啡热量涨近40%，最大推手不是糖？”这种）。
""".strip()


# Douyin cut a video to friends-only for 涉及领土主权相关表述不当: "22个国家" said of a list with Hong Kong in it (2026-12-13)
TERRITORY_RULE = ("样本来自多个国家或地区时，一律说“N个国家和地区”，绝不说“N个国家”；香港、澳门、台湾、西藏不是国家，"
                  "不和国家并列，提到时写“中国香港”“中国澳门”“中国台湾”“中国西藏”。")

# Journal videos (journal_video.py): one new study, introduced with its source. Replaces
# STANCE_RULE there — these videos are about health and daily life, not about Europe.
JOURNAL_RULE = """
这条视频讲一项新发表的研究，只能用 known_facts 里的内容，不得补充研究里没有的数字、人群或结论。
视频号审核：敏感的是和性行为有关的字眼。标题、封面、口播都不提性行为、性关系、性生活、亲热、上床、
色情这类说法；“出轨”“吃醋”“情敌”可以用。研究涉及性行为的细节时，换成“出轨的次数”“和别人有了关系”这类说法，只讲情绪和关系上的结论。
第二句就交代来源：什么时候、发表在哪本期刊（用中文译名，例如《美国医学会杂志》；没有通行译名就意译并说明是期刊）、
研究了哪些人、多少人（known_facts 里有才说）。不要念 DOI、网址或作者全名。
接着讲清楚：研究发现了什么，和大家通常以为的哪里不一样，对普通人的日常意味着什么。
用一句话说明研究的局限（例如只是发现了关联、不等于因果，或只研究了某类人群），说一次就够，不要反复免责。
结尾的顺序是：局限一句 → 固定结束语；不要问观众问题（“你会……吗？”“评论区说说”这类都不要）。同一个意思（例如“还不知道是什么”）全片只说一次。
默认不给观众提建议（“下次不妨多说两句”“建议大家……”这类都不要）；只有研究直接涉及健康或安全、不提醒观众可能吃亏时，才加一句提醒。
少说废话：每一句都要带新信息。不要“结果挺有意思”“这是……的研究”“也就是说”这类过渡和铺垫，不要换个说法把结论再说一遍；
研究细节只留理解结论必须的（人数、怎么测），次要发现和“没发现有关”的结果不讲。
研究对象是大家平时吃的、用的东西时，要说清平时怎么吃（用）、在什么情况下才出问题（known_facts 里有才说），
不要让观众以为它本身就有害。
不给具体的用药、剂量或治疗建议；涉及健康决定时最多说一句“具体情况请咨询医生”。
说大白话：能不用专业名词和英文缩写就不用；躲不开的，第一次出现时用一句话解释（例如“DHA，也就是鱼油里的一种成分”），
开场疑问句里不要出现专业名词。整篇口播要像跟朋友聊天：短句、口语，不要新闻标题式的压缩说法
（例如不要“热量涨近40%”“最大推手”“贡献18.5卡路里”这种）；全片只挑 2 到 3 个最有冲击力的数字，
其他地方用不带数字的说法，不要一句话里堆好几个数字。不要扯到欧洲或中国的对比，除非 known_facts 里有。
语气通俗、有好奇心，可以有反差感，但不夸大、不制造恐慌。
""".strip() + "\n" + TERRITORY_RULE

PAPER_SCENE_GUIDE = """
这条视频的特殊要求（优先于下面的“画面安排”）：
- paper：论文镜头，画面铺满这篇论文的首页。第 1 镜和第 2 镜都用 paper：
  第 1 镜对应开场疑问句，headline 原样写这句疑问句，不要缩短；
  第 2 镜对应介绍期刊和研究的那一句，headline 写论文的中文标题（不超过 16 个字）。
  第 1 镜要写 sd_prompt：开场 1 秒后会弹出这张图，要选全片最抓眼、一看就知道在讲什么的画面（一个具体的场景或物件的特写），不要抽象。
  第 2 镜不写 sd_prompt。
- 画面要丰富，不能一直是黑底大字：
  除了第 2 镜和最后一镜，每一镜都必须写 sd_prompt。illustration 的 sd_prompt 是整屏插图；其余镜头（statement、icon、list、
  compare、number、percent、bars）的 sd_prompt 是这一镜的背景画面，会压暗、缓慢推拉放在文字后面，所以要画和这句话直接相关的
  具体场景或物件（例如讲“吵架后冷战”就画“two coffee cups on opposite ends of a long table, evening light”），
  每一镜画面都不一样，不要重复同一个场景；同样不要画人脸特写和文字。
- 中间可以再用 1 到 2 个 paper 镜头（data 写 {{"mode": "scroll"}}）：讲研究怎么做的（多少人、跟了多久、怎么测）或者讲局限的那一句，
  画面是论文页缓慢滚动，headline 写一句不超过 12 个字的小标题（如“跟踪了12年”“只是关联，不是因果”）。不要连着用。
- illustration 全片 3 到 5 个，其余用动画镜头（number、bars、percent、list、statement、icon、compare）。
  插图优先用真实照片：每个 illustration 都写 photo_query——找真实照片用的英文关键词，2 到 5 个词，
  只写画面里看得见的物品、食物和场景（例如 "cup of coffee with milk"、"glass of red wine"、
  "supermarket coffee aisle"、"empty running track"），绝对不要写人物（不要 woman、man、people、person 这类词），
  也不要写抽象概念；sd_prompt 也照常写，找不到合适照片时用它画插画。
- scenes 的每一项多一个字段 photo_query（不是 illustration 就写空字符串）。
""".strip()


# AI news videos (ai_news.py; 2026-11-24): the journal pipeline,
# with a news page where the paper stands. The same plain-speech, no-filler, no-advice, no-question rules.
AINEWS_RULE = """
这条视频讲一条 AI 产业的最新大事，只能用 known_facts 里的内容，不得补充原文里没有的数字、日期、金额、排名或评价。
第二句就交代来源：什么时候、谁宣布或哪家媒体报道的（用中文说法，例如“OpenAI 官方博客”“IT之家报道”）。不要念网址。
接着用大白话讲清楚：谁做了什么、钱和规模有多大、和对手比怎么样、对整个行业意味着什么（known_facts 里有才说）。
公司名、产品名照原文写（OpenAI、英伟达、DeepSeek 这类）；专业名词能不用就不用，躲不开的第一次出现时用一句话解释。
原文明确说了的不确定之处（还没官宣、只是传闻、媒体援引知情人士）要用一句话交代清楚，说一次就够。
不吹捧、不唱衰，不用“炸裂”“颠覆”“王炸”这类夸张词；不给投资建议，不说股票该买该卖；不碰政治、选举、军事、国际关系。
少说废话：每一句都要带新信息，不要过渡铺垫，不要换个说法把结论再说一遍；不给观众提建议，不问观众问题。
结尾顺序：不确定的地方一句（没有就省）→ 固定结束语。
""".strip()


def build_ainews_voiceover_prompt(data: StoryboardInput, news: dict) -> str:
    """Voiceover for an AI news video: hook question, the source, what happened, what it means."""
    about = {"来源": news.get("source"), "发布日期": news.get("date"), "原标题": news.get("title_en"),
             "中文标题": news.get("title_zh"), "原文说明的限制": news.get("unknowns")}
    return f"""
你是抖音中文口播策划，账号会用大白话讲 AI 产业里刚发生的大事。
{AINEWS_RULE}
第一句必须是让人想听答案的疑问句，以“？”结尾，不超过 16 个字；opening_hook 就是这句，
full_voiceover 必须从 opening_hook 原样开始。最后一句固定为“{JOURNAL_ENDING}。”
known_facts 前面的编号（F1、F2…）只用来标注出处，口播里不要念出来。语言通俗，短句为主。

新闻信息：
{json.dumps(about, ensure_ascii=False, indent=2)}

known_facts：
{json.dumps(data.known_facts, ensure_ascii=False, indent=2)}

核心事实：{data.core_conclusion}
目标时长约 {data.target_duration} 秒。仅返回 JSON，不要 Markdown：
{{"opening_hook": "开场疑问句", "full_voiceover": "完整口播稿", "title": "视频标题",
 "cover_text": "不超过20字", "description": "发布简介（末尾注明来源和日期）", "hashtags": ["标签1", "标签2"]}}
""".strip()


def build_journal_voiceover_prompt(data: StoryboardInput, paper: dict) -> str:
    """Voiceover for a journal video: hook question, the source, the finding, what it means."""
    about = {
        "期刊": paper.get("journal"), "期刊中文名": paper.get("journal_zh"), "发表日期": paper.get("date"),
        "论文中文标题": paper.get("title_zh"), "研究设计": paper.get("study"), "局限": paper.get("limitations"),
    }
    return f"""
你是微信视频号中文口播策划，账号会讲新发表的、有点反常识的健康、人际和生活研究。
{JOURNAL_RULE}
第一句必须是有反差、让人想听答案的疑问句，以“？”结尾，3 秒左右能说完；opening_hook 就是这句，
full_voiceover 必须从 opening_hook 原样开始。最后一句固定为“{JOURNAL_ENDING}。”
known_facts 前面的编号（F1、F2…）只用来标注出处，口播里不要念出来。语言通俗，短句为主。

论文信息：
{json.dumps(about, ensure_ascii=False, indent=2)}

known_facts：
{json.dumps(data.known_facts, ensure_ascii=False, indent=2)}

核心结论：{data.core_conclusion}
目标时长约 {data.target_duration} 秒。仅返回 JSON，不要 Markdown：
{{"opening_hook": "开场疑问句", "full_voiceover": "完整口播稿", "title": "视频标题",
 "cover_text": "不超过20字", "description": "发布简介（末尾注明论文出处：期刊名和年份）", "hashtags": ["标签1", "标签2"]}}
""".strip()


def build_polish_prompt(voiceover: dict) -> str:
    """Make every sentence fluent spoken Chinese without touching facts or figures (2026-10-26)."""
    payload = {k: voiceover.get(k) for k in ("opening_hook", "full_voiceover", "title", "cover_text", "description", "hashtags")}
    return f"""
你是中文短视频口播稿的润色编辑。下面这份口播稿意思没问题，但有些句子不通顺：省了字、像新闻标题、像机器翻译，
或者前后句接不上。请逐句改成自然、完整、通顺的口语，像一个人对着朋友在讲：主谓宾齐全，
不要省略“这”“是”“的”“了”这类字，不要用书面腔和缩略说法。例如：
“你每天那杯咖啡越喝越胖，真怪糖吗？”要改成“你每天喝一杯咖啡却越来越胖，这真的怪糖吗？”；
“咖啡热量涨近40%”要改成“咖啡里的热量涨了将近40%”（数字原样保留）。

必须遵守：
- 不改事实，不增加也不删除任何数字，数字和单位原样保留；不加原稿里没有的内容；
- 第一句仍然是以“？”结尾的疑问句，opening_hook 必须和 full_voiceover 的第一句一字不差；
- 最后一句“{ending_of(voiceover)}。”原样保留；
- 总字数和原稿相差不超过 10%；
- title、cover_text、description 也一并改通顺（同样不改数字）。

原稿 JSON：
{json.dumps(payload, ensure_ascii=False)}

仅返回同样结构的 JSON（opening_hook, full_voiceover, title, cover_text, description, hashtags），不要 Markdown。
""".strip()


# Earlier reviews rewrote the whole script and cut or added lab details, while the part that
# matters most is whether the opening can be understood (2026-10-27).
# So the reviewers do not rewrite the script: they settle the opening question, may fix a
# few awkward sentences word for word, and the rest of the script stays exactly as written.
JOURNAL_REVIEW_GOAL = """
最重要的是开头那句疑问句：观众只听一遍，就要明白这条视频在问什么、和自己有什么关系，并且想听答案。
开头不能用“有些画面”“某些事情”“这种现象”这类说不清是什么的词，要把问的事说具体；
它问的必须是这项研究答得上的核心效果（观众最关心的那件事），不要换成论文里更细的子问题，子问题放在正文后面讲；
后面的正文要能接得上、答得上。开头和标题尽量只用一句话，不要两段式。
研究对象有观众熟悉的叫法（例如“见手青”）时，开头、标题和封面字都要直接写出这个名字，不能为了留悬念把它藏起来。
""".strip()

TOPIC_REVIEW_GOAL = """
最重要的是开头那句疑问句：观众只听一遍，就要明白这条视频在问什么，并且想听答案；不能用说不清是什么的模糊词；
后面的正文要能接得上、答得上。
""".strip()

_REVIEW_SCOPE = """
你们不重写整篇稿子，正文的内容和细节一律不动（不删、不加）。只做两件事：
1. 定下开头那句疑问句（opening_hook）：以“？”结尾，不超过 26 个字，3 秒左右能说完，不放原稿没有的数字；
   视频标题（title）和封面字（cover_text，不超过 20 字）跟着改成同样一听就懂的说法；
2. 最多挑 3 句明显不通顺或听不懂的句子，逐字给出“原句”和“改后”：原句必须从正文里一字不差地复制，
   改后只把这句说通顺，意思、数字和内容都不变。没有这样的句子就不要改。
""".strip()

_PROPOSAL_SHAPE = ('{"opening_hook": "新的开头疑问句", "title": "", "cover_text": "", '
                   '"fixes": [{"old": "正文里的原句", "new": "改后的句子"}]}')


def _script_payload(voiceover: dict) -> str:
    keys = ("opening_hook", "full_voiceover", "title", "cover_text")
    return json.dumps({k: voiceover.get(k) for k in keys}, ensure_ascii=False)


def build_review_prompt(voiceover: dict, facts: list[str], *, hook_rule: str, goal: str) -> str:
    """Round 1 of the script discussion (script_review.discuss): GPT proposes the opening."""
    return f"""
你是中文短视频口播稿的审稿编辑，代表一位普通观众：没学过医学、心理学，刷到视频只听一遍，不会回放。
另一个模型写了下面这份口播稿。

{goal}
开头的写法要求：
{hook_rule}

{_REVIEW_SCOPE}

先说清原来的开头哪里让人听不懂（以及你改的句子为什么不通顺），再给出你的方案。

事实材料（只用来核对开头问的是不是这项研究回答的问题）：
{json.dumps(facts, ensure_ascii=False, indent=1)}

原稿：
{_script_payload(voiceover)}

仅返回 JSON，不要 Markdown：
{{"problems": ["原开头的问题……", "……"], "proposal": {_PROPOSAL_SHAPE}}}
""".strip()


def build_second_opinion_prompt(original: dict, proposal: dict, facts: list[str], problems: list[str], *,
                                goal: str) -> str:
    """Round 2: another model judges GPT's proposed opening (and sentence fixes)."""
    return f"""
你是短视频口播稿的第二位审稿人。第一位审稿人（GPT）认为原稿的开头不够好，提了一个新开头，可能还改了几句不通顺的话。
请认真把关，不要客气：

{goal}

1. GPT 的新开头：普通人只听一遍，能不能马上明白在问什么？问的事具体吗？想听答案吗？
   是不是正好是这项研究回答的问题？接上原稿后面的正文顺不顺？不够好就直接给出你建议的开头和理由；
2. GPT 改的句子：是不是真的更通顺，意思、数字、内容有没有变；
3. 标题和封面字是不是一看就懂。
正文其余部分不在讨论范围内，不要提删减或补充内容的意见。最多 4 条意见；GPT 的方案确实好就返回空列表。

事实材料：
{json.dumps(facts, ensure_ascii=False, indent=1)}

GPT 说的原稿问题：
{json.dumps(problems, ensure_ascii=False, indent=1)}

原稿：
{_script_payload(original)}

GPT 的方案：
{json.dumps(proposal, ensure_ascii=False)}

仅返回 JSON，不要 Markdown：{{"problems": ["……"]}}
""".strip()


def build_review_reply_prompt(problems: list[str], reviewer: str) -> str:
    """Round 3: GPT answers the second reviewer (same Codex topic, so it remembers round 1)."""
    return f"""
第二位审稿人（{reviewer}）对你的方案提了下面这些意见：
{json.dumps(problems, ensure_ascii=False, indent=1)}

对每条意见：同意的就照着改；不同意的说明理由。范围和上次一样：

{_REVIEW_SCOPE}

仅返回 JSON，不要 Markdown：
{{"replies": ["第1条：同意/不同意，理由……", "……"], "proposal": {_PROPOSAL_SHAPE}}}
""".strip()


def build_length_fix_prompt(
    data: StoryboardInput, voiceover: dict, *, measured: float, target: int, rules: str = STANCE_RULE
) -> str:
    """Ask for the same script, longer or shorter, after its real spoken length was measured."""
    longer = measured < target
    chars = max(60, round(len(voiceover["full_voiceover"]) * target / max(measured, 1.0)))
    how = (
        "可以把已有事实讲透：说明它意味着什么、和什么相比，但不要堆砌重复的话，也不要加给观众的建议。"
        if longer
        else "删掉重复和铺垫，保留全部关键事实。"
    )
    return f"""
你是微信视频号中文口播编辑。下面这份口播配音后约 {measured:.0f} 秒，目标约 {target} 秒。
请{"扩写" if longer else "精简"}到约 {chars} 个汉字。开头疑问句和最后一句“{ending_of(voiceover)}。”原样保留；
只能使用 known_facts 里的事实，不得新增数字、新闻、调查、媒体报道或人物经历。{how}
{rules}

known_facts：
{json.dumps(data.known_facts, ensure_ascii=False, indent=2)}

原口播 JSON：
{json.dumps(voiceover, ensure_ascii=False)}

仅返回同样结构的 JSON（opening_hook, full_voiceover, title, cover_text, description, hashtags），不要 Markdown。
""".strip()

ILLUSTRATION_GUIDE = """
sd_prompt 给 Z-Image 绘图模型用：英文、逗号分隔、30 到 60 个词，写成一张纪录片/新闻插画式的画面：
场景和地点先写（具体国家城市，例如 Amsterdam canal street, Dutch supermarket），再写人物和动作
（侧面或背影、自然抓拍），再写构图（wide shot / medium shot / overhead shot）和光线。
画面必须清楚体现这一镜口播说的内容，不能和口播矛盾。不要出现任何文字、字母、数字、Logo、钞票、票据、手机屏幕。
不要写画风（画风统一写在 visual_style）。
""".strip()


def build_motion_storyboard_prompt(data: StoryboardInput, voiceover: dict, *, scene_target: int, extra: str = "") -> str:
    icons = ", ".join(ICONS)
    return f"""
你是短视频的动画分镜师。这条视频用“动画信息图 + 插画”来表现：数据、对比、要点用动画图表，
场景和人物用插画。把完整口播按顺序切成约 {scene_target} 个镜头，每镜 1 句或半句（约 3 到 6 秒），
不要在数字、否定或因果的关键处切开一句话。所有镜头的 voice_text 按顺序拼接必须一字不差地等于完整口播。

{SCENE_TYPES_GUIDE}
{extra}

画面安排：
- 插画（hook + illustration）约占 35% 到 45%，其余用动画镜头；相邻两镜不要用同一种 type，
  也不要连续三镜都是插画；同一种动画 type 全片最多用 3 次。
- 口播讲到数字时优先用 number / percent / bars / compare / map；讲建议、原因、做法时用 list 或 icon；
  讲观点、反差时用 statement。
- headline 是画面上的短标题，不超过 12 个汉字，提炼重点，不照抄口播；illustration 可以为空字符串。
- icon 只能从这些名字里选（不需要就写空字符串）：{icons}

{ILLUSTRATION_GUIDE}

比例：{data.aspect_ratio}
完整口播：{voiceover["full_voiceover"]}
可用事实（带编号）：
{json.dumps(data.known_facts, ensure_ascii=False, indent=2)}

仅返回 JSON 对象，不要 Markdown，JSON 要紧凑：
{{
  "visual_style": "全片统一的英文插画风格，例如 editorial news illustration, soft cinematic light, muted colors, detailed",
  "cover_scene": 最适合做封面的插画镜头编号（必须是 hook 或 illustration；标题会横写在画面正中间），
  "scenes": [{{"scene_id": 1, "voice_text": "...", "type": "hook", "headline": "...", "text": "", "icon": "",
              "sd_prompt": "...", "data": {{}}, "source": "", "fact_ids": []}}]
}}
scene_id 从 1 连续递增；最后一镜 type 为 ending。
""".strip()
