"""Tests for physical-dice combat resolution exposed to the VK adapter."""

import unittest
from unittest.mock import patch
from types import SimpleNamespace

from app import vk_combat  # noqa: F401 — ensure the VK adapter imports in CI

from engine.character import (
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
    RACIAL_SIZE,
    RACIAL_SPEED,
    RACIAL_ABILITY_BONUSES,
    RACIAL_FEATURES,
)
from engine.combat import (
    CombatSide,
    Combatant,
    attack_damage_dice,
    resolve_attack_with_rolls,
)
from engine.character.classes import (
    CLASS_HIT_DIE, CLASS_SAVING_THROWS, CLASS_SKILL_CHOICES, CLASS_FEATURES,
)
from engine.spells import CLASS_SPELLCASTING_ABILITY, get_spell_slots
from engine.inventory import (
    EquipmentSlot,
    add_item,
    create_inventory,
    default_weapon_for_class,
    equip_item,
)


def make_combatant(name: str, side: CombatSide, hp: int = 20, ac: int = 13):
    character = Character(
        name=name,
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=1,
        ability_scores=AbilityScores(
            STR=16, DEX=12, CON=14, INT=10, WIS=10, CHA=10,
        ),
        hp=hp,
        max_hp=hp,
        ac=ac,
        speed=30,
        proficiency_bonus=2,
        saving_throw_proficiencies=(
            __import__("engine.character", fromlist=["Ability"]).Ability.STR,
            __import__("engine.character", fromlist=["Ability"]).Ability.CON,
        ),
        hit_die="1d10",
        size=Size.MEDIUM,
    )
    inventory = create_inventory()
    weapon = default_weapon_for_class(CharacterClass.FIGHTER)
    add_item(inventory, weapon)
    equip_item(inventory, weapon.name, EquipmentSlot.MAIN_HAND)
    return Combatant(
        name=name,
        side=side,
        character=character,
        inventory=inventory,
    ), weapon


class PhysicalCombatRollTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hero, self.weapon = make_combatant("Hero", CombatSide.PLAYER)
        self.goblin, _ = make_combatant("Goblin", CombatSide.ENEMY)

    def test_attack_check_uses_supplied_physical_d20(self) -> None:
        result = resolve_attack_with_rolls(
            self.hero, self.goblin, self.weapon, [10],
        )
        # STR +3 and proficiency +2: 10 + 5 = 15 against AC 13.
        self.assertTrue(result.hit)
        self.assertEqual(result.attack_total, 15)
        self.assertEqual(result.damage, 0)
        self.assertEqual(self.goblin.character.hp, 20)

    def test_damage_is_applied_only_after_damage_roll_is_supplied(self) -> None:
        result = resolve_attack_with_rolls(
            self.hero, self.goblin, self.weapon, [10],
        )
        self.assertTrue(result.hit)
        applied = resolve_attack_with_rolls(
            self.hero, self.goblin, self.weapon, [10], damage_roll_total=4,
        )
        # Longsword's raw 1d8 result 4 plus STR damage modifier +3.
        self.assertEqual(applied.damage, 7)
        self.assertEqual(applied.defender_hp_remaining, 13)

    def test_natural_one_always_misses(self) -> None:
        result = resolve_attack_with_rolls(
            self.hero, self.goblin, self.weapon, [1],
        )
        self.assertFalse(result.hit)
        self.assertEqual(self.goblin.character.hp, 20)

    def test_critical_hit_requests_double_weapon_dice(self) -> None:
        result = resolve_attack_with_rolls(
            self.hero, self.goblin, self.weapon, [20],
        )
        self.assertTrue(result.hit)
        self.assertTrue(result.critical)
        self.assertEqual(attack_damage_dice(self.weapon, critical=True), "2d8")

    def test_critical_damage_is_applied_from_supplied_dice_total(self) -> None:
        result = resolve_attack_with_rolls(
            self.hero, self.goblin, self.weapon, [20], damage_roll_total=8,
        )
        # 2d8 raw total 8 + STR modifier +3.
        self.assertEqual(result.damage, 11)
        self.assertEqual(self.goblin.character.hp, 9)

    def test_damage_total_outside_physical_dice_range_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            resolve_attack_with_rolls(
                self.hero, self.goblin, self.weapon, [10], damage_roll_total=99,
            )



class CatalogCoverageTests(unittest.TestCase):
    def test_every_dnd_su_race_has_complete_runtime_profile_and_alias(self) -> None:
        for race in Race:
            with self.subTest(race=race.value):
                self.assertIn(race, RACIAL_ABILITY_BONUSES)
                self.assertIn(race, RACIAL_SIZE)
                self.assertIn(race, RACIAL_SPEED)
                self.assertIn(race, RACIAL_FEATURES)
                self.assertEqual(
                    vk_combat._enum_from_alias(race.value, vk_combat._RACE_ALIASES, "расу"),
                    race,
                )

    def test_every_dnd_su_class_has_combat_profile_and_alias(self) -> None:
        for char_class in CharacterClass:
            with self.subTest(char_class=char_class.value):
                self.assertIn(char_class, CLASS_HIT_DIE)
                self.assertIn(char_class, CLASS_SAVING_THROWS)
                self.assertIn(char_class, CLASS_SKILL_CHOICES)
                self.assertIn(char_class, CLASS_FEATURES)
                self.assertIn(char_class, CLASS_SPELLCASTING_ABILITY)
                self.assertIsNotNone(vk_combat._enum_from_alias(
                    char_class.value, vk_combat._CLASS_ALIASES, "класс"
                ))
                self.assertIsNotNone(default_weapon_for_class(char_class))

    def test_standard_caster_progressions_are_not_conflated(self) -> None:
        self.assertEqual(get_spell_slots(CharacterClass.BARD, 1), {1: 2})
        self.assertEqual(get_spell_slots(CharacterClass.DRUID, 1), {1: 2})
        self.assertEqual(get_spell_slots(CharacterClass.SORCERER, 1), {1: 2})
        self.assertEqual(get_spell_slots(CharacterClass.ARTIFICER, 1), {1: 2})
        self.assertEqual(get_spell_slots(CharacterClass.PALADIN, 1), {})
        self.assertEqual(get_spell_slots(CharacterClass.PALADIN, 2), {1: 2})
        self.assertEqual(get_spell_slots(CharacterClass.WARLOCK, 1), {1: 1})
        self.assertEqual(get_spell_slots(CharacterClass.WARLOCK, 3), {2: 2})


class ImportedSpellStateTests(unittest.TestCase):
    def test_dice20_known_spells_and_used_slots_are_loaded(self) -> None:
        from engine.character import CharacterClass
        from engine.spells import create_spellcaster_state

        spellcaster = create_spellcaster_state(CharacterClass.WIZARD, 3)
        hydrated = vk_combat._apply_imported_spell_state(
            spellcaster,
            {"spells": ["Огненный снаряд", "Щит", "Огненный снаряд"]},
            {"spell_slots": [4, 2, 0, 0, 0, 0, 0, 0, 0], "used_slots": [2, 1]},
        )
        self.assertEqual(hydrated.spells_known, ["Fire Bolt", "Shield"])
        self.assertEqual(hydrated.spell_slots_max, {1: 4, 2: 2})
        self.assertEqual(hydrated.spell_slots_remaining, {1: 2, 2: 1})

    def test_empty_dice20_slots_do_not_erase_class_progression(self) -> None:
        spellcaster = vk_combat._apply_imported_spell_state(
            get_spell_slots_state_for_test(),
            {"spells": []},
            {"spell_slots": [0] * 9, "used_slots": [0] * 9},
        )
        self.assertEqual(spellcaster.spell_slots_max, {1: 2})
        self.assertEqual(spellcaster.spell_slots_remaining, {1: 2})

    def test_non_caster_keeps_none_spell_state(self) -> None:
        self.assertIsNone(vk_combat._apply_imported_spell_state(
            None, {"spells": ["Щит"]}, {"spell_slots": [2]},
        ))


