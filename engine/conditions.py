"""Condition system — status effects, exhaustion, duration tracking.

Pure deterministic Python (no LLM).
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from engine.character import Ability, compute_modifier
from engine.dice import D20CheckResult, RollOutcome, roll, roll_check

if TYPE_CHECKING:
    from engine.combat import Combatant

logger = logging.getLogger(__name__)

# Maximum exhaustion level (SRD 5e). Death occurs at this level.
MAX_EXHAUSTION_LEVEL = 6


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class DurationTickTiming(StrEnum):
    """Combat-turn event that advances a timed condition."""

    END_OF_TURN = "end_of_turn"
    START_OF_OWNER_TURN = "start_of_owner_turn"


class ConditionType(StrEnum):
    """SRD 5e status conditions."""

    BLINDED = "Blinded"
    CHARMED = "Charmed"
    DEAFENED = "Deafened"
    FRIGHTENED = "Frightened"
    GRAPPLED = "Grappled"
    INCAPACITATED = "Incapacitated"
    INVISIBLE = "Invisible"
    PARALYZED = "Paralyzed"
    PETRIFIED = "Petrified"
    POISONED = "Poisoned"
    PRONE = "Prone"
    RESTRAINED = "Restrained"
    STUNNED = "Stunned"
    UNCONSCIOUS = "Unconscious"
    EXHAUSTION = "Exhaustion"
    SURPRISED = "Surprised"
    CONCENTRATING = "Concentrating"
    DODGING = "Dodging"
    HELPED = "Helped"
    SHIELD_REACTION = "Shield Reaction"
    COUNTERSPELL_READY = "Counterspell Ready"
    BARDIC_INSPIRATION = "Bardic Inspiration"
    CUTTING_WORDS_READY = "Cutting Words Ready"
    SACRED_WEAPON = "Sacred Weapon"
    FROSTBITTEN = "Frostbitten"
    ENFEEBLED = "Enfeebled"
    SAPPED = "Sapped"
    BLESSED = "Blessed"
    BANED = "Baned"
    MOCKED = "Mocked"
    SHIELDED = "Shielded"
    SLOWED = "Slowed"
    SPEED_BOOSTED = "Speed Boosted"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class ActiveCondition(BaseModel):
    """A condition currently affecting a creature."""

    condition_type: ConditionType
    source: str = ""
    duration_rounds: int | None = Field(default=None, ge=1)
    duration_timing: DurationTickTiming = DurationTickTiming.END_OF_TURN
    duration_owner: str | None = None
    concentration_owner: str | None = None
    concentration_spell: str | None = None
    save_ability: Ability | None = None
    save_dc: int | None = Field(default=None, ge=1)
    # le=6 must be a literal for Pydantic; see MAX_EXHAUSTION_LEVEL constant.
    exhaustion_level: int = Field(default=0, ge=0, le=6)


# ---------------------------------------------------------------------------
# Lookup Tables
# ---------------------------------------------------------------------------

CONDITIONS_GRANTING_ADVANTAGE_AGAINST: frozenset[ConditionType] = frozenset({
    ConditionType.BLINDED,
    ConditionType.PARALYZED,
    ConditionType.PETRIFIED,
    ConditionType.PRONE,
    ConditionType.RESTRAINED,
    ConditionType.STUNNED,
    ConditionType.UNCONSCIOUS,
    ConditionType.HELPED,
})

CONDITIONS_IMPOSING_ATTACK_DISADVANTAGE: frozenset[ConditionType] = frozenset({
    ConditionType.BLINDED,
    ConditionType.FRIGHTENED,
    ConditionType.POISONED,
    ConditionType.PRONE,
    ConditionType.RESTRAINED,
    ConditionType.FROSTBITTEN,
    ConditionType.MOCKED,
})

CONDITIONS_PREVENTING_MOVEMENT: frozenset[ConditionType] = frozenset({
    ConditionType.GRAPPLED,
    ConditionType.PARALYZED,
    ConditionType.PETRIFIED,
    ConditionType.RESTRAINED,
    ConditionType.STUNNED,
    ConditionType.UNCONSCIOUS,
})

CONDITIONS_CAUSING_INCAPACITATION: frozenset[ConditionType] = frozenset({
    ConditionType.INCAPACITATED,
    ConditionType.PARALYZED,
    ConditionType.PETRIFIED,
    ConditionType.STUNNED,
    ConditionType.UNCONSCIOUS,
})

CONDITIONS_AUTO_FAIL_STR_DEX_SAVES: frozenset[ConditionType] = frozenset({
    ConditionType.PARALYZED,
    ConditionType.PETRIFIED,
    ConditionType.STUNNED,
    ConditionType.UNCONSCIOUS,
})

CONDITIONS_IMPOSING_DISADVANTAGE_ON_ATTACKERS: frozenset[ConditionType] = frozenset({
    ConditionType.DODGING,
})


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------


def apply_condition(
    conditions: list[ActiveCondition], condition: ActiveCondition
) -> list[ActiveCondition]:
    """Add a condition to the list. Mutates the conditions list in place.

    - EXHAUSTION: if already present, increments exhaustion_level (stacks to
      MAX_EXHAUSTION_LEVEL). If already at max, does nothing.
    - Other types: if same type already present, replaces it (new source/duration).
    - If not present, appends.
    """
    for i, existing in enumerate(conditions):
        if existing.condition_type == condition.condition_type:
            if condition.condition_type == ConditionType.EXHAUSTION:
                if existing.exhaustion_level < MAX_EXHAUSTION_LEVEL:
                    conditions[i] = existing.model_copy(
                        update={
                            "exhaustion_level": min(
                                existing.exhaustion_level + 1,
                                MAX_EXHAUSTION_LEVEL,
                            )
                        }
                    )
            else:
                conditions[i] = condition
            return conditions
    conditions.append(condition)
    return conditions


def remove_condition(
    conditions: list[ActiveCondition], condition_type: ConditionType
) -> list[ActiveCondition]:
    """Remove all conditions of the given type. Mutates the conditions list in place.

    Returns the list unchanged if condition not found (logs a warning).
    """
    indices = [i for i, c in enumerate(conditions) if c.condition_type == condition_type]
    if not indices:
        logger.warning("Condition %s not found, skipping removal", condition_type)
        return conditions
    for i in reversed(indices):
        conditions.pop(i)
    return conditions


def has_condition(
    conditions: list[ActiveCondition], condition_type: ConditionType
) -> bool:
    """Check if a condition type is active."""
    return any(c.condition_type == condition_type for c in conditions)


def get_condition(
    conditions: list[ActiveCondition], condition_type: ConditionType
) -> ActiveCondition | None:
    """Get the active condition of a given type, or None."""
    for c in conditions:
        if c.condition_type == condition_type:
            return c
    return None


def tick_durations(
    conditions: list[ActiveCondition],
    *,
    timing: DurationTickTiming = DurationTickTiming.END_OF_TURN,
    owner_name: str | None = None,
) -> list[ActiveCondition]:
    """Advance only conditions whose configured turn event has occurred.

    Existing conditions default to END_OF_TURN, preserving their historical
    behavior. Spell effects can instead count down at the start of their
    caster's next turn by setting START_OF_OWNER_TURN and duration_owner.
    """
    to_remove: list[int] = []
    for i, condition in enumerate(conditions):
        if condition.duration_rounds is None or condition.duration_timing != timing:
            continue
        if timing == DurationTickTiming.START_OF_OWNER_TURN:
            if not owner_name or condition.duration_owner != owner_name:
                continue
        new_duration = condition.duration_rounds - 1
        if new_duration <= 0:
            to_remove.append(i)
        else:
            conditions[i] = condition.model_copy(
                update={"duration_rounds": new_duration}
            )
    for i in reversed(to_remove):
        conditions.pop(i)
    return conditions


def exhaustion_level(conditions: list[ActiveCondition]) -> int:
    """Current exhaustion level (0 = none, 6 = death), 2024 rules."""
    for condition in conditions:
        if condition.condition_type == ConditionType.EXHAUSTION:
            return max(1, min(MAX_EXHAUSTION_LEVEL, int(condition.exhaustion_level or 1)))
    return 0


def has_disadvantage_on_ability_checks(conditions: list[ActiveCondition]) -> bool:
    """Exhaustion level 1+: disadvantage on ability checks."""
    return exhaustion_level(conditions) >= 1


def has_disadvantage_on_saving_throws(conditions: list[ActiveCondition]) -> bool:
    """Exhaustion level 3+: disadvantage on saving throws."""
    return exhaustion_level(conditions) >= 3


def speed_adjustment(conditions: list[ActiveCondition]) -> int:
    """Flat speed adjustment from Slow mastery (−10) and Longstrider (+10)."""
    delta = 0
    if has_condition(conditions, ConditionType.SLOWED):
        delta -= 10
    if has_condition(conditions, ConditionType.SPEED_BOOSTED):
        delta += 10
    return delta


def exhaustion_speed_multiplier(conditions: list[ActiveCondition]) -> float:
    """Speed multiplier by exhaustion: ×½ at level 2+, 0 at level 5+."""
    level = exhaustion_level(conditions)
    if level >= 5:
        return 0.0
    if level >= 2:
        return 0.5
    return 1.0


def has_disadvantage_on_attacks(conditions: list[ActiveCondition]) -> bool:
    """True if any active condition imposes disadvantage on attack rolls."""
    return exhaustion_level(conditions) >= 3 or any(
        c.condition_type in CONDITIONS_IMPOSING_ATTACK_DISADVANTAGE for c in conditions
    )


def grants_advantage_to_attackers(conditions: list[ActiveCondition]) -> bool:
    """True if any active condition grants advantage to creatures attacking this one."""
    return any(
        c.condition_type in CONDITIONS_GRANTING_ADVANTAGE_AGAINST for c in conditions
    )


def imposes_disadvantage_on_attackers(conditions: list[ActiveCondition]) -> bool:
    """True if attack rolls against this creature have disadvantage.

    SRD 5e Dodge action: until the start of the dodger's next turn,
    attack rolls against them have disadvantage.
    """
    return any(
        c.condition_type in CONDITIONS_IMPOSING_DISADVANTAGE_ON_ATTACKERS
        for c in conditions
    )


def is_incapacitated(conditions: list[ActiveCondition]) -> bool:
    """True if any active condition causes incapacitation."""
    return any(
        c.condition_type in CONDITIONS_CAUSING_INCAPACITATION for c in conditions
    )


def cannot_move(conditions: list[ActiveCondition]) -> bool:
    """True if any active condition prevents movement."""
    return any(
        c.condition_type in CONDITIONS_PREVENTING_MOVEMENT for c in conditions
    )


def auto_fails_str_dex_saves(conditions: list[ActiveCondition]) -> bool:
    """True if any active condition causes automatic failure on STR/DEX saves."""
    return any(
        c.condition_type in CONDITIONS_AUTO_FAIL_STR_DEX_SAVES for c in conditions
    )


def get_exhaustion_level(conditions: list[ActiveCondition]) -> int:
    """Get current exhaustion level (0 if no exhaustion condition)."""
    cond = get_condition(conditions, ConditionType.EXHAUSTION)
    return cond.exhaustion_level if cond is not None else 0


# ---------------------------------------------------------------------------
# SURPRISED helpers
# ---------------------------------------------------------------------------


def is_surprised(conditions: list[ActiveCondition]) -> bool:
    """True if the SURPRISED condition is active."""
    return has_condition(conditions, ConditionType.SURPRISED)


def cannot_act_due_to_surprise(conditions: list[ActiveCondition]) -> bool:
    """A surprised creature cannot act on its first turn (SRD 5e).

    The turn manager calls this at turn start: if True, the combatant
    skips their action and move, then ``consume_surprise_if_present``
    clears the condition so the next turn plays normally.
    """
    return is_surprised(conditions)


def cannot_react_due_to_surprise(conditions: list[ActiveCondition]) -> bool:
    """A surprised creature cannot take reactions until that turn ends (SRD 5e)."""
    return is_surprised(conditions)


def consume_surprise_if_present(conditions: list[ActiveCondition]) -> bool:
    """Remove the SURPRISED condition. Returns True if it was present.

    Called by the turn manager at the END of the surprised creature's first
    turn. Idempotent: if the condition is not present, this is a no-op
    returning False (no warning logged, unlike ``remove_condition``).
    """
    if not has_condition(conditions, ConditionType.SURPRISED):
        return False
    # Inline removal to avoid the warning path in remove_condition.
    indices = [
        i for i, c in enumerate(conditions)
        if c.condition_type == ConditionType.SURPRISED
    ]
    for i in reversed(indices):
        conditions.pop(i)
    return True


# ---------------------------------------------------------------------------
# CONCENTRATING helpers
# ---------------------------------------------------------------------------


def is_concentrating(conditions: list[ActiveCondition]) -> bool:
    """True if the CONCENTRATING condition is active."""
    return has_condition(conditions, ConditionType.CONCENTRATING)


def bardic_inspiration_die_expr(conditions: list[ActiveCondition]) -> str | None:
    """Dice expression of a pending Bardic Inspiration, if any.

    The die size is encoded in the condition source (``bardic_inspiration:1d6``)
    at grant time, since the die scales with bard level.
    """
    for condition in conditions:
        if condition.condition_type == ConditionType.BARDIC_INSPIRATION:
            source = str(condition.source or "")
            if source.startswith("bardic_inspiration:"):
                return source.split(":", 1)[1] or None
            return "1d6"
    return None


def consume_bardic_inspiration(conditions: list[ActiveCondition]) -> str | None:
    """Remove a pending Bardic Inspiration; returns its dice expression."""
    expr = bardic_inspiration_die_expr(conditions)
    if expr is not None:
        remove_condition(conditions, ConditionType.BARDIC_INSPIRATION)
    return expr


def cutting_words_die_expr(conditions: list[ActiveCondition]) -> str | None:
    """Dice expression of a declared Cutting Words reaction, if any.

    Like Bardic Inspiration, the die size (which scales with bard level) is
    encoded in the condition source (``cutting_words:1d8``) at declaration.
    """
    for condition in conditions:
        if condition.condition_type == ConditionType.CUTTING_WORDS_READY:
            source = str(condition.source or "")
            if source.startswith("cutting_words:"):
                return source.split(":", 1)[1] or None
            return "1d6"
    return None


def consume_cutting_words(conditions: list[ActiveCondition]) -> str | None:
    """Remove a declared Cutting Words reaction; returns its dice expression."""
    expr = cutting_words_die_expr(conditions)
    if expr is not None:
        remove_condition(conditions, ConditionType.CUTTING_WORDS_READY)
    return expr


def sacred_weapon_bonus(conditions: list[ActiveCondition]) -> int:
    """Charisma-modifier attack bonus from an active Sacred Weapon blessing.

    The bonus is encoded in the condition source (``sacred_weapon:<mod>``).
    """
    for condition in conditions:
        if condition.condition_type == ConditionType.SACRED_WEAPON:
            source = str(condition.source or "")
            if source.startswith("sacred_weapon:"):
                try:
                    return int(source.split(":", 1)[1])
                except ValueError:
                    return 0
            return 0
    return 0


def is_enfeebled(conditions: list[ActiveCondition]) -> bool:
    """True while Ray of Enfeeblement halves this creature's Strength damage."""
    return has_condition(conditions, ConditionType.ENFEEBLED)


