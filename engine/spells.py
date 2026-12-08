"""Spell system — schools, slots, casting, cantrip scaling, spell catalog.

Pure deterministic Python (no LLM).
"""

import logging
from enum import StrEnum

from pydantic import BaseModel, Field

from engine.character import Ability, CharacterClass, compute_modifier
from engine.dice import parse_dice
from engine.inventory import DamageType

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SpellSchool(StrEnum):
    """The eight schools of magic."""

    ABJURATION = "Abjuration"
    CONJURATION = "Conjuration"
    DIVINATION = "Divination"
    ENCHANTMENT = "Enchantment"
    EVOCATION = "Evocation"
    ILLUSION = "Illusion"
    NECROMANCY = "Necromancy"
    TRANSMUTATION = "Transmutation"


class CastingTime(StrEnum):
    """How long it takes to cast a spell."""

    ACTION = "Action"
    BONUS_ACTION = "Bonus Action"
    REACTION = "Reaction"
    MINUTE_1 = "1 Minute"
    MINUTE_10 = "10 Minutes"


class SpellRange(StrEnum):
    """How far a spell can reach."""

    SELF = "Self"
    TOUCH = "Touch"
    FEET_10 = "10 feet"
    FEET_30 = "30 feet"
    FEET_60 = "60 feet"
    FEET_90 = "90 feet"
    FEET_120 = "120 feet"
    FEET_150 = "150 feet"


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class Spell(BaseModel):
    """A spell definition with mechanical effects."""

    name: str = Field(min_length=1)
    level: int = Field(ge=0, le=9)  # 0 = cantrip
    school: SpellSchool
    casting_time: CastingTime
    spell_range: SpellRange  # 'range' is a Python builtin
    components: list[str] = Field(default_factory=list)  # ["V", "S", "M"]
    duration_rounds: int | None = None  # None = instantaneous
    concentration: bool = False
    description: str = ""
    # Effect fields (optional)
    damage_dice: str | None = None
    damage_type: DamageType | None = None
    healing_dice: str | None = None
    saving_throw: Ability | None = None
    requires_attack_roll: bool = False
    condition_applied: str | None = None  # ConditionType name as string
    higher_level_dice: str | None = None  # extra dice per slot above base level
    area_radius_ft: int | None = None
    """Area radius in feet for area spells (VK zone model: the target's
    combat zone). None for single-target spells."""
    ritual: bool = False
    """Can be cast as a ritual (+10 minutes, no spell slot)."""
    material_component: str | None = None
    """Required material component item name (matched case-insensitively
    as a substring of an inventory item name), or None."""
    material_consumed: bool = False
    """Whether casting consumes the material component item."""


class SpellcasterState(BaseModel):
    """Tracks a character's spellcasting resources."""

    spellcasting_ability: Ability
    spells_known: list[str] = Field(default_factory=list)  # spell names
    custom_spells: dict[str, Spell] = Field(default_factory=dict)
    """Homebrew/imported spells synthesized from the character sheet,
    keyed by spell name. Catalog spells resolve via SPELL_CATALOG instead."""
    spell_slots_max: dict[int, int] = Field(default_factory=dict)  # {1: 4, 2: 3}
    spell_slots_remaining: dict[int, int] = Field(default_factory=dict)
    concentration_spell: str | None = None


# ---------------------------------------------------------------------------
# Lookup tables (SRD 5e)
# ---------------------------------------------------------------------------


CLASS_SPELLCASTING_ABILITY: dict[CharacterClass, Ability | None] = {
    CharacterClass.WIZARD: Ability.INT,
    CharacterClass.CLERIC: Ability.WIS,
    CharacterClass.RANGER: Ability.WIS,
    CharacterClass.BARD: Ability.CHA,
    CharacterClass.DRUID: Ability.WIS,
    CharacterClass.ARTIFICER: Ability.INT,
    CharacterClass.WARLOCK: Ability.CHA,
    CharacterClass.PALADIN: Ability.CHA,
    CharacterClass.SORCERER: Ability.CHA,
    CharacterClass.SPELLCASTER_SIDEKICK: Ability.WIS,
    # Homebrew classes are catalogued for sheet import, but their spell
    # systems are source-specific and are not assumed to be standard slots.
    CharacterClass.ALCHEMIST: None,
    CharacterClass.STARGAZER: None,
    CharacterClass.MAGUS: None,
    CharacterClass.MYSTIC: None,
    CharacterClass.LINGERING_SOUL: None,
    CharacterClass.RUNEKEEPER: None,
    CharacterClass.SHAMAN: None,
    CharacterClass.FIGHTER: None,
    CharacterClass.ROGUE: None,
    CharacterClass.BARBARIAN: None,
    CharacterClass.MONK: None,
    CharacterClass.WARRIOR_SIDEKICK: None,
    CharacterClass.EXPERT_SIDEKICK: None,
    CharacterClass.ALTERNATE_BARBARIAN: None,
    CharacterClass.ALTERNATE_FIGHTER: None,
    CharacterClass.ALTERNATE_MONK: None,
    CharacterClass.ALTERNATE_ROGUE: None,
    CharacterClass.WARLORD: None,
    CharacterClass.JAEGER: None,
    CharacterClass.BLOOD_HUNTER: None,
    CharacterClass.SAVANT: None,
}

