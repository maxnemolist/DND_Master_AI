"""Class reference tables for the character system."""

from pydantic import BaseModel

from .enums import Ability, CharacterClass, Skill
from .features import Feature, FeatureSource, MechanicalEffect

CLASS_HIT_DIE: dict[CharacterClass, str] = {
    CharacterClass.BARBARIAN: "1d12",
    CharacterClass.FIGHTER: "1d10",
    CharacterClass.RANGER: "1d10",
    CharacterClass.CLERIC: "1d8",
    CharacterClass.ROGUE: "1d8",
    CharacterClass.WIZARD: "1d6",
}

CLASS_SAVING_THROWS: dict[CharacterClass, tuple[Ability, Ability]] = {
    CharacterClass.FIGHTER: (Ability.STR, Ability.CON),
    CharacterClass.WIZARD: (Ability.INT, Ability.WIS),
    CharacterClass.ROGUE: (Ability.DEX, Ability.INT),
    CharacterClass.CLERIC: (Ability.WIS, Ability.CHA),
    CharacterClass.RANGER: (Ability.STR, Ability.DEX),
    CharacterClass.BARBARIAN: (Ability.STR, Ability.CON),
}

# Max face value of each class hit die (parsed from CLASS_HIT_DIE).
_HIT_DIE_MAX: dict[CharacterClass, int] = {
    cls: int(die.split("d")[1]) for cls, die in CLASS_HIT_DIE.items()
}

# ── Class skill choices ──────────────────────────────────────────────────


class ClassSkillConfig(BaseModel):
    """How many skills a class picks and from which options."""

    choose: int
    options: list[Skill]


CLASS_SKILL_CHOICES: dict[CharacterClass, ClassSkillConfig] = {
    CharacterClass.FIGHTER: ClassSkillConfig(
        choose=2,
        options=[
            Skill.ACROBATICS,
            Skill.ANIMAL_HANDLING,
            Skill.ATHLETICS,
            Skill.HISTORY,
            Skill.INSIGHT,
            Skill.INTIMIDATION,
            Skill.PERCEPTION,
            Skill.SURVIVAL,
        ],
    ),
    CharacterClass.WIZARD: ClassSkillConfig(
        choose=2,
        options=[
            Skill.ARCANA,
            Skill.HISTORY,
            Skill.INSIGHT,
            Skill.INVESTIGATION,
            Skill.MEDICINE,
            Skill.RELIGION,
        ],
    ),
    CharacterClass.ROGUE: ClassSkillConfig(
        choose=4,
        options=[
            Skill.ACROBATICS,
            Skill.ATHLETICS,
            Skill.DECEPTION,
            Skill.INSIGHT,
            Skill.INTIMIDATION,
            Skill.INVESTIGATION,
            Skill.PERCEPTION,
            Skill.PERFORMANCE,
            Skill.PERSUASION,
            Skill.SLEIGHT_OF_HAND,
            Skill.STEALTH,
        ],
    ),
    CharacterClass.CLERIC: ClassSkillConfig(
        choose=2,
        options=[
            Skill.HISTORY,
            Skill.INSIGHT,
            Skill.MEDICINE,
            Skill.PERSUASION,
            Skill.RELIGION,
        ],
    ),
    CharacterClass.RANGER: ClassSkillConfig(
        choose=3,
        options=[
            Skill.ANIMAL_HANDLING,
            Skill.ATHLETICS,
            Skill.INSIGHT,
            Skill.INVESTIGATION,
            Skill.NATURE,
            Skill.PERCEPTION,
            Skill.STEALTH,
            Skill.SURVIVAL,
        ],
    ),
    CharacterClass.BARBARIAN: ClassSkillConfig(
        choose=2,
        options=[
            Skill.ANIMAL_HANDLING,
            Skill.ATHLETICS,
            Skill.INTIMIDATION,
            Skill.NATURE,
            Skill.PERCEPTION,
            Skill.SURVIVAL,
        ],
    ),
}

# ── Class features catalog (level 1 only) ────────────────────────────────

_CS = FeatureSource.CLASS  # shorthand

