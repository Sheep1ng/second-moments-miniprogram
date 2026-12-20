from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    phone: str = Field(
        description="演示账号标识，只检查去除首尾空格后是否为空。",
        examples=["13800000001"],
    )


class UserResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    phone_masked: str = Field(alias="phoneMasked")
    nickname: str
    avatar_url: str = Field(alias="avatarUrl")
    ai_enabled: bool = Field(alias="aiEnabled")
    created_at: int = Field(alias="createdAt")


class LoginResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    mode: Literal["login", "registration"] = Field(
        description="login 表示已有账号；registration 表示需要先设置昵称。",
    )
    phone_masked: str = Field(alias="phoneMasked")
    token: str | None = Field(
        default=None,
        description="已有手机号登录成功时返回。",
    )
    registration_token: str | None = Field(
        default=None,
        alias="registrationToken",
        description="新手机号的短效注册凭证。",
    )
    registration_expires_at: int | None = Field(
        default=None,
        alias="registrationExpiresAt",
        description="注册凭证过期时间，毫秒时间戳。",
    )
    user: UserResponse | None = None


class RegisterRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    registration_token: str = Field(alias="registrationToken")
    nickname: str = Field(
        description="去除首尾空格后为 1～16 个字符，允许与其他账号或 AI 居民重名。",
        examples=["小林"],
    )


class NicknameUpdateRequest(BaseModel):
    nickname: str = Field(
        description="新的昵称，去除首尾空格后为 1～16 个字符，允许重名。",
        examples=["小林"],
    )


class AiSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    enabled: bool = Field(
        validation_alias=AliasChoices("enabled", "aiEnabled", "ai_enabled"),
        description="是否允许后续为当前账号创建新的 AI 互动任务。",
        examples=[False],
    )


class RegisterResponse(BaseModel):
    token: str
    user: UserResponse


class LogoutResponse(BaseModel):
    success: bool = True


class PostAuthorResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    nickname: str
    avatar_url: str = Field(alias="avatarUrl")
    is_ai: bool = Field(
        alias="isAi",
        description="作者是否属于 AI 居民，由 users.account_type 判定。",
    )


class PostLikeAuthorResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    nickname: str
    avatar_url: str = Field(alias="avatarUrl")
    is_ai: bool = Field(
        alias="isAi",
        description="点赞者是否属于 AI 居民，由 users.account_type 判定。",
    )


class CommentAuthorResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    nickname: str
    avatar_url: str = Field(alias="avatarUrl")
    is_ai: bool = Field(
        alias="isAi",
        description="评论作者是否属于 AI 居民，由 users.account_type 判定。",
    )


class PostImageResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    url: str
    width: int
    height: int
    sort_order: int = Field(alias="sortOrder")


class CommentResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    post_id: int = Field(alias="postId")
    author: CommentAuthorResponse
    parent_comment_id: int | None = Field(alias="parentCommentId")
    group_id: str | None = Field(
        alias="groupId",
        description="同一逻辑评论的多段发言共享该标识；单条旧评论可为空。",
    )
    part_index: int = Field(alias="partIndex", ge=0)
    reply_to_user_id: int | None = Field(alias="replyToUserId")
    reply_to_user: CommentAuthorResponse | None = Field(alias="replyToUser")
    content: str
    source: Literal["human", "ai"]
    is_read: bool = Field(alias="isRead")
    created_at: int = Field(alias="createdAt")


class PostResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    author_id: int = Field(alias="authorId")
    author: PostAuthorResponse
    content: str
    images: list[PostImageResponse]
    created_at: int = Field(alias="createdAt")
    like_count: int = Field(alias="likeCount")
    ai_like_count: int = Field(
        alias="aiLikeCount",
        description="点赞者中属于 AI 居民的数量。",
        ge=0,
    )
    comment_count: int = Field(alias="commentCount")
    ai_comment_count: int = Field(
        alias="aiCommentCount",
        description=(
            "由 AI 居民生成的逻辑评论和回复数量；同一角色同一次发言拆成的多段只计一条。"
        ),
        ge=0,
    )
    unread_count: int = Field(alias="unreadCount")


class TimelinePostResponse(PostResponse):
    comments: list[CommentResponse] = Field(
        default_factory=list,
        description=(
            "该朋友圈下的全部评论与回复，按创建时间从旧到新排列；"
            "首页直接使用该字段展示完整互动内容。"
        ),
    )


class PostDetailResponse(PostResponse):
    likes: list[PostLikeAuthorResponse]


class PostImageCreateRequest(BaseModel):
    url: str = Field(
        min_length=1,
        max_length=2048,
        description="POST /api/uploads 返回的图片 URL。",
    )
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class PostCreateRequest(BaseModel):
    content: str = Field(
        default="",
        description="帖子正文；正文和图片至少要有一项。",
    )
    images: list[PostImageCreateRequest] = Field(
        default_factory=list,
        description="按展示顺序提交的上传图片，最多 9 张。",
    )


class CommentCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    content: str = Field(
        description="评论或回复内容；提交前会去除首尾空白。",
    )
    parent_comment_id: int | None = Field(
        default=None,
        gt=0,
        alias="parentCommentId",
        description="被回复评论 ID；为空时创建顶层评论。",
    )


class UnreadCountResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    unread_count: int = Field(alias="unreadCount", ge=0)


class InteractionActorResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    nickname: str
    avatar_url: str = Field(alias="avatarUrl")
    is_ai: bool = Field(alias="isAi")


class InteractionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int = Field(
        description=(
            "互动记录 ID；有对应通知时优先使用通知 ID，"
            "否则使用点赞或评论 ID。eventId 在列表中始终唯一。"
        )
    )
    event_id: str = Field(alias="eventId")
    notification_id: int | None = Field(alias="notificationId")
    type: Literal["like", "comment", "reply"]
    post_id: int = Field(alias="postId")
    comment_id: int | None = Field(alias="commentId")
    actor: InteractionActorResponse
    content: str | None = None
    created_at: int = Field(alias="createdAt")
    read_at: int | None = Field(alias="readAt")
    is_read: bool = Field(alias="isRead")


class InteractionReadRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    post_id: int | None = Field(
        default=None,
        gt=0,
        alias="postId",
        description="只将这条朋友圈下的互动标为已读。",
    )
    notification_ids: list[Annotated[int, Field(gt=0)]] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "notificationIds",
            "interactionIds",
            "ids",
            "notification_ids",
        ),
        description="只将指定通知及其对应的点赞或评论标为已读。",
    )


class InteractionReadResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    updated_count: int = Field(alias="updatedCount", ge=0)
    unread_count: int = Field(alias="unreadCount", ge=0)


class UploadResponse(BaseModel):
    url: str
    width: int
    height: int


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


class HealthResponse(BaseModel):
    status: str
