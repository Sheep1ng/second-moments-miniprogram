from __future__ import annotations

import os
import random

from sqlalchemy import select, update
from sqlalchemy.orm import Session as OrmSession

from ..ai_residents import create_generated_resident
from ..models import (
    AiEngagementJob,
    AiPersonaProfile,
    AiPostEngagementPlan,
    Comment,
    Post,
    PostGeneratedPersona,
    User,
    now_ms,
)
from .planner import (
    MAX_COMMENT_PARTS,
    MAX_TOP_LEVEL_COMMENTS,
    MAX_TOP_LEVEL_LIKES,
    MIN_TOP_LEVEL_COMMENTS,
    MIN_TOP_LEVEL_LIKES,
    EngagementPlanDraft,
)

DEFAULT_MIN_DELAY_SECONDS = 10
DEFAULT_MAX_DELAY_SECONDS = 45
DEFAULT_MULTI_PART_MIN_DELAY_SECONDS = 3
DEFAULT_MULTI_PART_MAX_DELAY_SECONDS = 12
REPLY_PART_COUNT_CHOICES = (1,) * 15 + (2,) * 3 + (3,)


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(0, value)


def _delay_bounds() -> tuple[int, int]:
    minimum = _env_int("AI_MIN_DELAY_SECONDS", DEFAULT_MIN_DELAY_SECONDS)
    maximum = _env_int("AI_MAX_DELAY_SECONDS", DEFAULT_MAX_DELAY_SECONDS)
    if maximum < minimum:
        maximum = minimum
    return minimum, maximum


def _multi_part_delay_bounds() -> tuple[int, int]:
    minimum = _env_int(
        "AI_MULTI_PART_MIN_DELAY_SECONDS",
        DEFAULT_MULTI_PART_MIN_DELAY_SECONDS,
    )
    maximum = _env_int(
        "AI_MULTI_PART_MAX_DELAY_SECONDS",
        DEFAULT_MULTI_PART_MAX_DELAY_SECONDS,
    )
    if maximum < minimum:
        maximum = minimum
    return minimum, maximum


def _next_part_delay_ms(
    rng: random.Random,
    *,
    minimum: int,
    maximum: int,
) -> int:
    return rng.randint(minimum, maximum) * 1000


def _profile_delay_bounds(
    profile: AiPersonaProfile,
    global_minimum: int,
    global_maximum: int,
) -> tuple[int, int]:
    minimum = max(global_minimum, int(profile.min_delay_seconds))
    maximum = min(global_maximum, int(profile.max_delay_seconds))
    if minimum > maximum:
        return global_minimum, global_maximum
    return minimum, maximum


def _random_delay(
    profile: AiPersonaProfile,
    rng: random.Random,
    *,
    global_minimum: int,
    global_maximum: int,
) -> int:
    minimum, maximum = _profile_delay_bounds(
        profile,
        global_minimum,
        global_maximum,
    )
    return rng.randint(minimum, maximum)


def enqueue_post_engagement_plan(
    db: OrmSession,
    *,
    post: Post,
    owner: User | None = None,
    now: int | None = None,
) -> AiPostEngagementPlan | None:
    """Create one deferred model-planning task for a newly published post."""
    owner_user = owner or db.get(User, post.author_id)
    if (
        post.id is None
        or owner_user is None
        or owner_user.account_type != "human"
        or post.author_id != owner_user.id
        or not owner_user.ai_enabled
    ):
        return None

    existing_plan = db.scalar(
        select(AiPostEngagementPlan.id)
        .where(AiPostEngagementPlan.post_id == post.id)
        .limit(1)
    )
    existing_jobs = db.scalar(
        select(AiEngagementJob.id)
        .where(
            AiEngagementJob.post_id == post.id,
            AiEngagementJob.job_type.in_(("like", "comment")),
        )
        .limit(1)
    )
    if existing_plan is not None or existing_jobs is not None:
        return None

    plan = AiPostEngagementPlan(
        post_id=post.id,
        owner_user_id=owner_user.id,
        status="pending",
        run_after=now_ms() if now is None else now,
        attempts=0,
        like_count=0,
        comment_count=0,
        topic_tags_json=[],
        comment_directions_json=[],
        summary=None,
    )
    db.add(plan)
    db.flush()
    return plan


