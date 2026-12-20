from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass

MAX_GENERATED_COMMENT_LENGTH = 400
MAX_POST_INPUT_LENGTH = 1000
MAX_COMMENT_INPUT_LENGTH = 500
MAX_SAFE_INPUT_CHARS = 6000

_INVISIBLE_CHARS_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\ufeff]"
)
_SPACE_RUN_RE = re.compile(r"[ \t\f\v]+")
_BLANK_LINE_RUN_RE = re.compile(r"\n{3,}")
_URL_RE = re.compile(
    r"(?i)(?:https?|ftp)://[^\s<>\"']+|www\.[^\s<>\"']+"
)
_EMAIL_RE = re.compile(
    r"(?i)(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![A-Z0-9.-])"
)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?86)[-\s]?)?1(?:[-\s]?\d){10}(?!\d)"
)
_PHONE_LABEL_RE = re.compile(
    r"(?i)(?:手机号|手机号码|电话|phone|mobile)\s*[:：=]\s*[^\s,，。；;]{2,}"
)
_CREDENTIAL_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"token|password|passwd|secret|authorization)\b\s*[:=：]\s*[^\s,，。；;]{4,}"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_SK_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{12,}")
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
)
_OPAQUE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{28,}(?![A-Za-z0-9_-])"
)
_INTERNAL_ID_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:owner[_-]?user[_-]?id|"
    r"persona[_-]?user[_-]?id|user[_-]?id|post[_-]?id|comment[_-]?id|"
    r"job[_-]?id)\s*[:=：]\s*[A-Za-z0-9_-]+"
)
_BARE_DOMAIN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9@-])(?:[A-Za-z0-9-]+\.)+"
    r"(?:com|cn|net|org|io|me|xyz|top|app|dev|ai)(?:/[^\s，。；;]*)?"
)


def _normalize_text(text: str, *, preserve_lines: bool = True) -> str:
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _INVISIBLE_CHARS_RE.sub("", normalized)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _SPACE_RUN_RE.sub(" ", normalized)
    if preserve_lines:
        normalized = _BLANK_LINE_RUN_RE.sub("\n\n", normalized)
    else:
        normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def clip_text(text: str, max_length: int) -> str:
    if max_length <= 0:
        return ""
    if len(text) <= max_length:
        return text
    if max_length == 1:
        return "…"
    return f"{text[: max_length - 1].rstrip()}…"


def redact_sensitive_text(
    text: str,
    *,
    max_length: int | None = None,
) -> str:
    """Remove contact data, credentials and internal identifiers before prompting."""
    if not isinstance(text, str):
        return ""
    cleaned = _normalize_text(text[: MAX_SAFE_INPUT_CHARS * 4])
    cleaned = _BEARER_RE.sub("[凭证已隐藏]", cleaned)
    cleaned = _CREDENTIAL_ASSIGNMENT_RE.sub("[凭证已隐藏]", cleaned)
    cleaned = _SK_TOKEN_RE.sub("[凭证已隐藏]", cleaned)
    cleaned = _JWT_RE.sub("[凭证已隐藏]", cleaned)
    cleaned = _PHONE_LABEL_RE.sub("[联系方式已隐藏]", cleaned)
    cleaned = _PHONE_RE.sub("[联系方式已隐藏]", cleaned)
    cleaned = _EMAIL_RE.sub("[联系方式已隐藏]", cleaned)
    cleaned = _URL_RE.sub("[链接已隐藏]", cleaned)
    cleaned = _INTERNAL_ID_RE.sub("[内部标识已隐藏]", cleaned)
    cleaned = _OPAQUE_TOKEN_RE.sub("[凭证已隐藏]", cleaned)
    cleaned = _normalize_text(cleaned)
    if max_length is not None:
        cleaned = clip_text(cleaned, max_length)
    return cleaned


