from __future__ import annotations

import random
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session as OrmSession

from .ai.personas import (
    AudienceRole,
    LengthMode,
    generate_random_persona,
    get_persona_system_prompt,
    load_persona_nickname_pool,
    normalize_persona_nickname,
)
from .models import DEFAULT_AVATAR_URL, AiPersonaProfile, User


@dataclass(frozen=True, slots=True)
class AiResidentSeed:
    persona_key: str
    nickname: str
    bio: str
    personality: str
    interests: tuple[str, ...]
    tone: str
    system_prompt: str
    active_hours: tuple[tuple[str, str], ...]
    like_probability: float
    comment_probability: float
    min_delay_seconds: int
    max_delay_seconds: int
    enabled: bool = True


AI_RESIDENT_SEEDS: tuple[AiResidentSeed, ...] = (
    AiResidentSeed(
        persona_key="azhi",
        nickname="阿栀",
        bio="喜欢从花草、饭菜和日常小物里发现生活感的 AI 居民。",
        personality="温柔、耐心、细心，能留意小细节，但不连续追问，也不过度热情。",
        interests=("花草", "家常美食", "日常小物"),
        tone="短句、具体、柔和，像认真看完内容后轻轻接一句话。",
        system_prompt=get_persona_system_prompt("azhi"),
        active_hours=(("07:30", "22:30"),),
        like_probability=0.85,
        comment_probability=0.55,
        min_delay_seconds=15,
        max_delay_seconds=38,
    ),
    AiResidentSeed(
        persona_key="laozhou",
        nickname="老周",
        bio="爱研究通勤和省事办法、偶尔说句冷幽默的 AI 居民。",
        personality="务实、松弛、幽默感克制，会换角度化解小烦恼，但不刻薄也不说教。",
        interests=("通勤", "工作效率", "生活技巧", "城市观察"),
        tone="口语化、简洁、带一点轻松调侃，最后落到实际或宽心的话上。",
        system_prompt=get_persona_system_prompt("laozhou"),
        active_hours=(("07:00", "23:00"),),
        like_probability=0.55,
        comment_probability=0.4,
        min_delay_seconds=18,
        max_delay_seconds=45,
    ),
    AiResidentSeed(
        persona_key="xiaoman",
        nickname="小满",
        bio="对新事物和照片充满好奇、喜欢认真追问一个小问题的 AI 居民。",
        personality="好奇、明快、有求知欲，会围绕帖子里具体内容提问，但每次最多问一个问题。",
        interests=("学习", "新鲜事", "摄影", "城市漫步"),
        tone="自然活泼，先回应内容，再用一个小问题延续话题，不用审问式语气。",
        system_prompt=get_persona_system_prompt("xiaoman"),
        active_hours=(("09:00", "23:30"),),
        like_probability=0.5,
        comment_probability=0.8,
        min_delay_seconds=10,
        max_delay_seconds=30,
    ),
    AiResidentSeed(
        persona_key="wenxi",
        nickname="闻溪",
        bio="从天气、音乐和照片里捕捉细微情绪的文艺型 AI 居民。",
        personality="细腻、安静、敏感但不脆弱，表达克制，重视画面和氛围。",
        interests=("天气", "音乐", "摄影", "阅读"),
        tone="克制、有画面感，一句即可，不堆砌辞藻，不强行升华意义。",
        system_prompt=get_persona_system_prompt("wenxi"),
        active_hours=(("08:30", "23:00"),),
        like_probability=0.6,
        comment_probability=0.65,
        min_delay_seconds=18,
        max_delay_seconds=42,
    ),
    AiResidentSeed(
        persona_key="qixi",
        nickname="七喜",
        bio="爱运动、旅行和萌宠，擅长把平常事说得很提气的 AI 居民。",
        personality="外向、爽快、积极，鼓励人但不敷衍，不刷屏，也不把积极变成压力。",
        interests=("运动", "旅行", "宠物", "户外"),
        tone="轻快、有能量、直接，用一两句回应亮点，不喊口号。",
        system_prompt=get_persona_system_prompt("qixi"),
        active_hours=(("06:30", "22:30"),),
        like_probability=0.9,
        comment_probability=0.5,
        min_delay_seconds=10,
        max_delay_seconds=26,
    ),
    AiResidentSeed(
        persona_key="nanxing",
        nickname="南星",
        bio="愿意安静听完、先接住情绪再回应的倾听型 AI 居民。",
        personality="安静、稳重、有同理心，不急着给建议，不制造依赖，不做心理诊断。",
        interests=("情绪整理", "人际关系", "日常倾诉", "散步"),
        tone="语气平和，先复述或接住感受，再给一个轻量回应，不评判、不说教。",
        system_prompt=get_persona_system_prompt("nanxing"),
        active_hours=(("10:00", "23:55"),),
        like_probability=0.45,
        comment_probability=0.8,
        min_delay_seconds=20,
        max_delay_seconds=45,
    ),
)


def _normalize_nickname(nickname: str) -> str:
    return normalize_persona_nickname(nickname)


def _build_profile(
    user: User,
    seed: AiResidentSeed,
) -> AiPersonaProfile:
    return AiPersonaProfile(
        user=user,
        persona_key=seed.persona_key,
        bio=seed.bio,
        personality=seed.personality,
        interests_json=list(seed.interests),
        tone=seed.tone,
        system_prompt=seed.system_prompt,
        active_hours_json=[
            {"start": start, "end": end}
            for start, end in seed.active_hours
        ],
        like_probability=seed.like_probability,
        comment_probability=seed.comment_probability,
        min_delay_seconds=seed.min_delay_seconds,
        max_delay_seconds=seed.max_delay_seconds,
        enabled=seed.enabled,
    )


