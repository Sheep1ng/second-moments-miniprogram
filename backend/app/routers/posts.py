from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session as OrmSession, joinedload, selectinload

from ..database import get_db
from ..errors import APIError
from ..models import Comment, Post, Session as AuthSession
from ..schemas import (
    ErrorResponse,
    PostAuthorResponse,
    PostCreateRequest,
    PostImageResponse,
    PostResponse,
)
from ..security import get_current_session

router = APIRouter(prefix="/api/posts", tags=["posts"])

MAX_POST_CONTENT_LENGTH = 1000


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
) -> tuple[Post, int] | None:
    row = db.execute(
        build_post_statement().where(Post.id == post_id)
    ).one_or_none()
    if row is None:
        return None
    return row[0], int(row[1])


@router.get(
    "",
    response_model=list[PostResponse],
    summary="获取共享帖子列表",
    description=(
        "返回所有登录用户共享的文字帖子，按发布时间从新到旧排列。"
        "作者信息由服务端根据 users 表组装。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def list_posts(
    _auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> list[PostResponse]:
    rows = db.execute(
        build_post_statement().order_by(Post.created_at.desc(), Post.id.desc())
    ).all()
    return [serialize_post(post, int(comment_count)) for post, comment_count in rows]


@router.post(
    "",
    response_model=PostResponse,
    status_code=status.HTTP_201_CREATED,
    summary="发布文字帖子",
    description=(
        "正文去除首尾空白后不能为空，最多 1000 个字符。"
        "作者身份只从当前 Bearer Token 对应的用户中获取。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "正文为空"},
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        422: {"model": ErrorResponse, "description": "正文过长"},
    },
)
def create_post(
    payload: PostCreateRequest,
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> PostResponse:
    content = payload.content.strip()
    if not content:
        raise APIError(400, "POST_CONTENT_REQUIRED", "请输入帖子正文")
    if len(content) > MAX_POST_CONTENT_LENGTH:
        raise APIError(
            422,
            "POST_CONTENT_TOO_LONG",
            f"帖子正文不能超过 {MAX_POST_CONTENT_LENGTH} 个字符",
        )

    post = Post(
        author_id=auth_session.user_id,
        author=auth_session.user,
        content=content,
    )
    db.add(post)
    db.commit()
    return serialize_post(post, 0)


@router.get(
    "/{post_id}",
    response_model=PostResponse,
    summary="获取帖子详情",
    description="按帖子 ID 返回共享帖子及其实时作者信息。",
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        404: {"model": ErrorResponse, "description": "帖子不存在"},
    },
)
def get_post_detail(
    post_id: Annotated[int, Path(ge=1)],
    _auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> PostResponse:
    row = get_post_row(db, post_id)
    if row is None:
        raise APIError(404, "POST_NOT_FOUND", "帖子不存在或已被删除")
    return serialize_post(row[0], row[1])
