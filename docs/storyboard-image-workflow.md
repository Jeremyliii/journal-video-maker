# AI 分镜配图模式

## 功能与流程

该模式在原有 MoneyPrinterTurbo 旁新增审批式工作流：

主题与粗略文案 → 口播稿 → 结构化分镜 → 人工审核 → 逐镜头图片 →
图片审核/单图重做/上传替换 → 原有 TTS 与字幕 → 动态图片镜头 →
原有视频合成器 → 封面与发布文案。

默认输出适合微信视频号的 9:16、1080×1920 MP4。也支持 16:9 和 1:1。
系统不会自动上传微信视频号，最终发布必须人工审核和手动完成。

## 配置

复制 `config.example.toml` 为 `config.toml`，继续使用 `[app]` 中现有 LLM
和 TTS 设置。图片配置也位于 `[app]`，不会引入另一套密钥系统：

```toml
[app]
image_provider = "manual"
image_model = "gpt-image-2"
image_size = "1024x1536"
image_quality = "medium"
image_api_key = ""
image_base_url = ""
image_timeout = 120
image_retry_count = 3
```

`manual` 是默认模式：确认脚本后只展示逐镜头提示词，用户在 ChatGPT
聊天框生成并下载图片，再上传到对应镜头；它不会调用图片 API，也不会产生
图片 API 费用。

切换为 `openai` 后，`image_api_key` 留空时依次读取 `MPT_IMAGE_API_KEY`、现有
`openai_api_key`、`OPENAI_API_KEY`。密钥不会写入任务 manifest 或日志。
无图片密钥的本地测试可将 `image_provider` 设为 `fake`。Fake Provider
只生成占位图，不适合发布。

语言模型沿用 `llm_provider` 及对应的 `*_api_key`、`*_model_name`。
配音沿用已有 Edge TTS、Azure、SiliconFlow、Gemini、Mimo、
ElevenLabs、Chatterbox 或 no-voice 测试模式。

## WebUI 使用

```powershell
python -m uv run streamlit run webui/Main.py
```

在页面顶部选择“AI 分镜配图”：

1. 输入主题、粗略文案、核心结论、逐行事实与限制。
2. 编辑分镜 JSON，可增删镜头、调整数组顺序并重新编号。
3. 保存后确认查看生图提示词；复制到 ChatGPT 生图，再上传
   PNG/JPG/JPEG/WEBP。页面也可下载全部提示词文本。
4. 确认图片并生成视频，页面展示进度、视频、封面及可复制发布文案。

## API

启动：

```powershell
python -m uv run python main.py
```

主要接口：

- `POST /api/v1/videos/storyboard`
- `GET|PUT /api/v1/videos/{task_id}/storyboard`
- `POST /api/v1/videos/{task_id}/generate-images`
- `POST /api/v1/videos/{task_id}/scenes/{scene_id}/regenerate-image`
- `POST /api/v1/videos/{task_id}/scenes/{scene_id}/upload-image`
- `POST /api/v1/videos/{task_id}/render`
- `GET /api/v1/videos/{task_id}/storyboard-status`

脚本确认、图片确认是两个独立阶段。只重新渲染时直接再次调用 `/render`；
已有图片、音频和字幕默认命中缓存，传 `force_regenerate=true` 才强制重建。
当 `image_provider="manual"` 时，`generate-images` 接口只准备提示词并进入
图片审核，不调用 Provider。切换为 `openai` 后，
图片接口的 `force_regenerate=true` 可全部重做；单镜头接口只影响指定
`scene_id`。失败图片可再次调用单镜头接口继续，不会删除成功产物。

## 输出目录

```text
storage/tasks/<task_id>/
├── input.json
├── storyboard.json
├── voiceover.txt
├── images/
├── uploads/
├── audio/
├── subtitles/
├── clips/
├── output/
│   ├── final_video.mp4
│   ├── cover.png
│   ├── cover-clean.png
│   └── publish.json
└── manifest.json
```

`manifest.json` 记录阶段、Provider/模型名称、分镜状态、错误、产物和
文本/图片/TTS/缓存计数，不记录密钥。

## 常见错误与成本

- `known_facts` 不能为空，目标时长必须为 20–180 秒。
- OpenAI 图片配置缺失会返回明确的 Provider 配置错误。
- FFmpeg 必须可执行；路径含中文或空格时使用参数列表调用，不使用 shell。
- 上传图最大 20 MB，必须能被 Pillow 验证为真实图片；文件名不会用作写入路径。

### 真实/新闻图片候选

在图片审核阶段，每个分镜可搜索普通网页和新闻图片候选。搜索结果会显示来源页，但版权、时间、地点和事实关联均未自动核验。必须打开来源页人工确认后，再点击“我已核对，用于此镜头”。系统不代表图片已获得商用授权。

出于安全考虑，系统只导入搜索引擎托管的预览图，不会自动下载来源网站的原图。如果需要高清原图，请在确认授权后下载，再通过本地图片替换功能上传。
- LLM 与图片生成会产生费用。先审核脚本、使用单图重做与缓存可避免重复调用。

发布时建议披露 AI 配图和 AI 配音。AI 图片不得伪装为真实新闻照片，
图片中的中文标题由本地封面模板添加，而不是由图片模型生成。