# Full caster spell slots (Wizard, Cleric) — SRD 5e table
FULL_CASTER_SLOTS: dict[int, dict[int, int]] = {
    1:  {1: 2},
    2:  {1: 3},
    3:  {1: 4, 2: 2},
    4:  {1: 4, 2: 3},
    5:  {1: 4, 2: 3, 3: 2},
    6:  {1: 4, 2: 3, 3: 3},
    7:  {1: 4, 2: 3, 3: 3, 4: 1},
    8:  {1: 4, 2: 3, 3: 3, 4: 2},
    9:  {1: 4, 2: 3, 3: 3, 4: 3, 5: 1},
    10: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2},
    11: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1},
    12: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1},
    13: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1, 7: 1},
    14: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1, 7: 1},
    15: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1, 7: 1, 8: 1},
    16: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1, 7: 1, 8: 1},
    17: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2, 6: 1, 7: 1, 8: 1, 9: 1},
    18: {1: 4, 2: 3, 3: 3, 4: 3, 5: 3, 6: 1, 7: 1, 8: 1, 9: 1},
    19: {1: 4, 2: 3, 3: 3, 4: 3, 5: 3, 6: 2, 7: 1, 8: 1, 9: 1},
    20: {1: 4, 2: 3, 3: 3, 4: 3, 5: 3, 6: 2, 7: 2, 8: 1, 9: 1},
}

# Half caster spell slots (Ranger) — SRD 5e table, no slots at level 1
HALF_CASTER_SLOTS: dict[int, dict[int, int]] = {
    1:  {},
    2:  {1: 2},
    3:  {1: 3},
    4:  {1: 3},
    5:  {1: 4, 2: 2},
    6:  {1: 4, 2: 2},
    7:  {1: 4, 2: 3},
    8:  {1: 4, 2: 3},
    9:  {1: 4, 2: 3, 3: 2},
    10: {1: 4, 2: 3, 3: 2},
    11: {1: 4, 2: 3, 3: 3},
    12: {1: 4, 2: 3, 3: 3},
    13: {1: 4, 2: 3, 3: 3, 4: 1},
    14: {1: 4, 2: 3, 3: 3, 4: 1},
    15: {1: 4, 2: 3, 3: 3, 4: 2},
    16: {1: 4, 2: 3, 3: 3, 4: 2},
    17: {1: 4, 2: 3, 3: 3, 4: 3, 5: 1},
    18: {1: 4, 2: 3, 3: 3, 4: 3, 5: 1},
    19: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2},
    20: {1: 4, 2: 3, 3: 3, 4: 3, 5: 2},
}

# Warlock pact slots: a small number of slots, all at the same spell level.
WARLOCK_PACT_SLOTS: dict[int, dict[int, int]] = {
    1: {1: 1}, 2: {1: 2}, 3: {2: 2}, 4: {2: 2},
    5: {3: 2}, 6: {3: 2}, 7: {4: 2}, 8: {4: 2},
    9: {5: 2}, 10: {5: 2}, 11: {5: 3}, 12: {5: 3},
    13: {5: 3}, 14: {5: 3}, 15: {5: 3}, 16: {5: 3},
    17: {5: 4}, 18: {5: 4}, 19: {5: 4}, 20: {5: 4},
}

# Cantrip damage scaling: character level thresholds
_CANTRIP_SCALE: list[tuple[int, int]] = [
    (17, 4),
    (11, 3),
    (5, 2),
    (1, 1),
]


# ---------------------------------------------------------------------------
# Pure functions
# ---------------------------------------------------------------------------


