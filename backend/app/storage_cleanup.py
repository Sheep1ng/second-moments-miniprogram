from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as OrmSession

from .ai.vision_images import remove_vision_cache_entries
from .database import SessionLocal
from .models import (
    AiEngagementJob,
    AiPersonaProfile,
    Comment,
    Notification,
    PostGeneratedPersona,
    PostImage,
    PostLike,
    StorageCleanupTask,
    now_ms,
)
from .routers.uploads import resolve_uploaded_image

logger = logging.getLogger(__name__)

MAX_STORAGE_CLEANUP_ATTEMPTS = 8
STALE_RUNNING_LEASE_MS = 5 * 60 * 1000
MAX_RETRY_DELAY_SECONDS = 600

SessionFactory = Callable[[], OrmSession]


@dataclass(slots=True)
class CleanupRunResult:
    processed: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0


def _delete_image_file(path: Path) -> None:
    """Delete the source image and its derived vision cache entries."""

    path.unlink(missing_ok=True)
    remove_vision_cache_entries(path)


def record_storage_cleanup_tasks(
    db: OrmSession,
    *,
    post_id: int,
    image_urls: Sequence[str],
    now: int | None = None,
) -> list[int]:
    """Persist cleanup work in the same transaction as the post deletion."""

    timestamp = now_ms() if now is None else now
    task_ids: list[int] = []
    for image_url in dict.fromkeys(url for url in image_urls if url):
        existing = db.scalar(
            select(StorageCleanupTask).where(
                StorageCleanupTask.post_id == post_id,
                StorageCleanupTask.image_url == image_url,
            )
        )
        if existing is None:
            existing = StorageCleanupTask(
                post_id=post_id,
                image_url=image_url,
                status="pending",
                attempts=0,
                next_retry_at=timestamp,
                created_at=timestamp,
                updated_at=timestamp,
            )
            db.add(existing)
        elif existing.status in {"failed", "done"}:
            existing.status = "pending"
            existing.attempts = 0
            existing.next_retry_at = timestamp
            existing.last_error = None
            existing.finished_at = None
            existing.updated_at = timestamp
        db.flush()
        task_ids.append(existing.id)
    return task_ids


def backfill_generated_persona_sources(db: OrmSession) -> int:
    """Backfill source links for databases created before the provenance table."""

    existing = set(
        db.execute(
            select(
                PostGeneratedPersona.post_id,
                PostGeneratedPersona.persona_user_id,
            )
        ).all()
    )
    linked_personas = {persona_user_id for _post_id, persona_user_id in existing}
    discovered: dict[int, tuple[int, int]] = {}

    job_rows = db.execute(
        select(
            AiEngagementJob.post_id,
            AiEngagementJob.persona_user_id,
            func.min(AiEngagementJob.created_at),
        )
        .join(
            AiPersonaProfile,
            AiPersonaProfile.user_id == AiEngagementJob.persona_user_id,
        )
        .where(AiPersonaProfile.persona_key.like("gen-%"))
        .group_by(AiEngagementJob.post_id, AiEngagementJob.persona_user_id)
    ).all()
    comment_rows = db.execute(
        select(
            Comment.post_id,
            Comment.author_id,
            func.min(Comment.created_at),
        )
        .join(AiPersonaProfile, AiPersonaProfile.user_id == Comment.author_id)
        .where(AiPersonaProfile.persona_key.like("gen-%"))
        .group_by(Comment.post_id, Comment.author_id)
    ).all()
    like_rows = db.execute(
        select(
            PostLike.post_id,
            PostLike.user_id,
            func.min(PostLike.created_at),
        )
        .join(AiPersonaProfile, AiPersonaProfile.user_id == PostLike.user_id)
        .where(AiPersonaProfile.persona_key.like("gen-%"))
        .group_by(PostLike.post_id, PostLike.user_id)
    ).all()
    notification_rows = db.execute(
        select(
            Notification.post_id,
            Notification.actor_user_id,
            func.min(Notification.created_at),
        )
        .join(
            AiPersonaProfile,
            AiPersonaProfile.user_id == Notification.actor_user_id,
        )
        .where(AiPersonaProfile.persona_key.like("gen-%"))
        .group_by(Notification.post_id, Notification.actor_user_id)
    ).all()

    observed_rows = sorted(
        (
            (int(created_at or now_ms()), int(post_id), int(persona_user_id))
            for post_id, persona_user_id, created_at in (
                *job_rows,
                *comment_rows,
                *like_rows,
                *notification_rows,
            )
        ),
        key=lambda item: (item[0], item[1], item[2]),
    )
    for created_at, post_id, persona_user_id in observed_rows:
        if persona_user_id in linked_personas:
            continue
        linked_personas.add(persona_user_id)
        discovered[persona_user_id] = (post_id, created_at)

    for persona_user_id, (post_id, created_at) in discovered.items():
        db.add(
            PostGeneratedPersona(
                post_id=post_id,
                persona_user_id=persona_user_id,
                created_at=created_at,
            )
        )
    db.flush()
    return len(discovered)


