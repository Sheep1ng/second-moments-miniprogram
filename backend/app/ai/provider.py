from __future__ import annotations

import asyncio
import math
import os
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent
MAX_PROVIDER_IMAGES = 3
MAX_PROVIDER_IMAGE_BYTES = 2 * 1024 * 1024
STANDARD_MAX_TOKENS = 700
DEEPSEEK_THINKING_MAX_TOKENS = 4096
DEEPSEEK_REASONING_EFFORT = "max"
DEFAULT_TIMEOUT_SECONDS = 90.0
STANDARD_TEMPERATURE = 0.9
SUPPORTED_IMAGE_TYPES = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"}
)


def _load_local_env() -> None:
    # Existing process environment always wins; backend/.env is preferred locally.
    for path in (BACKEND_DIR / ".env", PROJECT_DIR / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)


def _positive_float(raw: str | None, default: float) -> float:
    try:
        value = float(raw) if raw else default
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return value


def _env_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().casefold() not in {"0", "false", "off", "no"}


def _reasoning_effort(raw: str | None) -> str:
    value = (raw or "").strip().casefold()
    return value if value in {"low", "medium", "high", "max"} else "max"


@dataclass(frozen=True, slots=True)
class LlmConfig:
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    model: str = ""
    vision_model: str = ""
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    thinking_enabled: bool = True
    reasoning_effort: str = DEEPSEEK_REASONING_EFFORT

    @classmethod
    def from_env(cls) -> "LlmConfig":
        _load_local_env()
        return cls(
            base_url=os.getenv("LLM_BASE_URL", "").strip(),
            api_key=os.getenv("LLM_API_KEY", "").strip(),
            model=os.getenv("LLM_MODEL", "").strip(),
            vision_model=os.getenv("LLM_VISION_MODEL", "").strip(),
            timeout_seconds=_positive_float(
                os.getenv("LLM_TIMEOUT_SECONDS"),
                DEFAULT_TIMEOUT_SECONDS,
            ),
            thinking_enabled=_env_bool(
                os.getenv("LLM_THINKING_ENABLED"),
                True,
            ),
            reasoning_effort=_reasoning_effort(
                os.getenv("LLM_REASONING_EFFORT"),
            ),
        )

    @property
    def text_enabled(self) -> bool:
        return bool(self.base_url and self.model)

    @property
    def vision_enabled(self) -> bool:
        return bool(self.base_url and self.vision_model)


@dataclass(frozen=True, slots=True)
class LlmImage:
    data: bytes = field(repr=False)
    content_type: str = "image/jpeg"

    def data_url(self) -> str:
        import base64

        encoded = base64.b64encode(self.data).decode("ascii")
        return f"data:{self.content_type};base64,{encoded}"


class LlmError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


class LlmNotConfigured(LlmError):
    def __init__(self) -> None:
        super().__init__("model_not_configured")


