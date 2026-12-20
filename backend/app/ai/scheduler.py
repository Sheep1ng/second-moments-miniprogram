from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession, joinedload, selectinload

from ..database import BACKEND_DIR, SessionLocal
from ..models import (
    AiEngagementJob,
    AiModelUsage,
    AiPersonaProfile,
    AiPostEngagementPlan,
    Comment,
    Notification,
    Post,
    PostImage,
    PostLike,
    User,
    now_ms as current_time_ms,
)
from ..storage_cleanup import process_pending_storage_cleanup_tasks
from .jobs import materialize_engagement_plan
from .planner import (
    CommentDirection,
    EngagementGuardrails,
    EngagementPlanDraft,
    PlanParseError,
    evaluate_post_guardrails,
    fallback_engagement_plan,
    parse_engagement_plan,
)
from .personas import get_persona_prompt_for_profile
from .prompts import (
    PromptBundle,
    ThreadTurn,
    build_comment_prompt,
    build_plan_prompt,
    build_reply_prompt,
)
from .provider import (
    MAX_PROVIDER_IMAGE_BYTES,
    MAX_PROVIDER_IMAGES,
    LlmConfig,
    LlmError,
    LlmImage,
    LlmProvider,
)
from .safety import (
    MAX_GENERATED_COMMENT_LENGTH,
    crisis_support_response,
    validate_generated_content,
)
from .vision_images import VISION_CACHE_DIR, prepare_vision_image

logger = logging.getLogger(__name__)

UPLOAD_DIR = BACKEND_DIR / "uploads"
MAX_VISION_IMAGES = MAX_PROVIDER_IMAGES
MAX_VISION_IMAGE_BYTES = MAX_PROVIDER_IMAGE_BYTES
DEFAULT_DAILY_MODEL_CALL_LIMIT = 300
DEFAULT_POST_MODEL_CALL_LIMIT = 40
MAX_JOB_ATTEMPTS = 3
SCHEDULER_BATCH_SIZE = 20
SHANGHAI_OFFSET_MS = 8 * 60 * 60 * 1000
DAY_MS = 24 * 60 * 60 * 1000
_UNKNOWN_WORK_NAME_RE = re.compile(
    r"(?:番名|作品名|片名).{0,6}(?:认不出|没认出|不知道|不认得)"
    r"|(?:认不出|没认出|不知道|不认得).{0,6}(?:番名|作品名|片名)"
)

SessionFactory = Callable[[], OrmSession]


class AsyncModelProvider(Protocol):
    @property
    def supports_vision(self) -> bool: ...

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        images: Sequence[LlmImage] = (),
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: int
    job_type: str
    persona_user_id: int
    owner_user_id: int
    post_id: int
    target_comment_id: int | None
    comment_group_key: str | None
    part_index: int
    part_count: int


@dataclass(frozen=True, slots=True)
class ClaimedPlan:
    id: int
    owner_user_id: int
    post_id: int


@dataclass(frozen=True, slots=True)
class PlanWork:
    plan: ClaimedPlan
    guardrails: EngagementGuardrails
    prompt: PromptBundle | None
    images: tuple[LlmImage, ...]
    deterministic_draft: EngagementPlanDraft | None = None
    diagnostic: str | None = None


@dataclass(frozen=True, slots=True)
class GenerationWork:
    job: ClaimedJob
    nickname: str
    prompt: PromptBundle
    images: tuple[LlmImage, ...]


@dataclass(slots=True)
class SchedulerRunResult:
    processed: int = 0
    done: int = 0
    failed: int = 0
    cancelled: int = 0
    skipped: int = 0
    plans: int = 0
    plan_failures: int = 0

    def record(self, status: str) -> None:
        self.processed += 1
        if status == "done":
            self.done += 1
        elif status == "failed":
            self.failed += 1
        elif status == "cancelled":
            self.cancelled += 1
        else:
            self.skipped += 1