def _retry_delay_seconds(attempts: int) -> int:
    return min(MAX_RETRY_DELAY_SECONDS, 15 * (2 ** max(0, attempts - 1)))


def process_pending_storage_cleanup_tasks(
    *,
    session_factory: SessionFactory = SessionLocal,
    task_ids: Sequence[int] | None = None,
    limit: int = 50,
    now: int | None = None,
) -> CleanupRunResult:
    """Claim and process durable file cleanup tasks.

    The task row is the source of truth. A process crash after the post commit
    leaves a pending/running row that is retried immediately at startup or
    after the five-minute lease expires.
    """

    timestamp = now_ms() if now is None else now
    result = CleanupRunResult()
    stale_before = timestamp - STALE_RUNNING_LEASE_MS

    with session_factory() as db:
        db.execute(
            update(StorageCleanupTask)
            .where(
                StorageCleanupTask.status == "running",
                StorageCleanupTask.updated_at <= stale_before,
            )
            .values(
                status="pending",
                next_retry_at=timestamp,
                updated_at=timestamp,
                last_error="lease_expired",
            )
        )
        db.commit()

        statement = select(StorageCleanupTask.id).where(
            StorageCleanupTask.status == "pending",
            StorageCleanupTask.next_retry_at <= timestamp,
            StorageCleanupTask.attempts < MAX_STORAGE_CLEANUP_ATTEMPTS,
        )
        if task_ids is not None:
            requested = [int(value) for value in task_ids]
            if not requested:
                return result
            statement = statement.where(StorageCleanupTask.id.in_(requested))
        candidate_ids = list(
            db.scalars(
                statement.order_by(
                    StorageCleanupTask.next_retry_at.asc(),
                    StorageCleanupTask.id.asc(),
                ).limit(max(0, limit))
            ).all()
        )
        db.commit()

        for task_id in candidate_ids:
            claim = db.execute(
                update(StorageCleanupTask)
                .where(
                    StorageCleanupTask.id == task_id,
                    StorageCleanupTask.status == "pending",
                    StorageCleanupTask.next_retry_at <= timestamp,
                    StorageCleanupTask.attempts < MAX_STORAGE_CLEANUP_ATTEMPTS,
                )
                .values(
                    status="running",
                    attempts=StorageCleanupTask.attempts + 1,
                    next_retry_at=timestamp + STALE_RUNNING_LEASE_MS,
                    updated_at=timestamp,
                )
            )
            if claim.rowcount != 1:
                db.rollback()
                continue
            db.commit()
            result.processed += 1

            try:
                with session_factory() as cleanup_db:
                    task = cleanup_db.get(StorageCleanupTask, task_id)
                    if task is None or task.status != "running":
                        continue
                    still_referenced = cleanup_db.scalar(
                        select(PostImage.id)
                        .where(PostImage.url == task.image_url)
                        .limit(1)
                    )
                    if still_referenced is None:
                        image_path = resolve_uploaded_image(task.image_url)
                        if image_path is not None:
                            _delete_image_file(image_path)
                    completed_at = now_ms()
                    task.status = "done"
                    task.last_error = (
                        "still_referenced" if still_referenced is not None else None
                    )
                    task.finished_at = completed_at
                    task.updated_at = completed_at
                    cleanup_db.commit()
                    if still_referenced is None:
                        result.done += 1
                    else:
                        result.skipped += 1
            except Exception as error:
                logger.warning(
                    "Storage cleanup task %s failed safely (%s)",
                    task_id,
                    type(error).__name__,
                )
                result.failed += 1
                retry_at = now_ms()
                with session_factory() as retry_db:
                    task = retry_db.get(StorageCleanupTask, task_id)
                    if task is None or task.status != "running":
                        continue
                    task.last_error = type(error).__name__[:255]
                    task.updated_at = retry_at
                    if task.attempts >= MAX_STORAGE_CLEANUP_ATTEMPTS:
                        task.status = "failed"
                        task.finished_at = retry_at
                    else:
                        task.status = "pending"
                        task.next_retry_at = (
                            retry_at + _retry_delay_seconds(task.attempts) * 1000
                        )
                    retry_db.commit()

    return result


__all__ = [
    "CleanupRunResult",
    "MAX_STORAGE_CLEANUP_ATTEMPTS",
    "STALE_RUNNING_LEASE_MS",
    "backfill_generated_persona_sources",
    "process_pending_storage_cleanup_tasks",
    "record_storage_cleanup_tasks",
]
