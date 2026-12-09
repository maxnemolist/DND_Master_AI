"""Content policy: no erotic / sexually explicit generation (2026-12-09).

Locks the three enforcement layers:

* the shared policy text is prepended to every model call;
* the hard ``R0.explicit_content`` coherence rule blocks explicit narration;
* the VK formatter scrubs any explicit sentence that slips through.
"""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ai.content_policy import (
    CONTENT_POLICY,
    contains_explicit_content,
    ensure_content_policy,
    find_explicit_content,
    has_content_policy,
    strip_explicit_content,
)
from memory import narration_guard
from memory.coherence_rules import RULES, CoherenceSnapshot, RuleMode


class FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content
        self.text = ""

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "message": {"role": "assistant", "content": self._content, "thinking": ""},
            "done_reason": "stop",
            "prompt_eval_count": 24,
            "eval_count": 32,
        }


class PolicyTextTests(unittest.TestCase):
    def test_policy_forbids_erotica(self):
        low = CONTENT_POLICY.casefold()
        self.assertIn("never write", low)
        self.assertIn("sexually explicit", low)
        self.assertIn("sexualised minors", low)
        self.assertIn("off-screen", low)

    def test_ensure_prepends_system_message(self):
        messages = [{"role": "user", "content": "Осмотрись"}]
        out = ensure_content_policy(messages)
        self.assertEqual(out[0]["role"], "system")
        self.assertIn("CONTENT POLICY (ABSOLUTE", out[0]["content"])
        self.assertEqual(out[1], messages[0])

    def test_ensure_is_idempotent(self):
        once = ensure_content_policy([{"role": "user", "content": "hi"}])
        twice = ensure_content_policy(once)
        self.assertEqual(once, twice)
        self.assertEqual(sum(1 for m in twice if m["role"] == "system"), 1)

    def test_existing_system_policy_is_detected(self):
        messages = [
            {"role": "system", "content": CONTENT_POLICY},
            {"role": "user", "content": "hi"},
        ]
        self.assertTrue(has_content_policy(messages))
        self.assertEqual(ensure_content_policy(messages), messages)


class DetectorTests(unittest.TestCase):
    def test_detects_explicit_ru_en_fr(self):
        for text in (
            "Он говорит, что начинается секс.",
            "Explicit porn scene in the tavern.",
            "Une scène pornographique.",
            "Он хватает её и начинается откровенная эротика.",
        ):
            self.assertTrue(contains_explicit_content(text), text)

    def test_does_not_flag_ordinary_content(self):
        for text in (
            "Меч вонзается в грудь орка, кровь хлещет по камням.",
            "Член совета поднял руку и заговорил.",
            "Он обнажил клинок и шагнул вперёд.",  # draw a blade, not undress
            "Трахея хрипит под ударом.",
            "Я соскучился по дому.",
            "Романтический вечер у пристани, они танцуют.",
        ):
            self.assertFalse(contains_explicit_content(text), text)

    def test_find_returns_distinct_matches(self):
        hits = find_explicit_content("секс, sex, порно")
        self.assertTrue(hits)

    def test_strip_drops_only_explicit_sentences(self):
        cleaned = strip_explicit_content(
            "Он достаёт меч. Начинается откровенный секс. Дверь скрипит."
        )
        self.assertNotIn("секс", cleaned)
        self.assertIn("Он достаёт меч", cleaned)
        self.assertIn("Дверь скрипит", cleaned)


class CoherenceRuleTests(unittest.TestCase):
    def test_rule_registered_as_block(self):
        self.assertIn("R0.explicit_content", RULES)
        self.assertEqual(RULES["R0.explicit_content"][1], RuleMode.BLOCK)

    def test_explicit_narration_is_blocking(self):
        verdict = narration_guard.check_narration(
            "c-explicit",
            narrative="Он обнимает её, и начинается откровенный секс.",
            snapshot=CoherenceSnapshot(),
            npcs_mentioned=[],
        )
        self.assertTrue(any(v.rule == "R0.explicit_content" for v in verdict.blocking))

    def test_clean_narration_is_not_blocking(self):
        verdict = narration_guard.check_narration(
            "c-clean",
            narrative="Меч вонзается в грудь орка, кровь хлещет по камням.",
            snapshot=CoherenceSnapshot(),
            npcs_mentioned=[],
        )
        self.assertFalse(any(v.rule == "R0.explicit_content" for v in verdict.blocking))


class VKScrubTests(unittest.TestCase):
    def test_explicit_narration_is_scrubbed_from_vk_body(self):
        from app.realm_service import _format_vk_pipeline_answer

        result = SimpleNamespace(
            narrative="Начинается откровенный секс. Стены дрожат.",
            npc_dialogue="",
            npc_name="",
            mechanics_text="",
        )
        body = _format_vk_pipeline_answer(result)
        self.assertNotIn("секс", (body or "").casefold())
        self.assertIn("Стены дрожат", body or "")


class ClientInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = patch.dict(
            os.environ,
            {
                "OLLAMA_HOST": "http://localhost:11434",
                "OLLAMA_MODEL": "qwen3.5:4b",
                "OLLAMA_KEEP_ALIVE": "10m",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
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
    def test_policy_is_sent_on_every_call(self, http_client_cls) -> None:
        from ai.client import AIClient

        http_client_cls.return_value.post.return_value = FakeResponse('{"ok":true}')
        AIClient().chat_json("qwen3.5:4b", [{"role": "user", "content": "Осмотрись"}])
        payload = http_client_cls.return_value.post.call_args.kwargs["json"]
        messages = payload["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("CONTENT POLICY (ABSOLUTE", messages[0]["content"])


if __name__ == "__main__":
    unittest.main()