def _build_endpoint(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise LlmError("invalid_base_url")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _uses_deepseek_thinking_mode(model: str) -> bool:
    """Enable max-effort thinking for DeepSeek models to improve nuance."""
    return "deepseek" in model.strip().casefold()


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            seconds = retry_at.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    if not math.isfinite(seconds) or seconds < 0:
        return 0.0
    return min(seconds, 5.0)


class LlmProvider:
    """Minimal async OpenAI-compatible Chat Completions client."""

    def __init__(
        self,
        config: LlmConfig | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
        sleeper: Callable[[float], Awaitable[Any]] | None = None,
    ) -> None:
        self.config = config or LlmConfig.from_env()
        self._client = client
        self._owns_client = client is None
        self._transport = transport
        self._max_retries = max(0, min(int(max_retries), 5))
        self._retry_base_delay = max(0.0, float(retry_base_delay))
        self._sleep = sleeper or asyncio.sleep

    @property
    def supports_vision(self) -> bool:
        return self.config.vision_enabled

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.timeout_seconds),
                follow_redirects=False,
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "LlmProvider":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    @staticmethod
    def _validate_images(images: Sequence[LlmImage]) -> tuple[LlmImage, ...]:
        validated = tuple(images)
        if len(validated) > MAX_PROVIDER_IMAGES:
            raise LlmError("too_many_images")
        for image in validated:
            if (
                image.content_type not in SUPPORTED_IMAGE_TYPES
                or not image.data
                or len(image.data) > MAX_PROVIDER_IMAGE_BYTES
            ):
                raise LlmError("invalid_image")
        return validated

    def _build_payload(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        images: Sequence[LlmImage],
        model_override: str | None,
    ) -> dict[str, Any]:
        if images:
            if not self.config.vision_model and not model_override:
                raise LlmError("vision_model_not_configured")
            model = (model_override or self.config.vision_model).strip()
            if not self.config.base_url or not model:
                raise LlmNotConfigured()
            user_content: str | list[dict[str, Any]] = [
                {"type": "text", "text": user_prompt},
                *(
                    {
                        "type": "image_url",
                        "image_url": {"url": image.data_url()},
                    }
                    for image in images
                ),
            ]
        else:
            model = (model_override or self.config.model).strip()
            if not self.config.base_url or not model:
                raise LlmNotConfigured()
            user_content = user_prompt
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": STANDARD_TEMPERATURE,
            "max_tokens": STANDARD_MAX_TOKENS,
            "stream": False,
        }
        if _uses_deepseek_thinking_mode(model):
            if self.config.thinking_enabled:
                payload["thinking"] = {"type": "enabled"}
                payload["reasoning_effort"] = self.config.reasoning_effort
                payload["max_tokens"] = DEEPSEEK_THINKING_MAX_TOKENS
            else:
                payload["thinking"] = {"type": "disabled"}
        return payload

    @staticmethod
    def _extract_text(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError:
            raise LlmError("invalid_response", retryable=True) from None
        if not isinstance(data, dict):
            raise LlmError("invalid_response", retryable=True)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LlmError("invalid_response", retryable=True)
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise LlmError("invalid_response", retryable=True)
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict):
                    candidate = part.get("text")
                    if isinstance(candidate, str):
                        parts.append(candidate)
            text = "".join(parts)
        else:
            text = ""
        if not text.strip():
            raise LlmError("empty_response", retryable=True)
        return text

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        images: Sequence[LlmImage] = (),
        model: str | None = None,
    ) -> str:
        if not system_prompt.strip() or not user_prompt.strip():
            raise LlmError("invalid_request")
        validated_images = self._validate_images(images)
        payload = self._build_payload(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            images=validated_images,
            model_override=model,
        )
        endpoint = _build_endpoint(self.config.base_url)

        last_error = LlmError("provider_error")
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._get_client().post(
                    endpoint,
                    headers=self._headers(),
                    json=payload,
                )
                status_code = response.status_code
                if 200 <= status_code < 300:
                    return self._extract_text(response)
                if status_code in {401, 403}:
                    raise LlmError("authentication_failed")
                if status_code == 429:
                    raise LlmError(
                        "rate_limited",
                        retryable=True,
                        retry_after=_parse_retry_after(
                            response.headers.get("retry-after")
                        ),
                    )
                if status_code == 408 or 500 <= status_code < 600:
                    raise LlmError(
                        "timeout" if status_code == 408 else "server_error",
                        retryable=True,
                        retry_after=_parse_retry_after(
                            response.headers.get("retry-after")
                        ),
                    )
                raise LlmError("request_rejected")
            except httpx.TimeoutException:
                last_error = LlmError("timeout", retryable=True)
            except httpx.NetworkError:
                last_error = LlmError("network_error", retryable=True)
            except httpx.RequestError:
                last_error = LlmError("network_error", retryable=True)
            except LlmError as error:
                last_error = error

            if not last_error.retryable or attempt >= self._max_retries:
                raise last_error
            delay = self._retry_base_delay * (2**attempt)
            if last_error.retry_after is not None:
                delay = max(delay, last_error.retry_after)
            if delay > 0:
                await self._sleep(delay)
        raise last_error


def create_provider_from_env() -> LlmProvider:
    return LlmProvider(LlmConfig.from_env())


OpenAICompatibleProvider = LlmProvider
LlmSettings = LlmConfig


__all__ = [
    "LlmConfig",
    "LlmError",
    "LlmImage",
    "LlmNotConfigured",
    "LlmProvider",
    "LlmSettings",
    "OpenAICompatibleProvider",
    "create_provider_from_env",
]
