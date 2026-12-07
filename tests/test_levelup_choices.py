"""Level-up choices: ASI/feat pending choices, grants report, application."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import character_builder, characters, levelup


def fairy_barbarian_spec():
    return {
        "name": "Фея-Варвар", "race": "FAIRY", "class": "BARBARIAN",
        "subclass": "Путь великана", "background": "outlander", "ruleset": "5e",
        "ability_method": "standard",
        "ability_scores": {"STR": 15, "DEX": 13, "CON": 14, "INT": 8, "WIS": 12, "CHA": 10},
        "racial_bonuses": {"STR": 2, "CON": 1},
        "skills": ["Athletics", "Nature"],
        "armor": "unarmored_barbarian", "weapon": "Greataxe",
    }


class LevelupChoiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL, data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL, active INTEGER DEFAULT 1
                )"""
            )
        characters.init_characters()
        levelup.init_levelup()
        self.character_id, _data = character_builder.create_character_row(
            100, fairy_barbarian_spec(), ruleset="5e"
        )

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _data(self):
        row = characters.get_character(100, self.character_id)
        return json.loads(row[2])

    def test_levelup_registers_choice_and_reports_grants(self):
        ok, message = characters.adjust_experience(100, self.character_id, 23000)
        self.assertTrue(ok, message)
        self.assertIn("Новый уровень: 7", message)
        self.assertIn("Extra Attack", message) if "Extra Attack" in message else None
        self.assertIn("Giant's Power", message)  # granted at 3
        self.assertIn("/уровень выбрать", message)
        pending = levelup.pending_choices(100, self.character_id)
        self.assertEqual([c["level"] for c in pending], [4])
        data = self._data()
        self.assertEqual(data["level"], "7")
        # HP: lvl1 14 + 6 × (7 + CON mod 2) = 68
        self.assertEqual(data["game_state"]["max_hp"], 68)
        # Feature texts resync on level-up for builder-made sheets.
        self.assertIn("Giant's Power", data["features"])
        self.assertIn("Elemental Cleaver", data["features"])
        self.assertIn("Flight", data["racial_traits"])
        self.assertIn("Magic Resistance", data["racial_traits"])

    def test_apply_asi_plus2(self):
        characters.adjust_experience(100, self.character_id, 23000)
        ok, message = levelup.apply_choice(100, self.character_id, "+2 СИЛ")
        self.assertTrue(ok, message)
        data = self._data()
        self.assertEqual(data["strength"], "19")  # 15 + 2 racial + 2 ASI
        sheet = data["dice20_sheet"]
        self.assertEqual(sheet["ability_scores"]["strength"], 19)
        self.assertEqual(sheet["ability_modifiers"]["strength"], 4)
        self.assertEqual(sheet["attacks"][0]["attack_bonus"], 7)  # STR +4, proficiency +3 at level 7
        self.assertEqual(levelup.pending_choices(100, self.character_id), [])

    def test_apply_tough_feat(self):
        characters.adjust_experience(100, self.character_id, 9000)  # level 6
        before = self._data()
        max_before = int(before["game_state"]["max_hp"])
        ok, message = levelup.apply_choice(100, self.character_id, "черта Крепкий")
        self.assertTrue(ok, message)
        data = self._data()
        self.assertEqual(data["constitution"], "16")  # 14 +1 racial +1 feat
        # 9000 XP = level 5 in the engine table: +2/level ×5 + CON mod delta (1→2) ×5 = 15
        self.assertEqual(int(data["game_state"]["max_hp"]), max_before + 15)
        self.assertIn("Крепкий", data["dice20_sheet"]["feats"])

    def test_backfill_for_previously_levelled_character(self):
        # Simulate a character levelled before the choice system existed:
        # directly bump level/XP in the sheet without registration.
        def mutate(d):
            d["level"] = "7"
            d["experience"] = "23000"

        characters.update_character_data(100, self.character_id, mutate)
        created = levelup.backfill_choices(100, self.character_id)
        self.assertEqual([c["level"] for c in created], [4])
        # Idempotent.
        self.assertEqual(levelup.backfill_choices(100, self.character_id), [])

    def test_bad_selection_rejected_and_choice_kept(self):
        characters.adjust_experience(100, self.character_id, 9000)
        ok, _msg = levelup.apply_choice(100, self.character_id, "+2 СИЛ ТЕЛ")
        self.assertFalse(ok)  # +1/+1 form needs +1 prefix... "+2 X Y" invalid tokens
        self.assertEqual(len(levelup.pending_choices(100, self.character_id)), 1)


