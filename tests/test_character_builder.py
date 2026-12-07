"""Stage 7 character builder: Dice20-style flow over the dnd.su catalogs."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import character_builder, characters
from app.character_builder import build_character_data, builder_catalog
from engine.character import CharacterClass, Race


def fighter_spec(**overrides):
    spec = {
        "name": "Борин",
        "race": "DWARF",
        "class": "FIGHTER",
        "background": "soldier",
        "ability_method": "standard",
        "ability_scores": {"STR": 15, "DEX": 10, "CON": 14, "INT": 8, "WIS": 12, "CHA": 13},
        "racial_bonuses": {"STR": 2, "CON": 1},
        "skills": ["Athletics", "Perception"],
        "armor": "chain_mail",
        "weapon": "Longsword",
        "alignment": "Законопослушно-добрый",
    }
    spec.update(overrides)
    return spec


class CatalogTests(unittest.TestCase):
    def test_catalogs_cover_full_engine_catalogs(self):
        catalog = builder_catalog()
        self.assertEqual(len(catalog["races"]), len(Race))
        self.assertEqual(len(catalog["classes"]), len(CharacterClass))
        human = next(r for r in catalog["races"] if r["id"] == "HUMAN")
        self.assertEqual(human["name"], "Человек")
        fighter = next(c for c in catalog["classes"] if c["id"] == "FIGHTER")
        self.assertEqual(fighter["name"], "Воин")
        self.assertEqual(fighter["hit_die"], "1d10")
        self.assertEqual(fighter["saving_throws"], ["STR", "CON"])
        self.assertEqual(fighter["skill_choice"]["choose"], 2)
        self.assertIn("Восприятие", fighter["skill_choice"]["options"])

    def test_extended_dndsu_entries_present(self):
        catalog = builder_catalog()
        race_names = {r["id"] for r in catalog["races"]}
        class_names = {c["id"] for c in catalog["classes"]}
        self.assertIn("AARAKOCRA", race_names)
        self.assertIn("WARFORGED", race_names)
        self.assertIn("BLOOD_HUNTER", class_names)
        self.assertIn("WARLORD", class_names)


class BuildDataTests(unittest.TestCase):
    def test_fighter_sheet_shape(self):
        data = build_character_data(fighter_spec())
        self.assertEqual(data["race"], "Дварф")
        self.assertEqual(data["class"], "Воин")
        self.assertEqual(data["armor_class"], "16")
        self.assertEqual(data["game_state"]["max_hp"], 12)  # 1d10 + CON mod (+2 after bonus)
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["strength"], 17)
        self.assertEqual(data["attacks"][0]["name"], "Длинный меч")
        self.assertEqual(data["attacks"][0]["damage"], "1d8")
        self.assertEqual(data["attacks"][0]["attack_bonus"], 5)  # STR 17 (+3) + proficiency (+2)
        self.assertEqual(data["skills"]["Восприятие"], "+3")  # WIS+1, prof+2
        self.assertEqual(data["saving_throws"]["СИЛ"], "+5")
        self.assertEqual(data["speed"], "25")  # dwarf
        self.assertIn("Солдат", data["background"])

    def test_point_buy_budget_enforced(self):
        with self.assertRaises(ValueError) as ctx:
            build_character_data(fighter_spec(
                ability_method="point_buy",
                ability_scores={"STR": 15, "DEX": 15, "CON": 15, "INT": 15, "WIS": 15, "CHA": 15},
            ))
        self.assertIn("бюджет", str(ctx.exception))

    def test_standard_array_must_be_permutation(self):
        with self.assertRaises(ValueError):
            build_character_data(fighter_spec(
                ability_scores={"STR": 15, "DEX": 15, "CON": 14, "INT": 8, "WIS": 12, "CHA": 13},
            ))

    def test_flexible_bonus_pattern_validated(self):
        with self.assertRaises(ValueError):
            build_character_data(fighter_spec(racial_bonuses={"STR": 2, "DEX": 2}))

    def test_table_mode_dwarf(self):
        data = build_character_data(fighter_spec(
            racial_bonus_mode="table", racial_bonuses={},
        ))
        # Dwarf table: CON+2 → 14+2=16 (+3), STR stays 15 (+2).
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["constitution"], 16)
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["strength"], 15)

    def test_skill_choice_validated(self):
        with self.assertRaises(ValueError):
            build_character_data(fighter_spec(skills=["Athletics"]))  # fighter needs 2
        with self.assertRaises(ValueError):
            build_character_data(fighter_spec(skills=["Arcana", "Perception"]))

    def test_armor_and_shield_validated(self):
        wizard = {
            "name": "Эльвира", "race": "ELF", "class": "WIZARD",
            "background": "sage", "ability_method": "standard",
            "ability_scores": {"STR": 8, "DEX": 14, "CON": 13, "INT": 15, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"INT": 2, "DEX": 1},
            "skills": ["Arcana", "History"], "armor": "chain_mail", "weapon": "Quarterstaff",
        }
        with self.assertRaises(ValueError):
            build_character_data(wizard)
        with self.assertRaises(ValueError):
            build_character_data({**wizard, "armor": "none", "shield": True})

    def test_wizard_spells_validated(self):
        wizard = {
            "name": "Эльвира", "race": "ELF", "class": "WIZARD",
            "background": "sage", "ability_method": "standard",
            "ability_scores": {"STR": 8, "DEX": 14, "CON": 13, "INT": 15, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"INT": 2, "DEX": 1},
            "skills": ["Arcana", "History"], "armor": "none", "weapon": "Quarterstaff",
            "cantrips": ["Fire Bolt"], "spells": [],
        }
        data = build_character_data(wizard)
        self.assertEqual(data["spells"], ["Fire Bolt"])
        self.assertEqual(data["armor_class"], "12")  # 10 + DEX 15 (+2)
        with self.assertRaises(ValueError):
            build_character_data({**wizard, "cantrips": ["Несуществующее"]})
        fighter_with_spells = fighter_spec(cantrips=["Fire Bolt"])
        with self.assertRaises(ValueError):
            build_character_data(fighter_with_spells)

    def test_ru_names_accepted(self):
        data = build_character_data(fighter_spec(race="Дварф", **{"class": "Воин"}))
        self.assertEqual(data["race"], "Дварф")


class FiveERulesetTests(unittest.TestCase):
    def wizard5e(self, **overrides):
        spec = {
            "name": "Элара", "race": "HALF_ELF", "class": "WIZARD",
            "background": "sage", "ruleset": "5e",
            "ability_method": "standard",
            "ability_scores": {"STR": 8, "DEX": 14, "CON": 13, "INT": 15, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"DEX": 1, "WIS": 1},
            "skills": ["Arcana", "History"], "armor": "none", "weapon": "Quarterstaff",
            "cantrips": ["Fire Bolt"],
        }
        spec.update(overrides)
        return spec

    def test_5e_catalog_sizes(self):
        from app.character_builder import builder_catalog_5e

        catalog = builder_catalog_5e()
        # Expanded 5e: full engine catalogs with source groups.
        self.assertEqual(len(catalog["races"]), len(Race))
        self.assertEqual(len(catalog["classes"]), len(CharacterClass))
        self.assertEqual(len(catalog["backgrounds"]), 13)
        self.assertEqual(catalog["ability_methods"], ["point_buy", "standard", "rolled"])
        self.assertEqual(len(catalog["sources"]), 9)
        aarakocra = next(r for r in catalog["races"] if r["id"] == "AARAKOCRA")
        self.assertIn("mpmm", aarakocra["sources"])
        self.assertTrue(aarakocra["flexible_bonuses"])
        dwarf = next(r for r in catalog["races"] if r["id"] == "DWARF")
        self.assertTrue(dwarf["fixed_bonuses"])

    def test_half_elf_fixed_bonuses(self):
        data = build_character_data(self.wizard5e())
        self.assertEqual(data["ruleset"], "5e")
        sheet = data["dice20_sheet"]["ability_scores"]
        self.assertEqual(sheet["charisma"], 12)   # 10 + 2 fixed
        self.assertEqual(sheet["dexterity"], 15)  # 14 + 1 chosen
        self.assertEqual(sheet["wisdom"], 13)     # 12 + 1 chosen

    def test_5e_rejects_manual_and_bad_flexible(self):
        with self.assertRaises(ValueError):
            build_character_data(self.wizard5e(ability_method="manual"))
        with self.assertRaises(ValueError):
            build_character_data(self.wizard5e(racial_bonuses={"CHA": 1, "DEX": 1}))

    def test_5e_extended_races_use_flexible_bonuses(self):
        ranger = {
            "name": "Кира", "race": "AARAKOCRA", "class": "RANGER",
            "background": "outlander", "ruleset": "5e",
            "ability_method": "standard",
            "ability_scores": {"STR": 10, "DEX": 15, "CON": 13, "INT": 8, "WIS": 14, "CHA": 12},
            "racial_bonuses": {"DEX": 2, "WIS": 1},
            "skills": ["Nature", "Survival", "Stealth"],
            "armor": "leather", "weapon": "Shortbow",
        }
        data = build_character_data(ranger)
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["dexterity"], 17)
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["wisdom"], 15)
        # Artificer (Tasha) is allowed in expanded 5e.
        artificer = {**ranger, "race": "HUMAN", "class": "ARTIFICER",
                     "skills": ["Arcana", "Investigation"], "racial_bonuses": {}}
        data = build_character_data(artificer)
        self.assertEqual(data["class"], "Изобретатель")
        # PHB races keep fixed bonuses even when the spec asks flexible.
        dwarf = {**ranger, "race": "DWARF", "racial_bonuses": {"STR": 2, "CON": 1}}
        data = build_character_data(dwarf)
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["strength"], 10)
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["constitution"], 15)

    def test_5e_phb_weapon_table_and_background_tool(self):
        fighter5e = {
            "name": "Рагна", "race": "HUMAN", "class": "FIGHTER",
            "background": "soldier", "ruleset": "5e",
            "ability_method": "standard",
            "ability_scores": {"STR": 15, "DEX": 13, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8},
            "skills": ["Athletics", "Survival"], "armor": "chain_mail", "weapon": "Longbow",
        }
        data = build_character_data(fighter5e)
        self.assertEqual(data["attacks"][0]["name"], "Длинный лук")
        self.assertEqual(data["attacks"][0]["damage"], "1d8")
        self.assertEqual(data["attacks"][0]["ability"], "dexterity")
        self.assertTrue(any("Игральные кости" in f for f in data["dice20_sheet"]["feats"]))
        with self.assertRaises(ValueError):
            build_character_data({**fighter5e, "class": "WIZARD", "skills": ["Arcana", "History"]})


class GiantSubclassTests(unittest.TestCase):
    def test_path_of_the_giant_resolves_and_flavors_level7(self):
        from engine.character import CharacterClass, resolve_subclass_key

        self.assertEqual(
            resolve_subclass_key(CharacterClass.BARBARIAN, "Путь великана"), "giant"
        )
        spec = {
            "name": "Фея-Варвар", "race": "FAIRY", "class": "BARBARIAN",
            "subclass": "Путь великана", "background": "outlander", "ruleset": "5e",
            "ability_method": "standard",
            "ability_scores": {"STR": 15, "DEX": 13, "CON": 14, "INT": 8, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"STR": 2, "CON": 1},
            "skills": ["Athletics", "Nature"],
            "armor": "unarmored_barbarian", "weapon": "Greataxe",
        }
        data = build_character_data(spec)
        self.assertEqual(data["subclass"], "Путь великана")
        self.assertEqual(data["builder"]["ruleset"], "5e")


class GiantMechanicsTests(unittest.TestCase):
    def test_giant_elemental_damage_and_cleave(self):
        from unittest.mock import patch as _patch

        from app import vk_combat
        from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
        from engine.combat import (
            CombatSide,
            CombatState,
            Combatant,
            activate_rage,
            resolve_attack_with_rolls,
        )
        from engine.inventory import ITEM_CATALOG, create_inventory

        spec = {
            "name": "Фея-Варвар", "race": "FAIRY", "class": "BARBARIAN",
            "subclass": "Путь великана", "background": "outlander", "ruleset": "5e",
            "ability_method": "standard",
            "ability_scores": {"STR": 15, "DEX": 13, "CON": 14, "INT": 8, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"STR": 2, "CON": 1},
            "skills": ["Athletics", "Nature"],
            "armor": "unarmored_barbarian", "weapon": "Greataxe",
        }
        data = build_character_data(spec)
        data["level"] = "7"
        data["game_state"].update({"current_hp": 68, "max_hp": 68})
        member = {"id": 5, "user_id": 100, "name": data["name"], "data": data, "peer_id": None}
        with _patch.object(vk_combat.characters, "get_game_state", return_value=data["game_state"]), \
                _patch.object(vk_combat.characters, "update_character_data"):
            char, _inv, _caster, _weapon = vk_combat._build_player_character(member)
        self.assertEqual(char.subclass, "giant")

        def enemy(name):
            c = Character(
                name=name, race=Race.HUMAN, char_class=CharacterClass.FIGHTER, level=3,
                ability_scores=AbilityScores(STR=12, DEX=12, CON=12, INT=10, WIS=10, CHA=10),
                hp=60, max_hp=60, ac=12, speed=30, proficiency_bonus=2,
                saving_throw_proficiencies=(Ability.STR, Ability.CON),
                hit_die="1d10", size=Size.MEDIUM,
            )
            return Combatant(name=name, character=c, side=CombatSide.ENEMY, inventory=create_inventory())

        axe = ITEM_CATALOG["Greataxe"]
        hero = Combatant(name=char.name, character=char, side=CombatSide.PLAYER, inventory=create_inventory())
        gob1, gob2 = enemy("Гоблин1"), enemy("Гоблин2")
        state = CombatState(combatants=[hero, gob1, gob2])
        activate_rage(hero)
        result = resolve_attack_with_rolls(hero, gob1, axe, [20], damage_roll_total=24, state=state)
        self.assertEqual(result.giant_damage, 2)
        self.assertEqual(result.giant_damage_type, "Fire")
        self.assertEqual(result.cleave_damage, 2)
        self.assertEqual(result.cleave_target, "Гоблин2")
        self.assertEqual(gob2.character.hp, 58)
        self.assertEqual(hero.character.hp, 68)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()
        # Minimal characters table + the init used by migrations.
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL, data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL, active INTEGER DEFAULT 1
                )"""
            )
        characters.init_characters()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_create_row_persists_and_blocks_duplicate(self):
        character_id, data = character_builder.create_character_row(100, fighter_spec())
        self.assertGreater(character_id, 0)
        row = characters.get_character(100, character_id)
        self.assertIsNotNone(row)
        detail_name = row[1]
        self.assertEqual(detail_name, "Борин")
        with self.assertRaises(ValueError):
            character_builder.create_character_row(100, fighter_spec())

    def test_vk_combat_builder_accepts_built_character(self):
        from app import vk_combat

        data = build_character_data(fighter_spec())
        member = {
            "id": 1, "user_id": 100, "name": data["name"], "data": data,
            "peer_id": None,
        }
        with patch.object(vk_combat.characters, "get_game_state", return_value=data["game_state"]), \
                patch.object(vk_combat.characters, "update_character_data"):
            character, _inventory, _caster, weapon_name = vk_combat._build_player_character(member)
        self.assertEqual(character.race.value, "Dwarf")
        self.assertEqual(character.char_class.value, "Fighter")
        self.assertEqual(character.max_hp, 12)
        self.assertEqual(character.ac, 16)
        self.assertEqual(weapon_name, "Длинный меч")
        self.assertTrue(any(f.name == "Second Wind" for f in character.features))


if __name__ == "__main__":
    unittest.main()