def check_concentration_save(
    combatant: Combatant,
    incoming_damage: int,
) -> D20CheckResult:
    """Roll a CON save to maintain concentration. SRD 5e: DC = max(10, damage // 2).

    Args:
        combatant: The concentrating creature who just took damage.
        incoming_damage: Damage dealt by the triggering hit (before resistance
            reductions are applied — RAW uses the final damage taken, callers
            must pass the post-mitigation value).

    Returns:
        A ``D20CheckResult`` with the roll, the DC, and the outcome.

    Raises:
        ValueError: If the combatant is not currently concentrating.
    """
    if not is_concentrating(combatant.conditions):
        raise ValueError(
            f"{combatant.name} is not concentrating — nothing to save against"
        )
    con_mod = compute_modifier(combatant.character.ability_scores.get(Ability.CON))
    dc = max(10, incoming_damage // 2)
    sign = "+" if con_mod >= 0 else "-"
    result = roll_check(f"1d20{sign}{abs(con_mod)}", dc)
    if exhaustion_level(combatant.conditions) >= 3:
        second = roll_check(f"1d20{sign}{abs(con_mod)}", dc)
        if second.total < result.total:
            result = second
    # Bardic Inspiration may be spent after seeing the roll.
    die_expr = bardic_inspiration_die_expr(combatant.conditions)
    if die_expr is not None and result.total < dc:
        bonus = roll(die_expr).total
        consume_bardic_inspiration(combatant.conditions)
        new_total = result.total + bonus
        if new_total >= dc:
            return D20CheckResult(
                expression=result.expression,
                rolls=result.rolls,
                modifier=result.modifier,
                total=new_total,
                dc=dc,
                outcome=RollOutcome.SUCCESS,
                margin=new_total - dc,
            )
        return D20CheckResult(
            expression=result.expression,
            rolls=result.rolls,
            modifier=result.modifier,
            total=new_total,
            dc=dc,
            outcome=result.outcome,
            margin=new_total - dc,
        )
    return result


def drop_concentration(
    combatant: Combatant,
    combat_state: "CombatState | None" = None,
) -> None:
    """End concentration and remove every combat effect created by that spell.

    Spell-applied conditions carry the caster and spell identifiers, allowing
    the engine to remove effects from targets when concentration ends.
    """
    spellcaster = getattr(combatant, "spellcaster", None)
    spell_name = (
        spellcaster.concentration_spell if spellcaster is not None else None
    )
    if spell_name is None:
        concentrating = next(
            (
                condition for condition in combatant.conditions
                if condition.condition_type == ConditionType.CONCENTRATING
            ),
            None,
        )
        spell_name = concentrating.source if concentrating is not None else None

    combatant.conditions[:] = [
        condition for condition in combatant.conditions
        if condition.condition_type != ConditionType.CONCENTRATING
    ]
    if spellcaster is not None:
        spellcaster.concentration_spell = None

    if combat_state is None:
        return
    for affected in combat_state.combatants:
        affected.conditions[:] = [
            condition for condition in affected.conditions
            if not (
                condition.concentration_owner == combatant.name
                and (
                    spell_name is None
                    or condition.concentration_spell == spell_name
                )
            )
        ]
