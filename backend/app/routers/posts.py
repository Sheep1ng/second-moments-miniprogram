from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response, status
from sqlalchemy import (
    MetaData,
    String,
    Table,
    cast,
    delete,
    distinct,
    exists,
    func,
    inspect,
    select,
)
from sqlalchemy.orm import Session as OrmSession, joinedload, selectinload

from ..ai.jobs import (
    enqueue_post_engagement_plan,
    enqueue_reply_job_for_human_comment,
)
from ..database import get_db
from ..errors import APIError
from ..image_files import InvalidImageError, inspect_image
from ..models import (
    DEFAULT_AVATAR_URL,
    AiEngagementJob,
    AiPersonaProfile,
    AiPostEngagementPlan,
    Comment,
    Notification,
    Post,
    PostGeneratedPersona,
    PostImage,
    PostLike,
    Session as AuthSession,
    User,
)
from ..schemas import (
    CommentAuthorResponse,
    CommentCreateRequest,
    CommentResponse,
    ErrorResponse,
    PostAuthorResponse,
    PostCreateRequest,
    PostDetailResponse,
    PostImageResponse,
    PostLikeAuthorResponse,
    PostResponse,
    TimelinePostResponse,
)
from ..security import get_current_session
from ..storage_cleanup import (
    process_pending_storage_cleanup_tasks,
    record_storage_cleanup_tasks,
)
from .interactions import (
    count_unread_interactions,
    get_unread_counts_by_post,
)
from .uploads import resolve_uploaded_image

router = APIRouter(prefix="/api/me", tags=["posts"])
logger = logging.getLogger(__name__)

MAX_POST_CONTENT_LENGTH = 1000
MAX_POST_IMAGES = 9
MAX_COMMENT_CONTENT_LENGTH = 500
POST_DEPENDENT_TABLES = (
    "post_generated_personas",
    "ai_post_engagement_plans",
    "post_likes",
    "notifications",
    "ai_engagement_jobs",
)


