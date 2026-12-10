"""Class-resource automation: Sneak Attack, Rage, Second Wind (2024).

Engine-level rules plus the VK adapter surface (builder features,
/бой ярость, /бой дыхание physical-roll flow).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import vk_combat
from engine.character import (
    Ability,
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
)
from engine.character.classes import CLASS_FEATURES, CLASS_HIT_DIE, CLASS_SAVING_THROWS
from engine.combat import (
    CombatSide,
    CombatState,
    Combatant,
    activate_rage,
    advance_turn,
    apply_damage,
    end_rage,
    grid_distance_feet,
    resolve_attack,
    resolve_attack_with_rolls,
    resolve_spell,
    sneak_attack_applies,
    sneak_attack_dice,
    start_combat,
    use_second_wind,
)
from engine.inventory import (
    DamageType,
    EquipmentSlot,
    Weapon,
    WeaponCategory,
    WeaponProperty,
    add_item,
    create_inventory,
    default_weapon_for_class,
    equip_item,
)
from engine.spells import SPELL_CATALOG, SpellcasterState


def make_combatant(name, char_class=CharacterClass.FIGHTER, level=1, hp=20):
    pb = 2 if level <= 4 else 3 if level <= 8 else 4
    character = Character(
        name=name,
        race=Race.HUMAN,
        char_class=char_class,
        level=level,
        ability_scores=AbilityScores(STR=16, DEX=14, CON=14, INT=10, WIS=10, CHA=10),
        hp=hp,
        max_hp=max(hp, 20),
        ac=13,
        speed=30,
        proficiency_bonus=pb,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die=CLASS_HIT_DIE[char_class],
        size=Size.MEDIUM,
        features=[
            f.model_copy(deep=True)
            for f in CLASS_FEATURES.get(char_class, [])
            if f.level_requirement <= level
        ],
    )
    inventory = create_inventory()
    weapon = default_weapon_for_class(char_class)
    add_item(inventory, weapon)
    equip_item(inventory, weapon.name, EquipmentSlot.MAIN_HAND)
    return (
        Combatant(
            name=name, side=CombatSide.PLAYER, character=character, inventory=inventory
        ),
        weapon,
    )


def finesse_dagger():
    return Weapon(
        name="Dagger",
        damage_dice="1d4",
        damage_type=DamageType.PIERCING,
        weapon_category=WeaponCategory.SIMPLE_MELEE,
        properties=[WeaponProperty.FINESSE],
        weight=1,
    )


class SneakAttackTests(unittest.TestCase):
    def setUp(self):
        self.rogue, _ = make_combatant("Rogue", CharacterClass.ROGUE, level=3)
        # make_combatant signature: (name, side, ...) — fix side below.
        self.rogue.side = CombatSide.PLAYER
        self.ally, _ = make_combatant("Ally", CharacterClass.FIGHTER)
        self.ally.side = CombatSide.PLAYER
        self.goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        self.goblin.side = CombatSide.ENEMY
        self.dagger = finesse_dagger()
        self.state = start_combat([self.rogue, self.ally, self.goblin])

    def test_sneak_dice_scale_with_rogue_level(self):
        self.assertEqual(sneak_attack_dice(self.rogue.character), "2d6")
        self.assertEqual(sneak_attack_dice(self.rogue.character, critical=True), "4d6")
        self.rogue.character.level = 1
        self.assertEqual(sneak_attack_dice(self.rogue.character), "1d6")
        self.rogue.character.level = 19
        self.assertEqual(sneak_attack_dice(self.rogue.character), "10d6")

    def test_sneak_applies_with_advantage_and_only_once_per_turn(self):
        result = resolve_attack_with_rolls(
            self.rogue, self.goblin, self.dagger, [15, 10],
            damage_roll_total=5, advantage=True, state=self.state,
            include_sneak_attack=True,
        )
        self.assertTrue(result.sneak_attack_applied)
        self.assertTrue(self.rogue.action_budget.sneak_attack_used)
        with self.assertRaises(ValueError):
            resolve_attack_with_rolls(
                self.rogue, self.goblin, self.dagger, [15, 10],
                damage_roll_total=5, advantage=True, state=self.state,
                include_sneak_attack=True,
            )

    def test_sneak_applies_with_engaged_ally_without_advantage(self):
        self.assertTrue(
            sneak_attack_applies(self.state, self.rogue, self.goblin, self.dagger)
        )
        result = resolve_attack_with_rolls(
            self.rogue, self.goblin, self.dagger, [15],
            damage_roll_total=4, state=self.state, include_sneak_attack=True,
        )
        self.assertTrue(result.sneak_attack_applied)

    def test_sneak_blocked_by_disadvantage(self):
        with self.assertRaises(ValueError):
            resolve_attack_with_rolls(
                self.rogue, self.goblin, self.dagger, [15, 10],
                damage_roll_total=5, disadvantage=True, state=self.state,
                include_sneak_attack=True,
            )

    def test_sneak_not_available_for_non_finesse_melee_weapon(self):
        longsword = default_weapon_for_class(CharacterClass.FIGHTER)
        self.assertFalse(
            sneak_attack_applies(
                self.state, self.rogue, self.goblin, longsword, advantage=True
            )
        )

    def test_sneak_used_flag_resets_on_rogues_next_turn(self):
        self.rogue.action_budget.sneak_attack_used = True
        self.state.current_turn_index = self.state.combatants.index(self.rogue)
        for _ in range(6):
            advance_turn(self.state)
            if self.state.combatants[self.state.current_turn_index] is self.rogue:
                break
        self.assertFalse(self.rogue.action_budget.sneak_attack_used)


class RageTests(unittest.TestCase):
    def setUp(self):
        self.barb, self.weapon = make_combatant(
            "Barb", CharacterClass.BARBARIAN, level=1
        )
        self.barb.side = CombatSide.PLAYER
        self.goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        self.goblin.side = CombatSide.ENEMY
        self.state = start_combat([self.barb, self.goblin])

    def test_rage_adds_melee_damage_and_physical_resistance_only(self):
        activate_rage(self.barb)
        result = resolve_attack_with_rolls(
            self.barb, self.goblin, self.weapon, [15],
            damage_roll_total=4, state=self.state,
        )
        self.assertEqual(result.rage_damage, 2)
        self.assertEqual(result.damage, 9)  # 4 dice + 3 STR + 2 rage

        self.barb.character.hp = 20
        apply_damage(self.barb, 10, damage_type=DamageType.SLASHING)
        self.assertEqual(self.barb.character.hp, 15)
        apply_damage(self.barb, 10, damage_type=DamageType.FIRE)
        self.assertEqual(self.barb.character.hp, 5)

    def test_rage_resistance_does_not_stack_with_racial_resistance(self):
        from engine.character import Feature, FeatureSource, MechanicalEffect

        self.barb.character.features.append(Feature(
            name="Slashing resistance",
            source=FeatureSource.RACE,
            source_name="Test",
            description="Test",
            effects=[MechanicalEffect(effect_type="damage_resistance", value=["Slashing"])],
        ))
        activate_rage(self.barb)
        apply_damage(self.barb, 10, damage_type=DamageType.SLASHING)
        self.assertEqual(self.barb.character.hp, 15)

    def test_rage_uses_are_limited_to_proficiency_bonus(self):
        for _ in range(2):  # PB = 2 at level 1
            activate_rage(self.barb)
            end_rage(self.barb)
            self.barb.action_budget.reset_for_new_turn(self.barb.character.speed)
        with self.assertRaises(ValueError):
            activate_rage(self.barb)

    def test_rage_ends_at_turn_end_without_attack_or_damage(self):
        self.barb.raging = True
        state = CombatState(
            combatants=[self.barb, self.goblin], current_turn_index=0
        )
        advance_turn(state)
        self.assertFalse(self.barb.raging)

    def test_rage_persists_when_attacking_and_resets_flags(self):
        self.barb.raging = True
        self.barb.rage_attacked_this_turn = True
        state = CombatState(
            combatants=[self.barb, self.goblin], current_turn_index=0
        )
        advance_turn(state)
        self.assertTrue(self.barb.raging)
        self.assertFalse(self.barb.rage_attacked_this_turn)
        state.current_turn_index = 0
        advance_turn(state)
        self.assertFalse(self.barb.raging)

    def test_raging_caster_cannot_cast_spells(self):
        self.barb.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fire Bolt"],
            spell_slots_max={1: 2},
            spell_slots_remaining={1: 2},
        )
        self.barb.raging = True
        with self.assertRaises(ValueError):
            resolve_spell(
                self.barb, SPELL_CATALOG["Fire Bolt"], self.goblin, state=self.state
            )
        self.assertEqual(self.barb.spellcaster.spell_slots_remaining[1], 2)


class SecondWindTests(unittest.TestCase):
    def setUp(self):
        self.fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=2)
        self.fighter.side = CombatSide.PLAYER
        self.fighter.character.hp = 5

    def test_second_wind_heals_roll_plus_level_and_spends_bonus_action(self):
        healed = use_second_wind(self.fighter, 7)
        self.assertEqual(healed, 9)  # 7 + level 2
        self.assertEqual(self.fighter.character.hp, 14)
        self.assertTrue(self.fighter.action_budget.bonus_action_used)
        with self.assertRaises(ValueError):
            use_second_wind(self.fighter, 7)

    def test_second_wind_healing_is_capped_at_max_hp(self):
        self.fighter.character.hp = 19
        healed = use_second_wind(self.fighter, 10)
        self.assertEqual(healed, 1)
        self.assertEqual(self.fighter.character.hp, 20)

    def test_second_wind_uses_are_limited_and_bad_roll_is_free(self):
        with self.assertRaises(ValueError):
            use_second_wind(self.fighter, 11)
        self.assertFalse(self.fighter.action_budget.bonus_action_used)
        for _ in range(2):  # PB = 2
            use_second_wind(self.fighter, 5)
            self.fighter.action_budget.reset_for_new_turn(self.fighter.character.speed)
            self.fighter.character.hp = 5
        with self.assertRaises(ValueError):
            use_second_wind(self.fighter, 5)

    def test_second_wind_rejected_at_zero_hp(self):
        self.fighter.character.hp = 0
        with self.assertRaises(ValueError):
            use_second_wind(self.fighter, 5)


class VkClassFeatureTests(unittest.TestCase):
    def _member(self, char_class, level="1"):
        return {
            "id": 7,
            "user_id": 42,
            "name": "Герой",
            "data": {
                "race": "human",
                "class": char_class,
                "level": level,
                "strength": "16",
                "dexterity": "14",
                "constitution": "14",
                "intelligence": "10",
                "wisdom": "10",
                "charisma": "10",
                "hp": "20",
                "max_hp": "20",
                "armor_class": "15",
            },
        }

    def _build(self, char_class, level="1"):
        with patch.object(
            vk_combat.characters, "get_game_state",
            return_value={"current_hp": 20, "max_hp": 20},
        ), patch.object(vk_combat.characters, "update_character_data"):
            character, _, _, _ = vk_combat._build_player_character(
                self._member(char_class, level)
            )
        return character

    def test_builder_grants_class_features(self):
        rogue = self._build("rogue", "3")
        self.assertIn("Sneak Attack", [f.name for f in rogue.features])
        fighter = self._build("fighter")
        self.assertIn("Second Wind", [f.name for f in fighter.features])
        barbarian = self._build("barbarian")
        self.assertIn("Rage", [f.name for f in barbarian.features])

    def _vk_actor(self, char_class):
        actor, _ = make_combatant("Герой", char_class)
        actor.side = CombatSide.PLAYER
        enemy, _ = make_combatant("Гоблин", CharacterClass.FIGHTER)
        enemy.side = CombatSide.ENEMY
        state = CombatState(combatants=[actor, enemy], current_turn_index=0)
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-test"),
        )
        return actor, state, session

    def test_rage_command_activates_without_ending_turn(self):
        actor, state, session = self._vk_actor(CharacterClass.BARBARIAN)
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ), patch.object(vk_combat, "_persist"):
            text = vk_combat.rage_turn(1, 2)
        self.assertTrue(actor.raging)
        self.assertTrue(actor.action_budget.bonus_action_used)
        self.assertFalse(actor.action_budget.action_used)
        self.assertIn("ярость", text.casefold())

    def test_sneak_attack_vk_two_stage_physical_roll_flow(self):
        rogue, weapon = make_combatant("Rogue", CharacterClass.ROGUE, level=3)
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER)
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        state = CombatState(
            combatants=[rogue, ally, goblin], current_turn_index=0
        )
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-test"),
        )
        attack_pending = (
            2,
            "attack",
            {
                "attacker": "Rogue",
                "target": "Goblin",
                "weapon": weapon.name,
                "needs_two_rolls": False,
                "_campaign_id": "campaign-test",
                "_combat_id": state.combat_id,
            },
        )
        with patch.object(vk_combat, "_get_pending", return_value=attack_pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(
            vk_combat, "_require_current_player", return_value=rogue
        ), patch.object(vk_combat, "_set_pending") as set_pending:
            answer = vk_combat.process_attack_roll(1, 2, [15])
        self.assertIn("Скрытая атака 2d6", answer)
        damage_payload = set_pending.call_args.args[3]
        self.assertTrue(damage_payload["include_sneak_attack"])
        self.assertEqual(damage_payload["sneak_damage_expr"], "2d6")

        damage_pending = (2, "damage", damage_payload)
        with patch.object(vk_combat, "_get_pending", return_value=damage_pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(
            vk_combat, "_require_current_player", return_value=rogue
        ), patch.object(vk_combat, "_clear_pending"), patch.object(
            vk_combat, "_finish_player_turn", side_effect=lambda *a: a[-1]
        ):
            final = vk_combat.process_damage_roll(1, 2, 6)
        self.assertIn("Скрытая атака", final)
        # Combined roll 6 (weapon 1d6 + sneak 2d6) + STR 3 = 9 damage.
        self.assertEqual(goblin.character.hp, 11)

    def test_second_wind_physical_roll_flow(self):
        actor, state, session = self._vk_actor(CharacterClass.FIGHTER)
        actor.character.hp = 5
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = str(Path(temp.name) / "campaign.db")
        with patch.object(vk_combat, "DB_PATH", db_path), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ), patch.object(vk_combat, "_persist"):
            prompt = vk_combat.second_wind(1, 2)
            self.assertIn("1d10", prompt)
            pending = vk_combat._get_pending(1)
            self.assertEqual(pending[1], "second_wind_roll")
            text = vk_combat.process_damage_roll(1, 2, 6)
            self.assertIsNone(vk_combat._get_pending(1))
        self.assertEqual(actor.character.hp, 12)  # 5 + 6 roll + 1 level
        self.assertIn("12/20", text)


class ReadyActionTests(unittest.TestCase):
    def _setup(self):
        rogue, weapon = make_combatant("Rogue", CharacterClass.ROGUE, level=3)
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER)
        goblin, gob_weapon = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        state = start_combat([rogue, ally, goblin])
        return rogue, ally, goblin, weapon, gob_weapon, state

    def test_attack_me_trigger_queues_on_enemy_attack(self):
        rogue, ally, goblin, weapon, gob_weapon, state = self._setup()
        rogue.ready_attack_trigger = "attack_me"
        resolve_attack_with_rolls(
            goblin, rogue, gob_weapon, [15], damage_roll_total=3, state=state
        )
        self.assertEqual(len(state.pending_ready_actions), 1)
        event = state.pending_ready_actions[0]
        self.assertEqual(event.actor_name, "Rogue")
        self.assertEqual(event.target_name, "Goblin")
        # A second attack does not duplicate the queue entry.
        resolve_attack_with_rolls(
            goblin, rogue, gob_weapon, [15], damage_roll_total=3, state=state
        )
        self.assertEqual(len(state.pending_ready_actions), 1)

    def test_attack_any_trigger_queues_on_attack_against_ally(self):
        rogue, ally, goblin, weapon, gob_weapon, state = self._setup()
        rogue.ready_attack_trigger = "attack_any"
        resolve_attack_with_rolls(
            goblin, ally, gob_weapon, [15], damage_roll_total=3, state=state
        )
        self.assertEqual(len(state.pending_ready_actions), 1)
        self.assertEqual(state.pending_ready_actions[0].actor_name, "Rogue")

    def test_cast_trigger_queues_on_enemy_cast(self):
        rogue, ally, goblin, weapon, gob_weapon, state = self._setup()
        rogue.ready_attack_trigger = "cast"
        goblin.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fireball"],
            spell_slots_max={3: 1},
            spell_slots_remaining={3: 1},
        )
        resolve_spell(goblin, SPELL_CATALOG["Fireball"], ally, slot_level=3, state=state)
        self.assertEqual(len(state.pending_ready_actions), 1)
        self.assertEqual(state.pending_ready_actions[0].kind, "cast")

    def test_ready_expires_at_rogues_next_turn(self):
        rogue, ally, goblin, weapon, gob_weapon, state = self._setup()
        rogue.ready_attack_trigger = "attack_me"
        state.current_turn_index = state.combatants.index(rogue)
        for _ in range(6):
            advance_turn(state)
            if state.combatants[state.current_turn_index] is rogue:
                break
        self.assertIsNone(rogue.ready_attack_trigger)

    def test_vk_ready_turn_and_drain_executes_attack(self):
        from engine.combat import ReadyTriggerEvent
        from engine.dice import RollOutcome

        rogue, ally, goblin, weapon, gob_weapon, state = self._setup()
        goblin.character.ac = 1
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-test"),
        )
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=rogue
        ), patch.object(vk_combat, "_persist"):
            text = vk_combat.ready_turn(1, 2, "attack_me")
        self.assertIn("готовится атаковать", text)
        self.assertTrue(rogue.action_budget.action_used)
        self.assertEqual(rogue.ready_attack_trigger, "attack_me")

        state.pending_ready_actions.append(
            ReadyTriggerEvent(actor_name="Rogue", target_name="Goblin", kind="attack")
        )
        hp_before = goblin.character.hp
        crit = SimpleNamespace(total=20, rolls=[20], outcome=RollOutcome.CRITICAL_SUCCESS)
        with patch("engine.combat.roll_check", return_value=crit):
            messages = vk_combat._drain_ready_actions(session, state)
        self.assertEqual(len(messages), 1)
        self.assertIn("Готовое действие", messages[0])
        self.assertLess(goblin.character.hp, hp_before)
        self.assertIsNone(rogue.ready_attack_trigger)
        self.assertEqual(state.pending_ready_actions, [])


class CounterspellTests(unittest.TestCase):
    def _setup(self, reactor_zone=None, caster_zone=None):
        from engine.conditions import ActiveCondition, ConditionType

        caster, _ = make_combatant("Вражеский маг", CharacterClass.WIZARD, level=5)
        caster.side = CombatSide.ENEMY
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fireball"],
            spell_slots_max={3: 2, 4: 2},
            spell_slots_remaining={3: 2, 4: 2},
        )
        reactor, _ = make_combatant("Маг партии", CharacterClass.WIZARD, level=5)
        reactor.side = CombatSide.PLAYER
        reactor.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Counterspell"],
            spell_slots_max={3: 1},
            spell_slots_remaining={3: 1},
        )
        reactor.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.COUNTERSPELL_READY, source="counterspell"
            )
        )
        target, _ = make_combatant("Жертва", CharacterClass.FIGHTER)
        target.side = CombatSide.PLAYER
        reactor.current_zone = reactor_zone
        caster.current_zone = caster_zone
        state = CombatState(
            combatants=[caster, reactor, target], current_turn_index=0
        )
        return caster, reactor, target, state

    def test_level3_spell_is_negated_without_consuming_caster_slot(self):
        caster, reactor, target, state = self._setup()
        hp_before = target.character.hp
        result = resolve_spell(
            caster, SPELL_CATALOG["Fireball"], target, slot_level=3, state=state
        )
        self.assertTrue(result.negated_by_counterspell)
        self.assertEqual(result.counterspelled_by, "Маг партии")
        self.assertEqual(caster.spellcaster.spell_slots_remaining[3], 2)
        self.assertEqual(target.character.hp, hp_before)
        self.assertFalse(
            any(
                c.condition_type.value == "Counterspell Ready"
                for c in reactor.conditions
            )
        )

    def test_high_level_spell_requires_reactor_check(self):
        big_fireball = SPELL_CATALOG["Fireball"].model_copy(update={"level": 4})
        caster, reactor, target, state = self._setup()
        with patch(
            "engine.combat.roll_check", return_value=SimpleNamespace(total=30)
        ):
            result = resolve_spell(
                caster, big_fireball, target, slot_level=4, state=state
            )
        self.assertTrue(result.negated_by_counterspell)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[4], 2)

        caster, reactor, target, state = self._setup()
        hp_before = target.character.hp
        from engine.dice import roll_check as real_roll_check

        calls = {"n": 0}

        def fail_first_check(expr, dc):
            calls["n"] += 1
            return SimpleNamespace(total=1) if calls["n"] == 1 else real_roll_check(expr, dc)

        with patch("engine.combat.roll_check", side_effect=fail_first_check):
            result = resolve_spell(
                caster, big_fireball, target, slot_level=4, state=state
            )
        self.assertFalse(result.negated_by_counterspell)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[4], 1)
        # Spell proceeded (target may save for half, but slot is spent).
        self.assertLessEqual(target.character.hp, hp_before)

    def test_out_of_range_reactor_does_not_trigger(self):
        caster, reactor, target, state = self._setup(
            reactor_zone="Зона Б", caster_zone="Зона А"
        )
        hp_before = target.character.hp
        result = resolve_spell(
            caster, SPELL_CATALOG["Fireball"], target, slot_level=3, state=state
        )
        self.assertFalse(result.negated_by_counterspell)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[3], 1)
        self.assertLessEqual(target.character.hp, hp_before)
        self.assertTrue(
            any(
                c.condition_type.value == "Counterspell Ready"
                for c in reactor.conditions
            )
        )

    def test_counterspell_declaration_spends_level3_slot(self):
        actor, _ = make_combatant("Маг партии", CharacterClass.WIZARD, level=5)
        actor.side = CombatSide.PLAYER
        actor.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Counterspell"],
            spell_slots_max={2: 1, 3: 1},
            spell_slots_remaining={2: 1, 3: 1},
        )
        enemy, _ = make_combatant("Гоблин", CharacterClass.FIGHTER)
        enemy.side = CombatSide.ENEMY
        state = CombatState(combatants=[actor, enemy], current_turn_index=0)
        session = SimpleNamespace(combat_state=state)
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ), patch.object(vk_combat, "_persist"):
            text = vk_combat.counterspell_reaction(1, 2)
            with self.assertRaises(ValueError):
                vk_combat.counterspell_reaction(1, 2)
        self.assertIn("Counterspell", text)
        self.assertEqual(actor.spellcaster.spell_slots_remaining, {2: 1, 3: 0})
        self.assertTrue(
            any(c.condition_type.value == "Counterspell Ready" for c in actor.conditions)
        )


class BardicInspirationTests(unittest.TestCase):
    def _bard(self, level=1):
        bard, _ = make_combatant("Бард", CharacterClass.BARD, level=level)
        bard.side = CombatSide.PLAYER
        return bard

    def test_grant_consumes_bonus_action_and_cha_limited_uses(self):
        from engine.combat import grant_bardic_inspiration

        bard = self._bard()
        bard.character.ability_scores.CHA = 14  # +2 uses per long rest
        allies = []
        for idx in range(3):
            ally, _ = make_combatant(f"Союзник{idx}", CharacterClass.FIGHTER)
            ally.side = CombatSide.PLAYER
            allies.append(ally)
        die = grant_bardic_inspiration(bard, allies[0])
        self.assertEqual(die, "1d6")
        self.assertTrue(bard.action_budget.bonus_action_used)
        bard.action_budget.reset_for_new_turn(bard.character.speed)
        grant_bardic_inspiration(bard, allies[1])  # CHA 14 -> +2 uses
        bard.action_budget.reset_for_new_turn(bard.character.speed)
        with self.assertRaises(ValueError):
            grant_bardic_inspiration(bard, allies[2])

    def test_dice_scaling_by_bard_level(self):
        from engine.combat import bardic_inspiration_dice

        bard = self._bard(level=1)
        for level, expected in [(1, "1d6"), (5, "1d8"), (10, "1d10"), (15, "1d12")]:
            bard.character.level = level
            self.assertEqual(bardic_inspiration_dice(bard.character), expected)

    def test_physical_attack_bardic_roll_turns_miss_into_hit(self):
        from engine.conditions import ActiveCondition, ConditionType

        fighter, weapon = make_combatant("Fighter", CharacterClass.FIGHTER)
        fighter.side = CombatSide.PLAYER
        fighter.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.BARDIC_INSPIRATION,
                source="bardic_inspiration:1d6",
            )
        )
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        goblin.character.ac = 20
        with self.assertRaises(ValueError):
            resolve_attack_with_rolls(
                fighter, goblin, weapon, [13], bardic_roll_total=7
            )
        result = resolve_attack_with_rolls(
            fighter, goblin, weapon, [13],
            damage_roll_total=3, bardic_roll_total=4,
        )
        self.assertTrue(result.hit)
        self.assertEqual(result.bardic_die, 4)
        self.assertEqual(result.attack_total, 22)
        self.assertFalse(
            any(c.condition_type == ConditionType.BARDIC_INSPIRATION for c in fighter.conditions)
        )

    def test_saving_throw_spends_inspiration(self):
        from engine.conditions import ActiveCondition, ConditionType

        caster, _ = make_combatant("Вражеский маг", CharacterClass.WIZARD, level=5)
        caster.side = CombatSide.ENEMY
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fireball"],
            spell_slots_max={3: 1},
            spell_slots_remaining={3: 1},
        )
        target, _ = make_combatant("Жертва", CharacterClass.FIGHTER)
        target.side = CombatSide.PLAYER
        target.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.BARDIC_INSPIRATION,
                source="bardic_inspiration:1d6",
            )
        )
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        with patch(
            "engine.combat.roll_check",
            return_value=SimpleNamespace(total=5, outcome=None),
        ), patch(
            "engine.combat.roll", return_value=SimpleNamespace(total=6)
        ):
            result = resolve_spell(
                caster, SPELL_CATALOG["Fireball"], target, slot_level=3, state=state
            )
        self.assertFalse(result.target_failed_save)
        self.assertFalse(
            any(c.condition_type == ConditionType.BARDIC_INSPIRATION for c in target.conditions)
        )

    def test_vk_bardic_rescue_roll_flow(self):
        from engine.conditions import ActiveCondition, ConditionType

        fighter, weapon = make_combatant("Fighter", CharacterClass.FIGHTER)
        fighter.side = CombatSide.PLAYER
        fighter.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.BARDIC_INSPIRATION,
                source="bardic_inspiration:1d6",
            )
        )
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        goblin.character.ac = 20
        state = CombatState(combatants=[fighter, goblin], current_turn_index=0)
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-test"),
        )
        base_payload = {
            "attacker": "Fighter",
            "target": "Goblin",
            "weapon": weapon.name,
            "needs_two_rolls": False,
            "_campaign_id": "campaign-test",
            "_combat_id": state.combat_id,
        }
        attack_pending = (2, "attack", dict(base_payload))
        with patch.object(vk_combat, "_get_pending", return_value=attack_pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(
            vk_combat, "_require_current_player", return_value=fighter
        ), patch.object(vk_combat, "_set_pending") as set_pending:
            prompt = vk_combat.process_attack_roll(1, 2, [13])
        self.assertIn("Bardic Inspiration", prompt)
        self.assertEqual(set_pending.call_args.args[2], "bardic_inspiration")

        bardic_pending = (
            2,
            "bardic_inspiration",
            {**base_payload, "attack_rolls": [13]},
        )
        with patch.object(vk_combat, "_get_pending", return_value=bardic_pending), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(
            vk_combat, "_require_current_player", return_value=fighter
        ), patch.object(vk_combat, "_set_pending") as set_pending2:
            answer = vk_combat.process_bardic_roll(1, 2, 4)
        self.assertIn("Попадание", answer)
        self.assertEqual(set_pending2.call_args.args[2], "damage")
        self.assertEqual(set_pending2.call_args.args[3]["attack_total"], 22)


class LayOnHandsAndSurgeTests(unittest.TestCase):
    def _paladin(self, level=2):
        paladin, _ = make_combatant("Паладин", CharacterClass.PALADIN, level=level)
        paladin.side = CombatSide.PLAYER
        return paladin

    def test_lay_on_hands_heals_and_consumes_action_and_pool(self):
        from engine.combat import lay_on_hands_remaining, use_lay_on_hands

        paladin = self._paladin(level=2)  # pool 10
        ally, _ = make_combatant("Союзник", CharacterClass.FIGHTER)
        ally.side = CombatSide.PLAYER
        ally.character.hp = 5
        healed = use_lay_on_hands(paladin, ally, 4)
        self.assertEqual(healed, 4)
        self.assertEqual(ally.character.hp, 9)
        self.assertTrue(paladin.action_budget.action_used)
        self.assertEqual(lay_on_hands_remaining(paladin), 6)

    def test_lay_on_hands_overspend_rejected_without_spending_action(self):
        from engine.combat import use_lay_on_hands

        paladin = self._paladin(level=1)  # pool 5
        ally, _ = make_combatant("Союзник", CharacterClass.FIGHTER)
        ally.side = CombatSide.PLAYER
        ally.character.hp = 5
        with self.assertRaises(ValueError):
            use_lay_on_hands(paladin, ally, 6)
        self.assertFalse(paladin.action_budget.action_used)
        self.assertEqual(ally.character.hp, 5)

    def test_lay_on_hands_revives_from_zero_hp(self):
        from engine.combat import use_lay_on_hands
        from engine.conditions import apply_condition, ActiveCondition, ConditionType

        paladin = self._paladin(level=2)
        ally, _ = make_combatant("Союзник", CharacterClass.FIGHTER)
        ally.side = CombatSide.PLAYER
        ally.character.hp = 0
        ally.death_saves.failures = 1
        apply_condition(
            ally.conditions,
            ActiveCondition(condition_type=ConditionType.UNCONSCIOUS, source="damage"),
        )
        healed = use_lay_on_hands(paladin, ally, 5)
        self.assertGreater(healed, 0)
        self.assertGreater(ally.character.hp, 0)
        self.assertFalse(
            any(c.condition_type == ConditionType.UNCONSCIOUS for c in ally.conditions)
        )

    def test_action_surge_restores_action_once(self):
        from engine.combat import use_action_surge

        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=2)
        fighter.side = CombatSide.PLAYER
        with self.assertRaises(ValueError):
            use_action_surge(fighter)  # action still available
        fighter.action_budget.action_used = True
        use_action_surge(fighter)
        self.assertFalse(fighter.action_budget.action_used)
        fighter.action_budget.action_used = True
        with self.assertRaises(ValueError):
            use_action_surge(fighter)  # exhausted at level 2

    def test_vk_action_surge_command(self):
        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=2)
        fighter.side = CombatSide.PLAYER
        fighter.action_budget.action_used = True
        enemy, _ = make_combatant("Гоблин", CharacterClass.FIGHTER)
        enemy.side = CombatSide.ENEMY
        state = CombatState(combatants=[fighter, enemy], current_turn_index=0)
        session = SimpleNamespace(combat_state=state)
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=fighter
        ), patch.object(vk_combat, "_persist"):
            text = vk_combat.action_surge_turn(1, 2)
        self.assertIn("Action Surge", text)
        self.assertFalse(fighter.action_budget.action_used)


class ExhaustionTests(unittest.TestCase):
    def _exhausted(self, combatant, level):
        from engine.conditions import ActiveCondition, ConditionType

        combatant.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.EXHAUSTION,
                source="test",
                exhaustion_level=level,
            )
        )
        return combatant

    def test_level3_imposes_attack_disadvantage(self):
        fighter, weapon = make_combatant("Fighter", CharacterClass.FIGHTER)
        fighter.side = CombatSide.PLAYER
        self._exhausted(fighter, 3)
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        # Disadvantage requires two physical d20 results.
        result = resolve_attack_with_rolls(fighter, goblin, weapon, [15, 10])
        self.assertEqual(result.attack_roll, 10)

    def test_speed_halved_at_level2_and_zero_at_level5(self):
        from engine.conditions import exhaustion_speed_multiplier

        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER)
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER)
        self._exhausted(fighter, 2)
        self.assertEqual(exhaustion_speed_multiplier(fighter.conditions), 0.5)
        state = CombatState(combatants=[ally, fighter], current_turn_index=0)
        advance_turn(state)
        self.assertEqual(state.combatants[1].action_budget.movement_remaining_feet, 15)

        fighter2, _ = make_combatant("Fighter2", CharacterClass.FIGHTER)
        self._exhausted(fighter2, 5)
        state2 = CombatState(combatants=[ally, fighter2], current_turn_index=0)
        advance_turn(state2)
        self.assertEqual(state2.combatants[1].action_budget.movement_remaining_feet, 0)

    def test_level4_halves_effective_max_hp_for_healing(self):
        from engine.combat import apply_healing, effective_max_hp

        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER)
        fighter.character.hp = 5
        self._exhausted(fighter, 4)
        self.assertEqual(effective_max_hp(fighter), 10)
        apply_healing(fighter, 20)
        self.assertEqual(fighter.character.hp, 10)
        self.assertEqual(fighter.character.max_hp, 20)

    def test_level6_kills_at_turn_end(self):
        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER)
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER)
        self._exhausted(fighter, 6)
        state = CombatState(combatants=[fighter, ally], current_turn_index=0)
        advance_turn(state)
        self.assertFalse(fighter.is_alive)
        self.assertEqual(fighter.character.hp, 0)

    def test_level3_imposes_saving_throw_disadvantage(self):
        caster, _ = make_combatant("Вражеский маг", CharacterClass.WIZARD, level=5)
        caster.side = CombatSide.ENEMY
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Fireball"],
            spell_slots_max={3: 1},
            spell_slots_remaining={3: 1},
        )
        target, _ = make_combatant("Жертва", CharacterClass.FIGHTER)
        target.side = CombatSide.PLAYER
        self._exhausted(target, 3)
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        outcomes = iter([
            SimpleNamespace(total=18, outcome=None),
            SimpleNamespace(total=3, outcome=None),
        ])
        with patch(
            "engine.combat.roll_check", side_effect=lambda *a, **k: next(outcomes)
        ):
            result = resolve_spell(
                caster, SPELL_CATALOG["Fireball"], target, slot_level=3, state=state
            )
        self.assertTrue(result.target_failed_save)

    def test_sync_back_to_sheet_preserves_true_max_and_level(self):
        from engine.combat import CombatSide as Side

        member = {"id": 7, "user_id": 42, "name": "Hero"}
        fighter, _ = make_combatant("Hero", CharacterClass.FIGHTER)
        fighter.side = Side.PLAYER
        fighter.character.hp = 15
        fighter.character.max_hp = 20
        self._exhausted(fighter, 4)
        session = SimpleNamespace(
            campaign=SimpleNamespace(id="campaign-test"),
            combat_state=SimpleNamespace(combatants=[fighter]),
        )
        stored = {"game_state": {}}

        def update_campaign_state(peer_id, user_id, character_id, mutate, *, campaign_id_override=None):
            mutate(stored["game_state"])

        with patch.object(vk_combat.party, "get_party", return_value=[member]), patch.object(
            vk_combat.characters, "update_campaign_character_state",
            side_effect=update_campaign_state,
        ):
            vk_combat._sync_player_hp(100, session)
        # HP capped by effective (halved) max, true max preserved, level synced.
        self.assertEqual(stored["game_state"]["current_hp"], 10)
        self.assertEqual(stored["game_state"]["max_hp"], 20)
        self.assertEqual(stored["game_state"]["exhaustion"], 4)

    def test_vk_pending_check_disadvantage_by_exhaustion_level(self):
        import main as main_module

        active = {"id": 1, "data": {}}
        with patch.object(
            main_module.characters, "get_game_state", return_value={"exhaustion": 1}
        ):
            self.assertTrue(main_module._pending_check_disadvantage(active, "stealth"))
            self.assertFalse(main_module._pending_check_disadvantage(active, "save:dex"))
        with patch.object(
            main_module.characters, "get_game_state", return_value={"exhaustion": 3}
        ):
            self.assertTrue(main_module._pending_check_disadvantage(active, "save:dex"))


class SubclassTests(unittest.TestCase):
    def _with_subclass(self, combatant, char_class, key):
        from engine.character.classes import SUBCLASS_FEATURES

        combatant.character.char_class = char_class
        combatant.character.subclass = key
        combatant.character.features.extend(
            f.model_copy(deep=True)
            for f in SUBCLASS_FEATURES.get((char_class, key), [])
        )
        return combatant

    def test_resolve_subclass_key_from_russian_sheet_text(self):
        from engine.character.classes import resolve_subclass_key

        self.assertEqual(
            resolve_subclass_key(CharacterClass.FIGHTER, "Чемпион"), "champion"
        )
        self.assertEqual(
            resolve_subclass_key(CharacterClass.CLERIC, "Жрец жизни"), "life"
        )
        self.assertEqual(
            resolve_subclass_key(CharacterClass.SORCERER, "Драконья кровь"), "draconic"
        )
        self.assertIsNone(resolve_subclass_key(CharacterClass.FIGHTER, "Нечто иное"))
        self.assertIsNone(resolve_subclass_key(CharacterClass.FIGHTER, ""))

    def test_creation_applies_draconic_resilience(self):
        from engine.character.creation import create_character

        scores = AbilityScores(STR=10, DEX=14, CON=12, INT=15, WIS=10, CHA=16)
        plain = create_character("A", Race.HUMAN, CharacterClass.SORCERER, scores)
        draconic = create_character(
            "B", Race.HUMAN, CharacterClass.SORCERER, scores, subclass="Драконья кровь"
        )
        self.assertEqual(draconic.subclass, "draconic")
        self.assertEqual(draconic.ac, plain.ac + 1)
        self.assertEqual(draconic.max_hp, plain.max_hp + 1)

    def test_champion_improved_critical_on_19(self):
        fighter, weapon = make_combatant("Fighter", CharacterClass.FIGHTER, level=3)
        fighter.side = CombatSide.PLAYER
        self._with_subclass(fighter, CharacterClass.FIGHTER, "champion")
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        result = resolve_attack_with_rolls(
            fighter, goblin, weapon, [19], damage_roll_total=10
        )
        self.assertTrue(result.critical)
        self.assertTrue(result.hit)

    def test_life_cleric_disciple_of_life_healing_bonus(self):
        cleric, _ = make_combatant("Cleric", CharacterClass.CLERIC, level=3)
        cleric.side = CombatSide.PLAYER
        self._with_subclass(cleric, CharacterClass.CLERIC, "life")
        cleric.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.WIS,
            spells_known=["Cure Wounds"],
            spell_slots_max={1: 2},
            spell_slots_remaining={1: 2},
        )
        target, _ = make_combatant("Ally", CharacterClass.FIGHTER)
        target.side = CombatSide.PLAYER
        target.character.hp = 5
        state = CombatState(combatants=[cleric, target], current_turn_index=0)
        with patch(
            "engine.combat.roll", return_value=SimpleNamespace(total=4)
        ):
            result = resolve_spell(
                cleric, SPELL_CATALOG["Cure Wounds"], target, slot_level=1, state=state
            )
        self.assertEqual(result.healing, 7)  # rolled 4 + (2 + spell level 1)
        self.assertEqual(target.character.hp, 12)

    def test_colossus_slayer_auto_and_physical_once_per_turn(self):
        ranger, weapon = make_combatant("Ranger", CharacterClass.RANGER, level=3)
        ranger.side = CombatSide.PLAYER
        self._with_subclass(ranger, CharacterClass.RANGER, "hunter")
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        goblin.character.hp = 15
        state = start_combat([ranger, goblin])
        crit = SimpleNamespace(total=20, rolls=[20], outcome=None)
        from engine.dice import RollOutcome

        crit.outcome = RollOutcome.CRITICAL_SUCCESS
        with patch("engine.combat.roll_check", return_value=crit):
            first = resolve_attack(ranger, goblin, weapon, state=state)
            second = resolve_attack(ranger, goblin, weapon, state=state)
        self.assertTrue(first.colossus_slayer_applied)
        self.assertFalse(second.colossus_slayer_applied)

    def test_colossus_slayer_physical_combined_roll(self):
        ranger, weapon = make_combatant("Ranger", CharacterClass.RANGER, level=3)
        ranger.side = CombatSide.PLAYER
        self._with_subclass(ranger, CharacterClass.RANGER, "hunter")
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        goblin.character.hp = 15
        result = resolve_attack_with_rolls(
            ranger, goblin, weapon, [15],
            damage_roll_total=9, include_colossus_slayer=True,
        )
        self.assertTrue(result.colossus_slayer_applied)
        self.assertTrue(ranger.action_budget.colossus_slayer_used)

    def test_dark_ones_blessing_temp_hp_on_kill(self):
        warlock, weapon = make_combatant("Warlock", CharacterClass.WARLOCK, level=5)
        warlock.side = CombatSide.PLAYER
        warlock.character.ability_scores.CHA = 14
        self._with_subclass(warlock, CharacterClass.WARLOCK, "fiend")
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        goblin.character.hp = 3
        # Default warlock weapon dice range varies; use a plain longsword roll
        # within 1d8+colossus-free range via the returned weapon's own dice:
        from engine.dice import parse_dice

        count, sides, modifier = parse_dice(weapon.damage_dice)
        total = min(count * sides + modifier, 4) if sides >= 4 else count * sides + modifier
        result = resolve_attack_with_rolls(
            warlock, goblin, weapon, [15], damage_roll_total=max(total, count + modifier)
        )
        self.assertTrue(result.hit)
        self.assertEqual(goblin.character.hp, 0)
        self.assertEqual(warlock.character.temporary_hp, 7)  # CHA +2 + level 5

    def test_vk_builder_resolves_subclass_and_draconic_ac(self):
        def build(char_class, subclass_text, level="1"):
            member = {
                "id": 7,
                "user_id": 42,
                "name": "Герой",
                "data": {
                    "race": "human",
                    "class": char_class,
                    "subclass": subclass_text,
                    "level": level,
                    "strength": "10",
                    "dexterity": "14",
                    "constitution": "12",
                    "intelligence": "15",
                    "wisdom": "10",
                    "charisma": "16",
                    "hp": "20",
                    "max_hp": "20",
                    "armor_class": "15",
                },
            }
            with patch.object(
                vk_combat.characters, "get_game_state",
                return_value={"current_hp": 20, "max_hp": 20},
            ), patch.object(vk_combat.characters, "update_character_data"):
                character, _, _, _ = vk_combat._build_player_character(member)
            return character

        champion = build("fighter", "Чемпион", "3")
        self.assertEqual(champion.subclass, "champion")
        self.assertIn("Improved Critical", [f.name for f in champion.features])

        draconic = build("sorcerer", "Драконья кровь", "1")
        self.assertEqual(draconic.subclass, "draconic")
        self.assertEqual(draconic.ac, 16)


class RitualsComponentsAndCatalogTests(unittest.TestCase):
    def _caster(self, spells, slots=None):
        caster, _ = make_combatant("Маг", CharacterClass.WIZARD, level=5)
        caster.side = CombatSide.PLAYER
        caster.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=spells,
            spell_slots_max=slots or {1: 2, 3: 2},
            spell_slots_remaining=dict(slots or {1: 2, 3: 2}),
        )
        return caster

    def test_ritual_cast_consumes_no_slot_but_normal_cast_does(self):
        from engine.spells import cast_spell

        caster = self._caster(["Detect Magic", "Cure Wounds"])
        cast_spell(caster.spellcaster, SPELL_CATALOG["Detect Magic"], ritual=True)
        self.assertEqual(caster.spellcaster.spell_slots_remaining[1], 2)
        self.assertEqual(caster.spellcaster.concentration_spell, "Detect Magic")
        with self.assertRaises(ValueError):
            cast_spell(caster.spellcaster, SPELL_CATALOG["Cure Wounds"], ritual=True)

    def test_material_component_required_and_consumed(self):
        from engine.inventory import Item, ItemType, add_item

        caster = self._caster(["Revivify"])
        target, _ = make_combatant("Павший", CharacterClass.FIGHTER)
        target.side = CombatSide.PLAYER
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        with self.assertRaises(ValueError):
            resolve_spell(
                caster, SPELL_CATALOG["Revivify"], target, slot_level=3, state=state
            )
        self.assertEqual(caster.spellcaster.spell_slots_remaining[3], 2)

        add_item(
            caster.inventory,
            Item(name="Diamond (300 gp)", item_type=ItemType.ADVENTURING_GEAR, weight=0),
        )
        resolve_spell(
            caster, SPELL_CATALOG["Revivify"], target, slot_level=3, state=state
        )
        self.assertEqual(caster.spellcaster.spell_slots_remaining[3], 1)
        self.assertFalse(
            any("diamond" in item.name.casefold() for item in caster.inventory.items)
        )

    def test_dispel_magic_drops_target_concentration(self):
        from engine.conditions import ActiveCondition, ConditionType

        caster = self._caster(["Dispel Magic"])
        target, _ = make_combatant("Цель", CharacterClass.WIZARD, level=5)
        target.side = CombatSide.ENEMY
        target.spellcaster = SpellcasterState(
            spellcasting_ability=Ability.INT,
            spells_known=["Hold Person"],
            spell_slots_max={2: 1},
            spell_slots_remaining={2: 1},
            concentration_spell="Hold Person",
        )
        target.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.CONCENTRATING, source="Hold Person"
            )
        )
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        resolve_spell(
            caster, SPELL_CATALOG["Dispel Magic"], target, slot_level=3, state=state
        )
        self.assertIsNone(target.spellcaster.concentration_spell)
        self.assertFalse(
            any(c.condition_type == ConditionType.CONCENTRATING for c in target.conditions)
        )
        self.assertEqual(caster.spellcaster.spell_slots_remaining[3], 1)

    def test_vampiric_touch_heals_caster_by_damage_dealt(self):
        caster = self._caster(["Vampiric Touch"])
        caster.character.hp = 10
        target, _ = make_combatant("Жертва", CharacterClass.FIGHTER)
        target.side = CombatSide.ENEMY
        state = CombatState(combatants=[caster, target], current_turn_index=0)
        with patch(
            "engine.combat.roll", return_value=SimpleNamespace(total=6)
        ):
            resolve_spell(
                caster, SPELL_CATALOG["Vampiric Touch"], target, slot_level=3, state=state
            )
        self.assertEqual(target.character.hp, 14)
        self.assertEqual(caster.character.hp, 16)

    def test_catalog_expansion_support_flags(self):
        self.assertTrue(vk_combat._spell_is_supported_in_vk(SPELL_CATALOG["Acid Splash"]))
        self.assertTrue(vk_combat._spell_is_supported_in_vk(SPELL_CATALOG["Ray of Sickness"]))
        self.assertTrue(vk_combat._spell_is_supported_in_vk(SPELL_CATALOG["Dispel Magic"]))
        # Stage 9: area spells (Shatter, Fireball, ...) are connected in VK.
        self.assertTrue(vk_combat._spell_is_supported_in_vk(SPELL_CATALOG["Shatter"]))
        self.assertTrue(vk_combat._spell_is_supported_in_vk(SPELL_CATALOG["Fireball"]))
        self.assertFalse(vk_combat._spell_is_supported_in_vk(SPELL_CATALOG["Detect Magic"]))

    def test_vk_ritual_cast_rejected_in_combat(self):
        caster = self._caster(["Detect Magic"])
        enemy, _ = make_combatant("Гоблин", CharacterClass.FIGHTER)
        enemy.side = CombatSide.ENEMY
        state = CombatState(combatants=[caster, enemy], current_turn_index=0)
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-test"),
        )
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=caster
        ), patch.object(vk_combat, "_get_pending", return_value=None):
            with self.assertRaisesRegex(ValueError, "10 минут"):
                vk_combat.cast_combat_spell(1, 2, "Detect Magic", ritual=True)


class GridAndQuestStatusTests(unittest.TestCase):
    def _actor_state(self):
        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER)
        fighter.side = CombatSide.PLAYER
        goblin, _ = make_combatant("Goblin", CharacterClass.FIGHTER)
        goblin.side = CombatSide.ENEMY
        state = CombatState(combatants=[fighter, goblin], current_turn_index=0)
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-a"),
        )
        return fighter, goblin, state, session

    def test_grid_distance_chebyshev_and_none_without_position(self):
        a, _ = make_combatant("A", CharacterClass.FIGHTER)
        b, _ = make_combatant("B", CharacterClass.FIGHTER)
        a.grid_x, a.grid_y = 0, 0
        b.grid_x, b.grid_y = 3, 1
        self.assertEqual(grid_distance_feet(a, b), 15)
        b.grid_x = None
        self.assertIsNone(grid_distance_feet(a, b))

    def test_grid_move_first_placement_free_then_costs_movement(self):
        fighter, goblin, state, session = self._actor_state()
        fighter.action_budget.reset_for_new_turn(30)
        with patch.object(vk_combat, "_combat_state", return_value=(None, session, state)), patch.object(
            vk_combat, "_require_current_player", return_value=fighter
        ), patch.object(vk_combat, "_persist"):
            text = vk_combat.move_grid_turn(1, 2, 0, 0)
            self.assertIn("бесплатно", text)
            self.assertEqual(fighter.action_budget.movement_remaining_feet, 30)
            text = vk_combat.move_grid_turn(1, 2, 2, 1)
            self.assertIn("[2,1]", text)
            self.assertEqual(fighter.action_budget.movement_remaining_feet, 20)
            with self.assertRaises(ValueError):
                vk_combat.move_grid_turn(1, 2, 20, 20)
        self.assertEqual((fighter.grid_x, fighter.grid_y), (2, 1))

    def test_combat_status_shows_active_quests_and_grid(self):
        from app.campaign_memory import bind_peer_to_campaign, create_quest

        fighter, goblin, state, session = self._actor_state()
        fighter.grid_x, fighter.grid_y = 1, 2
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = str(Path(temp.name) / "campaign.db")
        bind_peer_to_campaign(9001, "campaign-a", db_path)
        create_quest("campaign-a", "Найди пропавшее ведро", giver_name="Староста", db_path=db_path)
        with patch.object(vk_combat, "DB_PATH", db_path), patch(
            "app.characters.DB_PATH", db_path
        ), patch.object(
            vk_combat, "_combat_state", return_value=(None, session, state)
        ), patch.object(vk_combat.party, "get_party", return_value=[]):
            text = vk_combat.combat_status(9001)
        self.assertIn("Активные задания", text)
        self.assertIn("Найди пропавшее ведро", text)
        self.assertIn("[1,2]", text)


if __name__ == "__main__":
    unittest.main()
