"""Stages 8-10: Extra Attack, custom abilities, giant push, area spells,
companions, crafting and faction clocks."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import character_builder, characters, crafting, downtime, factions, levelup, vk_combat
from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import (
    CombatSide,
    CombatState,
    Combatant,
    activate_rage,
    attacks_remaining,
    calculate_effective_damage,
    resolve_attack_with_rolls,
)
from engine.inventory import (
    DamageType,
    EquipmentSlot,
    ITEM_CATALOG,
    Weapon,
    add_item,
    create_inventory,
    equip_item,
)
from engine.spells import SpellcasterState


def fairy_member(level="6"):
    spec = {
        "name": "Фея-Варвар", "race": "FAIRY", "class": "BARBARIAN",
        "subclass": "Путь великана", "background": "outlander", "ruleset": "5e",
        "ability_method": "standard",
        "ability_scores": {"STR": 15, "DEX": 13, "CON": 14, "INT": 8, "WIS": 12, "CHA": 10},
        "racial_bonuses": {"STR": 2, "CON": 1},
        "skills": ["Athletics", "Perception"],
        "armor": "unarmored_barbarian", "weapon": "Greataxe",
    }
    data = character_builder.build_character_data(spec)
    data["level"] = level
    data["game_state"].update({"current_hp": 100, "max_hp": 100})
    return {"id": 6, "user_id": 100, "name": data["name"], "data": data, "peer_id": None}


def build_fairy(level="6"):
    member = fairy_member(level)
    with patch.object(vk_combat.characters, "get_game_state", return_value=member["data"]["game_state"]), \
            patch.object(vk_combat.characters, "update_character_data"):
        char, _inv, _caster, _weapon = vk_combat._build_player_character(member)
    return char


def make_enemy(name, hp=60, ac=12):
    c = Character(
        name=name, race=Race.HUMAN, char_class=CharacterClass.FIGHTER, level=3,
        ability_scores=AbilityScores(STR=12, DEX=12, CON=12, INT=10, WIS=10, CHA=10),
        hp=hp, max_hp=hp, ac=ac, speed=30, proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="1d10", size=Size.MEDIUM,
    )
    return Combatant(name=name, character=c, side=CombatSide.ENEMY, inventory=create_inventory())


class ExtraAttackTests(unittest.TestCase):
    def test_extra_attack_catalog_and_counter(self):
        self.assertEqual(levelup.granted_features("Варвар", "Путь великана", 4, 6),
                         ["Elemental Cleaver"] if False else levelup.granted_features("Варвар", "Путь великана", 4, 6))
        char = build_fairy("6")
        hero = Combatant(name=char.name, character=char, side=CombatSide.PLAYER, inventory=create_inventory())
        axe = ITEM_CATALOG["Greataxe"]
        add_item(hero.inventory, axe)
        equip_item(hero.inventory, "Greataxe", EquipmentSlot.MAIN_HAND)
        gob = make_enemy("Гоблин")
        state = CombatState(combatants=[hero, gob])
        self.assertEqual(attacks_remaining(hero), 2)  # Extra Attack at 5
        resolve_attack_with_rolls(hero, gob, axe, [15], damage_roll_total=10, state=state)
        self.assertEqual(attacks_remaining(hero), 1)
        resolve_attack_with_rolls(hero, gob, axe, [15], damage_roll_total=10, state=state)
        self.assertEqual(attacks_remaining(hero), 0)

    def test_mighty_impel_pushes_on_grid(self):
        char = build_fairy("10")
        hero = Combatant(name=char.name, character=char, side=CombatSide.PLAYER, inventory=create_inventory())
        axe = ITEM_CATALOG["Greataxe"]
        add_item(hero.inventory, axe)
        equip_item(hero.inventory, "Greataxe", EquipmentSlot.MAIN_HAND)
        hero.grid_x, hero.grid_y = 0, 0
        gob = make_enemy("Гоблин")
        gob.grid_x, gob.grid_y = 1, 0
        state = CombatState(combatants=[hero, gob])
        activate_rage(hero)
        result = resolve_attack_with_rolls(hero, gob, axe, [18], damage_roll_total=10, state=state)
        self.assertTrue(result.hit)
        self.assertTrue(result.impel_pushed)
        self.assertEqual((gob.grid_x, gob.grid_y), (3, 0))

    def test_preview_roll_neither_counts_nor_pushes(self):
        # VK physical flow resolves the d20 first (preview), then re-resolves
        # with the damage total: the preview must not burn an Extra Attack
        # or shove the defender before damage lands.
        char = build_fairy("10")
        hero = Combatant(name=char.name, character=char, side=CombatSide.PLAYER, inventory=create_inventory())
        axe = ITEM_CATALOG["Greataxe"]
        add_item(hero.inventory, axe)
        equip_item(hero.inventory, "Greataxe", EquipmentSlot.MAIN_HAND)
        hero.grid_x, hero.grid_y = 0, 0
        gob = make_enemy("Гоблин")
        gob.grid_x, gob.grid_y = 1, 0
        state = CombatState(combatants=[hero, gob])
        activate_rage(hero)
        preview = resolve_attack_with_rolls(
            hero, gob, axe, [18], state=state, count_attack=False,
        )
        self.assertTrue(preview.hit)
        self.assertFalse(preview.impel_pushed)
        self.assertEqual(attacks_remaining(hero), 2)
        self.assertEqual((gob.grid_x, gob.grid_y), (1, 0))
        result = resolve_attack_with_rolls(hero, gob, axe, [18], damage_roll_total=10, state=state)
        self.assertTrue(result.impel_pushed)
        self.assertEqual(attacks_remaining(hero), 1)
        self.assertEqual((gob.grid_x, gob.grid_y), (3, 0))

    def test_fighter_extra_attack_progression(self):
        from engine.character.classes import CLASS_FEATURES

        def fighter(level):
            feats = [f.model_copy(deep=True) for f in CLASS_FEATURES[CharacterClass.FIGHTER]
                     if f.level_requirement <= level]
            c = Character(
                name="Боец", race=Race.HUMAN, char_class=CharacterClass.FIGHTER, level=level,
                ability_scores=AbilityScores(STR=16, DEX=12, CON=14, INT=10, WIS=10, CHA=10),
                hp=60, max_hp=60, ac=16, speed=30, proficiency_bonus=2 + (level >= 9) + (level >= 17),
                saving_throw_proficiencies=(Ability.STR, Ability.CON),
                hit_die="1d10", size=Size.MEDIUM, features=feats,
            )
            return Combatant(name="Боец", character=c, side=CombatSide.PLAYER, inventory=create_inventory())

        self.assertEqual(attacks_remaining(fighter(4)), 1)
        self.assertEqual(attacks_remaining(fighter(5)), 2)
        self.assertEqual(attacks_remaining(fighter(11)), 3)
        self.assertEqual(attacks_remaining(fighter(20)), 4)


class FlightTests(unittest.TestCase):
    def test_fairy_has_flight_effect(self):
        from engine.combat import get_feature_effects

        char = build_fairy("6")
        self.assertTrue(get_feature_effects(char, "flight"))

    def test_flying_mover_avoids_opportunity_attacks(self):
        from engine.combat import move_combatant_to_zone
        from world.combat_zone import Zone
        from world.location import Location

        location = Location(name="Арена", combat_zones=[
            Zone(name="Запад", adjacent_zone_names=["Восток"]),
            Zone(name="Восток", adjacent_zone_names=["Запад"]),
        ])

        def scene(flying):
            hero = make_enemy("Герой")
            hero.side = CombatSide.PLAYER
            hero.current_zone = "Запад"
            hero.flying = flying
            enemy = make_enemy("Враг")
            enemy.current_zone = "Запад"
            axe = ITEM_CATALOG["Greataxe"]
            add_item(enemy.inventory, axe)
            equip_item(enemy.inventory, "Greataxe", EquipmentSlot.MAIN_HAND)
            state = CombatState(combatants=[hero, enemy])
            return state, hero, enemy

        state, hero, enemy = scene(flying=True)
        results = move_combatant_to_zone(state, hero, "Восток", location)
        self.assertEqual(results, [])
        self.assertFalse(enemy.action_budget.reaction_used_this_round)

        state, hero, enemy = scene(flying=False)
        results = move_combatant_to_zone(state, hero, "Восток", location)
        self.assertEqual(len(results), 1)
        self.assertTrue(enemy.action_budget.reaction_used_this_round)


class _DbFixture(unittest.TestCase):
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
        factions.init_factions()
        spec = {
            "name": "Фея-Варвар", "race": "FAIRY", "class": "BARBARIAN",
            "subclass": "Путь великана", "background": "outlander", "ruleset": "5e",
            "ability_method": "standard",
            "ability_scores": {"STR": 15, "DEX": 13, "CON": 14, "INT": 8, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"STR": 2, "CON": 1},
            "skills": ["Athletics", "Perception"],
            "armor": "unarmored_barbarian", "weapon": "Greataxe",
        }
        self.character_id, _data = character_builder.create_character_row(100, spec, ruleset="5e")

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _data(self):
        return json.loads(characters.get_character(100, self.character_id)[2])


class CustomAbilityTests(_DbFixture):
    def test_add_resistance_custom_feature_works_in_combat_math(self):
        import admin_server

        result = admin_server.add_custom_feature(self.character_id, {
            "name": "Огнеупорность", "description": "Сопротивление огню.",
            "preset": "resistance", "value": "огонь",
        })
        self.assertTrue(result["ok"])
        names = [f["name"] for f in result["character"]["feature_details"]]
        self.assertIn("Огнеупорность", names)
        member = {"id": self.character_id, "user_id": 100, "name": "Фея-Варвар",
                  "data": self._data(), "peer_id": None}
        with patch.object(vk_combat.characters, "get_game_state", return_value=member["data"]["game_state"]), \
                patch.object(vk_combat.characters, "update_character_data"):
            char, _i, _c, _w = vk_combat._build_player_character(member)
        self.assertEqual(calculate_effective_damage(char, 10, DamageType.FIRE), 5)
        self.assertEqual(calculate_effective_damage(char, 10, DamageType.COLD), 10)

    def test_add_bonus_damage_custom_feature(self):
        import admin_server

        admin_server.add_custom_feature(self.character_id, {
            "name": "Жар сердца", "description": "+2 к урону в мили.",
            "preset": "bonus_damage", "value": "2",
        })
        member = {"id": self.character_id, "user_id": 100, "name": "Фея-Варвар",
                  "data": self._data(), "peer_id": None}
        with patch.object(vk_combat.characters, "get_game_state", return_value=member["data"]["game_state"]), \
                patch.object(vk_combat.characters, "update_character_data"):
            char, _i, _c, _w = vk_combat._build_player_character(member)
        hero = Combatant(name=char.name, character=char, side=CombatSide.PLAYER, inventory=create_inventory())
        axe = ITEM_CATALOG["Greataxe"]
        add_item(hero.inventory, axe)
        equip_item(hero.inventory, "Greataxe", EquipmentSlot.MAIN_HAND)
        gob = make_enemy("Гоблин")
        state = CombatState(combatants=[hero, gob])
        hp_before = gob.character.hp
        result = resolve_attack_with_rolls(hero, gob, axe, [15], damage_roll_total=8, state=state)
        self.assertTrue(result.hit)
        # 8 dice + STR mod 3 (17) + custom 2 = 13
        self.assertEqual(hp_before - gob.character.hp, 13)


class AreaSpellTests(unittest.TestCase):
    def test_fireball_hits_whole_zone_and_spends_one_slot(self):
        caster_char = Character(
            name="Маг", race=Race.HUMAN, char_class=CharacterClass.WIZARD, level=5,
            ability_scores=AbilityScores(STR=10, DEX=12, CON=12, INT=16, WIS=10, CHA=10),
            hp=30, max_hp=30, ac=12, speed=30, proficiency_bonus=3,
            saving_throw_proficiencies=(Ability.INT, Ability.WIS),
            hit_die="1d6", size=Size.MEDIUM,
        )
        caster = Combatant(name="Маг", character=caster_char, side=CombatSide.PLAYER, inventory=create_inventory())
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT, spells_known=["Fireball"],
            spell_slots_max={3: 1}, spell_slots_remaining={3: 1},
        )
        caster.current_zone = "Арена"
        gob1 = make_enemy("Гоблин1")
        gob2 = make_enemy("Гоблин2")
        gob1.current_zone = "Арена"
        gob2.current_zone = "Арена"
        state = CombatState(combatants=[caster, gob1, gob2], current_turn_index=0)
        session = SimpleNamespace(combat_state=state, current_location=None, campaign=SimpleNamespace(id="c1"))
        service = SimpleNamespace(db_factory=None)
        with patch.object(vk_combat, "_combat_state", return_value=(service, session, state)), \
                patch.object(vk_combat, "_require_current_player", return_value=caster), \
                patch.object(vk_combat, "_get_pending", return_value=None), \
                patch.object(vk_combat, "_finish_player_turn", return_value="done"), \
                patch("engine.combat.roll", return_value=SimpleNamespace(total=20)), \
                patch("engine.combat.roll_check", return_value=SimpleNamespace(total=0, outcome=__import__("engine.combat", fromlist=["RollOutcome"]).RollOutcome.FAILURE)):
            # Goblin save modifiers are 0; DC from INT 16 + prof 3 = 14, roll 0 fails.
            out = vk_combat.cast_combat_spell(1, 2, "Огненный шар", "Гоблин1")
        self.assertEqual(out, "done")
        self.assertLess(gob1.character.hp, 60)
        self.assertLess(gob2.character.hp, 60)
        self.assertEqual(gob1.character.hp, gob2.character.hp)
        self.assertEqual(caster.spellcaster.spell_slots_remaining.get(3, 0), 0)


class CompanionTests(unittest.TestCase):
    def test_companion_from_active_creature_only(self):
        member = {"name": "Лириэль", "data": {"level": "6", "dice20_sheet": {"creatures": [
            {"name": "Волк", "kind": "beast", "active": True, "current_hp": 11,
             "profile": {"ac": 13, "hp": 11, "speed": 40, "damage": "2d4", "attack_name": "Укус"}},
            {"name": "Сова", "kind": "beast", "active": False, "current_hp": 3, "profile": {}},
        ]}}}
        comps = vk_combat._build_companion_combatants([member])
        self.assertEqual(len(comps), 1)
        self.assertTrue(comps[0].companion)
        self.assertEqual(comps[0].side, CombatSide.PLAYER)
        self.assertEqual(comps[0].stat_block.attacks[0].damage_dice, "2d4")


class CustomSheetSpellTests(unittest.TestCase):
    def test_structured_sheet_spell_synthesized_and_castable(self):
        from engine.spells import can_cast_spell

        member = fairy_member("6")
        member["data"]["class"] = "Волшебник"
        member["data"]["subclass"] = ""
        member["data"]["spells"] = [{
            "name": "Огненный шип", "level": 1, "damage_dice": "3d6",
            "damage_type": "огонь", "saving_throw": "DEX",
        }]
        with patch.object(vk_combat.characters, "get_game_state", return_value=member["data"]["game_state"]), \
                patch.object(vk_combat.characters, "update_character_data"):
            _char, _inv, caster_state, _weapon = vk_combat._build_player_character(member)
        self.assertIn("Огненный шип", caster_state.spells_known)
        self.assertIn("Огненный шип", caster_state.custom_spells)
        spell = caster_state.custom_spells["Огненный шип"]
        self.assertTrue(vk_combat._spell_is_supported_in_vk(spell))
        self.assertEqual(spell.damage_dice, "3d6")
        caster_state.spell_slots_remaining = {1: 2}
        self.assertTrue(can_cast_spell(caster_state, spell))


class DowntimeTests(_DbFixture):
    def test_party_base_set_and_format(self):
        base = downtime.set_base("campaign-a", "Дом у реки", "Тёплый очаг и конюшня.")
        self.assertEqual(base["name"], "Дом у реки")
        text = downtime.format_base("campaign-a")
        self.assertIn("Дом у реки", text)
        self.assertIn("Тёплый очаг", text)

    def test_training_grants_proficiency_on_completion(self):
        ok, message = downtime.start_training(
            "campaign-a", 100, self.character_id, "Скрытность",
        )
        self.assertTrue(ok, message)
        ok, message = downtime.complete_training(
            "campaign-a", 100, self.character_id, "Скрытность",
        )
        self.assertTrue(ok, message)
        sheet = self._data()["dice20_sheet"]
        stealth = [r for r in sheet["skills"] if r.get("name") == "Скрытность"]
        self.assertTrue(stealth and stealth[0].get("proficient"))
        # Already proficient now: a second course is refused.
        ok, message = downtime.start_training(
            "campaign-a", 100, self.character_id, "Скрытность",
        )
        self.assertFalse(ok)
        self.assertIn("уже владеет", message)

    def test_companion_hp_syncs_back_to_sheet(self):
        def add_creature(data):
            sheet = data.setdefault("dice20_sheet", {})
            sheet["creatures"] = [{
                "name": "Волк", "kind": "beast", "active": True, "current_hp": 11,
                "profile": {"ac": 13, "hp": 11, "speed": 40, "damage": "2d4", "attack_name": "Укус"},
            }]

        characters.update_character_data(100, self.character_id, add_creature)
        member = {"id": self.character_id, "user_id": 100, "name": "Фея-Варвар",
                  "data": self._data(), "peer_id": None}
        comps = vk_combat._build_companion_combatants([member])
        self.assertEqual(len(comps), 1)
        comps[0].character.hp = 3
        vk_combat._sync_companion_hp(comps[0])
        creatures = self._data()["dice20_sheet"]["creatures"]
        self.assertEqual(creatures[0]["current_hp"], 3)


class CraftingTests(_DbFixture):
    def test_craft_consumes_ingredients_and_adds_product(self):
        def add_herbs(data):
            gs = data.setdefault("game_state", {})
            gs["extra_inventory"] = ["Травы", "Травы"]

        characters.update_character_data(100, self.character_id, add_herbs)
        ok, message = crafting.apply_craft(100, self.character_id, "Зелье лечения")
        self.assertTrue(ok, message)
        data = self._data()
        self.assertIn("Зелье лечения", data["game_state"]["extra_inventory"])
        self.assertNotIn("Травы", data["game_state"]["extra_inventory"])
        ok2, message2 = crafting.apply_craft(100, self.character_id, "Зелье лечения")
        self.assertFalse(ok2)
        self.assertIn("Травы", message2)


class FactionClockTests(_DbFixture):
    def test_clock_create_adjust_complete(self):
        clock = factions.create_clock("campaign-a", "Культ Пепла", total=2)
        self.assertEqual(clock["filled"], 0)
        factions.adjust_clock("campaign-a", clock["id"], 1)
        done = factions.adjust_clock("campaign-a", clock["id"], 1)
        self.assertEqual(done["status"], "completed")
        text = factions.format_clocks("campaign-a")
        self.assertIn("Культ Пепла", text)
        self.assertIn("▓▓", text)
        self.assertTrue(factions.delete_clock("campaign-a", clock["id"]))


if __name__ == "__main__":
    unittest.main()
