from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from typing import Literal

from ..models import Post
from .safety import (
    clip_text,
    neutralize_prompt_injection,
    redact_sensitive_text,
)

MAX_TOP_LEVEL_LIKES = 30
MAX_TOP_LEVEL_COMMENTS = 15
MIN_TOP_LEVEL_LIKES = 1
MIN_TOP_LEVEL_COMMENTS = 1
MAX_COMMENT_PARTS = 3
MAX_MULTIPART_COMMENTS = 2

AudienceRole = Literal["insider", "outsider", "passerby"]
PlannedLength = Literal["tiny", "short", "medium", "long"]

_WHITESPACE_RE = re.compile(r"\s+")
_REPEATED_CHAR_RE = re.compile(r"(.)\1{5,}")
_DETAIL_HINTS = (
    "今天",
    "昨天",
    "刚才",
    "下班",
    "路上",
    "早上",
    "晚上",
    "第一次",
    "终于",
    "后来",
    "突然",
    "发现",
    "尝试",
    "坚持",
    "完成",
    "准备",
    "计划",
    "天气",
    "晚霞",
    "照片",
    "味道",
    "颜色",
    "声音",
    "心情",
    "喜欢",
    "希望",
)
_EMOTION_HINTS = (
    "开心",
    "难过",
    "委屈",
    "累",
    "崩",
    "焦虑",
    "轻松",
    "舒服",
    "治愈",
    "惊喜",
    "感动",
    "满足",
    "遗憾",
    "怀念",
    "期待",
    "紧张",
)
_UNKNOWN_REFERENCE_RE = re.compile(
    r"(?:番名|作品名|片名).{0,6}(?:认不出|没认出|不知道|不认得)"
    r"|(?:认不出|没认出|不知道|不认得).{0,6}(?:番名|作品名|片名)"
)


class PlanParseError(ValueError):
    """Raised when a planning response cannot be safely materialized."""


@dataclass(frozen=True, slots=True)
class EngagementGuardrails:
    complexity_score: float
    max_likes: int
    max_comments: int
    max_multipart_comments: int
    allow_comments: bool
    text_length: int
    image_count: int


@dataclass(frozen=True, slots=True)
class CommentPartDirection:
    length: PlannedLength
    direction: str


@dataclass(frozen=True, slots=True)
class CommentDirection:
    audience_role: AudienceRole
    length: PlannedLength
    topic: str
    direction: str
    parts: tuple[CommentPartDirection, ...] = ()

    def part_directions(self) -> tuple[CommentPartDirection, ...]:
        if self.parts:
            return self.parts
        return (CommentPartDirection(length=self.length, direction=self.direction),)


@dataclass(frozen=True, slots=True)
class EngagementPlanDraft:
    like_count: int
    comments: tuple[CommentDirection, ...]
    topic_tags: tuple[str, ...] = ()
    summary: str = ""


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return min(maximum, max(minimum, value))


def evaluate_post_guardrails(
    post: Post,
    *,
    vision_enabled: bool = True,
) -> EngagementGuardrails:
    """Put hard, conservative ceilings around the model's engagement plan."""

    text = (post.content or "").strip()
    compact = _WHITESPACE_RE.sub("", text)
    text_length = len(compact)
    image_count = min(3, len(post.images))
    image_component = image_count / 3.0

    detail_hits = sum(1 for hint in _DETAIL_HINTS if hint in compact)
    emotion_hits = sum(1 for hint in _EMOTION_HINTS if hint in compact)
    detail_component = min(1.0, (detail_hits + emotion_hits * 0.5) / 5.0)
    punctuation_component = 1.0 if any(
        mark in text for mark in ("，", "。", "！", "？", ",", ".", "!", "?", "\n")
    ) else 0.0

    complexity = (
        0.48 * min(1.0, text_length / 220.0)
        + 0.30 * image_component
        + 0.14 * detail_component
        + 0.08 * punctuation_component
    )
    if _REPEATED_CHAR_RE.search(compact):
        complexity -= 0.12
    complexity = _clamp(complexity, 0.0, 1.0)

    like_scale = _clamp(complexity * 1.15 + 0.05, 0.0, 1.0)
    max_likes = MIN_TOP_LEVEL_LIKES + round(
        (MAX_TOP_LEVEL_LIKES - MIN_TOP_LEVEL_LIKES) * like_scale
    )
    if image_count == 0 and text_length <= 20:
        max_likes = min(max_likes, 10)
    max_likes = min(MAX_TOP_LEVEL_LIKES, max(MIN_TOP_LEVEL_LIKES, max_likes))

    allow_comments = bool(compact) or (image_count > 0 and bool(vision_enabled))
    if allow_comments:
        comment_scale = _clamp(complexity * 1.15, 0.0, 1.0)
        max_comments = MIN_TOP_LEVEL_COMMENTS + round(
            (MAX_TOP_LEVEL_COMMENTS - MIN_TOP_LEVEL_COMMENTS) * comment_scale
        )
        if image_count == 0:
            if text_length <= 30:
                max_comments = min(max_comments, 3)
            elif text_length <= 70:
                max_comments = min(max_comments, 5)
            elif text_length <= 140:
                max_comments = min(max_comments, 8)
        elif text_length == 0:
            max_comments = min(max_comments, image_count + 1)
        max_comments = min(
            MAX_TOP_LEVEL_COMMENTS,
            max(MIN_TOP_LEVEL_COMMENTS, max_comments),
        )
    else:
        max_comments = 0
    max_multipart_comments = (
        min(MAX_MULTIPART_COMMENTS, 1 if max_comments <= 5 else 2)
        if allow_comments
        else 0
    )

    return EngagementGuardrails(
        complexity_score=round(complexity, 3),
        max_likes=max_likes,
        max_comments=max_comments,
        max_multipart_comments=max_multipart_comments,
        allow_comments=allow_comments,
        text_length=text_length,
        image_count=image_count,
    )


