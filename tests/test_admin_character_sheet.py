"""Tests for the detailed browser character sheet API."""

import json
import sqlite3
import tempfile
from io import BytesIO
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import characters
from admin_server import (
    get_player_character_detail,
    list_player_characters,
    read_character_portrait,
    remove_character_portrait,
    save_character_portrait,
)


class CharacterSheetApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "campaign.db"
        self.path_patch = patch.object(characters, "DB_PATH", str(self.db_path))
        self.path_patch.start()
        from admin_server import PORTRAITS_DIR
        self.portraits_dir = Path(self.temp_dir.name) / "portraits"
        self.portrait_patch = patch("admin_server.PORTRAITS_DIR", self.portraits_dir)
        self.portrait_patch.start()
        characters.init_characters()

    def tearDown(self):
        self.portrait_patch.stop()
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def insert_character(self, payload):
        with sqlite3.connect(self.db_path) as db:
            cursor = db.execute(
                """INSERT INTO characters
                   (vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, 1)""",
                (123456, payload["name"], json.dumps(payload, ensure_ascii=False), "hash"),
            )
            return int(cursor.lastrowid)

    def test_detail_contains_normalized_sheet_data_without_guessing_missing_fields(self):
        character_id = self.insert_character({
            "name": "Магнус",
            "class": "Воин",
            "subclass": "Мастер боя",
            "race": "Гном",
            "background": "Инф. солдат",
            "level": "7",
            "experience": "23000",
            "hp": "34",
            "max_hp": "81",
            "armor_class": "19",
            "strength": "18",
            "dexterity": "12",
            "constitution": "16",
            "intelligence": "10",
            "wisdom": "10",
            "charisma": "8",
            "initiative": "+1",
            "speed": "30",
            "proficiency_bonus": "+3",
            "passive_perception": "13",
            "hit_dice": "7d10",
            "skills": {"атлетика": "+7", "восприятие": "+3"},
            "saving_throws": {"СИЛ": "+6", "ТЕЛ": "+6"},
            "attacks": [{"name": "Боевой молот", "attack_bonus": "+7", "damage": "1к8+4"}],
            "features": "Второе дыхание\nВсплеск действий",
            "racial_traits": "Тёмное зрение",
            "feats": "Боевой стиль",
            "equipment": "Боевой молот\nКольчуга",
            "languages": "Общий, Гномий",
            "game_state": {
                "current_hp": 34,
                "max_hp": 81,
                "extra_inventory": ["Медный ключ"],
                "gold": 12,
            },
        })

        detail = get_player_character_detail(character_id)

        self.assertIsNotNone(detail)
        self.assertEqual(detail["name"], "Магнус")
        self.assertEqual(detail["level"], 7)
        self.assertEqual(detail["experience"], 23000)
        self.assertEqual(detail["hp"], 34)
        self.assertEqual(detail["max_hp"], 81)
        self.assertEqual(detail["ac"], 19)
        self.assertEqual(detail["ability_scores"]["STR"]["score"], 18)
        self.assertEqual(detail["ability_scores"]["STR"]["modifier"], 4)
        skills = {item["name"]: item["bonus"] for item in detail["skills"]}
        self.assertEqual(skills["Атлетика"], 7)
        self.assertEqual(skills["Восприятие"], 3)
        self.assertEqual(detail["attacks"][0]["name"], "Боевой молот")
        self.assertIn("Второе дыхание", detail["features"])
        self.assertEqual(detail["extra_inventory"], ["Медный ключ"])
        self.assertEqual(detail["spells"], [])
        json.dumps(detail, ensure_ascii=False)

    def test_detail_reads_abilities_from_nested_dice20_sheet_and_original_export(self):
        character_id = self.insert_character({
            "name": "Магнус",
            "class": "Воин",
            "dice20_sheet": {
                "ability_scores": {
                    "strength": 18,
                    "dexterity": 12,
                    "constitution": 16,
                    "intelligence": 10,
                    "wisdom": 14,
                    "charisma": 8,
                }
            },
        })

        detail = get_player_character_detail(character_id)

        self.assertEqual(detail["ability_scores"]["STR"]["score"], 18)
        self.assertEqual(detail["ability_scores"]["DEX"]["score"], 12)
        self.assertEqual(detail["ability_scores"]["CON"]["score"], 16)
        self.assertEqual(detail["ability_scores"]["INT"]["score"], 10)
        self.assertEqual(detail["ability_scores"]["WIS"]["score"], 14)
        self.assertEqual(detail["ability_scores"]["CHA"]["score"], 8)

    def test_detail_reads_abilities_from_original_dice20_export(self):
        character_id = self.insert_character({
            "name": "Магнус",
            "dice20_export": {
                "version": 1,
                "character": {
                    "abilityScores": {
                        "strength": 18,
                        "dexterity": 12,
                        "constitution": 16,
                        "intelligence": 10,
                        "wisdom": 14,
                        "charisma": 8,
                    }
                },
            },
        })

        detail = get_player_character_detail(character_id)

        self.assertEqual(detail["ability_scores"]["STR"]["score"], 18)
        self.assertEqual(detail["ability_scores"]["CHA"]["score"], 8)

    def test_detail_returns_none_for_unknown_or_archived_character(self):
        self.assertIsNone(get_player_character_detail(9999))

        character_id = self.insert_character({"name": "Архивный", "game_state": {}})
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE characters SET active=0 WHERE id=?", (character_id,))
        self.assertIsNone(get_player_character_detail(character_id))

    def test_character_list_keeps_existing_compact_contract(self):
        self.insert_character({
            "name": "Тест",
            "class": "Плут",
            "race": "Полурослик",
            "level": "3",
            "hp": "15",
            "max_hp": "22",
            "armor_class": "14",
            "game_state": {"current_hp": 15, "max_hp": 22},
        })
        rows = list_player_characters()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Тест")
        self.assertEqual(rows[0]["hp"], 15)
        self.assertEqual(rows[0]["max_hp"], 22)


class CharacterPortraitTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "campaign.db"
        self.path_patch = patch.object(characters, "DB_PATH", str(self.db_path))
        self.path_patch.start()
        self.portraits_dir = Path(self.temp_dir.name) / "portraits"
        self.portrait_patch = patch("admin_server.PORTRAITS_DIR", self.portraits_dir)
        self.portrait_patch.start()
        characters.init_characters()

    def tearDown(self):
        self.portrait_patch.stop()
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def insert_character(self, payload):
        with sqlite3.connect(self.db_path) as db:
            cursor = db.execute(
                """INSERT INTO characters
                   (vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, 1)""",
                (123456, payload["name"], json.dumps(payload, ensure_ascii=False), "hash"),
            )
            return int(cursor.lastrowid)

    def make_png(self) -> bytes:
        image = Image.new("RGB", (1600, 900), (120, 80, 40))
        stream = BytesIO()
        image.save(stream, format="PNG")
        return stream.getvalue()

    def test_portrait_upload_is_normalized_and_can_be_removed(self):
        character_id = self.insert_character({"name": "Лириэль", "class": "Следопыт"})

        result = save_character_portrait(character_id, self.make_png())

        self.assertEqual(result["portrait_url"], f"/portraits/{character_id}")
        detail = get_player_character_detail(character_id)
        self.assertTrue(detail["portrait_url"].startswith(f"/portraits/{character_id}?v="))
        stored = read_character_portrait(character_id)
        self.assertIsNotNone(stored)
        with Image.open(BytesIO(stored)) as image:
            self.assertEqual(image.format, "WEBP")
            self.assertLessEqual(max(image.size), 1024)

        remove_character_portrait(character_id)
        self.assertIsNone(read_character_portrait(character_id))
        self.assertEqual(get_player_character_detail(character_id)["portrait_url"], "")

    def test_portrait_upload_rejects_non_image_data(self):
        character_id = self.insert_character({"name": "Магнус"})
        with self.assertRaisesRegex(ValueError, "не распознан"):
            save_character_portrait(character_id, b"not an image")


if __name__ == "__main__":
    unittest.main()
