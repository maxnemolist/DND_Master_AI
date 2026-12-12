"""Социальные проверки против отношения NPC и их механические последствия."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from app import characters, social
from engine.skill_check import DC_TIERS


class AttitudeDifficultyTests(unittest.TestCase):
    def test_hostile_npc_is_harder_than_friendly(self):
        hostile = social.attitude_dc(12, "hostile")
        friendly = social.attitude_dc(12, "friendly")
        self.assertGreater(hostile, 12)
        self.assertLess(friendly, 12)

    def test_result_stays_on_the_canonical_scale(self):
        for disposition in ("hostile", "unfriendly", "neutral", "friendly", "allied"):
            for base in DC_TIERS:
                self.assertIn(social.attitude_dc(base, disposition), DC_TIERS)

    def test_neutral_attitude_keeps_the_inferred_difficulty(self):
        self.assertEqual(social.attitude_dc(15, "neutral"), 15)

    def test_unknown_disposition_is_treated_as_neutral(self):
        self.assertEqual(social.attitude_dc(12, "смешанное"), 12)
        self.assertEqual(social.attitude_dc(12, None), 12)

    def test_only_social_skills_are_affected(self):
        self.assertTrue(social.is_social_skill("убеждение"))
        self.assertTrue(social.is_social_skill("запугивание"))
        self.assertFalse(social.is_social_skill("скрытность"))
        self.assertFalse(social.is_social_skill(None))


class RelationshipDeltaTests(unittest.TestCase):
    def test_persuasion_warms_on_success_and_cools_on_failure(self):
        self.assertGreater(social.relationship_delta("убеждение", True), 0)
        self.assertLess(social.relationship_delta("убеждение", False), 0)

    def test_caught_lie_costs_more_than_a_successful_one_gains(self):
        self.assertLess(
            abs(social.relationship_delta("обман", True)),
            abs(social.relationship_delta("обман", False)),
        )

    def test_intimidation_damages_the_relationship_even_when_it_works(self):
        # Классический размен за столом: своего добился, но запомнят.
        self.assertLess(social.relationship_delta("запугивание", True), 0)
        self.assertLess(
            social.relationship_delta("запугивание", False),
            social.relationship_delta("запугивание", True),
        )

    def test_non_social_skill_has_no_delta(self):
        self.assertEqual(social.relationship_delta("скрытность", True), 0)


def _npc(name: str, disposition: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, disposition=SimpleNamespace(value=disposition))


class SocialTargetTests(unittest.TestCase):
    def test_named_present_npc_is_found_by_word_root(self):
        with patch.object(social, "scene_npcs", return_value=[_npc("Эдда", "neutral")]):
            self.assertEqual(
                social.social_target(2000000001, "Уговариваю Эдду снизить цену"),
                "Эдда",
            )

    def test_absent_npc_is_not_a_target(self):
        with patch.object(social, "scene_npcs", return_value=[_npc("Эдда", "neutral")]):
            self.assertIsNone(
                social.social_target(2000000001, "Уговариваю Лудвига открыть ворота")
            )

    def test_two_named_npcs_are_ambiguous(self):
        npcs = [_npc("Эдда", "neutral"), _npc("Лудвиг", "neutral")]
        with patch.object(social, "scene_npcs", return_value=npcs):
            self.assertIsNone(
                social.social_target(2000000001, "Уговариваю Эдду и Лудвига")
            )

    def test_empty_message_has_no_target(self):
        with patch.object(social, "scene_npcs", return_value=[_npc("Эдда", "neutral")]):
            self.assertIsNone(social.social_target(2000000001, "   "))


class DetectSocialCheckTests(unittest.TestCase):
    """`detect_required_check` сдвигает КС по отношению собеседника."""

    def test_hostile_npc_raises_the_persuasion_dc(self):
        with (
            patch("main.characters.get_active_character", return_value={"id": 7}),
            patch.object(social, "scene_npcs", return_value=[_npc("Эдда", "hostile")]),
            patch.object(social, "npc_disposition", return_value="hostile"),
        ):
            result = main.detect_required_check(
                100, 200, "Уговариваю Эдду отдать амулет"
            )
        skill_key, dc, _character_id, reason = result[:4]
        self.assertEqual(skill_key, "убеждение")
        self.assertEqual(main.pending_check_npc(result), "Эдда")
        self.assertGreater(dc, 12)
        self.assertIn("Эдда", reason)
        self.assertIn("враждебно", reason)

    def test_friendly_npc_lowers_the_persuasion_dc(self):
        with (
            patch("main.characters.get_active_character", return_value={"id": 7}),
            patch.object(social, "scene_npcs", return_value=[_npc("Эдда", "friendly")]),
            patch.object(social, "npc_disposition", return_value="friendly"),
        ):
            result = main.detect_required_check(
                100, 200, "Уговариваю Эдду отдать амулет"
            )
        self.assertLess(result[1], 12)

    def test_physical_check_is_untouched_and_carries_no_npc(self):
        with patch("main.characters.get_active_character", return_value={"id": 7}):
            result = main.detect_required_check(100, 200, "Я крадусь мимо стражника.")
        self.assertEqual(result[:4], ("скрытность", 18, 7, "Попытка остаться незамеченным"))
        self.assertEqual(main.pending_check_npc(result), "")

    def test_attitude_lookup_failure_keeps_the_check(self):
        with (
            patch("main.characters.get_active_character", return_value={"id": 7}),
            patch.object(social, "social_target", side_effect=RuntimeError("нет сцены")),
        ):
            result = main.detect_required_check(
                100, 200, "Уговариваю Эдду отдать амулет"
            )
        self.assertEqual(result[0], "убеждение")
        self.assertEqual(main.pending_check_npc(result), "")


class SocialOutcomeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "campaign.db")
        patcher = patch.object(characters, "DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        characters.init_characters()
        characters.init_active_characters()

    def _character(self) -> dict:
        import json
        import sqlite3

        with sqlite3.connect(self.db) as db:
            cursor = db.execute(
                "INSERT INTO characters (vk_user_id, name, data, pdf_hash) "
                "VALUES (?, ?, ?, ?)",
                (100, "Магнус", json.dumps({"name": "Магнус"}), "hash-social"),
            )
            character_id = int(cursor.lastrowid)
        return {"id": character_id, "name": "Магнус"}

    def test_successful_persuasion_warms_the_relationship(self):
        active = self._character()
        with patch.object(characters, "get_active_character", return_value=active):
            note = social.apply_social_outcome(
                peer_id=0, user_id=100, npc_name="Эдда",
                skill_key="убеждение", success=True,
            )
        self.assertIn("Эдда", note)
        self.assertIn("+8", note)
        from app.relationships import get_relationship

        stored = get_relationship(100, active["id"], "Эдда", peer_id=0)
        self.assertEqual(stored["score"], 8)

    def test_caught_lie_cools_the_relationship(self):
        active = self._character()
        with patch.object(characters, "get_active_character", return_value=active):
            social.apply_social_outcome(
                peer_id=0, user_id=100, npc_name="Эдда",
                skill_key="обман", success=False,
            )
        from app.relationships import get_relationship

        self.assertEqual(
            get_relationship(100, active["id"], "Эдда", peer_id=0)["score"], -10
        )

    def test_no_selected_character_changes_nothing(self):
        with patch.object(characters, "get_active_character", return_value=None):
            self.assertEqual(
                social.apply_social_outcome(
                    peer_id=0, user_id=100, npc_name="Эдда",
                    skill_key="убеждение", success=True,
                ),
                "",
            )

    def test_non_social_skill_changes_nothing(self):
        active = self._character()
        with patch.object(characters, "get_active_character", return_value=active):
            self.assertEqual(
                social.apply_social_outcome(
                    peer_id=0, user_id=100, npc_name="Эдда",
                    skill_key="скрытность", success=True,
                ),
                "",
            )

    def test_roll_command_applies_the_outcome_to_the_pending_npc(self):
        pending = ("убеждение", 15, 7, "Попытка убедить", "Эдда")
        sent: list[str] = []
        with (
            patch("main.get_pending_check", return_value=pending),
            patch("main.characters.get_active_character", return_value={"id": 7, "name": "Магнус"}),
            patch("main._check_label_and_bonus", return_value=("Убеждение", 4)),
            patch("main.clear_pending_check"),
            patch("main.save_history"),
            patch("main.ask_master", return_value=""),
            patch("main.send_message", side_effect=lambda _peer, text, **_kw: sent.append(text)),
            patch(
                "app.social.apply_social_outcome",
                return_value="🤝 Эдда: отношение +8 → +8 (дружелюбно).",
            ) as apply_outcome,
        ):
            main.handle_roll_command(100, 200, "/бросок 14")
        apply_outcome.assert_called_once()
        self.assertEqual(apply_outcome.call_args.kwargs["npc_name"], "Эдда")
        self.assertTrue(apply_outcome.call_args.kwargs["success"])
        self.assertIn("Эдда", sent[0])

    def test_roll_command_without_npc_skips_the_outcome(self):
        pending = ("скрытность", 15, 7, "Попытка остаться незамеченным", "")
        with (
            patch("main.get_pending_check", return_value=pending),
            patch("main.characters.get_active_character", return_value={"id": 7, "name": "Магнус"}),
            patch("main._check_label_and_bonus", return_value=("Скрытность", 4)),
            patch("main.clear_pending_check"),
            patch("main.save_history"),
            patch("main.ask_master", return_value=""),
            patch("main.send_message"),
            patch("app.social.apply_social_outcome") as apply_outcome,
        ):
            main.handle_roll_command(100, 200, "/бросок 14")
        apply_outcome.assert_not_called()


if __name__ == "__main__":
    unittest.main()
