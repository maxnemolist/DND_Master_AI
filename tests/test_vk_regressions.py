"""Regression tests for the VK adapter's D&D rules and action routing."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.realm_service import RealmVKService, _run_pipeline_locked
from main import (
    detect_pending_check_from_answer,
    detect_required_check,
    handle_character_command,
    is_payment_intent,
    parse_bounded_int,
    resolve_skill_check,
)


class PipelineLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_vk_pipeline_holds_session_lock_and_releases_it(self):
        session = SimpleNamespace(action_lock=asyncio.Lock())

        class FakePipeline:
            async def process(self, player_message):
                self.assertion = (
                    session.action_lock.locked(),
                    player_message,
                )
                return "done"

        pipeline = FakePipeline()
        result = await _run_pipeline_locked(pipeline, session, "проверить дверь")

        self.assertEqual(result, "done")
        self.assertEqual(pipeline.assertion, (True, "проверить дверь"))
        self.assertFalse(session.action_lock.locked())


class CombatRoutingTests(unittest.TestCase):
    def test_russian_greeting_is_not_routed_to_combat(self):
        self.assertTrue(RealmVKService.should_use_realm("Здравствуйте!"))

    def test_dragon_reference_is_not_routed_to_combat(self):
        self.assertTrue(RealmVKService.should_use_realm("Я вижу дракона у ворот."))

    def test_attack_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я атакую гоблина."))

    def test_loosed_arrow_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я выпускаю стрелу в орка."))

    def test_melee_brawl_phrases_are_routed_to_legacy_combat_handler(self):
        for phrase in (
            "Я начинаю бой.",
            "Я вступаю в драку.",
            "Вступаю в схватку с бандитами.",
        ):
            with self.subTest(phrase=phrase):
                self.assertFalse(RealmVKService.should_use_realm(phrase))

    def test_spell_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я произношу заклинание лечения."))


class CommandParsingTests(unittest.TestCase):
    def test_bounded_integer_accepts_signed_small_values(self):
        self.assertEqual(parse_bounded_int("+7", -100, 100), 7)
        self.assertEqual(parse_bounded_int("-7", -100, 100), -7)

    def test_bounded_integer_rejects_huge_values(self):
        self.assertIsNone(parse_bounded_int("9" * 100, 0, 1000))
        self.assertIsNone(parse_bounded_int("1001", 0, 1000))

    def test_player_cannot_change_gold_with_plus_seven(self):
        with (
            patch("main.send_message") as send,
            patch("app.economy.adjust_balance") as adjust,
        ):
            handle_character_command(100, 200, "/персонаж золото +7")
        adjust.assert_not_called()
        self.assertIn("бот-мастер", send.call_args.args[1])

    def test_player_cannot_change_gold_with_minus_seven(self):
        with (
            patch("main.send_message") as send,
            patch("app.economy.adjust_balance") as adjust,
        ):
            handle_character_command(100, 200, "/персонаж золото -7")
        adjust.assert_not_called()
        self.assertIn("бот-мастер", send.call_args.args[1])


class PaymentIntentTests(unittest.TestCase):
    def test_passing_a_note_is_not_a_payment(self):
        self.assertFalse(is_payment_intent("Я передаю записку трактирщику."))

    def test_explicit_purchase_is_intercepted(self):
        self.assertTrue(is_payment_intent("Я хочу купить зелье лечения."))

    def test_currency_transfer_is_intercepted(self):
        self.assertTrue(is_payment_intent("Я передаю торговцу 5 золотых монет."))

    def test_handing_over_a_gold_key_is_not_a_payment(self):
        self.assertFalse(is_payment_intent("Я передаю торговцу золотой ключ."))

    def test_negated_purchase_is_not_intercepted(self):
        self.assertFalse(is_payment_intent("Я не покупаю зелье, только смотрю."))


class SkillCheckTests(unittest.TestCase):
    def test_natural_one_is_not_automatic_failure(self):
        self.assertEqual(resolve_skill_check(1, 9, 10), (10, True))

    def test_natural_twenty_is_not_automatic_success(self):
        self.assertEqual(resolve_skill_check(20, 0, 21), (20, False))

    def test_check_uses_total_against_dc(self):
        self.assertEqual(resolve_skill_check(12, 4, 15), (16, True))
        self.assertEqual(resolve_skill_check(8, 2, 15), (10, False))

    def test_negated_search_does_not_request_a_check(self):
        with patch("main.characters.get_active_character", return_value={"id": 7}):
            self.assertIsNone(
                detect_required_check(100, 200, "Я не осматриваю комнату.")
            )

    def test_search_request_selects_perception(self):
        with patch("main.characters.get_active_character", return_value={"id": 7}):
            result = detect_required_check(100, 200, "Я внимательно осматриваю комнату.")
        self.assertEqual(result[0], "восприятие")

    def test_skill_check_is_detected_even_without_selected_character(self):
        with patch("main.characters.get_active_character", return_value=None):
            result = detect_required_check(100, 200, "Я крадусь мимо стражника.")
        self.assertEqual(result, ("скрытность", 15, None, "Попытка остаться незамеченным"))

    def test_dm_skill_roll_request_is_saved_as_pending_check(self):
        active = {"id": 42}
        result = detect_pending_check_from_answer(
            "Проверка Восприятия, КС 15. Брось физический d20.",
            active,
        )
        self.assertEqual(
            result,
            (
                "восприятие",
                15,
                42,
                "Проверка, назначенная мастером",
            ),
        )

    def test_dm_narrative_without_roll_request_is_not_a_check(self):
        self.assertIsNone(
            detect_pending_check_from_answer(
                "Ты замечаешь следы на земле.",
                {"id": 42},
            )
        )

    def test_dm_roll_request_without_dc_is_not_saved(self):
        self.assertIsNone(
            detect_pending_check_from_answer(
                "Брось Восприятие d20.",
                {"id": 42},
            )
        )

    def test_dm_can_express_dc_as_difficulty(self):
        result = detect_pending_check_from_answer(
            "Проверка Скрытности. Сложность проверки — 13. Брось d20.",
            {"id": 42},
        )
        self.assertEqual(result[:3], ("скрытность", 13, 42))

    def test_dm_skill_names_are_matched_in_russian_cases(self):
        cases = [
            ("Проверка Акробатики, КС 12. Брось d20.", "акробатика", 12),
            ("Нужна проверка Выживания, сложность 14. Брось d20.", "выживание", 14),
            ("Проверка Проницательности — СЛ 11. Кинь d20.", "проницательность", 11),
        ]
        for answer, expected_skill, expected_dc in cases:
            with self.subTest(answer=answer):
                result = detect_pending_check_from_answer(answer, {"id": 42})
                self.assertIsNotNone(result)
                self.assertEqual(result[:3], (expected_skill, expected_dc, 42))

    def test_invalid_die_or_dc_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_skill_check(0, 5, 10)
        with self.assertRaises(ValueError):
            resolve_skill_check(10, 5, 31)


if __name__ == "__main__":
    unittest.main()
