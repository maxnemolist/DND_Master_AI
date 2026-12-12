"""Боевые улучшения: стабилизация умирающего союзника и действие Помощь.

За столом партия почти всегда вмешивается, когда товарищ падает на 0 ХП:
кто-то тратит действие и зажимает рану (Медицина, КС 10). В VK такого
действия не было вовсе, а боевое действие Помощь было недостижимо —
ветка `/бой помощь` всегда печатала справку.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from app import characters, vk_combat
from engine.character import (
    Ability,
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
)
from engine.combat import CombatSide, Combatant, CombatState
from engine.conditions import ConditionType
from engine.inventory import create_inventory


def _character(name: str, hp: int = 20, wisdom: int = 14) -> Character:
    return Character(
        name=name,
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=3,
        ability_scores=AbilityScores(
            STR=14, DEX=12, CON=14, INT=10, WIS=wisdom, CHA=10,
        ),
        hp=hp,
        max_hp=max(1, hp if hp > 0 else 20),
        ac=13,
        speed=30,
        proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="1d10",
        size=Size.MEDIUM,
    )


def _combatant(name: str, side: CombatSide, hp: int = 20, **kwargs) -> Combatant:
    return Combatant(
        name=name,
        side=side,
        character=_character(name, hp=hp, **kwargs),
        inventory=create_inventory(),
        vk_user_id=100 if side == CombatSide.PLAYER else None,
    )


class StabilizeAllyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "campaign.db")
        for module in (characters, vk_combat):
            patcher = patch.object(module, "DB_PATH", self.db)
            patcher.start()
            self.addCleanup(patcher.stop)
        vk_combat.init_combat_storage()

    def _state(self, downed_hp: int = 0, successes: int = 0):
        healer = _combatant("Магнус", CombatSide.PLAYER)
        healer.vk_user_id = 100
        downed = _combatant("Гном", CombatSide.PLAYER, hp=downed_hp)
        downed.vk_user_id = 200
        downed.death_saves.successes = successes
        enemy = _combatant("Гоблин", CombatSide.ENEMY)
        state = CombatState(
            combatants=[healer, downed, enemy], current_turn_index=0,
        )
        session = SimpleNamespace(
            combat_state=state,
            current_location=None,
            campaign=SimpleNamespace(id="campaign-stabilize"),
        )
        return SimpleNamespace(), session, state

    def _patched(self, state_bundle):
        return patch.object(vk_combat, "_combat_state", return_value=state_bundle)

    def test_dying_ally_can_be_stabilized_on_a_successful_check(self):
        service, session, state = self._state()
        with self._patched((service, session, state)), \
                patch.object(vk_combat, "_persist"), \
                patch.object(vk_combat, "_run_npc_turns", return_value=[]):
            announce = vk_combat.stabilize_ally(1000, 100, "Гном")
            self.assertIn("Медицины", announce)
            self.assertIn("КС 10", announce)
            # Медицина = МДР +2 без владения; 12 + 2 = 14 >= 10.
            result = vk_combat.process_stabilize_roll(1000, 100, [12])
        self.assertIn("стабилизирует", result)
        downed = next(c for c in state.combatants if c.name == "Гном")
        self.assertEqual(downed.death_saves.successes, 3)
        self.assertEqual(downed.death_saves.failures, 0)
        self.assertEqual(downed.character.hp, 0)
        self.assertTrue(downed.is_alive)

    def test_failed_check_leaves_the_ally_dying(self):
        service, session, state = self._state()
        with self._patched((service, session, state)), \
                patch.object(vk_combat, "_persist"), \
                patch.object(vk_combat, "_run_npc_turns", return_value=[]):
            vk_combat.stabilize_ally(1000, 100, "Гном")
            result = vk_combat.process_stabilize_roll(1000, 100, [1])
        self.assertIn("не справляется", result)
        downed = next(c for c in state.combatants if c.name == "Гном")
        # Союзник остался умирающим: ход перешёл дальше, и движок кидает
        # за него спасброски от смерти, но стабилизации не произошло.
        self.assertLess(downed.death_saves.successes, 3)

    def test_stabilization_costs_the_action(self):
        service, session, state = self._state()
        with self._patched((service, session, state)), \
                patch.object(vk_combat, "_persist"), \
                patch.object(vk_combat, "_run_npc_turns", return_value=[]):
            vk_combat.stabilize_ally(1000, 100, "Гном")
            vk_combat.process_stabilize_roll(1000, 100, [15])
        healer = next(c for c in state.combatants if c.name == "Магнус")
        self.assertTrue(healer.action_budget.action_used)

    def test_conscious_ally_cannot_be_stabilized(self):
        service, session, state = self._state(downed_hp=12)
        with self._patched((service, session, state)):
            with self.assertRaises(ValueError) as error:
                vk_combat.stabilize_ally(1000, 100, "Гном")
        self.assertIn("в сознании", str(error.exception))

    def test_already_stabilized_ally_is_rejected(self):
        service, session, state = self._state(successes=3)
        with self._patched((service, session, state)):
            with self.assertRaises(ValueError) as error:
                vk_combat.stabilize_ally(1000, 100, "Гном")
        self.assertIn("уже стабилизирован", str(error.exception))

    def test_self_stabilization_is_rejected(self):
        service, session, state = self._state()
        with self._patched((service, session, state)):
            with self.assertRaises(ValueError):
                vk_combat.stabilize_ally(1000, 100, "Магнус")

    def test_unknown_target_is_reported(self):
        service, session, state = self._state()
        with self._patched((service, session, state)):
            with self.assertRaises(ValueError) as error:
                vk_combat.stabilize_ally(1000, 100, "Эдда")
        self.assertIn("нет участника", str(error.exception))

    def test_attack_roll_is_routed_to_the_stabilize_check(self):
        service, session, state = self._state()
        with self._patched((service, session, state)), \
                patch.object(vk_combat, "_persist"), \
                patch.object(vk_combat, "_run_npc_turns", return_value=[]):
            vk_combat.stabilize_ally(1000, 100, "Гном")
            # Игрок отправляет обычный /бросок атака N — он должен попасть
            # в проверку Медицины, а не в атаку.
            result = vk_combat.process_attack_roll(1000, 100, [18])
        self.assertIn("стабилизирует", result)

    def test_roll_without_a_pending_check_is_rejected(self):
        service, session, state = self._state()
        with self._patched((service, session, state)):
            with self.assertRaises(ValueError):
                vk_combat.process_stabilize_roll(1000, 100, [10])

    def test_roll_must_be_a_single_d20(self):
        service, session, state = self._state()
        with self._patched((service, session, state)):
            vk_combat.stabilize_ally(1000, 100, "Гном")
            with self.assertRaises(ValueError):
                vk_combat.process_stabilize_roll(1000, 100, [10, 12])
            with self.assertRaises(ValueError):
                vk_combat.process_stabilize_roll(1000, 100, [25])


class BattleHelpRoutingTests(unittest.TestCase):
    def test_bare_help_prints_the_command_list(self):
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(text)), \
                patch.object(main.vk_combat, "help_action") as help_action:
            main.handle_battle_command(100, 1000, "/бой помощь")
        help_action.assert_not_called()
        self.assertIn("БОЙ: ЧТО МОЖНО СДЕЛАТЬ", sent[0])

    def test_help_with_a_target_performs_the_help_action(self):
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(text)), \
                patch.object(
                    main.vk_combat, "help_action", return_value="🤝 помощь",
                ) as help_action:
            main.handle_battle_command(100, 1000, "/бой помощь Гоблин")
        help_action.assert_called_once_with(1000, 100, "Гоблин")
        self.assertEqual(sent, ["🤝 помощь"])

    def test_stabilize_without_a_target_explains_the_format(self):
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(text)):
            main.handle_battle_command(100, 1000, "/бой стабилизировать")
        self.assertIn("Формат", sent[0])

    def test_stabilize_routes_to_the_combat_adapter(self):
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(text)), \
                patch.object(
                    main.vk_combat, "stabilize_ally", return_value="🩹 ок",
                ) as stabilize:
            main.handle_battle_command(100, 1000, "/бой стабилизировать Гном")
        stabilize.assert_called_once_with(1000, 100, "Гном")
        self.assertEqual(sent, ["🩹 ок"])

    def test_help_text_lists_the_tactical_actions(self):
        text = main._battle_help_text()
        for command in (
            "/бой захват", "/бой толчок", "/бой помощь", "/бой стабилизировать",
            "/бой отход", "/бой готовность", "/бой встать", "/бой вырваться",
            "/бой идти", "/бой вторая-атака",
        ):
            self.assertIn(command, text)


class DyingAllyVisibilityTests(unittest.TestCase):
    def _state_with_dying_ally(self):
        healer = _combatant("Магнус", CombatSide.PLAYER)
        downed = _combatant("Гном", CombatSide.PLAYER, hp=0)
        downed.vk_user_id = 200
        downed.death_saves.failures = 2
        enemy = _combatant("Гоблин", CombatSide.ENEMY)
        return CombatState(
            combatants=[healer, downed, enemy], current_turn_index=0,
        )

    def test_initiative_text_flags_the_dying_ally(self):
        state = self._state_with_dying_ally()
        with patch.object(vk_combat, "_get_pending", return_value=None), \
                patch.object(vk_combat.party, "get_party", return_value=[]):
            text = vk_combat._initiative_text(state, 1000)
        self.assertIn("УМИРАЕТ", text)
        self.assertIn("/бой стабилизировать Гном", text)
        self.assertIn("СРОЧНО", text)

    def test_stabilized_ally_is_shown_as_stabilized(self):
        state = self._state_with_dying_ally()
        next(c for c in state.combatants if c.name == "Гном").death_saves.successes = 3
        with patch.object(vk_combat, "_get_pending", return_value=None), \
                patch.object(vk_combat.party, "get_party", return_value=[]):
            text = vk_combat._initiative_text(state, 1000)
        self.assertIn("стабилизирован", text)
        self.assertNotIn("УМИРАЕТ", text)

    def test_keyboard_offers_a_rescue_button(self):
        state = self._state_with_dying_ally()
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(
                    main.vk_combat, "_combat_state", return_value=(None, None, state),
                ), \
                patch.object(main.party, "get_party", return_value=[]), \
                patch.object(main.vk_combat, "get_reaction_window", return_value=None):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("🩹 Спасти Гном", labels)

    def test_no_rescue_button_when_nobody_is_dying(self):
        healer = _combatant("Магнус", CombatSide.PLAYER)
        enemy = _combatant("Гоблин", CombatSide.ENEMY)
        state = CombatState(combatants=[healer, enemy], current_turn_index=0)
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(
                    main.vk_combat, "_combat_state", return_value=(None, None, state),
                ), \
                patch.object(main.party, "get_party", return_value=[]), \
                patch.object(main.vk_combat, "get_reaction_window", return_value=None):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertFalse(any(label.startswith("🩹") for label in labels))


class UnconsciousConditionTests(unittest.TestCase):
    def test_stabilized_combatant_no_longer_rolls_death_saves(self):
        from engine.combat import is_downed

        downed = _combatant("Гном", CombatSide.PLAYER, hp=0)
        self.assertTrue(is_downed(downed))
        downed.death_saves.successes = 3
        self.assertFalse(is_downed(downed))

    def test_unconscious_condition_is_not_removed_by_stabilization(self):
        # Стабилизированный персонаж остаётся без сознания — это важно
        # для правил: он не действует, пока не получит лечение.
        from engine.conditions import ActiveCondition, apply_condition, has_condition

        downed = _combatant("Гном", CombatSide.PLAYER, hp=0)
        apply_condition(
            downed.conditions,
            ActiveCondition(condition_type=ConditionType.UNCONSCIOUS, source="damage"),
        )
        downed.death_saves.successes = 3
        self.assertTrue(has_condition(downed.conditions, ConditionType.UNCONSCIOUS))


if __name__ == "__main__":
    unittest.main()
