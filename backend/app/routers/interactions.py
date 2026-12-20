from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends
from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session as OrmSession, joinedload

from ..database import get_db
from ..errors import APIError
from ..models import (
    DEFAULT_AVATAR_URL,
    Comment,
    Notification,
    Post,
    PostLike,
    Session as AuthSession,
    User,
    now_ms,
)
from ..schemas import (
    ErrorResponse,
    InteractionActorResponse,
    InteractionReadRequest,
    InteractionReadResponse,
    InteractionResponse,
    UnreadCountResponse,
)
from ..security import get_current_session

router = APIRouter(prefix="/api/me/interactions", tags=["interactions"])


def _get_unread_counts_by_post(
    db: OrmSession,
    owner_user_id: int,
    post_ids: list[int] | None = None,
) -> dict[int, int]:
    if post_ids is not None and not post_ids:
        return {}

    counts: dict[int, int] = {}

    notification_conditions = [
        Post.author_id == owner_user_id,
        Notification.user_id == owner_user_id,
        Notification.read_at.is_(None),
    ]
    if post_ids is not None:
        notification_conditions.append(Notification.post_id.in_(post_ids))
    notification_rows = db.execute(
        select(Notification.post_id, func.count(Notification.id))
        .join(Post, Post.id == Notification.post_id)
        .where(*notification_conditions)
        .group_by(Notification.post_id)
    ).all()
    for post_id, count in notification_rows:
        counts[int(post_id)] = counts.get(int(post_id), 0) + int(count)

    # A manually inserted like may not have a matching notification yet.
    # Count it as unread unless a notification already represents the event.
    like_notification_exists = exists(
        select(Notification.id).where(
            Notification.user_id == owner_user_id,
            Notification.post_id == PostLike.post_id,
            Notification.actor_user_id == PostLike.user_id,
            Notification.type == "like",
        )
    ).correlate(PostLike)
    like_conditions = [
        Post.author_id == owner_user_id,
        PostLike.is_read.is_(False),
        ~like_notification_exists,
    ]
    if post_ids is not None:
        like_conditions.append(PostLike.post_id.in_(post_ids))
    like_rows = db.execute(
        select(PostLike.post_id, func.count(PostLike.id))
        .join(Post, Post.id == PostLike.post_id)
        .where(*like_conditions)
        .group_by(PostLike.post_id)
    ).all()
    for post_id, count in like_rows:
        counts[int(post_id)] = counts.get(int(post_id), 0) + int(count)

    # Older AI comments may also exist without a notification row.
    comment_notification_exists = exists(
        select(Notification.id).where(
            Notification.user_id == owner_user_id,
            Notification.post_id == Comment.post_id,
            Notification.comment_id == Comment.id,
            Notification.type.in_(("comment", "reply")),
        )
    ).correlate(Comment)
    comment_conditions = [
        Post.author_id == owner_user_id,
        Comment.source == "ai",
        Comment.part_index == 0,
        Comment.is_read.is_(False),
        ~comment_notification_exists,
    ]
    if post_ids is not None:
        comment_conditions.append(Comment.post_id.in_(post_ids))
    comment_rows = db.execute(
        select(Comment.post_id, func.count(Comment.id))
        .join(Post, Post.id == Comment.post_id)
        .where(*comment_conditions)
        .group_by(Comment.post_id)
    ).all()
    for post_id, count in comment_rows:
        counts[int(post_id)] = counts.get(int(post_id), 0) + int(count)

    return counts


def get_unread_counts_by_post(
    db: OrmSession,
    owner_user_id: int,
    post_ids: list[int],
) -> dict[int, int]:
    return _get_unread_counts_by_post(db, owner_user_id, post_ids)


def count_unread_interactions(
    db: OrmSession,
    owner_user_id: int,
    post_id: int | None = None,
) -> int:
    post_ids = [post_id] if post_id is not None else None
    return sum(
        _get_unread_counts_by_post(db, owner_user_id, post_ids).values()
    )