def get_spell_slots_state_for_test():
    from engine.spells import create_spellcaster_state
    return create_spellcaster_state(CharacterClass.BARD, 1)


class GiffRaceCompatibilityTests(unittest.TestCase):
    def test_russian_and_english_giff_names_are_recognised(self) -> None:
        self.assertEqual(
            vk_combat._enum_from_alias("Гифф", vk_combat._RACE_ALIASES, "расу"),
            Race.GIFF,
        )
        self.assertEqual(
            vk_combat._enum_from_alias("Giff", vk_combat._RACE_ALIASES, "расу"),
            Race.GIFF,
        )

    def test_giff_has_medium_size_and_30_foot_speed(self) -> None:
        self.assertEqual(RACIAL_SIZE[Race.GIFF], Size.MEDIUM)
        self.assertEqual(RACIAL_SPEED[Race.GIFF], 30)

    def test_giff_does_not_receive_implicit_ability_score_changes(self) -> None:
        self.assertEqual(RACIAL_ABILITY_BONUSES[Race.GIFF], {})
        self.assertEqual(RACIAL_FEATURES[Race.GIFF], [])



class DownedDamageRegressionTests(unittest.TestCase):
    def test_damage_at_zero_hp_adds_failure_without_resetting_saves(self) -> None:
        from engine.combat import DeathSaves, apply_damage
        from engine.conditions import ActiveCondition, ConditionType

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.death_saves = DeathSaves(successes=1, failures=1)
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="test"
        ))

        apply_damage(hero, 3)

        self.assertEqual(hero.character.hp, 0)
        self.assertEqual(hero.death_saves.successes, 1)
        self.assertEqual(hero.death_saves.failures, 2)
        self.assertTrue(hero.is_alive)

    def test_third_damage_failure_at_zero_hp_kills_player(self) -> None:
        from engine.combat import DeathSaves, apply_damage
        from engine.conditions import ActiveCondition, ConditionType

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.death_saves = DeathSaves(successes=0, failures=2)
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="test"
        ))

        apply_damage(hero, 1)

        self.assertEqual(hero.death_saves.failures, 3)
        self.assertFalse(hero.is_alive)
        self.assertEqual(hero.character.hp, 0)

    def test_critical_damage_at_zero_hp_causes_two_failures(self) -> None:
        from engine.combat import DeathSaves, apply_damage
        from engine.conditions import ActiveCondition, ConditionType

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.death_saves = DeathSaves(successes=1, failures=0)
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="test"
        ))

        apply_damage(hero, 1, critical=True)

        self.assertEqual(hero.death_saves.failures, 2)
        self.assertTrue(hero.is_alive)

    def test_massive_damage_overflow_kills_when_dropping_to_zero(self) -> None:
        from engine.combat import DeathSaves, apply_damage

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 1
        hero.death_saves = DeathSaves()

        apply_damage(hero, hero.character.max_hp + 1)

        self.assertFalse(hero.is_alive)
        self.assertEqual(hero.character.hp, 0)
        self.assertEqual(hero.death_saves.failures, 3)

    def test_nonmassive_hit_against_already_downed_player_adds_one_failure(self) -> None:
        from engine.combat import DeathSaves, apply_damage
        from engine.conditions import ActiveCondition, ConditionType

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.death_saves = DeathSaves(successes=1, failures=0)
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="test"
        ))

        apply_damage(hero, hero.character.max_hp - 1)

        self.assertTrue(hero.is_alive)
        self.assertEqual(hero.death_saves.failures, 1)

    def test_damage_equal_to_or_above_max_hp_kills_already_downed_player(self) -> None:
        from engine.combat import DeathSaves, apply_damage
        from engine.conditions import ActiveCondition, ConditionType

        for extra_damage in (0, 5):
            with self.subTest(extra_damage=extra_damage):
                hero, _ = make_combatant("Hero", CombatSide.PLAYER)
                hero.character.hp = 0
                hero.death_saves = DeathSaves(successes=1, failures=0)
                hero.conditions.append(ActiveCondition(
                    condition_type=ConditionType.UNCONSCIOUS, source="test"
                ))

                apply_damage(hero, hero.character.max_hp + extra_damage)

                self.assertFalse(hero.is_alive)
                self.assertEqual(hero.character.hp, 0)
                self.assertEqual(hero.death_saves.failures, 3)



class DamageDefenseRegressionTests(unittest.TestCase):
    def _hero_with_effect(self, effect_type: str, value):
        from engine.character import Feature, FeatureSource, MechanicalEffect
        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.features.append(Feature(
            name="Damage defense",
            source=FeatureSource.RACE,
            source_name="Test",
            description="Test defense",
            effects=[MechanicalEffect(effect_type=effect_type, value=value)],
        ))
        return hero

    def test_resistance_halves_damage(self) -> None:
        from engine.combat import apply_damage
        from engine.inventory import DamageType

        hero = self._hero_with_effect("damage_resistance", ["Fire"])
        apply_damage(hero, 9, damage_type=DamageType.FIRE)
        self.assertEqual(hero.character.hp, 16)

    def test_immunity_prevents_damage(self) -> None:
        from engine.combat import apply_damage
        from engine.inventory import DamageType

        hero = self._hero_with_effect("damage_immunity", ["Fire"])
        apply_damage(hero, 9, damage_type=DamageType.FIRE)
        self.assertEqual(hero.character.hp, 20)

    def test_vulnerability_doubles_damage(self) -> None:
        from engine.combat import apply_damage
        from engine.inventory import DamageType

        hero = self._hero_with_effect("damage_vulnerability", ["Fire"])
        apply_damage(hero, 4, damage_type=DamageType.FIRE)
        self.assertEqual(hero.character.hp, 12)

    def test_resistance_and_vulnerability_cancel(self) -> None:
        from engine.combat import apply_damage
        from engine.inventory import DamageType

        hero = self._hero_with_effect("damage_resistance", ["Fire"])
        from engine.character import Feature, FeatureSource, MechanicalEffect
        hero.character.features.append(Feature(
            name="Fire weakness",
            source=FeatureSource.RACE,
            source_name="Test",
            description="Test weakness",
            effects=[MechanicalEffect(effect_type="damage_vulnerability", value=["Fire"])],
        ))
        apply_damage(hero, 7, damage_type=DamageType.FIRE)
        self.assertEqual(hero.character.hp, 13)

    def test_temporary_hp_absorbs_damage_before_hp(self) -> None:
        from engine.combat import apply_damage

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        hero.character.temporary_hp = 5
        apply_damage(hero, 8)
        self.assertEqual(hero.character.temporary_hp, 0)
        self.assertEqual(hero.character.hp, 17)

    def test_temporary_hp_is_not_added_to_existing_temporary_hp(self) -> None:
        from engine.combat import grant_temporary_hp

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        grant_temporary_hp(hero, 4)
        grant_temporary_hp(hero, 7)
        self.assertEqual(hero.character.temporary_hp, 7)
        grant_temporary_hp(hero, 3)
        self.assertEqual(hero.character.temporary_hp, 7)



