"""Tests for safe character archival from the VK bot and local admin panel."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import characters
from admin_server import archive_player_character, list_player_characters


class CharacterArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "campaign.db"
        self.path_patch = patch.object(characters, "DB_PATH", str(self.db_path))
        self.path_patch.start()
        characters.init_characters()
        characters.init_active_characters()

    def tearDown(self):
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def create_character(self, vk_user_id, name, pdf_hash):
        character_id, result = characters.save_character(
            vk_user_id,
            {
                "name": name,
                "pdf_hash": pdf_hash,
                "class": "Воин",
                "level": "3",
                "hp": "20",
                "max_hp": "25",
                "armor_class": "16",
                "strength": "16",
                "dexterity": "12",
                "constitution": "14",
                "intelligence": "10",
                "wisdom": "10",
                "charisma": "8",
                "game_state": {"current_hp": 20, "max_hp": 25},
            },
        )
        self.assertIsNotNone(character_id, result)
        return character_id

    def test_vk_delete_requires_confirmation_and_clears_active_selection(self):
        character_id = self.create_character(101, "Магнус", "magnus")
        characters.select_character(101, character_id)

        self.assertTrue(characters.request_delete(101, character_id))
        self.assertIsNotNone(characters.get_character(101, character_id))
        self.assertEqual(characters.confirm_delete(101), "Магнус")

        self.assertIsNone(characters.get_character(101, character_id))
        self.assertIsNone(characters.get_active_character(101))
        with sqlite3.connect(self.db_path) as db:
            active, archive_name, archive_data = db.execute(
                """SELECT c.active, a.name, a.data
                   FROM characters c
                   JOIN character_archive a ON a.character_id = c.id
                   WHERE c.id = ?""",
                (character_id,),
            ).fetchone()
        self.assertEqual(active, 0)
        self.assertEqual(archive_name, "Магнус")
        self.assertIn('"max_hp": "25"', archive_data)

    def test_vk_cancel_delete_keeps_character_active(self):
        character_id = self.create_character(101, "Магнус", "magnus")
        characters.select_character(101, character_id)
        self.assertTrue(characters.request_delete(101, character_id))

        characters.cancel_delete(101)

        self.assertIsNotNone(characters.get_character(101, character_id))
        self.assertEqual(characters.get_active_character(101)["id"], character_id)
        with sqlite3.connect(self.db_path) as db:
            count = db.execute("SELECT COUNT(*) FROM character_archive").fetchone()[0]
            pending = db.execute("SELECT COUNT(*) FROM pending_deletions").fetchone()[0]
        self.assertEqual(count, 0)
        self.assertEqual(pending, 0)

    def test_web_archive_requires_exact_name_confirmation(self):
        character_id = self.create_character(202, "Никиква", "nikikva")

        with self.assertRaisesRegex(ValueError, "Имя подтверждения не совпадает"):
            archive_player_character(character_id, "Магнус")

        self.assertIsNotNone(characters.get_character(202, character_id))
        self.assertEqual(len(list_player_characters()), 1)

    def test_web_archive_hides_character_but_keeps_full_record_in_archive(self):
        character_id = self.create_character(202, "Никиква", "nikikva")
        another_id = self.create_character(303, "Другой герой", "other")
        characters.select_character(202, character_id)

        archived = archive_player_character(character_id, "Никиква")

        self.assertEqual(archived["id"], character_id)
        self.assertEqual(archived["vk_user_id"], 202)
        self.assertEqual(archived["name"], "Никиква")
        self.assertIsNone(characters.get_character(202, character_id))
        self.assertIsNone(characters.get_active_character(202))
        active_ids = {row["id"] for row in list_player_characters()}
        self.assertEqual(active_ids, {another_id})

        with sqlite3.connect(self.db_path) as db:
            active, archived_owner, archived_name, archived_data, pdf_hash = db.execute(
                """SELECT c.active, a.vk_user_id, a.name, a.data, c.pdf_hash
                   FROM characters c
                   JOIN character_archive a ON a.character_id = c.id
                   WHERE c.id = ?""",
                (character_id,),
            ).fetchone()
        self.assertEqual(active, 0)
        self.assertEqual(archived_owner, 202)
        self.assertEqual(archived_name, "Никиква")
        self.assertEqual(json.loads(archived_data)["name"], "Никиква")
        self.assertEqual(pdf_hash, "nikikva")

    def test_archived_character_cannot_be_archived_again(self):
        character_id = self.create_character(404, "Архивный", "archive-me")
        first = characters.archive_character_by_id(character_id)
        second = characters.archive_character_by_id(character_id)
        self.assertEqual(first["name"], "Архивный")
        self.assertIsNone(second)


if __name__ == "__main__":
    unittest.main()
