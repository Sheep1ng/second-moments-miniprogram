from __future__ import annotations

import hashlib
import secrets
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session as OrmSession, joinedload

from .database import get_db
from .errors import APIError
from .models import Session as AuthSession

bearer_scheme = HTTPBearer(
    auto_error=False,
    bearerFormat="opaque",
    description=(
        "粘贴登录或注册响应中的 token 本身，不要添加 Bearer 前缀，也不要使用 "
        "registrationToken。Authorize 后请求会自动发送 Authorization: Bearer <token>。"
    ),
)


def create_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_bearer_value(value: str) -> str:
    token = value.strip()
    if token.lower().startswith("bearer "):
        return token[7:].strip()
    return token


def get_current_session(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    db: Annotated[OrmSession, Depends(get_db)],
) -> AuthSession:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise APIError(401, "UNAUTHORIZED", "请先登录")

    raw_token = normalize_bearer_value(credentials.credentials)
    auth_session = db.scalar(
        select(AuthSession)
        .options(joinedload(AuthSession.user))
        .where(AuthSession.token_hash == token_digest(raw_token))
    )
    if auth_session is None:
        raise APIError(401, "INVALID_TOKEN", "登录状态已失效，请重新登录")
    if auth_session.user.account_type != "human":
        raise APIError(
            403,
            "ACCOUNT_NOT_LOGINABLE",
            "AI 居民账号不能登录或调用用户接口",
        )

    return auth_session
