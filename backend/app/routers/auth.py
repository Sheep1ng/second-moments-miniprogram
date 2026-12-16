from __future__ import annotations

import os
import unicodedata
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession

from ..ai.jobs import cancel_pending_jobs_for_user
from ..database import get_db
from ..errors import APIError
from ..models import PendingRegistration, Session as AuthSession, User, now_ms
from ..schemas import (
    AiSettingsUpdateRequest,
    ErrorResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    NicknameUpdateRequest,
    RegisterRequest,
    RegisterResponse,
    UserResponse,
)
from ..security import create_token, get_current_session, token_digest

router = APIRouter(prefix="/api/auth", tags=["auth"])
users_router = APIRouter(prefix="/api/users", tags=["users"])

DEFAULT_NICKNAME_LENGTH = 16
REGISTRATION_TOKEN_TTL_MS = int(
    os.getenv("COMMUNITY_REGISTRATION_TOKEN_TTL_SECONDS", "600")
) * 1000


def mask_phone(phone: str) -> str:
    if len(phone) <= 7:
        return "*" * len(phone)
    return f"{phone[:3]}{'*' * (len(phone) - 7)}{phone[-4:]}"


def normalize_nickname(nickname: str) -> str:
    return unicodedata.normalize("NFKC", nickname).strip().casefold()


def validate_nickname(raw_nickname: str) -> str:
    nickname = raw_nickname.strip()
    if not nickname:
        raise APIError(400, "NICKNAME_REQUIRED", "请输入昵称")
    if len(nickname) > DEFAULT_NICKNAME_LENGTH:
        raise APIError(
            422,
            "NICKNAME_TOO_LONG",
            f"昵称不能超过 {DEFAULT_NICKNAME_LENGTH} 个字符",
        )
    return nickname


def serialize_user(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        phone_masked=mask_phone(user.phone),
        nickname=user.nickname,
        avatar_url=user.avatar_url,
        ai_enabled=user.ai_enabled,
        created_at=user.created_at,
    )


def add_login_session(db: OrmSession, user: User) -> str:
    raw_token = create_token()
    db.add(
        AuthSession(
            user_id=user.id,
            token_hash=token_digest(raw_token),
        )
    )
    return raw_token


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="手机号登录或开始注册",
    description=(
        "只检查手机号去除首尾空格后是否为空，不校验格式、长度、号段或真实性。"
        "已有手机号直接返回登录 Token；新手机号返回短效 registrationToken。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "手机号为空"},
        409: {"model": ErrorResponse, "description": "账号状态冲突"},
    },
)
def login(
    payload: LoginRequest,
    db: Annotated[OrmSession, Depends(get_db)],
) -> LoginResponse:
    phone = payload.phone.strip()
    if not phone:
        raise APIError(400, "PHONE_REQUIRED", "请输入手机号")

    user = db.scalar(select(User).where(User.phone == phone))
    if user is not None and user.account_type != "human":
        raise APIError(
            409,
            "ACCOUNT_NOT_LOGINABLE",
            "AI 居民账号不能通过手机号登录",
        )
    if user is not None:
        db.execute(delete(PendingRegistration).where(PendingRegistration.phone == phone))
        raw_token = add_login_session(db, user)
        db.commit()
        return LoginResponse(
            mode="login",
            phone_masked=mask_phone(phone),
            token=raw_token,
            user=serialize_user(user),
        )

    raw_registration_token = create_token()
    expires_at = now_ms() + REGISTRATION_TOKEN_TTL_MS
    pending_values = {
        "phone": phone,
        "token_hash": token_digest(raw_registration_token),
        "expires_at": expires_at,
        "created_at": now_ms(),
    }
    statement = insert(PendingRegistration).values(**pending_values)
    statement = statement.on_conflict_do_update(
        index_elements=[PendingRegistration.phone],
        set_={
            "token_hash": statement.excluded.token_hash,
            "expires_at": statement.excluded.expires_at,
            "created_at": statement.excluded.created_at,
        },
    )
    db.execute(statement)
    db.commit()

    return LoginResponse(
        mode="registration",
        phone_masked=mask_phone(phone),
        registration_token=raw_registration_token,
        registration_expires_at=expires_at,
    )


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="设置昵称并完成注册",
    description=(
        "使用新手机号登录时返回的短效 registrationToken 创建用户。"
        "昵称去除首尾空格后必须为 1～16 个字符；允许与其他用户或 AI 居民重名。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "昵称为空"},
        401: {"model": ErrorResponse, "description": "注册凭证无效或过期"},
        409: {"model": ErrorResponse, "description": "手机号已完成注册"},
        422: {"model": ErrorResponse, "description": "昵称不合法"},
    },
)
def register(
    payload: RegisterRequest,
    db: Annotated[OrmSession, Depends(get_db)],
) -> RegisterResponse:
    registration_token = payload.registration_token.strip()
    if not registration_token:
        raise APIError(401, "INVALID_REGISTRATION_TOKEN", "注册凭证无效，请重新登录")

    pending = db.scalar(
        select(PendingRegistration).where(
            PendingRegistration.token_hash == token_digest(registration_token)
        )
    )
    if pending is None:
        raise APIError(401, "INVALID_REGISTRATION_TOKEN", "注册凭证无效，请重新登录")
    if pending.expires_at <= now_ms():
        db.delete(pending)
        db.commit()
        raise APIError(401, "EXPIRED_REGISTRATION_TOKEN", "注册凭证已过期，请重新登录")

    nickname = validate_nickname(payload.nickname)
    nickname_normalized = normalize_nickname(nickname)

    user = User(
        phone=pending.phone,
        nickname=nickname,
        nickname_normalized=nickname_normalized,
        account_type="human",
        ai_enabled=True,
    )
    db.add(user)
    try:
        db.flush()
        db.delete(pending)
        raw_token = add_login_session(db, user)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise APIError(
            409,
            "REGISTRATION_CONFLICT",
            "该手机号已完成注册，请重新登录",
        ) from None

    return RegisterResponse(token=raw_token, user=serialize_user(user))