def serialize_actor(user: User) -> InteractionActorResponse:
    return InteractionActorResponse(
        id=user.id,
        nickname=user.nickname,
        avatar_url=user.avatar_url or DEFAULT_AVATAR_URL,
        is_ai=user.account_type == "ai",
    )


def _serialize_notification(notification: Notification) -> InteractionResponse:
    content = None
    if notification.comment is not None:
        content = notification.comment.content
    return InteractionResponse(
        id=notification.id,
        event_id=f"notification:{notification.id}",
        notification_id=notification.id,
        type=notification.type,
        post_id=notification.post_id,
        comment_id=notification.comment_id,
        actor=serialize_actor(notification.actor),
        content=content,
        created_at=notification.created_at,
        read_at=notification.read_at,
        is_read=notification.read_at is not None,
    )


def _select_owned_post(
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


def _mark_post_read(
    db: OrmSession,
    post_id: int,
    owner_user_id: int,
    read_at: int,
) -> None:
    db.execute(
        update(Notification)
        .where(
            Notification.user_id == owner_user_id,
            Notification.post_id == post_id,
            Notification.read_at.is_(None),
        )
        .values(read_at=read_at)
    )
    db.execute(
        update(PostLike)
        .where(PostLike.post_id == post_id)
        .values(is_read=True)
    )
    db.execute(
        update(Comment)
        .where(Comment.post_id == post_id)
        .values(is_read=True)
    )


@router.get(
    "/unread-count",
    response_model=UnreadCountResponse,
    summary="获取未读互动数量",
    description=(
        "统计当前用户自己的朋友圈中尚未阅读的点赞、评论和回复。"
        "优先以 notifications.read_at 为准；"
        "没有通知记录的点赞或 AI 评论按各自的 is_read 兜底统计。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def get_unread_interaction_count(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> UnreadCountResponse:
    return UnreadCountResponse(
        unread_count=count_unread_interactions(db, auth_session.user_id)
    )


@router.get(
    "",
    response_model=list[InteractionResponse],
    summary="获取我的互动列表",
    description=(
        "返回当前用户自己的朋友圈收到的点赞、评论和回复，按时间从新到旧排列。"
        "其他账号的互动与帖子不会出现在结果中。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def get_interactions(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> list[InteractionResponse]:
    owner_user_id = auth_session.user_id
    notifications = db.scalars(
        select(Notification)
        .join(Post, Post.id == Notification.post_id)
        .options(
            joinedload(Notification.actor),
            joinedload(Notification.post),
            joinedload(Notification.comment),
        )
        .where(
            Post.author_id == owner_user_id,
            Notification.user_id == owner_user_id,
        )
        .order_by(Notification.created_at.desc(), Notification.id.desc())
    ).all()

    interactions = [
        _serialize_notification(notification) for notification in notifications
    ]
    represented_likes = {
        (notification.post_id, notification.actor_user_id)
        for notification in notifications
        if notification.type == "like"
    }
    represented_comments = {
        notification.comment_id
        for notification in notifications
        if notification.comment_id is not None
    }

    likes = db.scalars(
        select(PostLike)
        .join(Post, Post.id == PostLike.post_id)
        .options(joinedload(PostLike.user))
        .where(Post.author_id == owner_user_id)
    ).all()
    for like in likes:
        if (like.post_id, like.user_id) in represented_likes:
            continue
        interactions.append(
            InteractionResponse(
                id=like.id,
                event_id=f"like:{like.id}",
                notification_id=None,
                type="like",
                post_id=like.post_id,
                comment_id=None,
                actor=serialize_actor(like.user),
                content=None,
                created_at=like.created_at,
                read_at=None,
                is_read=like.is_read,
            )
        )

    comments = db.scalars(
        select(Comment)
        .join(Post, Post.id == Comment.post_id)
        .options(joinedload(Comment.author))
        .where(
            Post.author_id == owner_user_id,
            Comment.source == "ai",
            Comment.part_index == 0,
        )
    ).all()
    for comment in comments:
        if comment.id in represented_comments:
            continue
        interactions.append(
            InteractionResponse(
                id=comment.id,
                event_id=f"comment:{comment.id}",
                notification_id=None,
                type="reply" if comment.parent_comment_id else "comment",
                post_id=comment.post_id,
                comment_id=comment.id,
                actor=serialize_actor(comment.author),
                content=comment.content,
                created_at=comment.created_at,
                read_at=None,
                is_read=comment.is_read,
            )
        )

    interactions.sort(
        key=lambda interaction: (interaction.created_at, interaction.event_id),
        reverse=True,
    )
    return interactions


@router.post(
    "/read",
    response_model=InteractionReadResponse,
    summary="标记互动为已读",
    description=(
        "可传 postId 标记单条朋友圈的相关互动，"
        "可传 notificationIds 标记指定互动，"
        "两者都不传或请求体为空时标记当前账号的全部互动。"
        "标记时会同步更新通知 read_at、点赞 is_read 和评论 is_read。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        404: {"model": ErrorResponse, "description": "指定帖子不存在或不属于当前用户"},
        422: {"model": ErrorResponse, "description": "已读范围参数不合法"},
    },
)
def mark_interactions_read(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
    payload: Annotated[InteractionReadRequest | None, Body()] = None,
) -> InteractionReadResponse:
    owner_user_id = auth_session.user_id
    unread_before = count_unread_interactions(db, owner_user_id)
    read_at = now_ms()

    post_id = payload.post_id if payload is not None else None
    notification_ids = (
        payload.notification_ids if payload is not None else None
    )
    mark_all = post_id is None and notification_ids is None

    if mark_all:
        owned_post_ids = select(Post.id).where(
            Post.author_id == owner_user_id
        )
        db.execute(
            update(Notification)
            .where(
                Notification.user_id == owner_user_id,
                Notification.post_id.in_(owned_post_ids),
                Notification.read_at.is_(None),
            )
            .values(read_at=read_at)
        )
        db.execute(
            update(PostLike)
            .where(
                PostLike.post_id.in_(owned_post_ids),
                PostLike.is_read.is_(False),
            )
            .values(is_read=True)
        )
        db.execute(
            update(Comment)
            .where(
                Comment.post_id.in_(owned_post_ids),
                Comment.is_read.is_(False),
            )
            .values(is_read=True)
        )
    else:
        if post_id is not None:
            _select_owned_post(db, post_id, owner_user_id)
            _mark_post_read(db, post_id, owner_user_id, read_at)

        if notification_ids is not None and notification_ids:
            requested_ids = list(dict.fromkeys(notification_ids))
            selected_notifications = db.scalars(
                select(Notification)
                .join(Post, Post.id == Notification.post_id)
                .where(
                    Notification.id.in_(requested_ids),
                    Notification.user_id == owner_user_id,
                    Post.author_id == owner_user_id,
                )
            ).all()
            selected_ids = [
                notification.id for notification in selected_notifications
            ]
            if selected_ids:
                db.execute(
                    update(Notification)
                    .where(
                        Notification.id.in_(selected_ids),
                        Notification.read_at.is_(None),
                    )
                    .values(read_at=read_at)
                )

            like_keys: set[tuple[int, int]] = set()
            comment_ids: set[int] = set()
            for notification in selected_notifications:
                if notification.type == "like":
                    like_keys.add(
                        (notification.post_id, notification.actor_user_id)
                    )
                if notification.comment_id is not None:
                    comment_ids.add(notification.comment_id)

            for selected_post_id, actor_user_id in like_keys:
                db.execute(
                    update(PostLike)
                    .where(
                        PostLike.post_id == selected_post_id,
                        PostLike.user_id == actor_user_id,
                        PostLike.is_read.is_(False),
                    )
                    .values(is_read=True)
                )
            if comment_ids:
                db.execute(
                    update(Comment)
                    .where(
                        Comment.id.in_(comment_ids),
                        Comment.is_read.is_(False),
                    )
                    .values(is_read=True)
                )

    db.commit()
    unread_after = count_unread_interactions(db, owner_user_id)
    return InteractionReadResponse(
        updated_count=max(0, unread_before - unread_after),
        unread_count=unread_after,
    )
