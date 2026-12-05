"""Regression tests for deterministic VK skill-check detection."""

import unittest

from app.checks import infer_skill_check


class RussianSkillCheckTests(unittest.TestCase):
    def test_detects_stealth(self) -> None:
        check = infer_skill_check("Я крадусь мимо стражника")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "скрытность")

    def test_detects_persuasion(self) -> None:
        check = infer_skill_check("Я пытаюсь убедить стражника открыть ворота")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "убеждение")

    def test_detects_explicit_intimidation_attempt(self) -> None:
        for message in (
            "Я пытаюсь запугать стражника",
            "Я стараюсь запугать бандита",
        ):
            with self.subTest(message=message):
                check = infer_skill_check(message)
                self.assertIsNotNone(check)
                self.assertEqual(check.skill_key, "запугивание")

    def test_negated_intimidation_does_not_request_a_roll(self) -> None:
        self.assertIsNone(infer_skill_check("Я не пытаюсь запугать стражника"))

    def test_detects_deception(self) -> None:
        check = infer_skill_check("Я обманываю стражника, говоря что я посыльный")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "обман")

    def test_detects_investigation_for_traps(self) -> None:
        check = infer_skill_check("Я проверяю комнату на наличие ловушек")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "расследование")

    def test_detects_perception(self) -> None:
        check = infer_skill_check("Я внимательно осматриваю комнату")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "восприятие")

    def test_detects_perception_when_player_says_look_what_is_there(self) -> None:
        check = infer_skill_check("Я смотрю, что там")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "восприятие")

    def test_explicit_roll_request_for_perception_is_a_skill_check(self) -> None:
        check = infer_skill_check("Я кидаю на восприятие")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "восприятие")

    def test_negated_explicit_roll_request_is_not_a_skill_check(self) -> None:
        self.assertIsNone(infer_skill_check("Я не кидаю на восприятие"))

    def test_detects_athletics(self) -> None:
        check = infer_skill_check("Я перепрыгиваю через пропасть")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "атлетика")

    def test_detects_acrobatics_before_broad_physical_checks(self) -> None:
        check = infer_skill_check("Я иду по узкому карнизу, удерживая равновесие")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "акробатика")

    def test_detects_medicine(self) -> None:
        check = infer_skill_check("Я перевязываю рану спутнику")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "медицина")

    def test_negated_action_does_not_request_a_roll(self) -> None:
        self.assertIsNone(infer_skill_check("Я не осматриваю комнату"))
        self.assertIsNone(infer_skill_check("Я не пытаюсь убедить стражника"))

    def test_routine_action_does_not_request_a_roll(self) -> None:
        self.assertIsNone(infer_skill_check("Я сажусь у костра и ем хлеб"))

    def test_uses_requested_dc(self) -> None:
        check = infer_skill_check("Я крадусь к двери", dc=17)
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 17)


if __name__ == "__main__":
    unittest.main()