class VKCharacterStateHydrationTests(unittest.TestCase):
    def test_player_builder_loads_temporary_hp_and_racial_resistance(self) -> None:
        member = {
            "id": 7,
            "user_id": 42,
            "name": "Tiefling",
            "data": {
                "race": "tiefling",
                "class": "fighter",
                "level": "1",
                "strength": "16",
                "dexterity": "12",
                "constitution": "14",
                "intelligence": "10",
                "wisdom": "10",
                "charisma": "10",
                "hp": "20",
                "max_hp": "20",
                "armor_class": "15",
            },
        }
        with patch.object(vk_combat.characters, "get_game_state", return_value={
            "current_hp": 20, "max_hp": 20, "temporary_hp": 6,
        }), patch.object(vk_combat.characters, "update_character_data"):
            character, _, _, _ = vk_combat._build_player_character(member)

        self.assertEqual(character.temporary_hp, 6)
        self.assertIn(
            "fire",
            [
                str(effect.value).casefold()
                for feature in character.features
                for effect in feature.effects
                if effect.effect_type == "damage_resistance"
            ],
        )

    def test_player_builder_uses_equipped_sheet_weapon_over_class_default(self) -> None:
        member = {
            "id": 4,
            "user_id": 42,
            "name": "Гном Гномыч",
            "data": {
                "race": "гном",
                "class": "Воин",
                "level": "3",
                "strength": "17",
                "dexterity": "14",
                "constitution": "16",
                "intelligence": "10",
                "wisdom": "11",
                "charisma": "11",
                "hp": "31",
                "max_hp": "31",
                "armor_class": "16",
                "equipment": (
                    "Двуручный меч · надето · 2к6\n"
                    "Цеп · надето · 1к8\n"
                    "Кольчужный доспех · надето"
                ),
                "attacks": [
                    {
                        "name": "Двуручный меч",
                        "attack_bonus": 5,
                        "damage": "2к6",
                        "damage_type": "Рубящий",
                        "notes": "Тяжёлое, Двуручное",
                    },
                    {"name": "Цеп", "attack_bonus": 5, "damage": "1к8",
                     "damage_type": "Дробящий", "notes": ""},
                ],
            },
        }
        with patch.object(vk_combat.characters, "get_game_state", return_value={
            "current_hp": 31, "max_hp": 31,
        }), patch.object(vk_combat.characters, "update_character_data"):
            _character, inventory, _spellcaster, weapon_name = (
                vk_combat._build_player_character(member)
            )

        self.assertEqual(weapon_name, "Двуручный меч")
        from engine.inventory import EquipmentSlot

        equipped = inventory.equipped[EquipmentSlot.MAIN_HAND]
        self.assertEqual(equipped.damage_dice, "2d6")

    def test_sync_player_hp_persists_temporary_hp(self) -> None:
        member = {"id": 7, "user_id": 42, "name": "Hero"}
        combatant = SimpleNamespace(
            side=CombatSide.PLAYER,
            name="Hero",
            character=SimpleNamespace(hp=12, max_hp=20, temporary_hp=4),
            death_saves=SimpleNamespace(successes=1, failures=0),
        )
        session = SimpleNamespace(
            campaign=SimpleNamespace(id="campaign-test"),
            combat_state=SimpleNamespace(combatants=[combatant]),
        )
        stored = {"game_state": {}}

        def update_campaign_state(peer_id, user_id, character_id, mutate, *, campaign_id_override=None):
            self.assertEqual(campaign_id_override, "campaign-test")
            mutate(stored["game_state"])

        with patch.object(vk_combat.party, "get_party", return_value=[member]), patch.object(
            vk_combat.characters, "update_campaign_character_state",
            side_effect=update_campaign_state,
        ):
            vk_combat._sync_player_hp(100, session)

        self.assertEqual(stored["game_state"]["current_hp"], 12)
        self.assertEqual(stored["game_state"]["max_hp"], 20)
        self.assertEqual(stored["game_state"]["temporary_hp"], 4)
        self.assertEqual(
            stored["game_state"]["death_saves"],
            {"successes": 1, "failures": 0},
        )
        self.assertNotIn("temp_hp", stored["game_state"])


class NPCDamageDefenseTests(unittest.TestCase):
    def test_player_physical_roll_attack_applies_npc_resistance(self) -> None:
        from engine.inventory import DamageType
        from engine.npc_stat_block import NPCStatBlock, NPCTier

        attacker, weapon = make_combatant("Hero", CombatSide.PLAYER)
        defender, _ = make_combatant("Fire-resistant Ogre", CombatSide.ENEMY)
        defender.stat_block = NPCStatBlock(
            tier=NPCTier.ELITE,
            archetype="fire-resistant",
            damage_resistances=[DamageType.FIRE],
        )
        fire_weapon = weapon.model_copy(update={"damage_type": DamageType.FIRE})

        result = resolve_attack_with_rolls(
            attacker, defender, fire_weapon, [20], damage_roll_total=4,
        )

        self.assertEqual(result.damage, 3)
        self.assertEqual(defender.character.hp, 17)

    def test_npc_stat_block_resistance_applies_to_incoming_damage(self) -> None:
        from engine.combat import calculate_effective_damage
        from engine.inventory import DamageType
        from engine.npc_stat_block import NPCStatBlock, NPCTier

        hero, _ = make_combatant("Ogre", CombatSide.ENEMY)
        hero.stat_block = NPCStatBlock(
            tier=NPCTier.ELITE,
            archetype="fire-resistant",
            damage_resistances=[DamageType.FIRE],
        )

        self.assertEqual(
            calculate_effective_damage(
                hero.character, 9, DamageType.FIRE, hero.stat_block
            ),
            4,
        )

    def test_npc_stat_block_immunity_overrides_vulnerability(self) -> None:
        from engine.combat import calculate_effective_damage
        from engine.inventory import DamageType
        from engine.npc_stat_block import NPCStatBlock, NPCTier

        hero, _ = make_combatant("Ogre", CombatSide.ENEMY)
        hero.stat_block = NPCStatBlock(
            tier=NPCTier.ELITE,
            archetype="immune",
            damage_immunities=[DamageType.FIRE],
            damage_vulnerabilities=[DamageType.FIRE],
        )

        self.assertEqual(
            calculate_effective_damage(
                hero.character, 9, DamageType.FIRE, hero.stat_block
            ),
            0,
        )

class ReactionRefreshTests(unittest.TestCase):
    def test_reaction_refreshes_at_start_of_each_combatants_own_turn(self) -> None:
        from engine.combat import CombatState, advance_turn

        first, _ = make_combatant("First Hero", CombatSide.PLAYER)
        second, _ = make_combatant("Second Hero", CombatSide.PLAYER)
        enemy, _ = make_combatant("Enemy", CombatSide.ENEMY)

        for combatant in (first, second, enemy):
            combatant.action_budget.reaction_used_this_round = True

        # The enemy is last in initiative. Wrapping to round 2 starts the
        # first hero's turn, but must not refresh anyone else's reaction.
        state = CombatState(
            combatants=[first, second, enemy],
            current_turn_index=2,
            round_number=1,
        )
        advance_turn(state)

        self.assertEqual(state.current_turn_index, 0)
        self.assertFalse(first.action_budget.reaction_used_this_round)
        self.assertTrue(second.action_budget.reaction_used_this_round)
        self.assertTrue(enemy.action_budget.reaction_used_this_round)

        # The second hero's reaction refreshes only when their own turn begins.
        advance_turn(state)

        self.assertEqual(state.current_turn_index, 1)
        self.assertFalse(second.action_budget.reaction_used_this_round)
        self.assertTrue(enemy.action_budget.reaction_used_this_round)


