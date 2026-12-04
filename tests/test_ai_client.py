"""Regression tests for the VEGA OpenAI-compatible client."""

import os
import unittest
from unittest.mock import patch

from ai.client import AIClient, AIProviderUnavailableError


class FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "choices": [
                {
                    "message": {"role": "assistant", "content": self._content},
                    "finish_reason": "stop",
                }
            ]
        }


class VEGAClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = patch.dict(
            os.environ,
            {
                "VEGA_API_KEY": "vega_test_key",
                "VEGA_BASE_URL": "https://api.vega.chat/api/v1",
                "VEGA_MODEL": "aion-labs/aion-3.5-mini",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    @patch("ai.client.httpx.Client")
    def test_chat_json_uses_vega_endpoint_and_json_mode(self, http_client_cls) -> None:
        http_client = http_client_cls.return_value
        http_client.post.return_value = FakeResponse('{"action_type":"LOOK"}')

        client = AIClient()
        result = client.chat_json(
            "aion-labs/aion-3.5-mini",
            [{"role": "user", "content": "Осмотрись"}],
            num_predict=256,
        )

        self.assertEqual(result, {"action_type": "LOOK"})
        http_client_cls.assert_called_once()
        client_options = http_client_cls.call_args.kwargs
        self.assertFalse(client_options["trust_env"])
        headers = client_options["headers"]
        self.assertEqual(headers["Authorization"], "Bearer vega_test_key")

        args, kwargs = http_client.post.call_args
        self.assertEqual(
            args[0],
            "https://api.vega.chat/api/v1/chat/completions",
        )
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "aion-labs/aion-3.5-mini")
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertEqual(payload["max_tokens"], 256)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertFalse(payload["stream"])

    @patch("ai.client.httpx.Client")
    def test_aion_reasoning_effort_can_be_overridden(self, http_client_cls) -> None:
        http_client_cls.return_value.post.return_value = FakeResponse("OK")

        AIClient().chat_text(
            "aion-labs/aion-3.5-mini",
            [{"role": "user", "content": "Проверка"}],
            reasoning_effort="high",
        )

        payload = http_client_cls.return_value.post.call_args.kwargs["json"]
        self.assertEqual(payload["reasoning_effort"], "high")

    @patch("ai.client.httpx.Client")
    def test_non_aion_models_do_not_receive_aion_reasoning_parameter(self, http_client_cls) -> None:
        http_client_cls.return_value.post.return_value = FakeResponse("OK")

        AIClient().chat_text(
            "openai/gpt-4o-mini",
            [{"role": "user", "content": "Проверка"}],
        )

        payload = http_client_cls.return_value.post.call_args.kwargs["json"]
        self.assertNotIn("reasoning_effort", payload)

    @patch("ai.client.httpx.Client")
    def test_chat_text_reads_openai_choices_shape(self, http_client_cls) -> None:
        http_client = http_client_cls.return_value
        http_client.post.return_value = FakeResponse("Дверь скрипит.")

        result = AIClient().chat_text(
            "aion-labs/aion-3.5-mini",
            [{"role": "user", "content": "Что слышно?"}],
            max_tokens=128,
        )

        self.assertEqual(result, "Дверь скрипит.")
        payload = http_client.post.call_args.kwargs["json"]
        self.assertEqual(payload["max_tokens"], 128)
        self.assertNotIn("options", payload)
        self.assertNotIn("think", payload)


    @patch("ai.client.httpx.Client")
    def test_legacy_ollama_model_setting_falls_back_to_aion(self, http_client_cls) -> None:
        http_client = http_client_cls.return_value
        http_client.post.return_value = FakeResponse("OK")

        AIClient().chat_text(
            "qwen3.5:4b",
            [{"role": "user", "content": "Проверка"}],
        )

        payload = http_client.post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "aion-labs/aion-3.5-mini")

    def test_missing_api_key_fails_with_actionable_message(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(AIProviderUnavailableError, "VEGA_API_KEY"):
                AIClient()


if __name__ == "__main__":
    unittest.main()
