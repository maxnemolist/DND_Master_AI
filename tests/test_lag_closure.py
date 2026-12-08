"""Closing the analogue gaps: timed reactions, world ticks + memory
priority, remaining mastery/subclass/spell mechanics, VK map rendering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import campaign_memory, characters, vk_combat
from app.map_image import render_campaign_map, render_campaign_map_text
from app.world_ticks import apply_disposition_shift, infer_disposition_shift, tick_world
from engine.character import (
    Ability,
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
)
from engine.character.classes import CLASS_FEATURES, CLASS_HIT_DIE, SUBCLASS_FEATURES
from engine.combat import (
    CombatSide,
    Combatant,
    resolve_attack,
    resolve_attack_with_rolls,
    resolve_spell,
    start_combat,
    use_experimental_elixir,
    use_intimidating_presence,
    use_wholeness_of_body,
)
from engine.conditions import (
    ActiveCondition,
    ConditionType,
    apply_condition,
    has_condition,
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
from engine.spells import SPELL_CATALOG, SpellcasterState
from world.npc import NPCDisposition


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
        margin=total - 10,
    )


def roll_ns(total):
    return SimpleNamespace(total=total, rolls=[total])


class MasteryCompletionTests(unittest.TestCase):
    def test_push_moves_defender_two_cells(self):
        attacker, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=1)
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        attacker.grid_x, attacker.grid_y = 0, 0
        defender.grid_x, defender.grid_y = 1, 0
        weapon = Weapon(
            name="Pike", damage_dice="1d10", damage_type=DamageType.PIERCING,
            weapon_category=WeaponCategory.MARTIAL_MELEE, weight=8, mastery="Push",
        )
        with patch("engine.combat.roll_check", return_value=fake_check(20, raw=20)), \
                patch("engine.combat.roll", return_value=roll_ns(6)):
            result = resolve_attack(attacker, defender, weapon)
        self.assertEqual(result.mastery_effect, "Push")
        self.assertTrue(result.mastery_pushed)
        self.assertEqual((defender.grid_x, defender.grid_y), (3, 0))

    def test_slow_applies_sluggish_condition(self):
        attacker, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=1)
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        weapon = Weapon(
            name="Warhammer", damage_dice="1d8", damage_type=DamageType.BLUDGEONING,
            weapon_category=WeaponCategory.MARTIAL_MELEE, weight=2, mastery="Slow",
        )
        with patch("engine.combat.roll_check", return_value=fake_check(20, raw=20)), \
                patch("engine.combat.roll", return_value=roll_ns(5)):
            result = resolve_attack(attacker, defender, weapon)
        self.assertEqual(result.mastery_effect, "Slow")
        self.assertTrue(has_condition(defender.conditions, ConditionType.SLOWED))

    def test_cleave_follow_up_attack_on_kill(self):
        attacker, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=1)
        first, _ = make_combatant("Goblin1", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY, hp=5)
        second, _ = make_combatant("Goblin2", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        state = start_combat([attacker, first, second])
        weapon = Weapon(
            name="Greataxe", damage_dice="1d12", damage_type=DamageType.SLASHING,
            weapon_category=WeaponCategory.MARTIAL_MELEE, weight=7, mastery="Cleave",
        )
        with patch("engine.combat.roll_check", return_value=fake_check(20, raw=20)), \
                patch("engine.combat.roll", side_effect=[roll_ns(8), roll_ns(6)]):
            result = resolve_attack(attacker, first, weapon, state=state)
        self.assertEqual(first.character.hp, 0)
        self.assertEqual(result.mastery_cleave_target, "Goblin2")
        self.assertEqual(result.mastery_cleave_damage, 9)  # 6 rolled + 3 STR
        self.assertEqual(second.character.hp, 21)

    def test_nick_excludes_ability_modifier(self):
        attacker, _ = make_combatant("Fighter", CharacterClass.FIGHTER, level=1, side=CombatSide.PLAYER)
        victim, _ = make_combatant("Victim", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        dagger = Weapon(
            name="Dagger", damage_dice="1d4", damage_type=DamageType.PIERCING,
            weapon_category=WeaponCategory.SIMPLE_MELEE,
            properties=[WeaponProperty.LIGHT, WeaponProperty.FINESSE],
            weight=1, mastery="Nick",
        )
        hp_before = victim.character.hp
        resolve_attack_with_rolls(
            attacker, victim, dagger, [15], damage_roll_total=4,
            count_attack=False, via_nick=True,
        )
        self.assertEqual(hp_before - victim.character.hp, 4)  # no +2 DEX / +3 STR


class SubclassCompletionTests(unittest.TestCase):
    def test_retaliation_auto_attacks_attacker(self):
        attacker, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=10, side=CombatSide.ENEMY)
        # Plain longsword without Sap mastery, to isolate the retaliation.
        weapon = Weapon(
            name="Longsword", damage_dice="1d8", damage_type=DamageType.SLASHING,
            weapon_category=WeaponCategory.MARTIAL_MELEE, weight=3,
        )
        defender, _ = make_combatant(
            "Berserker", CharacterClass.BARBARIAN, level=10, subclass_key="berserker"
        )
        defender.raging = True
        state = start_combat([attacker, defender])
        with patch("engine.combat.roll_check", return_value=fake_check(20, raw=20)), \
                patch("engine.combat.roll", return_value=roll_ns(5)):
            result = resolve_attack_with_rolls(
                attacker, defender, weapon, [15], damage_roll_total=4,
                state=state, count_attack=False,
            )
        self.assertEqual(result.reaction_by, "Berserker")
        # Retaliation greataxe: 5 rolled + 3 STR + 3 rage bonus (level 10).
        self.assertEqual(result.reaction_damage, 11)
        self.assertTrue(defender.action_budget.reaction_used_this_round)

    def test_intimidating_presence_frightens_once(self):
        barbarian, _ = make_combatant(
            "Berserker", CharacterClass.BARBARIAN, level=14, subclass_key="berserker"
        )
        target, _ = make_combatant("Orc", CharacterClass.FIGHTER, level=14, side=CombatSide.ENEMY)
        with patch("engine.combat.roll_check", return_value=fake_check(1)):
            self.assertTrue(use_intimidating_presence(barbarian, target))
        self.assertTrue(has_condition(target.conditions, ConditionType.FRIGHTENED))
        with self.assertRaises(ValueError):
            use_intimidating_presence(barbarian, target)

    def test_wholeness_of_body_heals(self):
        monk, _ = make_combatant("Monk", CharacterClass.MONK, level=6, subclass_key="open_hand")
        monk.character.hp = 10
        healed = use_wholeness_of_body(monk)
        self.assertEqual(healed, 18)  # 3 * level 6
        self.assertEqual(monk.character.hp, 28)

    def test_experimental_elixir_healing(self):
        artificer, _ = make_combatant(
            "Artificer", CharacterClass.ARTIFICER, level=3, subclass_key="alchemist",
            scores=AbilityScores(STR=10, DEX=12, CON=12, INT=18, WIS=10, CHA=10),
        )
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER, level=3)
        ally.character.hp = 10
        with patch("engine.combat.roll", side_effect=[roll_ns(1), roll_ns(4)]):
            kind = use_experimental_elixir(artificer, ally)
        self.assertEqual(kind, "healing")
        self.assertEqual(ally.character.hp, 18)  # 4 rolled + 4 INT

    def test_natures_ward_immunity(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=10)
        make_caster(caster, ["Suggestion"], {2: 3})
        druid, _ = make_combatant(
            "Druid", CharacterClass.DRUID, level=10, subclass_key="land", side=CombatSide.ENEMY
        )
        with patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Suggestion"], druid)
        self.assertIsNone(result.condition_applied)

    def test_aura_of_devotion_protects_ally(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=10, side=CombatSide.ENEMY)
        make_caster(caster, ["Suggestion"], {2: 3})
        paladin, _ = make_combatant(
            "Paladin", CharacterClass.PALADIN, level=7, subclass_key="devotion"
        )
        ally, _ = make_combatant("Ally", CharacterClass.FIGHTER, level=7)
        state = start_combat([caster, paladin, ally])
        with patch("engine.combat.roll_check", return_value=fake_check(1)):
            result = resolve_spell(caster, SPELL_CATALOG["Suggestion"], ally, state=state)
        self.assertIsNone(result.condition_applied)


class SpellCompletionTests(unittest.TestCase):
    def test_bless_adds_d4_to_attack(self):
        attacker, weapon = make_combatant("Fighter", CharacterClass.FIGHTER, level=1)
        defender, _ = make_combatant("Goblin", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        apply_condition(
            attacker.conditions,
            ActiveCondition(condition_type=ConditionType.BLESSED, source="Bless"),
        )
        with patch("engine.combat.roll_check", return_value=fake_check(15, raw=10)), \
                patch("engine.combat.roll", side_effect=[roll_ns(3), roll_ns(5)]):
            result = resolve_attack(attacker, defender, weapon)
        self.assertEqual(result.bless_die, 3)
        self.assertEqual(result.attack_total, 18)  # 15 (10+5) + 3 bless

    def test_bane_subtracts_from_saving_throw(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=1)
        make_caster(caster, ["Sacred Flame"], {})
        target, _ = make_combatant("Orc", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        apply_condition(
            target.conditions,
            ActiveCondition(condition_type=ConditionType.BANED, source="Bane"),
        )
        save_ok = SimpleNamespace(total=12, rolls=[12], outcome=RollOutcome.SUCCESS, dc=11)
        with patch("engine.combat.roll", side_effect=[roll_ns(5), roll_ns(4)]), \
                patch("engine.combat.roll_check", return_value=save_ok):
            result = resolve_spell(caster, SPELL_CATALOG["Sacred Flame"], target)
        # DC 11: rolled 12 − 4 (Bane) = 8 → failed save, full damage.
        self.assertTrue(result.target_failed_save)
        self.assertEqual(result.damage, 5)

    def test_shield_of_faith_raises_ac(self):
        attacker, weapon = make_combatant("Fighter", CharacterClass.FIGHTER, level=1, side=CombatSide.ENEMY)
        defender, _ = make_combatant("Cleric", CharacterClass.CLERIC, level=1)
        apply_condition(
            defender.conditions,
            ActiveCondition(condition_type=ConditionType.SHIELDED, source="Shield of Faith"),
        )
        result = resolve_attack_with_rolls(
            attacker, defender, weapon, [10], damage_roll_total=4, count_attack=False,
        )
        self.assertEqual(result.ac, 15)  # 13 + 2

    def test_speed_conditions_change_turn_movement(self):
        boosted, _ = make_combatant("Runner", CharacterClass.FIGHTER, level=1)
        apply_condition(
            boosted.conditions,
            ActiveCondition(condition_type=ConditionType.SPEED_BOOSTED, source="Longstrider"),
        )
        state = start_combat([boosted])
        self.assertEqual(boosted.action_budget.movement_remaining_feet, 40)

        slowed, _ = make_combatant("Tired", CharacterClass.FIGHTER, level=1)
        apply_condition(
            slowed.conditions,
            ActiveCondition(condition_type=ConditionType.SLOWED, source="Slow Mastery"),
        )
        start_combat([slowed])
        self.assertEqual(slowed.action_budget.movement_remaining_feet, 20)

    def test_armor_of_agathys_and_false_life_grant_temp_hp(self):
        caster, _ = make_combatant("Caster", CharacterClass.WIZARD, level=5)
        make_caster(caster, ["Armor of Agathys"], {2: 3})
        with patch("engine.combat.consume_material_component"):
            resolve_spell(caster, SPELL_CATALOG["Armor of Agathys"], caster, slot_level=2)
        self.assertEqual(caster.character.temporary_hp, 10)

        caster2, _ = make_combatant("Caster2", CharacterClass.WIZARD, level=5)
        make_caster(caster2, ["False Life"], {2: 3})
        with patch("engine.combat.consume_material_component"), \
                patch("engine.combat.roll", return_value=roll_ns(7)):
            resolve_spell(caster2, SPELL_CATALOG["False Life"], caster2, slot_level=2)
        self.assertEqual(caster2.character.temporary_hp, 7)


class ReactionWindowTests(unittest.TestCase):
    def test_enemy_miss_sets_reaction_offer(self):
        wizard, _ = make_combatant("Wizard", CharacterClass.WIZARD, level=3)
        make_caster(wizard, ["Shield"], {1: 2})
        goblin, weapon = make_combatant(
            "Goblin", CharacterClass.FIGHTER, level=3, side=CombatSide.ENEMY
        )
        state = start_combat([wizard, goblin])
        with patch("engine.combat.roll_check", return_value=fake_check(5, raw=5)):
            result = resolve_attack(goblin, wizard, weapon, state=state)
        self.assertFalse(result.hit)
        self.assertEqual(state.reaction_offer, "Wizard")

    def test_vk_window_open_expire_skip(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = str(Path(temp.name) / "campaign.db")
        with patch("app.vk_combat.DB_PATH", db_path):
            deadline = vk_combat.open_reaction_window(
                999, 42, "Wizard", campaign_id="c1", combat_id="b1", seconds=60,
            )
            window = vk_combat.get_reaction_window(999)
            self.assertIsNotNone(window)
            self.assertEqual(window["user_id"], 42)
            self.assertFalse(window["expired"])
            with self.assertRaises(ValueError):
                vk_combat.skip_reaction(999, 7)  # someone else's window
            with patch("app.vk_combat.time.time", return_value=deadline + 1):
                expired = vk_combat.get_reaction_window(999, consume_expired=False)
                self.assertTrue(expired["expired"])
                text = vk_combat.skip_reaction(999, 42)
                self.assertIn("истекло", text)
            self.assertIsNone(vk_combat.get_reaction_window(999))


class WorldTickTests(unittest.TestCase):
    def test_disposition_inference_and_ladder(self):
        self.assertEqual(infer_disposition_shift("Благодарю тебя, друг мой!"), 2)
        self.assertEqual(infer_disposition_shift("Убирайся вон отсюда, предатель!"), -2)
        self.assertEqual(infer_disposition_shift("Хм."), 0)
        npc = SimpleNamespace(disposition=NPCDisposition.NEUTRAL)
        apply_disposition_shift(npc, 5)
        self.assertEqual(npc.disposition, NPCDisposition.ALLIED)
        apply_disposition_shift(npc, -9)
        self.assertEqual(npc.disposition, NPCDisposition.HOSTILE)

    def test_tick_advances_goal_and_faction_clock(self):
        npc = SimpleNamespace(
            name="Эдда", goal="Найти пропавшего брата", disposition=NPCDisposition.NEUTRAL
        )
        session = SimpleNamespace(
            campaign=SimpleNamespace(id="camp1"),
            npcs={"Эдда": npc},
            current_location=SimpleNamespace(npcs_present=["Эдда"]),
        )
        journaled = []
        adjusted = []
        with patch("app.world_ticks.roll", return_value=SimpleNamespace(rolls=[20], total=20)), \
                patch("app.campaign_memory.add_journal_entry", side_effect=lambda *a, **k: journaled.append(a)), \
                patch("app.factions.list_clocks", return_value=[{"id": 3, "name": "Культ", "status": "active"}]), \
                patch("app.factions.adjust_clock", side_effect=lambda *a, **k: adjusted.append(a)), \
                patch("app.characters.get_active_character", return_value=None):
            notes = tick_world(
                session=session, peer_id=9001, user_id=42,
                npc_name="Эдда", dialogue="Благодарю тебя, друг мой!",
                db_factory=None,
            )
        self.assertEqual(npc.disposition, NPCDisposition.ALLIED)
        self.assertTrue(any("Эдда" in note for note in notes))
        self.assertTrue(journaled)
        self.assertEqual(adjusted, [("camp1", 3, 1)])


class MemoryPriorityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()
        characters.init_characters()
        campaign_memory.bind_peer_to_campaign(9001, "campaign-a", self.db_path)

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_quest_fact_outranks_message_and_plain_fact(self):
        campaign_memory.save_message(
            9001, "user", "Я осмотрел маяк и поднялся наверх.", self.db_path,
        )
        campaign_memory.add_world_fact(
            9001, "мир", "Старый маяк стоит на скале у моря.", self.db_path,
        )
        campaign_memory.add_journal_entry(
            9001, "квест", "Квест: маяк требует ремонта, доложи старосте.", self.db_path,
        )
        hits = campaign_memory.search_campaign_memory(
            "campaign-a", "маяк", db_path=self.db_path, limit=5,
        )
        self.assertTrue(hits)
        self.assertIn("Квест", hits[0]["text"])
        self.assertEqual(hits[0]["source"], "fact")


class MapRenderTests(unittest.TestCase):
    def test_campaign_map_renders_png(self):
        image = render_campaign_map(
            [
                {"name": "Воронец", "connections": ["Тракт"]},
                {"name": "Тракт", "connections": ["Воронец", "Каменный Зуб"]},
                {"name": "Каменный Зуб", "connections": ["Тракт"]},
            ],
            "Воронец",
        )
        self.assertTrue(image.startswith(b"\x89PNG"))
        self.assertGreater(len(image), 2000)

    def test_campaign_map_text_fallback(self):
        text = render_campaign_map_text(
            [
                {"name": "Воронец", "connections": ["Тракт"]},
                {"name": "Тракт", "connections": ["Воронец"]},
            ],
            "Тракт",
        )
        self.assertIn("Воронец", text)
        self.assertIn("вы здесь", text)
        self.assertIn("scope photos", text)


class DuplicateTurnTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_queued_duplicate_detected_despite_case_and_punctuation(self):
        from app import turn_queue

        turn_queue.enqueue_turn(2000000002, 42, "я срезаю кинжалом канат с мачты и кладу к себе в рюкзак")
        found = turn_queue.find_duplicate_turn(
            2000000002, 42, "Я срезаю кинжалом канат с мачты и кладу к себе в рюкзак!"
        )
        self.assertIsNotNone(found)
        self.assertIsNone(
            turn_queue.find_duplicate_turn(2000000002, 42, "я иду к старосте")
        )

    def test_recent_answered_duplicate_window(self):
        import main as main_module

        main_module._RECENT_ANSWERED_TURNS.clear()
        self.addCleanup(main_module._RECENT_ANSWERED_TURNS.clear)
        main_module._record_answered_turn(1, 42, "осмотрись", now=1000.0)
        self.assertTrue(main_module._is_recent_duplicate_turn(1, 42, "Осмотрись!", now=1100.0))
        self.assertFalse(main_module._is_recent_duplicate_turn(1, 42, "осмотрись", now=2000.0))
        self.assertFalse(main_module._is_recent_duplicate_turn(1, 43, "осмотрись", now=1100.0))


class DeterministicMoveTests(unittest.TestCase):
    def test_simple_move_bypasses_model(self):
        from ai.interpreter import Interpreter
        from engine.validators import ActionType

        class ExplodingClient:
            def chat_json(self, *args, **kwargs):  # pragma: no cover
                raise AssertionError("model must not be called for a clear move")

        from ai.scene_context import SceneContext

        scene = SceneContext(
            location_name="Воронец",
            location_description="город",
            visible_exits=["Староста", "Рынок Воронца", "Пристань", "Травница"],
        )
        interpreter = Interpreter(ExplodingClient())
        action = interpreter.interpret("я иду к старосте", "Мефисто", scene)
        self.assertEqual(action.action_type, ActionType.MOVE)
        self.assertEqual(action.target_name, "Староста")
        action2 = interpreter.interpret("я иду к травнице Эдде", "Мефисто", scene)
        self.assertEqual(action2.target_name, "Травница")
        # Воронец is not a direct exit from Корабль — deterministic recovery
        # must not teleport; it falls through to the model (which explodes).
        with self.assertRaises(AssertionError):
            interpreter.interpret(
                "мы идем обратно в деревню Воронец", "Мефисто",
                SceneContext(
                    location_name="Корабль", location_description="палуба",
                    visible_exits=["Пристань"],
                ),
            )


class PersuasionCheckIssuanceTests(unittest.TestCase):
    def test_seduction_attempt_infers_persuasion(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("Красота, прямо как ты, Эдда (пытаюсь соблазнить)")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "убеждение")
        self.assertIsNone(infer_skill_check("я не пытаюсь соблазнить Эдду"))

    def test_narrator_roll_request_without_dc_still_issues_check(self):
        import main as main_module

        answer = (
            "Эдда: «Ох, Мефисто, обход стен — это служба, а не купание». "
            "Брось проверку Убеждения (Харизма), "
        )
        detected = main_module.detect_pending_check_from_answer(answer, {"id": 7})
        self.assertIsNotNone(detected)
        skill_key, dc, character_id, _reason = detected
        self.assertEqual(skill_key, "убеждение")
        self.assertEqual(dc, 12)
        self.assertEqual(character_id, 7)


class DeterministicCastleMoveTests(unittest.TestCase):
    GRAPH = {
        "Травница": ["Воронец", "Рынок Воронца"],
        "Рынок Воронца": ["Воронец", "Травница"],
        "Воронец": ["Травница", "Рынок Воронца", "Старый замок", "Староста"],
        "Староста": ["Воронец"],
        "Старый замок": ["Воронец"],
    }

    def test_castle_path_from_travnica_and_market(self):
        from app.realm_service import resolve_deterministic_move

        self.assertEqual(
            resolve_deterministic_move(
                "я иду к замку", locations=self.GRAPH, npc_locations={},
                current_name="Травница",
            ),
            ["Травница", "Воронец", "Старый замок"],
        )
        self.assertEqual(
            resolve_deterministic_move(
                "я иду в старый замок", locations=self.GRAPH, npc_locations={},
                current_name="Рынок Воронца",
            ),
            ["Рынок Воронца", "Воронец", "Старый замок"],
        )

    def test_combined_and_statement_phrases_fall_through(self):
        from app.realm_service import resolve_deterministic_move

        self.assertIsNone(resolve_deterministic_move(
            "я иду к травнице чтобы купить лечебные травы",
            locations=self.GRAPH, npc_locations={}, current_name="Воронец",
        ))
        self.assertIsNone(resolve_deterministic_move(
            "я в старом замке",
            locations=self.GRAPH, npc_locations={}, current_name="Воронец",
        ))


class TieredDcTests(unittest.TestCase):
    def test_easy_wording_dc8(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я легко осматриваю комнату")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 8)

    def test_trivial_wording_dc5(self):
        from app.checks import infer_skill_check, tier_dc_for_text

        check = infer_skill_check("я проще простого осматриваю комнату")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 5)
        self.assertEqual(tier_dc_for_text("задача пустяковая, без труда"), 5)

    def test_standard_wording_dc10(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я внимательно осматриваю комнату")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 10)

    def test_default_dc_is_moderate_12_not_flat_15(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я осматриваю комнату")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 12)

    def test_hard_wording_dc15(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я перепрыгиваю через опасную пропасть")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 15)

    def test_contested_guard_dc18(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я крадусь мимо стражника")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "скрытность")
        self.assertEqual(check.dc, 18)

    def test_lockpick_stays_dc15_consistent_with_doors(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я вскрываю замок отмычкой")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 15)
        hard = infer_skill_check("я взламываю сложный замок отмычкой")
        self.assertIsNotNone(hard)
        self.assertEqual(hard.dc, 18)

    def test_force_door_dc15_consistent_with_doors(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я выбиваю дверь силой")
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 15)

    def test_explicit_dc_still_wins(self):
        from app.checks import infer_skill_check

        check = infer_skill_check("я крадусь к двери", dc=17)
        self.assertIsNotNone(check)
        self.assertEqual(check.dc, 17)

    def test_detector_tiers_when_narrator_hides_dc(self):
        import main as main_module

        detected = main_module.detect_pending_check_from_answer(
            "Магнус упирается в железную дверь. Брось проверку Атлетики — "
            "это очень сложно, дверь почти не поддаётся.",
            {"id": 42},
        )
        self.assertIsNotNone(detected)
        self.assertEqual(detected[0], "атлетика")
        self.assertEqual(detected[1], 18)


if __name__ == "__main__":
    unittest.main()
