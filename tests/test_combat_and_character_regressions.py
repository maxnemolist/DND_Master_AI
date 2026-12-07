"""Regression tests for character import and combat-state edge cases."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import characters, vk_combat
from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import (
    CombatSide,
    CombatState,
    Combatant,
    DeathSaves,
    apply_damage,
    apply_healing,
    resolve_attack,
    resolve_npc_attack,
)
from engine.conditions import ActiveCondition, ConditionType
from engine.dice import RollOutcome
from engine.inventory import DamageType, create_inventory, default_weapon_for_class
from engine.npc_stat_block import NPCAttack


def make_combatant(name: str, side: CombatSide) -> Combatant:
    character = Character(
        name=name,
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=1,
        ability_scores=AbilityScores(
            STR=16, DEX=12, CON=14, INT=10, WIS=10, CHA=10,
        ),
        hp=20,
        max_hp=20,
        ac=10,
        speed=30,
        proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="1d8",
        size=Size.MEDIUM,
    )
    return Combatant(
        name=name,
        side=side,
        character=character,
        inventory=create_inventory(),
    )


def successful_check(raw: int = 15):
    return SimpleNamespace(
        rolls=[raw],
        outcome=RollOutcome.SUCCESS,
        margin=5,
        total=raw + 5,
    )


class CharacterImportRegressionTests(unittest.TestCase):
    def test_split_hp_widget_reads_current_and_maximum_values(self):
        page = {
            "words": [
                {"text": "Максимум", "x0": 0, "x1": 50, "y0": 10, "y1": 20},
                {"text": "хитов", "x0": 55, "x1": 80, "y0": 10, "y1": 20},
                {"text": "12", "x0": 85, "x1": 100, "y0": 10, "y1": 20},
                {"text": "/40", "x0": 85, "x1": 110, "y0": 25, "y1": 35},
            ]
        }
        self.assertEqual(characters._spatial_hp_pair(page), (12, 40))

    def test_character_status_uses_real_line_breaks(self):
        character = {
            "name": "Hero",
            "data": {
                "game_state": {
                    "current_hp": 8,
                    "max_hp": 20,
                    "gold": 3,
                },
                "fields": {},
            },
        }
        rendered = characters.format_game_state(character)
        self.assertIn("\n❤️ Хиты:", rendered)
        self.assertNotIn(r"\n", rendered)

    def test_character_state_shows_dice20_equipment_and_campaign_experience(self):
        character = {
            "name": "Гном Гномыч",
            "data": {
                "equipment": "Двуручный меч · надето · 2к6\nКольчужный доспех · надето",
                "game_state": {
                    "current_hp": 27,
                    "max_hp": 31,
                    "gold": 16,
                    "experience": 50,
                },
                "fields": {},
            },
        }
        rendered = characters.format_game_state(character)
        self.assertIn("Двуручный меч", rendered)
        self.assertIn("⭐ Опыт: 50", rendered)
        self.assertNotIn("не указано", rendered)

    def test_character_card_experience_comes_from_game_state(self):
        character = {
            "id": 4,
            "name": "Гном Гномыч",
            "data": {
                "experience": "",
                "game_state": {"current_hp": 31, "max_hp": 31, "experience": 50},
                "fields": {},
            },
        }
        rendered = characters.format_character(character)
        self.assertIn("Опыт: 50", rendered)

    def test_full_character_card_keeps_long_features_whole(self):
        features = ("Длинное умение работает так. " * 60) + "ФИНАЛЬНЫЙ ХВОСТ"
        character = {
            "id": 4,
            "name": "Герой",
            "data": {"features": features, "fields": {}},
        }
        capped = characters.format_character(character)
        self.assertTrue(capped.rstrip().endswith("…"))
        self.assertNotIn("ФИНАЛЬНЫЙ ХВОСТ", capped)
        full = characters.format_character(character, full=True)
        self.assertIn("ФИНАЛЬНЫЙ ХВОСТ", full)

    def test_legacy_temporary_hp_key_is_loaded_into_combat_character(self):
        member = {
            "id": 7,
            "user_id": 42,
            "name": "Hero",
            "data": {
                "race": "человек",
                "class": "Воин",
                "level": "1",
                "strength": "16",
                "dexterity": "12",
                "constitution": "14",
                "intelligence": "10",
                "wisdom": "10",
                "charisma": "10",
                "armor_class": "15",
                "hp": "20",
                "max_hp": "20",
                "fields": {},
            },
        }
        legacy_state = {
            "current_hp": 12,
            "max_hp": 20,
            "temp_hp": 5,
            "extra_inventory": [],
        }
        with (
            patch.object(vk_combat.characters, "get_game_state", return_value=legacy_state),
            patch.object(vk_combat.characters, "has_campaign_binding", return_value=False),
            patch.object(vk_combat.characters, "update_character_data"),
        ):
            character, _, _, _ = vk_combat._build_player_character(member)
        self.assertEqual(character.temporary_hp, 5)

    def test_spell_name_normalization_collapses_repeated_whitespace(self):
        self.assertEqual(vk_combat._canonical_spell_name("  Fire   Bolt  "), "Fire Bolt")


class CombatRulesRegressionTests(unittest.TestCase):
    def test_npc_attack_only_auto_crits_helpless_target_in_melee(self):
        attacker = make_combatant("Ogre", CombatSide.ENEMY)
        target = make_combatant("Hero", CombatSide.PLAYER)
        target.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS,
            source="test",
        ))
        attacker.current_zone = "far"
        target.current_zone = "near"
        attack = NPCAttack(
            name="Club",
            damage_dice="1d6+2",
            damage_type=DamageType.BLUDGEONING,
            to_hit_bonus=5,
            range_type="melee",
        )
        with (
            patch("engine.combat.roll_check", return_value=successful_check()),
            patch("engine.combat.roll", return_value=SimpleNamespace(total=5)) as roll_damage,
        ):
            result = resolve_npc_attack(attacker, target, attack)
        self.assertTrue(result.hit)
        self.assertFalse(result.critical)
        roll_damage.assert_called_once_with("1d6+2")

    def test_npc_attack_auto_crits_helpless_target_in_melee(self):
        attacker = make_combatant("Ogre", CombatSide.ENEMY)
        target = make_combatant("Hero", CombatSide.PLAYER)
        target.conditions.append(ActiveCondition(
            condition_type=ConditionType.PARALYZED,
            source="test",
        ))
        attack = NPCAttack(
            name="Club",
            damage_dice="1d6+2",
            damage_type=DamageType.BLUDGEONING,
            to_hit_bonus=5,
            range_type="melee",
        )
        with (
            patch("engine.combat.roll_check", return_value=successful_check()),
            patch("engine.combat.roll", return_value=SimpleNamespace(total=5)) as roll_damage,
        ):
            result = resolve_npc_attack(attacker, target, attack)
        self.assertTrue(result.hit)
        self.assertTrue(result.critical)
        roll_damage.assert_called_once_with("2d6+2")

    def test_npc_attack_forwards_combat_state_to_damage_resolution(self):
        attacker = make_combatant("Ogre", CombatSide.ENEMY)
        target = make_combatant("Hero", CombatSide.PLAYER)
        state = CombatState(combatants=[attacker, target])
        attack = NPCAttack(
            name="Club",
            damage_dice="1d6+2",
            damage_type=DamageType.BLUDGEONING,
            to_hit_bonus=5,
            range_type="melee",
        )
        with (
            patch("engine.combat.roll_check", return_value=successful_check()),
            patch("engine.combat.roll", return_value=SimpleNamespace(total=5)),
            patch("engine.combat.apply_damage") as damage,
        ):
            resolve_npc_attack(attacker, target, attack, state=state)
        self.assertIs(damage.call_args.kwargs["state"], state)

    def test_player_attack_forwards_combat_state_to_damage_resolution(self):
        attacker = make_combatant("Hero", CombatSide.PLAYER)
        target = make_combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[attacker, target])
        weapon = default_weapon_for_class(CharacterClass.FIGHTER)
        with (
            patch("engine.combat.roll_check", return_value=successful_check()),
            patch("engine.combat.roll", return_value=SimpleNamespace(total=5)),
            patch("engine.combat.apply_damage") as damage,
        ):
            resolve_attack(attacker, target, weapon, state=state)
        self.assertIs(damage.call_args.kwargs["state"], state)

    def test_damage_after_stabilization_resets_successes(self):
        hero = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.death_saves = DeathSaves(successes=3, failures=0)
        apply_damage(hero, 1)
        self.assertEqual(hero.death_saves.successes, 0)
        self.assertEqual(hero.death_saves.failures, 1)

    def test_ordinary_healing_does_not_revive_dead_creature(self):
        hero = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.is_alive = False
        apply_healing(hero, 10)
        self.assertEqual(hero.character.hp, 0)
        self.assertFalse(hero.is_alive)


if __name__ == "__main__":
    unittest.main()
