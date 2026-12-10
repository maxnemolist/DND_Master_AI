"""Racial reference tables for the character system."""

from .enums import Ability, Race, Size
from .features import Feature, FeatureSource, MechanicalEffect

RACIAL_ABILITY_BONUSES: dict[Race, dict[Ability, int]] = {
    Race.HUMAN: {a: 1 for a in Ability},
    Race.ELF: {Ability.DEX: 2},
    Race.DWARF: {Ability.CON: 2},
    Race.HALFLING: {Ability.DEX: 2},
    Race.HALF_ORC: {Ability.STR: 2, Ability.CON: 1},
    Race.GNOME: {Ability.INT: 2},
    Race.TIEFLING: {Ability.CHA: 2, Ability.INT: 1},
    # Giff ability scores are taken from the imported character sheet.
    Race.GIFF: {},
}

RACIAL_SIZE: dict[Race, Size] = {
    Race.HUMAN: Size.MEDIUM,
    Race.ELF: Size.MEDIUM,
    Race.DWARF: Size.MEDIUM,
    Race.HALFLING: Size.SMALL,
    Race.HALF_ORC: Size.MEDIUM,
    Race.GNOME: Size.SMALL,
    Race.TIEFLING: Size.MEDIUM,
    Race.GIFF: Size.MEDIUM,
}

RACIAL_SPEED: dict[Race, int] = {
    Race.HUMAN: 30,
    Race.ELF: 30,
    Race.DWARF: 25,
    Race.HALFLING: 25,
    Race.HALF_ORC: 30,
    Race.GNOME: 25,
    Race.TIEFLING: 30,
    Race.GIFF: 30,
}

# ── Racial features catalog ──────────────────────────────────────────────

_RS = FeatureSource.RACE  # shorthand

RACIAL_FEATURES: dict[Race, list[Feature]] = {
    Race.HUMAN: [],  # +1 to all handled by ability bonuses
    # Spelljammer-specific Giff traits are not yet automated by the combat engine.
    Race.GIFF: [],
    Race.ELF: [
        Feature(
            name="Darkvision",
            source=_RS,
            source_name="Elf",
            description="You can see in dim light within 60 feet as if bright light.",
            effects=[MechanicalEffect(effect_type="darkvision", value=60)],
        ),
        Feature(
            name="Keen Senses",
            source=_RS,
            source_name="Elf",
            description="You have proficiency in the Perception skill.",
            effects=[
                MechanicalEffect(effect_type="skill_proficiency", value="Perception")
            ],
        ),
        Feature(
            name="Fey Ancestry",
            source=_RS,
            source_name="Elf",
            description="You have advantage on saving throws against being charmed.",
            effects=[
                MechanicalEffect(effect_type="save_advantage", value="charmed")
            ],
        ),
    ],
    Race.DWARF: [
        Feature(
            name="Darkvision",
            source=_RS,
            source_name="Dwarf",
            description="You can see in dim light within 60 feet as if bright light.",
            effects=[MechanicalEffect(effect_type="darkvision", value=60)],
        ),
        Feature(
            name="Dwarven Resilience",
            source=_RS,
            source_name="Dwarf",
            description="Advantage on saves vs poison; resistance to poison damage.",
            effects=[
                MechanicalEffect(effect_type="save_advantage", value="poison"),
                MechanicalEffect(effect_type="damage_resistance", value="poison"),
            ],
        ),
        Feature(
            name="Stonecunning",
            source=_RS,
            source_name="Dwarf",
            description="Double proficiency bonus on History checks related to stonework.",
            effects=[
                MechanicalEffect(effect_type="expertise_conditional", value="stonework")
            ],
        ),
    ],
    Race.HALFLING: [
        Feature(
            name="Lucky",
            source=_RS,
            source_name="Halfling",
            description="Reroll natural 1 on attack, ability check, or saving throw.",
            effects=[MechanicalEffect(effect_type="reroll_nat1", value=1)],
        ),
        Feature(
            name="Brave",
            source=_RS,
            source_name="Halfling",
            description="Advantage on saving throws against being frightened.",
            effects=[
                MechanicalEffect(effect_type="save_advantage", value="frightened")
            ],
        ),
        Feature(
            name="Halfling Nimbleness",
            source=_RS,
            source_name="Halfling",
            description="You can move through the space of any creature one size larger.",
            effects=[
                MechanicalEffect(
                    effect_type="movement_through_larger", value=1
                )
            ],
        ),
    ],
    Race.HALF_ORC: [
        Feature(
            name="Darkvision",
            source=_RS,
            source_name="Half-Orc",
            description="You can see in dim light within 60 feet as if bright light.",
            effects=[MechanicalEffect(effect_type="darkvision", value=60)],
        ),
        Feature(
            name="Relentless Endurance",
            source=_RS,
            source_name="Half-Orc",
            description="Drop to 1 HP instead of 0 once per long rest.",
            effects=[
                MechanicalEffect(effect_type="relentless_endurance", value=1)
            ],
        ),
        Feature(
            name="Savage Attacks",
            source=_RS,
            source_name="Half-Orc",
            description="Roll one extra damage die on melee critical hits.",
            effects=[
                MechanicalEffect(effect_type="savage_attacks", value=1)
            ],
        ),
    ],
    Race.GNOME: [
        Feature(
            name="Darkvision",
            source=_RS,
            source_name="Gnome",
            description="You can see in dim light within 60 feet as if bright light.",
            effects=[MechanicalEffect(effect_type="darkvision", value=60)],
        ),
        Feature(
            name="Gnome Cunning",
            source=_RS,
            source_name="Gnome",
            description="Advantage on INT, WIS, CHA saves against magic.",
            effects=[
                MechanicalEffect(
                    effect_type="save_advantage_magic",
                    value=["INT", "WIS", "CHA"],
                )
            ],
        ),
    ],
    Race.TIEFLING: [
        Feature(
            name="Darkvision",
            source=_RS,
            source_name="Tiefling",
            description="You can see in dim light within 60 feet as if bright light.",
            effects=[MechanicalEffect(effect_type="darkvision", value=60)],
        ),
        Feature(
            name="Hellish Resistance",
            source=_RS,
            source_name="Tiefling",
            description="You have resistance to fire damage.",
            effects=[MechanicalEffect(effect_type="damage_resistance", value="fire")],
        ),
        Feature(
            name="Infernal Legacy",
            source=_RS,
            source_name="Tiefling",
            description="You know the thaumaturgy cantrip.",
            effects=[
                MechanicalEffect(effect_type="cantrip", value="thaumaturgy")
            ],
        ),
    ],
}


