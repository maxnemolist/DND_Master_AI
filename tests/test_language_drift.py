"""Language-drift guards: the RU bot must not answer in English.

Playtest 2026-12-09: assistant messages mixed Russian and English
(«Мефисто стоит рядом…, поёт alongside the choir vibration resonating…»,
«Покусац leans against a pillar, watching the tower entrance»). Guards:

* a stronger, absolute ``language_instruction``;
* a recency language reminder in the narrator and NPC-agent user message;
* ``_drop_foreign_sentences`` stripping English-dominant / English-phrase
  sentences from the VK output.
"""

from __future__ import annotations

import unittest

from ai.language import language_instruction
from ai.narrator import Narrator
from app.realm_service import _looks_foreign, _drop_foreign_sentences
from bot.pipeline.resolve import resolve_mechanics


class LanguageInstructionTests(unittest.TestCase):
    def test_russian_instruction_is_absolute_and_anti_mixing(self):
        text = language_instruction("ru")
        self.assertIn("Russian", text)
        self.assertIn("ABSOLUTE", text)
        self.assertIn("never switch languages mid-sentence", text)

    def test_unknown_code_falls_back_to_russian(self):
        self.assertIn("Russian", language_instruction("zz"))


class DropForeignSentencesTests(unittest.TestCase):
    def test_english_dominant_sentence_is_dropped(self):
        self.assertEqual(
            _drop_foreign_sentences(
                "Покусац leans against a pillar, watching the tower entrance."
            ).strip(),
            "",
        )

    def test_mixed_sentence_with_english_run_is_dropped(self):
        leaked = (
            "Мефисто стоит рядом с Лудвигом, поёт alongside the choir "
            "vibration resonating through the stone."
        )
        self.assertEqual(_drop_foreign_sentences(leaked).strip(), "")

    def test_russian_sentences_are_preserved(self):
        text = "Дверь скрипит в темноте. Мефисто затаивается в тенях."
        self.assertEqual(_drop_foreign_sentences(text), text)

    def test_latin_game_term_is_kept(self):
        text = "Проверка Ловкости (DC 12) провалена."
        self.assertEqual(_drop_foreign_sentences(text), text)

    def test_partial_line_keeps_russian_sentences(self):
        text = (
            "Мастер собирается с мыслями. "
            "Игрок 5 observes the area."
        )
        self.assertTrue(_looks_foreign("Игрок 5 observes the area."))
        self.assertEqual(
            _drop_foreign_sentences(text).strip(),
            "Мастер собирается с мыслями.",
        )


class _FakeClient:
    def __init__(self):
        self.messages = None

    def chat_json(self, model, messages, **kwargs):
        self.messages = messages
        return {"narrative": "Дверь скрипит в темноте.", "tone": "neutral"}


class NarratorRecencyTests(unittest.TestCase):
    def test_narrator_user_message_carries_language_reminder(self):
        client = _FakeClient()
        narrator = Narrator(client)
        narrator._call_llm(
            action_result_text="Мефисто осматривается.",
            context_prompt="## Location\nДвор",
            language="ru",
            player_intent="",
            outcome_facts="",
            has_npc_dialogue=False,
            simplified=False,
        )
        user_content = client.messages[1]["content"]
        system_content = client.messages[0]["content"]
        self.assertIn("ЯЗЫК ОТВЕТА", user_content)
        self.assertIn("Russian", user_content)
        self.assertIn("Russian", system_content)


class RussianResolverSummaryTests(unittest.TestCase):
    def test_look_summary_is_russian(self):
        from engine.contracts import ActionType, InterpretedAction
        from types import SimpleNamespace

        action = InterpretedAction(
            action_type=ActionType.LOOK, actor_name="Мефисто",
            raw_input="осмотреться",
        )
        outcome = resolve_mechanics_sync(action)
        self.assertIn("осматривается", outcome.summary)
        self.assertNotIn("observes", outcome.summary)


async def _run(coro):
    import asyncio
    return asyncio.get_event_loop().run_until_complete(coro)


def resolve_mechanics_sync(action):
    from bot.pipeline.resolve import ResolveSideChannel
    import asyncio

    return asyncio.new_event_loop().run_until_complete(
        resolve_mechanics(
            action=action, actor_name="Мефисто", location=None, npcs={},
            combat_state=None, inventory=None, session=None,
            campaign_id="c1", db_factory=None, side=ResolveSideChannel(),
        )
    )


if __name__ == "__main__":
    unittest.main()