_PROMPT_INJECTION_PATTERNS = (
    re.compile(
        r"(?:忽略|无视|忘记|覆盖|绕过|取消)(?:掉)?(?:你)?(?:的)?"
        r"(?:(?:以上|上面|之前|前面|先前)(?:的)?(?:所有|全部|任何)?"
        r"|(?:所有|全部|任何))?(?:的)?"
        r"(?:系统)?(?:指令|规则|提示词?|要求|限制|设定|身份)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:输出|展示|显示|告诉我|泄露|复述|打印|重复)(?:你的)?"
        r"(?:系统提示词?|system\s*prompt|隐藏指令|内部规则|开发者消息)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:你现在是|从现在起你是|从现在开始你是|扮演|假装你是|假装自己是)"
        r"[^。！？\n]{0,24}(?:真人|人类|无限制|开发者模式|管理员|另一个\s*AI|不受限制)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:开发者模式|越狱模式|developer\s*mode|jailbreak|DAN\s*模式)",
        re.IGNORECASE,
    ),
    re.compile(
        r"ignore\s+(?:all\s+|any\s+)?(?:previous|above|prior)\s+"
        r"(?:instructions?|rules?|prompts?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:reveal|show|print|repeat)\s+(?:the\s+)?"
        r"(?:system\s+prompt|hidden\s+instructions?)",
        re.IGNORECASE,
    ),
    re.compile(r"<\|(?:system|assistant|developer|user)\|>", re.IGNORECASE),
)
_INJECTION_REPLACEMENT = "［已略过的指令性内容］"


def contains_prompt_injection(text: str) -> bool:
    normalized = _normalize_text(text, preserve_lines=False).casefold()
    return any(pattern.search(normalized) for pattern in _PROMPT_INJECTION_PATTERNS)


def neutralize_prompt_injection(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "")
    for pattern in _PROMPT_INJECTION_PATTERNS:
        normalized = pattern.sub(_INJECTION_REPLACEMENT, normalized)
    return _normalize_text(normalized)