def serialize_post(
    post: Post,
    *,
    comment_count: int,
    like_count: int,
    ai_comment_count: int,
    ai_like_count: int,
    unread_count: int,
) -> PostResponse:
    return PostResponse(
        id=post.id,
        author_id=post.author_id,
        author=PostAuthorResponse(
            id=post.author.id,
            nickname=post.author.nickname,
            avatar_url=post.author.avatar_url,
            is_ai=post.author.account_type == "ai",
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
        like_count=like_count,
        ai_like_count=ai_like_count,
        comment_count=comment_count,
        ai_comment_count=ai_comment_count,
        unread_count=unread_count,
    )


def serialize_comment(comment: Comment) -> CommentResponse:
    is_ai = comment.author.account_type == "ai"
    reply_to_user = None
    if comment.reply_to_user is not None:
        reply_to_is_ai = comment.reply_to_user.account_type == "ai"
        reply_to_user = CommentAuthorResponse(
            id=comment.reply_to_user.id,
            nickname=comment.reply_to_user.nickname,
            avatar_url=comment.reply_to_user.avatar_url,
            is_ai=reply_to_is_ai,
        )
    return CommentResponse(
        id=comment.id,
        post_id=comment.post_id,
        author=CommentAuthorResponse(
            id=comment.author.id,
            nickname=comment.author.nickname,
            avatar_url=comment.author.avatar_url,
            is_ai=is_ai,
        ),
        parent_comment_id=comment.parent_comment_id,
        group_id=comment.group_key,
        part_index=comment.part_index,
        reply_to_user_id=comment.reply_to_user_id,
        reply_to_user=reply_to_user,
        content=comment.content,
        source=comment.source,
        is_read=comment.is_read,
        created_at=comment.created_at,
    )


def get_comments_by_post_ids(
    db: OrmSession,
    post_ids: list[int],
) -> dict[int, list[CommentResponse]]:
    if not post_ids:
        return {}
    comments = db.scalars(
        select(Comment)
        .options(
            joinedload(Comment.author),
            joinedload(Comment.reply_to_user),
        )
        .where(Comment.post_id.in_(post_ids))
        .order_by(Comment.created_at.asc(), Comment.id.asc())
    ).all()
    grouped: dict[int, list[CommentResponse]] = {
        post_id: [] for post_id in post_ids
    }
    for comment in comments:
        grouped.setdefault(comment.post_id, []).append(
            serialize_comment(comment)
        )
    return grouped


def build_post_statement():
    logical_comment_key = func.coalesce(
        Comment.group_key,
        cast(Comment.id, String),
    )
    comment_counts = (
        select(
            Comment.post_id.label("post_id"),
            func.count(distinct(logical_comment_key)).label("comment_count"),
        )
        .group_by(Comment.post_id)
        .subquery()
    )
    ai_comment_counts = (
        select(
            Comment.post_id.label("post_id"),
            func.count(distinct(logical_comment_key)).label("ai_comment_count"),
        )
        .where(Comment.source == "ai")
        .group_by(Comment.post_id)
        .subquery()
    )
    like_counts = (
        select(
            PostLike.post_id.label("post_id"),
            func.count(PostLike.id).label("like_count"),
        )
        .group_by(PostLike.post_id)
        .subquery()
    )
    ai_like_counts = (
        select(
            PostLike.post_id.label("post_id"),
            func.count(PostLike.id).label("ai_like_count"),
        )
        .join(User, User.id == PostLike.user_id)
        .where(User.account_type == "ai")
        .group_by(PostLike.post_id)
        .subquery()
    )
    return (
        select(
            Post,
            func.coalesce(comment_counts.c.comment_count, 0),
            func.coalesce(like_counts.c.like_count, 0),
            func.coalesce(ai_comment_counts.c.ai_comment_count, 0),
            func.coalesce(ai_like_counts.c.ai_like_count, 0),
        )
        .outerjoin(comment_counts, comment_counts.c.post_id == Post.id)
        .outerjoin(like_counts, like_counts.c.post_id == Post.id)
        .outerjoin(ai_comment_counts, ai_comment_counts.c.post_id == Post.id)
        .outerjoin(ai_like_counts, ai_like_counts.c.post_id == Post.id)
        .options(
            joinedload(Post.author),
            selectinload(Post.images),
        )
    )


def get_post_row(
    db: OrmSession,
    post_id: int,
    owner_user_id: int,
) -> tuple[Post, int, int, int, int] | None:
    row = db.execute(
        build_post_statement().where(
            Post.id == post_id,
            Post.author_id == owner_user_id,
        )
    ).one_or_none()
    if row is None:
        return None
    return row[0], int(row[1]), int(row[2]), int(row[3]), int(row[4])


def require_owned_post(
    db: OrmSession,
    post_id: int,
    owner_user_id: int,
) -> Post:
    post = db.scalar(
        select(Post).where(
            Post.id == post_id,
            Post.author_id == owner_user_id,
        )
    )
    if post is None:
        raise APIError(404, "POST_NOT_FOUND", "帖子不存在或已被删除")
    return post


def delete_post_dependent_rows(db: OrmSession, post_id: int) -> None:
    """Clean plans, likes, notifications, persona links and AI jobs."""
    connection = db.connection()
    existing_tables = set(inspect(connection).get_table_names())
    metadata = MetaData()

    for table_name in POST_DEPENDENT_TABLES:
        if table_name not in existing_tables:
            continue
        table = Table(table_name, metadata, autoload_with=connection)
        if "post_id" in table.c:
            db.execute(delete(table).where(table.c.post_id == post_id))


def collect_generated_persona_ids(db: OrmSession, post_id: int) -> set[int]:
    """Collect all per-post generated personas, including legacy unlinked rows."""

    candidate_ids = set(
        db.scalars(
            select(PostGeneratedPersona.persona_user_id).where(
                PostGeneratedPersona.post_id == post_id
            )
        ).all()
    )
    referenced_queries = (
        select(AiEngagementJob.persona_user_id)
        .join(
            AiPersonaProfile,
            AiPersonaProfile.user_id == AiEngagementJob.persona_user_id,
        )
        .where(
            AiEngagementJob.post_id == post_id,
            AiPersonaProfile.persona_key.like("gen-%"),
        ),
        select(Comment.author_id)
        .join(AiPersonaProfile, AiPersonaProfile.user_id == Comment.author_id)
        .where(
            Comment.post_id == post_id,
            AiPersonaProfile.persona_key.like("gen-%"),
        ),
        select(PostLike.user_id)
        .join(AiPersonaProfile, AiPersonaProfile.user_id == PostLike.user_id)
        .where(
            PostLike.post_id == post_id,
            AiPersonaProfile.persona_key.like("gen-%"),
        ),
        select(Notification.actor_user_id)
        .join(
            AiPersonaProfile,
            AiPersonaProfile.user_id == Notification.actor_user_id,
        )
        .where(
            Notification.post_id == post_id,
            AiPersonaProfile.persona_key.like("gen-%"),
        ),
    )
    for statement in referenced_queries:
        candidate_ids.update(int(value) for value in db.scalars(statement).all())
    return candidate_ids


def delete_unreferenced_generated_personas(
    db: OrmSession,
    candidate_ids: set[int],
) -> int:
    """Delete only generated AI profiles with no remaining references."""

    if not candidate_ids:
        return 0

    reference_checks = (
        exists().where(PostGeneratedPersona.persona_user_id == User.id),
        exists().where(Comment.author_id == User.id),
        exists().where(Comment.reply_to_user_id == User.id),
        exists().where(PostLike.user_id == User.id),
        exists().where(Notification.actor_user_id == User.id),
        exists().where(Notification.user_id == User.id),
        exists().where(AiEngagementJob.persona_user_id == User.id),
        exists().where(AiEngagementJob.owner_user_id == User.id),
        exists().where(AiPostEngagementPlan.owner_user_id == User.id),
        exists().where(Post.author_id == User.id),
        exists().where(AuthSession.user_id == User.id),
    )
    deletable_ids = list(
        db.scalars(
            select(User.id)
            .join(AiPersonaProfile, AiPersonaProfile.user_id == User.id)
            .where(
                User.id.in_(sorted(candidate_ids)),
                User.account_type == "ai",
                AiPersonaProfile.persona_key.like("gen-%"),
                *(~check for check in reference_checks),
            )
        ).all()
    )
    if not deletable_ids:
        return 0

    db.execute(
        delete(AiPersonaProfile).where(
            AiPersonaProfile.user_id.in_(deletable_ids)
        )
    )
    db.execute(
        delete(User).where(
            User.id.in_(deletable_ids),
            User.account_type == "ai",
        )
    )
    db.flush()
    return len(deletable_ids)


@router.get(
    "/timeline",
    response_model=list[TimelinePostResponse],
    summary="获取我的朋友圈",
    description=(
        "只返回当前登录用户自己发布的图文帖子，按发布时间从新到旧排列。"
        "每条帖子同时批量返回全部评论与回复，按时间从旧到新排列，"
        "便于首页直接展示完整互动内容；其他账号的内容不会出现在结果中。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def get_timeline(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> list[TimelinePostResponse]:
    rows = db.execute(
        build_post_statement()
        .where(Post.author_id == auth_session.user_id)
        .order_by(Post.created_at.desc(), Post.id.desc())
    ).all()
    unread_counts = get_unread_counts_by_post(
        db,
        auth_session.user_id,
        [post.id for post, *_counts in rows],
    )
    comments_by_post = get_comments_by_post_ids(
        db,
        [post.id for post, *_counts in rows],
    )
    timeline: list[TimelinePostResponse] = []
    for post, comment_count, like_count, ai_comment_count, ai_like_count in rows:
        base = serialize_post(
            post,
            comment_count=int(comment_count),
            like_count=int(like_count),
            ai_comment_count=int(ai_comment_count),
            ai_like_count=int(ai_like_count),
            unread_count=unread_counts.get(post.id, 0),
        )
        timeline.append(
            TimelinePostResponse(
                **base.model_dump(),
                comments=comments_by_post.get(post.id, []),
            )
        )
    return timeline


@router.post(
    "/posts",
    response_model=PostResponse,
    status_code=status.HTTP_201_CREATED,
    summary="发布到我的朋友圈",
    description=(
        f"正文去除首尾空白后最多 {MAX_POST_CONTENT_LENGTH} 个字符，"
        f"最多附带 {MAX_POST_IMAGES} 张已上传图片；"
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
    db.flush()
    try:
        with db.begin_nested():
            enqueue_post_engagement_plan(
                db,
                post=post,
                owner=auth_session.user,
            )
    except Exception as error:
        # AI scheduling/cost configuration must never make publishing fail.
        logger.warning(
            "Failed to enqueue AI engagement plan for post %s (%s)",
            post.id,
            type(error).__name__,
        )
    db.commit()
    return serialize_post(
        post,
        comment_count=0,
        like_count=0,
        ai_comment_count=0,
        ai_like_count=0,
        unread_count=0,
    )


@router.get(
    "/posts/{post_id}",
    response_model=PostDetailResponse,
    summary="获取我的朋友圈详情",
    description=(
        "按帖子 ID 返回当前用户自己的朋友圈内容。"
        "同时返回点赞数量、点赞者昵称、头像和 AI 标识。"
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
) -> PostDetailResponse:
    row = get_post_row(db, post_id, auth_session.user_id)
    if row is None:
        raise APIError(404, "POST_NOT_FOUND", "帖子不存在或已被删除")
    post, comment_count, like_count, ai_comment_count, ai_like_count = row
    likes = db.scalars(
        select(PostLike)
        .options(joinedload(PostLike.user))
        .where(PostLike.post_id == post_id)
        .order_by(PostLike.created_at.desc(), PostLike.id.desc())
    ).all()
    base = serialize_post(
        post,
        comment_count=comment_count,
        like_count=like_count,
        ai_comment_count=ai_comment_count,
        ai_like_count=ai_like_count,
        unread_count=count_unread_interactions(
            db,
            auth_session.user_id,
            post_id,
        ),
    )
    return PostDetailResponse(
        **base.model_dump(),
        likes=[
            PostLikeAuthorResponse(
                id=like.user.id,
                nickname=like.user.nickname,
                avatar_url=like.user.avatar_url or DEFAULT_AVATAR_URL,
                is_ai=like.user.account_type == "ai",
            )
            for like in likes
        ],
    )


@router.get(
    "/posts/{post_id}/comments",
    response_model=list[CommentResponse],
    summary="获取我的朋友圈评论",
    description=(
        "只返回当前用户自己的朋友圈评论，按发布时间从旧到新排列。"
        "回复通过 parentCommentId 和 replyToUser 表示直接回复关系；"
        "author.isAi 表示评论作者是否属于 AI。"
        "帖子不存在或属于其他用户时统一返回 404。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        404: {"model": ErrorResponse, "description": "帖子不存在或不属于当前用户"},
    },
)
def get_post_comments(
    post_id: Annotated[int, Path(ge=1)],
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> list[CommentResponse]:
    require_owned_post(db, post_id, auth_session.user_id)
    comments = db.scalars(
        select(Comment)
        .options(
            joinedload(Comment.author),
            joinedload(Comment.reply_to_user),
            joinedload(Comment.parent_comment),
        )
        .where(Comment.post_id == post_id)
        .order_by(Comment.created_at.asc(), Comment.id.asc())
    ).all()
    return [serialize_comment(comment) for comment in comments]


@router.post(
    "/posts/{post_id}/comments",
    response_model=CommentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="评论或回复我的朋友圈",
    description=(
        "只允许当前用户在自己的朋友圈下发表评论。"
        "不传 parentCommentId 时创建顶层评论；传入时必须是同一条朋友圈下的评论。"
        "当前阶段客户端评论统一由服务端记录为真人来源，不能由请求体伪造 AI 来源。"
        "正文去除首尾空白后最多 500 个字符。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "评论内容为空"},
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        404: {
            "model": ErrorResponse,
            "description": "帖子不存在、不属于当前用户或回复对象不存在",
        },
        422: {"model": ErrorResponse, "description": "评论内容或回复对象 ID 不合法"},
    },
)
def create_post_comment(
    post_id: Annotated[int, Path(ge=1)],
    payload: CommentCreateRequest,
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> CommentResponse:
    post = require_owned_post(db, post_id, auth_session.user_id)

    content = payload.content.strip()
    if not content:
        raise APIError(400, "COMMENT_CONTENT_REQUIRED", "请输入评论内容")
    if len(content) > MAX_COMMENT_CONTENT_LENGTH:
        raise APIError(
            422,
            "COMMENT_CONTENT_TOO_LONG",
            f"评论内容不能超过 {MAX_COMMENT_CONTENT_LENGTH} 个字符",
        )

    parent = None
    if payload.parent_comment_id is not None:
        parent = db.scalar(
            select(Comment)
            .options(joinedload(Comment.author))
            .where(
                Comment.id == payload.parent_comment_id,
                Comment.post_id == post_id,
            )
        )
        if parent is None:
            raise APIError(
                404,
                "COMMENT_NOT_FOUND",
                "回复的评论不存在或不属于这条朋友圈",
            )

    comment = Comment(
        post_id=post.id,
        author_id=auth_session.user_id,
        author=auth_session.user,
        parent_comment_id=parent.id if parent is not None else None,
        reply_to_user_id=parent.author_id if parent is not None else None,
        parent_comment=parent,
        reply_to_user=parent.author if parent is not None else None,
        content=content,
        source="human",
        is_read=True,
    )
    db.add(comment)
    db.flush()
    if parent is not None and parent.author.account_type == "ai":
        try:
            with db.begin_nested():
                enqueue_reply_job_for_human_comment(
                    db,
                    post=post,
                    human_comment=comment,
                    parent_comment=parent,
                    owner=auth_session.user,
                )
        except Exception as error:
            # Saving the user's reply must not depend on AI job scheduling.
            logger.warning(
                "Failed to enqueue AI reply for comment %s (%s)",
                comment.id,
                type(error).__name__,
            )
    db.commit()
    return serialize_comment(comment)


@router.delete(
    "/posts/{post_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除我的朋友圈",
    description=(
        "只允许作者删除自己的朋友圈。"
        "删除时同步清理图片记录、评论、点赞、通知、AI 任务以及仅属于该帖且无剩余引用的生成型角色；"
        "文件清理通过同事务写入的持久化任务执行并在失败或重启后重试；"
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
    generated_persona_ids = collect_generated_persona_ids(db, post_id)
    cleanup_task_ids = record_storage_cleanup_tasks(
        db,
        post_id=post_id,
        image_urls=image_urls,
    )
    delete_post_dependent_rows(db, post_id)
    db.execute(delete(Comment).where(Comment.post_id == post_id))
    db.execute(delete(PostImage).where(PostImage.post_id == post_id))
    db.execute(
        delete(Post).where(
            Post.id == post_id,
            Post.author_id == auth_session.user_id,
        )
    )
    removed_persona_count = delete_unreferenced_generated_personas(
        db,
        generated_persona_ids,
    )
    db.commit()
    logger.info(
        "Deleted post %s and %s unreferenced generated personas",
        post_id,
        removed_persona_count,
    )
    if cleanup_task_ids:
        try:
            process_pending_storage_cleanup_tasks(
                session_factory=lambda: db,
                task_ids=cleanup_task_ids,
            )
        except Exception:
            logger.exception(
                "Immediate storage cleanup after deleting post %s failed; "
                "durable tasks remain for retry",
                post_id,
            )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
