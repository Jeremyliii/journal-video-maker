from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


ImageStyle = Literal[
    "写实新闻插画",
    "纪实摄影感",
    "复古宣传画",
    "新闻漫画",
    "简洁信息图插画",
]
AspectRatio = Literal["9:16", "16:9", "1:1"]
SceneMotion = Literal[
    "zoom_in",
    "zoom_out",
    "pan_left",
    "pan_right",
    "pan_up",
    "pan_down",
    "zoom_in_left",
    "zoom_in_right",
    "drift",
    "punch_in",
    "static",
]

_IMAGE_SAFETY_SUFFIX = "无文字，无字幕，无Logo，无水印，不含新闻媒体标识"


class StoryboardInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    topic: str = Field(min_length=1, max_length=500)
    rough_copy: str = Field(min_length=1, max_length=8000)
    core_conclusion: str = Field(min_length=1, max_length=1000)
    known_facts: list[str] = Field(min_length=1, max_length=50)
    content_constraints: list[str] = Field(default_factory=list, max_length=50)
    target_duration: int = Field(default=60, ge=20, le=180)
    scene_count: int | None = Field(default=None, ge=4, le=24)
    # Average shot length the automatic scene count aims for (None = 5 s).
    scene_seconds: float | None = Field(default=None, ge=2, le=8)
    tone: str = Field(
        default="通俗、沉稳、有反差感、略带讽刺但不辱骂", min_length=1, max_length=200
    )
    image_style: ImageStyle = "写实新闻插画"
    aspect_ratio: AspectRatio = "9:16"

    @field_validator("known_facts", "content_constraints")
    @classmethod
    def clean_list(cls, value: list[str]) -> list[str]:
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        if value and not cleaned:
            raise ValueError("list must contain non-empty text")
        return cleaned


class InfoCard(BaseModel):
    """A drawn number or comparison card shown instead of a generated image."""

    model_config = ConfigDict(str_strip_whitespace=True)

    kind: Literal["number", "compare"]
    title: str = Field(min_length=1, max_length=16)
    value: str = Field(default="", max_length=14)  # number card: the big figure
    left: str = Field(default="", max_length=16)  # compare card: the two sides
    right: str = Field(default="", max_length=16)
    note: str = Field(default="", max_length=40)  # unit, year, conditions

    @model_validator(mode="after")
    def validate_content(self) -> "InfoCard":
        if self.kind == "number" and not self.value:
            raise ValueError("number card needs a value")
        if self.kind == "compare" and not (self.left and self.right):
            raise ValueError("compare card needs left and right")
        return self


class StoryboardScene(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    scene_id: int = Field(ge=1)
    voice_text: str = Field(min_length=1)
    screen_text: str = Field(default="", max_length=18)
    visual_description: str = Field(min_length=1)
    image_prompt: str = Field(min_length=1)
    # English prompt for local Stable Diffusion models, which do not understand
    # Chinese. "{character}" marks where the plan's character design is inserted.
    sd_prompt: str | None = Field(default=None, max_length=600)
    # What the picture must clearly show so it agrees with the voice line
    # (e.g. "卷帘门拉下的超市入口"); checked against voice_text and sd_prompt.
    key_visual: str | None = Field(default=None, max_length=200)
    fact_ids: list[str] = Field(default_factory=list, max_length=10)
    card: InfoCard | None = None
    negative_prompt: str = (
        "text, watermark, logo, distorted hands, duplicate people, "
        "war, disaster, slum, exaggerated poverty"
    )
    motion: SceneMotion = "pan_left"
    estimated_duration: float | None = Field(default=None, ge=2, le=8)
    image_source: Literal[
        "ai_generated", "uploaded", "regenerated", "searched_real", "title_card", "info_card"
    ] | None = None
    image_file: str | None = None


class PublishMetadata(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=500)
    hashtags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("hashtags")
    @classmethod
    def prefix_hashtags(cls, value: list[str]) -> list[str]:
        return [tag if tag.startswith("#") else f"#{tag}" for tag in value if tag]


class StoryboardPlan(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    cover_text: str = Field(min_length=1, max_length=20)
    opening_hook: str = Field(min_length=1)
    full_voiceover: str = Field(min_length=1)
    scenes: list[StoryboardScene] = Field(min_length=4, max_length=24)
    publish: PublishMetadata
    # Shared English look for every generated image, so the video stays visually
    # consistent: one art style and one main character description.
    visual_style: str = Field(default="", max_length=300)
    character_design: str = Field(default="", max_length=300)
    # Shot whose picture becomes the cover (with the title across the middle).
    cover_scene: int | None = None

    @field_validator("cover_scene", mode="before")
    @classmethod
    def clean_cover_scene(cls, value):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return None
        return value if value >= 1 else None

    @model_validator(mode="after")
    def validate_scene_ids(self) -> "StoryboardPlan":
        actual = [scene.scene_id for scene in self.scenes]
        expected = list(range(1, len(self.scenes) + 1))
        if actual != expected:
            raise ValueError("scene_id must start at 1 and increase continuously")
        return self

    def normalize_image_prompts(
        self, *, aspect_ratio: AspectRatio, image_style: ImageStyle
    ) -> "StoryboardPlan":
        orientation = {
            "9:16": "竖屏9:16",
            "16:9": "横屏16:9",
            "1:1": "方形1:1",
        }[aspect_ratio]
        for scene in self.scenes:
            requirements = f"{orientation}，{image_style}，{_IMAGE_SAFETY_SUFFIX}"
            if requirements not in scene.image_prompt:
                scene.image_prompt = f"{scene.image_prompt.rstrip('，。 ') }，{requirements}"
        return self


class RegenerateImageRequest(BaseModel):
    image_prompt: str | None = Field(default=None, min_length=1, max_length=4000)


class StoryboardRevisionRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


class RealImageImportRequest(BaseModel):
    image_url: str = Field(min_length=10, max_length=2000)
    source_page: str = Field(default="", max_length=2000)
    title: str = Field(default="", max_length=500)
    author: str = Field(default="", max_length=1000)
    license: str = Field(default="", max_length=500)


class StoryboardRenderRequest(BaseModel):
    voice_name: str = "zh-CN-YunjianNeural-Male"
    voice_rate: float = Field(default=1.0, gt=0)
    voice_volume: float = Field(default=1.0, ge=0)
    subtitle_enabled: bool = True
    force_regenerate: bool = False
