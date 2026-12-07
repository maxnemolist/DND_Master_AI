"""Mock-LLM tests for AI roles (Stage 3): deterministic fakes pin the
prompt/behavior contract of interpreter, narrator, NPC agent and story
director without any provider call, plus the empty-response retry in
AIClient._post_chat.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from ai.client import AIClient, LLMParseError
from ai.interpreter import Interpreter
from ai.narrator import Narrator
from ai.npc_agent import NPCAgent
from ai.scene_context import SceneContext
from ai.story_director import StoryDirector
from engine.character import AbilityScores, Race
from world.npc import NPC


class FakeClient:
    """Queued-response stand-in for AIClient (chat_json/chat_text)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat_json(self, model, messages, **kwargs):
        self.calls.append((model, messages, kwargs))
        if not self.responses:
            raise AssertionError("FakeClient ran out of queued responses")
        return self.responses.pop(0)

    def chat_text(self, *args, **kwargs):
        return self.chat_json(*args, **kwargs)


class FakeSemanticMemory:
    def __init__(self):
        self.documents = []

    def add_documents(self, docs):
        self.documents.extend(docs)


def _npc():
    return NPC(
        name="Староста",
        race=Race.HUMAN,
        ability_scores=AbilityScores(STR=10, DEX=10, CON=10, INT=12, WIS=12, CHA=14),
        hp=10,
        max_hp=10,
        ac=10,
        personality="Добрый и осторожный",
        secrets=["староста знает про кражу зерна"],
    )


class InterpreterMockTests(unittest.TestCase):
    def test_interpret_parses_structured_action(self):
        fake = FakeClient([
            {
                "action_type": "attack",
                "actor_name": "Герой",
                "target_name": "Гоблин",
                "confidence": 0.9,
            }
        ])
        scene = SceneContext(
            location_name="Таверна", location_description="Шумный зал."
        )
        action = Interpreter(fake).interpret("Атакую гоблина", "Герой", scene)
        self.assertEqual(action.target_name, "Гоблин")
        system = fake.calls[0][1][0]["content"].casefold()
        self.assertIn("interpreter", system)

    def test_interpret_raises_on_non_dict_payload(self):
        fake = FakeClient(["совсем не объект"])
        scene = SceneContext(
            location_name="Таверна", location_description="Шумный зал."
        )
        with self.assertRaises(LLMParseError):
            Interpreter(fake).interpret("Осмотреться", "Герой", scene)


class NarratorMockTests(unittest.TestCase):
    def test_invented_damage_rejected_then_clean_retry_used(self):
        fake = FakeClient([
            {
                "narrative": "Гоблин с воплем отлетает к стене и получает ровно 99 урона от этого сокрушительного удара!",
                "tone": "dramatic",
            },
            {
                "narrative": "Удар свистит совсем рядом с головой гоблина, и тот инстинктивно пригибается, едва уцелел!",
                "tone": "tense",
            },
        ])
        result = Narrator(fake).narrate(
            "Герой промахнулся мимо гоблина.", "Таверна."
        )
        self.assertEqual(
            result.narrative,
            "Удар свистит совсем рядом с головой гоблина, и тот инстинктивно пригибается, едва уцелел!",
        )
        self.assertEqual(len(fake.calls), 2)

    def test_both_bad_falls_back_to_russian_template(self):
        fake = FakeClient([
            {
                "narrative": "Гоблин с воплем отлетает к стене и получает ровно 99 урона от этого сокрушительного удара!",
                "tone": "dramatic",
            },
            {
                "narrative": "Гоблин падает на колени и получает ровно 50 урона от этого сокрушительного удара!",
                "tone": "dramatic",
            },
        ])
        result = Narrator(fake).narrate(
            "Герой промахнулся мимо гоблина.", "Таверна."
        )
        self.assertTrue(
            "Мастер собирается с мыслями" in result.narrative
            or "Мгновение тянется" in result.narrative,
            result.narrative,
        )


