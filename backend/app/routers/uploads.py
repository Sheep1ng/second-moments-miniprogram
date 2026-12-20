from __future__ import annotations

import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status

from ..database import BACKEND_DIR
from ..errors import APIError
from ..image_files import (
    IMAGE_EXTENSIONS,
    SUPPORTED_IMAGE_CONTENT_TYPES,
    InvalidImageError,
    inspect_image,
)
from ..models import Session as AuthSession
from ..schemas import ErrorResponse, UploadResponse
from ..security import get_current_session

UPLOAD_DIR = BACKEND_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

MAX_IMAGE_SIZE_MB = 10
MAX_IMAGE_SIZE_BYTES = MAX_IMAGE_SIZE_MB * 1024 * 1024
GENERIC_BINARY_CONTENT_TYPE = "application/octet-stream"
JPEG_ALIAS_CONTENT_TYPE = "image/jpg"

router = APIRouter(prefix="/api/uploads", tags=["uploads"])


def resolve_uploaded_image(url: str) -> Path | None:
    prefix = "/uploads/"
    if not url.startswith(prefix):
        return None

    filename = url.removeprefix(prefix)
    if (
        not filename
        or filename != Path(filename).name
        or filename.startswith(".")
    ):
        return None

    path = UPLOAD_DIR / filename
    try:
        resolved_path = path.resolve()
        resolved_upload_dir = UPLOAD_DIR.resolve()
    except OSError:
        return None

    if resolved_path.parent != resolved_upload_dir or not resolved_path.is_file():
        return None
    return resolved_path


@router.post(
    "",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="上传帖子图片",
    description=(
        "接收 multipart/form-data 中名为 file 的图片。"
        f"服务端生成随机文件名，并校验 {MAX_IMAGE_SIZE_MB} MB 大小上限和实际图片格式。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "文件为空"},
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        413: {"model": ErrorResponse, "description": "图片超过大小限制"},
        415: {"model": ErrorResponse, "description": "图片格式不受支持"},
    },
)
async def upload_image(
    file: Annotated[UploadFile, File(description="JPEG、PNG、WebP 或 GIF 图片")],
    _auth_session: Annotated[AuthSession, Depends(get_current_session)],
) -> UploadResponse:
    declared_content_type = (file.content_type or "").split(";", 1)[0].lower()
    allowed_declared_types = (
        SUPPORTED_IMAGE_CONTENT_TYPES
        | {GENERIC_BINARY_CONTENT_TYPE, JPEG_ALIAS_CONTENT_TYPE}
    )
    if declared_content_type not in allowed_declared_types:
        await file.close()
        raise APIError(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "IMAGE_TYPE_UNSUPPORTED",
            "仅支持 JPEG、PNG、WebP 或 GIF 图片",
        )

    try:
        payload = await file.read(MAX_IMAGE_SIZE_BYTES + 1)
    finally:
        await file.close()

    if not payload:
        raise APIError(400, "IMAGE_EMPTY", "上传的图片为空")
    if len(payload) > MAX_IMAGE_SIZE_BYTES:
        raise APIError(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            "IMAGE_TOO_LARGE",
            f"图片不能超过 {MAX_IMAGE_SIZE_MB} MB",
        )

    try:
        metadata = inspect_image(payload)
    except InvalidImageError:
        raise APIError(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "IMAGE_TYPE_UNSUPPORTED",
            "仅支持 JPEG、PNG、WebP 或 GIF 图片",
        ) from None

    if (
        declared_content_type
        not in {GENERIC_BINARY_CONTENT_TYPE, JPEG_ALIAS_CONTENT_TYPE}
        and declared_content_type != metadata.content_type
    ):
        raise APIError(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "IMAGE_TYPE_MISMATCH",
            "图片声明格式与实际内容不一致",
        )

    filename = ""
    image_path: Path | None = None
    for _attempt in range(3):
        filename = f"{secrets.token_hex(16)}{IMAGE_EXTENSIONS[metadata.content_type]}"
        candidate = UPLOAD_DIR / filename
        if not candidate.exists():
            image_path = candidate
            break
    if image_path is None:
        raise APIError(
            500,
            "IMAGE_STORAGE_FAILED",
            "图片保存失败，请稍后重试",
        )

    try:
        image_path.write_bytes(payload)
    except OSError:
        image_path.unlink(missing_ok=True)
        raise APIError(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "IMAGE_STORAGE_FAILED",
            "图片保存失败，请稍后重试",
        ) from None

    return UploadResponse(
        url=f"/uploads/{filename}",
        width=metadata.width,
        height=metadata.height,
    )
