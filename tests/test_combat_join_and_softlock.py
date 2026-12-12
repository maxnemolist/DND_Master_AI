"""Tests for the combat update of 2026-12-09:

1. ``app.vk_combat.join_combat`` — a party member joining an already-active
   combat (rolled initiative, inserted into the turn order without resetting
   the round, and the current-turn index adjusted so the joiner acts first
   when their initiative warrants it).
2. The anti-softlock streak in ``bot.combat_turn_manager.TurnManager`` —
   two consecutive non-consuming actions by the same combatant force the
   turn to advance so a single player cannot soft-lock combat by spamming
   QUESTION / LOOK / free actions.
"""

from __future__ import annotations

import importlib.util
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import character_builder, vk_combat
from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import CombatSide, CombatState, Combatant
from engine.inventory import create_inventory


def _character(name: str, hp: int = 40, ac: int = 12) -> Character:
    return Character(
        name=name,
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=3,
        ability_scores=AbilityScores(STR=14, DEX=12, CON=14, INT=10, WIS=10, CHA=10),
        hp=hp,
        max_hp=hp,
        ac=ac,
        speed=30,
        proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="1d10",
        size=Size.MEDIUM,
    )


def _enemy(name: str, initiative: int) -> Combatant:
    c = _character(name)
    c.ability_scores = AbilityScores(STR=14, DEX=12, CON=14, INT=10, WIS=10, CHA=10)
    return Combatant(
        name=name,
        side=CombatSide.ENEMY,
        character=c,
        inventory=create_inventory(),
        initiative=initiative,
    )


def _player(name: str, initiative: int) -> Combatant:
    c = _character(name)
    return Combatant(
        name=name,
        side=CombatSide.PLAYER,
        character=c,
        inventory=create_inventory(),
        initiative=initiative,
        vk_user_id=100,
    )


def _member(user_id: int = 100, char_id: int = 6) -> dict:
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
    data["level"] = "6"
    data["game_state"].update({"current_hp": 100, "max_hp": 100})
    return {"id": char_id, "user_id": user_id, "name": data["name"], "data": data, "peer_id": None}