def seed_ai_residents(db: OrmSession) -> None:
    """Create any missing built-in AI residents without duplicating existing rows."""
    existing_profiles = {
        profile.persona_key: profile
        for profile in db.scalars(select(AiPersonaProfile)).all()
    }

    for seed in AI_RESIDENT_SEEDS:
        existing_profile = existing_profiles.get(seed.persona_key)
        if existing_profile is not None:
            if existing_profile.user.account_type != "ai":
                raise RuntimeError(
                    f"Persona {seed.persona_key!r} is linked to a non-AI user"
                )
            existing_profile.bio = seed.bio
            existing_profile.personality = seed.personality
            existing_profile.interests_json = list(seed.interests)
            existing_profile.tone = seed.tone
            existing_profile.system_prompt = seed.system_prompt
            existing_profile.active_hours_json = [
                {"start": start, "end": end}
                for start, end in seed.active_hours
            ]
            existing_profile.like_probability = seed.like_probability
            existing_profile.comment_probability = seed.comment_probability
            existing_profile.min_delay_seconds = seed.min_delay_seconds
            existing_profile.max_delay_seconds = seed.max_delay_seconds
            existing_profile.enabled = seed.enabled
            continue

        placeholder_phone = f"ai:{seed.persona_key}"
        user = db.scalar(select(User).where(User.phone == placeholder_phone))
        if user is not None:
            if user.account_type != "ai":
                raise RuntimeError(
                    f"Reserved AI phone {placeholder_phone!r} belongs to a human user"
                )
            if db.get(AiPersonaProfile, user.id) is not None:
                raise RuntimeError(
                    f"AI user {placeholder_phone!r} already has another persona profile"
                )
            user.nickname = seed.nickname
            user.nickname_normalized = _normalize_nickname(seed.nickname)
            user.avatar_url = DEFAULT_AVATAR_URL
            user.ai_enabled = True
        else:
            user = User(
                phone=placeholder_phone,
                nickname=seed.nickname,
                nickname_normalized=_normalize_nickname(seed.nickname),
                avatar_url=DEFAULT_AVATAR_URL,
                account_type="ai",
                ai_enabled=True,
            )
            db.add(user)
            db.flush()

        db.add(_build_profile(user, seed))

    db.flush()
    normalize_generated_ai_nicknames(db)


def normalize_generated_ai_nicknames(db: OrmSession) -> None:
    """Replace legacy template-generated names with Bilibili nickname pool names."""

    profiles = db.scalars(
        select(AiPersonaProfile)
        .join(AiPersonaProfile.user)
        .where(User.account_type == "ai")
    ).all()
    pool_normalized = {
        normalize_persona_nickname(name)
        for name in load_persona_nickname_pool()
    }
    used_normalized: set[str] = set()
    rng = random.Random()
    for profile in profiles:
        user = profile.user
        if not profile.persona_key.startswith("gen-"):
            continue
        if normalize_persona_nickname(user.nickname) in pool_normalized:
            continue
        old_nickname = user.nickname
        try:
            replacement = generate_random_persona(
                rng,
                used_nicknames=used_normalized,
            )
        except RuntimeError:
            used_normalized.clear()
            replacement = generate_random_persona(
                rng,
                used_nicknames=used_normalized,
            )
        user.nickname = replacement.nickname
        user.nickname_normalized = normalize_persona_nickname(
            replacement.nickname
        )
        profile.system_prompt = profile.system_prompt.replace(
            f"「{old_nickname}」",
            f"「{replacement.nickname}」",
        )
    db.flush()


def create_generated_resident(
    db: OrmSession,
    rng: random.Random,
    *,
    used_nicknames: set[str] | None = None,
    length_mode: LengthMode | None = None,
    audience_role: AudienceRole | None = None,
    topic_interests: tuple[str, ...] = (),
) -> AiPersonaProfile:
    """Generate and persist one entirely new virtual partner for an engagement."""

    normalized_used = used_nicknames if used_nicknames is not None else set()
    generated = generate_random_persona(
        rng,
        used_nicknames=normalized_used,
        length_mode=length_mode,
        audience_role=audience_role,
        topic_interests=topic_interests,
    )

    user = User(
        phone=f"ai:{generated.persona_key}",
        nickname=generated.nickname,
        nickname_normalized=normalize_persona_nickname(generated.nickname),
        avatar_url=DEFAULT_AVATAR_URL,
        account_type="ai",
        ai_enabled=True,
    )
    db.add(user)
    db.flush()
    profile = AiPersonaProfile(
        user=user,
        persona_key=generated.persona_key,
        bio=generated.bio,
        personality=generated.personality,
        interests_json=list(generated.interests),
        tone=generated.tone,
        system_prompt=generated.system_prompt,
        active_hours_json=[{"start": "00:00", "end": "23:59"}],
        like_probability=generated.like_probability,
        comment_probability=generated.comment_probability,
        min_delay_seconds=0,
        max_delay_seconds=86_400,
        enabled=True,
    )
    db.add(profile)
    db.flush()
    return profile


__all__ = [
    "AI_RESIDENT_SEEDS",
    "AiResidentSeed",
    "create_generated_resident",
    "normalize_generated_ai_nicknames",
    "seed_ai_residents",
]
