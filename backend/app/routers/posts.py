from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response, status
from sqlalchemy import MetaData, Table, delete, func, inspect, select
from sqlalchemy.orm import Session as OrmSession, joinedload, selectinload

from ..database import get_db
from ..errors import APIError
from ..image_files import InvalidImageError, inspect_image
from ..models import Comment, Post, PostImage, Session as AuthSession
from ..schemas import (
    ErrorResponse,
    PostAuthorResponse,
    PostCreateRequest,
    PostImageResponse,
    PostResponse,
)
from ..security import get_current_session
from .uploads import resolve_uploaded_image

router = APIRouter(prefix="/api/me", tags=["posts"])
logger = logging.getLogger(__name__)

MAX_POST_CONTENT_LENGTH = 1000
MAX_POST_IMAGES = 3
POST_DEPENDENT_TABLES = (
    "post_likes",
    "notifications",
    "ai_engagement_jobs",
)


def serialize_post(post: Post, comment_count: int) -> PostResponse:
    return PostResponse(
        id=post.id,
        author_id=post.author_id,
        author=PostAuthorResponse(
            id=post.author.id,
            nickname=post.author.nickname,
            avatar_url=post.author.avatar_url,
        ),
        content=post.content,
        images=[
            PostImageResponse(
                id=image.id,
                url=image.url,
                width=image.width,
                height=image.height,
                sort_order=image.sort_order,
            )
            for image in post.images
        ],
        created_at=post.created_at,
        comment_count=comment_count,
    )


def build_post_statement():
    comment_counts = (
        select(
            Comment.post_id.label("post_id"),
            func.count(Comment.id).label("comment_count"),
        )
        .group_by(Comment.post_id)
        .subquery()
    )
    return (
        select(
            Post,
            func.coalesce(comment_counts.c.comment_count, 0),
        )
        .outerjoin(comment_counts, comment_counts.c.post_id == Post.id)
        .options(
            joinedload(Post.author),
            selectinload(Post.images),
        )
    )


def get_post_row(
    db: OrmSession,
    post_id: int,
    owner_user_id: int,
) -> tuple[Post, int] | None:
    row = db.execute(
        build_post_statement().where(
            Post.id == post_id,
            Post.author_id == owner_user_id,
        )
    ).one_or_none()
    if row is None:
        return None
    return row[0], int(row[1])


def delete_post_dependent_rows(db: OrmSession, post_id: int) -> None:
    """Clean likes, notifications and AI jobs when those tables exist."""
    connection = db.connection()
    existing_tables = set(inspect(connection).get_table_names())
    metadata = MetaData()

    for table_name in POST_DEPENDENT_TABLES:
        if table_name not in existing_tables:
            continue
        table = Table(table_name, metadata, autoload_with=connection)
        if "post_id" in table.c:
            db.execute(delete(table).where(table.c.post_id == post_id))


def delete_unreferenced_images(db: OrmSession, image_urls: list[str]) -> None:
    unique_urls = list(dict.fromkeys(url for url in image_urls if url))
    if not unique_urls:
        return

    remaining_urls = set(
        db.scalars(
            select(PostImage.url).where(PostImage.url.in_(unique_urls))
        ).all()
    )
    for image_url in unique_urls:
        if image_url in remaining_urls:
            continue
        image_path = resolve_uploaded_image(image_url)
        if image_path is None:
            continue
        try:
            image_path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Failed to delete uploaded image %s", image_path)