def materialize_engagement_plan(
    db: OrmSession,
    *,
    plan: AiPostEngagementPlan,
    draft: EngagementPlanDraft,
    post: Post,
    owner: User,
    now: int | None = None,
    rng: random.Random | None = None,
) -> list[AiEngagementJob]:
    """Turn a model-approved outline into delayed like/comment jobs."""

    if post.id is None or post.id != plan.post_id or post.author_id != owner.id:
        return []
    random_source = rng or random.Random()
    timestamp = now_ms() if now is None else now
    global_minimum, global_maximum = _delay_bounds()
    part_minimum, part_maximum = _multi_part_delay_bounds()
    proposed: list[AiEngagementJob] = []
    used_nicknames: set[str] = set()
    generated_persona_ids: list[int] = []

    for _ in range(min(MAX_TOP_LEVEL_LIKES, max(0, draft.like_count))):
        profile = create_generated_resident(
            db,
            random_source,
            used_nicknames=used_nicknames,
            length_mode="short",
        )
        generated_persona_ids.append(profile.user_id)
        delay_seconds = _random_delay(
            profile,
            random_source,
            global_minimum=global_minimum,
            global_maximum=global_maximum,
        )
        proposed.append(
            AiEngagementJob(
                job_type="like",
                persona_user_id=profile.user_id,
                owner_user_id=owner.id,
                post_id=post.id,
                target_comment_id=None,
                dedupe_key=f"like:post:{post.id}:persona:{profile.persona_key}",
                run_after=timestamp + delay_seconds * 1000,
                status="pending",
                attempts=0,
            )
        )

    comment_directions = draft.comments[:MAX_TOP_LEVEL_COMMENTS]
    topic_tags = tuple(draft.topic_tags[:2])
    for direction in comment_directions:
        topics = tuple(
            dict.fromkeys(
                item.strip()
                for item in (direction.topic, *topic_tags)
                if item.strip()
            )
        )[:2]
        profile = create_generated_resident(
            db,
            random_source,
            used_nicknames=used_nicknames,
            length_mode=direction.length,
            audience_role=direction.audience_role,
            topic_interests=topics,
        )
        generated_persona_ids.append(profile.user_id)
        delay_seconds = _random_delay(
            profile,
            random_source,
            global_minimum=global_minimum,
            global_maximum=global_maximum,
        )
        part_directions = direction.part_directions()
        group_key = f"comment:post:{post.id}:persona:{profile.persona_key}"
        run_after = timestamp + delay_seconds * 1000
        for part_index, part in enumerate(part_directions):
            if part_index > 0:
                run_after += _next_part_delay_ms(
                    random_source,
                    minimum=part_minimum,
                    maximum=part_maximum,
                )
            dedupe_suffix = (
                ""
                if len(part_directions) == 1
                else f":part:{part_index}"
            )
            proposed.append(
                AiEngagementJob(
                    job_type="comment",
                    persona_user_id=profile.user_id,
                    owner_user_id=owner.id,
                    post_id=post.id,
                    target_comment_id=None,
                    comment_group_key=group_key,
                    part_index=part_index,
                    part_count=len(part_directions),
                    dedupe_key=(
                        f"comment:post:{post.id}:persona:"
                        f"{profile.persona_key}{dedupe_suffix}"
                    ),
                    run_after=run_after,
                    status="pending",
                    attempts=0,
                    content_brief=part.direction,
                    audience_role=direction.audience_role,
                )
            )

    dedupe_keys = [job.dedupe_key for job in proposed]
    existing_keys = set(
        db.scalars(
            select(AiEngagementJob.dedupe_key).where(
                AiEngagementJob.dedupe_key.in_(dedupe_keys)
            )
        ).all()
    ) if dedupe_keys else set()
    jobs = [job for job in proposed if job.dedupe_key not in existing_keys]
    if jobs:
        db.add_all(jobs)
        db.flush()

    existing_links = set(
        db.scalars(
            select(PostGeneratedPersona.persona_user_id).where(
                PostGeneratedPersona.post_id == post.id,
                PostGeneratedPersona.persona_user_id.in_(generated_persona_ids),
            )
        ).all()
    ) if generated_persona_ids else set()
    link_timestamp = now_ms()
    for persona_user_id in generated_persona_ids:
        if persona_user_id in existing_links:
            continue
        db.add(
            PostGeneratedPersona(
                post_id=post.id,
                persona_user_id=persona_user_id,
                created_at=link_timestamp,
            )
        )
    if generated_persona_ids:
        db.flush()

    plan.like_count = sum(1 for job in jobs if job.job_type == "like")
    plan.comment_count = len(
        {
            job.comment_group_key
            for job in jobs
            if job.job_type == "comment" and job.comment_group_key
        }
    )
    plan.topic_tags_json = list(draft.topic_tags[:5])
    plan.comment_directions_json = [
        {
            "audience_role": direction.audience_role,
            "length": direction.length,
            "topic": direction.topic,
            "direction": direction.direction,
            "parts": [
                {
                    "length": part.length,
                    "direction": part.direction,
                }
                for part in direction.part_directions()
            ],
        }
        for direction in comment_directions
    ]
    plan.summary = draft.summary[:500] if draft.summary else None
    db.flush()
    return jobs