CLASS_FEATURES: dict[CharacterClass, list[Feature]] = {
    CharacterClass.FIGHTER: [
        Feature(
            name="Fighting Style",
            source=_CS,
            source_name="Fighter",
            description="You adopt a particular style of fighting as your specialty.",
            effects=[MechanicalEffect(effect_type="fighting_style", value=1)],
        ),
        Feature(
            name="Second Wind",
            source=_CS,
            source_name="Fighter",
            description="Bonus action to regain 1d10 + fighter level HP, proficiency bonus times per long rest (2024).",
            effects=[MechanicalEffect(effect_type="second_wind", value="1d10")],
        ),
        Feature(
            name="Weapon Mastery",
            source=_CS,
            source_name="Fighter",
            description="Use the mastery property of weapons you are proficient with (Vex/Topple/Graze/Sap implemented; others recorded).",
            effects=[MechanicalEffect(effect_type="weapon_mastery", value=3)],
        ),
        Feature(
            name="Action Surge",
            source=_CS,
            source_name="Fighter",
            description="Once per long rest (twice at level 17), surge to regain one spent Action.",
            effects=[MechanicalEffect(effect_type="action_surge", value=1)],
            level_requirement=2,
        ),
    ],
    CharacterClass.WIZARD: [
        Feature(
            name="Arcane Recovery",
            source=_CS,
            source_name="Wizard",
            description="Recover spell slots during a short rest once per day.",
            effects=[MechanicalEffect(effect_type="arcane_recovery", value=1)],
        ),
        Feature(
            name="Spellcasting",
            source=_CS,
            source_name="Wizard",
            description="You can cast wizard spells using INT as your spellcasting ability.",
            effects=[
                MechanicalEffect(effect_type="spellcasting", value="INT")
            ],
        ),
    ],
    CharacterClass.ROGUE: [
        Feature(
            name="Sneak Attack",
            source=_CS,
            source_name="Rogue",
            description="Extra 1d6 damage when you have advantage or an ally is adjacent.",
            effects=[MechanicalEffect(effect_type="sneak_attack", value="1d6")],
        ),
        Feature(
            name="Expertise",
            source=_CS,
            source_name="Rogue",
            description="Double proficiency bonus for two chosen skill proficiencies.",
            effects=[MechanicalEffect(effect_type="expertise", value=2)],
        ),
        Feature(
            name="Thieves' Cant",
            source=_CS,
            source_name="Rogue",
            description="You know thieves' cant, a secret mix of dialect and coded messages.",
            effects=[
                MechanicalEffect(effect_type="language", value="Thieves' Cant")
            ],
        ),
    ],
    CharacterClass.CLERIC: [
        Feature(
            name="Spellcasting",
            source=_CS,
            source_name="Cleric",
            description="You can cast cleric spells using WIS as your spellcasting ability.",
            effects=[
                MechanicalEffect(effect_type="spellcasting", value="WIS")
            ],
        ),
        Feature(
            name="Divine Domain",
            source=_CS,
            source_name="Cleric",
            description="Choose a domain that grants bonus spells and features.",
            effects=[MechanicalEffect(effect_type="divine_domain", value=1)],
        ),
    ],
    CharacterClass.RANGER: [
        Feature(
            name="Favored Enemy",
            source=_CS,
            source_name="Ranger",
            description="Advantage on Survival checks to track and INT checks to recall info about chosen enemy type.",
            effects=[MechanicalEffect(effect_type="favored_enemy", value=1)],
        ),
        Feature(
            name="Natural Explorer",
            source=_CS,
            source_name="Ranger",
            description="You are adept at traveling and surviving in a chosen terrain.",
            effects=[
                MechanicalEffect(effect_type="natural_explorer", value=1)
            ],
        ),
        Feature(
            name="Weapon Mastery",
            source=_CS,
            source_name="Ranger",
            description="Use the mastery property of weapons you are proficient with (Vex/Topple/Graze/Sap implemented; others recorded).",
            effects=[MechanicalEffect(effect_type="weapon_mastery", value=2)],
        ),
    ],
    CharacterClass.BARBARIAN: [
        Feature(
            name="Rage",
            source=_CS,
            source_name="Barbarian",
            description="Bonus action to enter a rage (proficiency bonus times per long rest): bonus melee damage and resistance to bludgeoning, piercing and slashing damage while raging.",
            effects=[
                MechanicalEffect(effect_type="rage", value=2),
            ],
        ),
        Feature(
            name="Unarmored Defense",
            source=_CS,
            source_name="Barbarian",
            description="While not wearing armor, AC = 10 + DEX mod + CON mod.",
            effects=[
                MechanicalEffect(effect_type="unarmored_defense", value="CON")
            ],
        ),
        Feature(
            name="Weapon Mastery",
            source=_CS,
            source_name="Barbarian",
            description="Use the mastery property of weapons you are proficient with (Vex/Topple/Graze/Sap implemented; others recorded).",
            effects=[MechanicalEffect(effect_type="weapon_mastery", value=2)],
        ),
    ],
}