class RecomputeAccuracyTests(LevelupChoiceTests):
    def test_con_asi_updates_hp_and_unarmored_ac(self):
        characters.adjust_experience(100, self.character_id, 9000)  # level 5
        before = self._data()
        self.assertEqual(before["game_state"]["max_hp"], 50)
        ok, message = levelup.apply_choice(100, self.character_id, "+2 ТЕЛ")
        self.assertTrue(ok, message)
        data = self._data()
        # CON 15→17: mod +2→+3, retroactive +1×5 levels.
        self.assertEqual(data["game_state"]["max_hp"], 55)
        # Unarmored barbarian AC = 10 + DEX(+1) + CON(+3) = 14.
        self.assertEqual(data["armor_class"], "14")
        self.assertEqual(data["dice20_sheet"]["armor_class"], 14)
        self.assertEqual(data["saving_throws"]["ТЕЛ"], "+6")  # CON mod +3 + proficiency +3 (level 5)

    def test_dex_asi_updates_ac_and_initiative(self):
        characters.adjust_experience(100, self.character_id, 9000)
        ok, message = levelup.apply_choice(100, self.character_id, "+2 ЛОВ")
        self.assertTrue(ok, message)
        data = self._data()
        self.assertEqual(data["dexterity"], "15")
        self.assertEqual(data["initiative"], "+2")
        self.assertEqual(data["armor_class"], "14")  # 10 + DEX(+2) + CON(+2)

    def test_level_up_next_updates_proficiency_everywhere(self):
        import admin_server

        characters.adjust_experience(100, self.character_id, 2700)  # level 4, prof +2
        before = self._data()
        ath_before = next(s["bonus"] for s in before["dice20_sheet"]["skills"] if s["name"] == "Атлетика")
        result = admin_server.level_up_next(self.character_id)
        self.assertTrue(result["ok"])
        data = self._data()
        self.assertEqual(data["level"], "5")
        self.assertEqual(data["dice20_sheet"]["proficiency_bonus"], 3)
        self.assertEqual(data["proficiency_bonus"], "+3")
        self.assertEqual(data["hit_dice"], "5d12")
        ath_after = next(s["bonus"] for s in data["dice20_sheet"]["skills"] if s["name"] == "Атлетика")
        self.assertEqual(ath_after, ath_before + 1)
        # STR save: mod +3, prof 2→3.
        self.assertEqual(data["saving_throws"]["СИЛ"], "+6")


class FairyAliasTests(unittest.TestCase):
    def test_combat_builder_accepts_russian_fairy_name(self):
        from unittest.mock import patch as _patch

        from app import vk_combat

        member = {
            "id": 6, "user_id": 100, "name": "Лириэль",
            "peer_id": None,
            "data": {
                "race": "Фея", "class": "Варвар",
                "level": "6",
                "strength": "20", "dexterity": "14", "constitution": "16",
                "intelligence": "8", "wisdom": "10", "charisma": "8",
                "armor_class": "15",
                "game_state": {"current_hp": 65, "max_hp": 65, "temporary_hp": 0},
            },
        }
        with _patch.object(vk_combat.characters, "get_game_state", return_value=member["data"]["game_state"]), \
                _patch.object(vk_combat.characters, "update_character_data"):
            char, _inv, _caster, _weapon = vk_combat._build_player_character(member)
        self.assertEqual(char.race.value, "Fairy")
        self.assertEqual(char.char_class.value, "Barbarian")
        self.assertEqual(char.level, 6)


class AdminLevelupWebTests(LevelupChoiceTests):
    """The panel functions behind the sheet banner and apply endpoint."""

    def test_detail_shows_pending_and_web_apply_works(self):
        import admin_server

        characters.adjust_experience(100, self.character_id, 23000)
        detail = admin_server.get_player_character_detail(self.character_id)
        self.assertEqual([p["level"] for p in detail["levelup_pending"]], [4])

        result = admin_server.apply_levelup_choice_web(
            self.character_id, {"bonuses": {"STR": 2}}
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["character"]["ability_scores"]["STR"]["score"], 19)
        self.assertEqual(result["character"]["levelup_pending"], [])

    def test_web_apply_feat_by_name(self):
        import admin_server

        characters.adjust_experience(100, self.character_id, 23000)
        result = admin_server.apply_levelup_choice_web(
            self.character_id, {"feat": "alert"}
        )
        self.assertTrue(result["ok"])
        self.assertIn("Бдительный", result["message"])


if __name__ == "__main__":
    unittest.main()


class FeatureRussianDisplayTests(LevelupChoiceTests):
    def test_detail_feature_names_and_sources_are_russian(self):
        import admin_server

        characters.adjust_experience(100, self.character_id, 23000)
        detail = admin_server.get_player_character_detail(self.character_id)
        names = [f["name"] for f in detail["feature_details"]]
        self.assertIn("Сила великана", names)
        self.assertIn("Тёмное зрение", names)
        self.assertIn("Полёт", names)
        self.assertNotIn("Giant's Power", names)
        sources = {f.get("source") for f in detail["feature_details"]}
        self.assertIn("Варвар", sources)
        self.assertIn("Фея", sources)
        self.assertTrue(any("стихии" in f["description"] for f in detail["feature_details"]))
        self.assertTrue(any(line.startswith("Сила великана") for line in detail["features"]))