def cancel_pending_jobs_for_user(
    db: OrmSession,
    owner_user_id: int,
    *,
    now: int | None = None,
) -> int:
    """Cancel pending work when a user turns AI engagement off."""
    timestamp = now_ms() if now is None else now
    result = db.execute(
        update(AiEngagementJob)
        .where(
            AiEngagementJob.owner_user_id == owner_user_id,
            AiEngagementJob.status == "pending",
        )
        .values(
            status="cancelled",
            last_error="ai_interaction_disabled",
            finished_at=timestamp,
        )
    )
    plan_result = db.execute(
        update(AiPostEngagementPlan)
        .where(
            AiPostEngagementPlan.owner_user_id == owner_user_id,
            AiPostEngagementPlan.status == "pending",
        )
        .values(
            status="cancelled",
            last_error="ai_interaction_disabled",
            finished_at=timestamp,
        )
    )
    return int(result.rowcount or 0) + int(plan_result.rowcount or 0)


def enqueue_reply_job_for_human_comment(
    db: OrmSession,
    *,
    post: Post,
    human_comment: Comment,
    parent_comment: Comment,
    owner: User | None = None,
    now: int | None = None,
    rng: random.Random | None = None,
    part_count: int | None = None,
) -> AiEngagementJob | None:
    """Schedule one logical reply group from the AI resident addressed by a human."""
    if (
        post.id is None
        or human_comment.id is None
        or human_comment.post_id != post.id
        or human_comment.source != "human"
        or parent_comment.post_id != post.id
        or parent_comment.source != "ai"
        or parent_comment.author_id != human_comment.reply_to_user_id
    ):
        return None

    owner_user = owner or db.get(User, post.author_id)
    persona = db.get(User, parent_comment.author_id)
    profile = db.get(AiPersonaProfile, parent_comment.author_id)
    if (
        owner_user is None
        or not owner_user.ai_enabled
        or owner_user.account_type != "human"
        or post.author_id != owner_user.id
        or persona is None
        or persona.account_type != "ai"
        or not persona.ai_enabled
        or profile is None
        or not profile.enabled
    ):
        return None

    dedupe_key = f"reply:human-comment:{human_comment.id}"
    existing_job = db.scalar(
        select(AiEngagementJob).where(
            AiEngagementJob.dedupe_key == dedupe_key
        )
    )
    if existing_job is not None:
        return None

    random_source = rng or random.Random()
    timestamp = now_ms() if now is None else now
    global_minimum, global_maximum = _delay_bounds()
    part_minimum, part_maximum = _multi_part_delay_bounds()
    if part_count is None:
        resolved_part_count = random_source.choice(REPLY_PART_COUNT_CHOICES)
    else:
        resolved_part_count = part_count
    resolved_part_count = min(
        MAX_COMMENT_PARTS,
        max(1, int(resolved_part_count)),
    )
    delay_seconds = _random_delay(
        profile,
        random_source,
        global_minimum=global_minimum,
        global_maximum=global_maximum,
    )
    group_key = f"reply:human-comment:{human_comment.id}"
    run_after = timestamp + delay_seconds * 1000
    first_job: AiEngagementJob | None = None
    for part_index in range(resolved_part_count):
        if part_index > 0:
            run_after += _next_part_delay_ms(
                random_source,
                minimum=part_minimum,
                maximum=part_maximum,
            )
        job = AiEngagementJob(
            job_type="reply",
            persona_user_id=parent_comment.author_id,
            owner_user_id=owner_user.id,
            post_id=post.id,
            target_comment_id=human_comment.id,
            comment_group_key=group_key,
            part_index=part_index,
            part_count=resolved_part_count,
            dedupe_key=(
                dedupe_key
                if part_index == 0
                else f"{dedupe_key}:part:{part_index}"
            ),
            run_after=run_after,
            status="pending",
            attempts=0,
        )
        db.add(job)
        if first_job is None:
            first_job = job
    db.flush()
    return first_job


# Explicit aliases keep the domain-facing names easy to discover.
enqueue_reply_job = enqueue_reply_job_for_human_comment


__all__ = [
    "MAX_TOP_LEVEL_COMMENTS",
    "MAX_TOP_LEVEL_LIKES",
    "MIN_TOP_LEVEL_COMMENTS",
    "MIN_TOP_LEVEL_LIKES",
    "cancel_pending_jobs_for_user",
    "enqueue_post_engagement_plan",
    "enqueue_reply_job",
    "enqueue_reply_job_for_human_comment",
    "materialize_engagement_plan",
]