class ConcentrationStateRegressionTests(unittest.TestCase):
    def _concentrating_hero(self):
        from engine.character import Ability
        from engine.conditions import ActiveCondition, ConditionType
        from engine.spells import SpellcasterState
        hero, _ = make_combatant("Mage", CombatSide.PLAYER)
        hero.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Guidance"],
            concentration_spell="Guidance",
        )
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.CONCENTRATING,
            source="Guidance",
        ))
        return hero

    def test_damage_failure_clears_condition_and_spellcaster_marker(self) -> None:
        from engine.combat import apply_damage
        from engine.dice import RollOutcome

        hero = self._concentrating_hero()
        failed = SimpleNamespace(outcome=RollOutcome.FAILURE)
        with patch("engine.combat.check_concentration_save", return_value=failed):
            apply_damage(hero, 4)

        self.assertFalse(any(
            condition.condition_type.value == "Concentrating"
            for condition in hero.conditions
        ))
        self.assertIsNone(hero.spellcaster.concentration_spell)

    def test_drop_to_zero_ends_concentration_without_save(self) -> None:
        from engine.combat import apply_damage
        hero = self._concentrating_hero()
        with patch("engine.combat.check_concentration_save") as save:
            apply_damage(hero, hero.character.hp)
        save.assert_not_called()
        self.assertIsNone(hero.spellcaster.concentration_spell)
        self.assertTrue(any(
            condition.condition_type.value == "Unconscious"
            for condition in hero.conditions
        ))

    def test_damage_to_already_downed_caster_clears_stale_concentration(self) -> None:
        from engine.combat import apply_damage
        from engine.conditions import ActiveCondition, ConditionType
        hero = self._concentrating_hero()
        hero.character.hp = 0
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="test"
        ))
        apply_damage(hero, 1)
        self.assertIsNone(hero.spellcaster.concentration_spell)
        self.assertFalse(any(
            condition.condition_type == ConditionType.CONCENTRATING
            for condition in hero.conditions
        ))

    def test_damage_absorbed_by_temporary_hp_still_checks_concentration(self) -> None:
        from engine.combat import apply_damage
        from engine.dice import RollOutcome

        hero = self._concentrating_hero()
        hero.character.temporary_hp = 5
        failed = SimpleNamespace(outcome=RollOutcome.FAILURE)
        with patch("engine.combat.check_concentration_save", return_value=failed) as save:
            apply_damage(hero, 3)
        save.assert_called_once()
        self.assertEqual(hero.character.hp, 20)
        self.assertEqual(hero.character.temporary_hp, 2)
        self.assertIsNone(hero.spellcaster.concentration_spell)

    def test_incapacitating_spell_condition_breaks_existing_concentration(self) -> None:
        from engine.combat import resolve_spell
        from engine.conditions import ActiveCondition, ConditionType
        from engine.spells import CastingTime, Spell, SpellSchool, SpellRange

        from engine.character import Ability
        from engine.spells import SpellcasterState

        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Target", CombatSide.ENEMY)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT, spells_known=["Stunning Test"]
        )
        target.spellcaster = self._concentrating_hero().spellcaster
        target.conditions.append(ActiveCondition(
            condition_type=ConditionType.CONCENTRATING, source="Old spell"
        ))
        incapacitating = Spell(
            name="Stunning Test", level=0, school=SpellSchool.ENCHANTMENT,
            casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
            condition_applied=ConditionType.STUNNED.value,
        )
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=1)):
            resolve_spell(caster, incapacitating, target)
        self.assertIsNone(target.spellcaster.concentration_spell)
        self.assertFalse(any(
            condition.condition_type == ConditionType.CONCENTRATING
            for condition in target.conditions
        ))

    def test_casting_concentration_spell_sets_combat_condition(self) -> None:
        from engine.character import Ability
        from engine.combat import resolve_spell
        from engine.spells import CastingTime, Spell, SpellSchool, SpellRange, SpellcasterState

        hero, _ = make_combatant("Mage", CombatSide.PLAYER)
        hero.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Guidance"],
        )
        spell = Spell(
            name="Guidance", level=0, school=SpellSchool.DIVINATION,
            casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
            concentration=True,
        )
        resolve_spell(hero, spell)
        self.assertEqual(hero.spellcaster.concentration_spell, "Guidance")
        self.assertTrue(any(
            condition.condition_type.value == "Concentrating"
            for condition in hero.conditions
        ))


if __name__ == "__main__":
    unittest.main()



class SpellDurationTurnTimingTests(unittest.TestCase):
    def test_existing_conditions_keep_end_of_affected_turn_behavior(self) -> None:
        from engine.conditions import (
            ActiveCondition, ConditionType, DurationTickTiming, tick_durations,
        )
        condition = ActiveCondition(
            condition_type=ConditionType.POISONED,
            duration_rounds=2,
        )
        conditions = [condition]
        tick_durations(conditions)
        self.assertEqual(conditions[0].duration_rounds, 1)
        self.assertEqual(
            conditions[0].duration_timing, DurationTickTiming.END_OF_TURN
        )

    def test_owner_turn_tick_only_affects_conditions_owned_by_that_caster(self) -> None:
        from engine.conditions import (
            ActiveCondition, ConditionType, DurationTickTiming, tick_durations,
        )
        first = ActiveCondition(
            condition_type=ConditionType.POISONED,
            source="Hold Person",
            duration_rounds=2,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner="Mage",
        )
        second = ActiveCondition(
            condition_type=ConditionType.BLINDED,
            source="Darkness",
            duration_rounds=3,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner="Other Mage",
        )
        conditions = [first, second]
        tick_durations(
            conditions,
            timing=DurationTickTiming.START_OF_OWNER_TURN,
            owner_name="Mage",
        )
        self.assertEqual(conditions[0].duration_rounds, 1)
        self.assertEqual(conditions[1].duration_rounds, 3)

    def test_spell_condition_duration_expires_at_casters_next_turn(self) -> None:
        from engine.character import Ability
        from engine.combat import CombatState, advance_turn, resolve_spell
        from engine.conditions import ConditionType, DurationTickTiming
        from engine.spells import (
            CastingTime, Spell, SpellRange, SpellSchool, SpellcasterState,
        )

        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Target", CombatSide.ENEMY)
        bystander, _ = make_combatant("Bystander", CombatSide.ENEMY)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Test Bind"],
        )
        spell = Spell(
            name="Test Bind",
            level=0,
            school=SpellSchool.ENCHANTMENT,
            casting_time=CastingTime.ACTION,
            spell_range=SpellRange.FEET_30,
            duration_rounds=1,
            condition_applied=ConditionType.RESTRAINED.value,
        )
        resolve_spell(caster, spell, target)
        applied = next(
            c for c in target.conditions
            if c.condition_type == ConditionType.RESTRAINED
        )
        self.assertEqual(applied.duration_timing, DurationTickTiming.START_OF_OWNER_TURN)
        self.assertEqual(applied.duration_owner, "Mage")

        state = CombatState(
            combatants=[caster, target, bystander],
            current_turn_index=0,
            round_number=1,
        )
        advance_turn(state)  # Target's turn: effect must still be active.
        self.assertTrue(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))
        advance_turn(state)  # Bystander's turn: still active.
        self.assertTrue(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))
        advance_turn(state)  # Mage's next turn: one round elapsed; effect expires.
        self.assertFalse(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))

    def test_owner_duration_ticks_even_when_owner_is_downed(self) -> None:
        from engine.combat import CombatState, advance_turn
        from engine.conditions import (
            ActiveCondition, ConditionType, DurationTickTiming,
        )
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Target", CombatSide.ENEMY)
        caster.character.hp = 0
        caster.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="test"
        ))
        target.conditions.append(ActiveCondition(
            condition_type=ConditionType.RESTRAINED,
            duration_rounds=1,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner="Mage",
        ))
        state = CombatState(
            combatants=[caster, target],
            current_turn_index=1,
            round_number=1,
        )
        advance_turn(state)
        self.assertFalse(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))



