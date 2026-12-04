"""Enums for the character system."""

from enum import StrEnum


class Ability(StrEnum):
    """The six core ability scores."""

    STR = "STR"
    DEX = "DEX"
    CON = "CON"
    INT = "INT"
    WIS = "WIS"
    CHA = "CHA"


class Race(StrEnum):
    """Playable SRD races plus explicitly supported setting-specific races."""

    HUMAN = "Human"
    ELF = "Elf"
    DWARF = "Dwarf"
    HALFLING = "Halfling"
    HALF_ORC = "Half-Orc"
    GNOME = "Gnome"
    TIEFLING = "Tiefling"
    GIFF = "Giff"
    AARAKOCRA = "Aarakocra"
    AASIMAR = "Aasimar"
    AUTOGNOME = "Autognome"
    ASTRAL_ELF = "Astral Elf"
    BUGBEAR = "Bugbear"
    VEDALKEN = "Vedalken"
    VERDAN = "Verdan"
    SIMIC_HYBRID = "Simic Hybrid"
    GITH = "Gith"
    GITHYANKI = "Githyanki"
    GITHZERAI = "Githzerai"
    GOBLIN = "Goblin"
    GOLIATH = "Goliath"
    GRUNG = "Grung"
    GENASI = "Genasi"
    DRAGONBORN = "Dragonborn"
    HARENGON = "Harengon"
    KALASHTAR = "Kalashtar"
    KENDER = "Kender"
    KENKU = "Kenku"
    CENTAUR = "Centaur"
    KOBOLD = "Kobold"
    WARFORGED = "Warforged"
    LEONIN = "Leonin"
    LOCATHAH = "Locathah"
    LOXODON = "Loxodon"
    LIZARDFOLK = "Lizardfolk"
    MINOTAUR = "Minotaur"
    ORC = "Orc"
    PLASMOID = "Plasmoid"
    HALF_ELF = "Half-Elf"
    SATYR = "Satyr"
    OWLIN = "Owlin"
    TABAXI = "Tabaxi"
    TORTLE = "Tortle"
    THRI_KREEN = "Thri-Kreen"
    TRITON = "Triton"
    FIRBOLG = "Firbolg"
    FAIRY = "Fairy"
    HADOZEE = "Hadozee"
    HOBGOBLIN = "Hobgoblin"
    CHANGELING = "Changeling"
    SHIFTER = "Shifter"
    YUAN_TI = "Yuan-Ti Pureblood"
    SEA_ELF = "Sea Elf"
    DEEP_GNOME = "Deep Gnome"
    DUERGAR = "Duergar"
    SHADAR_KAI = "Shadar-Kai"
    ELADRIN = "Eladrin"
    HEXBLOOD = "Hexblood"
    REBORN = "Reborn"
    DHAMPIR = "Dhampir"
    CUSTOM_LINEAGE = "Custom Lineage"
    GLITCHLING = "Glitchling"
    REVENANT = "Revenant"
    FEYWILD_HOBGOBLIN = "Hobgoblin of the Feywild"
    AVEN = "Aven"
    NAGA = "Naga"
    KHENRA = "Khenra"
    PEOPLE_OF_INNISTRAD = "People of Innistrad"
    GNOLL = "Gnoll"
    WINTERFOLK_HALFLING = "Winterfolk Halfling"
    GEARFORGED = "Gearforged"
    HUMAN_OF_MIDGARD = "Human of Midgard"
    RAVENFOLK = "Ravenfolk"
    RATFOLK = "Ratfolk"
    BEARFOLK = "Bearfolk"
    SHADOW_FEY = "Shadow Fey"
    TROLLKIN = "Trollkin"
    ACCURSED_TIEFLING = "Accursed Tiefling"
    ELKIAN = "Elkian"
    VEGEPYGMY = "Vegepygmy"
    DEEP_ONE_DWARF = "Deep One Dwarf"
    GOBBOK = "Gobbok"
    GOLYNN = "Golynn"
    GRACEZA = "Graceza"
    DREVAN = "Drevan"
    ISETSU = "Isetsu"
    CADAVER = "Cadaver"
    KITSUNE = "Kitsune"
    CATFOLK = "Catfolk"
    LIPSICK = "Lipsick"
    LOTOL = "Lotol"
    LION_TURTLE = "Lion Turtle"
    MANIKIN = "Manikin"
    MYCELIAN = "Mycelian"
    MOUSEFOLK = "Mousefolk"
    HISHIKIN = "Hishikin"
    OMBRASK = "Ombrask"
    ONIBORNE = "Oniborne"
    DEMIDRITCH = "Demidritch"
    SCOURGEBORNE = "Scourgeborne"
    AWAKENED = "Awakened"
    CURSED_BLOOD = "Cursed-Blood"
    RYUJIN = "Ryujin"
    SILVA = "Silva"
    SLIMEE = "Slimee"
    OOZEKIN = "Oozekin"
    STICK_TIKAL = "Stick'Ti'Kal"
    CNIDARAN = "Cnidaran"
    TERATECT = "Teratect"
    SMOLDERING = "Smoldering"
    TENGU = "Tengu"
    FLORENE = "Florene"
    FUYOHREN = "Fuyohren"
    HANAMORI = "Hanamori"
    HANIWA = "Haniwa"
    CYCLOPIAN = "Cyclopian"
    ENKOH = "Enkoh"


