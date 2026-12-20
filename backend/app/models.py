from __future__ import annotations

import time

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base

DEFAULT_AVATAR_URL = "/assets/icons/default-avatar.png"


def now_ms() -> int:
    return int(time.time() * 1000)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "account_type IN ('human', 'ai')",
            name="ck_users_account_type",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    phone: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    nickname: Mapped[str] = mapped_column(String(16), nullable=False)
    nickname_normalized: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        index=True,
    )
    avatar_url: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default=DEFAULT_AVATAR_URL,
        server_default=DEFAULT_AVATAR_URL,
    )
    account_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="human",
        server_default=text("'human'"),
    )
    ai_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)

    sessions: Mapped[list["Session"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    posts: Mapped[list["Post"]] = relationship(
        back_populates="author",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    comments: Mapped[list["Comment"]] = relationship(
        back_populates="author",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="Comment.author_id",
    )
    post_likes: Mapped[list["PostLike"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    notifications: Mapped[list["Notification"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="Notification.user_id",
    )
    actor_notifications: Mapped[list["Notification"]] = relationship(
        back_populates="actor",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="Notification.actor_user_id",
    )
    ai_persona_profile: Mapped["AiPersonaProfile | None"] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    assigned_ai_jobs: Mapped[list["AiEngagementJob"]] = relationship(
        back_populates="persona_user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="AiEngagementJob.persona_user_id",
    )
    owned_ai_jobs: Mapped[list["AiEngagementJob"]] = relationship(
        back_populates="owner_user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="AiEngagementJob.owner_user_id",
    )


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)

    user: Mapped[User] = relationship(back_populates="sessions")


class PendingRegistration(Base):
    __tablename__ = "pending_registrations"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    phone: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )
    expires_at: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)


class AiPersonaProfile(Base):
    __tablename__ = "ai_persona_profiles"
    __table_args__ = (
        CheckConstraint(
            "like_probability >= 0 AND like_probability <= 1",
            name="ck_ai_persona_profiles_like_probability",
        ),
        CheckConstraint(
            "comment_probability >= 0 AND comment_probability <= 1",
            name="ck_ai_persona_profiles_comment_probability",
        ),
        CheckConstraint(
            "min_delay_seconds >= 0",
            name="ck_ai_persona_profiles_min_delay",
        ),
        CheckConstraint(
            "max_delay_seconds >= min_delay_seconds",
            name="ck_ai_persona_profiles_delay_range",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    persona_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )
    bio: Mapped[str] = mapped_column(Text, nullable=False)
    personality: Mapped[str] = mapped_column(Text, nullable=False)
    interests_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    tone: Mapped[str] = mapped_column(Text, nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    active_hours_json: Mapped[list[dict[str, str]]] = mapped_column(
        JSON,
        nullable=False,
    )
    like_probability: Mapped[float] = mapped_column(Float, nullable=False)
    comment_probability: Mapped[float] = mapped_column(Float, nullable=False)
    min_delay_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=10,
        server_default=text("10"),
    )
    max_delay_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=45,
        server_default=text("45"),
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)
    updated_at: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=now_ms,
        onupdate=now_ms,
    )

    user: Mapped[User] = relationship(back_populates="ai_persona_profile")


class PostGeneratedPersona(Base):
    """Trace which per-post generated virtual partners belong to a post."""

    __tablename__ = "post_generated_personas"
    __table_args__ = (
        Index(
            "ix_post_generated_personas_persona_user_id",
            "persona_user_id",
            unique=True,
        ),
    )

    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        primary_key=True,
    )
    persona_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)