# Werewolf lineage (Van Richten's Guide to Ravenloft / homebrew).
RACIAL_FEATURES[Race.WEREWOLF] = [
    Feature(
        name="Darkvision",
        source=_RS,
        source_name="Werewolf",
        description="You can see in dim light within 60 feet as if bright light.",
        effects=[MechanicalEffect(effect_type="darkvision", value=60)],
    ),
    Feature(
        name="Keen Smell",
        source=_RS,
        source_name="Werewolf",
        description="You have advantage on Wisdom (Perception) checks that rely on smell.",
        effects=[
            MechanicalEffect(effect_type="save_advantage", value="perception_smell")
        ],
    ),
]

# Fairy (MPMM) racial traits. Flight is descriptive here: the engine's
# single ground-speed field stays 30 ft (see the note at the end of this
# module), while the trait is recorded for the sheet/combat narration.
RACIAL_FEATURES[Race.FAIRY] = [
    Feature(
        name="Darkvision",
        source=_RS,
        source_name="Fairy",
        description="You can see in dim light within 60 feet as if bright light.",
        effects=[MechanicalEffect(effect_type="darkvision", value=60)],
    ),
    Feature(
        name="Faerie Magic",
        source=_RS,
        source_name="Fairy",
        description="You know the dancing lights cantrip; at 3rd level you can cast faerie fire once per long rest, and at 5th level greater invisibility once per long rest (Charisma is the spellcasting ability).",
        effects=[MechanicalEffect(effect_type="cantrip", value="Dancing Lights")],
    ),
    Feature(
        name="Flight",
        source=_RS,
        source_name="Fairy",
        description="You have a flying speed equal to your walking speed.",
        effects=[MechanicalEffect(effect_type="flight", value=30)],
    ),
    Feature(
        name="Magic Resistance",
        source=_RS,
        source_name="Fairy",
        description="You have advantage on saving throws against spells.",
        effects=[
            MechanicalEffect(
                effect_type="save_advantage_magic",
                value=["STR", "DEX", "CON", "INT", "WIS", "CHA"],
            )
        ],
    ),
]


RACIAL_FEATURES[Race.AARAKOCRA] = [
    Feature(
        name="Flight",
        source=_RS,
        source_name="Aarakocra",
        description="You have a flying speed of 50 feet.",
        effects=[MechanicalEffect(effect_type="flight", value=50)],
    ),
]

# All remaining races and lineages listed by dnd.su are valid character origins.
# Their imported ability scores are authoritative; no hidden score changes are
# applied here. Entries without an individually implemented rules profile use
# the conservative Medium/30 ft. baseline until their source-specific traits
# are implemented.
for _race in Race:
    RACIAL_ABILITY_BONUSES.setdefault(_race, {})
    RACIAL_SIZE.setdefault(_race, Size.MEDIUM)
    RACIAL_SPEED.setdefault(_race, 30)
    RACIAL_FEATURES.setdefault(_race, [])

# Widely used published movement/size profiles that differ from the baseline.
for _race in (Race.AARAKOCRA,):
    RACIAL_SPEED[_race] = 30  # legacy and MPMM versions differ; sheet speed takes precedence in combat
for _race in (
    Race.GOBLIN, Race.KOBOLD, Race.FAIRY, Race.AUTOGNOME, Race.DEEP_GNOME,
    Race.GRUNG, Race.KHENRA,
):
    RACIAL_SIZE[_race] = Size.SMALL
RACIAL_SPEED.update({
    Race.CENTAUR: 40,
    Race.LEONIN: 35,
    Race.SATYR: 35,
    Race.KHENRA: 35,
    Race.DHAMPIR: 35,
    Race.DWARF: 25,
    Race.HALFLING: 25,
    Race.GNOME: 25,
    Race.DEEP_GNOME: 25,
    Race.DUERGAR: 25,
    Race.GRUNG: 25,
    Race.WINTERFOLK_HALFLING: 25,
})
# Distinct movement modes (flight, swim, climb) remain descriptive traits;
# the current combat map has a single ground-speed field and must not silently
# replace that value with an unsupported movement mode.