@router.get(
    "/me",
    response_model=UserResponse,
    summary="获取当前登录用户",
    description="校验 Bearer Token，并返回该设备会话对应的用户。",
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def get_me(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
) -> UserResponse:
    return serialize_user(auth_session.user)


@users_router.patch(
    "/me",
    response_model=UserResponse,
    summary="修改当前账号昵称",
    description=(
        "修改当前 Bearer Token 对应账号的昵称。"
        "昵称去除首尾空格后必须为 1～16 个字符；"
        "所有账号（包括真人用户与 AI 居民）均允许使用相同昵称。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "昵称为空"},
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        422: {"model": ErrorResponse, "description": "昵称不合法"},
    },
)
def update_me(
    payload: NicknameUpdateRequest,
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> UserResponse:
    nickname = validate_nickname(payload.nickname)
    user = auth_session.user
    user.nickname = nickname
    user.nickname_normalized = normalize_nickname(nickname)
    db.commit()
    return serialize_user(user)


@users_router.patch(
    "/me/ai-settings",
    response_model=UserResponse,
    summary="更新 AI 居民互动开关",
    description=(
        "保存当前账号是否允许创建新的 AI 互动。"
        "关闭后不再创建新任务，并取消当前账号尚未执行的互动任务。"
    ),
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
        422: {"model": ErrorResponse, "description": "开关状态不合法"},
    },
)
def update_ai_settings(
    payload: AiSettingsUpdateRequest,
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> UserResponse:
    user = auth_session.user
    user.ai_enabled = payload.enabled
    if not payload.enabled:
        cancel_pending_jobs_for_user(db, user.id)
    db.commit()
    return serialize_user(user)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="注销当前设备 Token",
    description="只删除当前请求使用的会话，不影响同一账号在其他设备上的 Token。",
    responses={
        401: {"model": ErrorResponse, "description": "Token 无效或已注销"},
    },
)
def logout(
    auth_session: Annotated[AuthSession, Depends(get_current_session)],
    db: Annotated[OrmSession, Depends(get_db)],
) -> LogoutResponse:
    db.delete(auth_session)
    db.commit()
    return LogoutResponse()