# Extended catalog from dnd.su. Official classes use their standard 5e hit dice
# and saving throws. Homebrew/sidekick entries receive an explicitly generic
# combat profile so imported characters can participate without inventing
# subclass features or modifying the ability scores from their character sheet.
CLASS_HIT_DIE.update({
    CharacterClass.BARD: "1d8",
    CharacterClass.DRUID: "1d8",
    CharacterClass.ARTIFICER: "1d8",
    CharacterClass.WARLOCK: "1d8",
    CharacterClass.MONK: "1d8",
    CharacterClass.PALADIN: "1d10",
    CharacterClass.SORCERER: "1d6",
    CharacterClass.WARRIOR_SIDEKICK: "1d10",
    CharacterClass.SPELLCASTER_SIDEKICK: "1d6",
    CharacterClass.EXPERT_SIDEKICK: "1d8",
    CharacterClass.ALCHEMIST: "1d8",
    CharacterClass.ALTERNATE_BARBARIAN: "1d12",
    CharacterClass.ALTERNATE_FIGHTER: "1d10",
    CharacterClass.ALTERNATE_MONK: "1d8",
    CharacterClass.ALTERNATE_ROGUE: "1d8",
    CharacterClass.WARLORD: "1d10",
    CharacterClass.JAEGER: "1d10",
    CharacterClass.STARGAZER: "1d8",
    CharacterClass.BLOOD_HUNTER: "1d10",
    CharacterClass.MAGUS: "1d8",
    CharacterClass.MYSTIC: "1d8",
    CharacterClass.LINGERING_SOUL: "1d8",
    CharacterClass.SAVANT: "1d8",
    CharacterClass.RUNEKEEPER: "1d8",
    CharacterClass.SHAMAN: "1d8",
})

CLASS_SAVING_THROWS.update({
    CharacterClass.BARD: (Ability.DEX, Ability.CHA),
    CharacterClass.DRUID: (Ability.INT, Ability.WIS),
    CharacterClass.ARTIFICER: (Ability.CON, Ability.INT),
    CharacterClass.WARLOCK: (Ability.WIS, Ability.CHA),
    CharacterClass.MONK: (Ability.STR, Ability.DEX),
    CharacterClass.PALADIN: (Ability.WIS, Ability.CHA),
    CharacterClass.SORCERER: (Ability.CON, Ability.CHA),
    CharacterClass.WARRIOR_SIDEKICK: (Ability.STR, Ability.CON),
    CharacterClass.SPELLCASTER_SIDEKICK: (Ability.WIS, Ability.CHA),
    CharacterClass.EXPERT_SIDEKICK: (Ability.DEX, Ability.INT),
    CharacterClass.ALCHEMIST: (Ability.CON, Ability.INT),
    CharacterClass.ALTERNATE_BARBARIAN: (Ability.STR, Ability.CON),
    CharacterClass.ALTERNATE_FIGHTER: (Ability.STR, Ability.CON),
    CharacterClass.ALTERNATE_MONK: (Ability.STR, Ability.DEX),
    CharacterClass.ALTERNATE_ROGUE: (Ability.DEX, Ability.INT),
    CharacterClass.WARLORD: (Ability.STR, Ability.CHA),
    CharacterClass.JAEGER: (Ability.DEX, Ability.WIS),
    CharacterClass.STARGAZER: (Ability.WIS, Ability.CHA),
    CharacterClass.BLOOD_HUNTER: (Ability.DEX, Ability.INT),
    CharacterClass.MAGUS: (Ability.STR, Ability.INT),
    CharacterClass.MYSTIC: (Ability.INT, Ability.WIS),
    CharacterClass.LINGERING_SOUL: (Ability.WIS, Ability.CHA),
    CharacterClass.SAVANT: (Ability.INT, Ability.WIS),
    CharacterClass.RUNEKEEPER: (Ability.CON, Ability.INT),
    CharacterClass.SHAMAN: (Ability.WIS, Ability.CHA),
})