class JoinCombatTests(unittest.TestCase):
    def test_combat_session_loads_only_the_requested_player(self):
        first = _member(user_id=100, char_id=6)
        second = _member(user_id=200, char_id=7)
        session = SimpleNamespace()
        with patch.object(
            vk_combat.party, "get_party", return_value=[first, second]
        ), patch.object(
            vk_combat,
            "_build_player_character",
            return_value=(_character("Фея-Варвар"), create_inventory(), None, "Меч"),
        ) as build:
            members, character_ids = vk_combat._load_party_into_session(
                1000, session, user_ids={200}
            )
        self.assertEqual([member["user_id"] for member in members], [200])
        self.assertEqual(character_ids, {200: 7})
        self.assertEqual(list(session.characters), [200])
        build.assert_called_once_with(second)

    def test_party_hydration_restores_campaign_inventory_after_restart(self):
        member = _member(user_id=100, char_id=6)
        session = SimpleNamespace(
            campaign=SimpleNamespace(id="campaign-test"),
        )
        stored_inventory = (
            '{"items":[{"name":"связка тыкв","item_type":"Adventuring Gear",'
            '"weight":0.5,"description":"Ramassé dans Сарай."}],'
            '"equipped":{},"attuned":[],"gold":0}'
        )

        class FakeDb:
            def execute(self, _statement):
                return SimpleNamespace(
                    scalar_one_or_none=lambda: SimpleNamespace(
                        inventory_json=stored_inventory,
                    )
                )

            def close(self):
                pass

        with patch.object(
            vk_combat.party, "get_party", return_value=[member]
        ), patch.object(
            vk_combat,
            "_build_player_character",
            return_value=(_character("Фея-Варвар"), create_inventory(), None, "Меч"),
        ):
            vk_combat._load_party_into_session(
                1000, session, db_factory=FakeDb,
            )

        self.assertEqual(
            [item.name for item in session.inventories[100].items],
            ["связка тыкв"],
        )

    def _run_join(self, state, member, initiative):
        service = SimpleNamespace()
        session = SimpleNamespace(combat_state=state, current_location=None)
        peer_id = 1000
        with patch.object(vk_combat, "_combat_state", return_value=(service, session, state)), \
                patch.object(vk_combat.party, "get_party", return_value=[member]), \
                patch.object(vk_combat.characters, "get_game_state",
                             return_value=member["data"]["game_state"]), \
                patch.object(vk_combat.characters, "update_character_data"), \
                patch.object(vk_combat, "roll_initiative",
                             side_effect=lambda c: setattr(c, "initiative", initiative) or c), \
                patch.object(vk_combat, "_persist") as persist:
            message = vk_combat.join_combat(peer_id, user_id=int(member["user_id"]))
        return message, session, persist

    def test_already_participating(self):
        state = CombatState(combatants=[_enemy("Гоблин", 20)])
        state.combatants[0].vk_user_id = 100
        member = _member()
        message, _session, _persist = self._run_join(state, member, 15)
        self.assertIn("Ты уже участвуешь в бою", message)

    def test_legacy_participant_without_id_is_not_duplicated(self):
        # A stored combatant from before stable ids: matched by name so a
        # second join does not add a duplicate.
        ghost = _player("Фея-Варвар", 15)
        ghost.vk_user_id = None
        state = CombatState(combatants=[ghost])
        member = _member()
        message, _session, _persist = self._run_join(state, member, 5)
        self.assertIn("Ты уже участвуешь в бою", message)
        self.assertEqual(len(state.combatants), 1)

    def test_not_in_party(self):
        state = CombatState(combatants=[_enemy("Гоблин", 20)])
        member = _member()
        service = SimpleNamespace()
        session = SimpleNamespace(combat_state=state, current_location=None)
        with patch.object(vk_combat, "_combat_state", return_value=(service, session, state)), \
                patch.object(vk_combat.party, "get_party", return_value=[]):
            message = vk_combat.join_combat(1000, int(member["user_id"]))
        self.assertIn("Ты не зарегистрирован в партии", message)

    def test_lower_initiative_keeps_current_turn(self):
        # Enemy (init 20) acts first; joiner (init 15) must slot in after.
        enemy = _enemy("Гоблин", 20)
        state = CombatState(combatants=[enemy], current_turn_index=0)
        member = _member()
        message, session, persist = self._run_join(state, member, 15)
        self.assertEqual([c.name for c in state.combatants], [enemy.name, member["name"]])
        self.assertEqual(state.current_turn_index, 0)
        self.assertEqual(vk_combat.get_current_combatant(state).name, enemy.name)
        self.assertIn(enemy.name, message)
        self.assertIn(f"Следующий ход: {enemy.name}", message)
        persist.assert_called_once()

    def test_higher_initiative_becomes_current(self):
        # Joiner (init 25) out-rolls the current enemy (init 10) → acts next.
        enemy = _enemy("Гоблин", 10)
        state = CombatState(combatants=[enemy], current_turn_index=0)
        member = _member()
        message, session, persist = self._run_join(state, member, 25)
        self.assertEqual([c.name for c in state.combatants], [member["name"], enemy.name])
        self.assertEqual(state.current_turn_index, 0)
        self.assertEqual(vk_combat.get_current_combatant(state).name, member["name"])
        self.assertIn(f"Следующий ход: {member['name']}", message)
        persist.assert_called_once()

    def test_slots_in_ahead_of_mid_turn_combatant(self):
        # Enemy A (20) acts, then enemy B (15) is current; joiner (18) acts
        # before B but after A.
        a = _enemy("ГоблинА", 20)
        b = _enemy("ГоблинБ", 15)
        state = CombatState(combatants=[a, b], current_turn_index=1)
        member = _member()
        message, session, persist = self._run_join(state, member, 18)
        self.assertEqual(
            [c.name for c in state.combatants],
            [a.name, member["name"], b.name],
        )
        self.assertEqual(state.current_turn_index, 1)
        self.assertEqual(vk_combat.get_current_combatant(state).name, member["name"])
        persist.assert_called_once()

    def test_rolls_initiative_and_does_not_reset_round(self):
        enemy = _enemy("Гоблин", 20)
        state = CombatState(combatants=[enemy], current_turn_index=0, round_number=3)
        member = _member()
        message, _session, _persist = self._run_join(state, member, 5)
        joiner = next(c for c in state.combatants if c.vk_user_id == member["user_id"])
        self.assertEqual(joiner.initiative, 5)
        self.assertEqual(state.round_number, 3)

    def test_join_does_not_interrupt_a_pending_roll(self):
        enemy = _enemy("Гоблин", 10)
        current = _player("Другой герой", 8)
        current.vk_user_id = 101
        state = CombatState(combatants=[enemy, current], current_turn_index=1)
        member = _member()
        service = SimpleNamespace()
        session = SimpleNamespace(combat_state=state, current_location=None)
        with patch.object(vk_combat, "_combat_state", return_value=(service, session, state)), \
                patch.object(vk_combat.party, "get_party", return_value=[member]), \
                patch.object(vk_combat.characters, "get_game_state",
                             return_value=member["data"]["game_state"]), \
                patch.object(vk_combat.characters, "update_character_data"), \
                patch.object(vk_combat, "roll_initiative",
                             side_effect=lambda c: setattr(c, "initiative", 25) or c), \
                patch.object(vk_combat, "_get_pending", return_value=(101, "attack", {})), \
                patch.object(vk_combat, "_persist"):
            vk_combat.join_combat(1000, int(member["user_id"]))
        self.assertIs(vk_combat.get_current_combatant(state), current)


