"""Regression tests for Dice20 JSON imports into existing VK character rows."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import characters
from admin_server import (
    import_dice20_character,
    normalize_dice20_export,
    get_player_character_detail,
    update_player_character_hit_dice,
)


def dice20_payload():
    return {
        "version": 1,
        "exportedAt": "2026-12-05T07:02:07.979Z",
        "character": {
            "name": "Арден",
            "race": {"id": "custom", "name": "Гифф"},
            "class": {"id": "fighter", "name": "Воин"},
            "subclass": {
                "id": "battlemaster",
                "name": "Мастер боя",
                "levels": [{
                    "name": "Боевое превосходство",
                    "level": 3,
                    "effects": [{
                        "value": {
                            "kind": "counter",
                            "counter": {
                                "name": "Кости превосходства",
                                "kind": "pool",
                                "max": {"byLevel": {"3": 4, "7": 5, "15": 6}},
                                "restoreOn": "short",
                            },
                        },
                    }, {
                        "value": {
                            "kind": "counter",
                            "counter": {
                                "name": "Познай своего врага",
                                "kind": "pool",
                                "max": {"byLevel": {"7": 1}},
                                "restoreOn": "long",
                            },
                        },
                    }],
                }],
            },
            "background": {"id": "soldier", "name": "Солдат"},
            "level": 7,
            "ruleset": "2024",
            "skills": ["Атлетика", "Восприятие"],
            "expertise": [],
            "raceBonusSkills": [],
            "backgroundSkills": ["Атлетика"],
            "currency": {"gold": 507, "silver": 2, "copper": 4, "platinum": 0},
            "abilityScores": {
                "strength": 20,
                "dexterity": 12,
                "constitution": 17,
                "intelligence": 10,
                "wisdom": 11,
                "charisma": 8,
            },
            "runtimeState": {
                "maxHP": 81,
                "currentHP": 72,
                "tempHP": 4,
                "ac": 19,
                "speed": 30,
                "usedResources": {
                    "Второе дыхание": 0,
                    "Всплеск действий": 0,
                    "Кости превосходства": 1,
                    "Познай своего врага": 0,
                },
                "classResourceOverrides": {
                    "Второе дыхание": {"max": 1, "restoreOn": "short"},
                },
                "extraSkills": [],
                "extraSavingThrows": [],
                "spellSlots": [0] * 9,
                "usedSlots": [0] * 9,
                "deathSaves": {"successes": 0, "failures": 0},
                "hitDiceUsedPerClass": {"fighter": 0},
            },
            "initiativeOverride": None,
            "proficiencyBonusOverride": None,
            "combatWeapons": [{
                "name": "Боевой молот",
                "ability": "strength",
                "damageDice": "1к8",
                "damageType": "Дробящий",
                "proficient": True,
                "properties": "Универсальное",
                "attackBonus": 0,
                "damageBonus": 0,
            }],
            "inventory": [{
                "id": "weapon-1",
                "name": "Боевой молот",
                "category": "weapon",
                "quantity": 1,
                "equipped": True,
                "weight": 5,
                "damage": "1к8",
            }, {
                "id": "key-1",
                "name": "Медный ключ",
                "category": "other",
                "quantity": 1,
            }],
            "languages": [{"name": "Общий"}, {"name": "Гномий"}],
            "knownSpells": {},
            "preparedSpells": {},
            "resolvedFeatures": [{
                "id": "fighter-second-wind",
                "name": "Второе дыхание",
                "level": 1,
                "source": "Воин",
                "resource": {"name": "Второе дыхание", "displayAs": "pips"},
                "description": "Восстанови HP.",
            }, {
                "id": "fighter-action-surge",
                "name": "Всплеск действий",
                "level": 2,
                "source": "Воин",
                "resource": {"name": "Всплеск действий", "displayAs": "pips"},
                "description": "Дополнительное действие.",
            }, {
                "id": "fighter-extra-attack",
                "name": "Дополнительная атака",
                "level": 5,
                "source": "Воин",
                "resource": {"name": "Дополнительные атаки"},
                "description": "Две атаки действием.",
            }, {
                "id": "subclass-battle-dice",
                "name": "Боевое превосходство",
                "level": 3,
                "source": "Мастер боя",
                "resource": {"name": "Кости превосходства", "displayAs": "pool"},
                "description": "Кости превосходства.",
            }, {
                "id": "subclass-know-enemy",
                "name": "Познай своего врага",
                "level": 7,
                "source": "Мастер боя",
                "resource": {"name": "Познай своего врага", "displayAs": "pips"},
                "description": "Определи сопротивления врага.",
            }, {
                "id": "feat-tough",
                "name": "Крепкий",
                "level": 0,
                "source": "Черта",
                "description": "Увеличивает максимум HP.",
            }, {
                "id": "custom-race-trait",
                "name": "Hippo Build",
                "level": 0,
                "source": "Гифф",
                "description": "Особенность расы.",
            }],
            "portraitUrl": "https://dice20.org/storage/v1/object/public/character-portraits/arden.jpg",
            "portraitCrop": {"x": 0, "y": 0, "width": 100, "height": 100},
            "biography": "## Мировоззрение\n\nНейтрально-добрый",
            "notes": "Тестовый лист",
            "creatures": [{
                "kind": "familiar",
                "name": "Спутник",
                "active": True,
                "currentHP": 8,
                "profile": {"ac": 12, "hp": 8, "type": "Зверь"},
            }],
            "weaponMasteries": ["Боевой молот"],
            "hasShield": True,
        },
        "levelHistory": [{"level": 1}, {"level": 7}],
    }


class Dice20ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "campaign.db"
        self.path_patch = patch.object(characters, "DB_PATH", str(self.db_path))
        self.path_patch.start()
        characters.init_characters()
        with sqlite3.connect(self.db_path) as db:
            cursor = db.execute(
                """INSERT INTO characters
                   (vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, 1)""",
                (7654321, "Арден", json.dumps({
                    "name": "Арден",
                    "class": "Воин",
                    "fields": {"original_pdf_field": "keep"},
                    "game_state": {"current_hp": 40, "max_hp": 81, "extra_inventory": ["Ключ из игры"]},
                    "parser_warnings": ["Старое предупреждение PDF"],
                }, ensure_ascii=False), "original-pdf-hash"),
            )
            self.character_id = int(cursor.lastrowid)

    def tearDown(self):
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def test_normalizes_stats_skills_attacks_resources_inventory(self):
        normalized = normalize_dice20_export(dice20_payload())

        self.assertEqual(normalized["name"], "Арден")
        self.assertEqual(normalized["level"], 7)
        self.assertEqual(normalized["ability_scores"]["strength"], 20)
        self.assertEqual(normalized["proficiency_bonus"], 3)
        self.assertEqual(normalized["initiative"], 1)
        self.assertEqual(normalized["current_hp"], 72)
        self.assertEqual(normalized["max_hp"], 81)
        self.assertEqual(normalized["armor_class"], 19)
        self.assertEqual(normalized["hit_dice"], "7d10")
        self.assertEqual(normalized["hit_die_size"], 10)
        self.assertEqual(normalized["hit_dice_used"], {"fighter": 0})

        skills = {entry["name"]: entry for entry in normalized["skills"]}
        self.assertEqual(skills["Атлетика"]["bonus"], 8)
        self.assertTrue(skills["Атлетика"]["proficient"])
        self.assertEqual(skills["Восприятие"]["bonus"], 3)

        # Fighter proficiency is Strength + Constitution. The other four
        # saves use only their ability modifiers.
        self.assertEqual(normalized["saving_throws"], {
            "СИЛ": "+8", "ЛОВ": "+1", "ТЕЛ": "+6",
            "ИНТ": "+0", "МДР": "+0", "ХАР": "-1",
        })

        self.assertEqual(normalized["attacks"][0]["attack_bonus"], 8)
        self.assertEqual(normalized["attacks"][0]["damage"], "1к8")
        self.assertEqual(normalized["currency"]["gold"], 507)
        self.assertEqual(len(normalized["inventory"]), 2)
        self.assertEqual(normalized["resources"]["Кости превосходства"] if isinstance(normalized["resources"], dict) else next(r for r in normalized["resources"] if r["name"] == "Кости превосходства")["current"], 4)
        self.assertEqual(next(r for r in normalized["resources"] if r["name"] == "Кости превосходства")["max"], 5)
        self.assertEqual(next(r for r in normalized["resources"] if r["name"] == "Познай своего врага")["current"], 1)
        self.assertEqual(next(r for r in normalized["resources"] if r["name"] == "Дополнительные атаки")["current"], 2)

    def test_extra_saving_throw_proficiencies_accept_localized_and_english_names(self):
        payload = dice20_payload()
        payload["character"]["runtimeState"]["extraSavingThrows"] = [
            "Мудрость", {"name": "Харизма"}, "dexterity", "unknown"
        ]

        normalized = normalize_dice20_export(payload)

        self.assertEqual(normalized["saving_throws"], {
            "СИЛ": "+8", "ЛОВ": "+4", "ТЕЛ": "+6",
            "ИНТ": "+0", "МДР": "+3", "ХАР": "+2",
        })

    def test_refresh_recalculates_all_saves_with_the_same_normalization(self):
        from admin_server import _refresh_dice20_derived_fields

        payload = dice20_payload()
        payload["character"]["runtimeState"]["extraSavingThrows"] = ["Мудрость"]
        normalized = normalize_dice20_export(payload)
        data = {
            "dice20_export": payload,
            "dice20_sheet": {
                "class_id": "fighter",
                "ability_scores": normalized["ability_scores"],
                "saving_throws": normalized["saving_throws"],
            },
            "strength": "18",
            "dexterity": "12",
            "constitution": "17",
            "intelligence": "10",
            "wisdom": "11",
            "charisma": "8",
            "level": 7,
        }

        _refresh_dice20_derived_fields(data)

        self.assertEqual(data["saving_throws"], {
            "СИЛ": "+7", "ЛОВ": "+1", "ТЕЛ": "+6",
            "ИНТ": "+0", "МДР": "+3", "ХАР": "-1",
        })
        self.assertEqual(data["dice20_sheet"]["saving_throws"], data["saving_throws"])

    def test_import_updates_existing_vk_row_and_preserves_pdf_and_game_inventory(self):
        result = import_dice20_character(self.character_id, dice20_payload())

        self.assertEqual(result["id"], self.character_id)
        self.assertEqual(result["vk_user_id"], 7654321)
        self.assertEqual(result["inventory_count"], 2)

        detail = get_player_character_detail(self.character_id)
        self.assertIsNotNone(detail)
        self.assertEqual(detail["name"], "Арден")
        self.assertEqual(detail["hp"], 72)
        self.assertEqual(detail["max_hp"], 81)
        self.assertEqual(detail["ac"], 19)
        self.assertEqual(detail["hit_dice"], "7d10")
        self.assertEqual(detail["hit_dice_tracker"], [{
            "class_id": "fighter",
            "class_name": "Воин",
            "die": "d10",
            "total": 7,
            "used": 0,
        }])
        self.assertEqual(detail["portrait_url"], "https://dice20.org/storage/v1/object/public/character-portraits/arden.jpg")
        self.assertEqual(detail["currency"]["gold"], 507)
        self.assertEqual(len(detail["inventory_items"]), 2)
        self.assertEqual(len(detail["creatures"]), 1)
        self.assertIn("Кости превосходства", [r["name"] for r in detail["resources"]])

        with sqlite3.connect(self.db_path) as db:
            vk_user_id, raw, pdf_hash = db.execute(
                "SELECT vk_user_id, data, pdf_hash FROM characters WHERE id=?",
                (self.character_id,),
            ).fetchone()
        stored = json.loads(raw)
        self.assertEqual(vk_user_id, 7654321)
        self.assertEqual(pdf_hash, "original-pdf-hash")
        self.assertEqual(stored["fields"]["original_pdf_field"], "keep")
        self.assertEqual(stored["parser_warnings"], ["Старое предупреждение PDF"])
        self.assertIn("Ключ из игры", stored["game_state"]["extra_inventory"])
        self.assertEqual(stored["game_state"]["current_hp"], 72)
        self.assertEqual(stored["hit_dice"], "7d10")
        self.assertEqual(stored["game_state"]["hit_dice_used"], {"fighter": 0})
        self.assertEqual(stored["dice20_export"]["version"], 1)

        row = characters.get_character(7654321, self.character_id)
        formatted = characters.format_character({
            "id": row[0],
            "name": row[1],
            "data": json.loads(row[2]),
        })
        self.assertIn("ПЕРСОНАЖ", formatted)
        self.assertIn("Крепкий", formatted)

    def test_import_syncs_existing_campaign_runtime_overlay(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO campaign_character_states
                   (campaign_id, vk_user_id, character_id, state_json)
                   VALUES (?, ?, ?, ?)""",
                ("campaign-a", 7654321, self.character_id, json.dumps({
                    "current_hp": 40, "max_hp": 81, "temp_hp": 0,
                    "temporary_hp": 0, "gold": 10,
                }, ensure_ascii=False)),
            )

        import_dice20_character(self.character_id, dice20_payload())

        with sqlite3.connect(self.db_path) as db:
            raw = db.execute(
                "SELECT state_json FROM campaign_character_states "
                "WHERE campaign_id=? AND character_id=?",
                ("campaign-a", self.character_id),
            ).fetchone()[0]
        overlay = json.loads(raw)
        self.assertEqual(overlay["current_hp"], 72)
        self.assertEqual(overlay["max_hp"], 81)
        self.assertEqual(overlay["temp_hp"], 4)
        self.assertEqual(overlay["temporary_hp"], 4)
        self.assertEqual(overlay["gold"], 507)

    def test_web_hit_dice_tracker_marks_used_dice_and_persists_them(self):
        import_dice20_character(self.character_id, dice20_payload())

        result = update_player_character_hit_dice(
            self.character_id,
            {"class_id": "fighter", "used": 2},
        )

        self.assertEqual(result["hit_dice"], "7d10")
        self.assertEqual(result["used"], 2)
        detail = get_player_character_detail(self.character_id)
        self.assertEqual(detail["hit_dice_tracker"][0]["used"], 2)

        with sqlite3.connect(self.db_path) as db:
            raw = db.execute(
                "SELECT data FROM characters WHERE id=?",
                (self.character_id,),
            ).fetchone()[0]
        stored = json.loads(raw)
        self.assertEqual(stored["game_state"]["hit_dice_used"]["fighter"], 2)
        self.assertEqual(
            stored["dice20_export"]["character"]["runtimeState"]["hitDiceUsedPerClass"]["fighter"],
            2,
        )

    def test_manual_character_edits_recalculate_dice20_derived_bonuses(self):
        import_dice20_character(self.character_id, dice20_payload())
        from admin_server import update_player_character

        update_player_character(self.character_id, {
            "name": "Арден",
            "char_class": "Воин",
            "race": "Гифф",
            "level": 7,
            "hp": 70,
            "max_hp": 81,
            "ac": 19,
            "ability_scores": {
                "STR": 18, "DEX": 14, "CON": 17,
                "INT": 10, "WIS": 11, "CHA": 8,
            },
        })

        detail = get_player_character_detail(self.character_id)
        skills = {item["name"]: item for item in detail["skills"]}
        self.assertEqual(detail["ability_scores"]["STR"]["modifier"], 4)
        self.assertEqual(skills["Атлетика"]["bonus"], 7)
        self.assertEqual(detail["attacks"][0]["attack_bonus"], 7)
        self.assertEqual(detail["initiative"], "+2")
        self.assertEqual(detail["passive_perception"], "13")

    def test_rejects_non_dice20_and_incomplete_character_exports(self):
        with self.assertRaises(ValueError):
            normalize_dice20_export({"version": 2, "character": {}})
        with self.assertRaises(ValueError):
            normalize_dice20_export({"version": 1, "character": {"name": "Без статов", "level": 1}})


if __name__ == "__main__":
    unittest.main()
