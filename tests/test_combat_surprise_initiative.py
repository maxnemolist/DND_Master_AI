from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import Combatant, CombatSide, start_combat
from engine.combat_trigger import CombatTrigger, CombatTriggerKind, InitiativeSide
from engine.conditions import ActiveCondition, ConditionType, has_condition
from engine.inventory import create_inventory


def _participant(name, side, dexterity):
    character = Character(
        name=name,
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=1,
        ability_scores=AbilityScores(
            STR=12, DEX=dexterity, CON=12, INT=10, WIS=10, CHA=10
        ),
        hp=10,
        max_hp=10,
        ac=12,
        speed=30,
        proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="d10",
        size=Size.MEDIUM,
    )
    return Combatant(
        name=name,
        side=side,
        character=character,
        inventory=create_inventory(),
    )


def test_player_surprise_applies_condition_but_does_not_override_initiative():
    aggressor = _participant("Герой", CombatSide.PLAYER, 10)
    ally = _participant("Союзник", CombatSide.PLAYER, 14)
    enemy = _participant("Гоблин", CombatSide.ENEMY, 18)
    trigger = CombatTrigger(
        kind=CombatTriggerKind.PLAYER_ATTACK,
        aggressor_name="Герой",
        enemy_names=["Гоблин"],
        surprise_side=InitiativeSide.PLAYERS,
    )
    rolls = [
        SimpleNamespace(total=5),   # Герой: 5 + 0 = 5
        SimpleNamespace(total=10),  # Союзник: 10 + 2 = 12
        SimpleNamespace(total=15),  # Гоблин: 15 + 4 = 19
    ]
    with patch("engine.combat.roll", side_effect=rolls):
        state = start_combat([aggressor, ally, enemy], trigger)

    assert [item.name for item in state.combatants] == ["Гоблин", "Союзник", "Герой"]
    assert has_condition(state.combatants[0].conditions, ConditionType.SURPRISED)
    assert not has_condition(state.combatants[1].conditions, ConditionType.SURPRISED)


def test_npc_ambush_keeps_rolled_order_and_surprises_player_side():
    player = _participant("Герой", CombatSide.PLAYER, 18)
    ambusher = _participant("Разбойник", CombatSide.ENEMY, 10)
    rolls = [
        SimpleNamespace(total=15),  # Герой: 15 + 4 = 19
        SimpleNamespace(total=5),   # Разбойник: 5 + 0 = 5
    ]
    trigger = CombatTrigger(
        kind=CombatTriggerKind.AMBUSH,
        aggressor_name="Разбойник",
        enemy_names=["Разбойник"],
        surprise_side=InitiativeSide.NPCS,
    )
    with patch("engine.combat.roll", side_effect=rolls):
        state = start_combat([player, ambusher], trigger)

    assert [item.name for item in state.combatants] == ["Герой", "Разбойник"]
    assert has_condition(state.combatants[0].conditions, ConditionType.SURPRISED)
    assert not has_condition(state.combatants[1].conditions, ConditionType.SURPRISED)


def test_surprised_npc_skips_its_first_turn_in_vk_combat_flow():
    from app import vk_combat

    enemy = _participant("Разбойник", CombatSide.ENEMY, 10)
    player = _participant("Герой", CombatSide.PLAYER, 14)
    enemy.conditions.append(
        ActiveCondition(condition_type=ConditionType.SURPRISED, source="test")
    )
    state = __import__("engine.combat", fromlist=["CombatState"]).CombatState(
        combatants=[enemy, player],
        round_number=1,
        current_turn_index=0,
        is_active=True,
    )
    session = SimpleNamespace(combat_state=state, current_location=None)

    messages = vk_combat._run_npc_turns(session)

    assert len(messages) == 1
    assert "пропускает первый ход" in messages[0]
    assert player.character.hp == 10
    assert not has_condition(enemy.conditions, ConditionType.SURPRISED)
    assert state.current_turn_index == 1


def test_surprised_player_is_told_to_skip_first_turn():
    from app.vk_combat import _require_action_capable

    player = _participant("Герой", CombatSide.PLAYER, 14)
    player.conditions.append(
        ActiveCondition(condition_type=ConditionType.SURPRISED, source="test")
    )
    with pytest.raises(ValueError, match="пропускает первый ход"):
        _require_action_capable(player)
