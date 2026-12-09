"""Loop/movement fixes from the 2026-12-09 playtest (P0 for the «Пойди к Эдде»
loop):

* movement toward an absent NPC returns concrete guidance instead of looping;
* walk-to-talk naming an absent NPC is not redirected to the present one;
* a repeated answer gets a location/exits nudge;
* the repetition guard now checks all recently kept narrations;
* the story-bible journal is Russian, not French/English.
"""

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import realm_service
from memory import narration_guard


def _npc(name, location, aliases=()):
    return SimpleNamespace(
        name=name, aliases=list(aliases), is_alive=True, location_name=location,
    )


class AbsentNpcMovementHintTests(unittest.TestCase):
    def _session(self, present=("Лудвиг",), current="Старый замок", exits=("Воронец",)):
        return SimpleNamespace(
            npcs={n: SimpleNamespace(name=n) for n in present},
            current_location=SimpleNamespace(
                name=current, connections=list(exits), npcs_present=list(present),
            ),
            campaign=SimpleNamespace(id="c1"),
        )

    def _call(self, session, message, npcs):
        with patch.object(realm_service, "NPCRepository") as repo_cls:
            repo_cls.return_value.list_by_campaign.return_value = list(npcs)
            return realm_service._movement_to_absent_npc_hint(
                session, lambda: contextlib.nullcontext(None), message,
            )

    def test_heading_to_absent_npc_gives_guidance(self):
        hint = self._call(
            self._session(), "я иду к Эдде", [_npc("Эдда", "Воронец")],
        )
        self.assertIsNotNone(hint)
        self.assertIn("Эдда", hint)
        self.assertIn("Воронец", hint)
        self.assertIn("Воронец", hint)  # exit listed

    def test_present_npc_is_not_hijacked(self):
        hint = self._call(
            self._session(present=("Эдда",)), "иду к Эдде", [_npc("Эдда", "Воронец")],
        )
        self.assertIsNone(hint)

    def test_non_movement_is_ignored(self):
        hint = self._call(self._session(), "осматриваюсь", [_npc("Эдда", "Воронец")])
        self.assertIsNone(hint)

    def test_same_location_npc_is_ignored(self):
        hint = self._call(
            self._session(), "иду к Эдде",
            [_npc("Эдда", "Старый замок")],
        )
        self.assertIsNone(hint)


class WalkToTalkAbsentTests(unittest.TestCase):
    def test_absent_walk_to_talk_is_not_redirected(self):
        session = SimpleNamespace(
            npcs={"Лудвиг": SimpleNamespace(
                name="Лудвиг", aliases=[], is_alive=True, location_name="Старый замок",
                dialogue_history=[object()],
            )},
            current_location=SimpleNamespace(name="Старый замок", npcs_present=["Лудвиг"]),
        )
        routed = realm_service._address_follow_up_to_recent_npc(
            session, "иду поговорить с Эддой",
        )
        self.assertNotIn("Спрашиваю", routed)
        self.assertEqual(routed, "иду поговорить с Эддой")


class RepetitionLoopBreakTests(unittest.TestCase):
    def test_repeat_gets_location_and_exits(self):
        session = SimpleNamespace(
            current_location=SimpleNamespace(
                name="Старый замок", connections=["Воронец"],
            ),
        )
        answer = "Лудвиг кивает, его пальцы дрожат. — Пойди к Эдде, — шепчет он. Ты сделал всё."
        first = realm_service._break_repetition_loop(990001, answer, session)
        self.assertEqual(first, answer)  # first time unchanged
        second = realm_service._break_repetition_loop(990001, answer, session)
        self.assertNotEqual(second, answer)
        self.assertIn("Старый замок", second)
        self.assertIn("Воронец", second)


class WidenRepetitionGuardTests(unittest.TestCase):
    def test_repetition_against_older_narration_is_caught(self):
        cid = "c-repetition-widen"
        narration_guard.reset(cid)
        old = " ".join(f"слово{i}" for i in range(12))
        narration_guard.record_narration(cid, old)
        narration_guard.record_narration(cid, "второй текст раз два три четыре пять шесть семь восемь")
        narration_guard.record_narration(cid, "третий текст раз два три четыре пять шесть семь восемь")
        # Same as the OLDEST kept narration, older than the last two.
        self.assertIsNotNone(narration_guard.find_repetition(cid, old))
        narration_guard.reset(cid)


class StoryBibleLocalizationTests(unittest.TestCase):
    def test_journal_is_russian(self):
        from bot.story_bible_logger import StoryBibleLogger

        with tempfile.TemporaryDirectory() as tmp:
            bible = StoryBibleLogger("camp", log_dir=Path(tmp))
            bible.write_header(
                campaign=SimpleNamespace(
                    name="Пепел и Корона", id="camp",
                    created_at=__import__("datetime").datetime(2026, 12, 9, 17, 0),
                ),
                story_arc=None,
                location=SimpleNamespace(
                    name="Старый замок", description="", arrival_hook="",
                    connections=["Воронец"], npcs_present=["Лудвиг"],
                    items_available=[],
                ),
                characters={},
            )
            bible.log_event("Мир движется.", turn_number=7)
            text = (Path(tmp) / "camp.md").read_text(encoding="utf-8")
        self.assertIn("Событие", text)
        self.assertIn("Ход 7", text)
        self.assertIn("# Кампания: Пепел и Корона", text)
        self.assertIn("Стартовая локация", text)
        for bad in ("Événement", "Tour 7", "Campagne", "Lieu de départ"):
            self.assertNotIn(bad, text)


if __name__ == "__main__":
    unittest.main()
