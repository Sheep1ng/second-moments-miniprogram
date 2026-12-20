import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .ai.scheduler import run_ai_scheduler, scheduler_is_enabled
from .database import init_db
from .routers.auth import router as auth_router
from .routers.auth import users_router
from .routers.interactions import router as interactions_router
from .routers.posts import router as posts_router
from .routers.uploads import UPLOAD_DIR
from .routers.uploads import router as uploads_router
from .schemas import ErrorResponse, HealthResponse
from .storage_cleanup import process_pending_storage_cleanup_tasks


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    process_pending_storage_cleanup_tasks()
    stop_event: asyncio.Event | None = None
    scheduler_task: asyncio.Task[None] | None = None
    if scheduler_is_enabled():
        stop_event = asyncio.Event()
        scheduler_task = asyncio.create_task(
            run_ai_scheduler(stop_event),
            name="ai-job-scheduler",
        )
    try:
        yield
    finally:
        if stop_event is not None and scheduler_task is not None:
            stop_event.set()
            try:
                await asyncio.wait_for(asyncio.shield(scheduler_task), timeout=5)
            except TimeoutError:
                scheduler_task.cancel()
                with suppress(asyncio.CancelledError):
                    await scheduler_task
            except asyncio.CancelledError:
                scheduler_task.cancel()
                with suppress(asyncio.CancelledError):
                    await scheduler_task
                raise


app = FastAPI(
    title="Second Moments API",
    description=(
        "Second Moments mini program backend. "
        "Use /docs to exercise authentication, image uploads, private personal timelines "
        "with likes, unread interactions, private comment threads, AI residents "
        "and engagement jobs."
    ),
    version="0.8.0",
    lifespan=lifespan,
)

app.include_router(auth_router)
app.include_router(users_router)
app.include_router(posts_router)
app.include_router(interactions_router)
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