_ALL_SKILLS = list(Skill)
CLASS_SKILL_CHOICES.update({
    CharacterClass.BARD: ClassSkillConfig(choose=3, options=_ALL_SKILLS),
    CharacterClass.DRUID: ClassSkillConfig(choose=2, options=[
        Skill.ANIMAL_HANDLING, Skill.ARCANA, Skill.INSIGHT, Skill.MEDICINE,
        Skill.NATURE, Skill.PERCEPTION, Skill.RELIGION, Skill.SURVIVAL,
    ]),
    CharacterClass.ARTIFICER: ClassSkillConfig(choose=2, options=[
        Skill.ARCANA, Skill.HISTORY, Skill.INVESTIGATION, Skill.MEDICINE,
        Skill.NATURE, Skill.PERCEPTION, Skill.SLEIGHT_OF_HAND,
    ]),
    CharacterClass.WARLOCK: ClassSkillConfig(choose=2, options=[
        Skill.ARCANA, Skill.DECEPTION, Skill.HISTORY, Skill.INTIMIDATION,
        Skill.INVESTIGATION, Skill.NATURE, Skill.RELIGION,
    ]),
    CharacterClass.MONK: ClassSkillConfig(choose=2, options=[
        Skill.ACROBATICS, Skill.ATHLETICS, Skill.HISTORY, Skill.INSIGHT,
        Skill.RELIGION, Skill.STEALTH,
    ]),
    CharacterClass.PALADIN: ClassSkillConfig(choose=2, options=[
        Skill.ATHLETICS, Skill.INSIGHT, Skill.INTIMIDATION, Skill.MEDICINE,
        Skill.PERSUASION, Skill.RELIGION,
    ]),
    CharacterClass.SORCERER: ClassSkillConfig(choose=2, options=[
        Skill.ARCANA, Skill.DECEPTION, Skill.INSIGHT, Skill.INTIMIDATION,
        Skill.PERSUASION, Skill.RELIGION,
    ]),
})
# Sidekicks and non-core Homebrew classes use a flexible skill shortlist. The
# imported character sheet remains the source of actual proficiency choices.
for _class in (
    CharacterClass.WARRIOR_SIDEKICK, CharacterClass.SPELLCASTER_SIDEKICK,
    CharacterClass.EXPERT_SIDEKICK, CharacterClass.ALCHEMIST,
    CharacterClass.ALTERNATE_BARBARIAN, CharacterClass.ALTERNATE_FIGHTER,
    CharacterClass.ALTERNATE_MONK, CharacterClass.ALTERNATE_ROGUE,
    CharacterClass.WARLORD, CharacterClass.JAEGER, CharacterClass.STARGAZER,
    CharacterClass.BLOOD_HUNTER, CharacterClass.MAGUS, CharacterClass.MYSTIC,
    CharacterClass.LINGERING_SOUL, CharacterClass.SAVANT,
    CharacterClass.RUNEKEEPER, CharacterClass.SHAMAN,
):
    CLASS_SKILL_CHOICES.setdefault(
        _class, ClassSkillConfig(choose=2, options=_ALL_SKILLS)
    )
    CLASS_FEATURES.setdefault(_class, [])