class BattleCommandRoutingTests(unittest.TestCase):
    """``/бой присоединиться`` must reach the VK adapter through ``main``."""

    def test_join_command_dispatches_to_join_combat(self):
        import main

        sent: list[str] = []
        with patch.object(vk_combat, "join_combat", return_value="OK-join") as join, \
                patch("main.send_message", side_effect=lambda peer, text: sent.append(text)):
            main.handle_battle_command(100, 1000, "/бой присоединиться")
        join.assert_called_once_with(1000, 100)
        self.assertEqual(sent, ["OK-join"])

    def test_join_aliases_dispatch(self):
        import main

        for command in ("/бой вступить", "/бой join"):
            sent: list[str] = []
            with patch.object(vk_combat, "join_combat", return_value="OK") as join, \
                    patch("main.send_message", side_effect=lambda peer, text: sent.append(text)):
                main.handle_battle_command(100, 1000, command)
            join.assert_called_once_with(1000, 100)
            self.assertEqual(sent, ["OK"])

    def test_start_command_passes_only_the_starter_identity(self):
        import main

        with patch("main.vk_sessions.is_session_active", return_value=True), \
                patch.object(vk_combat, "start_combat", return_value="Started") as start, \
                patch("main.send_message") as send:
            main.handle_battle_command(100, 1000, "/бой начать Гоблин")
        start.assert_called_once_with(
            1000, ["Гоблин"], user_id=100
        )
        send.assert_called_once_with(1000, "Started")

    def test_help_mentions_initiative_button(self):
        import main

        sent: list[str] = []
        with patch("main.send_message", side_effect=lambda peer, text: sent.append(text)):
            main.handle_battle_command(100, 1000, "/бой помощь")
        self.assertTrue(any("инициативу" in text for text in sent))

    def test_active_combat_keyboard_exposes_initiative_button(self):
        import json

        import main

        hero = _player("Hero", 20)
        goblin = _enemy("Goblin", 10)
        state = CombatState(combatants=[hero, goblin], current_turn_index=0)
        # A party member who is not yet in the fight keeps the button visible.
        waiting = [{"user_id": 200, "name": "Опоздавший"}]
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), \
                patch.object(main.party, "get_party", return_value=waiting):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        buttons = [button for row in keyboard["buttons"] for button in row]
        labels = [button["action"]["label"] for button in buttons]
        self.assertIn("⚔️ Присоединиться к бою", labels)
        init_payload = next(
            json.loads(button["action"]["payload"])
            for button in buttons
            if button["action"]["label"] == "⚔️ Присоединиться к бою"
        )
        self.assertEqual(init_payload.get("command"), "/бой присоединиться")
        # The button payload resolves back to the backend command.
        with patch.object(vk_combat, "_combat_state", return_value=(None, None, state)):
            self.assertEqual(
                main.menu_command_from_message({"payload": init_payload}, 123),
                "/бой присоединиться",
            )

    def test_initiative_button_visible_during_enemy_turn(self):
        import main

        hero = _player("Hero", 10)
        goblin = _enemy("Goblin", 20)
        # Enemy acts first: the initiative button must still be offered to PCs.
        state = CombatState(combatants=[goblin, hero], current_turn_index=0)
        waiting = [{"user_id": 200, "name": "Опоздавший"}]
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), \
                patch.object(main.party, "get_party", return_value=waiting):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("⚔️ Присоединиться к бою", labels)

    def test_initiative_button_hidden_when_everyone_joined(self):
        import main

        hero = _player("Hero", 20)  # vk_user_id=100
        goblin = _enemy("Goblin", 10)
        state = CombatState(combatants=[goblin, hero], current_turn_index=1)
        # The only party member is already in the initiative order.
        party_now = [{"user_id": 100, "name": "Hero"}]
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), \
                patch.object(main.party, "get_party", return_value=party_now):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertNotIn("⚔️ Присоединиться к бою", labels)

    def test_initiative_button_uses_stable_ids_not_duplicate_names(self):
        import main

        hero = _player("Same Name", 20)
        state = CombatState(combatants=[hero], current_turn_index=0)
        waiting = [{"user_id": 200, "name": "Same Name"}]
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), \
                patch.object(main.party, "get_party", return_value=waiting):
            keyboard = main.make_navigation_keyboard(peer_id=123)
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("⚔️ Присоединиться к бою", labels)

    def test_initiative_hidden_without_combat(self):
        import main

        with patch.object(vk_combat, "_combat_state",
                          side_effect=ValueError("Сейчас боя нет")):
            labels = [
                button["action"]["label"]
                for row in main.make_navigation_keyboard(peer_id=123)["buttons"]
                for button in row
            ]
        self.assertNotIn("⚔️ Присоединиться к бою", labels)