def _strip_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    return text


def _normalize_role(value: object) -> AudienceRole:
    text = str(value or "").strip().casefold()
    if text in {"insider", "圈内人", "同好", "懂行", "熟人"}:
        return "insider"
    if text in {"outsider", "圈外人", "外行", "路人粉", "旁观者"}:
        return "outsider"
    if text in {"passerby", "路人", "极简", "随手刷到"}:
        return "passerby"
    return "outsider"


def _normalize_length(value: object) -> PlannedLength:
    text = str(value or "").strip().casefold()
    if text in {"tiny", "极简", "极短", "一句话", "短词"}:
        return "tiny"
    if text in {"short", "短", "短评"}:
        return "short"
    if text in {"medium", "中", "中长", "中短"}:
        return "medium"
    if text in {"long", "长", "长评", "认真"}:
        return "long"
    return "short"


def _length_rank(length: PlannedLength) -> int:
    return {
        "tiny": 0,
        "short": 1,
        "medium": 2,
        "long": 3,
    }[length]


def _clean_plan_text(value: object, *, max_length: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = redact_sensitive_text(value, max_length=max_length)
    cleaned = neutralize_prompt_injection(cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return clip_text(cleaned, max_length)


def _direction_signature(text: str) -> str:
    normalized = re.sub(r"[\W_]+", "", text.casefold())
    return normalized


def _contains_unknown_reference(text: str) -> bool:
    return _UNKNOWN_REFERENCE_RE.search(text) is not None


def _coerce_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+", value)
        if match is not None:
            return int(match.group(0))
    return None


def parse_engagement_plan(
    raw_text: str,
    guardrails: EngagementGuardrails,
) -> EngagementPlanDraft:
    """Parse model JSON and enforce diversity and conservative hard caps."""

    text = _strip_fences(raw_text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise PlanParseError("plan_json_missing")
    try:
        payload = json.loads(text[start : end + 1])
    except (TypeError, ValueError):
        raise PlanParseError("plan_json_invalid") from None
    if not isinstance(payload, dict):
        raise PlanParseError("plan_payload_invalid")

    raw_like_count = _coerce_int(payload.get("like_count"))
    if raw_like_count is None:
        raise PlanParseError("like_count_missing")
    like_count = min(guardrails.max_likes, max(MIN_TOP_LEVEL_LIKES, raw_like_count))

    summary = _clean_plan_text(payload.get("summary"), max_length=180)
    raw_topics = payload.get("topic_tags")
    topic_tags: list[str] = []
    if isinstance(raw_topics, list):
        for item in raw_topics:
            topic = _clean_plan_text(item, max_length=24)
            if topic and topic not in topic_tags:
                topic_tags.append(topic)
            if len(topic_tags) >= 5:
                break

    raw_comments = payload.get("comments")
    if not isinstance(raw_comments, list):
        raise PlanParseError("comments_missing")

    comments: list[CommentDirection] = []
    seen_signatures: set[str] = set()
    has_unknown_reference = False
    passerby_count = 0
    multipart_comment_count = 0
    for item in raw_comments:
        if len(comments) >= guardrails.max_comments:
            break
        if isinstance(item, str):
            raw_direction = item
            role: AudienceRole = "insider"
            length: PlannedLength = "short"
            raw_topic = topic_tags[0] if topic_tags else "日常"
        elif isinstance(item, dict):
            raw_direction = (
                item.get("direction")
                or item.get("brief")
                or item.get("idea")
                or item.get("angle")
            )
            role = _normalize_role(item.get("audience_role") or item.get("role"))
            length = _normalize_length(item.get("length"))
            raw_topic = item.get("topic") or (
                topic_tags[0] if topic_tags else "日常"
            )
        else:
            continue

        direction = _clean_plan_text(raw_direction, max_length=240)
        if not direction:
            continue
        signature = _direction_signature(direction)
        if not signature or signature in seen_signatures:
            continue
        if _contains_unknown_reference(direction):
            if has_unknown_reference:
                continue
            has_unknown_reference = True
        raw_parts = item.get("parts") if isinstance(item, dict) else None
        parts: list[CommentPartDirection] = []
        part_signatures: set[str] = set()
        if isinstance(raw_parts, list):
            for part_item in raw_parts:
                if len(parts) >= MAX_COMMENT_PARTS:
                    break
                if isinstance(part_item, str):
                    raw_part_direction = part_item
                    part_length = length
                elif isinstance(part_item, dict):
                    raw_part_direction = (
                        part_item.get("direction")
                        or part_item.get("brief")
                        or part_item.get("text")
                        or part_item.get("content")
                    )
                    part_length = _normalize_length(part_item.get("length"))
                else:
                    continue
                part_direction = _clean_plan_text(
                    raw_part_direction,
                    max_length=240,
                )
                if not part_direction:
                    continue
                part_signature = _direction_signature(part_direction)
                if (
                    not part_signature
                    or part_signature in seen_signatures
                    or part_signature in part_signatures
                ):
                    continue
                if _contains_unknown_reference(part_direction):
                    if has_unknown_reference:
                        continue
                    has_unknown_reference = True
                part_signatures.add(part_signature)
                parts.append(
                    CommentPartDirection(
                        length=part_length,
                        direction=part_direction,
                    )
                )
        if role == "passerby":
            if passerby_count >= 1:
                continue
            passerby_count += 1
            length = "tiny"
            if parts:
                parts = [
                    CommentPartDirection(
                        length="tiny",
                        direction=part.direction,
                    )
                    for part in parts[:1]
                ]
        elif role == "outsider" and length == "long":
            length = "medium"
        topic = _clean_plan_text(raw_topic, max_length=24) or "日常"
        seen_signatures.add(signature)
        if len(parts) >= 2:
            if multipart_comment_count >= guardrails.max_multipart_comments:
                parts = parts[:1]
            else:
                multipart_comment_count += 1
                length = max(
                    (part.length for part in parts),
                    key=_length_rank,
                )
                seen_signatures.update(
                    _direction_signature(part.direction) for part in parts
                )
        comments.append(
            CommentDirection(
                audience_role=role,
                length=length,
                topic=topic,
                direction=direction,
                parts=tuple(parts) if len(parts) >= 2 else (),
            )
        )

    if guardrails.allow_comments and not comments:
        raise PlanParseError("no_distinct_comments")
    if not guardrails.allow_comments:
        comments = []
    elif comments and not any(
        item.audience_role == "insider" for item in comments
    ):
        first = comments[0]
        comments[0] = CommentDirection(
            audience_role="insider",
            length="short",
            topic=first.topic,
            direction=(
                f"以真正对“{first.topic}”感兴趣的圈内人身份，扣住帖子里可确认的一个细节"
                "说一句具体感受；不卖弄、不编造自己不确定的作品名或经历。"
            ),
        )

    return EngagementPlanDraft(
        like_count=like_count,
        comments=tuple(comments),
        topic_tags=tuple(topic_tags),
        summary=summary,
    )


def fallback_engagement_plan(
    guardrails: EngagementGuardrails,
    *,
    rng: random.Random,
    include_comment: bool = False,
) -> EngagementPlanDraft:
    """Conservative fallback used when planning cannot call the model."""

    upper = max(1, min(10, guardrails.max_likes))
    like_count = rng.randint(1, upper) if upper > 1 else 1
    comments: tuple[CommentDirection, ...] = ()
    if include_comment and guardrails.allow_comments:
        comments = (
            CommentDirection(
                audience_role="outsider",
                length="short",
                topic="日常",
                direction="只从自己看懂的直观感受回应一句，不硬找话题，也不假装熟悉陌生领域。",
            ),
        )
    return EngagementPlanDraft(
        like_count=min(guardrails.max_likes, like_count),
        comments=comments,
        summary="fallback_plan",
    )


def describe_guardrails(guardrails: EngagementGuardrails) -> dict[str, object]:
    return {
        "max_likes": guardrails.max_likes,
        "max_comments": guardrails.max_comments,
        "max_multipart_comments": guardrails.max_multipart_comments,
        "max_parts_per_comment": MAX_COMMENT_PARTS,
        "allow_comments": guardrails.allow_comments,
        "complexity_hint": guardrails.complexity_score,
        "text_length": guardrails.text_length,
        "image_count": guardrails.image_count,
    }


__all__ = [
    "AudienceRole",
    "CommentDirection",
    "CommentPartDirection",
    "EngagementGuardrails",
    "EngagementPlanDraft",
    "MAX_COMMENT_PARTS",
    "MAX_MULTIPART_COMMENTS",
    "MAX_TOP_LEVEL_COMMENTS",
    "MAX_TOP_LEVEL_LIKES",
    "MIN_TOP_LEVEL_COMMENTS",
    "MIN_TOP_LEVEL_LIKES",
    "PlanParseError",
    "PlannedLength",
    "describe_guardrails",
    "evaluate_post_guardrails",
    "fallback_engagement_plan",
    "parse_engagement_plan",
]