def get_spell_slots(char_class: CharacterClass, level: int) -> dict[int, int]:
    """Return spell slot counts by spell level for a class at a given character level.

    Non-casters return an empty dict.

    Raises:
        ValueError: If level is out of range.
    """
    if not 1 <= level <= 20:
        raise ValueError(f"Level must be 1-20, got {level}")

    ability = CLASS_SPELLCASTING_ABILITY.get(char_class)
    if ability is None:
        return {}

    if char_class == CharacterClass.WARLOCK:
        return dict(WARLOCK_PACT_SLOTS[level])

    if char_class == CharacterClass.ARTIFICER and level == 1:
        return {1: 2}
    if char_class in {CharacterClass.RANGER, CharacterClass.PALADIN, CharacterClass.ARTIFICER}:
        return dict(HALF_CASTER_SLOTS[level])

    # Standard full casters use the full-caster progression.
    return dict(FULL_CASTER_SLOTS[level])


def compute_spell_dc(ability_score: int, proficiency_bonus: int) -> int:
    """Compute spell save DC: 8 + ability modifier + proficiency bonus."""
    return 8 + compute_modifier(ability_score) + proficiency_bonus


def compute_spell_attack_bonus(ability_score: int, proficiency_bonus: int) -> int:
    """Compute spell attack modifier: ability modifier + proficiency bonus."""
    return compute_modifier(ability_score) + proficiency_bonus


def get_cantrip_damage_dice(spell: Spell, caster_level: int) -> str:
    """Scale cantrip damage dice by caster level. Returns a new dice expression string (no mutation).

    Raises:
        ValueError: If spell is not a cantrip or has no damage_dice.
    """
    if spell.level != 0:
        raise ValueError(f"'{spell.name}' is not a cantrip (level {spell.level})")
    if spell.damage_dice is None:
        raise ValueError(f"'{spell.name}' has no damage dice")

    # Determine scale factor from caster level
    num_dice = 1
    for threshold, dice_count in _CANTRIP_SCALE:
        if caster_level >= threshold:
            num_dice = dice_count
            break

    # Parse the base die using canonical regex parser
    _, sides, _ = parse_dice(spell.damage_dice)
    return f"{num_dice}d{sides}"


def can_cast_spell(state: SpellcasterState, spell: Spell) -> bool:
    """Check if caster knows the spell and has an available slot.

    Cantrips always return True if known. Leveled spells require an
    available slot of the spell's level or higher.
    """
    if spell.name not in state.spells_known:
        return False

    # Cantrips don't consume slots
    if spell.level == 0:
        return True

    # Check for any slot at spell level or higher
    for slot_level, remaining in state.spell_slots_remaining.items():
        if slot_level >= spell.level and remaining > 0:
            return True
    return False


def cast_spell(
    state: SpellcasterState,
    spell: Spell,
    slot_level: int | None = None,
    ritual: bool = False,
) -> SpellcasterState:
    """Consume a spell slot and manage concentration. Mutates state in place.

    - Cantrips: no slot consumed.
    - slot_level defaults to spell.level if not provided.
    - Ritual casts (``ritual=True``, spell must allow it) consume no slot
      and take 10 extra minutes — caller enforces the time cost.
    - If spell requires concentration and caster is already concentrating,
      the old concentration ends.
    - Raises ValueError if can't cast.
    """
    if spell.name not in state.spells_known:
        raise ValueError(f"Spell '{spell.name}' is not known")

    if ritual:
        if not spell.ritual:
            raise ValueError(f"Spell '{spell.name}' cannot be cast as a ritual")
        if spell.concentration:
            state.concentration_spell = spell.name
        return state

    # Cantrips: no slot needed
    if spell.level == 0:
        if spell.concentration:
            state.concentration_spell = spell.name
        return state

    # Determine slot level
    if slot_level is None:
        slot_level = spell.level

    if slot_level < spell.level:
        raise ValueError(
            f"Slot level {slot_level} is below spell level {spell.level}"
        )

    remaining = state.spell_slots_remaining.get(slot_level, 0)
    if remaining <= 0:
        raise ValueError(f"No spell slots remaining at level {slot_level}")

    state.spell_slots_remaining[slot_level] = remaining - 1

    # Concentration management: casting a new concentration spell ends the old one (SRD 5e)
    if spell.concentration:
        if state.concentration_spell is not None:
            logger.info(
                "Concentration on '%s' broken by casting '%s'",
                state.concentration_spell,
                spell.name,
            )
        state.concentration_spell = spell.name

    return state


def create_spellcaster_state(
    char_class: CharacterClass, level: int,
) -> SpellcasterState | None:
    """Create a SpellcasterState for a class at a given level.

    Returns None for non-casters.
    """
    ability = CLASS_SPELLCASTING_ABILITY.get(char_class)
    if ability is None:
        return None

    slots = get_spell_slots(char_class, level)
    return SpellcasterState(
        spellcasting_ability=ability,
        spell_slots_max=dict(slots),
        spell_slots_remaining=dict(slots),
    )


