"""Regression tests for character-sheet armor class import and correction."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app import characters


def sample_pdf_data(fields=None, text=""):
    return {
        "fields": fields or {},
        "text": text,
        "sha256": "test-pdf-hash",
    }


class ArmorClassImportTests(unittest.TestCase):
    def test_magnus_sheet_widget_ids_keep_ac_separate_from_max_hp(self):
        parsed = characters.parse_character(
            sample_pdf_data({
                "text_1imkp": "Магнус",
                "text_3bfkv": "Гифф",
                "text_4deth": "7",
                "text_6agjh": "19",
                "text_9efgi": "81",
            })
        )
        self.assertEqual(parsed["armor_class"], "19")
        self.assertEqual(parsed["max_hp"], "81")
        # No current-HP value was filled in on this PDF, so import starts full.
        self.assertEqual(parsed["hp"], "81")

    def test_legacy_record_with_ac_copied_to_hp_is_repaired(self):
        character = {
            "data": {
                "hp": "19",
                "max_hp": "81",
                "armor_class": "19",
                "fields": {"text_6agjh": "19", "text_9efgi": "81"},
            }
        }
        state = characters.get_game_state(character)
        self.assertEqual(state["max_hp"], 81)
        self.assertEqual(state["current_hp"], 81)
        self.assertEqual(character["data"]["hp"], "81")

    def test_legacy_hp_repair_preserves_actual_damage(self):
        character = {
            "data": {
                "hp": "19",
                "max_hp": "81",
                "armor_class": "19",
                "fields": {"text_6agjh": "19", "text_9efgi": "81"},
                "game_state": {"current_hp": 12, "max_hp": 19},
            }
        }
        state = characters.get_game_state(character)
        self.assertEqual(state["max_hp"], 81)
        self.assertEqual(state["current_hp"], 12)

    def test_reads_armor_class_from_semantic_pdf_field(self):
        parsed = characters.parse_character(
            sample_pdf_data({"armor_class": "16"})
        )
        self.assertEqual(parsed["armor_class"], "16")

    def test_reads_armor_class_from_russian_pdf_text_label(self):
        parsed = characters.parse_character(
            sample_pdf_data({}, "Имя персонажа\nГерой\nКласс защиты\n15\nХиты")
        )
        self.assertEqual(parsed["armor_class"], "15")

    def test_reads_short_ac_label(self):
        parsed = characters.parse_character(
            sample_pdf_data({}, "КЗ\n14")
        )
        self.assertEqual(parsed["armor_class"], "14")

    def test_legacy_hp_value_is_not_mistaken_for_armor_class(self):
        parsed = characters.parse_character(
            sample_pdf_data({"text_9efgi": "81"})
        )
        self.assertEqual(parsed["max_hp"], "81")
        self.assertEqual(parsed["armor_class"], "")

    def test_manual_armor_class_correction_updates_existing_character(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = os.path.join(temp_dir, "campaign.db")
            with patch.object(characters, "DB_PATH", database_path):
                characters.init_characters()
                parsed = characters.parse_character(
                    sample_pdf_data({"text_1imkp": "Герой"})
                )
                character_id, message = characters.save_character(123, parsed)
                self.assertIsNotNone(character_id)

                ok, result = characters.set_armor_class(123, character_id, 17)
                self.assertTrue(ok, result)

                row = characters.get_character(123, character_id)
                stored = json.loads(row[2])
                self.assertEqual(stored["armor_class"], "17")
                self.assertEqual(stored["fields"]["text_9efgi"], "17")

    def test_manual_armor_class_rejects_out_of_range_value(self):
        ok, message = characters.set_armor_class(123, 1, 41)
        self.assertFalse(ok)
        self.assertIn("от 1 до 40", message)


if __name__ == "__main__":
    unittest.main()
