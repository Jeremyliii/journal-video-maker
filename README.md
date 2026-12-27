# 期刊论文讲解短视频流水线（MoneyPrinterTurbo 分支）

> 姊妹项目：欧洲历史地图推演长视频 → [history-map-videos](https://github.com/Jeremyliii/history-map-videos)

本仓库是开源项目 [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)（MIT 许可，作者 harry0703）的一个分支。
上游的全部功能和文档都保留在本页下半部分；这一节只说明分支新增的内容。

**English summary.** A fork of MoneyPrinterTurbo that runs an unattended pipeline for short explainer videos about
journal papers: it picks a paper, writes the script with LLMs (the opening line and title are written and read-tested
on their own), voices it with Edge TTS and checks the voice for misread characters and wrong word splits, renders a
"read the paper with me" video (the paper's first page, highlighted passages and figures, optional 3D shots) with
HyperFrames, runs visual, fact and final reviews, makes an English version, and queues the videos for Douyin, WeChat
Channels, TikTok and YouTube Shorts with daily timers. Everything is configured in `config.toml` under `[auto_video]`.
Auto-posting is off by default; read the notes on risk below before enabling it.

## 流水线现在是怎样的

一条视频从选题到发布，按顺序经过下面几步（括号里是主要代码文件，都在 `app/services/` 下）：

1. **选论文**（`journal_video.py`、`academic.py`）
   - 每天早上从 ScienceDaily、OpenAlex 期刊列表（情感关系、男女差异、原生家庭、社会、大刊“炸裂结论”、对立话题等几组期刊）和被引多的经典论文里找候选，LLM 按“大问题、反常识、一句话说得清”排出 10 条，通过 ntfy 发给手机。
   - 回复序号就做那一条，不回复到点自动做第一条；“期刊 <链接>”可以指定一篇论文。
   - “论文带读”风格要能拿到免费 PDF：拿不到会换一篇能做的，实在不行退回经典风格。
2. **写稿**（`academic.py`、`opening.py`、`motion_video.py`、`script_review.py`、`fact_check.py`）
   - 第一句是一个坚定的断言，第二句往深讲一步，第三句才交代谁、在哪个期刊发的，结尾问观众下期想看什么。
   - 开头和标题单独“打磨”：一次写 8 句，交给另一个模型“盲读”打分（能不能一遍听懂、像不像人话、有没有吸引力），挑最好的；整篇稿子也逐句盲读，听不懂的句子会被改写。
   - 写稿模型可选 Gemini（网页或 CLI）、Claude CLI 或 DeepSeek；GPT（Codex CLI）和 Claude 讨论稿子，只改开头和个别句子。
   - 稿子里的数字必须能在论文事实或维基百科里找到；涉及香港、台湾、澳门、西藏的国家计数和图表会被改写或换掉。
3. **配音**（`motion_video.py`、`pronounce.py`、`voice.py`）
   - 用 Edge TTS（可男女声轮换）。读错过的多音字先换成只有一个读音的同音字（降 → 匠），字幕仍显示原字。
   - whisper.cpp 回听：多音字被读成别的读音就换字重配。“得”的读音由 LLM 判断后替换。
   - 断词检查：配音的词边界和 jieba 词典、PaddleSpeech 韵律预测（`scripts/rhy_predict.py`）对比，把“能猜 | 对它”这类断错的地方先插零宽断点，不行就换个说法重配。
   - 停顿处理：压缩逗号、句号的停顿，开头那句断言整句一口气读，只在逗号处留约 0.3 秒（`journal_opening_comma_pause`），开头后留一小段停顿；日期读成“今年 11 月”。
4. **画面**（`hyperframes_video.py`、`academic.py`、`paper_figures.py`、`authors.py`、`voxel_shots.py`）
   - “论文带读”：第一帧是论文首页和作者照片，中间镜头显示与口播对应的论文原句，用黄色高亮；PDF 里的图也会切出来轮流展示。
   - 作者照片在作者单位网站上找，再让模型确认是本人的单人照片（`scripts/author_photo.mjs`）。
   - 可选三维动画镜头：方块小人或低多边形真人（three.js，`voxel/`）按口播演出来；渲染后抽帧检查（没瞳孔、穿模等），不合格的镜头换回普通画面。
   - 用 HyperFrames（HTML + GSAP）渲染，失败时退回 Remotion；字幕按语义断句。
5. **审查关卡**（`motion_video.py`、`douyin.py`、`english_version.py`）
   - 渲染前终审：GPT（不可用时 Claude）对照配音的断词再读一遍终稿，安全的修改直接改，严重问题不让发布。
   - 成片视觉检查：每个镜头抽一帧给 Claude 看；有问题的视频不进发布队列。
   - 发布前检查：风格、配音、领土表述、重复选题等。没过的视频由 `repair.py` 自动修好再排队，修不好就换一篇做，保证到点有视频发。
6. **英文版与自动发布**（`english_version.py`、`douyin.py`、`weixin.py`、`tiktok.py`、`youtube.py`、`watchdog.py`）
   - 每期中文视频另做一条英文配音和字幕的版本。
   - 中文版排进抖音和视频号队列，英文版排进 TikTok 和 YouTube Shorts 队列；定时器每天按时各发一条（时间见 `deploy/*.timer`）。
   - 发布用 Playwright 驱动已登录的浏览器（`scripts/*_browser.py`）。发完会查审核状态，并在评论区发一条提问。
   - `watchdog.py` 每小时检查一次：空着的发布时间补上视频，登录失效时通知一次。

另外还有：AI 新闻短视频（`ai_news.py`，同一套流水线，第一帧是新闻网页截图）、视频摘要（发一个视频链接，返回文字摘要，`video_digest.py`）、不可猜测路径的下载页（`deploy/share_server.py`）。

## 环境要求

必需：

- Python 3.11 虚拟环境（`python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt`，或用 `uv sync`）
- ffmpeg
- Node.js 18+（HyperFrames 通过 `npx hyperframes` 运行；用 Remotion 时在 `remotion/` 里执行 `npm install`）
- 至少一个能写稿的模型：Claude CLI（`~/.local/bin/claude`）、Codex CLI 的只读包装（`~/.local/bin/codex-ro`，需自备）、Gemini 或 DeepSeek API Key

可选：

- whisper.cpp：配音回听和视频摘要转写；yt-dlp：视频摘要下载
- PyMuPDF（`pip install pymupdf`，论文带读风格需要）：切论文插图；tesseract：定位论文页面截图上的文字
- PaddleSpeech 韵律模型：单独的虚拟环境 `~/tools/rhy-venv`（paddlepaddle 2.6 + paddlenlp 2.6），模型 `rhy_frontend.zip` 放在 `~/models/rhy/`，用法见 `scripts/rhy_predict.py`
- 三维镜头：在 `voxel/` 里执行 `npm install three@0.170 playwright-core`，并 `npx playwright install chromium`。低多边形真人（`voxel_rig = true`）还需要 [Quaternius](https://quaternius.com) 的免费 CC0 素材（Universal Animation Library 1/2、Universal Base Characters、Ultimate Modular Men/Women），按 `voxel/rig/ext/hrig.js` 里的路径放到 `voxel/rig/assets/`、`voxel/rig/people/`、`voxel/rig/hpeople/`；素材体积大，没有放进仓库。`voxel/rig/ext/retargeting.js` 来自 [upf-gti/retargeting-threejs](https://github.com/upf-gti/retargeting-threejs)（Apache-2.0，许可证见同目录 `retargeting.LICENSE`）
- Z-Image（通过 stable-diffusion.cpp 的 `sd-cli`）：插图和背景图
- 本地模型（llama.cpp 的 `llama-server`，见 `deploy/local-llm.service`）：免费润色
- 单独的 Playwright 虚拟环境 `~/tools/browser-venv`（`pip install playwright && playwright install chromium`）：自动发布和登录检查需要。YouTube 和 Gemini 网页通过一个开着 CDP（127.0.0.1:9222）的 Chrome 操作，需要你自己在里面登录

## 配置

复制 `config.example.toml` 为 `config.toml`（已在 `.gitignore` 中，不要提交），然后填写 `[auto_video]`。常用的键：

| 键 | 作用 |
| --- | --- |
| `renderer` / `motion_engine` | `renderer = "remotion"` 启用讲解流程；`motion_engine = "hyperframes"` 用 HyperFrames 渲染 |
| `journal_style` | `"academic"` = 论文带读风格 |
| `writer` / `claude_first` / `claude_model` | 谁来写稿（Gemini、Claude 或 DeepSeek） |
| `opening_workshop` / `gpt_script_review` / `gpt_final_review` / `final_look` | 开头打磨与盲读、稿子讨论、渲染前终审、成片视觉检查 |
| `fact_check` / `wikipedia_user_agent` | 事实核查，以及访问维基百科时附带的联系方式 |
| `journal_voice_*` / `journal_male_voice_*` / `journal_voice_ab` | 配音的声音、语速，男女声轮换 |
| `journal_opening_rate` / `journal_opening_comma_pause` / `journal_hook_pause` / `journal_voice_pauses` | 开头语速、开头逗号停顿、开头后的停顿、各声音保留的句号/逗号停顿 |
| `voxel_shots` / `voxel_rig` | 三维动画镜头、低多边形真人 |
| `journal_per_day` / `journal_propose_count` / `journal_choose_by` / `journal_evergreen` | 每天几条、早上列表几条、选题截止时间、是否加入经典论文 |
| `journal_closing_lines` / `journal_closing_lines_en` | 结尾那句话的几种说法 |
| `journal_bgm` / `journal_bgm_volume` / `journal_bgm_credit` | 背景音乐与署名 |
| `english_version` / `english_voice_name` / `english_female_voice_name` | 英文版及其配音 |
| `ntfy_server` / `ntfy_topic` | 接单和推送用的 ntfy 服务器与主题。主题名相当于密码，请用不易猜到的名字 |
| `share_base_url` / `share_dir` / `share_note` | 下载链接的对外地址、目录和附注 |
| `douyin_auto_post` / `weixin_auto_post` / `tiktok_auto_post` / `youtube_auto_post` | 各平台自动发布（抖音和 TikTok 默认关闭；视频号、YouTube 跟随它们） |
| `douyin_declare_ai` / `tiktok_ai_label` | AI 生成内容声明 |
| `zimage_*`、`whisper_*`、`yt_dlp` | 各外部工具和模型文件的路径 |

完整列表和默认值见 `config.example.toml` 的 `[auto_video]` 一节。DeepSeek、Gemini 等 API Key 仍填在 `[app]` 里。

## 运行

```bash
.venv/bin/python auto_video.py notify-test      # 测试 ntfy 是否连通
.venv/bin/python auto_video.py listen           # 监听主题并制作视频（常驻）
.venv/bin/python -m app.services.journal_video --propose   # 发送今天的选题列表
.venv/bin/python -m app.services.journal_video --daily     # 把今天的期刊视频排进队列
.venv/bin/python -m app.services.douyin --post-next        # 发布抖音队列里最早的一条（需先开启并登录）
.venv/bin/python -m app.services.weixin --post-next        # 视频号，同上
.venv/bin/python -m app.services.tiktok --post-next        # TikTok（英文版）
.venv/bin/python -m app.services.youtube --post-next       # YouTube Shorts（英文版）
.venv/bin/python -m app.services.watchdog                  # 检查发布队列和登录状态
.venv/bin/python scripts/revoice.py <任务id>               # 改稿后重新配音、重新渲染
.venv/bin/python -X utf8 -m pytest -q test/services/       # 单元测试
```

在 ntfy 主题里发“期刊”（可加方向或论文链接）下单，发“状态”看进度，发“抖音登录”“TikTok登录”“视频号登录”取得登录二维码。
长期运行请用 `deploy/` 里的 systemd 服务和定时器（监听、早间选题、每日排队、各平台发布、发布后检查、每小时巡检），安装前先按 `deploy/README.md` 修改用户名、路径和地址。

## Notes / 风险

- 自动发布是用已登录的浏览器操作抖音创作者中心、视频号助手、TikTok 和 YouTube Studio 网页，不是官方接口，可能违反这些平台的服务条款，账号有被限制或封禁的风险。默认关闭，是否开启由使用者自行判断并承担后果。
- 遇到滑块、验证码等人工验证时，程序只会通知，不会也不应该绕过；登录只能由账号持有人扫码完成。
- 成片的文案、配音和配图都由 AI 生成，发布时应按平台要求标注为 AI 生成内容（`tiktok_ai_label` 默认开启；`douyin_declare_ai` 默认关闭，建议按当地规定开启）。
- 事实核查和多模型审稿能减少错误，但不能保证无误。发布前请人工核对论文原文。
- 视频是对研究的通俗概括，不构成医疗、心理或其他专业建议。
- 登录状态保存在 `~/.config/mpt-douyin/profile`、`~/.config/mpt-weixin/profile` 和 `~/.config/mpt-tiktok/profile`（`scripts/weixin_pc_cookies.py` 可以从本机已登录的电脑版微信导入视频号助手的登录），`config.toml`、`storage/` 和浏览器资料目录都不要提交到仓库。
- 背景音乐、字体和论文页面截图各有版权或许可要求，公开发布前请自行确认。

---

以下为上游 MoneyPrinterTurbo 的原始说明。

<div align="center">

# MoneyPrinterTurbo 💸

### 一站式 AI 短视频生成工具

只需提供视频<b>主题</b>或<b>关键词</b>，即可自动生成视频脚本、匹配素材、生成字幕和背景音乐，并合成高清短视频。

[![Version](https://img.shields.io/github/v/release/harry0703/MoneyPrinterTurbo?color=blue&label=version)](https://github.com/harry0703/MoneyPrinterTurbo/releases)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg)](https://github.com/harry0703/MoneyPrinterTurbo/releases/latest)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Downloads](https://img.shields.io/github/downloads/harry0703/MoneyPrinterTurbo/total)](https://github.com/harry0703/MoneyPrinterTurbo/releases/latest)

<a href="https://trendshift.io/repositories/8731" target="_blank"><img src="https://trendshift.io/api/badge/repositories/8731" alt="harry0703%2FMoneyPrinterTurbo | Trendshift" style="width: 250px; height: 55px;" width="250" height="55"/></a>
<a href="https://www.star-history.com/harry0703/moneyprinterturbo"><img src="https://api.star-history.com/badge?repo=harry0703/MoneyPrinterTurbo" alt="Star History Rank" style="height: 55px;" height="55"/></a>

简体中文 | [English](README-en.md) | [版本发布](https://github.com/harry0703/MoneyPrinterTurbo/releases) | [问题反馈](https://github.com/harry0703/MoneyPrinterTurbo/issues)

</div>

## 界面预览 🖥️

<h4 align="center">WebUI</h4>

![](docs/webui.jpg)

<h4 align="center">API</h4>

![](docs/api.jpg)

## 特别感谢 ❤️

<div align="center">
  <a href="https://platform.kimi.com/?aff=MoneyPrinterTurbo" target="_blank"><img src="https://gcdn.moonshot.cn/growth-cdn/sponsor/kimi-zh.png" alt="Kimi 赞助 MoneyPrinterTurbo" width="100%"></a>
</div>

感谢 [Kimi](https://platform.kimi.com/?aff=MoneyPrinterTurbo) 赞助本项目！[Kimi K3](https://www.kimi.com/blog/kimi-k3?aff=MoneyPrinterTurbo) 是 Moonshot AI 迄今能力最强的模型，也是全球首个开源 3T 级模型，拥有原生视觉能力与 100 万 Token 上下文，在知识工作、推理和长周期任务中展现前沿性能。在 MoneyPrinterTurbo 中，K3 能直接驱动视频创作，不仅撰写视频文案，还会提炼素材搜索关键词、决定成片画面；对内容理解越准确，匹配到的素材就越贴题。

**MoneyPrinterTurbo 已接入 Kimi。前往 Kimi 开放平台（[中文站](https://platform.kimi.com/?aff=MoneyPrinterTurbo)｜[Global](https://platform.kimi.ai/?aff=MoneyPrinterTurbo)）体验 API，或了解 [Kimi Code 订阅](https://www.kimi.com/code?aff=MoneyPrinterTurbo)。**
<br>

<table align="center">
  <tr>
    <td align="center" width="120">
      <a href="https://www.volcengine.com/activity/ai618?utm_campaign=hw&utm_content=hw&utm_medium=devrel_tool_web&utm_source=OWO&utm_term=MoneyPrinterTurbo"><img src="docs/sponsors/volcengine-logo.svg" alt="火山引擎" height="32"></a><br>
      <a href="https://www.volcengine.com/activity/ai618?utm_campaign=hw&utm_content=hw&utm_medium=devrel_tool_web&utm_source=OWO&utm_term=MoneyPrinterTurbo"><strong>火山引擎</strong></a>
    </td>
    <td align="left">
      感谢字节火山引擎赞助本项目！ <strong>【专属活动优惠】</strong>19元Tokens包！享字节自研豆包模型+满血版开源 SOTA模型，覆盖文本、VLM、图像生成，全模态一站配齐：Seed-2.1、Seedream-5.0、GLM-5.2、DeepSeek、Qwen等。不止编程，更能解决 Agent 复杂长程任务 --&gt; <a href="https://www.volcengine.com/activity/ai618?utm_campaign=hw&utm_content=hw&utm_medium=devrel_tool_web&utm_source=OWO&utm_term=MoneyPrinterTurbo">注册即领2500万Tokens，立即前往</a>
    </td>
  </tr>
  <tr>
    <td align="center" width="120">
      <a href="https://www.ccsub.net/register?ref=VCVDAWWY"><img src="docs/sponsors/ccsub-logo.png" alt="CCSub" height="36"></a><br>
      <a href="https://www.ccsub.net/register?ref=VCVDAWWY"><strong>CCSub</strong></a>
    </td>
    <td align="left">
      感谢 <a href="https://www.ccsub.net/register?ref=VCVDAWWY">CCSub</a> 赞助本项目！CCSub 是稳定、实惠的 AI API 中转平台，是 Claude Code 官方订阅的超强平替。一个 API Key 即可调用 Claude Opus 4.8、Sonnet 4.6、Haiku 4.5、GPT-5、Gemini 等模型，价格约为官方直连的 1/3，全球直连无需梯子。兼容 Claude Code、Codex、Cursor、Cline、Continue、Windsurf 等所有主流 AI 编程工具。前往 <a href="https://www.ccsub.net/register?ref=VCVDAWWY">www.ccsub.net</a> 注册即送 $5 体验额度。
    </td>
  </tr>
  <tr>
    <td align="center" width="120">
      <a href="https://cubence.com/signup?code=SCE1CJPE&source=mpt"><img src="docs/sponsors/cubence-logo.png" alt="Cubence" height="40"></a><br>
      <a href="https://cubence.com/signup?code=SCE1CJPE&source=mpt"><strong>Cubence</strong></a>
    </td>
    <td align="left">
      感谢 <a href="https://cubence.com/signup?code=SCE1CJPE&source=mpt">Cubence</a> 对本项目的支持。Cubence 是一家专注于 AI 模型 API 接入服务的平台，致力于为开发者和团队提供稳定、便捷的模型调用体验。自 2025 年 9 月上线以来，Cubence 已支持 Claude Code、Codex、Gemini 等多种 AI 模型与开发工具相关的 API 接入场景，适合需要统一管理和调用多模型能力的用户使用。Cubence 为本开源项目用户提供了专属优惠码：<a href="https://cubence.com/signup?code=SCE1CJPE&source=mpt"><code>MPT</code></a>。首次购买时使用该优惠码，<a href="https://cubence.com/signup?code=SCE1CJPE&source=mpt">可享受 9 折优惠</a>。
    </td>
  </tr>
  <tr>
    <td align="center" width="120">
      <a href="https://www.quya.org/?promo=AFF1"><img src="docs/sponsors/0029-logo.jpg" alt="0029 云桥" height="56"></a><br>
      <a href="https://www.quya.org/?promo=AFF1"><strong>0029 云桥</strong></a>
    </td>
    <td align="left">
      感谢 <a href="https://www.quya.org/?promo=AFF1">0029.org 云桥</a> 赞助本项目！0029.org 云桥是一个集成了 Claude Code、Codex 以及 Gemini 最新模型的一站式中转平台，为你提供稳定、高效且高性价比的 AI 中转服务。本站提供灵活的包月套餐/按量计费计划，国内直连，无需魔法，极速响应。支持个人和企业接入，价格最低为官方 0.12 折。<a href="https://www.quya.org/?promo=AFF1">立即访问</a>。
    </td>
  </tr>
  <tr>
    <td align="center" width="120">
      <a href="https://ergouapi.com/r/gh-moneyprinterturbo"><img src="docs/sponsors/ergou-api-logo.png" alt="二狗 API" height="56"></a><br>
      <a href="https://ergouapi.com/r/gh-moneyprinterturbo"><strong>二狗 API</strong></a>
    </td>
    <td align="left">
      感谢 <a href="https://ergouapi.com/r/gh-moneyprinterturbo">二狗 API</a> 赞助本项目！接入二狗，稳如老狗。二狗 API 中转站，全站 0.1x~0.2x 超低倍率，提供 Claude / GPT / Gemini 等多个国内外 100% 纯血大模型接口。顶级 IPLC 线路 + 住宅双 ISP 冗余，确保全国范围稳定低延迟访问。欢迎各位开发者、工作室 <a href="https://ergouapi.com/r/gh-moneyprinterturbo">注册使用</a>。
    </td>
  </tr>
  <tr>
    <td align="center" width="120">
      <a href="https://reccloud.cn"><img src="docs/sponsors/reccloud-logo.svg" alt="录咖" height="36"></a><br>
      <a href="https://reccloud.cn"><strong>录咖 AI</strong></a>
    </td>
    <td align="left">
      由于该项目的 <strong>部署</strong> 和 <strong>使用</strong>，对于一些小白用户来说，还是 <strong>有一定的门槛</strong>，在此特别感谢 <a href="https://reccloud.cn">录咖（AI智能 多媒体服务平台）</a> 网站基于该项目，提供的免费 <code>AI视频生成器</code> 服务，可以不用部署，直接在线使用，非常方便。
    </td>
  </tr>
  <tr>
    <td align="center" width="120">
      <a href="https://picwish.cn"><img src="docs/sponsors/picwish-logo.svg" alt="佐糖" height="36"></a><br>
      <a href="https://picwish.cn"><strong>佐糖</strong></a>
    </td>
    <td align="left">
      感谢 <a href="https://picwish.cn">佐糖</a> 对该项目的支持和赞助，使得该项目能够持续的更新和维护。佐糖专注于<strong>图像处理领域</strong>，提供丰富的<strong>图像处理工具</strong>，将复杂操作极致简化，真正实现让图像处理更简单。
    </td>
  </tr>
</table>

## 功能特性 🎯

### AI 分镜配图模式

新增适合微信视频号的审批式工作流：粗略文案生成结构化分镜，逐镜头生成
AI 图片，支持脚本编辑、单图重做和本地图片替换，再复用原有 TTS、字幕、
背景音乐与视频合成能力输出竖屏视频、封面和 `publish.json`。原有在线和
本地素材模式保持不变。配置、WebUI 与 API 用法见
[AI 分镜配图模式文档](docs/storyboard-image-workflow.md)。

- [x] 提供 **AI Agent**、**WebUI**、**API** 和 **CLI** 四种使用方式，代码按控制器、服务和模型等职责分层
- [x] 支持 **AI 自动生成视频脚本**，也可以使用自定义脚本
- [x] 支持多种 **高清视频** 尺寸
  - [x] 竖屏 9:16，`1080x1920`
  - [x] 横屏 16:9，`1920x1080`
- [x] 支持 **批量视频生成**，可以一次生成多个视频，然后选择一个最满意的
- [x] 支持 **视频片段时长** 设置，方便调节素材切换频率
- [x] 支持 **多语言视频脚本** 生成
- [x] 支持 **Edge TTS**、**Azure Speech**、**SiliconFlow**、**Google Gemini**、**小米 MiMo**、**ElevenLabs** 和 **Chatterbox** 语音合成，可实时试听
- [x] 支持 **字幕生成**，可调整字体、位置、颜色、大小、描边和背景样式
- [x] 支持 **背景音乐**，可随机选择或使用指定音乐，并调整音量
- [x] 支持使用自己的 **本地素材**，也可从 **Pexels**、**Pixabay** 和 **Coverr** 获取可免费使用的高清素材
- [x] 支持 **Kimi / Moonshot AI**、**OpenAI**、**Google Gemini**、**DeepSeek**、**阿里云通义千问**、**Microsoft Azure OpenAI**、**火山引擎方舟**、**xAI Grok**、**MiniMax**、**小米 MiMo** 等主流模型服务，并兼容 **Cloudflare AI Gateway**、**魔搭 ModelScope**、**AIHubMix**、**AIML API**、**EvoLink**、**Ollama**、**OneAPI**、**LiteLLM**、**Groq**、**Pollinations AI** 等统一网关、聚合平台和本地运行环境
- [x] 支持一键 **跨平台发布**，生成完成后可自动上传至 **TikTok**、**Instagram** 和 **YouTube Shorts**

## 作品展示 🎬

以下示例均由 MoneyPrinterTurbo 实际生成。

### 竖屏 9:16

<table width="100%">
<tr>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=03-zh-portrait-city-morning.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/03-zh-portrait-city-morning.jpg" width="180" alt="城市醒来的时刻"></a><br><strong>城市醒来的时刻</strong><br>中文 · 14 秒</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=05-zh-portrait-clean-energy.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/05-zh-portrait-clean-energy.jpg" width="180" alt="清洁能源的未来"></a><br><strong>清洁能源的未来</strong><br>中文 · 24 秒</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=07-zh-portrait-space-exploration.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/07-zh-portrait-space-exploration.jpg" width="180" alt="为什么我们仍要探索太空"></a><br><strong>为什么我们仍要探索太空</strong><br>中文 · 27 秒</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=17-zh-portrait-seed-journey.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/17-zh-portrait-seed-journey.jpg" width="180" alt="一粒种子的旅程"></a><br><strong>一粒种子的旅程</strong><br>中文 · 44 秒</td>
</tr>
<tr>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=09-en-portrait-future-robotics.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/09-en-portrait-future-robotics.jpg" width="180" alt="The Future of Everyday Robotics"></a><br><strong>The Future of Everyday Robotics</strong><br>English · 21 sec</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=11-en-portrait-small-habits.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/11-en-portrait-small-habits.jpg" width="180" alt="Small Habits, Lasting Change"></a><br><strong>Small Habits, Lasting Change</strong><br>English · 19 sec</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=13-en-portrait-creative-work.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/13-en-portrait-creative-work.jpg" width="180" alt="Making Space for Creative Work"></a><br><strong>Making Space for Creative Work</strong><br>English · 20 sec</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=15-en-portrait-coffee-science.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/15-en-portrait-coffee-science.jpg" width="180" alt="The Science Inside Coffee"></a><br><strong>The Science Inside Coffee</strong><br>English · 23 sec</td>
</tr>
</table>

### 横屏 16:9

<table width="100%">
<tr>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=02-zh-landscape-deep-ocean.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/02-zh-landscape-deep-ocean.jpg" width="280" alt="深海里的微光"></a><br><strong>深海里的微光</strong><br>中文 · 23 秒</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=04-zh-landscape-reading-power.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/04-zh-landscape-reading-power.jpg" width="280" alt="阅读如何塑造我们"></a><br><strong>阅读如何塑造我们</strong><br>中文 · 23 秒</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=06-zh-landscape-pour-over-coffee.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/06-zh-landscape-pour-over-coffee.jpg" width="280" alt="一杯手冲咖啡的细节"></a><br><strong>一杯手冲咖啡的细节</strong><br>中文 · 23 秒</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=08-zh-landscape-spring-journey.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/08-zh-landscape-spring-journey.jpg" width="280" alt="春天适合出发"></a><br><strong>春天适合出发</strong><br>中文 · 14 秒</td>
</tr>
<tr>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=10-en-landscape-ocean-conservation.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/10-en-landscape-ocean-conservation.jpg" width="280" alt="Why Ocean Conservation Matters"></a><br><strong>Why Ocean Conservation Matters</strong><br>English · 25 sec</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=14-en-landscape-sustainable-cities.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/14-en-landscape-sustainable-cities.jpg" width="280" alt="Designing More Sustainable Cities"></a><br><strong>Designing More Sustainable Cities</strong><br>English · 27 sec</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=16-en-landscape-mountain-perspective.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/16-en-landscape-mountain-perspective.jpg" width="280" alt="What Mountains Teach Us"></a><br><strong>What Mountains Teach Us</strong><br>English · 18 sec</td>
<td align="center" width="25%"><a href="https://harry0703.github.io/mpt-assets/?video=18-en-landscape-history-of-flight.mp4"><img src="https://github.com/harry0703/mpt-assets/releases/download/assets/18-en-landscape-history-of-flight.jpg" width="280" alt="A Brief History of Human Flight"></a><br><strong>A Brief History of Human Flight</strong><br>English · 59 sec</td>
</tr>
</table>

## 配置要求 📦

- 建议系统：Windows 10、macOS 11.0 或更高版本，以及主流 Linux 发行版
- 本地部署需要 Python 3.11 或更高版本，推荐使用 Python 3.11
- GPU 不是必需项，但如果你希望本地转录、更快的视频处理或更顺畅的批量生成体验，建议使用带显存的独立显卡

| 项目 | 最低配置 | 推荐配置        | 理想配置        |
| ---- | -------- | --------------- | --------------- |
| CPU  | 4 核     | 6 到 8 核       | 8 核及以上      |
| RAM  | 4 GB     | 8 GB            | 16 GB 及以上    |
| GPU  | 非必须   | 4 GB 显存及以上 | 8 GB 显存及以上 |

- 如果你主要依赖云端 LLM、云端 TTS 和在线素材源，CPU 与内存比 GPU 更重要
- 如果你启用 `faster-whisper`、批量生成或更重的本地处理链路，GPU 会明显提升速度

## 快速开始 🚀

### 推荐使用方式

- 不想手动安装和配置：直接使用 AI Agent 生成视频
- Windows 用户优先使用一键启动包，适合快速体验
- macOS / Linux 用户优先使用 `uv` 进行本地部署
- 想要隔离运行环境：优先使用 Docker 部署

### 使用 AI Agent 生成视频

如果你的 AI Agent 支持读取 Skill 文档并操作本地终端，可以直接发送下面这段话。Agent 会自动完成安装、配置和视频生成；只有缺少必要的 API Key 时才会向你询问，完成后会返回生成的视频文件路径。目前支持 macOS 和 Windows。

```text
使用这个 Skill：https://raw.githubusercontent.com/harry0703/MoneyPrinterTurbo/main/docs/skill/SKILL.md
帮我生成一个主题为“人工智能如何改变普通人的日常生活”的视频。
```

### 在 Google Colab 中运行

免去本地环境配置，点击直接在 Google Colab 中快速体验 MoneyPrinterTurbo

[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/harry0703/MoneyPrinterTurbo/blob/main/docs/MoneyPrinterTurbo.ipynb)

### Windows 一键启动包

下载一键启动包，解压直接使用（路径不要有 **中文**、**特殊字符**、**空格**）

- GitHub Releases：https://github.com/harry0703/MoneyPrinterTurbo/releases/latest

下载后，建议先**双击执行** `update.bat` 更新到**最新代码**，然后双击 `start.bat` 启动

启动后，会自动打开浏览器（如果打开是空白，建议换成 **Chrome** 或者 **Edge** 打开）

## 安装部署 📥

### 前提条件

- 本地部署需要 Python 3.11 或更高版本
- Windows 用户建议避免使用包含中文、特殊字符或空格的项目路径

#### ① 克隆代码

```shell
git clone https://github.com/harry0703/MoneyPrinterTurbo.git
```

#### ② 配置项目（可选）

首次启动时，项目会根据 `config.example.toml` 自动创建 `config.toml`。大模型 Provider、素材来源和相关 API Key 可以直接在 WebUI 的基础设置中配置。

### Docker 部署 🐳

#### ① 启动 Docker

如果未安装 Docker，请先安装 https://www.docker.com/products/docker-desktop/

Windows 用户可以参考微软的文档：

1. https://learn.microsoft.com/zh-cn/windows/wsl/install
2. https://learn.microsoft.com/zh-cn/windows/wsl/tutorials/wsl-containers

```shell
cd MoneyPrinterTurbo
docker compose -f docker-compose.release.yml up
```

> 默认推荐使用 `docker-compose.release.yml`，它会直接拉取 GitHub Container Registry 上的预构建镜像：`ghcr.io/harry0703/moneyprinterturbo:latest`。
> 如果你需要本地重新构建镜像，可以继续使用 `docker compose up`。
> 首次启动前，请将 `config.example.toml` 复制为 `config.toml`，供容器挂载使用。

#### ② 访问 WebUI

打开浏览器，访问 http://127.0.0.1:8501

#### ③ 访问 API 文档

打开浏览器，访问 http://127.0.0.1:8080/docs 或者 http://127.0.0.1:8080/redoc

### 手动部署 📦

> 视频教程

- 完整的使用演示：https://v.douyin.com/iFhnwsKY/
- 如何在 Windows 上部署：https://v.douyin.com/iFyjoW3M

#### ① 创建虚拟环境

推荐使用 [uv](https://docs.astral.sh/uv/) 管理 Python 环境和依赖。项目支持 Python 3.11 或更高版本，以下示例使用 Python 3.11。

```shell
git clone https://github.com/harry0703/MoneyPrinterTurbo.git
cd MoneyPrinterTurbo
uv python install 3.11
uv sync --frozen
```

如果你暂时不使用 `uv`，也可以继续使用 `venv + pip`

```shell
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

说明：

- `pyproject.toml` 是主依赖定义文件
- `uv.lock` 是锁文件，建议默认执行 `uv sync --frozen`
- `requirements.txt` 仅保留给旧的 `pip` 安装方式兼容使用

#### ② 启动 WebUI 🌐

注意需要到 MoneyPrinterTurbo 项目 `根目录` 下执行以下命令

###### Windows

```powershell
.\webui.bat
```

在 CMD 中也可以执行 `webui.bat`。
`webui.bat` 会优先使用项目 `.venv` 或一键包内置 Python；如果没有找到项目 Python，但已安装 `uv`，会自动切换为 `uv run streamlit`。
如需允许局域网内其他设备访问 WebUI，可以先执行 `set MPT_WEBUI_HOST=0.0.0.0`，再运行 `webui.bat`。

###### macOS 或 Linux

```shell
sh webui.sh
```

脚本会自动使用项目虚拟环境或 `uv`，并选择可用的本地端口。如需允许局域网内其他设备访问，可以执行：

```shell
MPT_WEBUI_HOST=0.0.0.0 sh webui.sh
```

启动后，会自动打开浏览器（如果打开是空白，建议换成 **Chrome** 或者 **Edge** 打开）

#### ③ 启动 API 服务 🚀

```shell
uv run python main.py
```

如果你已经手动激活了虚拟环境，也可以直接执行：

```shell
python main.py
```

#### ④ 纯命令行方式（无浏览器）⌨️

如果你无法使用浏览器或端口转发，可以直接在命令行生成视频。最简单的完整视频生成命令如下：

```shell
uv run python cli.py --video-subject "人工智能如何改变日常生活"
```

如需查看完整命令、参数说明和使用方法，可以执行：

```shell
uv run python cli.py --help
```

## 语音合成 🗣

默认使用免费的 **Edge TTS**，在 WebUI 中显示为 **Azure TTS V1**。项目同时支持 **Azure TTS V2**、**SiliconFlow TTS**、**Google Gemini TTS**、**小米 MiMo TTS**、**ElevenLabs TTS**、自托管 **Chatterbox TTS**，以及无配音模式。

可直接在 WebUI 中选择 Provider 和音色，并按照界面提示填写所需凭据。Edge TTS 不需要 API Key；[Azure TTS V2](https://portal.azure.com/) 及其他云端服务需要对应平台的凭据。Edge TTS 音色可查看：[音色列表](./docs/voice-list.txt)。

## 字幕生成 📜

当前支持两种字幕生成方式：

- **edge**：使用 TTS 时间戳生成字幕，速度快，不需要 GPU，默认使用该模式。
- **whisper**：使用本地 `faster-whisper` 转写音频，适用于需要更准确字幕时间轴的场景。首次使用时需要下载模型。

在 `config.toml` 中修改 `subtitle_provider` 即可切换模式。Whisper 默认使用约 3 GB 的 `large-v3`；如需更小、更快的模型，可以使用约 1.6 GB 的 `large-v3-turbo`：

```toml
[app]
subtitle_provider = "whisper"

[whisper]
model_size = "large-v3-turbo"
```

> 首次使用 Whisper 时，程序会自动从 Hugging Face 下载模型。如果当前网络无法自动下载，可以从 [Hugging Face](https://huggingface.co/Systran/faster-whisper-large-v3) 手动下载 `whisper-large-v3`。

下载并解压后，将整个目录放到 `.\MoneyPrinterTurbo\models`，最终路径应为 `.\MoneyPrinterTurbo\models\whisper-large-v3`：

```
MoneyPrinterTurbo
  ├─models
  │   └─whisper-large-v3
  │          config.json
  │          model.bin
  │          preprocessor_config.json
  │          tokenizer.json
  │          vocabulary.json
```

## 背景音乐 🎵

用于视频的背景音乐，位于项目的 `resource/songs` 目录下。

> 当前项目里面放了一些默认的音乐，来自于 YouTube 视频，如有侵权，请删除。

## 字幕字体 🅰

用于视频字幕的渲染，位于项目的 `resource/fonts` 目录下，你也可以放进去自己的字体。

## 常见问题 🤔

<details>
<summary>如何发布到 TikTok、Instagram 或 YouTube Shorts？</summary>

注册 [Upload-Post](https://upload-post.com/) 账号并获取 API Key，然后在 `config.toml` 的 `[app]` 下添加以下配置：

```toml
[app]
upload_post_enabled = true
upload_post_api_key = "your-api-key"
upload_post_username = "your-username"
upload_post_platforms = ["tiktok", "instagram", "youtube"]
upload_post_auto_upload = true
upload_post_youtube_privacy_status = "public"
```

保存配置并重启项目。视频生成完成后，程序会自动发布到已配置的平台。YouTube 可见性可设置为 `public`、`unlisted` 或 `private`。

</details>

<details>
<summary>RuntimeError: No ffmpeg exe could be found</summary>

通常情况下，ffmpeg 会被自动下载，并且会被自动检测到。
但是如果你的环境有问题，无法自动下载，可能会遇到如下错误：

```
RuntimeError: No ffmpeg exe could be found.
Install ffmpeg on your system, or set the IMAGEIO_FFMPEG_EXE environment variable.
```

此时你可以从 https://www.gyan.dev/ffmpeg/builds/ 下载ffmpeg，解压后，设置 `ffmpeg_path` 为你的实际安装路径即可。

```toml
[app]
# 请根据你的实际路径设置，注意 Windows 路径分隔符为 \\
ffmpeg_path = "C:\\Users\\harry\\Downloads\\ffmpeg.exe"
```

</details>

<details>
<summary>OSError: [Errno 24] Too many open files</summary>

这个问题是由于系统打开文件数限制导致的，可以通过修改系统的文件打开数限制来解决。

查看当前限制

```shell
ulimit -n
```

如果过低，可以调高一些，比如

```shell
ulimit -n 10240
```

</details>

<details>
<summary>Whisper 模型下载失败</summary>

```
LocalEntryNotFoundError: Cannot find an appropriate cached snapshot folder for the specified revision on the local disk and
outgoing traffic has been disabled.
To enable repo look-ups and downloads online, pass 'local_files_only=False' as input.
```

或者

```
An error occurred while synchronizing the model Systran/faster-whisper-large-v3 from the Hugging Face Hub:
An error happened while trying to locate the files on the Hub and we cannot find the appropriate snapshot folder for the
specified revision on the local disk. Please check your internet connection and try again.
Trying to load the model directly from the local cache, if it exists.
```

解决方法：[查看如何从 Hugging Face 手动下载模型](#%E5%AD%97%E5%B9%95%E7%94%9F%E6%88%90-)

</details>

## 反馈建议 📢

- 可以提交 [issue](https://github.com/harry0703/MoneyPrinterTurbo/issues) 或者 [pull request](https://github.com/harry0703/MoneyPrinterTurbo/pulls)。

## 许可证 📝

点击查看 [`LICENSE`](LICENSE) 文件

## Star History

<a href="https://www.star-history.com/?repos=harry0703%2FMoneyPrinterTurbo&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=harry0703/MoneyPrinterTurbo&type=date&theme=dark&legend=top-left&sealed_token=AtOR8By6GcNKd46eJLixrnucHF_99GOSBBKfc60pAm2xsDylemaYxDMcvTlPRz-G_onzDrs-hDrM0xdKkn0L6PgDin3fv02ViVtsZvgRYgk0YOzkX2KgLG8wro66VGphii-u6GNpzD8JocrqGGKvsFSpmbRqo5g-2mEDaN7-ESdtF48ZH0rDOCpoc1Mh" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=harry0703/MoneyPrinterTurbo&type=date&legend=top-left&sealed_token=AtOR8By6GcNKd46eJLixrnucHF_99GOSBBKfc60pAm2xsDylemaYxDMcvTlPRz-G_onzDrs-hDrM0xdKkn0L6PgDin3fv02ViVtsZvgRYgk0YOzkX2KgLG8wro66VGphii-u6GNpzD8JocrqGGKvsFSpmbRqo5g-2mEDaN7-ESdtF48ZH0rDOCpoc1Mh" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=harry0703/MoneyPrinterTurbo&type=date&legend=top-left&sealed_token=AtOR8By6GcNKd46eJLixrnucHF_99GOSBBKfc60pAm2xsDylemaYxDMcvTlPRz-G_onzDrs-hDrM0xdKkn0L6PgDin3fv02ViVtsZvgRYgk0YOzkX2KgLG8wro66VGphii-u6GNpzD8JocrqGGKvsFSpmbRqo5g-2mEDaN7-ESdtF48ZH0rDOCpoc1Mh" />
 </picture>
</a>
