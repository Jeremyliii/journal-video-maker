class StoryboardError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        task_id: str = "",
        scene_id: int | None = None,
        stage: str = "",
        retryable: bool = False,
    ):
        super().__init__(message)
        self.task_id = task_id
        self.scene_id = scene_id
        self.stage = stage
        self.retryable = retryable


class StoryboardGenerationError(StoryboardError):
    pass


class StoryboardValidationError(StoryboardError):
    pass


class ImageGenerationError(StoryboardError):
    pass


class ImageProviderConfigurationError(StoryboardError):
    pass


class SceneRenderError(StoryboardError):
    pass


class TaskStateError(StoryboardError):
    pass
