"""Player-driven scene destruction (burn/smash) and its persistence."""

from __future__ import annotations

import unittest

from world.interactions import get_visible_state_flags
from world.location import Location
from world.world_mutation import (
    STATE_BURNED,
    STATE_RUINED,
    apply_destruction,
    detect_destruction,
    has_fire_source,
)


def _loc() -> Location:
    return Location(
        name="Двор", description="",
        items_available=["дом", "телега", "чучело", "дверь башни"],
        item_descriptions={},
    )


class DetectDestructionTests(unittest.TestCase):
    def test_burn_verbs_are_recognised(self):
        for phrase in (
            "поджечь дом", "подожгу дом", "сжечь дом", "сожгу дом",
            "подпалить дом", "зажечь дом", "спалить дом",
            "устроить пожар в доме", "поджечь чучело факелом",
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(detect_destruction(_loc(), phrase), ("дом", STATE_BURNED)
                                 if "дом" in phrase or "доме" in phrase
                                 else ("чучело", STATE_BURNED))

    def test_smash_verbs_are_recognised(self):
        self.assertEqual(
            detect_destruction(_loc(), "разломать телегу в щепки"),
            ("телега", STATE_RUINED),
        )
        self.assertEqual(
            detect_destruction(_loc(), "взорвать дверь башни"),
            ("дверь башни", STATE_RUINED),
        )

    def test_plain_actions_are_not_destruction(self):
        for phrase in ("осмотреть башню", "поговорить с башней", "иду во двор"):
            with self.subTest(phrase=phrase):
                self.assertIsNone(detect_destruction(_loc(), phrase))


class FireSourceTests(unittest.TestCase):
    class _Inv:
        def __init__(self, items):
            self.items = items

    class _Item:
        def __init__(self, name):
            self.name = name

    def test_fire_source_detection(self):
        self.assertTrue(has_fire_source(self._Inv([]), "поджечь дом факелом"))
        self.assertTrue(has_fire_source(
            self._Inv([self._Item("трут и огниво")]), "поджечь дом",
        ))
        self.assertFalse(has_fire_source(self._Inv([]), "поджечь дом"))


class ApplyDestructionTests(unittest.TestCase):
    def test_flag_persists_and_is_idempotent(self):
        loc = _loc()
        first = apply_destruction(loc, "телега", STATE_RUINED)
        self.assertFalse(first.already)
        self.assertTrue(get_visible_state_flags(loc)["structure:телега:разрушен"])

        second = apply_destruction(loc, "телега", STATE_RUINED)
        self.assertTrue(second.already)
        self.assertIn("уже уничтожено", second.summary)


if __name__ == "__main__":
    unittest.main()
