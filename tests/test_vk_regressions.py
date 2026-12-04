"""Regression tests for the VK adapter's D&D rules and action routing."""

import unittest

from app.realm_service import RealmVKService
from main import resolve_skill_check


class CombatRoutingTests(unittest.TestCase):
    def test_russian_greeting_is_not_routed_to_combat(self):
        self.assertTrue(RealmVKService.should_use_realm("Здравствуйте!"))

    def test_dragon_reference_is_not_routed_to_combat(self):
        self.assertTrue(RealmVKService.should_use_realm("Я вижу дракона у ворот."))

    def test_attack_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я атакую гоблина."))

    def test_spell_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я произношу заклинание лечения."))


class SkillCheckTests(unittest.TestCase):
    def test_natural_one_is_not_automatic_failure(self):
        self.assertEqual(resolve_skill_check(1, 9, 10), (10, True))

    def test_natural_twenty_is_not_automatic_success(self):
        self.assertEqual(resolve_skill_check(20, 0, 21), (20, False))

    def test_check_uses_total_against_dc(self):
        self.assertEqual(resolve_skill_check(12, 4, 15), (16, True))
        self.assertEqual(resolve_skill_check(8, 2, 15), (10, False))

    def test_invalid_die_or_dc_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_skill_check(0, 5, 10)
        with self.assertRaises(ValueError):
            resolve_skill_check(10, 5, 31)


if __name__ == "__main__":
    unittest.main()
