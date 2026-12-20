from __future__ import annotations

import base64
import json
import unittest
from unittest.mock import patch

import httpx

from backend.app.ai.provider import (
    LlmConfig,
    LlmError,
    LlmImage,
    LlmNotConfigured,
    LlmProvider,
)


def _completion(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": text}}]},
    )


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_compatible_request_uses_backend_only_key(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return _completion("平凡的一顿饭也很值得记下。")

        provider = LlmProvider(
            LlmConfig(
                base_url="https://models.example/v1",
                api_key="test-secret-key",
                model="text-model",
                vision_model="vision-model",
                timeout_seconds=3,
            ),
            transport=httpx.MockTransport(handler),
        )
        try:
            text = await provider.generate("system", "user")
        finally:
            await provider.aclose()

        self.assertEqual(text, "平凡的一顿饭也很值得记下。")
        self.assertEqual(len(captured), 1)
        request = captured[0]
        self.assertEqual(
            str(request.url),
            "https://models.example/v1/chat/completions",
        )
        self.assertEqual(
            request.headers["authorization"],
            "Bearer test-secret-key",
        )
        payload = json.loads(request.content)
        self.assertEqual(payload["model"], "text-model")
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(payload["messages"][1]["content"], "user")
        self.assertEqual(payload["max_tokens"], 700)
        self.assertEqual(payload["temperature"], 0.9)
        self.assertNotIn("thinking", payload)
        self.assertNotIn("reasoning_effort", payload)
        self.assertNotIn("test-secret-key", json.dumps(payload))

    async def test_deepseek_enables_thinking_and_max_reasoning(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return _completion("那阵晚霞的颜色，听着就让人慢下来。")

        provider = LlmProvider(
            LlmConfig(
                base_url="https://api.deepseek.com",
                api_key="test-secret-key",
                model="deepseek-flash",
                vision_model="deepseek-flash",
                timeout_seconds=20,
            ),
            transport=httpx.MockTransport(handler),
        )
        try:
            result = await provider.generate("system", "user")
        finally:
            await provider.aclose()

        self.assertEqual(result, "那阵晚霞的颜色，听着就让人慢下来。")
        self.assertEqual(
            str(captured[0].url),
            "https://api.deepseek.com/chat/completions",
        )
        payload = json.loads(captured[0].content)
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertEqual(payload["reasoning_effort"], "max")
        self.assertEqual(payload["temperature"], 0.9)
        self.assertEqual(payload["max_tokens"], 4096)

    async def test_llm_config_uses_longer_default_timeout_for_thinking(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "LLM_BASE_URL": "",
                "LLM_API_KEY": "",
                "LLM_MODEL": "",
                "LLM_VISION_MODEL": "",
                "LLM_TIMEOUT_SECONDS": "",
                "LLM_THINKING_ENABLED": "",
                "LLM_REASONING_EFFORT": "",
            },
            clear=False,
        ):
            config = LlmConfig.from_env()
        self.assertEqual(config.timeout_seconds, 90.0)
        self.assertTrue(config.thinking_enabled)
        self.assertEqual(config.reasoning_effort, "max")

    async def test_retries_429_and_5xx_with_finite_attempts(self) -> None:
        attempts = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            if attempts == 2:
                return httpx.Response(503)
            return _completion("收到，慢慢来就好。")

        async def no_sleep(_seconds: float) -> None:
            return None

        provider = LlmProvider(
            LlmConfig(
                base_url="https://models.example/v1",
                model="text-model",
            ),
            transport=httpx.MockTransport(handler),
            max_retries=2,
            retry_base_delay=0,
            sleeper=no_sleep,
        )
        try:
            result = await provider.generate("system", "user")
        finally:
            await provider.aclose()
        self.assertEqual(result, "收到，慢慢来就好。")
        self.assertEqual(attempts, 3)

    async def test_provider_failures_expose_only_safe_error_codes(self) -> None:
        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("Bearer must-not-leak", request=request)

        async def no_sleep(_seconds: float) -> None:
            return None

        provider = LlmProvider(
            LlmConfig(
                base_url="https://models.example/v1",
                api_key="must-not-leak",
                model="text-model",
            ),
            transport=httpx.MockTransport(timeout_handler),
            max_retries=1,
            retry_base_delay=0,
            sleeper=no_sleep,
        )
        try:
            with self.assertRaises(LlmError) as caught:
                await provider.generate("system", "user")
        finally:
            await provider.aclose()
        self.assertEqual(caught.exception.code, "timeout")
        self.assertNotIn("must-not-leak", str(caught.exception))

    async def test_unconfigured_provider_never_opens_network_client(self) -> None:
        provider = LlmProvider(LlmConfig())
        with self.assertRaises(LlmNotConfigured):
            await provider.generate("system", "user")
        await provider.aclose()

    async def test_vision_uses_vision_model_and_data_url(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return _completion("窗边的绿植看着很有精神。")

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nGQAAAAASUVORK5CYII="
        )
        provider = LlmProvider(
            LlmConfig(
                base_url="https://models.example/v1/chat/completions",
                model="text-model",
                vision_model="vision-model",
            ),
            transport=httpx.MockTransport(handler),
        )
        try:
            result = await provider.generate(
                "system",
                "user",
                images=(LlmImage(png, "image/png"),),
            )
        finally:
            await provider.aclose()
        self.assertEqual(result, "窗边的绿植看着很有精神。")
        payload = json.loads(captured[0].content)
        self.assertEqual(payload["model"], "vision-model")
        content = payload["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(
            content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        )

    async def test_vision_request_accepts_nine_images_and_rejects_ten(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return _completion("九张图都看到了。")

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nGQAAAAASUVORK5CYII="
        )
        provider = LlmProvider(
            LlmConfig(
                base_url="https://models.example/v1",
                model="text-model",
                vision_model="vision-model",
            ),
            transport=httpx.MockTransport(handler),
        )
        nine_images = tuple(
            LlmImage(png, "image/png")
            for _index in range(9)
        )
        try:
            result = await provider.generate(
                "system",
                "user",
                images=nine_images,
            )
            with self.assertRaises(LlmError) as caught:
                await provider.generate(
                    "system",
                    "user",
                    images=nine_images + (LlmImage(png, "image/png"),),
                )
        finally:
            await provider.aclose()

        self.assertEqual(result, "九张图都看到了。")
        self.assertEqual(caught.exception.code, "too_many_images")
        self.assertEqual(len(captured), 1)
        payload = json.loads(captured[0].content)
        content = payload["messages"][1]["content"]
        image_parts = [
            part for part in content
            if part["type"] == "image_url"
        ]
        self.assertEqual(len(image_parts), 9)


if __name__ == "__main__":
    unittest.main()