class VKCombatSpellCastingTests(unittest.TestCase):
    def _spell_state(self):
        from engine.character import Ability
        from engine.spells import SpellcasterState
        return SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Magic Missile", "Cure Wounds", "Fire Bolt"],
            spell_slots_max={1: 2, 2: 1},
            spell_slots_remaining={1: 2, 2: 1},
        )

    def test_russian_spell_name_aliases_resolve_to_catalog_entries(self) -> None:
        self.assertEqual(vk_combat._canonical_spell_name("Волшебная стрела"), "Magic Missile")
        self.assertEqual(vk_combat._canonical_spell_name("Огненный снаряд"), "Fire Bolt")

    def test_vk_spell_cast_spends_slot_action_and_applies_damage(self) -> None:
        from engine.combat import CombatState
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Goblin", CombatSide.ENEMY)
        caster.spellcaster = self._spell_state()
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        session = SimpleNamespace(combat_state=state, campaign=SimpleNamespace(id="campaign-test"))
        service = SimpleNamespace(db_factory=None)
        with patch.object(vk_combat, "_combat_state", return_value=(service, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=caster
        ), patch.object(vk_combat, "_get_pending", return_value=None), patch.object(
            vk_combat, "_finish_player_turn", return_value="turn finished"
        ), patch("engine.combat.roll", return_value=SimpleNamespace(total=7)):
            result = vk_combat.cast_combat_spell(1, 2, "Волшебная стрела", "Goblin")
        self.assertEqual(result, "turn finished")
        self.assertEqual(target.character.hp, 13)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[1], 1)
        self.assertTrue(caster.action_budget.action_used)

    def test_bonus_action_spell_spends_bonus_action_not_action(self) -> None:
        from engine.combat import CombatState
        from engine.character import Ability
        from engine.spells import SpellcasterState
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Ally", CombatSide.PLAYER)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Healing Word"],
            spell_slots_max={1: 2},
            spell_slots_remaining={1: 2},
        )
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        session = SimpleNamespace(combat_state=state, campaign=SimpleNamespace(id="campaign-test"))
        service = SimpleNamespace(db_factory=None)
        target.character.hp = 5
        with patch.object(vk_combat, "_combat_state", return_value=(service, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=caster
        ), patch.object(vk_combat, "_get_pending", return_value=None), patch.object(
            vk_combat, "_finish_player_turn", return_value="turn finished"
        ), patch("engine.combat.roll", return_value=SimpleNamespace(total=4)):
            vk_combat.cast_combat_spell(1, 2, "Healing Word", "Ally")
        self.assertEqual(target.character.hp, 9)
        self.assertFalse(caster.action_budget.action_used)
        self.assertTrue(caster.action_budget.bonus_action_used)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[1], 1)

    def test_spell_attack_cast_requests_d20_without_automatic_hit(self) -> None:
        from engine.combat import CombatState
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Goblin", CombatSide.ENEMY)
        caster.spellcaster = self._spell_state()
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        session = SimpleNamespace(combat_state=state, current_location=None, campaign=SimpleNamespace(id="campaign-test"))
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=caster
        ), patch.object(vk_combat, "_get_pending", return_value=None), patch.object(
            vk_combat, "_set_pending"
        ) as pending:
            answer = vk_combat.cast_combat_spell(1, 2, "Fire Bolt", "Goblin")
        self.assertIn("/бросок атака", answer)
        self.assertEqual(target.character.hp, 20)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[1], 2)
        self.assertTrue(caster.action_budget.action_used)
        self.assertEqual(pending.call_args.args[2], "spell_attack")

    def test_spell_list_marks_catalog_entries_without_mechanics(self) -> None:
        from engine.combat import CombatState
        from engine.character import Ability
        from engine.spells import SpellcasterState
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fire Bolt", "Shield"],
            spell_slots_remaining={1: 1},
        )
        state = CombatState(combatants=[caster], current_turn_index=0)
        with patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), patch.object(
            vk_combat, "_require_current_player", return_value=caster
        ):
            text = vk_combat.list_known_combat_spells(1, 2)
        self.assertIn("Fire Bolt", text)
        self.assertIn("не подключена", text)
        self.assertIn("Shield", text)


class VKSpellPersistenceTests(unittest.TestCase):
    def test_spell_slot_usage_survives_character_state_reload(self) -> None:
        from engine.character import CharacterClass
        from engine.spells import create_spellcaster_state

        spellcaster = create_spellcaster_state(CharacterClass.WIZARD, 3)
        spellcaster.spells_known = ["Magic Missile"]
        spellcaster.spell_slots_remaining[1] -= 2
        spellcaster.spell_slots_remaining[2] -= 1
        combatant, _ = make_combatant("Mage", CombatSide.PLAYER)
        combatant.spellcaster = spellcaster
        member = {"id": 7, "user_id": 42, "name": "Mage"}
        session = SimpleNamespace(
            campaign=SimpleNamespace(id="campaign-test"),
            combat_state=SimpleNamespace(combatants=[combatant]),
        )
        stored = {"game_state": {}}

        def update_campaign_state(peer_id, user_id, character_id, mutate, *, campaign_id_override=None):
            self.assertEqual(campaign_id_override, "campaign-test")
            mutate(stored["game_state"])

        with patch.object(vk_combat.party, "get_party", return_value=[member]), patch.object(
            vk_combat.characters, "update_campaign_character_state",
            side_effect=update_campaign_state,
        ):
            vk_combat._sync_player_hp(100, session)

        restored = vk_combat._apply_imported_spell_state(
            create_spellcaster_state(CharacterClass.WIZARD, 3),
            {},
            stored["game_state"],
        )
        self.assertEqual(restored.spells_known, ["Magic Missile"])
        self.assertEqual(restored.spell_slots_max, {1: 4, 2: 2})
        self.assertEqual(restored.spell_slots_remaining, {1: 2, 2: 1})


class ConcentrationLinkedEffectTests(unittest.TestCase):
    def _concentration_spell(self, name, condition):
        from engine.spells import CastingTime, Spell, SpellRange, SpellSchool
        from engine.conditions import ConditionType
        return Spell(
            name=name,
            level=0,
            school=SpellSchool.ENCHANTMENT,
            casting_time=CastingTime.ACTION,
            spell_range=SpellRange.FEET_30,
            concentration=True,
            duration_rounds=3,
            condition_applied=ConditionType(condition).value,
        )

    def _caster(self, spell_name):
        from engine.character import Ability
        from engine.conditions import ActiveCondition, ConditionType
        from engine.spells import SpellcasterState
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=[spell_name, "Old Bind"],
            concentration_spell="Old Bind",
        )
        caster.conditions.append(ActiveCondition(
            condition_type=ConditionType.CONCENTRATING,
            source="Old Bind",
        ))
        return caster

    def test_failed_concentration_save_removes_linked_target_effect(self) -> None:
        from engine.combat import CombatState, apply_damage, resolve_spell
        from engine.conditions import ConditionType
        from engine.dice import RollOutcome

        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Target", CombatSide.ENEMY)
        from engine.character import Ability
        from engine.spells import SpellcasterState
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Bind"],
        )
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        resolve_spell(
            caster,
            self._concentration_spell("Bind", "Restrained"),
            target,
            state=state,
        )
        self.assertTrue(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))
        failed = SimpleNamespace(outcome=RollOutcome.FAILURE)
        with patch("engine.combat.check_concentration_save", return_value=failed):
            apply_damage(caster, 4, state)
        self.assertIsNone(caster.spellcaster.concentration_spell)
        self.assertFalse(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))

    def test_casting_new_concentration_spell_removes_old_linked_effect(self) -> None:
        from engine.combat import CombatState, resolve_spell
        from engine.conditions import ActiveCondition, ConditionType
        from engine.character import Ability
        from engine.spells import SpellcasterState

        caster = self._caster("New Bind")
        target, _ = make_combatant("Target", CombatSide.ENEMY)
        target.conditions.append(ActiveCondition(
            condition_type=ConditionType.RESTRAINED,
            source="Old Bind",
            duration_rounds=2,
            concentration_owner=caster.name,
            concentration_spell="Old Bind",
        ))
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        caster.spellcaster.spells_known.append("New Bind")
        new_spell = self._concentration_spell("New Bind", "Blinded")
        resolve_spell(caster, new_spell, target, state=state)
        self.assertEqual(caster.spellcaster.concentration_spell, "New Bind")
        self.assertFalse(any(
            c.condition_type == ConditionType.RESTRAINED for c in target.conditions
        ))
        self.assertTrue(any(
            c.condition_type == ConditionType.BLINDED
            and c.concentration_spell == "New Bind"
            for c in target.conditions
        ))