class Post(Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    author_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms, index=True)

    author: Mapped[User] = relationship(back_populates="posts")
    images: Mapped[list["PostImage"]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="PostImage.sort_order",
    )
    comments: Mapped[list["Comment"]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    likes: Mapped[list["PostLike"]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    notifications: Mapped[list["Notification"]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    ai_engagement_jobs: Mapped[list["AiEngagementJob"]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class PostImage(Base):
    __tablename__ = "post_images"
    __table_args__ = (
        UniqueConstraint("post_id", "sort_order", name="uq_post_images_post_sort"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    width: Mapped[int] = mapped_column(nullable=False)
    height: Mapped[int] = mapped_column(nullable=False)
    sort_order: Mapped[int] = mapped_column(nullable=False, default=0)

    post: Mapped[Post] = relationship(back_populates="images")


class Comment(Base):
    __tablename__ = "comments"
    __table_args__ = (
        CheckConstraint("source IN ('human', 'ai')", name="ck_comments_source"),
        Index("ix_comments_post_created", "post_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
    )
    author_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_comment_id: Mapped[int | None] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    group_key: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        index=True,
    )
    part_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    reply_to_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="human",
        server_default=text("'human'"),
    )
    is_read: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)

    post: Mapped[Post] = relationship(back_populates="comments")
    author: Mapped[User] = relationship(
        back_populates="comments",
        foreign_keys=[author_id],
    )
    parent_comment: Mapped[Comment | None] = relationship(
        remote_side=[id],
        back_populates="replies",
        foreign_keys=[parent_comment_id],
    )
    replies: Mapped[list[Comment]] = relationship(
        back_populates="parent_comment",
        foreign_keys=[parent_comment_id],
        passive_deletes=True,
    )
    reply_to_user: Mapped[User | None] = relationship(
        foreign_keys=[reply_to_user_id],
    )
    notifications: Mapped[list["Notification"]] = relationship(
        back_populates="comment",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    targeted_ai_jobs: Mapped[list["AiEngagementJob"]] = relationship(
        back_populates="target_comment",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AiEngagementJob(Base):
    __tablename__ = "ai_engagement_jobs"
    __table_args__ = (
        CheckConstraint(
            "job_type IN ('like', 'comment', 'reply')",
            name="ck_ai_engagement_jobs_job_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed', 'cancelled')",
            name="ck_ai_engagement_jobs_status",
        ),
        CheckConstraint(
            "attempts >= 0",
            name="ck_ai_engagement_jobs_attempts",
        ),
        CheckConstraint(
            "("
            "job_type = 'reply' AND target_comment_id IS NOT NULL"
            ") OR ("
            "job_type IN ('like', 'comment') AND target_comment_id IS NULL"
            ")",
            name="ck_ai_engagement_jobs_target_comment",
        ),
        Index(
            "ix_ai_engagement_jobs_status_run_after",
            "status",
            "run_after",
        ),
        Index(
            "ix_ai_engagement_jobs_post_status",
            "post_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(16), nullable=False)
    persona_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_comment_id: Mapped[int | None] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    comment_group_key: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        index=True,
    )
    part_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    part_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    dedupe_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        unique=True,
        index=True,
    )
    run_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    content_brief: Mapped[str | None] = mapped_column(Text, nullable=True)
    audience_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)
    finished_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    persona_user: Mapped[User] = relationship(
        back_populates="assigned_ai_jobs",
        foreign_keys=[persona_user_id],
    )
    owner_user: Mapped[User] = relationship(
        back_populates="owned_ai_jobs",
        foreign_keys=[owner_user_id],
    )
    post: Mapped[Post] = relationship(back_populates="ai_engagement_jobs")
    target_comment: Mapped[Comment | None] = relationship(
        back_populates="targeted_ai_jobs"
    )


class AiPostEngagementPlan(Base):
    """Model-planned engagement outline created before concrete jobs."""

    __tablename__ = "ai_post_engagement_plans"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed', 'cancelled')",
            name="ck_ai_post_engagement_plans_status",
        ),
        CheckConstraint(
            "attempts >= 0",
            name="ck_ai_post_engagement_plans_attempts",
        ),
        UniqueConstraint("post_id", name="uq_ai_post_engagement_plans_post"),
        Index(
            "ix_ai_post_engagement_plans_status_run_after",
            "status",
            "run_after",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    run_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    like_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    comment_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    topic_tags_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
    comment_directions_json: Mapped[list[dict[str, str]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)
    finished_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class StorageCleanupTask(Base):
    """Durable post-commit cleanup work for files that must not live in a DB transaction."""

    __tablename__ = "storage_cleanup_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')",
            name="ck_storage_cleanup_tasks_status",
        ),
        CheckConstraint(
            "attempts >= 0",
            name="ck_storage_cleanup_tasks_attempts",
        ),
        UniqueConstraint(
            "post_id",
            "image_url",
            name="uq_storage_cleanup_tasks_post_url",
        ),
        Index(
            "ix_storage_cleanup_tasks_status_retry",
            "status",
            "next_retry_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    image_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    next_retry_at: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=now_ms,
        index=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)
    updated_at: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=now_ms,
        onupdate=now_ms,
    )
    finished_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class AiModelUsage(Base):
    """Persistent daily/per-post budget counter; deliberately has no user FK."""

    __tablename__ = "ai_model_usage"
    __table_args__ = (
        CheckConstraint("call_count >= 0", name="ck_ai_model_usage_call_count"),
    )

    scope_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    call_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    updated_at: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=now_ms,
    )


class PostLike(Base):
    __tablename__ = "post_likes"
    __table_args__ = (
        UniqueConstraint(
            "post_id",
            "user_id",
            name="uq_post_likes_post_user",
        ),
        Index("ix_post_likes_post_created", "post_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)
    is_read: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )

    post: Mapped[Post] = relationship(back_populates="likes")
    user: Mapped[User] = relationship(back_populates="post_likes")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "type IN ('like', 'comment', 'reply')",
            name="ck_notifications_type",
        ),
        Index(
            "ix_notifications_user_read_created",
            "user_id",
            "read_at",
            "created_at",
        ),
        Index("ix_notifications_post", "post_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
    )
    comment_id: Mapped[int | None] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False, default=now_ms)
    read_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    user: Mapped[User] = relationship(
        back_populates="notifications",
        foreign_keys=[user_id],
    )
    actor: Mapped[User] = relationship(
        back_populates="actor_notifications",
        foreign_keys=[actor_user_id],
    )
    post: Mapped[Post] = relationship(back_populates="notifications")
    comment: Mapped[Comment | None] = relationship(back_populates="notifications")
