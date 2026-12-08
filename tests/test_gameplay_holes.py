"""Gameplay holes sprint: subclass mechanics, spell riders, door bypass,
weapon mastery, and builder starting levels (1-20)."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.character_builder import build_character_data
from app.checks import infer_skill_check
from engine.character import (
    Ability,
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
)
from engine.character.classes import (
    CLASS_FEATURES,
    CLASS_HIT_DIE,
    SUBCLASS_FEATURES,
)
from engine.combat import (
    CombatSide,
    Combatant,
    activate_sacred_weapon,
    apply_weapon_mastery_graze,
    attacks_remaining,
    declare_cutting_words,
    resolve_attack,
    resolve_attack_with_rolls,
    resolve_spell,
    start_combat,
    use_fast_hands,
    use_natural_recovery,
)
from engine.conditions import (
    ActiveCondition,
    ConditionType,
    apply_condition,
    has_condition,
    has_disadvantage_on_attacks,
    sacred_weapon_bonus,
)
from engine.dice import RollOutcome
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
from engine.npc_stat_block import NPCStatBlock, NPCTier
from engine.spells import SPELL_CATALOG, SpellcasterState
from world.interactions import (
    classify_door_bypass,
    get_exit_blocker,
    resolve_door_bypass,
)
from world.location import Location


def make_combatant(
    name,
    char_class=CharacterClass.FIGHTER,
    level=1,
    subclass_key=None,
    side=CombatSide.PLAYER,
    scores=None,
    hp=30,
):
    pb = 2 if level <= 4 else 3 if level <= 8 else 4 if level <= 12 else 5 if level <= 16 else 6
    features = [
        f.model_copy(deep=True)
        for f in CLASS_FEATURES.get(char_class, [])
        if f.level_requirement <= level
    ]
    if subclass_key:
        features.extend(
            f.model_copy(deep=True)
            for f in SUBCLASS_FEATURES.get((char_class, subclass_key), [])
            if f.level_requirement <= level
        )
    character = Character(
        name=name,
        race=Race.HUMAN,
        char_class=char_class,
        level=level,
        ability_scores=scores or AbilityScores(STR=16, DEX=14, CON=14, INT=12, WIS=12, CHA=16),
        hp=hp,
        max_hp=hp,
        ac=13,
        speed=30,
        proficiency_bonus=pb,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die=CLASS_HIT_DIE[char_class],
        size=Size.MEDIUM,
        features=features,
    )
    inventory = create_inventory()
    weapon = default_weapon_for_class(char_class)
    add_item(inventory, weapon)
    equip_item(inventory, weapon.name, EquipmentSlot.MAIN_HAND)
    return Combatant(name=name, side=side, character=character, inventory=inventory), weapon


def make_caster(combatant, spells, slots):
    combatant.spellcaster = SpellcasterState(
        spellcasting_ability=Ability.INT,
        spells_known=list(spells),
        spell_slots_max=dict(slots),
        spell_slots_remaining=dict(slots),
    )
    return combatant


def fake_check(total, raw=None):
    return SimpleNamespace(
        total=total,
        rolls=[raw if raw is not None else total],
        outcome=RollOutcome.SUCCESS if total >= 10 else RollOutcome.FAILURE,
        dc=10,
    )


class SubclassRegistryTests(unittest.TestCase):
    def effects(self, cls, key):
        return {
            effect.effect_type
            for feature in SUBCLASS_FEATURES.get((cls, key), [])
            for effect in feature.effects
        }

    def test_named_subclasses_have_real_mechanics(self):
        self.assertIn("frenzy", self.effects(CharacterClass.BARBARIAN, "berserker"))
        self.assertIn("mindless_rage", self.effects(CharacterClass.BARBARIAN, "berserker"))
        self.assertIn("cutting_words", self.effects(CharacterClass.BARD, "lore"))
        self.assertIn("fast_hands", self.effects(CharacterClass.ROGUE, "thief"))
        self.assertIn("sculpt_spells", self.effects(CharacterClass.WIZARD, "evoker"))
        self.assertIn("empowered_evocation", self.effects(CharacterClass.WIZARD, "evoker"))
        self.assertIn("potent_cantrip", self.effects(CharacterClass.WIZARD, "evoker"))
        self.assertIn("natural_recovery", self.effects(CharacterClass.DRUID, "land"))
        self.assertIn("sacred_weapon", self.effects(CharacterClass.PALADIN, "devotion"))
        self.assertIn("open_hand_technique", self.effects(CharacterClass.MONK, "open_hand"))
        self.assertIn("alchemical_savant", self.effects(CharacterClass.ARTIFICER, "alchemist"))

    def test_frenzy_grants_extra_attack_only_while_raging(self):
        barbarian, _ = make_combatant("Berserker", CharacterClass.BARBARIAN, level=3, subclass_key="berserker")
        self.assertEqual(attacks_remaining(barbarian), 1)
        barbarian.raging = True
        self.assertEqual(attacks_remaining(barbarian), 2)
        barbarian.attacks_this_turn = 1
        self.assertEqual(attacks_remaining(barbarian), 1)

    def test_mindless_rage_blocks_charmed_while_raging(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=5)
        make_caster(caster, ["Suggestion"], {2: 3})
        target, _ = make_combatant(
            "Berserker", CharacterClass.BARBARIAN, level=6,
            subclass_key="berserker", side=CombatSide.ENEMY,
        )
        target.raging = True
        with patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Suggestion"], target)
        self.assertIsNone(result.condition_applied)
        self.assertFalse(has_condition(target.conditions, ConditionType.CHARMED))

        calm, _ = make_combatant(
            "Calm", CharacterClass.BARBARIAN, level=6,
            subclass_key="berserker", side=CombatSide.ENEMY,
        )
        make_caster(caster, ["Suggestion"], {2: 3})
        with patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Suggestion"], calm)
        self.assertEqual(result.condition_applied, "Charmed")


class SubclassCombatTests(unittest.TestCase):
    def test_cutting_words_subtracts_die_from_enemy_attack(self):
        bard, _ = make_combatant("Bard", CharacterClass.BARD, level=3, subclass_key="lore")
        defender, _ = make_combatant("Ally", CharacterClass.FIGHTER, level=3)
        attacker, weapon = make_combatant(
            "Goblin", CharacterClass.FIGHTER, level=3, side=CombatSide.ENEMY
        )
        state = start_combat([attacker, bard, defender])
        die_expr = declare_cutting_words(bard)
        self.assertEqual(die_expr, "1d6")
        self.assertEqual(bard.class_resources_used.get("bardic_inspiration"), 1)
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=4)):
            result = resolve_attack_with_rolls(
                attacker, defender, weapon, [15], damage_roll_total=4, state=state,
            )
        self.assertEqual(result.cutting_words_by, "Bard")
        self.assertEqual(result.cutting_words_die, 4)
        # STR 16 (+3) + PB 2 = +5 → 20 − 4 (Cutting Words) = 16.
        self.assertEqual(result.attack_total, 16)
        self.assertFalse(
            has_condition(bard.conditions, ConditionType.CUTTING_WORDS_READY)
        )

    def test_sacred_weapon_adds_charisma_bonus(self):
        paladin, weapon = make_combatant(
            "Paladin", CharacterClass.PALADIN, level=3, subclass_key="devotion"
        )
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=3, side=CombatSide.ENEMY)
        bonus = activate_sacred_weapon(paladin)  # CHA 16 → +3
        self.assertEqual(bonus, 3)
        self.assertEqual(sacred_weapon_bonus(paladin.conditions), 3)
        self.assertTrue(paladin.action_budget.bonus_action_used)
        result = resolve_attack_with_rolls(
            paladin, defender, weapon, [10], damage_roll_total=5, count_attack=False,
        )
        self.assertEqual(result.attack_total, 18)  # 10 + STR/PB 5 + 3

    def test_natural_recovery_restores_slots_within_budget(self):
        druid, _ = make_combatant("Druid", CharacterClass.DRUID, level=5, subclass_key="land")
        make_caster(druid, ["Cure Wounds"], {1: 0, 2: 0})
        druid.spellcaster.spell_slots_max = {1: 4, 2: 3}
        self.assertEqual(use_natural_recovery(druid, 2), 2)
        self.assertEqual(druid.spellcaster.spell_slots_remaining[2], 1)
        with self.assertRaises(ValueError):
            use_natural_recovery(druid, 1)  # budget 5//2 = 2 already spent

    def test_fast_hands_consumes_bonus_action(self):
        rogue, _ = make_combatant("Thief", CharacterClass.ROGUE, level=3, subclass_key="thief")
        self.assertTrue(use_fast_hands(rogue))
        self.assertTrue(rogue.action_budget.bonus_action_used)
        with self.assertRaises(ValueError):
            use_fast_hands(rogue)

    def test_open_hand_technique_knocks_prone_once_per_turn(self):
        monk, _ = make_combatant("Monk", CharacterClass.MONK, level=3, subclass_key="open_hand")
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=3, side=CombatSide.ENEMY)
        staff = Weapon(
            name="Quarterstaff", damage_dice="1d6", damage_type=DamageType.BLUDGEONING,
            weapon_category=WeaponCategory.SIMPLE_MELEE, weight=2,
        )
        result = resolve_attack_with_rolls(
            monk, defender, staff, [15], damage_roll_total=4, count_attack=False,
        )
        self.assertTrue(result.hit)
        self.assertTrue(has_condition(defender.conditions, ConditionType.PRONE))
        defender.conditions[:] = [
            c for c in defender.conditions if c.condition_type != ConditionType.PRONE
        ]
        resolve_attack_with_rolls(
            monk, defender, staff, [15], damage_roll_total=4, count_attack=False,
        )
        self.assertFalse(has_condition(defender.conditions, ConditionType.PRONE))


class SpellRiderTests(unittest.TestCase):
    def test_toll_the_dead_extra_die_on_damaged_target(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=1)
        make_caster(caster, ["Toll the Dead"], {})
        damaged, _ = make_combatant("Hurt", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY, hp=10)
        damaged.character.hp = 5
        seen = []

        def fake_roll(expr):
            seen.append(expr)
            return SimpleNamespace(total=3)

        with patch("engine.combat.roll", side_effect=fake_roll), \
                patch("engine.combat.roll_check", return_value=fake_check(1)):
            resolve_spell(caster, SPELL_CATALOG["Toll the Dead"], damaged)
        self.assertEqual(seen, ["2d8"])

        healthy, _ = make_combatant("Fine", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY, hp=10)
        seen.clear()
        with patch("engine.combat.roll", side_effect=fake_roll), \
                patch("engine.combat.roll_check", return_value=fake_check(1)):
            resolve_spell(caster, SPELL_CATALOG["Toll the Dead"], healthy)
        self.assertEqual(seen, ["1d8"])

    def test_frostbite_applies_next_attack_disadvantage(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=1)
        make_caster(caster, ["Frostbite"], {})
        target, _ = make_combatant("Orc", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=4)), \
                patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Frostbite"], target)
        self.assertEqual(result.condition_applied, "Frostbitten")
        self.assertTrue(has_disadvantage_on_attacks(target.conditions))

    def test_ray_of_enfeeblement_halves_strength_damage(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=3)
        make_caster(caster, ["Ray of Enfeeblement"], {2: 2})
        target, weapon = make_combatant("Brute", CharacterClass.FIGHTER, level=3, side=CombatSide.ENEMY)
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=5)):
            result = resolve_spell(caster, SPELL_CATALOG["Ray of Enfeeblement"], target)
        self.assertEqual(result.condition_applied, "Enfeebled")

        victim, _ = make_combatant("Victim", CharacterClass.FIGHTER, level=3)
        hp_before = victim.character.hp
        hit = resolve_attack_with_rolls(
            target, victim, weapon, [15], damage_roll_total=6, count_attack=False,
        )
        self.assertTrue(hit.hit)
        # 6 rolled + 3 (STR modifier) = 9 → halved to 4.
        self.assertEqual(hp_before - victim.character.hp, 4)

    def test_potent_cantrip_no_damage_on_successful_save(self):
        caster, _ = make_combatant("Evoker", CharacterClass.WIZARD, level=6, subclass_key="evoker")
        make_caster(caster, ["Frostbite"], {})
        target, _ = make_combatant("Orc", CharacterClass.FIGHTER, level=6, side=CombatSide.ENEMY)
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=6)), \
                patch(
                    "engine.combat.roll_check",
                    return_value=SimpleNamespace(total=25, rolls=[20], outcome=RollOutcome.SUCCESS, dc=12),
                ):
            result = resolve_spell(caster, SPELL_CATALOG["Frostbite"], target)
        self.assertEqual(result.damage, 0)
        self.assertFalse(has_condition(target.conditions, ConditionType.FROSTBITTEN))

    def test_empowered_evocation_adds_int_modifier(self):
        caster, _ = make_combatant(
            "Evoker", CharacterClass.WIZARD, level=10, subclass_key="evoker",
            scores=AbilityScores(STR=8, DEX=14, CON=13, INT=18, WIS=12, CHA=10),
        )
        make_caster(caster, ["Burning Hands"], {1: 4})
        target, _ = make_combatant("Orc", CharacterClass.FIGHTER, level=10, side=CombatSide.ENEMY)
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=5)), \
                patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Burning Hands"], target, slot_level=1)
        self.assertEqual(result.damage, 9)  # 5 rolled + 4 INT

    def test_overpowering_spells_ignore_resistance(self):
        caster, _ = make_combatant("Evoker", CharacterClass.WIZARD, level=14, subclass_key="evoker")
        make_caster(caster, ["Burning Hands"], {1: 4})
        target, _ = make_combatant("Fire elemental", CharacterClass.FIGHTER, level=14, side=CombatSide.ENEMY)
        target.stat_block = NPCStatBlock(
            tier=NPCTier.ELITE, archetype="elemental",
            damage_resistances=[DamageType.FIRE],
        )
        with patch("engine.combat.roll", return_value=SimpleNamespace(total=5)), \
                patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Burning Hands"], target, slot_level=1)
        # 5 rolled + 1 INT (Empowered) = 6, not halved by fire resistance.
        self.assertEqual(result.damage, 6)


class WeaponMasteryTests(unittest.TestCase):
    def test_catalog_mastery_properties(self):
        from engine.inventory import ITEM_CATALOG

        self.assertEqual(ITEM_CATALOG["Longsword"].mastery, "Sap")
        self.assertEqual(ITEM_CATALOG["Greatsword"].mastery, "Graze")
        self.assertEqual(ITEM_CATALOG["Rapier"].mastery, "Vex")
        self.assertEqual(ITEM_CATALOG["Quarterstaff"].mastery, "Topple")

    def test_graze_deals_proficiency_damage_on_miss(self):
        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=1)
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        greatsword = Weapon(
            name="Greatsword", damage_dice="2d6", damage_type=DamageType.SLASHING,
            weapon_category=WeaponCategory.MARTIAL_MELEE, weight=6, mastery="Graze",
        )
        with patch("engine.combat.roll_check", return_value=fake_check(2, raw=2)):
            result = resolve_attack(fighter, defender, greatsword)
        self.assertFalse(result.hit)
        self.assertEqual(result.damage, 2)  # proficiency bonus
        self.assertEqual(defender.character.hp, 28)

    def test_vex_grants_advantage_condition_on_hit(self):
        fighter, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=1)
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        rapier = Weapon(
            name="Rapier", damage_dice="1d8", damage_type=DamageType.PIERCING,
            weapon_category=WeaponCategory.MARTIAL_MELEE,
            properties=[WeaponProperty.FINESSE], weight=2, mastery="Vex",
        )
        with patch("engine.combat.roll_check", return_value=fake_check(20, raw=20)), \
                patch("engine.combat.roll", return_value=SimpleNamespace(total=5)):
            result = resolve_attack(fighter, defender, rapier)
        self.assertTrue(result.hit)
        self.assertEqual(result.mastery_effect, "Vex")
        self.assertTrue(has_condition(defender.conditions, ConditionType.HELPED))

    def test_sapped_attacker_deals_reduced_damage(self):
        attacker, weapon = make_combatant("Brute", CharacterClass.FIGHTER, level=3, side=CombatSide.ENEMY)
        victim, _ = make_combatant("Victim", CharacterClass.FIGHTER, level=3)
        apply_condition(
            attacker.conditions,
            ActiveCondition(condition_type=ConditionType.SAPPED, source="Sap Mastery"),
        )
        hp_before = victim.character.hp
        resolve_attack_with_rolls(
            attacker, victim, weapon, [15], damage_roll_total=8, count_attack=False,
        )
        # 8 rolled + 3 (STR modifier) = 11 − 10 (Sap) = 1.
        self.assertEqual(hp_before - victim.character.hp, 1)

    def test_graze_helper_respects_non_mastery_attacker(self):
        wizard, _ = make_combatant("Wizard", CharacterClass.WIZARD, level=1)
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        greatsword = Weapon(
            name="Greatsword", damage_dice="2d6", damage_type=DamageType.SLASHING,
            weapon_category=WeaponCategory.MARTIAL_MELEE, weight=6, mastery="Graze",
        )
        self.assertEqual(apply_weapon_mastery_graze(wizard, defender, greatsword), 0)


class DoorBypassTests(unittest.TestCase):
    def make_locked_door(self):
        return Location(
            name="Подземелье",
            description="Тяжёлая дверь.",
            connections=["Сокровищница"],
            state_flags={
                "door:Стальная дверь:open": False,
                "door:Стальная дверь:locked": True,
                "door:Стальная дверь:unlocks:Сокровищница": True,
            },
        )

    def test_classification(self):
        self.assertEqual(classify_door_bypass("Я вскрываю замок отмычкой"), "lockpick")
        self.assertEqual(classify_door_bypass("Взламываю дверь силой"), "force")
        self.assertEqual(classify_door_bypass("Я выбиваю дверь"), "force")
        self.assertIsNone(classify_door_bypass("Я не взламываю замок"))
        self.assertIsNone(classify_door_bypass("Я открываю дверь"))

    def test_lockpick_success_unlocks_but_keeps_closed(self):
        location = self.make_locked_door()
        result = resolve_door_bypass(
            location, target_name="Стальная дверь", method="lockpick",
            success=True, actor_name="Плут",
        )
        self.assertFalse(location.state_flags["door:Стальная дверь:locked"])
        self.assertFalse(location.state_flags["door:Стальная дверь:open"])
        self.assertIn("закрыта", get_exit_blocker(location, "Сокровищница") or "")
        self.assertIn("отмычкой", result.summary)

    def test_lockpick_failure_keeps_locked(self):
        location = self.make_locked_door()
        resolve_door_bypass(
            location, target_name="Стальная дверь", method="lockpick", success=False,
        )
        self.assertTrue(location.state_flags["door:Стальная дверь:locked"])

    def test_force_success_opens_noisily(self):
        location = self.make_locked_door()
        result = resolve_door_bypass(
            location, target_name="Стальная дверь", method="force", success=True,
        )
        self.assertTrue(location.state_flags["door:Стальная дверь:open"])
        self.assertFalse(location.state_flags["door:Стальная дверь:locked"])
        self.assertIsNone(get_exit_blocker(location, "Сокровищница"))
        self.assertIn("Шум", result.summary)
        self.assertIn("Noise", result.outcome_facts)

    def test_force_failure_stays_locked_but_noisy(self):
        location = self.make_locked_door()
        result = resolve_door_bypass(
            location, target_name="Стальная дверь", method="force", success=False,
        )
        self.assertTrue(location.state_flags["door:Стальная дверь:locked"])
        self.assertIn("слышн", result.summary)

    def test_vk_skill_inference_for_bypass_actions(self):
        lockpick = infer_skill_check("Я вскрываю замок отмычкой")
        self.assertIsNotNone(lockpick)
        self.assertEqual(lockpick.skill_key, "ловкость рук")
        force = infer_skill_check("Я выбиваю дверь силой")
        self.assertIsNotNone(force)
        self.assertEqual(force.skill_key, "атлетика")
        self.assertIsNone(infer_skill_check("Я не взламываю замок отмычкой"))

    def test_pipeline_interact_bypass_rolls_and_applies(self):
        from ai.models import InterpretedAction
        from bot.pipeline.resolve import ResolveSideChannel, resolve_mechanics
        from engine.validators import ActionType

        location = self.make_locked_door()
        character, _ = make_combatant("Плут", CharacterClass.ROGUE, level=3)
        session = SimpleNamespace(characters={"u": character}, combat_state=None)
        action = InterpretedAction(
            action_type=ActionType.INTERACT,
            actor_name="Плут",
            target_name="Стальная дверь",
            raw_input="Я вскрываю замок стальной двери отмычкой",
        )
        with patch("bot.pipeline.resolve.roll_check", return_value=fake_check(20)), \
                patch("bot.pipeline.resolve.compute_skill_modifier", return_value=6):
            outcome = asyncio.run(
                resolve_mechanics(
                    action=action,
                    actor_name="Плут",
                    location=location,
                    npcs={},
                    combat_state=None,
                    inventory=None,
                    session=session,
                    campaign_id="1",
                    db_factory=None,
                    side=ResolveSideChannel(),
                )
            )
        self.assertIn("отмычкой", outcome.summary)
        self.assertFalse(location.state_flags["door:Стальная дверь:locked"])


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


class BuilderLevelTests(unittest.TestCase):
    def test_level3_fighter_with_subclass(self):
        data = build_character_data(fighter_spec(level=3, subclass="Чемпион"))
        self.assertEqual(data["level"], "3")
        self.assertEqual(data["experience"], "900")
        self.assertEqual(data["proficiency_bonus"], "+2")
        self.assertEqual(data["hit_dice"], "3d10")
        # d10: 10 + 6 + 6, CON 15 (+2) each level → 28.
        self.assertEqual(data["game_state"]["max_hp"], 28)
        self.assertIn("Improved Critical", data["features"])
        self.assertEqual(data["dice20_sheet"]["level"], 3)

    def test_level3_requires_subclass(self):
        with self.assertRaisesRegex(ValueError, "подкласс"):
            build_character_data(fighter_spec(level=3))

    def test_level5_proficiency_and_attack_bonus(self):
        data = build_character_data(fighter_spec(level=5, subclass="Чемпион"))
        self.assertEqual(data["proficiency_bonus"], "+3")
        self.assertEqual(data["attacks"][0]["attack_bonus"], 6)  # STR 17 (+3) + PB 3

    def test_asi_spending_validated(self):
        data = build_character_data(
            fighter_spec(level=4, subclass="Чемпион", asi={"STR": 2})
        )
        self.assertEqual(data["dice20_sheet"]["ability_scores"]["strength"], 19)
        with self.assertRaisesRegex(ValueError, "ASI"):
            build_character_data(fighter_spec(level=4, subclass="Чемпион", asi={"STR": 1}))
        with self.assertRaisesRegex(ValueError, "ASI"):
            build_character_data(fighter_spec(level=1, asi={"STR": 2}))

    def test_invalid_levels_rejected(self):
        for bad in (0, 21, "много"):
            with self.assertRaises(ValueError):
                build_character_data(fighter_spec(level=bad))

    def test_wizard_spell_levels_follow_slots(self):
        wizard = {
            "name": "Эльвира", "race": "ELF", "class": "WIZARD",
            "background": "sage", "ability_method": "standard",
            "ability_scores": {"STR": 8, "DEX": 14, "CON": 13, "INT": 15, "WIS": 12, "CHA": 10},
            "racial_bonuses": {"INT": 2, "DEX": 1},
            "skills": ["Arcana", "History"], "armor": "none", "weapon": "Quarterstaff",
            "cantrips": ["Fire Bolt"], "spells": ["Shatter"],
            "level": 3, "subclass": "Школа разрушения",
        }
        data = build_character_data(wizard)
        self.assertIn("Shatter", data["spells"])
        with self.assertRaisesRegex(ValueError, "недоступно"):
            build_character_data({**wizard, "spells": ["Fireball"]})


class SculptSpellsTests(unittest.TestCase):
    def test_evoker_excluded_from_own_pointed_area(self):
        from app.vk_combat import _area_spell_targets

        caster, _ = make_combatant("Evoker", CharacterClass.WIZARD, level=5, subclass_key="evoker")
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER, level=5)
        enemy, _ = make_combatant("Orc", CharacterClass.FIGHTER, level=5, side=CombatSide.ENEMY)
        for combatant in (caster, ally, enemy):
            combatant.current_zone = "Зал"
        state = SimpleNamespace(combatants=[caster, ally, enemy])
        targets = _area_spell_targets(state, caster, enemy, SPELL_CATALOG["Fireball"])
        self.assertNotIn(caster, targets)
        self.assertIn(enemy, targets)


if __name__ == "__main__":
    unittest.main()