class CombatStatePersistenceRoundTripTests(unittest.TestCase):
    def test_combat_resources_and_effect_metadata_survive_database_restart(self) -> None:
        from db.database import get_engine, get_session_factory, init_db
        from db.repositories import CampaignRepository
        from bot.game_session import GameSession
        from bot.persistence import persist_session
        from engine.combat import CombatState, DeathSaves
        from engine.conditions import (
            ActiveCondition, ConditionType, DurationTickTiming,
        )
        from engine.character import Ability
        from engine.spells import SpellcasterState
        from world.campaign import Campaign

        engine = get_engine("sqlite:///:memory:")
        init_db(engine)
        factory = get_session_factory(engine)
        campaign = Campaign(name="Combat restart regression")
        db = factory()
        try:
            CampaignRepository(db).save(campaign)
            db.commit()
        finally:
            db.close()

        mage, _ = make_combatant("Mage", CombatSide.PLAYER)
        goblin, _ = make_combatant("Goblin", CombatSide.ENEMY)
        mage.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Hold Person"],
            spell_slots_max={1: 4, 2: 2},
            spell_slots_remaining={1: 3, 2: 1},
            concentration_spell="Hold Person",
        )
        mage.conditions.append(ActiveCondition(
            condition_type=ConditionType.CONCENTRATING,
            source="Hold Person",
        ))
        goblin.conditions.append(ActiveCondition(
            condition_type=ConditionType.PARALYZED,
            source="Hold Person",
            duration_rounds=4,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner="Mage",
            concentration_owner="Mage",
            concentration_spell="Hold Person",
        ))
        mage.death_saves = DeathSaves(successes=1, failures=2)
        mage.action_budget.action_used = True
        state = CombatState(
            combatants=[mage, goblin],
            current_turn_index=1,
            round_number=3,
        )
        game_session = GameSession(campaign=campaign, combat_state=state)
        try:
            persist_session(factory, game_session)

            # Simulate a process restart: load a fresh campaign object and
            # reconstruct the combat state only from its persisted JSON.
            db = factory()
            try:
                restored_campaign = CampaignRepository(db).get_by_id(campaign.id)
            finally:
                db.close()
            restored = CombatState.model_validate_json(
                restored_campaign.combat_state_json
            )
            restored_mage, restored_goblin = restored.combatants
            self.assertEqual(restored.round_number, 3)
            self.assertEqual(restored.current_turn_index, 1)
            self.assertEqual(restored_mage.spellcaster.spell_slots_remaining, {1: 3, 2: 1})
            self.assertEqual(restored_mage.spellcaster.concentration_spell, "Hold Person")
            self.assertEqual(restored_mage.death_saves.failures, 2)
            self.assertTrue(restored_mage.action_budget.action_used)
            effect = next(
                c for c in restored_goblin.conditions
                if c.condition_type == ConditionType.PARALYZED
            )
            self.assertEqual(effect.duration_owner, "Mage")
            self.assertEqual(effect.concentration_owner, "Mage")
            self.assertEqual(effect.concentration_spell, "Hold Person")
            self.assertEqual(effect.duration_rounds, 4)
        finally:
            engine.dispose()


class VKIncapacitatedActionGuardTests(unittest.TestCase):
    def _stunned_actor(self):
        from engine.conditions import ActiveCondition, ConditionType
        actor, _ = make_combatant("Stunned Mage", CombatSide.PLAYER)
        actor.conditions.append(ActiveCondition(
            condition_type=ConditionType.STUNNED, source="test"
        ))
        return actor

    def test_incapacitated_character_cannot_start_weapon_attack(self) -> None:
        from engine.combat import CombatState
        actor = self._stunned_actor()
        target, _ = make_combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[actor, target], current_turn_index=0)
        with patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ):
            with self.assertRaisesRegex(ValueError, "недееспособен"):
                vk_combat.prepare_attack(1, 2, "Goblin")
        self.assertFalse(actor.action_budget.action_used)

    def test_incapacitated_character_cannot_defend(self) -> None:
        from engine.combat import CombatState
        actor = self._stunned_actor()
        target, _ = make_combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[actor, target], current_turn_index=0)
        with patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ):
            with self.assertRaisesRegex(ValueError, "недееспособен"):
                vk_combat.defend(1, 2)
        self.assertFalse(actor.action_budget.action_used)

    def test_incapacitated_spellcaster_cannot_spend_spell_slot(self) -> None:
        from engine.character import Ability
        from engine.combat import CombatState
        from engine.spells import SpellcasterState
        actor = self._stunned_actor()
        target, _ = make_combatant("Ally", CombatSide.PLAYER)
        actor.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.WIS,
            spells_known=["Cure Wounds"],
            spell_slots_max={1: 2},
            spell_slots_remaining={1: 2},
        )
        state = CombatState(combatants=[actor, target], current_turn_index=0)
        session = SimpleNamespace(combat_state=state, current_location=None, campaign=SimpleNamespace(id="campaign-test"))
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ):
            with self.assertRaisesRegex(ValueError, "недееспособен"):
                vk_combat.cast_combat_spell(1, 2, "Cure Wounds", "Ally")
        self.assertEqual(actor.spellcaster.spell_slots_remaining[1], 2)
        self.assertFalse(actor.action_budget.action_used)


