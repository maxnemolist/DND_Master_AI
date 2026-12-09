"""Regression tests for the provider-neutral RealmAI chat client."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai.client import AIClient
import ai.provider_config as provider_config


class MandatoryReasoningResponse:
    status_code = 400
    text = '{"error":{"message":"Reasoning is mandatory for this endpoint and cannot be disabled."}}'

    def raise_for_status(self):
        raise AssertionError("first response must be retried, not raised")


class EmptyContentResponse:
    status_code = 200
    text = ""

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "choices": [{
                "message": {"role": "assistant", "content": ""},
                "finish_reason": "length",
            }],
            "usage": {},
        }


class FakeOpenAIResponse:
    status_code = 200
    text = ""

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "model": "baidu/ernie-5.5-flash-preview:free",
            "choices": [{
                "message": {"role": "assistant", "content": '{"action_type":"LOOK"}'},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 11, "completion_tokens": 8},
        }


class ProviderRoutingTests(unittest.TestCase):
    @patch("ai.client.get_provider_api_key", return_value="vega_test_key")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "vega",
        "model": "baidu/ernie-5.5-flash-preview:free",
        "base_url": "https://api.vega.chat/api/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_vega_uses_openai_compatible_chat_completions(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.return_value = FakeOpenAIResponse()
        result = AIClient().chat_json(
            "old-local-model",
            [{"role": "user", "content": "Осмотрись"}],
            temperature=0.25,
            num_predict=256,
        )

        self.assertEqual(result, {"action_type": "LOOK"})
        args, kwargs = client_class.return_value.post.call_args
        self.assertEqual(
            args[0],
            "https://api.vega.chat/api/v1/chat/completions",
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer vega_test_key")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "baidu/ernie-5.5-flash-preview:free")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["max_tokens"], 256)
        self.assertEqual(payload["temperature"], 0.25)
        self.assertNotIn("think", payload)
        self.assertNotIn("keep_alive", payload)
        self.assertEqual(payload["reasoning"], {"effort": "none"})

    @patch("ai.client.get_provider_api_key", return_value="vega_test_key")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "vega",
        "model": "mock/reasoning-model",
        "base_url": "https://api.vega.chat/api/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_mandatory_reasoning_endpoint_retries_without_effort_none(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.side_effect = [
            MandatoryReasoningResponse(), FakeOpenAIResponse(),
        ]
        result = AIClient().chat_json(
            "mock/reasoning-model",
            [{"role": "user", "content": "Осмотрись"}],
            num_predict=256,
        )
        self.assertEqual(result, {"action_type": "LOOK"})
        self.assertEqual(client_class.return_value.post.call_count, 2)
        retry_payload = client_class.return_value.post.call_args_list[1].kwargs["json"]
        self.assertNotIn("reasoning", retry_payload)
        self.assertGreaterEqual(retry_payload["max_tokens"], 2048)

    @patch("ai.client.get_provider_api_key", return_value="vega_test_key")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "vega",
        "model": "stealth/tinsel-alpha",
        "base_url": "https://api.vega.chat/api/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_stealth_model_never_sends_reasoning_effort_none(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.return_value = FakeOpenAIResponse()
        AIClient().chat_json(
            "stealth/tinsel-alpha",
            [{"role": "user", "content": "Осмотрись"}],
        )
        payload = client_class.return_value.post.call_args.kwargs["json"]
        self.assertNotIn("reasoning", payload)

    @patch("ai.client.get_provider_api_key", return_value="vega_test_key")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "vega",
        "model": "stealth/tinsel-alpha",
        "base_url": "https://api.vega.chat/api/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_empty_content_retries_with_doubled_budget(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.side_effect = [
            EmptyContentResponse(), FakeOpenAIResponse(),
        ]
        result = AIClient().chat_json(
            "stealth/tinsel-alpha",
            [{"role": "user", "content": "Осмотрись"}],
            num_predict=256,
        )
        self.assertEqual(result, {"action_type": "LOOK"})
        self.assertEqual(client_class.return_value.post.call_count, 2)
        retry_payload = client_class.return_value.post.call_args_list[1].kwargs["json"]
        self.assertGreaterEqual(retry_payload["max_tokens"], 4096)

    @patch("ai.client.get_provider_api_key", return_value="vega_test_key")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "vega",
        "model": "baidu/ernie-5.5-flash-preview:free",
        "base_url": "https://api.vega.chat/api/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_vega_thinking_request_does_not_force_reasoning_off(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.return_value = FakeOpenAIResponse()
        AIClient().chat_json(
            "baidu/ernie-5.5-flash-preview:free",
            [{"role": "user", "content": "Подумай над сложным действием"}],
            think=True,
            num_predict=256,
        )

        payload = client_class.return_value.post.call_args.kwargs["json"]
        self.assertNotIn("reasoning", payload)

    @patch("ai.client.get_provider_api_key", return_value="")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "openai_compatible",
        "model": "local-model",
        "base_url": "http://127.0.0.1:1234/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_custom_openai_compatible_server_can_be_keyless(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.return_value = FakeOpenAIResponse()
        AIClient().chat_text(
            "ignored-model",
            [{"role": "user", "content": "Проверка"}],
            max_tokens=64,
        )
        args, kwargs = client_class.return_value.post.call_args
        self.assertEqual(args[0], "http://127.0.0.1:1234/v1/chat/completions")
        self.assertNotIn("Authorization", kwargs["headers"])
        self.assertEqual(kwargs["json"]["max_tokens"], 64)
        self.assertNotIn("reasoning", kwargs["json"])


class ProviderSettingsTests(unittest.TestCase):
    def test_vega_defaults_and_migrates_old_aion_placeholder_to_ernie(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "data" / "ai_provider.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text(json.dumps({
                "provider": "vega",
                "model": "aion-labs/aion-3.5-mini",
                "base_url": "https://api.vega.chat/api/v1",
            }), encoding="utf-8")
            with (
                patch.object(provider_config, "CONFIG_PATH", config_path),
                patch.dict(os.environ, {}, clear=True),
            ):
                settings = provider_config.load_provider_settings()
        self.assertEqual(settings["provider"], "vega")
        self.assertEqual(settings["model"], "baidu/ernie-5.5-flash-preview:free")

    def test_saving_provider_key_keeps_secret_out_of_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "data" / "ai_provider.json"
            data_dir = root / "data"
            env_path = root / ".env"
            env_path.write_text("VK_TOKEN=do-not-touch\n# preserve this comment\n", encoding="utf-8")
            with (
                patch.object(provider_config, "CONFIG_PATH", config_path),
                patch.object(provider_config, "DATA_DIR", data_dir),
                patch.object(provider_config, "ENV_PATH", env_path),
                patch.dict(os.environ, {}, clear=True),
            ):
                saved = provider_config.save_provider_settings(
                    "vega",
                    "baidu/ernie-5.5-flash-preview:free",
                    "https://api.vega.chat/api/v1",
                    "vega_example_secret",
                )
                raw_config = config_path.read_text(encoding="utf-8")
                raw_env = env_path.read_text(encoding="utf-8")
                self.assertEqual(saved["provider"], "vega")
                self.assertNotIn("vega_example_secret", raw_config)
                self.assertIn("vega_example_secret", raw_env)
                self.assertIn("VK_TOKEN=do-not-touch", raw_env)
                self.assertIn("# preserve this comment", raw_env)
                self.assertEqual(
                    provider_config.get_provider_api_key("vega"),
                    "vega_example_secret",
                )

    def test_unknown_provider_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Неизвестный провайдер"):
            provider_config.save_provider_settings(
                "unknown", "model", "https://example.test/v1"
            )


class FreeModelPickerTests(unittest.TestCase):
    """The admin panel must offer free models from OpenCode + the catalog."""

    def test_free_detection_handles_vega_and_zen_pricing(self):
        import admin_server

        self.assertTrue(admin_server._model_is_free({
            "id": "baidu/ernie-5.5-flash-preview:free",
            "pricing": {"prompt": "0", "completion": "0"},
        }))
        self.assertTrue(admin_server._model_is_free({
            "id": "deepseek-v4.1-flash-free",
            "cost": {"text": {
                "input": {"price": 0},
                "output": {"price": 0},
            }},
        }))
        self.assertTrue(admin_server._model_is_free({
            "id": "big-pickle",
            "cost": {"input": 0, "output": 0},
        }))
        self.assertTrue(admin_server._model_is_free({
            "id": "mimo-v2.6-flash-free", "name": "MiMo Free",
        }))
        self.assertFalse(admin_server._model_is_free({
            "id": "claude-opus-5",
            "pricing": {"prompt": "5", "completion": "25"},
        }))

    def test_free_picker_rejects_media_and_embedding_models(self):
        import admin_server

        self.assertTrue(admin_server._model_is_chat({"id": "chat/model", "type": "chat"}))
        self.assertFalse(admin_server._model_is_chat({"id": "gpt-image", "type": "image"}))
        self.assertFalse(admin_server._model_is_chat({"id": "text-embedding-3-small"}))
        self.assertFalse(admin_server._model_is_chat({
            "id": "google/lyria-3-pro-preview",
            "architecture": {"output_modalities": ["audio"]},
        }))

    def test_opencode_config_supplies_curated_free_models(self):
        import admin_server

        config = {
            "providers": {
                "vega": {
                    "settings": {"baseURL": "https://api.vega.chat/api/v1"},
                    "models": {
                        "particle-1-free": {
                            "name": "Particle-1 (бесплатная)",
                            "modelID": "particle-ai/particle-1:free",
                            "capabilities": {"tools": True},
                        },
                        "paid-model": {
                            "name": "Paid Model",
                            "modelID": "paid/model",
                        },
                        "disabled-free": {
                            "name": "Disabled (бесплатная)",
                            "modelID": "disabled/model:free",
                            "disabled": True,
                        },
                    },
                },
                "unknown": {
                    "models": {
                        "x": {"name": "X (бесплатная)", "modelID": "x/model:free"},
                    },
                },
            },
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "opencode.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with patch.object(admin_server, "OPENCODE_CONFIG_CANDIDATES", (path,)):
                models = admin_server.opencode_free_models()
        self.assertEqual([m["id"] for m in models], ["particle-ai/particle-1:free"])
        self.assertEqual(models[0]["provider"], "vega")
        self.assertEqual(models[0]["base_url"], "https://api.vega.chat/api/v1")
        self.assertEqual(models[0]["label"], "Particle-1 (бесплатная)")

    def test_missing_opencode_config_is_not_fatal(self):
        import admin_server

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(
                admin_server, "OPENCODE_CONFIG_CANDIDATES",
                (Path(temp_dir) / "nope.json",),
            ):
                self.assertEqual(admin_server.opencode_free_models(), [])


class OpenCodeProviderTests(unittest.TestCase):
    def test_opencode_provider_has_go_defaults(self):
        defaults = provider_config.PROVIDER_DEFAULTS["opencode"]
        self.assertEqual(
            defaults["base_url"],
            "https://opencode.ai/inference/go/openai/v1",
        )
        self.assertEqual(defaults["model"], "glm-5.3-flash")
        self.assertEqual(defaults["key_env"], "OPENCODE_API_KEY")

    @patch("ai.client.get_provider_api_key", return_value="oc_test_key")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "opencode",
        "model": "glm-5.3-flash",
        "base_url": "https://opencode.ai/inference/go/openai/v1",
    })
    @patch("ai.client.httpx.Client")
    def test_opencode_uses_go_chat_completions_with_session(
        self, client_class, _settings, _key
    ):
        client_class.return_value.post.return_value = FakeOpenAIResponse()
        AIClient().chat_text(
            "glm-5.3-flash",
            [{"role": "user", "content": "Проверка"}],
            max_tokens=64,
        )
        args, kwargs = client_class.return_value.post.call_args
        self.assertEqual(
            args[0],
            "https://opencode.ai/inference/go/openai/v1/chat/completions",
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer oc_test_key")
        self.assertTrue(kwargs["headers"]["x-opencode-session"])
        self.assertEqual(kwargs["headers"]["User-Agent"], "dnd-master-ai/1.0")

    @patch("ai.client.get_provider_api_key", return_value="")
    @patch("ai.client.load_provider_settings", return_value={
        "provider": "opencode",
        "model": "glm-5.3-flash",
        "base_url": "https://opencode.ai/inference/go/openai/v1",
    })
    def test_opencode_without_key_raises_clear_error(self, _settings, _key):
        from ai.client import AIProviderUnavailableError

        with self.assertRaisesRegex(AIProviderUnavailableError, "OPENCODE_API_KEY"):
            AIClient().chat_text(
                "glm-5.3-flash",
                [{"role": "user", "content": "Проверка"}],
                max_tokens=64,
            )

    def test_load_opencode_provider_uses_go_base_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "data" / "ai_provider.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text(json.dumps({
                "provider": "opencode",
                "model": "glm-5.3-flash",
                "base_url": "https://opencode.ai/inference/go/openai/v1",
            }), encoding="utf-8")
            with (
                patch.object(provider_config, "CONFIG_PATH", config_path),
                patch.dict(os.environ, {}, clear=True),
            ):
                settings = provider_config.load_provider_settings()
        self.assertEqual(settings["provider"], "opencode")
        self.assertEqual(
            settings["base_url"], "https://opencode.ai/inference/go/openai/v1"
        )
        self.assertEqual(settings["key_env"], "OPENCODE_API_KEY")

    def test_save_opencode_provider_fills_default_base_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "data" / "ai_provider.json"
            data_dir = root / "data"
            env_path = root / ".env"
            with (
                patch.object(provider_config, "CONFIG_PATH", config_path),
                patch.object(provider_config, "DATA_DIR", data_dir),
                patch.object(provider_config, "ENV_PATH", env_path),
                patch.dict(os.environ, {}, clear=True),
            ):
                saved = provider_config.save_provider_settings(
                    "opencode", "glm-5.3-flash", "",
                )
        self.assertEqual(saved["provider"], "opencode")
        self.assertEqual(saved["base_url"], "https://opencode.ai/inference/go/openai/v1")

    def test_opencode_config_lists_its_own_free_models(self):
        import admin_server

        config = {
            "providers": {
                "opencode": {
                    "settings": {
                        "baseURL": "https://opencode.ai/inference/go/openai/v1",
                    },
                    "models": {
                        "iceman-free": {
                            "name": "Iceman Contributor Free",
                            "modelID": "iceman-contributor-free",
                        },
                        "paid": {
                            "name": "Claude Opus",
                            "modelID": "claude-opus-5",
                        },
                    },
                },
            },
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "opencode.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with patch.object(admin_server, "OPENCODE_CONFIG_CANDIDATES", (path,)):
                models = admin_server.opencode_free_models()
        self.assertEqual([m["id"] for m in models], ["iceman-contributor-free"])
        self.assertEqual(models[0]["provider"], "opencode")
        self.assertEqual(
            models[0]["base_url"], "https://opencode.ai/inference/go/openai/v1"
        )

    def test_opencode_go_cost_is_recognised_as_free(self):
        import admin_server

        self.assertTrue(admin_server._model_is_free({
            "id": "iceman-contributor-free",
            "cost": {"text": {
                "input": {"price": 0, "cache": {"read": 0}},
                "output": {"price": 0},
            }},
        }))
        self.assertTrue(admin_server._model_is_free({
            "id": "subq-savant-1.4-free",
            "cost": {"text": {
                "input": {"price": 0}, "output": {"price": 0},
            }},
        }))
        self.assertFalse(admin_server._model_is_free({
            "id": "glm-5.3-flash",
            "cost": {"text": {
                "input": {"price": 0.2}, "output": {"price": 0.8},
            }},
        }))
        self.assertFalse(admin_server._model_is_chat({
            "id": "gpt-6-luna-decision", "type": "decision",
        }))


if __name__ == "__main__":
    unittest.main()
