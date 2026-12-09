"""`/мастер иллюстрация` — depict the current scene and what is happening."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import main


class IllustrationTriggerTests(unittest.TestCase):
    def test_bare_triggers(self):
        for msg in (
            "иллюстрация", "Иллюстрация", "illustration", "арт", "картинка",
            "нарисуй", "нарисовать", "сцена", "scene", "picture", "art",
        ):
            with self.subTest(msg=msg):
                self.assertEqual(main._illustration_extra(msg), "")

    def test_custom_subject(self):
        for msg, expected in (
            ("иллюстрация дракон над воротами", "дракон над воротами"),
            ("арт: битва у ворот", "битва у ворот"),
            ("нарисуй мне замок", "мне замок"),
            ("illustration a burning tower", "a burning tower"),
        ):
            with self.subTest(msg=msg):
                self.assertEqual(main._illustration_extra(msg), expected)

    def test_non_illustration_messages(self):
        for msg in ("осмотреться", "карта", "атака гоблина", "артефакт осмотреть", ""):
            with self.subTest(msg=msg):
                self.assertIsNone(main._illustration_extra(msg))


class IllustrationSubjectTests(unittest.TestCase):
    def _session(self, *, location, combat=None):
        return SimpleNamespace(current_location=location, combat_state=combat)

    def test_subject_includes_location_items(self):
        from world.location import Location

        loc = Location(
            name="Старый замок", description="обгоревший двор",
            items_available=["сторожевой колокол", "дверь башни"],
        )
        with patch("app.campaign_memory.get_history", return_value=[]):
            subject = main._build_illustration_subject(self._session(location=loc), 1)
        self.assertIn("Старый замок", subject)
        self.assertIn("сторожевой колокол", subject)

    def test_subject_includes_active_combat_events(self):
        from world.location import Location

        loc = Location(name="Двор", description="двор")
        combat = SimpleNamespace(
            is_active=True,
            recent_events=["Покусац нанёс Мэй 3 урона."],
        )
        with patch("app.campaign_memory.get_history", return_value=[]):
            subject = main._build_illustration_subject(
                self._session(location=loc, combat=combat), 1,
            )
        self.assertIn("Идёт бой", subject)
        self.assertIn("Мэй", subject)

    def test_subject_uses_last_narration_when_no_combat(self):
        from world.location import Location

        loc = Location(name="Двор", description="двор")
        history = [
            ("player", "иду во двор"),
            ("assistant", "Чучела рванули по улицам, сжимая головы."),
        ]
        with patch("app.campaign_memory.get_history", return_value=history):
            subject = main._build_illustration_subject(self._session(location=loc), 1)
        self.assertIn("Чучела рванули", subject)

    def test_extra_text_leads_the_subject(self):
        from world.location import Location

        loc = Location(name="Двор", description="двор")
        with patch("app.campaign_memory.get_history", return_value=[]):
            subject = main._build_illustration_subject(
                self._session(location=loc), 1, "дракон над воротами",
            )
        self.assertTrue(subject.startswith("дракон над воротами"))


if __name__ == "__main__":
    unittest.main()
