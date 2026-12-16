from __future__ import annotations

import os
import random
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import select, update
from sqlalchemy.orm import Session as OrmSession, joinedload

from ..models import (
    AiEngagementJob,
    AiPersonaProfile,
    Comment,
    Post,
    User,
    now_ms,
)
from .provider import LlmConfig

MAX_TOP_LEVEL_LIKES = 3
MAX_TOP_LEVEL_COMMENTS = 2
MAX_AI_REPLY_ROUNDS = 3
DEFAULT_MIN_DELAY_SECONDS = 10
DEFAULT_MAX_DELAY_SECONDS = 45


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


def _eligible_profiles(db: OrmSession) -> list[AiPersonaProfile]:
    profiles = db.scalars(
        select(AiPersonaProfile)
        .join(AiPersonaProfile.user)
        .options(joinedload(AiPersonaProfile.user))
        .where(
            AiPersonaProfile.enabled.is_(True),
            User.account_type == "ai",
            User.ai_enabled.is_(True),
        )
    ).all()
    return sorted(profiles, key=lambda profile: profile.persona_key)


def _weighted_sample(
    profiles: list[AiPersonaProfile],
    *,
    weights: dict[str, float],
    count: int,
    rng: random.Random,
) -> list[AiPersonaProfile]:
    pool = list(profiles)
    selected: list[AiPersonaProfile] = []
    for _ in range(min(count, len(pool))):
        available_weights = [
            max(0.01, float(weights.get(profile.persona_key, 0.1)))
            for profile in pool
        ]
        chosen = rng.choices(pool, weights=available_weights, k=1)[0]
        selected.append(chosen)
        pool.remove(chosen)
    return selected