@unittest.skipUnless(
    importlib.util.find_spec("discord") is not None,
    "bot.combat_turn_manager is the legacy Discord frontend; discord.py is "
    "not part of requirements.txt for the VK runtime.",
)
class NonConsumingStreakTests(unittest.TestCase):
    def _manager(self):
        from bot.combat_turn_manager import TurnManager

        return TurnManager(
            channel=object(),
            session=SimpleNamespace(),
            pipeline_factory=lambda: None,
        )

    def test_first_non_consuming_action_does_not_advance(self):
        tm = self._manager()
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))

    def test_second_consecutive_action_advances(self):
        tm = self._manager()
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))
        self.assertTrue(tm._non_consuming_streak_reached("Alice"))

    def test_actor_change_resets_streak(self):
        tm = self._manager()
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))
        # Bob's first action is a new actor → no forced advance.
        self.assertFalse(tm._non_consuming_streak_reached("Bob"))
        self.assertTrue(tm._non_consuming_streak_reached("Bob"))

    def test_reset_clears_streak(self):
        tm = self._manager()
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))
        tm._reset_non_consuming_streak()
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))

    def test_advance_is_once_then_streak_restarts(self):
        tm = self._manager()
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))
        self.assertTrue(tm._non_consuming_streak_reached("Alice"))
        # After the forced advance the streak resets, so a third non-consuming
        # action starts a fresh count.
        self.assertFalse(tm._non_consuming_streak_reached("Alice"))
        self.assertTrue(tm._non_consuming_streak_reached("Alice"))


if __name__ == "__main__":
    unittest.main()
