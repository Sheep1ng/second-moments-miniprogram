from __future__ import annotations

import time

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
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
