import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .database import init_db
from .dev_sync import (
    auto_sync_enabled,
    sync_miniprogram_api_base_url,
    watch_miniprogram_api_base_url,
)
from .routers.auth import router as auth_router
from .routers.posts import router as posts_router
from .routers.uploads import UPLOAD_DIR
from .routers.uploads import router as uploads_router
from .schemas import ErrorResponse, HealthResponse

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    sync_task: asyncio.Task[None] | None = None
    if auto_sync_enabled():
        sync_result = await asyncio.to_thread(sync_miniprogram_api_base_url)
        if sync_result is None:
            logger.warning("无法检测局域网 IPv4，config.js 中的 API 地址保持不变")
        else:
            logger.info("小程序开发地址已同步：%s", sync_result.current_url)
        sync_task = asyncio.create_task(watch_miniprogram_api_base_url())

    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
            with suppress(asyncio.CancelledError):
                await sync_task


app = FastAPI(
    title="Community API",
    description=(
        "Community mini program backend. "
        "Use /docs to exercise authentication, image uploads and shared posts."
    ),
    version="0.4.0",
    lifespan=lifespan,
)

app.include_router(auth_router)
app.include_router(posts_router)
app.include_router(uploads_router)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


@app.get(
    "/api/health",
    response_model=HealthResponse,
    tags=["system"],
    summary="Check service health",
    responses={500: {"model": ErrorResponse}},
)
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok")