class NpcAgentMockTests(unittest.TestCase):
    def test_respond_returns_dialogue_and_keeps_sheet_in_system(self):
        fake = FakeClient([
            {
                "dialogue": "Сходи к колодцу и найди пропавшее ведро.",
                "disposition_change": 1,
                "revealed_info": ["Сходи к колодцу и найди пропавшее ведро."],
            }
        ])
        response = NPCAgent(fake).respond(
            _npc(), "Чем ты можешь помочь?", "Таверна"
        )
        self.assertIn("колодцу", response.dialogue)
        system = fake.calls[0][1][0]["content"]
        self.assertIn("Староста", system)
        self.assertIn("староста знает про кражу зерна", system)


class StoryDirectorMockTests(unittest.TestCase):
    def test_check_coherence_brainstorm_then_generate_and_store(self):
        fake = FakeClient([
            {"options": [{"concept": "hook A", "key_elements": ["x"], "selected": True}]},
            {
                "coherence_issues": [],
                "suggested_hooks": ["Hook one", "hook one"],
                "priority": "high",
                "current_objective": "Найти вора",
                "current_beat_atmosphere": "тревога",
            },
        ])
        semantic = FakeSemanticMemory()
        director = StoryDirector(fake, semantic)
        note = director.check_coherence("campaign-1", "Контекст кампании.")
        self.assertEqual(note.current_objective, "Найти вора")
        self.assertEqual(note.suggested_hooks, ["Hook one"])
        self.assertEqual(len(semantic.documents), 1)
        # Second call uses the dedicated director system prompt.
        import ai.story_director as director_module

        second_system = fake.calls[1][1][0]["content"]
        self.assertEqual(second_system, director_module._SYSTEM_PROMPT)


class RolePromptSeparationTests(unittest.TestCase):
    def test_each_role_has_its_own_json_prompt_file(self):
        prompts = Path(__file__).resolve().parent.parent / "ai" / "prompts"
        interpreter = (prompts / "system_interpreter.txt").read_text(encoding="utf-8")
        narrator = (prompts / "system_narrator.txt").read_text(encoding="utf-8")
        npc = (prompts / "system_npc_agent.txt").read_text(encoding="utf-8")
        director = (prompts / "system_story_director.txt").read_text(encoding="utf-8")
        self.assertIn("interpreter", interpreter.casefold())
        self.assertIn("JSON", narrator)
        self.assertIn("JSON only", npc)
        self.assertIn("JSON only", director)
        # Role prompts are distinct documents, not one shared prompt.
        self.assertEqual(
            len({interpreter, narrator, npc, director}), 4
        )


class EmptyResponseRetryTests(unittest.TestCase):
    def _stub_client(self, results):
        client = object.__new__(AIClient)
        calls = []

        def once(payload, messages, model, timeout, think):
            calls.append(payload)
            return results.pop(0)

        client._post_chat_once = once
        return client, calls

    def test_empty_length_response_retries_with_bumped_budget(self):
        client, calls = self._stub_client([
            ("", {"choices": [{"finish_reason": "length"}]}),
            ("готово", {"choices": [{"finish_reason": "stop"}]}),
        ])
        content, _ = client._post_chat(
            {"options": {"num_predict": 1024}}, [], "model", None, True
        )
        self.assertEqual(content, "готово")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["options"]["num_predict"], 4096)

    def test_nonempty_response_does_not_retry(self):
        client, calls = self._stub_client([("ok", {})])
        content, _ = client._post_chat({"options": {}}, [], "model", None, True)
        self.assertEqual(content, "ok")
        self.assertEqual(len(calls), 1)

    def test_retry_happens_at_most_once(self):
        client, calls = self._stub_client([("", {}), ("", {})])
        content, _ = client._post_chat(
            {"options": {"num_predict": 8192}}, [], "model", None, True
        )
        self.assertEqual(content, "")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["options"]["num_predict"], 16384)


if __name__ == "__main__":
    unittest.main()