# Level-1 features for the additional official Player's Handbook/Tasha classes.
CLASS_FEATURES.update({
    CharacterClass.BARD: [
        Feature(
            name="Bardic Inspiration",
            source=_CS,
            source_name="Bard",
            description="Grant an ally a bonus die to an ability check, attack roll, or saving throw.",
            effects=[MechanicalEffect(effect_type="bardic_inspiration", value="1d6")],
        ),
        Feature(
            name="Spellcasting",
            source=_CS,
            source_name="Bard",
            description="Charisma-based spellcasting.",
            effects=[MechanicalEffect(effect_type="spellcasting", value="CHA")],
        ),
    ],
    CharacterClass.DRUID: [
        Feature(
            name="Druidic",
            source=_CS,
            source_name="Druid",
            description="You know the secret language of druids.",
            effects=[MechanicalEffect(effect_type="language", value="Druidic")],
        ),
        Feature(
            name="Spellcasting",
            source=_CS,
            source_name="Druid",
            description="Wisdom-based spellcasting.",
            effects=[MechanicalEffect(effect_type="spellcasting", value="WIS")],
        ),
    ],
    CharacterClass.ARTIFICER: [
        Feature(
            name="Magical Tinkering",
            source=_CS,
            source_name="Artificer",
            description="Imbue a tiny nonmagical object with a minor magical property.",
            effects=[MechanicalEffect(effect_type="magical_tinkering", value=1)],
        ),
        Feature(
            name="Spellcasting",
            source=_CS,
            source_name="Artificer",
            description="Intelligence-based spellcasting.",
            effects=[MechanicalEffect(effect_type="spellcasting", value="INT")],
        ),
    ],
    CharacterClass.WARLOCK: [
        Feature(
            name="Otherworldly Patron",
            source=_CS,
            source_name="Warlock",
            description="You have made a pact with an otherworldly being.",
            effects=[MechanicalEffect(effect_type="otherworldly_patron", value=1)],
        ),
        Feature(
            name="Pact Magic",
            source=_CS,
            source_name="Warlock",
            description="Charisma-based pact magic.",
            effects=[MechanicalEffect(effect_type="spellcasting", value="CHA")],
        ),
    ],
    CharacterClass.MONK: [
        Feature(
            name="Unarmored Defense",
            source=_CS,
            source_name="Monk",
            description="While unarmored, AC equals 10 + DEX modifier + WIS modifier.",
            effects=[MechanicalEffect(effect_type="unarmored_defense", value="WIS")],
        ),
        Feature(
            name="Martial Arts",
            source=_CS,
            source_name="Monk",
            description="You can use Dexterity for unarmed strikes and monk weapons.",
            effects=[MechanicalEffect(effect_type="martial_arts", value="1d4")],
        ),
    ],
    CharacterClass.PALADIN: [
        Feature(
            name="Divine Sense",
            source=_CS,
            source_name="Paladin",
            description="Sense nearby celestials, fiends, and undead.",
            effects=[MechanicalEffect(effect_type="divine_sense", value=1)],
        ),
        Feature(
            name="Lay on Hands",
            source=_CS,
            source_name="Paladin",
            description="A healing pool equal to five times your paladin level.",
            effects=[MechanicalEffect(effect_type="lay_on_hands", value=5)],
        ),
    ],
    CharacterClass.SORCERER: [
        Feature(
            name="Spellcasting",
            source=_CS,
            source_name="Sorcerer",
            description="Charisma-based spellcasting.",
            effects=[MechanicalEffect(effect_type="spellcasting", value="CHA")],
        ),
        Feature(
            name="Sorcerous Origin",
            source=_CS,
            source_name="Sorcerer",
            description="Your innate source of magic grants additional features.",
            effects=[MechanicalEffect(effect_type="sorcerous_origin", value=1)],
        ),
    ],
})

