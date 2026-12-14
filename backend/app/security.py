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
    description="登录接口返回的 Token，格式为 Authorization: Bearer <token>。",
)


def create_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_current_session(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    db: Annotated[OrmSession, Depends(get_db)],
) -> AuthSession:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise APIError(401, "UNAUTHORIZED", "请先登录")

    auth_session = db.scalar(
        select(AuthSession)
        .options(joinedload(AuthSession.user))
        .where(AuthSession.token_hash == token_digest(credentials.credentials))
    )
    if auth_session is None:
        raise APIError(401, "INVALID_TOKEN", "登录状态已失效，请重新登录")

    return auth_session