def restore_spell_slots(state: SpellcasterState) -> SpellcasterState:
    """Long rest: reset all spell slots to max. Mutates in place."""
    state.spell_slots_remaining = dict(state.spell_slots_max)
    state.concentration_spell = None
    return state


# ---------------------------------------------------------------------------
# Spell catalog (~20 SRD 5e spells)
# ---------------------------------------------------------------------------


SPELL_CATALOG: dict[str, Spell] = {
    # --- Cantrips (level 0) ---
    "Fire Bolt": Spell(
        name="Fire Bolt",
        level=0,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_120,
        components=["V", "S"],
        damage_dice="1d10",
        damage_type=DamageType.FIRE,
        requires_attack_roll=True,
        description="A mote of fire streaks toward a creature within range.",
    ),
    "Sacred Flame": Spell(
        name="Sacred Flame",
        level=0,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_60,
        components=["V", "S"],
        damage_dice="1d8",
        damage_type=DamageType.RADIANT,
        saving_throw=Ability.DEX,
        description="Flame-like radiance descends on a creature you can see.",
    ),
    "Ray of Frost": Spell(
        name="Ray of Frost",
        level=0,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_60,
        components=["V", "S"],
        damage_dice="1d8",
        damage_type=DamageType.COLD,
        requires_attack_roll=True,
        description="A frigid beam of blue-white light streaks toward a creature.",
    ),
    "Light": Spell(
        name="Light",
        level=0,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.TOUCH,
        components=["V"],
        duration_rounds=600,
        description="An object you touch sheds bright light in a 20-foot radius.",
    ),
    "Guidance": Spell(
        name="Guidance",
        level=0,
        school=SpellSchool.DIVINATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.TOUCH,
        components=["V", "S"],
        concentration=True,
        duration_rounds=10,
        description="You touch one willing creature and grant a d4 bonus to one ability check.",
    ),
    # --- Level 1 ---
    "Magic Missile": Spell(
        name="Magic Missile",
        level=1,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_120,
        components=["V", "S"],
        damage_dice="3d4+3",
        damage_type=DamageType.FORCE,
        description="Three glowing darts of magical force strike unerringly.",
        higher_level_dice="1d4+1",
    ),
    "Shield": Spell(
        name="Shield",
        level=1,
        school=SpellSchool.ABJURATION,
        casting_time=CastingTime.REACTION,
        spell_range=SpellRange.SELF,
        components=["V", "S"],
        duration_rounds=1,
        description="+5 AC until the start of your next turn.",
    ),
    "Cure Wounds": Spell(
        name="Cure Wounds",
        level=1,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.TOUCH,
        components=["V", "S"],
        healing_dice="1d8",
        description="A creature you touch regains hit points.",
        higher_level_dice="1d8",
    ),
    "Burning Hands": Spell(
        name="Burning Hands",
        level=1,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.SELF,
        components=["V", "S"],
        damage_dice="3d6",
        damage_type=DamageType.FIRE,
        saving_throw=Ability.DEX,
        description="A thin sheet of flames shoots forth from your outstretched fingertips.",
    ),
    "Thunderwave": Spell(
        name="Thunderwave",
        level=1,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.SELF,
        components=["V", "S"],
        damage_dice="2d8",
        damage_type=DamageType.THUNDER,
        saving_throw=Ability.CON,
        description="A wave of thunderous force sweeps out from you.",
    ),
    "Healing Word": Spell(
        name="Healing Word",
        level=1,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.BONUS_ACTION,
        spell_range=SpellRange.FEET_60,
        components=["V"],
        healing_dice="1d4",
        description="A creature of your choice that you can see regains hit points.",
        higher_level_dice="1d4",
    ),
    "Hunter's Mark": Spell(
        name="Hunter's Mark",
        level=1,
        school=SpellSchool.DIVINATION,
        casting_time=CastingTime.BONUS_ACTION,
        spell_range=SpellRange.FEET_90,
        components=["V"],
        concentration=True,
        duration_rounds=600,
        description="You choose a creature you can see and mark it as your quarry.",
    ),
    "Bless": Spell(
        name="Bless",
        level=1,
        school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_30,
        components=["V", "S", "M"],
        concentration=True,
        duration_rounds=10,
        description="Up to three creatures add a d4 to attack rolls and saving throws.",
    ),
    # --- Level 2 ---
    "Scorching Ray": Spell(
        name="Scorching Ray",
        level=2,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_120,
        components=["V", "S"],
        damage_dice="2d6",
        damage_type=DamageType.FIRE,
        description="You create three rays of fire and hurl them at targets within range.",
    ),
    "Hold Person": Spell(
        name="Hold Person",
        level=2,
        school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_60,
        components=["V", "S", "M"],
        concentration=True,
        duration_rounds=10,
        saving_throw=Ability.WIS,
        condition_applied="Paralyzed",
        description="A humanoid you can see must succeed on a WIS save or be paralyzed.",
    ),
    "Misty Step": Spell(
        name="Misty Step",
        level=2,
        school=SpellSchool.CONJURATION,
        casting_time=CastingTime.BONUS_ACTION,
        spell_range=SpellRange.SELF,
        components=["V"],
        description="You teleport up to 30 feet to an unoccupied space you can see.",
    ),
    "Spiritual Weapon": Spell(
        name="Spiritual Weapon",
        level=2,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.BONUS_ACTION,
        spell_range=SpellRange.FEET_60,
        components=["V", "S"],
        damage_dice="1d8",
        damage_type=DamageType.RADIANT,
        duration_rounds=10,
        description="You create a floating, spectral weapon that attacks on your behalf.",
    ),
    # --- Level 3 ---
    "Fireball": Spell(
        name="Fireball",
        level=3,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.FEET_150,
        components=["V", "S", "M"],
        damage_dice="8d6",
        damage_type=DamageType.FIRE,
        saving_throw=Ability.DEX,
        description="A bright streak of fire explodes into flame at a point you choose.",
        higher_level_dice="1d6",
    ),
    "Lightning Bolt": Spell(
        name="Lightning Bolt",
        level=3,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.SELF,
        components=["V", "S", "M"],
        damage_dice="8d6",
        damage_type=DamageType.LIGHTNING,
        saving_throw=Ability.DEX,
        description="A stroke of lightning blasts out from you in a 100-foot line.",
        higher_level_dice="1d6",
    ),
    "Counterspell": Spell(
        name="Counterspell",
        level=3,
        school=SpellSchool.ABJURATION,
        casting_time=CastingTime.REACTION,
        spell_range=SpellRange.FEET_60,
        components=["S"],
        description="You attempt to interrupt a creature in the process of casting a spell.",
    ),
    "Revivify": Spell(
        name="Revivify",
        level=3,
        school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION,
        spell_range=SpellRange.TOUCH,
        components=["V", "S", "M"],
        material_component="diamond",
        material_consumed=True,
        description="You touch a creature that has died within the last minute and restore it to 1 HP.",
    ),
    # --- Cantrips (added) ---
    "Acid Splash": Spell(
        name="Acid Splash", level=0, school=SpellSchool.CONJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="1d6", damage_type=DamageType.ACID,
        saving_throw=Ability.DEX, higher_level_dice="1d6",
        description="Conjured acid bubbles splash one creature (Dexterity save).",
    ),
    "Toll the Dead": Spell(
        name="Toll the Dead", level=0, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="1d8", damage_type=DamageType.NECROTIC,
        saving_throw=Ability.WIS, higher_level_dice="1d8",
        description="Necrotic tolling (Wisdom save); a target that has already taken damage takes an extra die.",
    ),
    "Poison Spray": Spell(
        name="Poison Spray", level=0, school=SpellSchool.CONJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_10,
        components=["V", "S"], damage_dice="1d12", damage_type=DamageType.POISON,
        saving_throw=Ability.CON, higher_level_dice="1d12",
        description="Poisonous gas in a cone (Constitution save).",
    ),
    "Frostbite": Spell(
        name="Frostbite", level=0, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="1d6", damage_type=DamageType.COLD,
        saving_throw=Ability.CON, higher_level_dice="1d6",
        condition_applied="Frostbitten", duration_rounds=1,
        description="Biting cold (Constitution save); on a failed save the target's next attack roll has disadvantage until the end of its next turn.",
    ),
    "Shocking Grasp": Spell(
        name="Shocking Grasp", level=0, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
        components=["V", "S"], damage_dice="1d8", damage_type=DamageType.LIGHTNING,
        requires_attack_roll=True, higher_level_dice="1d8",
        description="Lightning through touch (melee spell attack).",
    ),
    "Sacred Flame": Spell(
        name="Sacred Flame", level=0, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="1d8", damage_type=DamageType.RADIANT,
        saving_throw=Ability.DEX, higher_level_dice="1d8",
        description="Radiant flame (Dexterity save).",
    ),
    "Vicious Mockery": Spell(
        name="Vicious Mockery", level=0, school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V"], damage_dice="1d4", damage_type=DamageType.PSYCHIC,
        saving_throw=Ability.WIS, higher_level_dice="1d4",
        condition_applied="Mocked", duration_rounds=1,
        description="Mocking words (Wisdom save); on a failed save the target's next attack roll has disadvantage until the end of its next turn.",
    ),
    "Thunderclap": Spell(
        name="Thunderclap", level=0, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V"], damage_dice="1d6", damage_type=DamageType.THUNDER,
        saving_throw=Ability.CON, higher_level_dice="1d6", area_radius_ft=5,
        description="Thunderous noise around you (Constitution save). Area effect.",
    ),
    "Ray of Frost": Spell(
        name="Ray of Frost", level=0, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="1d8", damage_type=DamageType.COLD,
        requires_attack_roll=True, higher_level_dice="1d8",
        description="Freezing ray (melee/ranged spell attack). The target's speed reduction rider is not modeled.",
    ),
    # --- Level 1 (added) ---
    "Ray of Sickness": Spell(
        name="Ray of Sickness", level=1, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="2d6", damage_type=DamageType.POISON,
        requires_attack_roll=True, condition_applied="Poisoned", higher_level_dice="2d6",
        description="Sickening ray (spell attack); target is Poisoned on hit.",
    ),
    "Chromatic Orb": Spell(
        name="Chromatic Orb", level=1, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_90,
        components=["V", "S", "M"], material_component="diamond",
        damage_dice="3d8", damage_type=DamageType.FIRE,
        requires_attack_roll=True, higher_level_dice="1d8",
        description="Orb of elemental energy (spell attack; diamond of 50+ gp required, not consumed).",
    ),
    "Inflict Wounds": Spell(
        name="Inflict Wounds", level=1, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
        components=["V", "S"], damage_dice="3d10", damage_type=DamageType.NECROTIC,
        requires_attack_roll=True, higher_level_dice="1d10",
        description="Necrotic energy through touch (melee spell attack).",
    ),
    "Guiding Bolt": Spell(
        name="Guiding Bolt", level=1, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S"], damage_dice="4d6", damage_type=DamageType.RADIANT,
        requires_attack_roll=True, condition_applied="Helped", higher_level_dice="1d6",
        description="Radiant bolt (spell attack); next attack against the target has advantage.",
    ),
    "Bless": Spell(
        name="Bless", level=1, school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
        components=["V", "S", "M"], material_component="sprinkling of holy water",
        condition_applied="Blessed", concentration=True, duration_rounds=10,
        description="Blessed target adds 1d4 to attack rolls and saving throws (concentration, 1 minute).",
    ),
    "Bane": Spell(
        name="Bane", level=1, school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
        components=["V", "S", "M"], material_component="a drop of bitter liquid",
        saving_throw=Ability.CHA, condition_applied="Baned",
        concentration=True, duration_rounds=10,
        description="Baned target subtracts 1d4 from attack rolls and saving throws (Charisma save, concentration, 1 minute).",
    ),
    "Shield of Faith": Spell(
        name="Shield of Faith", level=1, school=SpellSchool.ABJURATION,
        casting_time=CastingTime.BONUS_ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S", "M"], material_component="small parchment with sacred text",
        condition_applied="Shielded", concentration=True, duration_rounds=10,
        description="A shield of light grants +2 to Armor Class (concentration, 1 minute).",
    ),
    "Longstrider": Spell(
        name="Longstrider", level=1, school=SpellSchool.TRANSMUTATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
        components=["V", "S", "M"], material_component="pinch of dirt",
        condition_applied="Speed Boosted", duration_rounds=60,
        description="Target's speed increases by 10 feet (1 hour).",
    ),
    "Armor of Agathys": Spell(
        name="Armor of Agathys", level=2, school=SpellSchool.ABJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S", "M"], material_component="piece of frostfire-warped metal",
        description="Frostfire armor grants 5 temporary HP per slot level (retaliation damage on being hit is not modeled).",
    ),
    "False Life": Spell(
        name="False Life", level=2, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S", "M"], material_component="small amount of alcohol or strong spirits",
        description="Bolstered illusion grants 1d4+4 temporary HP (per slot level).",
    ),
    # --- Level 2 (added) ---
    "Blindness/Deafness": Spell(
        name="Blindness/Deafness", level=2, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
        components=["V"], damage_dice=None, saving_throw=Ability.CON,
        condition_applied="Blinded", duration_rounds=60,
        description="Blindness (Constitution save, ends after 1 minute; repeated saves not modeled).",
    ),
    "Ray of Enfeeblement": Spell(
        name="Ray of Enfeeblement", level=2, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], damage_dice="2d6", damage_type=DamageType.NECROTIC,
        requires_attack_roll=True, concentration=True, duration_rounds=60,
        condition_applied="Enfeebled",
        description="Shadows weaken the target (spell attack, concentration): the target's Strength-based damage is halved and Strength saves have disadvantage.",
    ),
    "Suggestion": Spell(
        name="Suggestion", level=2, school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
        components=["V", "M"], saving_throw=Ability.WIS,
        condition_applied="Charmed", concentration=True,
        description="Suggestion (Wisdom save; course of action is narrated).",
    ),
    "Invisibility": Spell(
        name="Invisibility", level=2, school=SpellSchool.ILLUSION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
        components=["V", "S"], condition_applied="Invisible",
        concentration=True, duration_rounds=60,
        description="Target becomes Invisible (concentration, 1 minute).",
    ),
    "Shatter": Spell(
        name="Shatter", level=2, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S", "M"], damage_dice="3d8", damage_type=DamageType.THUNDER,
        saving_throw=Ability.CON, higher_level_dice="1d8",
        description="Shattering noise (Constitution save). Area effect: VK single-target only.",
    ),
    # --- Level 3 (added) ---
    "Dispel Magic": Spell(
        name="Dispel Magic", level=3, school=SpellSchool.ABJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S"],
        description="Ends one spell of 3rd level or lower on the target (ability check vs higher).",
    ),
    "Remove Curse": Spell(
        name="Remove Curse", level=3, school=SpellSchool.ABJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
        components=["V", "S"],
        description="Touch ends one curse or magical effect on the target.",
    ),
    "Vampiric Touch": Spell(
        name="Vampiric Touch", level=3, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.TOUCH,
        components=["V", "S"], damage_dice="3d6", damage_type=DamageType.NECROTIC,
        requires_attack_roll=True, concentration=True, duration_rounds=60,
        higher_level_dice="1d6",
        description="Melee spell attack draining life; caster regains HP equal to necrotic damage dealt (concentration ongoing drain not modeled).",
    ),
    # --- Ritual utility spells (out-of-combat; engine ritual casting) ---
    "Detect Magic": Spell(
        name="Detect Magic", level=1, school=SpellSchool.DIVINATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S"], concentration=True, duration_rounds=60, ritual=True,
        description="Sense magic within 30 feet for 10 minutes (concentration).",
    ),
    "Alarm": Spell(
        name="Alarm", level=1, school=SpellSchool.ABJURATION,
        casting_time=CastingTime.MINUTE_10, spell_range=SpellRange.FEET_30,
        components=["V", "S", "M"], ritual=True, duration_rounds=480,
        description="Wards an area for 8 hours.",
    ),
    "Comprehend Languages": Spell(
        name="Comprehend Languages", level=1, school=SpellSchool.DIVINATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S", "M"], ritual=True, duration_rounds=60,
        description="Understand spoken languages for 1 hour.",
    ),
    "Purify Food and Drink": Spell(
        name="Purify Food and Drink", level=1, school=SpellSchool.TRANSMUTATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_10,
        components=["V", "S"], ritual=True,
        description="Purify food and drink within 10 feet.",
    ),
    "Speak with Animals": Spell(
        name="Speak with Animals", level=1, school=SpellSchool.DIVINATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S"], ritual=True, duration_rounds=60,
        description="Communicate with beasts and have them understand for 10 minutes.",
    ),
    "Unseen Servant": Spell(
        name="Unseen Servant", level=1, school=SpellSchool.CONJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S", "M"], ritual=True, duration_rounds=60,
        description="An invisible force performs simple tasks for 1 hour.",
    ),
    "Water Breathing": Spell(
        name="Water Breathing", level=3, school=SpellSchool.TRANSMUTATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
        components=["V", "S", "M"], ritual=True, duration_rounds=1440,
        description="Up to ten creatures can breathe underwater for 24 hours.",
    ),
}