class CharacterClass(StrEnum):
    """Playable classes (SRD 5e subset)."""

    FIGHTER = "Fighter"
    WIZARD = "Wizard"
    ROGUE = "Rogue"
    CLERIC = "Cleric"
    RANGER = "Ranger"
    BARBARIAN = "Barbarian"
    BARD = "Bard"
    DRUID = "Druid"
    ARTIFICER = "Artificer"
    WARLOCK = "Warlock"
    MONK = "Monk"
    PALADIN = "Paladin"
    SORCERER = "Sorcerer"
    WARRIOR_SIDEKICK = "Warrior Sidekick"
    SPELLCASTER_SIDEKICK = "Spellcaster Sidekick"
    EXPERT_SIDEKICK = "Expert Sidekick"
    ALCHEMIST = "Alchemist"
    ALTERNATE_BARBARIAN = "Alternate Barbarian"
    ALTERNATE_FIGHTER = "Alternate Fighter"
    ALTERNATE_MONK = "Alternate Monk"
    ALTERNATE_ROGUE = "Alternate Rogue"
    WARLORD = "Warlord"
    JAEGER = "Jaeger"
    STARGAZER = "Stargazer"
    BLOOD_HUNTER = "Blood Hunter"
    MAGUS = "Magus"
    MYSTIC = "Mystic"
    LINGERING_SOUL = "The Lingering Soul"
    SAVANT = "Savant"
    RUNEKEEPER = "Runekeeper"
    SHAMAN = "Shaman"


class Size(StrEnum):
    """Creature size categories."""

    SMALL = "Small"
    MEDIUM = "Medium"


class Skill(StrEnum):
    """The 18 D&D 5e skills."""

    ATHLETICS = "Athletics"
    ACROBATICS = "Acrobatics"
    SLEIGHT_OF_HAND = "Sleight of Hand"
    STEALTH = "Stealth"
    ARCANA = "Arcana"
    HISTORY = "History"
    INVESTIGATION = "Investigation"
    NATURE = "Nature"
    RELIGION = "Religion"
    ANIMAL_HANDLING = "Animal Handling"
    INSIGHT = "Insight"
    MEDICINE = "Medicine"
    PERCEPTION = "Perception"
    SURVIVAL = "Survival"
    DECEPTION = "Deception"
    INTIMIDATION = "Intimidation"
    PERFORMANCE = "Performance"
    PERSUASION = "Persuasion"


SKILL_ABILITY: dict[Skill, Ability] = {
    Skill.ATHLETICS: Ability.STR,
    Skill.ACROBATICS: Ability.DEX,
    Skill.SLEIGHT_OF_HAND: Ability.DEX,
    Skill.STEALTH: Ability.DEX,
    Skill.ARCANA: Ability.INT,
    Skill.HISTORY: Ability.INT,
    Skill.INVESTIGATION: Ability.INT,
    Skill.NATURE: Ability.INT,
    Skill.RELIGION: Ability.INT,
    Skill.ANIMAL_HANDLING: Ability.WIS,
    Skill.INSIGHT: Ability.WIS,
    Skill.MEDICINE: Ability.WIS,
    Skill.PERCEPTION: Ability.WIS,
    Skill.SURVIVAL: Ability.WIS,
    Skill.DECEPTION: Ability.CHA,
    Skill.INTIMIDATION: Ability.CHA,
    Skill.PERFORMANCE: Ability.CHA,
    Skill.PERSUASION: Ability.CHA,
}
