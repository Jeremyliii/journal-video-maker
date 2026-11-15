from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from fastapi import File, Query, UploadFile

from app.controllers.v1.base import new_router
from app.models.exception import HttpException
from app.models.storyboard import (
    RegenerateImageRequest,
    RealImageImportRequest,
    StoryboardInput,
    StoryboardPlan,
    StoryboardRenderRequest,
    StoryboardRevisionRequest,
)
from app.models.storyboard_exception import StoryboardError
from app.services import storyboard_workflow as workflow
from app.utils import utils


router = new_router()


def _run(task_id: str, operation):
    try:
        return utils.get_response(200, operation())
    except StoryboardError as exc:
        raise HttpException(
            task_id=task_id,
            status_code=409 if exc.stage else 400,
            message=str(exc),
            data={
                "task_id": task_id,
                "scene_id": exc.scene_id,
                "stage": exc.stage,
                "retryable": exc.retryable,
            },
        ) from exc
    except ValueError as exc:
        raise HttpException(task_id=task_id, status_code=400, message=str(exc)) from exc


@router.post("/videos/storyboard", summary="Create an AI storyboard image task")
def create_storyboard(body: StoryboardInput):
    return _run("new", lambda: workflow.create_task(body))


@router.get("/videos/{task_id}/storyboard", summary="Get storyboard")
def get_storyboard(task_id: str):
    return _run(task_id, lambda: workflow.get_storyboard(task_id).model_dump())


@router.put("/videos/{task_id}/storyboard", summary="Edit storyboard")
def update_storyboard(task_id: str, body: StoryboardPlan):
    return _run(task_id, lambda: workflow.save_storyboard(task_id, body).model_dump())


@router.post("/videos/{task_id}/revise-storyboard", summary="Revise storyboard with AI")
def revise_storyboard(task_id: str, body: StoryboardRevisionRequest):
    return _run(
        task_id,
        lambda: workflow.revise_storyboard(task_id, body.instruction).model_dump(),
    )


@router.post("/videos/{task_id}/generate-images", summary="Confirm script and generate images")
def generate_images(task_id: str, force_regenerate: bool = False):
    if workflow.config.app.get("image_provider", "manual") == "manual":
        return _run(task_id, lambda: workflow.prepare_manual_images(task_id))
    return _run(
        task_id,
        lambda: workflow.generate_images(
            task_id, force_regenerate=force_regenerate
        ),
    )


@router.post(
    "/videos/{task_id}/scenes/{scene_id}/regenerate-image",
    summary="Regenerate one storyboard image",
)
def regenerate_image(
    task_id: str, scene_id: int, body: RegenerateImageRequest
):
    return _run(
        task_id,
        lambda: workflow.regenerate_image(
            task_id, scene_id, image_prompt=body.image_prompt
        ),
    )


@router.post(
    "/videos/{task_id}/scenes/{scene_id}/upload-image",
    summary="Replace one storyboard image",
)
def upload_image(task_id: str, scene_id: int, file: UploadFile = File(...)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in workflow.ALLOWED_UPLOAD_EXTENSIONS:
        raise HttpException(
            task_id=task_id,
            status_code=400,
            message="upload must be PNG, JPG, JPEG, or WEBP",
        )
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
        temporary = Path(handle.name)
        shutil.copyfileobj(file.file, handle)
    try:
        return _run(
            task_id,
            lambda: workflow.replace_scene_image(
                task_id, scene_id, temporary, original_name=file.filename or ""
            ),
        )
    finally:
        temporary.unlink(missing_ok=True)


@router.get(
    "/videos/{task_id}/scenes/{scene_id}/search-real-images",
    summary="Search unverified real/news image candidates",
)
def search_real_images(
    task_id: str,
    scene_id: int,
    query: str = Query(min_length=1, max_length=500),
):
    return _run(
        task_id, lambda: workflow.search_real_images(task_id, scene_id, query)
    )


@router.post(
    "/videos/{task_id}/scenes/{scene_id}/import-real-image",
    summary="Confirm and import a searched image candidate",
)
def import_real_image(task_id: str, scene_id: int, body: RealImageImportRequest):
    return _run(
        task_id,
        lambda: workflow.import_real_image(
            task_id,
            scene_id,
            image_url=body.image_url,
            source_page=body.source_page,
            title=body.title,
            author=body.author,
            license_name=body.license,
        ),
    )


@router.post("/videos/{task_id}/render", summary="Confirm images and render video")
def render_storyboard(task_id: str, body: StoryboardRenderRequest):
    return _run(
        task_id,
        lambda: workflow.render_task(task_id, **body.model_dump()),
    )


@router.get("/videos/{task_id}/storyboard-status", summary="Get storyboard task status")
def storyboard_status(task_id: str):
    return _run(task_id, lambda: workflow.get_task(task_id))