# --- Stage 9 additions: more PHB spells on the same mechanics ---
SPELL_CATALOG.update({
    "Eldritch Blast": Spell(
        name="Eldritch Blast", level=0, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S"], damage_dice="1d10", damage_type=DamageType.FORCE,
        requires_attack_roll=True,
        description="A beam of crackling energy streaks toward a creature.",
    ),
    "Chill Touch": Spell(
        name="Chill Touch", level=0, school=SpellSchool.NECROMANCY,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S"], damage_dice="1d8", damage_type=DamageType.NECROTIC,
        requires_attack_roll=True,
        description="A ghostly chill briefly prevents the target from regaining hit points.",
    ),
    "Mind Sliver": Spell(
        name="Mind Sliver", level=0, school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V"], damage_dice="1d6", damage_type=DamageType.PSYCHIC,
        saving_throw=Ability.INT,
        description="A psychic spike drives into the target's mind (Intelligence save).",
    ),
    "Witch Bolt": Spell(
        name="Witch Bolt", level=1, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_30,
        components=["V", "S", "M"], damage_dice="1d12", damage_type=DamageType.LIGHTNING,
        requires_attack_roll=True,
        description="A crackling beam of lightning lashes out at a creature.",
    ),
    "Chaos Bolt": Spell(
        name="Chaos Bolt", level=1, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S"], damage_dice="2d8", damage_type=DamageType.FORCE,
        requires_attack_roll=True,
        description="A bolt of chaotic energy (type varies in the full rules; force here).",
    ),
    "Dissonant Whispers": Spell(
        name="Dissonant Whispers", level=1, school=SpellSchool.ENCHANTMENT,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V"],
        damage_dice="3d6", damage_type=DamageType.PSYCHIC, saving_throw=Ability.WIS,
        description="A discordant whisper rattles a creature's mind (Wisdom save).",
    ),
    "Moonbeam": Spell(
        name="Moonbeam", level=2, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S", "M"], damage_dice="2d10", damage_type=DamageType.RADIANT,
        saving_throw=Ability.CON,
        description="A shaft of moonlight strikes the target (Constitution save).",
    ),
    "Web": Spell(
        name="Web", level=2, school=SpellSchool.CONJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S", "M"], saving_throw=Ability.DEX,
        condition_applied="Restrained",
        description="Sticky webs restrain creatures in the area (Dexterity save).",
    ),
    "Flaming Sphere": Spell(
        name="Flaming Sphere", level=2, school=SpellSchool.CONJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S", "M"], damage_dice="2d6", damage_type=DamageType.FIRE,
        requires_attack_roll=True,
        description="A burning sphere slams into a creature (attack roll).",
    ),
    "Spirit Guardians": Spell(
        name="Spirit Guardians", level=3, school=SpellSchool.CONJURATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S", "M"], damage_dice="3d8", damage_type=DamageType.RADIANT,
        saving_throw=Ability.WIS, area_radius_ft=15,
        description="Guardian spirits punish enemies around you (Wisdom save).",
    ),
    "Mass Healing Word": Spell(
        name="Mass Healing Word", level=3, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.BONUS_ACTION, spell_range=SpellRange.FEET_60,
        components=["V"], healing_dice="1d4", area_radius_ft=20,
        description="As Healing Word, affecting several allies at once.",
    ),
    "Ice Storm": Spell(
        name="Ice Storm", level=4, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_300 if hasattr(SpellRange, "FEET_300") else SpellRange.FEET_150,
        components=["V", "S", "M"], damage_dice="4d6", damage_type=DamageType.COLD,
        saving_throw=Ability.DEX, area_radius_ft=20,
        description="Ice and hail pummel the area (Dexterity save; bludgeoning half simplified away).",
    ),
    "Wall of Fire": Spell(
        name="Wall of Fire", level=4, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_120,
        components=["V", "S", "M"], damage_dice="5d8", damage_type=DamageType.FIRE,
        saving_throw=Ability.DEX, area_radius_ft=20,
        description="A sheet of flame burns creatures in the area (Dexterity save).",
    ),
    "Cone of Cold": Spell(
        name="Cone of Cold", level=5, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.SELF,
        components=["V", "S", "M"], damage_dice="8d8", damage_type=DamageType.COLD,
        saving_throw=Ability.CON, area_radius_ft=15,
        description="A blast of cold air (Constitution save).",
    ),
    "Chain Lightning": Spell(
        name="Chain Lightning", level=6, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_150,
        components=["V", "S", "M"], damage_dice="10d8", damage_type=DamageType.LIGHTNING,
        saving_throw=Ability.DEX, area_radius_ft=15,
        description="Lightning leaps between creatures in the area (Dexterity save).",
    ),
    "Heal": Spell(
        name="Heal", level=6, school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION, spell_range=SpellRange.FEET_60,
        components=["V", "S"], healing_dice="10d4",
        description="A powerful restoring touch (plus spellcasting modifier).",
    ),
})

# Mark the pre-existing area spells.
for _area_name, _radius in (
    ("Burning Hands", 15), ("Thunderwave", 15), ("Fireball", 20),
    ("Lightning Bolt", 15), ("Shatter", 10),
):
    if _area_name in SPELL_CATALOG:
        SPELL_CATALOG[_area_name].area_radius_ft = _radius