def _env_limit(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _resolve_uploaded_image(url: str) -> Path | None:
    prefix = "/uploads/"
    if not url.startswith(prefix):
        return None
    filename = url.removeprefix(prefix)
    if not filename or filename != Path(filename).name or filename.startswith("."):
        return None
    try:
        candidate = (UPLOAD_DIR / filename).resolve()
        upload_root = UPLOAD_DIR.resolve()
    except OSError:
        return None
    if candidate.parent != upload_root or not candidate.is_file():
        return None
    return candidate


def _load_vision_images(images: Sequence[PostImage]) -> tuple[LlmImage, ...]:
    loaded: list[LlmImage] = []
    for image in images[:MAX_VISION_IMAGES]:
        path = _resolve_uploaded_image(image.url)
        if path is None:
            continue
        prepared = prepare_vision_image(
            path,
            cache_dir=VISION_CACHE_DIR,
            max_bytes=MAX_VISION_IMAGE_BYTES,
        )
        if prepared is None:
            continue
        loaded.append(
            LlmImage(
                data=prepared.data,
                content_type=prepared.content_type,
            )
        )
    return tuple(loaded)


def _claim_next_due_job(
    session_factory: SessionFactory,
    *,
    now: int,
) -> ClaimedJob | None:
    with session_factory() as db:
        rows = db.execute(
            select(
                AiEngagementJob.id,
                AiEngagementJob.job_type,
                AiEngagementJob.persona_user_id,
                AiEngagementJob.owner_user_id,
                AiEngagementJob.post_id,
                AiEngagementJob.target_comment_id,
                AiEngagementJob.comment_group_key,
                AiEngagementJob.part_index,
                AiEngagementJob.part_count,
            )
            .where(
                AiEngagementJob.status == "pending",
                AiEngagementJob.run_after <= now,
                AiEngagementJob.attempts < MAX_JOB_ATTEMPTS,
            )
            .order_by(
                AiEngagementJob.run_after.asc(),
                AiEngagementJob.id.asc(),
            )
            .limit(5)
        ).all()
        for row in rows:
            result = db.execute(
                update(AiEngagementJob)
                .where(
                    AiEngagementJob.id == row[0],
                    AiEngagementJob.status == "pending",
                    AiEngagementJob.run_after <= now,
                )
                .values(
                    status="running",
                    attempts=AiEngagementJob.attempts + 1,
                )
            )
            if result.rowcount == 1:
                db.commit()
                return ClaimedJob(
                    id=int(row[0]),
                    job_type=str(row[1]),
                    persona_user_id=int(row[2]),
                    owner_user_id=int(row[3]),
                    post_id=int(row[4]),
                    target_comment_id=(
                        int(row[5]) if row[5] is not None else None
                    ),
                    comment_group_key=(
                        str(row[6]) if row[6] is not None else None
                    ),
                    part_index=int(row[7]),
                    part_count=int(row[8]),
                )
        db.commit()
    return None


def _claim_next_due_plan(
    session_factory: SessionFactory,
    *,
    now: int,
) -> ClaimedPlan | None:
    with session_factory() as db:
        rows = db.execute(
            select(
                AiPostEngagementPlan.id,
                AiPostEngagementPlan.owner_user_id,
                AiPostEngagementPlan.post_id,
            )
            .where(
                AiPostEngagementPlan.status == "pending",
                AiPostEngagementPlan.run_after <= now,
                AiPostEngagementPlan.attempts < MAX_JOB_ATTEMPTS,
            )
            .order_by(
                AiPostEngagementPlan.run_after.asc(),
                AiPostEngagementPlan.id.asc(),
            )
            .limit(5)
        ).all()
        for row in rows:
            result = db.execute(
                update(AiPostEngagementPlan)
                .where(
                    AiPostEngagementPlan.id == row[0],
                    AiPostEngagementPlan.status == "pending",
                    AiPostEngagementPlan.run_after <= now,
                )
                .values(
                    status="running",
                    attempts=AiPostEngagementPlan.attempts + 1,
                )
            )
            if result.rowcount == 1:
                db.commit()
                return ClaimedPlan(
                    id=int(row[0]),
                    owner_user_id=int(row[1]),
                    post_id=int(row[2]),
                )
        db.commit()
    return None


def _set_job_terminal(
    session_factory: SessionFactory,
    job_id: int,
    status: str,
    *,
    error: str | None,
    now: int,
) -> bool:
    with session_factory() as db:
        job = db.get(AiEngagementJob, job_id)
        if job is None or job.status != "running":
            return False
        job.status = status
        job.last_error = error[:255] if error else None
        job.finished_at = now
        db.commit()
        return True


def _set_plan_terminal(
    session_factory: SessionFactory,
    plan_id: int,
    status: str,
    *,
    error: str | None,
    now: int,
) -> bool:
    with session_factory() as db:
        plan = db.get(AiPostEngagementPlan, plan_id)
        if plan is None or plan.status != "running":
            return False
        plan.status = status
        plan.last_error = error[:255] if error else None
        plan.finished_at = now
        db.commit()
        return True


def _requeue_interrupted_job(
    session_factory: SessionFactory,
    job_id: int,
    *,
    now: int,
) -> None:
    with session_factory() as db:
        job = db.get(AiEngagementJob, job_id)
        if job is None or job.status != "running":
            return
        job.status = "pending"
        job.attempts = max(0, int(job.attempts) - 1)
        job.run_after = now + 1000
        job.last_error = "interrupted"
        job.finished_at = None
        db.commit()


def _requeue_interrupted_plan(
    session_factory: SessionFactory,
    plan_id: int,
    *,
    now: int,
) -> None:
    with session_factory() as db:
        plan = db.get(AiPostEngagementPlan, plan_id)
        if plan is None or plan.status != "running":
            return
        plan.status = "pending"
        plan.attempts = max(0, int(plan.attempts) - 1)
        plan.run_after = now + 1000
        plan.last_error = "interrupted"
        plan.finished_at = None
        db.commit()


def _reserve_model_call(
    session_factory: SessionFactory,
    *,
    owner_user_id: int,
    post_id: int,
    now: int,
) -> str | None:
    day_index = (now + SHANGHAI_OFFSET_MS) // DAY_MS
    scopes = (
        (
            f"daily:{owner_user_id}:{day_index}",
            _env_limit(
                "AI_DAILY_MODEL_CALL_LIMIT",
                DEFAULT_DAILY_MODEL_CALL_LIMIT,
            ),
            "daily_limit_reached",
        ),
        (
            f"post:{post_id}",
            _env_limit(
                "AI_POST_MODEL_CALL_LIMIT",
                DEFAULT_POST_MODEL_CALL_LIMIT,
            ),
            "post_limit_reached",
        ),
    )
    with session_factory() as db:
        try:
            for key, limit, error_code in scopes:
                result = db.execute(
                    update(AiModelUsage)
                    .where(
                        AiModelUsage.scope_key == key,
                        AiModelUsage.call_count < limit,
                    )
                    .values(
                        call_count=AiModelUsage.call_count + 1,
                        updated_at=now,
                    )
                )
                if result.rowcount == 1:
                    continue
                if db.get(AiModelUsage, key) is not None:
                    db.rollback()
                    return error_code
                try:
                    with db.begin_nested():
                        db.add(
                            AiModelUsage(
                                scope_key=key,
                                call_count=1,
                                updated_at=now,
                            )
                        )
                        db.flush()
                except IntegrityError:
                    retried = db.execute(
                        update(AiModelUsage)
                        .where(
                            AiModelUsage.scope_key == key,
                            AiModelUsage.call_count < limit,
                        )
                        .values(
                            call_count=AiModelUsage.call_count + 1,
                            updated_at=now,
                        )
                    )
                    if retried.rowcount != 1:
                        db.rollback()
                        return error_code
            db.commit()
        except IntegrityError:
            db.rollback()
            return "quota_conflict"
        except Exception:
            db.rollback()
            raise
    return None


def _get_or_cancel(
    session_factory: SessionFactory,
    job_id: int,
    *,
    error: str,
    now: int,
) -> str:
    _set_job_terminal(
        session_factory,
        job_id,
        "cancelled",
        error=error,
        now=now,
    )
    return "cancelled"


def _cancel_loaded_job(
    db: OrmSession,
    job: AiEngagementJob,
    *,
    error: str,
    now: int,
) -> tuple[None, str]:
    job.status = "cancelled"
    job.last_error = error[:255]
    job.finished_at = now
    db.commit()
    return None, "cancelled"


def _process_like_job(
    claimed: ClaimedJob,
    session_factory: SessionFactory,
    *,
    now: int,
) -> str:
    with session_factory() as db:
        job = db.get(AiEngagementJob, claimed.id)
        if job is None or job.status != "running":
            return "missing"
        post = db.get(Post, claimed.post_id)
        owner = db.get(User, claimed.owner_user_id)
        persona = db.get(User, claimed.persona_user_id)
        profile = db.get(AiPersonaProfile, claimed.persona_user_id)
        if (
            post is None
            or post.author_id != claimed.owner_user_id
            or owner is None
            or owner.account_type != "human"
            or not owner.ai_enabled
        ):
            job.status = "cancelled"
            job.last_error = "target_or_owner_unavailable"
            job.finished_at = now
            db.commit()
            return "cancelled"
        if (
            persona is None
            or persona.account_type != "ai"
            or not persona.ai_enabled
            or profile is None
            or not profile.enabled
        ):
            job.status = "cancelled"
            job.last_error = "persona_unavailable"
            job.finished_at = now
            db.commit()
            return "cancelled"

        existing = db.scalar(
            select(PostLike.id).where(
                PostLike.post_id == post.id,
                PostLike.user_id == persona.id,
            )
        )
        if existing is None:
            db.add(
                PostLike(
                    post_id=post.id,
                    user_id=persona.id,
                    created_at=now,
                    is_read=False,
                )
            )
            db.flush()
            db.add(
                Notification(
                    user_id=owner.id,
                    actor_user_id=persona.id,
                    type="like",
                    post_id=post.id,
                    comment_id=None,
                    created_at=now,
                    read_at=None,
                )
            )
        job.status = "done"
        job.last_error = None
        job.finished_at = now
        db.commit()
        return "done"


def _recent_top_level_turns(
    db: OrmSession,
    *,
    post_id: int,
    persona_user_id: int,
) -> tuple[ThreadTurn, ...]:
    comments = db.scalars(
        select(Comment)
        .options(joinedload(Comment.author))
        .where(
            Comment.post_id == post_id,
            Comment.parent_comment_id.is_(None),
            Comment.part_index == 0,
            Comment.author_id != persona_user_id,
        )
        .order_by(Comment.created_at.desc(), Comment.id.desc())
        .limit(8)
    ).all()
    return tuple(
        ThreadTurn(
            speaker="ai" if comment.author.account_type == "ai" else "human",
            content=comment.content,
            author_name=comment.author.nickname,
        )
        for comment in reversed(comments)
    )


def _reply_thread_turns(
    comments: Sequence[Comment],
    *,
    target_comment_id: int,
    persona_user_id: int,
) -> tuple[ThreadTurn, ...]:
    by_id = {comment.id: comment for comment in comments}
    chain: list[Comment] = []
    current = by_id.get(target_comment_id)
    visited: set[int] = set()
    while current is not None and current.id not in visited:
        visited.add(current.id)
        chain.append(current)
        if current.parent_comment_id is None:
            break
        current = by_id.get(current.parent_comment_id)
    chain.reverse()
    expanded: list[Comment] = []
    expanded_ids: set[int] = set()
    comments_by_group: dict[str, list[Comment]] = {}
    for comment in comments:
        if comment.group_key:
            comments_by_group.setdefault(comment.group_key, []).append(comment)
    for comment in chain:
        if comment.group_key:
            for member in comments_by_group.get(comment.group_key, ()):
                if member.id not in expanded_ids:
                    expanded.append(member)
                    expanded_ids.add(member.id)
        if comment.id not in expanded_ids:
            expanded.append(comment)
            expanded_ids.add(comment.id)
    return tuple(
        ThreadTurn(
            speaker=(
                "self"
                if comment.author_id == persona_user_id
                else "ai"
                if comment.source == "ai"
                else "human"
            ),
            content=comment.content,
            is_target=comment.id == target_comment_id,
            author_name=comment.author.nickname,
        )
        for comment in expanded
    )


def _previous_group_comments(
    db: OrmSession,
    *,
    post_id: int,
    group_key: str | None,
    part_index: int,
) -> tuple[Comment, ...]:
    if not group_key or part_index <= 0:
        return ()
    return tuple(
        db.scalars(
            select(Comment)
            .where(
                Comment.post_id == post_id,
                Comment.group_key == group_key,
                Comment.part_index < part_index,
            )
            .order_by(Comment.part_index.asc(), Comment.id.asc())
        ).all()
    )


def _prepare_generation(
    claimed: ClaimedJob,
    session_factory: SessionFactory,
    *,
    provider: AsyncModelProvider,
    now: int,
) -> tuple[GenerationWork | None, str | None]:
    with session_factory() as db:
        job = db.get(AiEngagementJob, claimed.id)
        if job is None or job.status != "running":
            return None, "missing"
        post = db.scalar(
            select(Post)
            .options(
                selectinload(Post.images),
                joinedload(Post.author),
            )
            .where(Post.id == claimed.post_id)
        )
        owner = db.get(User, claimed.owner_user_id)
        persona = db.get(User, claimed.persona_user_id)
        profile = db.get(AiPersonaProfile, claimed.persona_user_id)
        if (
            post is None
            or post.author_id != claimed.owner_user_id
            or owner is None
            or owner.account_type != "human"
            or not owner.ai_enabled
        ):
            return _cancel_loaded_job(
                db,
                job,
                error="target_or_owner_unavailable",
                now=now,
            )
        if (
            persona is None
            or persona.account_type != "ai"
            or not persona.ai_enabled
            or profile is None
            or not profile.enabled
        ):
            return _cancel_loaded_job(
                db,
                job,
                error="persona_unavailable",
                now=now,
            )
        try:
            persona_prompt = get_persona_prompt_for_profile(persona, profile)
        except KeyError:
            return _cancel_loaded_job(
                db,
                job,
                error="unknown_persona",
                now=now,
            )

        post_text = post.content or ""
        total_image_count = len(post.images)
        vision_available = bool(getattr(provider, "supports_vision", False))
        images = (
            _load_vision_images(post.images)
            if vision_available and total_image_count > 0
            else ()
        )
        if not post_text.strip() and not images:
            return _cancel_loaded_job(
                db,
                job,
                error=(
                    "vision_model_not_configured"
                    if not vision_available
                    else "vision_input_unavailable"
                ),
                now=now,
            )

        if claimed.job_type == "comment":
            turns = _recent_top_level_turns(
                db,
                post_id=post.id,
                persona_user_id=claimed.persona_user_id,
            )
            previous_parts = _previous_group_comments(
                db,
                post_id=post.id,
                group_key=claimed.comment_group_key,
                part_index=claimed.part_index,
            )
            if claimed.part_index > 0 and len(previous_parts) < claimed.part_index:
                return _cancel_loaded_job(
                    db,
                    job,
                    error="previous_part_unavailable",
                    now=now,
                )
            if previous_parts:
                turns = (
                    *turns,
                    *(
                        ThreadTurn(
                            speaker="self",
                            content=comment.content,
                            author_name=persona.nickname,
                        )
                        for comment in previous_parts
                    ),
                )
            prompt = build_comment_prompt(
                persona_prompt,
                post_text,
                turns,
                total_image_count=total_image_count,
                attached_image_count=len(images),
                max_length=MAX_GENERATED_COMMENT_LENGTH,
                engagement_direction=job.content_brief,
                audience_role=job.audience_role,
                part_index=claimed.part_index,
                part_count=claimed.part_count,
            )
        elif claimed.job_type == "reply":
            if claimed.target_comment_id is None:
                return _cancel_loaded_job(
                    db,
                    job,
                    error="missing_target_comment",
                    now=now,
                )
            comments = db.scalars(
                select(Comment)
                .options(joinedload(Comment.author))
                .where(Comment.post_id == post.id)
                .order_by(Comment.created_at.asc(), Comment.id.asc())
            ).all()
            by_id = {comment.id: comment for comment in comments}
            target = by_id.get(claimed.target_comment_id)
            parent = (
                by_id.get(target.parent_comment_id)
                if target is not None and target.parent_comment_id is not None
                else None
            )
            if (
                target is None
                or target.source != "human"
                or target.author_id != owner.id
                or target.reply_to_user_id != persona.id
                or parent is None
                or parent.author_id != persona.id
                or parent.source != "ai"
            ):
                return _cancel_loaded_job(
                    db,
                    job,
                    error="target_comment_unavailable",
                    now=now,
                )
            turns = _reply_thread_turns(
                comments,
                target_comment_id=target.id,
                persona_user_id=persona.id,
            )
            previous_parts = _previous_group_comments(
                db,
                post_id=post.id,
                group_key=claimed.comment_group_key,
                part_index=claimed.part_index,
            )
            if claimed.part_index > 0 and len(previous_parts) < claimed.part_index:
                return _cancel_loaded_job(
                    db,
                    job,
                    error="previous_part_unavailable",
                    now=now,
                )
            if previous_parts:
                turns = (
                    *turns,
                    *(
                        ThreadTurn(
                            speaker="self",
                            content=comment.content,
                            author_name=persona.nickname,
                        )
                        for comment in previous_parts
                    ),
                )
            prompt = build_reply_prompt(
                persona_prompt,
                post_text,
                turns,
                total_image_count=total_image_count,
                attached_image_count=len(images),
                max_length=MAX_GENERATED_COMMENT_LENGTH,
                part_index=claimed.part_index,
                part_count=claimed.part_count,
            )
        else:
            return _cancel_loaded_job(
                db,
                job,
                error="unsupported_job_type",
                now=now,
            )

        return (
            GenerationWork(
                job=claimed,
                nickname=persona_prompt.nickname,
                prompt=prompt,
                images=images,
            ),
            None,
        )


def _prepare_plan(
    claimed: ClaimedPlan,
    session_factory: SessionFactory,
    *,
    provider: AsyncModelProvider,
    now: int,
) -> tuple[PlanWork | None, str | None]:
    with session_factory() as db:
        plan = db.get(AiPostEngagementPlan, claimed.id)
        if plan is None or plan.status != "running":
            return None, "missing"
        post = db.scalar(
            select(Post)
            .options(
                selectinload(Post.images),
                joinedload(Post.author),
            )
            .where(Post.id == claimed.post_id)
        )
        owner = db.get(User, claimed.owner_user_id)
        if (
            post is None
            or post.author_id != claimed.owner_user_id
            or owner is None
            or owner.account_type != "human"
            or not owner.ai_enabled
        ):
            plan.status = "cancelled"
            plan.last_error = "target_or_owner_unavailable"
            plan.finished_at = now
            db.commit()
            return None, "cancelled"

        post_text = post.content or ""
        total_image_count = len(post.images)
        vision_available = bool(getattr(provider, "supports_vision", False))
        images = (
            _load_vision_images(post.images)
            if vision_available and total_image_count > 0
            else ()
        )
        guardrails = evaluate_post_guardrails(
            post,
            vision_enabled=bool(images),
        )
        fallback_rng = random.Random(claimed.id * 1009 + now)

        if not guardrails.allow_comments:
            return (
                PlanWork(
                    plan=claimed,
                    guardrails=guardrails,
                    prompt=None,
                    images=(),
                    deterministic_draft=fallback_engagement_plan(
                        guardrails,
                        rng=fallback_rng,
                        include_comment=False,
                    ),
                    diagnostic=(
                        "vision_input_unavailable"
                        if vision_available
                        else "vision_model_not_configured"
                    ),
                ),
                None,
            )

        prompt = build_plan_prompt(
            post_text,
            guardrails=guardrails,
            total_image_count=total_image_count,
            attached_image_count=len(images),
        )
        if prompt.requires_crisis_response:
            crisis_comment = CommentDirection(
                audience_role="insider",
                length="short",
                topic="情绪支持",
                direction=(
                    "先温和接住对方此刻的难受，建议马上联系身边可信的人陪伴，"
                    "并拨打当地紧急求助电话；不诊断、不承诺保密、不提供伤害方法。"
                ),
            )
            return (
                PlanWork(
                    plan=claimed,
                    guardrails=guardrails,
                    prompt=None,
                    images=(),
                    deterministic_draft=EngagementPlanDraft(
                        like_count=min(3, guardrails.max_likes),
                        comments=(crisis_comment,),
                        topic_tags=("情绪支持",),
                        summary="crisis_support",
                    ),
                ),
                None,
            )
        if prompt.sensitive_content:
            return (
                PlanWork(
                    plan=claimed,
                    guardrails=guardrails,
                    prompt=None,
                    images=(),
                    deterministic_draft=EngagementPlanDraft(
                        like_count=0,
                        comments=(),
                        summary="sensitive_content_skipped",
                    ),
                    diagnostic="sensitive_content",
                ),
                None,
            )

        if isinstance(provider, LlmProvider):
            model_ready = (
                provider.config.vision_enabled
                if images
                else provider.config.text_enabled
            )
            if not model_ready:
                return (
                    PlanWork(
                        plan=claimed,
                        guardrails=guardrails,
                        prompt=None,
                        images=(),
                        deterministic_draft=fallback_engagement_plan(
                            guardrails,
                            rng=fallback_rng,
                            include_comment=False,
                        ),
                        diagnostic="model_not_configured",
                    ),
                    None,
                )

        return (
            PlanWork(
                plan=claimed,
                guardrails=guardrails,
                prompt=prompt,
                images=images,
            ),
            None,
        )


def _finalize_plan(
    work: PlanWork,
    draft: EngagementPlanDraft,
    session_factory: SessionFactory,
    *,
    diagnostic: str | None,
    now: int,
) -> str:
    try:
        with session_factory() as db:
            plan = db.get(AiPostEngagementPlan, work.plan.id)
            if plan is None or plan.status != "running":
                return "missing"
            post = db.get(Post, work.plan.post_id)
            owner = db.get(User, work.plan.owner_user_id)
            if (
                post is None
                or post.author_id != work.plan.owner_user_id
                or owner is None
                or owner.account_type != "human"
                or not owner.ai_enabled
            ):
                plan.status = "cancelled"
                plan.last_error = "target_or_owner_unavailable"
                plan.finished_at = now
                db.commit()
                return "cancelled"

            materialize_engagement_plan(
                db,
                plan=plan,
                draft=draft,
                post=post,
                owner=owner,
                now=now,
                rng=random.Random(plan.id * 7919 + now),
            )
            plan.status = "done"
            plan.last_error = diagnostic[:255] if diagnostic else None
            plan.finished_at = now
            db.commit()
            return "done"
    except Exception as error:
        logger.warning(
            "AI plan %s materialization failed (%s)",
            work.plan.id,
            type(error).__name__,
        )
        _set_plan_terminal(
            session_factory,
            work.plan.id,
            "failed",
            error="materialization_failed",
            now=now,
        )
        return "failed"


async def _process_plan(
    claimed: ClaimedPlan,
    session_factory: SessionFactory,
    *,
    provider: AsyncModelProvider,
    now: int,
) -> str:
    work, terminal_status = _prepare_plan(
        claimed,
        session_factory,
        provider=provider,
        now=now,
    )
    if terminal_status is not None:
        return terminal_status
    assert work is not None

    if work.deterministic_draft is not None:
        return _finalize_plan(
            work,
            work.deterministic_draft,
            session_factory,
            diagnostic=work.diagnostic,
            now=now,
        )
    assert work.prompt is not None

    limit_error = _reserve_model_call(
        session_factory,
        owner_user_id=claimed.owner_user_id,
        post_id=claimed.post_id,
        now=now,
    )
    if limit_error is not None:
        return _finalize_plan(
            work,
            fallback_engagement_plan(
                work.guardrails,
                rng=random.Random(claimed.id * 3571 + now),
                include_comment=False,
            ),
            session_factory,
            diagnostic=limit_error,
            now=now,
        )

    try:
        raw_text = await provider.generate(
            work.prompt.system_prompt,
            work.prompt.user_prompt,
            images=work.images,
        )
    except LlmError as error:
        diagnostic = error.code
        raw_text = ""
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.warning(
            "AI plan %s provider failure (%s)",
            claimed.id,
            type(error).__name__,
        )
        diagnostic = "provider_error"
        raw_text = ""
    else:
        diagnostic = None

    if diagnostic is not None:
        return _finalize_plan(
            work,
            fallback_engagement_plan(
                work.guardrails,
                rng=random.Random(claimed.id * 3571 + now),
                include_comment=False,
            ),
            session_factory,
            diagnostic=diagnostic,
            now=now,
        )

    try:
        draft = parse_engagement_plan(raw_text, work.guardrails)
    except PlanParseError as error:
        return _finalize_plan(
            work,
            fallback_engagement_plan(
                work.guardrails,
                rng=random.Random(claimed.id * 3571 + now),
                include_comment=False,
            ),
            session_factory,
            diagnostic=f"plan_rejected:{error}",
            now=now,
        )

    return _finalize_plan(
        work,
        draft,
        session_factory,
        diagnostic=None,
        now=now,
    )


def _content_signature(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"[\W_]+", "", normalized)


def _comment_dedupe_signature(text: str) -> str:
    return _content_signature(text) or unicodedata.normalize(
        "NFKC", text or ""
    ).strip()


def _save_generated_comment(
    work: GenerationWork,
    content: str,
    session_factory: SessionFactory,
    *,
    now: int,
) -> str:
    with session_factory() as db:
        job = db.get(AiEngagementJob, work.job.id)
        if job is None or job.status != "running":
            return "missing"
        post = db.get(Post, work.job.post_id)
        owner = db.get(User, work.job.owner_user_id)
        persona = db.get(User, work.job.persona_user_id)
        profile = db.get(AiPersonaProfile, work.job.persona_user_id)
        if (
            post is None
            or post.author_id != work.job.owner_user_id
            or owner is None
            or not owner.ai_enabled
            or persona is None
            or not persona.ai_enabled
            or profile is None
            or not profile.enabled
        ):
            job.status = "cancelled"
            job.last_error = "target_or_owner_unavailable"
            job.finished_at = now
            db.commit()
            return "cancelled"

        parent_id: int | None = None
        if work.job.job_type == "reply":
            target = db.get(Comment, work.job.target_comment_id)
            if (
                target is None
                or target.post_id != post.id
                or target.source != "human"
                or target.reply_to_user_id != work.job.persona_user_id
            ):
                job.status = "cancelled"
                job.last_error = "target_comment_unavailable"
                job.finished_at = now
                db.commit()
                return "cancelled"
            parent_id = target.id

        signature = _comment_dedupe_signature(content)
        if signature:
            existing_contents = db.scalars(
                select(Comment.content).where(Comment.post_id == post.id)
            ).all()
            repeated_unknown_reference = (
                _UNKNOWN_WORK_NAME_RE.search(content) is not None
                and any(
                    _UNKNOWN_WORK_NAME_RE.search(existing) is not None
                    for existing in existing_contents
                )
            )
            if repeated_unknown_reference or any(
                _comment_dedupe_signature(existing) == signature
                for existing in existing_contents
            ):
                job.status = "failed"
                job.last_error = "duplicate_comment"
                job.finished_at = now
                db.commit()
                return "failed"

        comment = Comment(
            post_id=post.id,
            author_id=persona.id,
            parent_comment_id=parent_id,
            group_key=work.job.comment_group_key,
            part_index=work.job.part_index,
            reply_to_user_id=owner.id if parent_id is not None else None,
            content=content,
            source="ai",
            is_read=False,
            created_at=now,
        )
        db.add(comment)
        try:
            db.flush()
            if work.job.part_index == 0:
                db.add(
                    Notification(
                        user_id=owner.id,
                        actor_user_id=persona.id,
                        type="reply" if parent_id is not None else "comment",
                        post_id=post.id,
                        comment_id=comment.id,
                        created_at=now,
                        read_at=None,
                    )
                )
            job.status = "done"
            job.last_error = None
            job.finished_at = now
            db.commit()
            return "done"
        except IntegrityError:
            db.rollback()
            failed_job = db.get(AiEngagementJob, work.job.id)
            if failed_job is not None and failed_job.status == "running":
                failed_job.status = "failed"
                failed_job.last_error = "persistence_conflict"
                failed_job.finished_at = now
                db.commit()
            return "failed"


async def _process_generation_job(
    claimed: ClaimedJob,
    session_factory: SessionFactory,
    *,
    provider: AsyncModelProvider,
    now: int,
) -> str:
    work, terminal_status = _prepare_generation(
        claimed,
        session_factory,
        provider=provider,
        now=now,
    )
    if terminal_status is not None:
        return terminal_status
    assert work is not None

    if work.prompt.requires_crisis_response:
        if work.job.part_index > 0:
            _set_job_terminal(
                session_factory,
                claimed.id,
                "cancelled",
                error="crisis_response_single_message",
                now=now,
            )
            return "cancelled"
        content = crisis_support_response()
    elif work.prompt.sensitive_content:
        return _get_or_cancel(
            session_factory,
            claimed.id,
            error="sensitive_content",
            now=now,
        )
    else:
        if isinstance(provider, LlmProvider):
            model_ready = (
                provider.supports_vision
                if work.images
                else provider.config.text_enabled
            )
            if not model_ready:
                _set_job_terminal(
                    session_factory,
                    claimed.id,
                    "failed",
                    error="model_not_configured",
                    now=now,
                )
                return "failed"
        limit_error = _reserve_model_call(
            session_factory,
            owner_user_id=claimed.owner_user_id,
            post_id=claimed.post_id,
            now=now,
        )
        if limit_error is not None:
            _set_job_terminal(
                session_factory,
                claimed.id,
                "failed",
                error=limit_error,
                now=now,
            )
            return "failed"
        try:
            raw_text = await provider.generate(
                work.prompt.system_prompt,
                work.prompt.user_prompt,
                images=work.images,
            )
        except LlmError as error:
            _set_job_terminal(
                session_factory,
                claimed.id,
                "failed",
                error=error.code,
                now=now,
            )
            return "failed"
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning(
                "AI job %s provider failure (%s)",
                claimed.id,
                type(error).__name__,
            )
            _set_job_terminal(
                session_factory,
                claimed.id,
                "failed",
                error="provider_error",
                now=now,
            )
            return "failed"

        checked = validate_generated_content(
            raw_text,
            max_length=MAX_GENERATED_COMMENT_LENGTH,
            speaker_name=work.nickname,
        )
        if not checked.ok:
            _set_job_terminal(
                session_factory,
                claimed.id,
                "failed",
                error=f"output_rejected:{checked.reason}",
                now=now,
            )
            return "failed"
        content = checked.text

    return _save_generated_comment(
        work,
        content,
        session_factory,
        now=now,
    )


async def _process_claimed_job(
    claimed: ClaimedJob,
    session_factory: SessionFactory,
    *,
    provider: AsyncModelProvider,
    now: int,
) -> str:
    if claimed.job_type == "like":
        return _process_like_job(claimed, session_factory, now=now)
    if claimed.job_type in {"comment", "reply"}:
        return await _process_generation_job(
            claimed,
            session_factory,
            provider=provider,
            now=now,
        )
    return _get_or_cancel(
        session_factory,
        claimed.id,
        error="unsupported_job_type",
        now=now,
    )


async def run_due_jobs_once(
    *,
    session_factory: SessionFactory = SessionLocal,
    provider: AsyncModelProvider | LlmProvider | None = None,
    now: int | None = None,
    limit: int = SCHEDULER_BATCH_SIZE,
) -> SchedulerRunResult:
    """Claim and process a bounded batch. Model failures never escape to callers."""
    timestamp = current_time_ms() if now is None else now
    owns_provider = provider is None
    active_provider: AsyncModelProvider = provider or LlmProvider(
        LlmConfig.from_env()
    )
    result = SchedulerRunResult()
    try:
        for _ in range(max(0, limit)):
            claimed_plan = _claim_next_due_plan(session_factory, now=timestamp)
            if claimed_plan is not None:
                result.plans += 1
                try:
                    plan_status = await _process_plan(
                        claimed_plan,
                        session_factory,
                        provider=active_provider,
                        now=timestamp,
                    )
                except asyncio.CancelledError:
                    _requeue_interrupted_plan(
                        session_factory,
                        claimed_plan.id,
                        now=current_time_ms(),
                    )
                    raise
                except Exception as error:
                    logger.warning(
                        "AI plan %s failed safely (%s)",
                        claimed_plan.id,
                        type(error).__name__,
                    )
                    _set_plan_terminal(
                        session_factory,
                        claimed_plan.id,
                        "failed",
                        error="internal_error",
                        now=current_time_ms(),
                    )
                    plan_status = "failed"
                if plan_status == "failed":
                    result.plan_failures += 1
                continue

            claimed = _claim_next_due_job(session_factory, now=timestamp)
            if claimed is None:
                break
            try:
                status = await _process_claimed_job(
                    claimed,
                    session_factory,
                    provider=active_provider,
                    now=timestamp,
                )
            except asyncio.CancelledError:
                _requeue_interrupted_job(
                    session_factory,
                    claimed.id,
                    now=current_time_ms(),
                )
                raise
            except Exception as error:
                logger.warning(
                    "AI job %s failed safely (%s)",
                    claimed.id,
                    type(error).__name__,
                )
                _set_job_terminal(
                    session_factory,
                    claimed.id,
                    "failed",
                    error="internal_error",
                    now=current_time_ms(),
                )
                status = "failed"
            result.record(status)
    finally:
        if owns_provider:
            close = getattr(active_provider, "aclose", None)
            if close is not None:
                await close()
    return result


def scheduler_is_enabled() -> bool:
    raw = os.getenv("AI_SCHEDULER_ENABLED", "true").strip().casefold()
    return raw not in {"0", "false", "off", "no"}


def _poll_interval_seconds() -> float:
    try:
        value = float(os.getenv("AI_SCHEDULER_POLL_SECONDS", "2"))
    except (TypeError, ValueError):
        return 2.0
    if value != value or value <= 0:
        return 2.0
    return min(max(value, 0.5), 60.0)


async def run_ai_scheduler(stop_event: asyncio.Event) -> None:
    poll_seconds = _poll_interval_seconds()
    while not stop_event.is_set():
        try:
            process_pending_storage_cleanup_tasks(session_factory=SessionLocal)
            await run_due_jobs_once()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error(
                "AI scheduler cycle failed safely (%s)",
                type(error).__name__,
            )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_seconds)
        except TimeoutError:
            continue


__all__ = [
    "ClaimedJob",
    "SchedulerRunResult",
    "run_ai_scheduler",
    "run_due_jobs_once",
    "scheduler_is_enabled",
]