def enqueue_post_engagement_jobs(
    db: OrmSession,
    *,
    post: Post,
    owner: User | None = None,
    now: int | None = None,
    rng: random.Random | None = None,
    vision_enabled: bool | None = None,
) -> list[AiEngagementJob]:
    """Create delayed, deduplicated jobs without making any synchronous model call."""
    owner_user = owner or db.get(User, post.author_id)
    if (
        post.id is None
        or owner_user is None
        or owner_user.account_type != "human"
        or post.author_id != owner_user.id
        or not owner_user.ai_enabled
    ):
        return []

    profiles = _eligible_profiles(db)
    if not profiles:
        return []

    random_source = rng or random.Random()
    timestamp = now_ms() if now is None else now
    content = (post.content or "").strip()
    image_count = len(post.images)
    if vision_enabled is None:
        vision_enabled = LlmConfig.from_env().vision_enabled
    allow_comments = bool(content) or vision_enabled

    like_total = random_source.randint(
        1,
        min(MAX_TOP_LEVEL_LIKES, len(profiles)),
    )
    remaining_after_likes = len(profiles) - like_total
    comment_total = 0
    if allow_comments and remaining_after_likes > 0:
        comment_total = random_source.randint(
            1,
            min(MAX_TOP_LEVEL_COMMENTS, remaining_after_likes),
        )

    selected_likes = _weighted_sample(
        profiles,
        weights={
            profile.persona_key: profile.like_probability for profile in profiles
        },
        count=like_total,
        rng=random_source,
    )
    like_keys = {profile.persona_key for profile in selected_likes}
    remaining_profiles = [
        profile for profile in profiles if profile.persona_key not in like_keys
    ]
    selected_comments = _weighted_sample(
        remaining_profiles,
        weights={
            profile.persona_key: profile.comment_probability
            for profile in remaining_profiles
        },
        count=comment_total,
        rng=random_source,
    )

    global_minimum, global_maximum = _delay_bounds()
    proposed: list[AiEngagementJob] = []
    for profile in selected_likes:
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
                owner_user_id=owner_user.id,
                post_id=post.id,
                target_comment_id=None,
                dedupe_key=f"like:post:{post.id}:persona:{profile.persona_key}",
                run_after=timestamp + delay_seconds * 1000,
                status="pending",
                attempts=0,
            )
        )

    for profile in selected_comments:
        delay_seconds = _random_delay(
            profile,
            random_source,
            global_minimum=global_minimum,
            global_maximum=global_maximum,
        )
        proposed.append(
            AiEngagementJob(
                job_type="comment",
                persona_user_id=profile.user_id,
                owner_user_id=owner_user.id,
                post_id=post.id,
                target_comment_id=None,
                dedupe_key=f"comment:post:{post.id}:persona:{profile.persona_key}",
                run_after=timestamp + delay_seconds * 1000,
                status="pending",
                attempts=0,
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
    return jobs


def cancel_pending_jobs_for_user(
    db: OrmSession,
    owner_user_id: int,
    *,
    now: int | None = None,
) -> int:
    """Cancel pending work when a user turns AI engagement off."""
    result = db.execute(
        update(AiEngagementJob)
        .where(
            AiEngagementJob.owner_user_id == owner_user_id,
            AiEngagementJob.status == "pending",
        )
        .values(
            status="cancelled",
            last_error="ai_interaction_disabled",
            finished_at=now_ms() if now is None else now,
        )
    )
    return int(result.rowcount or 0)


@dataclass(frozen=True, slots=True)
class ThreadCommentRow:
    id: int
    parent_comment_id: int | None
    source: str
    author_id: int


def load_thread_rows(db: OrmSession, post_id: int) -> list[ThreadCommentRow]:
    rows = db.execute(
        select(
            Comment.id,
            Comment.parent_comment_id,
            Comment.source,
            Comment.author_id,
        ).where(Comment.post_id == post_id)
    ).all()
    return [
        ThreadCommentRow(
            id=int(row[0]),
            parent_comment_id=int(row[1]) if row[1] is not None else None,
            source=str(row[2]),
            author_id=int(row[3]),
        )
        for row in rows
    ]


def _thread_root_and_members(
    rows: Iterable[ThreadCommentRow],
    comment_id: int,
) -> tuple[int, set[int]]:
    by_id = {row.id: row for row in rows}
    current_id = comment_id
    visited: set[int] = set()
    while current_id in by_id and current_id not in visited:
        visited.add(current_id)
        parent_id = by_id[current_id].parent_comment_id
        if parent_id is None or parent_id not in by_id:
            break
        current_id = parent_id
    root_id = current_id

    children: dict[int, list[int]] = defaultdict(list)
    for row in by_id.values():
        if row.parent_comment_id is not None:
            children[row.parent_comment_id].append(row.id)
    members: set[int] = set()
    queue: deque[int] = deque([root_id])
    while queue:
        member_id = queue.popleft()
        if member_id in members:
            continue
        members.add(member_id)
        queue.extend(children.get(member_id, ()))
    return root_id, members


def enqueue_reply_job_for_human_comment(
    db: OrmSession,
    *,
    post: Post,
    human_comment: Comment,
    parent_comment: Comment,
    owner: User | None = None,
    now: int | None = None,
    rng: random.Random | None = None,
) -> AiEngagementJob | None:
    """Schedule at most one reply from the AI resident addressed by a human."""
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

    rows = load_thread_rows(db, post.id)
    root_id, member_ids = _thread_root_and_members(rows, human_comment.id)
    ai_reply_count = sum(
        1
        for row in rows
        if row.id in member_ids
        and row.id != root_id
        and row.source == "ai"
    )
    in_flight_count = len(
        db.scalars(
            select(AiEngagementJob.id).where(
                AiEngagementJob.post_id == post.id,
                AiEngagementJob.job_type == "reply",
                AiEngagementJob.status.in_(("pending", "running")),
                AiEngagementJob.target_comment_id.in_(member_ids),
            )
        ).all()
    )
    if ai_reply_count + in_flight_count >= MAX_AI_REPLY_ROUNDS:
        return None

    random_source = rng or random.Random()
    timestamp = now_ms() if now is None else now
    global_minimum, global_maximum = _delay_bounds()
    delay_seconds = _random_delay(
        profile,
        random_source,
        global_minimum=global_minimum,
        global_maximum=global_maximum,
    )
    job = AiEngagementJob(
        job_type="reply",
        persona_user_id=parent_comment.author_id,
        owner_user_id=owner_user.id,
        post_id=post.id,
        target_comment_id=human_comment.id,
        dedupe_key=dedupe_key,
        run_after=timestamp + delay_seconds * 1000,
        status="pending",
        attempts=0,
    )
    db.add(job)
    db.flush()
    return job


# Explicit aliases keep the domain-facing names easy to discover.
enqueue_reply_job = enqueue_reply_job_for_human_comment


__all__ = [
    "MAX_AI_REPLY_ROUNDS",
    "MAX_TOP_LEVEL_COMMENTS",
    "MAX_TOP_LEVEL_LIKES",
    "ThreadCommentRow",
    "cancel_pending_jobs_for_user",
    "enqueue_post_engagement_jobs",
    "enqueue_reply_job",
    "enqueue_reply_job_for_human_comment",
    "load_thread_rows",
]