@router.get(
    "/timeline",
    response_model=list[PostResponse],
    summary="获取我的朋友圈",
    description=(
        "只返回当前登录用户自己发布的图文帖子，按发布时间从新到旧排列。"
        "其他账号的内容不会出现在结果中。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def get_timeline(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> list[PostResponse]:
    rows = db.execute(
        build_post_statement()
        .where(Post.author_id == auth_session.user_id)
        .order_by(Post.created_at.desc(), Post.id.desc())
    ).all()
    return [serialize_post(post, int(comment_count)) for post, comment_count in rows]


@router.post(
    "/posts",
    response_model=PostResponse,
    status_code=status.HTTP_201_CREATED,
    summary="发布到我的朋友圈",
    description=(
        "正文去除首尾空白后最多 1000 个字符，最多附带 3 张已上传图片；"
        "正文和图片至少要有一项。"
        "作者身份只从当前 Bearer Token 对应的用户中获取。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "正文和图片同时为空"},
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        422: {"model": ErrorResponse, "description": "正文、图片数量或图片信息不合法"},
    },
)
def create_post(
    payload: PostCreateRequest,
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> PostResponse:
    content = payload.content.strip()
    if not content and not payload.images:
        raise APIError(400, "POST_CONTENT_REQUIRED", "请输入正文或选择图片")
    if len(content) > MAX_POST_CONTENT_LENGTH:
        raise APIError(
            422,
            "POST_CONTENT_TOO_LONG",
            f"帖子正文不能超过 {MAX_POST_CONTENT_LENGTH} 个字符",
        )
    if len(payload.images) > MAX_POST_IMAGES:
        raise APIError(
            422,
            "POST_IMAGES_TOO_MANY",
            f"每篇帖子最多添加 {MAX_POST_IMAGES} 张图片",
        )

    images: list[PostImage] = []
    seen_urls: set[str] = set()
    for sort_order, image in enumerate(payload.images):
        if image.url in seen_urls:
            raise APIError(422, "POST_IMAGE_DUPLICATED", "同一张图片不能重复添加")
        seen_urls.add(image.url)

        image_path = resolve_uploaded_image(image.url)
        if image_path is None:
            raise APIError(
                422,
                "POST_IMAGE_INVALID",
                "帖子图片不存在，请重新上传",
            )
        try:
            metadata = inspect_image(image_path.read_bytes())
        except (InvalidImageError, OSError):
            raise APIError(
                422,
                "POST_IMAGE_INVALID",
                "帖子图片无法读取，请重新上传",
            ) from None
        if metadata.width != image.width or metadata.height != image.height:
            raise APIError(
                422,
                "POST_IMAGE_METADATA_MISMATCH",
                "图片宽高信息不一致，请重新上传",
            )
        images.append(
            PostImage(
                url=image.url,
                width=metadata.width,
                height=metadata.height,
                sort_order=sort_order,
            )
        )

    post = Post(
        author_id=auth_session.user_id,
        author=auth_session.user,
        content=content,
        images=images,
    )
    db.add(post)
    db.commit()
    return serialize_post(post, 0)


@router.get(
    "/posts/{post_id}",
    response_model=PostResponse,
    summary="获取我的朋友圈详情",
    description=(
        "按帖子 ID 返回当前用户自己的朋友圈内容。"
        "帖子不存在或属于其他用户时统一返回 404。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        404: {"model": ErrorResponse, "description": "帖子不存在或不属于当前用户"},
    },
)
def get_post_detail(
    post_id: Annotated[int, Path(ge=1)],
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> PostResponse:
    row = get_post_row(db, post_id, auth_session.user_id)
    if row is None:
        raise APIError(404, "POST_NOT_FOUND", "帖子不存在或已被删除")
    return serialize_post(row[0], row[1])


@router.delete(
    "/posts/{post_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除我的朋友圈",
    description=(
        "只允许作者删除自己的朋友圈。"
        "删除时同步清理图片记录与本地图片文件、评论、点赞、通知和 AI 后续任务记录；"
        "帖子不存在或属于其他账号时统一返回 404。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        404: {"model": ErrorResponse, "description": "帖子不存在或不属于当前账号"},
    },
)
def delete_post(
    post_id: Annotated[int, Path(ge=1)],
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> Response:
    row = db.execute(
        select(Post)
        .options(selectinload(Post.images))
        .where(
            Post.id == post_id,
            Post.author_id == auth_session.user_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise APIError(404, "POST_NOT_FOUND", "帖子不存在或已被删除")

    image_urls = [image.url for image in row.images]
    delete_post_dependent_rows(db, post_id)
    db.execute(delete(Comment).where(Comment.post_id == post_id))
    db.execute(delete(PostImage).where(PostImage.post_id == post_id))
    db.execute(
        delete(Post).where(
            Post.id == post_id,
            Post.author_id == auth_session.user_id,
        )
    )
    db.commit()
    delete_unreferenced_images(db, image_urls)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