class VKSpellAttackRollTests(unittest.TestCase):
    def _spell_attack_fixture(self):
        from engine.character import Ability
        from engine.combat import CombatState
        from engine.spells import SpellcasterState
        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Goblin", CombatSide.ENEMY)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fire Bolt"],
        )
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-test"),
        )
        return caster, target, state, session

    def test_fire_bolt_hit_requests_physical_damage_roll(self) -> None:
        caster, target, state, session = self._spell_attack_fixture()
        pending = (
            2,
            "spell_attack",
            {
                "attacker": "Mage",
                "target": "Goblin",
                "spell_name": "Fire Bolt",
                "damage_expr": "1d10",
                "needs_two_rolls": False,
                "_campaign_id": "campaign-test",
                "_combat_id": state.combat_id,
            },
        )
        with patch.object(vk_combat, "_get_pending", return_value=pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(vk_combat, "_require_current_player", return_value=caster), patch.object(
            vk_combat, "_set_pending"
        ) as set_pending:
            answer = vk_combat.process_spell_attack_roll(1, 2, [15])
        self.assertIn("1d10", answer)
        self.assertEqual(set_pending.call_args.args[2], "spell_damage")
        self.assertEqual(set_pending.call_args.args[3]["attack_total"], 17)
        self.assertEqual(target.character.hp, 20)

    def test_fire_bolt_critical_doubles_damage_dice(self) -> None:
        caster, target, state, session = self._spell_attack_fixture()
        pending = (
            2,
            "spell_attack",
            {
                "attacker": "Mage",
                "target": "Goblin",
                "spell_name": "Fire Bolt",
                "damage_expr": "1d10",
                "needs_two_rolls": False,
                "_campaign_id": "campaign-test",
                "_combat_id": state.combat_id,
            },
        )
        with patch.object(vk_combat, "_get_pending", return_value=pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(vk_combat, "_require_current_player", return_value=caster), patch.object(
            vk_combat, "_set_pending"
        ) as set_pending:
            vk_combat.process_spell_attack_roll(1, 2, [20])
        self.assertEqual(set_pending.call_args.args[3]["damage_expr"], "2d10")
        self.assertTrue(set_pending.call_args.args[3]["critical"])

    def test_fire_bolt_damage_roll_applies_damage_and_resistances(self) -> None:
        from engine.character import Feature, FeatureSource, MechanicalEffect
        from engine.inventory import DamageType

        caster, target, state, session = self._spell_attack_fixture()
        target.character.features.append(Feature(
            name="Fire resistance",
            source=FeatureSource.RACE,
            source_name="Test",
            description="Fire resistance",
            effects=[MechanicalEffect(effect_type="damage_resistance", value=["Fire"])],
        ))
        pending = (
            2,
            "spell_damage",
            {
                "attacker": "Mage",
                "target": "Goblin",
                "spell_name": "Fire Bolt",
                "damage_expr": "1d10",
                "critical": False,
                "_campaign_id": "campaign-test",
                "_combat_id": state.combat_id,
            },
        )
        with patch.object(vk_combat, "_get_pending", return_value=pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(vk_combat, "_require_current_player", return_value=caster), patch.object(
            vk_combat, "_clear_pending"
        ), patch.object(vk_combat, "_finish_player_turn", return_value="finished") as finish_turn:
            result = vk_combat.process_spell_damage_roll(1, 2, 8)
        self.assertEqual(result, "finished")
        self.assertEqual(target.character.hp, 16)
        finish_message = finish_turn.call_args.args[3]
        self.assertIn("исходный урон 8", finish_message)
        self.assertIn("фактический после защит 4", finish_message)

    def test_pending_roll_is_rejected_after_campaign_or_encounter_switch(self) -> None:
        from engine.combat import CombatState

        state = CombatState(combatants=[])
        pending = (
            2,
            "attack",
            {"_campaign_id": "old-campaign", "_combat_id": state.combat_id},
        )
        session = SimpleNamespace(campaign=SimpleNamespace(id="new-campaign"))
        with patch.object(vk_combat, "_clear_pending") as clear:
            self.assertFalse(vk_combat._pending_matches(77, pending, session, state))
        clear.assert_called_once_with(77)

    def test_pending_roll_is_rejected_for_a_different_encounter_in_same_campaign(self) -> None:
        from engine.combat import CombatState

        old_state = CombatState(combatants=[])
        new_state = CombatState(combatants=[])
        pending = (
            2,
            "attack",
            {"_campaign_id": "campaign-test", "_combat_id": old_state.combat_id},
        )
        session = SimpleNamespace(campaign=SimpleNamespace(id="campaign-test"))
        with patch.object(vk_combat, "_clear_pending") as clear:
            self.assertFalse(vk_combat._pending_matches(77, pending, session, new_state))
        clear.assert_called_once_with(77)

    def test_fire_bolt_rejects_impossible_damage_total(self) -> None:
        caster, target, state, session = self._spell_attack_fixture()
        pending = (
            2,
            "spell_damage",
            {
                "attacker": "Mage",
                "target": "Goblin",
                "spell_name": "Fire Bolt",
                "damage_expr": "1d10",
                "critical": False,
                "_campaign_id": "campaign-test",
                "_combat_id": state.combat_id,
            },
        )
        with patch.object(vk_combat, "_get_pending", return_value=pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(vk_combat, "_require_current_player", return_value=caster):
            with self.assertRaisesRegex(ValueError, "невозможен"):
                vk_combat.process_spell_damage_roll(1, 2, 99)
        self.assertEqual(target.character.hp, 20)


class CombatEventJournalTests(unittest.TestCase):
    def test_combat_events_have_both_narration_and_durable_journal_copies(self) -> None:
        from engine.combat import CombatState, record_combat_event
        state = CombatState()
        record_combat_event(state, "Mage hits the goblin for 6 fire damage.")
        self.assertEqual(
            state.recent_events,
            ["Mage hits the goblin for 6 fire damage."],
        )
        self.assertEqual(
            state.mechanical_events,
            ["Mage hits the goblin for 6 fire damage."],
        )

    def test_vk_persistence_appends_each_combat_event_once(self) -> None:
        import tempfile
        from pathlib import Path
        from bot.story_bible_logger import StoryBibleLogger
        from engine.combat import CombatState, record_combat_event

        state = CombatState(round_number=2)
        record_combat_event(state, "Mage hits Goblin for 6 fire damage.")
        with tempfile.TemporaryDirectory() as folder:
            journal = StoryBibleLogger("combat-journal-test", Path(folder))
            session = SimpleNamespace(combat_state=state, story_bible=journal)
            service = SimpleNamespace(db_factory=None)
            with patch.object(vk_combat, "_sync_player_hp"), patch.object(
                vk_combat, "persist_session"
            ):
                vk_combat._persist(service, session, 123)
                vk_combat._persist(service, session, 123)
            text = journal.path.read_text(encoding="utf-8")
            self.assertEqual(
                text.count("Mage hits Goblin for 6 fire damage."),
                1,
            )
            self.assertEqual(state.journaled_event_count, 1)

    def test_event_journal_cursor_and_events_survive_combat_state_serialization(self) -> None:
        from engine.combat import CombatState, record_combat_event
        state = CombatState()
        record_combat_event(state, "The mage casts Fire Bolt.")
        state.journaled_event_count = 1
        restored = CombatState.model_validate_json(state.model_dump_json())
        self.assertEqual(restored.mechanical_events, ["The mage casts Fire Bolt."])
        self.assertEqual(restored.journaled_event_count, 1)



class ConcentrationDurationExpiryTests(unittest.TestCase):
    def test_spell_duration_expiry_ends_concentration_and_linked_effects(self) -> None:
        from engine.character import Ability
        from engine.combat import CombatState, advance_turn, resolve_spell
        from engine.conditions import ActiveCondition, ConditionType
        from engine.spells import (
            CastingTime, Spell, SpellRange, SpellSchool, SpellcasterState,
        )

        caster, _ = make_combatant("Mage", CombatSide.PLAYER)
        target, _ = make_combatant("Target", CombatSide.ENEMY)
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["One Round Bind"],
        )
        spell = Spell(
            name="One Round Bind",
            level=0,
            school=SpellSchool.ENCHANTMENT,
            casting_time=CastingTime.ACTION,
            spell_range=SpellRange.FEET_30,
            concentration=True,
            duration_rounds=1,
            condition_applied=ConditionType.RESTRAINED.value,
        )
        state = CombatState(
            combatants=[caster, target],
            current_turn_index=0,
            round_number=1,
        )
        resolve_spell(caster, spell, target, state=state)
        self.assertEqual(caster.spellcaster.concentration_spell, "One Round Bind")
        self.assertTrue(any(
            condition.condition_type == ConditionType.RESTRAINED
            for condition in target.conditions
        ))

        advance_turn(state)  # Target's turn: full duration remains.
        self.assertEqual(caster.spellcaster.concentration_spell, "One Round Bind")
        self.assertTrue(any(
            condition.condition_type == ConditionType.RESTRAINED
            for condition in target.conditions
        ))
        advance_turn(state)  # Caster's next turn: duration expires.
        self.assertIsNone(caster.spellcaster.concentration_spell)
        self.assertFalse(any(
            condition.condition_type == ConditionType.CONCENTRATING
            for condition in caster.conditions
        ))
        self.assertFalse(any(
            condition.condition_type == ConditionType.RESTRAINED
            for condition in target.conditions
        ))


class PersistentVKCombatKeyboardTests(unittest.TestCase):
    def test_active_combat_keyboard_always_shows_action_controls_and_targets(self) -> None:
        import json
        import main
        from engine.combat import CombatState

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        goblin, _ = make_combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[hero, goblin], current_turn_index=0)
        with patch("main._campaign_bound_for_peer", return_value=True), \
                patch("main.vk_combat._combat_state", return_value=(None, None, state)):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        buttons = [
            button for row in keyboard["buttons"] for button in row
        ]
        payloads = [
            json.loads(button["action"]["payload"])
            for button in buttons
        ]
        self.assertIn("/бой защита", [p.get("command") for p in payloads])
        self.assertIn("/бой пропустить", [p.get("command") for p in payloads])
        self.assertIn("/бой заклинания", [p.get("command") for p in payloads])
        attack_payload = next(
            p for p in payloads
            if p.get("action") == "combat_attack"
        )
        self.assertEqual(attack_payload["target"], "Goblin")
        with patch("main._campaign_bound_for_peer", return_value=True), \
                patch("main.vk_combat._combat_state", return_value=(None, None, state)):
            self.assertEqual(
                main.menu_command_from_message(
                    {"payload": attack_payload}, 123
                ),
                "/бой атака Goblin",
            )

    def test_combat_keyboard_hides_attack_when_action_is_spent(self) -> None:
        import json
        import main
        from engine.combat import CombatState

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        goblin, _ = make_combatant("Goblin", CombatSide.ENEMY)
        hero.action_budget.action_used = True
        state = CombatState(combatants=[hero, goblin], current_turn_index=0)
        with patch("main._campaign_bound_for_peer", return_value=True), \
                patch("main.vk_combat._combat_state", return_value=(None, None, state)):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        payloads = [
            json.loads(button["action"]["payload"])
            for row in keyboard["buttons"] for button in row
        ]
        self.assertFalse(any(p.get("action") == "combat_attack" for p in payloads))
        self.assertNotIn("/бой защита", [p.get("command") for p in payloads])
        self.assertIn("/бой пропустить", [p.get("command") for p in payloads])

    def test_digital_roll_keyboard_keeps_combat_controls_visible(self) -> None:
        import json
        import main
        from engine.combat import CombatState

        hero, _ = make_combatant("Hero", CombatSide.PLAYER)
        goblin, _ = make_combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[hero, goblin], current_turn_index=0)
        with patch("main._campaign_bound_for_peer", return_value=True), \
                patch("main.vk_combat._combat_state", return_value=(None, None, state)):
            keyboard = main.make_digital_roll_keyboard(
                "attack",
                {"attacker": "Hero", "target": "Goblin", "weapon": "Longsword"},
                peer_id=123,
            )
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("🎲 Автобросок атаки", labels)
        self.assertIn("🛡 Защита", labels)
        self.assertIn("⚔️ Goblin", labels)


class DeathSavingThrowRulesTests(unittest.TestCase):
    def _downed_character(self, successes=0, failures=0):
        from engine.combat import DeathSaves
        from engine.conditions import ActiveCondition, ConditionType
        hero, _ = make_combatant("Downed Hero", CombatSide.PLAYER)
        hero.character.hp = 0
        hero.death_saves = DeathSaves(successes=successes, failures=failures)
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.UNCONSCIOUS, source="damage"
        ))
        return hero

    def _roll(self, raw, outcome):
        return SimpleNamespace(rolls=[raw], outcome=outcome)

    def test_natural_one_causes_two_death_save_failures(self) -> None:
        from engine.combat import resolve_death_save
        from engine.dice import RollOutcome
        hero = self._downed_character(failures=1)
        with patch("engine.combat.roll_check", return_value=self._roll(1, RollOutcome.CRITICAL_FAILURE)):
            result = resolve_death_save(hero)
        self.assertEqual(hero.death_saves.failures, 3)
        self.assertFalse(hero.is_alive)
        self.assertTrue(result.died)
        self.assertEqual(result.total_failures, 3)

    def test_natural_twenty_revives_at_one_hp_and_resets_saves(self) -> None:
        from engine.combat import DeathSaves, resolve_death_save
        from engine.conditions import ConditionType
        from engine.dice import RollOutcome
        hero = self._downed_character(successes=2, failures=2)
        with patch("engine.combat.roll_check", return_value=self._roll(20, RollOutcome.CRITICAL_SUCCESS)):
            result = resolve_death_save(hero)
        self.assertEqual(hero.character.hp, 1)
        self.assertEqual(hero.death_saves, DeathSaves())
        self.assertFalse(any(
            condition.condition_type == ConditionType.UNCONSCIOUS
            for condition in hero.conditions
        ))
        self.assertTrue(result.revived)
        self.assertTrue(hero.is_alive)

    def test_third_success_stabilizes_without_reviving(self) -> None:
        from engine.combat import resolve_death_save
        from engine.dice import RollOutcome
        hero = self._downed_character(successes=2)
        with patch("engine.combat.roll_check", return_value=self._roll(10, RollOutcome.SUCCESS)):
            result = resolve_death_save(hero)
        self.assertEqual(hero.character.hp, 0)
        self.assertEqual(hero.death_saves.successes, 3)
        self.assertTrue(result.stabilized)
        self.assertTrue(hero.is_alive)

    def test_third_failure_kills_and_clears_concentration_effects(self) -> None:
        from engine.character import Ability
        from engine.combat import CombatState, resolve_death_save
        from engine.conditions import ActiveCondition, ConditionType
        from engine.dice import RollOutcome
        from engine.spells import SpellcasterState

        hero = self._downed_character(failures=2)
        enemy, _ = make_combatant("Goblin", CombatSide.ENEMY)
        hero.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Hold Person"],
            concentration_spell="Hold Person",
        )
        hero.conditions.append(ActiveCondition(
            condition_type=ConditionType.CONCENTRATING,
            source="Hold Person",
        ))
        enemy.conditions.append(ActiveCondition(
            condition_type=ConditionType.PARALYZED,
            source="Hold Person",
            concentration_owner=hero.name,
            concentration_spell="Hold Person",
        ))
        state = CombatState(combatants=[hero, enemy], current_turn_index=0)
        with patch("engine.combat.roll_check", return_value=self._roll(5, RollOutcome.FAILURE)):
            result = resolve_death_save(hero, state)
        self.assertTrue(result.died)
        self.assertFalse(hero.is_alive)
        self.assertIsNone(hero.spellcaster.concentration_spell)
        self.assertFalse(any(
            condition.condition_type == ConditionType.PARALYZED
            for condition in enemy.conditions
        ))

    def test_advance_turn_rolls_down_character_save_and_natural_twenty_restores_turn(self) -> None:
        from engine.combat import CombatState, advance_turn
        from engine.dice import RollOutcome
        hero = self._downed_character()
        enemy, _ = make_combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(
            combatants=[enemy, hero],
            current_turn_index=0,
            round_number=1,
        )
        with patch("engine.combat.roll_check", return_value=self._roll(20, RollOutcome.CRITICAL_SUCCESS)):
            advance_turn(state)
        self.assertEqual(state.current_turn_index, 1)
        self.assertEqual(hero.character.hp, 1)
        self.assertEqual(len(state.pending_death_saves), 1)
        self.assertTrue(state.pending_death_saves[0].revived)


class SpellDurationCatalogTests(unittest.TestCase):
    def test_one_hour_spells_use_six_hundred_combat_rounds(self) -> None:
        from engine.spells import SPELL_CATALOG

        # Combat durations are tracked in six-second rounds: one hour is 600 rounds.
        self.assertEqual(SPELL_CATALOG["Light"].duration_rounds, 600)
        self.assertEqual(SPELL_CATALOG["Hunter's Mark"].duration_rounds, 600)

    def test_one_minute_spells_remain_ten_combat_rounds(self) -> None:
        from engine.spells import SPELL_CATALOG

        self.assertEqual(SPELL_CATALOG["Guidance"].duration_rounds, 10)
        self.assertEqual(SPELL_CATALOG["Bless"].duration_rounds, 10)
        self.assertEqual(SPELL_CATALOG["Hold Person"].duration_rounds, 10)
