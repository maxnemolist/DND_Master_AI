from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import Combatant, CombatSide, CombatState, roll_initiative
from engine.inventory import create_inventory


def _combatant(initiative_bonus: int | None) -> Combatant:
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
    # The character-sheet value is already the total modifier.
    assert combatant.initiative == 13


def test_initiative_without_sheet_bonus_keeps_legacy_dex_modifier_rule():
    combatant = _combatant(initiative_bonus=None)
    with patch("engine.combat.roll", return_value=SimpleNamespace(total=10)):
        roll_initiative(combatant)
    assert combatant.initiative == 12


def test_combat_sync_persists_campaign_xp_and_level():
    from app import vk_combat

    combatant = _combatant(initiative_bonus=0)
    combatant.character.hp = 6
    combatant.character.temporary_hp = 2
    combatant.character.xp = 1234
    combatant.character.level = 4
    member = {
        "id": 1,
        "user_id": 100,
        "name": combatant.name,
        "peer_id": 9001,
    }
    persisted = {}

    def capture_update(peer_id, user_id, character_id, mutate):
        state = {}
        mutate(state)
        persisted.update(state)
        return True, state

    session = SimpleNamespace(
        combat_state=CombatState(combatants=[combatant])
    )
    with (
        patch("app.vk_combat.party.get_party", return_value=[member]),
        patch("app.vk_combat.characters.has_campaign_binding", return_value=True),
        patch(
            "app.vk_combat.characters.update_campaign_character_state",
            side_effect=capture_update,
        ),
    ):
        vk_combat._sync_player_hp(9001, session)

    assert persisted["current_hp"] == 6
    assert persisted["temporary_hp"] == 2
    assert persisted["experience"] == 1234
    assert persisted["level"] == 4