# Extra Attack: martial classes gain a second weapon attack at 5th level
# (fighters a third at 11th). Counted by effect entries in engine.combat.
for _cls in (
    CharacterClass.BARBARIAN, CharacterClass.FIGHTER, CharacterClass.PALADIN,
    CharacterClass.RANGER, CharacterClass.MONK, CharacterClass.BLOOD_HUNTER,
    CharacterClass.WARLORD, CharacterClass.JAEGER,
    CharacterClass.ALTERNATE_BARBARIAN, CharacterClass.ALTERNATE_FIGHTER,
):
    CLASS_FEATURES.setdefault(_cls, []).append(
        Feature(
            name="Extra Attack",
            source=_CS,
            source_name=_cls.value,
            description="You can attack twice when you take the Attack action on your turn.",
            effects=[MechanicalEffect(effect_type="extra_attack", value=1)],
            level_requirement=5,
        )
    )
CLASS_FEATURES[CharacterClass.FIGHTER].append(
    Feature(
        name="Extra Attack",
        source=_CS,
        source_name="Fighter",
        description="You can attack three times when you take the Attack action on your turn.",
        effects=[MechanicalEffect(effect_type="extra_attack", value=1)],
        level_requirement=11,
    )
)
CLASS_FEATURES[CharacterClass.FIGHTER].append(
    Feature(
        name="Extra Attack",
        source=_CS,
        source_name="Fighter",
        description="You can attack four times when you take the Attack action on your turn.",
        effects=[MechanicalEffect(effect_type="extra_attack", value=1)],
        level_requirement=20,
    )
)


# ── Subclasses (2024 PHB) ────────────────────────────────────────────────
# Keyed by (class, normalized subclass key). Features with real engine
# mechanics are marked in their effect_type; the rest are registered flavor
# features so the subclass identity is known to the engine/sheet builders.


def _subclass_feature(name: str, source_name: str, level: int, effect_type: str, value=1):
    return Feature(
        name=name,
        source=_CS,
        source_name=source_name,
        description=f"{source_name} subclass feature.",
        effects=[MechanicalEffect(effect_type=effect_type, value=value)],
        level_requirement=level,
    )


