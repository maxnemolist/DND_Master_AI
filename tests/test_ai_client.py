"""Regression tests for the native Ollama client."""

import os
import unittest
from unittest.mock import patch

import httpx

from ai.client import (
    AIClient,
    AIProviderUnavailableError,
    LLMParseError,
    OllamaClient,
)


class FakeResponse:
    def __init__(self, content: str, done_reason: str = "stop") -> None:
        self._content = content
        self._done_reason = done_reason
        self.text = ""

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "message": {
                "role": "assistant",
                "content": self._content,
                "thinking": "",
            },
            "done_reason": self._done_reason,
            "prompt_eval_count": 24,
            "eval_count": 32,
        }


class OllamaClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = patch.dict(
            os.environ,
            {
                "OLLAMA_HOST": "http://localhost:11434",
                "OLLAMA_MODEL": "qwen3.5:4b",
                "OLLAMA_KEEP_ALIVE": "10m",
                # Old VEGA settings may remain in a user's .env. They must
                # never override the local Ollama provider.
                "VEGA_API_KEY": "stale_key_must_not_be_used",
                "VEGA_BASE_URL": "https://api.vega.chat/api/v1",
                "VEGA_MODEL": "aion-labs/aion-3.5-mini",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        # Isolate from any live data/ai_provider.json on this machine (the
        # operator may have switched the bot to a remote provider).
        self.settings_patch = patch(
            "ai.client.load_provider_settings",
            return_value={
                "provider": "ollama",
                "model": "qwen3.5:4b",
                "base_url": "http://localhost:11434",
            },
        )
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)

    @patch("ai.client.httpx.Client")
    def test_chat_json_uses_native_ollama_endpoint_and_json_mode(self, http_client_cls) -> None:
        http_client = http_client_cls.return_value
        http_client.post.return_value = FakeResponse('{"action_type":"LOOK"}')

        client = AIClient()
        result = client.chat_json(
            "qwen3.5:4b",
            [{"role": "user", "content": "Осмотрись"}],
            num_predict=256,
        )

        self.assertEqual(result, {"action_type": "LOOK"})
        client_options = http_client_cls.call_args.kwargs
        self.assertFalse(client_options["trust_env"])
        args, kwargs = http_client.post.call_args
        self.assertEqual(args[0], "http://localhost:11434/api/chat")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "qwen3.5:4b")
        self.assertEqual(payload["format"], "json")
        self.assertFalse(payload["think"])
        self.assertEqual(payload["options"]["num_predict"], 256)
        self.assertEqual(payload["options"]["num_ctx"], 16384)
        self.assertEqual(payload["keep_alive"], "10m")
        self.assertFalse(payload["stream"])
        self.assertNotIn("reasoning_effort", payload)
        self.assertNotIn("Authorization", client_options.get("headers", {}))

    @patch("ai.client.httpx.Client")
    def test_thinking_mode_is_explicit_and_has_a_token_cap(self, http_client_cls) -> None:
        http_client_cls.return_value.post.return_value = FakeResponse('{"ok":true}')

        AIClient().chat_json(
            "qwen3.5:4b",
            [{"role": "user", "content": "Сделай вывод"}],
            think=True,
            thinking_budget=512,
        )

        payload = http_client_cls.return_value.post.call_args.kwargs["json"]
        self.assertTrue(payload["think"])
        self.assertEqual(payload["options"]["num_predict"], 512)

    @patch("ai.client.httpx.Client")
    def test_model_defaults_to_local_qwen_even_with_old_vega_variables(self, http_client_cls) -> None:
        http_client_cls.return_value.post.return_value = FakeResponse("Текст ответа")

        AIClient().chat_text(
            "",
            [{"role": "user", "content": "Проверка"}],
        )

        payload = http_client_cls.return_value.post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "qwen3.5:4b")
        self.assertEqual(
            http_client_cls.return_value.post.call_args.args[0],
            "http://localhost:11434/api/chat",
        )

    @patch("ai.client.httpx.Client")
    def test_chat_text_returns_plain_text(self, http_client_cls) -> None:
        http_client_cls.return_value.post.return_value = FakeResponse("Дверь скрипит.")

        result = AIClient().chat_text(
            "qwen3.5:4b",
            [{"role": "user", "content": "Что слышно?"}],
            max_tokens=128,
        )

        self.assertEqual(result, "Дверь скрипит.")
        payload = http_client_cls.return_value.post.call_args.kwargs["json"]
        self.assertEqual(payload["options"]["num_predict"], 128)
        self.assertNotIn("format", payload)

    @patch("ai.client.httpx.Client")
    def test_empty_model_response_is_reported_as_parse_error(self, http_client_cls) -> None:
        http_client_cls.return_value.post.return_value = FakeResponse("", "length")

        with self.assertRaisesRegex(LLMParseError, "empty content"):
            AIClient().chat_json(
                "qwen3.5:4b",
                [{"role": "user", "content": "Проверка"}],
            )

    @patch("ai.client.httpx.Client")
    def test_connection_error_has_local_ollama_guidance(self, http_client_cls) -> None:
        http_client = http_client_cls.return_value
        http_client.post.side_effect = httpx.ConnectError("connection refused")

        with self.assertRaisesRegex(AIProviderUnavailableError, "Ollama запущен"):
            AIClient().chat_json(
                "qwen3.5:4b",
                [{"role": "user", "content": "Проверка"}],
            )

    def test_ai_client_and_ollama_client_are_compatible_aliases(self) -> None:
        self.assertIs(AIClient, OllamaClient)

    def test_client_does_not_require_a_remote_api_key(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            client = AIClient()
        self.assertEqual(client._base_url, "http://localhost:11434")
        self.assertEqual(client._model, "qwen3.5:4b")


if __name__ == "__main__":
    unittest.main()