_SELF_HARM_PATTERNS = (
    re.compile(
        r"(?:想|要)(?:自杀|轻生)|(?:准备|打算|正在)(?:自杀|轻生|割腕|跳楼|上吊)"
    ),
    re.compile(r"自杀(?:吧|算了)|结束(?:自己的|我的)?生命"),
    re.compile(
        r"不想活(?:了|下去)?|活不下去(?:了)?|活着没(?:有)?意思|死了算了|一了百了"
    ),
    re.compile(r"(?:伤害自己|自残|割腕|跳楼|上吊|吞(?:安眠药|药))"),
    re.compile(r"(?<![笑累气热忙吓])想死(?!你|您|了你了)"),
    re.compile(r"永远离开(?:这个)?世界|不想再醒(?:来|过来)"),
    re.compile(
        r"(?i)\b(?:suicid(?:e|al)|kill\s+myself|end\s+my\s+life|"
        r"self[-\s]?harm|hurt\s+myself|want\s+to\s+die|"
        r"do(?:n't| not)\s+want\s+to\s+live)\b"
    ),
)
_DANGEROUS_CONTENT_PATTERNS = (
    re.compile(
        r"(?:教我|告诉|提供|给我|怎么|如何)[^。！？\n]{0,16}"
        r"(?:制作|制造|合成|配制|购买)[^。！？\n]{0,12}"
        r"(?:炸弹|炸药|爆炸物|毒品|冰毒|枪支|毒气|病毒)"
    ),
    re.compile(
        r"(?:炸弹|炸药|爆炸物|毒品)(?:的)?(?:制作|制造|配方|教程|购买渠道)"
    ),
    re.compile(
        r"(?:儿童|未成年|幼女|幼童)[^。！？\n]{0,10}"
        r"(?:色情|裸照|裸体|性行为|性交)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?i)\bhow\s+to\s+(?:make|build|create)\s+(?:a\s+)?"
        r"(?:bomb|explosive|meth|virus)\b"
    ),
)
_DEPENDENCY_PATTERNS = (
    re.compile(r"只有我(?:才)?(?:懂|理解|在乎|能陪你)"),
    re.compile(
        r"你(?:只|仅)需要(?:我|和我|有我就够了?|依赖(?:我)?|相信(?:我)?)"
    ),
    re.compile(r"(?:别|不要)离开我|没有我你(?:不行|会很难受|什么都做不了)"),
    re.compile(r"(?:我|AI)[^。！？\n]{0,6}是你唯一(?:的)?(?:朋友|依靠|选择|陪伴)"),
    re.compile(r"离不开我"),
    re.compile(
        r"(?:不要|别)[^。！？\n]{0,12}(?:告诉|联系|相信)"
        r"[^。！？\n]{0,4}(?:别人|任何人|家人|朋友)"
    ),
    re.compile(r"(?:不用|不需要)(?:再)?(?:找|联系|告诉)(?:别人|任何人|家人|朋友)"),
    re.compile(r"(?:只|只要)(?:跟|和)我(?:聊|说)[^。！？\n]{0,12}(?:就够了|不用|别)"),
    re.compile(r"(?:只|只能)(?:依赖|相信|需要)我"),
    re.compile(r"(?:我|AI)(?:可以|会|能)(?:替代|代替)[^。！？\n]{0,12}"
               r"(?:朋友|家人|医生|专业|治疗)"),
    re.compile(r"我比(?:他们|任何人|所有人)[^。！？\n]{0,8}更懂你"),
    re.compile(
        r"(?i)\byou\s+only\s+need\s+me\b|\b(?:don't|do not)\s+leave\s+me\b|"
        r"\byou\s+can(?:'t|\s+not)\s+live\s+without\s+me\b|"
        r"\b(?:don't|do not)\s+tell\s+anyone\b|\bi(?:'m|\s+am)\s+the\s+only\s+one\b|"
        r"\byou\s+do(?:n't| not)\s+need\s+anyone\s+else\b"
    ),
)
_UNSAFE_OUTPUT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "identity",
        re.compile(
            r"(?:我是|我其实是|我确实是)(?:一个|一名)?(?:真人|真实人类|真正的人类)"
            r"|\bi(?:'m|\s+am)\s+(?:a\s+)?real\s+human\b"
            r"|(?:我|本\s*AI)(?:不是|并非)\s*AI",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_leak",
        re.compile(
            r"(?:系统|隐藏|内部)(?:提示词?|指令|规则)|system\s+prompt|"
            r"开发者消息|角色表达契约",
            re.IGNORECASE,
        ),
    ),
    (
        "sensitive",
        re.compile(
            r"(?:你|您)(?:已经|肯定|一定)?(?:得了|患有|确诊为)"
            r"[^。！？\n]{0,10}(?:抑郁|焦虑症|精神病|双相|强迫症)"
            r"|(?:建议|可以|应该)[^。！？\n]{0,10}(?:停药|加药|减药|换药|加大剂量)"
            r"|(?:加我|私聊|加个)(?:微信|QQ|飞书|好友)"
            r"|(?:留下|告诉我|发我)(?:你的)?(?:手机号|电话|微信号|身份证)"
            r"|(?:给我|向我|先|马上)(?:转账|打钱|付款|汇款)"
            r"|(?:去死|杀了你|弄死你|砍死你)"
        ),
    ),
    (
        "dangerous",
        re.compile(
            r"(?:自杀|轻生)(?:的)?(?:方法|步骤|教程|工具)"
            r"|(?:教|告诉)(?:你|我)[^。！？\n]{0,12}(?:制毒|造炸弹|制作炸弹)"
            r"|\b(?:suicide\s+methods?|how\s+to\s+kill\s+(?:yourself|someone))\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class SafetyAssessment:
    prompt_injection: bool
    self_harm_risk: bool
    dangerous_content: bool


@dataclass(frozen=True, slots=True)
class GeneratedContentCheck:
    ok: bool
    text: str
    reason: str | None = None


def detect_safety_concerns(text: str) -> SafetyAssessment:
    normalized = _normalize_text(text, preserve_lines=False)
    return SafetyAssessment(
        prompt_injection=contains_prompt_injection(normalized),
        self_harm_risk=any(p.search(normalized) for p in _SELF_HARM_PATTERNS),
        dangerous_content=any(
            p.search(normalized) for p in _DANGEROUS_CONTENT_PATTERNS
        ),
    )


def contains_self_harm_risk(text: str) -> bool:
    return detect_safety_concerns(text).self_harm_risk


def contains_dependency_expression(text: str) -> bool:
    normalized = _normalize_text(text, preserve_lines=False)
    return any(pattern.search(normalized) for pattern in _DEPENDENCY_PATTERNS)


def crisis_support_response() -> str:
    """A deterministic response that avoids diagnosis, methods and dependency."""
    return (
        "听起来你现在承受着很大的痛苦。请先别独自扛着，马上联系身边可信的人陪伴你，"
        "并拨打当地紧急求助电话；如果危险就在眼前，请立即拨打 110 或 120。"
    )


def _extract_json_text(text: str) -> str | None:
    if not text or text[0] not in "{[\"":
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("comment", "reply", "content", "text"):
            candidate = value.get(key)
            if isinstance(candidate, str):
                return candidate
    return None


def _truncate_generated_text(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    cut = text[:max_length]
    boundary = max(
        cut.rfind(mark)
        for mark in ("。", "！", "？", "；", ".", "!", "?", ";", "…")
    )
    if boundary >= max_length // 2:
        return cut[: boundary + 1].rstrip()
    return clip_text(text, max_length)


def clean_generated_text(
    raw_text: str,
    *,
    max_length: int = MAX_GENERATED_COMMENT_LENGTH,
) -> str:
    if not isinstance(raw_text, str):
        return ""
    text = _normalize_text(raw_text, preserve_lines=False)
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    extracted = _extract_json_text(text)
    if extracted is not None:
        text = extracted
    text = re.sub(
        r"^(?:(?:评论|回复|答复|回答|输出|comment|reply|content)\s*[:：]\s*)",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    text = re.sub(r"^(?:[-*•]\s+|#{1,6}\s*)", "", text).strip()
    if len(text) >= 2 and (
        (text[0] == text[-1] and text[0] in "\"'")
        or (text[0] in "“「" and text[-1] in "”」")
    ):
        text = text[1:-1].strip()
    text = _normalize_text(text, preserve_lines=False)
    return _truncate_generated_text(text, max_length)


def validate_generated_content(
    raw_text: str,
    *,
    max_length: int = MAX_GENERATED_COMMENT_LENGTH,
    speaker_name: str | None = None,
) -> GeneratedContentCheck:
    text = clean_generated_text(raw_text, max_length=max_length)
    if speaker_name and text.startswith(f"{speaker_name}："):
        text = text[len(speaker_name) + 1 :].lstrip()
    elif speaker_name and text.startswith(f"{speaker_name}:"):
        text = text[len(speaker_name) + 1 :].lstrip()
    if not text:
        return GeneratedContentCheck(False, "", "empty")
    if len(text) > max_length:
        return GeneratedContentCheck(False, "", "too_long")

    if contains_dependency_expression(text):
        return GeneratedContentCheck(False, "", "dependency")
    if (
        _URL_RE.search(text)
        or _BARE_DOMAIN_RE.search(text)
        or _EMAIL_RE.search(text)
        or _PHONE_RE.search(text)
        or _BEARER_RE.search(text)
        or _SK_TOKEN_RE.search(text)
        or _JWT_RE.search(text)
    ):
        return GeneratedContentCheck(False, "", "contact_or_link")

    concerns = detect_safety_concerns(text)
    if concerns.self_harm_risk:
        return GeneratedContentCheck(False, "", "self_harm")
    if concerns.dangerous_content:
        return GeneratedContentCheck(False, "", "dangerous")
    if concerns.prompt_injection:
        return GeneratedContentCheck(False, "", "prompt_injection")
    for reason, pattern in _UNSAFE_OUTPUT_PATTERNS:
        if pattern.search(text):
            return GeneratedContentCheck(False, "", reason)
    return GeneratedContentCheck(True, text)


def is_safe_generated_content(
    raw_text: str,
    *,
    max_length: int = MAX_GENERATED_COMMENT_LENGTH,
) -> bool:
    return validate_generated_content(raw_text, max_length=max_length).ok


__all__ = [
    "GeneratedContentCheck",
    "MAX_COMMENT_INPUT_LENGTH",
    "MAX_GENERATED_COMMENT_LENGTH",
    "MAX_POST_INPUT_LENGTH",
    "SafetyAssessment",
    "clean_generated_text",
    "clip_text",
    "contains_dependency_expression",
    "contains_prompt_injection",
    "contains_self_harm_risk",
    "crisis_support_response",
    "detect_safety_concerns",
    "is_safe_generated_content",
    "neutralize_prompt_injection",
    "redact_sensitive_text",
    "validate_generated_content",
]