SUBCLASS_FEATURES: dict[tuple[CharacterClass, str], list[Feature]] = {
    (CharacterClass.FIGHTER, "champion"): [
        Feature(
            name="Improved Critical",
            source=_CS,
            source_name="Fighter",
            description="Weapon attacks crit on a d20 roll of 19 or 20.",
            effects=[MechanicalEffect(effect_type="improved_critical", value=19)],
            level_requirement=3,
        )
    ],
    (CharacterClass.CLERIC, "life"): [
        Feature(
            name="Disciple of Life",
            source=_CS,
            source_name="Cleric",
            description="Healing spells restore 2 + spell level extra HP.",
            effects=[MechanicalEffect(effect_type="disciple_of_life", value=2)],
            level_requirement=3,
        )
    ],
    (CharacterClass.RANGER, "hunter"): [
        Feature(
            name="Colossus Slayer",
            source=_CS,
            source_name="Ranger",
            description="Once per turn, +1d8 damage to an already-damaged target.",
            effects=[MechanicalEffect(effect_type="colossus_slayer", value="1d8")],
            level_requirement=3,
        )
    ],
    (CharacterClass.SORCERER, "draconic"): [
        Feature(
            name="Draconic Resilience",
            source=_CS,
            source_name="Sorcerer",
            description="AC +1; hit point maximum increases by 1 per sorcerer level.",
            effects=[MechanicalEffect(effect_type="draconic_resilience", value=1)],
            level_requirement=1,
        )
    ],
    (CharacterClass.WARLOCK, "fiend"): [
        Feature(
            name="Dark One's Blessing",
            source=_CS,
            source_name="Warlock",
            description="Reducing a hostile creature to 0 HP grants temporary HP equal to Charisma modifier + warlock level.",
            effects=[MechanicalEffect(effect_type="dark_ones_blessing", value=1)],
            level_requirement=1,
        )
    ],
    (CharacterClass.BARBARIAN, "berserker"): [
        Feature(
            name="Frenzy",
            source=_CS,
            source_name="Barbarian",
            description="While raging, the Attack action includes one additional melee weapon attack.",
            effects=[MechanicalEffect(effect_type="frenzy", value=1)],
            level_requirement=3,
        ),
        Feature(
            name="Mindless Rage",
            source=_CS,
            source_name="Barbarian",
            description="While raging, immune to Charmed and Frightened.",
            effects=[MechanicalEffect(effect_type="mindless_rage", value=1)],
            level_requirement=6,
        ),
        _subclass_feature("Retaliation", "Barbarian", 10, "retaliation"),
        _subclass_feature("Intimidating Presence", "Barbarian", 14, "intimidating_presence"),
    ],
    # Bigby's Path of the Giant: registered as flavor features (no dedicated
    # mechanics yet, like the other non-PHB flavor subclasses).
    (CharacterClass.BARBARIAN, "giant"): [
        _subclass_feature("Giant's Power", "Barbarian", 3, "giant_power", ""),
        _subclass_feature("Elemental Cleaver", "Barbarian", 6, "elemental_cleaver", 1),
        _subclass_feature("Mighty Impel", "Barbarian", 10, "mighty_impel", 1),
        _subclass_feature("Giant's Stature", "Barbarian", 14, "subclass_flavor"),
    ],
    (CharacterClass.BARD, "lore"): [
        Feature(
            name="Cutting Words",
            source=_CS,
            source_name="Bard",
            description="Reaction: subtract a Bardic Inspiration die from an enemy's attack roll within 60 ft (one Bardic Inspiration use).",
            effects=[MechanicalEffect(effect_type="cutting_words", value=1)],
            level_requirement=3,
        ),
        _subclass_feature("Additional Magical Secrets", "Bard", 6, "subclass_flavor"),
        _subclass_feature("Peerless Skill", "Bard", 14, "subclass_flavor"),
    ],
    (CharacterClass.DRUID, "land"): [
        Feature(
            name="Natural Recovery",
            source=_CS,
            source_name="Druid",
            description="Short rest: regain spell slots with total levels up to half your druid level (rounded down), once per long rest.",
            effects=[MechanicalEffect(effect_type="natural_recovery", value=1)],
            level_requirement=3,
        ),
        _subclass_feature("Nature's Ward", "Druid", 10, "nature_ward"),
    ],
    (CharacterClass.MONK, "open_hand"): [
        Feature(
            name="Open Hand Technique",
            source=_CS,
            source_name="Monk",
            description="On a melee hit (once per turn) the target is knocked prone.",
            effects=[MechanicalEffect(effect_type="open_hand_technique", value=1)],
            level_requirement=3,
        ),
        _subclass_feature("Wholeness of Body", "Monk", 6, "wholeness_of_body"),
    ],
    (CharacterClass.PALADIN, "devotion"): [
        Feature(
            name="Sacred Weapon",
            source=_CS,
            source_name="Paladin",
            description="Bonus action (Channel Divinity, PB/long rest): add Charisma modifier to attack rolls for 1 minute.",
            effects=[MechanicalEffect(effect_type="sacred_weapon", value=1)],
            level_requirement=3,
        ),
        _subclass_feature("Aura of Devotion", "Paladin", 7, "aura_of_devotion"),
        _subclass_feature("Holy Nimbus", "Paladin", 20, "subclass_flavor"),
    ],
    (CharacterClass.ROGUE, "thief"): [
        Feature(
            name="Fast Hands",
            source=_CS,
            source_name="Rogue",
            description="Bonus action: make a Sleight of Hand check, use thieves' tools, or interact with one object.",
            effects=[MechanicalEffect(effect_type="fast_hands", value=1)],
            level_requirement=3,
        ),
        _subclass_feature("Second-Story Work", "Rogue", 9, "subclass_flavor"),
        _subclass_feature("Supreme Sneak", "Rogue", 13, "subclass_flavor"),
        _subclass_feature("Use Magic Device", "Rogue", 17, "subclass_flavor"),
    ],
    (CharacterClass.WIZARD, "evoker"): [
        Feature(
            name="Sculpt Spells",
            source=_CS,
            source_name="Wizard",
            description="When casting a damaging area spell, you can exclude yourself from its effect.",
            effects=[MechanicalEffect(effect_type="sculpt_spells", value=1)],
            level_requirement=2,
        ),
        Feature(
            name="Potent Cantrip",
            source=_CS,
            source_name="Wizard",
            description="Creatures that succeed on the saving throw against your evoker cantrip take no damage from it.",
            effects=[MechanicalEffect(effect_type="potent_cantrip", value=1)],
            level_requirement=6,
        ),
        Feature(
            name="Empowered Evocation",
            source=_CS,
            source_name="Wizard",
            description="Add your Intelligence modifier to the damage of your evoker spells.",
            effects=[MechanicalEffect(effect_type="empowered_evocation", value=1)],
            level_requirement=10,
        ),
        Feature(
            name="Overpowering Spells",
            source=_CS,
            source_name="Wizard",
            description="Your evoker spells ignore creatures' damage resistance.",
            effects=[MechanicalEffect(effect_type="overpowering_spells", value=1)],
            level_requirement=14,
        ),
    ],
    (CharacterClass.ARTIFICER, "alchemist"): [
        Feature(
            name="Alchemical Savant",
            source=_CS,
            source_name="Artificer",
            description="Add your Intelligence modifier to healing rolled by your spells.",
            effects=[MechanicalEffect(effect_type="alchemical_savant", value=1)],
            level_requirement=3,
        ),
        _subclass_feature("Experimental Elixir", "Artificer", 3, "experimental_elixir"),
    ],
}

