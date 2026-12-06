from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import Combatant, CombatSide, roll_initiative
from engine.inventory import create_inventory


def _combatant(initiative_bonus: int) -> Combatant:
    character = Character(
        name="Тестовый воин",
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=1,
        ability_scores=AbilityScores(
            STR=14, DEX=14, CON=14, INT=10, WIS=10, CHA=10
        ),
        hp=10,
        max_hp=10,
        ac=15,
        speed=30,
        proficiency_bonus=2,
        initiative_bonus=initiative_bonus,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="d10",
        size=Size.MEDIUM,
    )
    return Combatant(
        name=character.name,
        side=CombatSide.PLAYER,
        character=character,
        inventory=create_inventory(),
    )


def test_initiative_includes_imported_character_sheet_bonus():
    combatant = _combatant(initiative_bonus=3)
    with patch("engine.combat.roll", return_value=SimpleNamespace(total=10)):
        roll_initiative(combatant)
    # d20 10 + DEX modifier 2 + character-sheet initiative bonus 3.
    assert combatant.initiative == 15


def test_initiative_without_sheet_bonus_keeps_legacy_dex_modifier_rule():
    combatant = _combatant(initiative_bonus=0)
    with patch("engine.combat.roll", return_value=SimpleNamespace(total=10)):
        roll_initiative(combatant)
    assert combatant.initiative == 12