_SUBCLASS_ALIASES: dict[tuple[CharacterClass, str], tuple[str, ...]] = {
    (CharacterClass.FIGHTER, "champion"): ("чемпион", "champion"),
    (CharacterClass.CLERIC, "life"): ("жизни", "life"),
    (CharacterClass.RANGER, "hunter"): ("охотник", "hunter", "следопыт"),
    (CharacterClass.SORCERER, "draconic"): ("дракон", "draconic"),
    (CharacterClass.WARLOCK, "fiend"): ("изверг", "fiend", "исчадие", "демон"),
    (CharacterClass.BARBARIAN, "berserker"): ("берсерк", "berserker"),
    (CharacterClass.BARBARIAN, "giant"): ("великан", "гигант", "giant"),
    (CharacterClass.BARD, "lore"): ("мудрость", "lore"),
    (CharacterClass.DRUID, "land"): ("земли", "land"),
    (CharacterClass.MONK, "open_hand"): ("открытой ладони", "open hand"),
    (CharacterClass.PALADIN, "devotion"): ("преданност", "devotion"),
    (CharacterClass.ROGUE, "thief"): ("вор", "thief"),
    (CharacterClass.WIZARD, "evoker"): ("разрушен", "evoker", "исступлен"),
    (CharacterClass.ARTIFICER, "alchemist"): ("алхимик", "alchemist"),
}


_GIANT_ELEMENT_ALIASES = {
    "огонь": "Fire", "fire": "Fire", "пламя": "Fire",
    "холод": "Cold", "cold": "Cold", "лёд": "Cold", "лед": "Cold",
    "кислота": "Acid", "acid": "Acid",
    "молни": "Lightning", "lightning": "Lightning", "гроза": "Lightning",
    "гром": "Thunder", "thunder": "Thunder",
}


def resolve_giant_element(text: str | None) -> str:
    """Primeval damage type chosen for Path of the Giant ("" = default Fire)."""
    normalized = str(text or "").casefold()
    for alias, damage_type in _GIANT_ELEMENT_ALIASES.items():
        if alias in normalized:
            return damage_type
    return ""


def resolve_subclass_key(char_class: CharacterClass, text: str | None) -> str | None:
    """Resolve free-form sheet subclass text to a normalized key, if known."""
    normalized = str(text or "").strip().casefold()
    if not normalized:
        return None
    for (cls, key), aliases in _SUBCLASS_ALIASES.items():
        if cls is not char_class:
            continue
        if normalized == key or any(alias in normalized for alias in aliases):
            return key
    return None


# Keep the derived hit-die lookup in sync with all catalogued classes.
for _class, _die in CLASS_HIT_DIE.items():
    _HIT_DIE_MAX.setdefault(_class, int(_die.split("d", 1)[1]))
