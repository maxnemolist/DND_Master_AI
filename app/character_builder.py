"""Guided level-1 character builder (Stage 7), Dice20-style flow.

The *flow* mirrors Dice20 character creation — race → class → background →
ability scores (point buy / standard array / rolled / manual) → skills →
equipment/spells → review — while the catalogs come from this project's
dnd.su-derived engine tables (``Race``/``CharacterClass`` enums and the
``RACIAL_*``/``CLASS_*`` reference tables, with Russian names taken from
the same alias tables the VK combat builder uses).

The output is a ``characters.data`` payload in exactly the shape a Dice20
import writes (top-level sheet fields + ``dice20_sheet`` normalized block +
``game_state``), so every existing consumer (panel sheet, state adapter,
VK combat builder, checks) works on builder-made characters unchanged.

The starting level can be chosen (1-20, default 1): proficiency bonus, hit
points, class/subclass features, resources, spell slots progression and
Ability Score Improvements (``spec["asi"]``) follow the chosen level.
Multiclassing is not supported. Backgrounds grant their two skill
proficiencies plus a named origin feat recorded as flavor text (no new
mechanics are invented beyond the engine's existing catalogs).
"""
from __future__ import annotations

import hashlib
import json
import random
from typing import Any, Callable

from app import characters
from engine.character import (
    CLASS_FEATURES,
    CLASS_HIT_DIE,
    CLASS_SAVING_THROWS,
    CLASS_SKILL_CHOICES,
    RACIAL_ABILITY_BONUSES,
    RACIAL_FEATURES,
    RACIAL_SIZE,
    RACIAL_SPEED,
    SUBCLASS_FEATURES,
    Ability,
    CharacterClass,
    Race,
    Skill,
    SKILL_ABILITY,
    STANDARD_ARRAY,
    compute_max_hp,
    compute_modifier,
    compute_proficiency_bonus,
    resolve_subclass_key,
    roll_4d6_drop_lowest,
    XP_THRESHOLDS,
)
from engine.inventory import ITEM_CATALOG, DamageType, Weapon
from engine.spells import CLASS_SPELLCASTING_ABILITY, SPELL_CATALOG, get_spell_slots

ABILITIES: tuple[str, ...] = ("STR", "DEX", "CON", "INT", "WIS", "CHA")
_ABILITY_WORD = {
    "STR": "strength", "DEX": "dexterity", "CON": "constitution",
    "INT": "intelligence", "WIS": "wisdom", "CHA": "charisma",
}
_ABILITY_LABEL_RU = {
    "STR": "СИЛ", "DEX": "ЛОВ", "CON": "ТЕЛ",
    "INT": "ИНТ", "WIS": "МДР", "CHA": "ХАР",
}
_ABILITY_NAME_RU = {
    "STR": "Сила", "DEX": "Ловкость", "CON": "Телосложение",
    "INT": "Интеллект", "WIS": "Мудрость", "CHA": "Харизма",
}

# Dice20 sheet skill names (Russian) keyed by engine Skill.
SKILL_NAME_RU: dict[Skill, str] = {
    Skill.ATHLETICS: "Атлетика",
    Skill.ACROBATICS: "Акробатика",
    Skill.SLEIGHT_OF_HAND: "Ловкость рук",
    Skill.STEALTH: "Скрытность",
    Skill.ARCANA: "Магия",
    Skill.HISTORY: "История",
    Skill.INVESTIGATION: "Расследование",
    Skill.NATURE: "Природа",
    Skill.RELIGION: "Религия",
    Skill.ANIMAL_HANDLING: "Уход за животными",
    Skill.INSIGHT: "Проницательность",
    Skill.MEDICINE: "Медицина",
    Skill.PERCEPTION: "Восприятие",
    Skill.SURVIVAL: "Выживание",
    Skill.DECEPTION: "Обман",
    Skill.INTIMIDATION: "Запугивание",
    Skill.PERFORMANCE: "Выступление",
    Skill.PERSUASION: "Убеждение",
}
SKILL_BY_RU = {v.casefold(): k for k, v in SKILL_NAME_RU.items()}

POINT_BUY_COST = {8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9}
POINT_BUY_BUDGET = 27

_DAMAGE_TYPE_RU = {
    DamageType.SLASHING: "Режущий", DamageType.PIERCING: "Колющий",
    DamageType.BLUDGEONING: "Дробящий", DamageType.FIRE: "Огонь",
    DamageType.COLD: "Холод", DamageType.LIGHTNING: "Молния",
    DamageType.THUNDER: "Гром", DamageType.POISON: "Яд",
    DamageType.ACID: "Кислота", DamageType.PSYCHIC: "Психический",
    DamageType.RADIANT: "Излучение", DamageType.NECROTIC: "Некротический",
    DamageType.FORCE: "Сила",
}
_WEAPON_NAME_RU = {
    "Greatsword": "Двуручный меч", "Longsword": "Длинный меч",
    "Shortsword": "Короткий меч", "Greataxe": "Секира",
    "Warhammer": "Боевой молот", "Shortbow": "Короткий лук",
    "Longbow": "Длинный лук", "Spear": "Копьё", "Rapier": "Рапира",
    "Dagger": "Кинжал", "Mace": "Булава", "Handaxe": "Топор",
    "Quarterstaff": "Боевой посох",
}
_PROPERTY_RU = {
    "Finesse": "Финты", "Light": "Лёгкое", "Thrown": "Метательное",
    "Versatile": "Универсальное", "Heavy": "Тяжёлое",
    "Two-Handed": "Двуручное", "Ammunition": "Боеприпасы",
    "Reach": "Досягаемость",
}

# --- Backgrounds (own brief definitions; skills are engine Skill names) ---
BACKGROUNDS: tuple[dict[str, Any], ...] = (
    {"id": "soldier", "name": "Солдат", "skills": ["Athletics", "Intimidation"],
     "feat": "Боевой опыт", "gold": 15},
    {"id": "sage", "name": "Мудрец", "skills": ["Arcana", "History"],
     "feat": "Учёный", "gold": 10},
    {"id": "criminal", "name": "Преступник", "skills": ["Deception", "Stealth"],
     "feat": "Связи в теневом мире", "gold": 15},
    {"id": "hermit", "name": "Отшельник", "skills": ["Medicine", "Religion"],
     "feat": "Открытие", "gold": 5},
    {"id": "folk_hero", "name": "Народный герой", "skills": ["Nature", "Survival"],
     "feat": "Сельский уроженец", "gold": 10},
    {"id": "merchant", "name": "Торговец", "skills": ["Insight", "Persuasion"],
     "feat": "Торговая хватка", "gold": 30},
    {"id": "acolyte", "name": "Прислужник", "skills": ["Insight", "Religion"],
     "feat": "Убежище верующих", "gold": 15},
    {"id": "entertainer", "name": "Артист", "skills": ["Acrobatics", "Performance"],
     "feat": "Звезда сцены", "gold": 15},
)
BACKGROUND_BY_ID = {b["id"]: b for b in BACKGROUNDS}

# --- 5e (PHB) strict catalogs ---
# Fixed racial bonus table for the nine PHB races. Half-Elf is "choice":
# CHA+2 plus two chosen +1s (validated in build_character_data).
PHB_RACIAL_BONUSES: dict[Race, dict[str, int]] = {
    Race.HUMAN: {c: 1 for c in ("STR", "DEX", "CON", "INT", "WIS", "CHA")},
    Race.ELF: {"DEX": 2},
    Race.DWARF: {"CON": 2},
    Race.HALFLING: {"DEX": 2},
    Race.GNOME: {"INT": 2},
    Race.HALF_ORC: {"STR": 2, "CON": 1},
    Race.TIEFLING: {"CHA": 2, "INT": 1},
    Race.DRAGONBORN: {"STR": 2, "CHA": 1},
}
PHB_HALF_ELF = Race.HALF_ELF
PHB_CLASSES: tuple[CharacterClass, ...] = (
    CharacterClass.BARBARIAN, CharacterClass.BARD, CharacterClass.CLERIC,
    CharacterClass.DRUID, CharacterClass.FIGHTER, CharacterClass.MONK,
    CharacterClass.PALADIN, CharacterClass.RANGER, CharacterClass.ROGUE,
    CharacterClass.SORCERER, CharacterClass.WARLOCK, CharacterClass.WIZARD,
)

# PHB backgrounds: skills + tool proficiency (flavor) + feature name (flavor).
PHB_BACKGROUNDS: tuple[dict[str, Any], ...] = (
    {"id": "acolyte", "name": "Прислужник", "skills": ["Insight", "Religion"], "tool": "—", "feat": "Убежище верующих", "gold": 15},
    {"id": "charlatan", "name": "Шарлатан", "skills": ["Deception", "Sleight of Hand"], "tool": "Набор для подделки", "feat": "Ловкий обманщик", "gold": 15},
    {"id": "criminal", "name": "Преступник", "skills": ["Deception", "Stealth"], "tool": "Воровские инструменты", "feat": "Связи в теневом мире", "gold": 15},
    {"id": "entertainer", "name": "Артист", "skills": ["Acrobatics", "Performance"], "tool": "Музыкальный инструмент", "feat": "Звезда сцены", "gold": 15},
    {"id": "folk_hero", "name": "Народный герой", "skills": ["Animal Handling", "Survival"], "tool": "Ремесленные инструменты", "feat": "Сельский уроженец", "gold": 10},
    {"id": "guild_artisan", "name": "Ремесленник гильдии", "skills": ["Insight", "Persuasion"], "tool": "Ремесленные инструменты", "feat": "Член гильдии", "gold": 15},
    {"id": "hermit", "name": "Отшельник", "skills": ["Medicine", "Religion"], "tool": "Набор травника", "feat": "Открытие", "gold": 5},
    {"id": "noble", "name": "Вельможа", "skills": ["History", "Persuasion"], "tool": "Игровой набор", "feat": "Привилегированное положение", "gold": 25},
    {"id": "outlander", "name": "Изгнанник", "skills": ["Athletics", "Survival"], "tool": "Музыкальный инструмент", "feat": "Уроженец дикой местности", "gold": 10},
    {"id": "sage", "name": "Мудрец", "skills": ["Arcana", "History"], "tool": "—", "feat": "Исследователь", "gold": 10},
    {"id": "sailor", "name": "Моряк", "skills": ["Athletics", "Perception"], "tool": "Навигационные инструменты", "feat": "Морские ноги", "gold": 10},
    {"id": "soldier", "name": "Солдат", "skills": ["Athletics", "Intimidation"], "tool": "Игральные кости", "feat": "Воинское звание", "gold": 10},
    {"id": "urchin", "name": "Беспризорник", "skills": ["Sleight of Hand", "Stealth"], "tool": "Воровские инструменты", "feat": "Городские связи", "gold": 10},
)
PHB_BACKGROUND_BY_ID = {b["id"]: b for b in PHB_BACKGROUNDS}

# PHB weapon table (brief standard stats): id, RU name, dice, damage type RU,
# category, property words RU.
PHB_WEAPONS: tuple[dict[str, Any], ...] = (
    {"id": "Club", "name": "Дубина", "damage": "1d4", "damage_type": "Дробящий", "category": "simple melee", "properties": []},
    {"id": "Dagger", "name": "Кинжал", "damage": "1d4", "damage_type": "Колющий", "category": "simple melee", "properties": ["Финты", "Лёгкое", "Метательное"]},
    {"id": "Greatclub", "name": "Большая дубина", "damage": "1d8", "damage_type": "Дробящий", "category": "simple melee", "properties": ["Двуручное"]},
    {"id": "Handaxe", "name": "Топор", "damage": "1d6", "damage_type": "Режущий", "category": "simple melee", "properties": ["Лёгкое", "Метательное"]},
    {"id": "Javelin", "name": "Дротик", "damage": "1d6", "damage_type": "Колющий", "category": "simple melee", "properties": ["Метательное"]},
    {"id": "Light Hammer", "name": "Лёгкий молот", "damage": "1d4", "damage_type": "Дробящий", "category": "simple melee", "properties": ["Лёгкое", "Метательное"]},
    {"id": "Mace", "name": "Булава", "damage": "1d6", "damage_type": "Дробящий", "category": "simple melee", "properties": []},
    {"id": "Quarterstaff", "name": "Боевой посох", "damage": "1d6", "damage_type": "Дробящий", "category": "simple melee", "properties": ["Универсальное"]},
    {"id": "Sickle", "name": "Серп", "damage": "1d4", "damage_type": "Режущий", "category": "simple melee", "properties": ["Лёгкое"]},
    {"id": "Spear", "name": "Копьё", "damage": "1d6", "damage_type": "Колющий", "category": "simple melee", "properties": ["Метательное", "Универсальное"]},
    {"id": "Dart", "name": "Дротик метательный", "damage": "1d4", "damage_type": "Колющий", "category": "simple ranged", "properties": ["Финты", "Метательное"]},
    {"id": "Light Crossbow", "name": "Лёгкий арбалет", "damage": "1d8", "damage_type": "Колющий", "category": "simple ranged", "properties": ["Боеприпасы", "Двуручное"]},
    {"id": "Shortbow", "name": "Короткий лук", "damage": "1d6", "damage_type": "Колющий", "category": "simple ranged", "properties": ["Боеприпасы", "Двуручное"]},
    {"id": "Sling", "name": "Праща", "damage": "1d4", "damage_type": "Дробящий", "category": "simple ranged", "properties": ["Боеприпасы"]},
    {"id": "Battleaxe", "name": "Боевой топор", "damage": "1d8", "damage_type": "Режущий", "category": "martial melee", "properties": ["Универсальное"]},
    {"id": "Flail", "name": "Кистень", "damage": "1d8", "damage_type": "Дробящий", "category": "martial melee", "properties": []},
    {"id": "Glaive", "name": "Глефа", "damage": "1d10", "damage_type": "Режущий", "category": "martial melee", "properties": ["Тяжёлое", "Досягаемость", "Двуручное"]},
    {"id": "Greataxe", "name": "Секира", "damage": "1d12", "damage_type": "Режущий", "category": "martial melee", "properties": ["Тяжёлое", "Двуручное"]},
    {"id": "Greatsword", "name": "Двуручный меч", "damage": "2d6", "damage_type": "Режущий", "category": "martial melee", "properties": ["Тяжёлое", "Двуручное"]},
    {"id": "Halberd", "name": "Алебарда", "damage": "1d10", "damage_type": "Режущий", "category": "martial melee", "properties": ["Тяжёлое", "Досягаемость", "Двуручное"]},
    {"id": "Lance", "name": "Копьё кавалерийское", "damage": "1d12", "damage_type": "Колющий", "category": "martial melee", "properties": ["Досягаемость"]},
    {"id": "Longsword", "name": "Длинный меч", "damage": "1d8", "damage_type": "Режущий", "category": "martial melee", "properties": ["Универсальное"]},
    {"id": "Maul", "name": "Кувалда", "damage": "2d6", "damage_type": "Дробящий", "category": "martial melee", "properties": ["Тяжёлое", "Двуручное"]},
    {"id": "Morningstar", "name": "Моргенштерн", "damage": "1d8", "damage_type": "Колющий", "category": "martial melee", "properties": []},
    {"id": "Pike", "name": "Пика", "damage": "1d10", "damage_type": "Колющий", "category": "martial melee", "properties": ["Тяжёлое", "Досягаемость", "Двуручное"]},
    {"id": "Rapier", "name": "Рапира", "damage": "1d8", "damage_type": "Колющий", "category": "martial melee", "properties": ["Финты"]},
    {"id": "Scimitar", "name": "Скимитар", "damage": "1d6", "damage_type": "Режущий", "category": "martial melee", "properties": ["Финты", "Лёгкое"]},
    {"id": "Shortsword", "name": "Короткий меч", "damage": "1d6", "damage_type": "Колющий", "category": "martial melee", "properties": ["Финты", "Лёгкое"]},
    {"id": "Trident", "name": "Трезубец", "damage": "1d6", "damage_type": "Колющий", "category": "martial melee", "properties": ["Метательное", "Универсальное"]},
    {"id": "War Pick", "name": "Клевей", "damage": "1d8", "damage_type": "Колющий", "category": "martial melee", "properties": []},
    {"id": "Warhammer", "name": "Боевой молот", "damage": "1d8", "damage_type": "Дробящий", "category": "martial melee", "properties": ["Универсальное"]},
    {"id": "Whip", "name": "Хлыст", "damage": "1d4", "damage_type": "Режущий", "category": "martial melee", "properties": ["Финты", "Досягаемость"]},
    {"id": "Hand Crossbow", "name": "Ручной арбалет", "damage": "1d6", "damage_type": "Колющий", "category": "martial ranged", "properties": ["Боеприпасы", "Лёгкое"]},
    {"id": "Heavy Crossbow", "name": "Тяжёлый арбалет", "damage": "1d10", "damage_type": "Колющий", "category": "martial ranged", "properties": ["Боеприпасы", "Тяжёлое", "Двуручное"]},
    {"id": "Longbow", "name": "Длинный лук", "damage": "1d8", "damage_type": "Колющий", "category": "martial ranged", "properties": ["Боеприпасы", "Тяжёлое", "Двуручное"]},
)
PHB_WEAPON_BY_ID = {w["id"]: w for w in PHB_WEAPONS}

# Source groups for the expanded 5e catalogs (which printed source a race or
# class is associated with; races may belong to several). Anything not
# listed falls back to the catch-all dnd.su group.
SOURCE_GROUPS: tuple[dict[str, Any], ...] = (
    {"id": "phb", "label": "Книга игрока (PHB)"},
    {"id": "mpmm", "label": "Mordenkainen Presents: Monsters of the Multiverse"},
    {"id": "tasha", "label": "Tasha's Cauldron of Everything"},
    {"id": "eberron", "label": "Eberron: Rising from the Last War"},
    {"id": "ravnica", "label": "Guildmasters' Guide to Ravnica"},
    {"id": "spelljammer", "label": "Spelljammer: Adventures in Space"},
    {"id": "theros", "label": "Mythic Odysseys of Theros"},
    {"id": "criticalrole", "label": "Critical Role / Wildemount"},
    {"id": "dndsu", "label": "Прочее с dnd.su (UA, Midgard, Planeshift)"},
)

_RACE_SOURCES: dict[Race, tuple[str, ...]] = {
    Race.HUMAN: ("phb",), Race.ELF: ("phb",), Race.DWARF: ("phb",),
    Race.HALFLING: ("phb",), Race.GNOME: ("phb",), Race.HALF_ORC: ("phb",),
    Race.TIEFLING: ("phb",), Race.HALF_ELF: ("phb",), Race.DRAGONBORN: ("phb",),
    Race.AARAKOCRA: ("mpmm",), Race.AASIMAR: ("mpmm", "theros"), Race.BUGBEAR: ("mpmm",),
    Race.CENTAUR: ("mpmm", "theros"), Race.FAIRY: ("mpmm",),
    Race.FIRBOLG: ("mpmm",), Race.GENASI: ("mpmm",),
    Race.GITHYANKI: ("mpmm",), Race.GITHZERAI: ("mpmm",),
    Race.GOBLIN: ("mpmm",), Race.GOLIATH: ("mpmm", "theros"),
    Race.HARENGON: ("mpmm",), Race.HOBGOBLIN: ("mpmm", "theros"),
    Race.KENKU: ("mpmm",), Race.KOBOLD: ("mpmm",),
    Race.LEONIN: ("mpmm", "theros"), Race.LIZARDFOLK: ("mpmm",),
    Race.SATYR: ("mpmm", "theros"), Race.SHIFTER: ("mpmm", "eberron"),
    Race.TABAXI: ("mpmm",), Race.TRITON: ("mpmm",),
    Race.CHANGELING: ("eberron",), Race.KALASHTAR: ("eberron",),
    Race.WARFORGED: ("eberron",),
    Race.LOXODON: ("ravnica",), Race.MINOTAUR: ("ravnica", "theros"),
    Race.SIMIC_HYBRID: ("ravnica",), Race.VEDALKEN: ("ravnica",),
    Race.ASTRAL_ELF: ("spelljammer",), Race.AUTOGNOME: ("spelljammer",),
    Race.GIFF: ("spelljammer",), Race.HADOZEE: ("spelljammer",),
    Race.PLASMOID: ("spelljammer",), Race.THRI_KREEN: ("spelljammer", "mpmm"),
    Race.VERDAN: ("criticalrole",), Race.LOCATHAH: ("criticalrole",),
}

_CLASS_SOURCES: dict[CharacterClass, tuple[str, ...]] = {
    CharacterClass.ARTIFICER: ("tasha",),
    CharacterClass.WARRIOR_SIDEKICK: ("tasha",),
    CharacterClass.SPELLCASTER_SIDEKICK: ("tasha",),
    CharacterClass.EXPERT_SIDEKICK: ("tasha",),
    CharacterClass.BLOOD_HUNTER: ("criticalrole",),
}


def race_sources(race: Race) -> list[str]:
    return list(_RACE_SOURCES.get(race, ("dndsu",)))


def class_sources(char_class: CharacterClass) -> list[str]:
    if char_class in PHB_CLASSES:
        return ["phb"]
    return list(_CLASS_SOURCES.get(char_class, ("dndsu",)))



# --- Armor catalog (own short table). kind: light/medium/heavy/none/unarmored
ARMORS: tuple[dict[str, Any], ...] = (
    {"id": "none", "name": "Без доспеха", "kind": "none", "base": 10, "dex_max": None, "groups": ("light", "medium", "heavy")},
    {"id": "padded", "name": "Стеганый доспех", "kind": "light", "base": 11, "dex_max": None, "groups": ("light",)},
    {"id": "leather", "name": "Кожаный доспех", "kind": "light", "base": 11, "dex_max": None, "groups": ("light",)},
    {"id": "studded_leather", "name": "Клёпаная кожа", "kind": "light", "base": 12, "dex_max": None, "groups": ("light",)},
    {"id": "hide", "name": "Шкуры", "kind": "medium", "base": 12, "dex_max": 2, "groups": ("medium",)},
    {"id": "chain_shirt", "name": "Кольчуга-рубаха", "kind": "medium", "base": 13, "dex_max": 2, "groups": ("medium",)},
    {"id": "ring_mail", "name": "Кольчужный доспех", "kind": "medium", "base": 14, "dex_max": 2, "groups": ("medium",)},
    {"id": "scale_mail", "name": "Чешуйчатый доспех", "kind": "medium", "base": 14, "dex_max": 2, "groups": ("medium",)},
    {"id": "breastplate", "name": "Нагрудник", "kind": "medium", "base": 14, "dex_max": 2, "groups": ("medium",)},
    {"id": "half_plate", "name": "Полулаты", "kind": "medium", "base": 15, "dex_max": 2, "groups": ("medium",)},
    {"id": "chain_mail", "name": "Кольчуга", "kind": "heavy", "base": 16, "dex_max": 0, "groups": ("heavy",)},
    {"id": "splint", "name": "Ламеллярный доспех", "kind": "heavy", "base": 17, "dex_max": 0, "groups": ("heavy",)},
    {"id": "plate", "name": "Латы", "kind": "heavy", "base": 18, "dex_max": 0, "groups": ("heavy",)},
    {"id": "unarmored_barbarian", "name": "Без доспеха (варвар)", "kind": "unarmored_barbarian", "base": 10, "dex_max": None, "groups": ("barbarian",)},
    {"id": "unarmored_monk", "name": "Без доспеха (монах)", "kind": "unarmored_monk", "base": 10, "dex_max": None, "groups": ("monk",)},
)
ARMOR_BY_ID = {a["id"]: a for a in ARMORS}

_HEAVY_CLASSES = {CharacterClass.FIGHTER, CharacterClass.PALADIN}
_MEDIUM_CLASSES = {
    CharacterClass.FIGHTER, CharacterClass.PALADIN, CharacterClass.RANGER,
    CharacterClass.BARBARIAN, CharacterClass.CLERIC, CharacterClass.DRUID,
    CharacterClass.JAEGER, CharacterClass.WARLORD, CharacterClass.BLOOD_HUNTER,
    CharacterClass.ALTERNATE_FIGHTER, CharacterClass.ALTERNATE_BARBARIAN,
    CharacterClass.WARRIOR_SIDEKICK, CharacterClass.SHAMAN,
}
_MARTIAL_CLASSES = {
    CharacterClass.FIGHTER, CharacterClass.PALADIN, CharacterClass.RANGER,
    CharacterClass.BARBARIAN, CharacterClass.WARLORD, CharacterClass.JAEGER,
    CharacterClass.BLOOD_HUNTER, CharacterClass.ALTERNATE_FIGHTER,
    CharacterClass.ALTERNATE_BARBARIAN, CharacterClass.MAGUS,
    CharacterClass.WARRIOR_SIDEKICK,
}
_SHIELD_CLASSES = {
    CharacterClass.FIGHTER, CharacterClass.PALADIN, CharacterClass.RANGER,
    CharacterClass.CLERIC, CharacterClass.DRUID, CharacterClass.BARBARIAN,
    CharacterClass.JAEGER, CharacterClass.WARLORD, CharacterClass.ALTERNATE_FIGHTER,
    CharacterClass.ALTERNATE_BARBARIAN, CharacterClass.WARRIOR_SIDEKICK, CharacterClass.SHAMAN,
}

_RACE_LANGUAGES = {
    Race.DWARF: "Дварфов", Race.ELF: "Эльфийский", Race.HALFLING: "Полуросличий",
    Race.GNOME: "Гномий", Race.TIEFLING: "Инфернальный",
    Race.DRAGONBORN: "Драконий", Race.GOLIATH: "Гигантский",
    Race.HALF_ELF: "Эльфийский", Race.HALF_ORC: "Орочий", Race.ORC: "Орочий",
    Race.DEEP_GNOME: "Подземный общий", Race.DUERGAR: "Подземный общий",
    Race.GITHYANKI: "Гить.", Race.GITHZERAI: "Гить.",
}


def _aliases_ru_name(aliases: dict[str, Any], enum_value: Any) -> str:
    """First Cyrillic alias for an enum member (dnd.su RU catalog names)."""
    for alias, member in aliases.items():
        if member is enum_value and any("а" <= ch <= "я" or "А" <= ch <= "Я" for ch in alias):
            return alias.capitalize() if alias.islower() else alias
    return str(enum_value.value)


def race_display_name(race: Race) -> str:
    from app.vk_combat import _RACE_ALIASES

    return _aliases_ru_name(_RACE_ALIASES, race)


def class_display_name(char_class: CharacterClass) -> str:
    from app.vk_combat import _CLASS_ALIASES

    return _aliases_ru_name(_CLASS_ALIASES, char_class)


def _enum_by_value(enum_cls: Any, value: Any, label: str) -> Any:
    """Resolve an enum member by value, member name, or RU display name."""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"Не указано: {label}.")
    for member in enum_cls:
        if text == member.value or text.casefold() == member.name.casefold():
            return member
    lowered = text.casefold()
    display = race_display_name if enum_cls is Race else class_display_name
    for member in enum_cls:
        if display(member).casefold() == lowered:
            return member
    raise ValueError(f"{label} «{text}» не найден в каталоге dnd.su.")


def list_races() -> list[dict[str, Any]]:
    """Full dnd.su race catalog as the engine knows it."""
    result = []
    for race in Race:
        bonuses = RACIAL_ABILITY_BONUSES.get(race, {})
        features = RACIAL_FEATURES.get(race, [])
        result.append({
            "id": race.name,
            "value": race.value,
            "name": race_display_name(race),
            "name_en": race.value,
            "size": RACIAL_SIZE[race].value,
            "speed": RACIAL_SPEED[race],
            "ability_bonuses_table": {
                ability.name: bonus for ability, bonus in bonuses.items()
            },
            "features": [f.name for f in features],
            "languages": ["Общий", _RACE_LANGUAGES[race]] if race in _RACE_LANGUAGES else ["Общий"],
        })
    return result


def list_classes() -> list[dict[str, Any]]:
    """Full dnd.su class catalog with hit dice, saves and skill choices."""
    result = []
    for char_class in CharacterClass:
        config = CLASS_SKILL_CHOICES.get(char_class)
        subclasses = sorted(
            {key for (cls, key) in SUBCLASS_FEATURES if cls is char_class}
        )
        caster_ability = CLASS_SPELLCASTING_ABILITY.get(char_class)
        result.append({
            "id": char_class.name,
            "value": char_class.value,
            "name": class_display_name(char_class),
            "name_en": char_class.value,
            "hit_die": CLASS_HIT_DIE[char_class],
            "saving_throws": [a.name for a in CLASS_SAVING_THROWS[char_class]],
            "skill_choice": {
                "choose": config.choose if config else 0,
                "options": [SKILL_NAME_RU[s] for s in config.options] if config else [],
            },
            "spellcasting_ability": caster_ability.name if caster_ability else None,
            "subclasses": subclasses,
            "features": [
                f.name for f in CLASS_FEATURES.get(char_class, [])
                if f.level_requirement <= 1
            ],
            "armor": {
                "light": True,
                "medium": char_class in _MEDIUM_CLASSES,
                "heavy": char_class in _HEAVY_CLASSES,
                "shield": char_class in _SHIELD_CLASSES,
            },
            "martial_weapons": char_class in _MARTIAL_CLASSES,
        })
    return result


def list_weapons() -> list[dict[str, Any]]:
    """Engine weapon catalog with Russian display names."""
    weapons = []
    for item in ITEM_CATALOG.values():
        if not isinstance(item, Weapon):
            continue
        weapons.append({
            "id": item.name,
            "name": _WEAPON_NAME_RU.get(item.name, item.name),
            "name_en": item.name,
            "damage": item.damage_dice,
            "damage_type": _DAMAGE_TYPE_RU.get(item.damage_type, item.damage_type.value),
            "category": item.weapon_category.value,
            "properties": [_PROPERTY_RU.get(p.value, p.value) for p in item.properties],
        })
    return weapons


def builder_catalog() -> dict[str, Any]:
    """Everything the panel wizard needs in one payload (Dice20-style)."""
    return {
        "races": list_races(),
        "classes": list_classes(),
        "backgrounds": [
            {**b, "skills_ru": [
                SKILL_NAME_RU[Skill(s)] for s in b["skills"]
            ]}
            for b in BACKGROUNDS
        ],
        "skills": [SKILL_NAME_RU[s] for s in Skill],
        "abilities": [
            {"code": code, "name": _ABILITY_NAME_RU[code], "label": _ABILITY_LABEL_RU[code]}
            for code in ABILITIES
        ],
        "ability_methods": ["point_buy", "standard", "rolled", "manual"],
        "point_buy_budget": POINT_BUY_BUDGET,
        "point_buy_cost": {str(k): v for k, v in POINT_BUY_COST.items()},
        "standard_array": list(STANDARD_ARRAY),
        "armors": [
            {"id": a["id"], "name": a["name"], "kind": a["kind"],
             "base": a["base"], "dex_max": a["dex_max"], "groups": list(a["groups"])}
            for a in ARMORS
        ],
        "weapons": list_weapons(),
        "spells": [
            {"name": s.name, "level": s.level}
            for s in SPELL_CATALOG.values()
        ],
        "alignments": [
            "Законопослушно-добрый", "Нейтрально-добрый", "Хаотично-добрый",
            "Законопослушно-нейтральный", "Истинно нейтральный",
            "Хаотично-нейтральный", "Законопослушно-злой",
            "Нейтрально-злой", "Хаотично-злой",
        ],
    }


def roll_scores(rng: random.Random | None = None) -> list[int]:
    """Dice20-style rolled scores: 4d6 drop lowest, six times."""
    roller = rng or random.Random()
    return [roll_4d6_drop_lowest(roller) for _ in range(6)]


def _coerce_scores(raw: Any, label: str) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise ValueError(f"{label}: нужны шесть характеристик.")
    scores: dict[str, int] = {}
    for code in ABILITIES:
        value = raw.get(code, raw.get(code.lower()))
        try:
            scores[code] = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}: характеристика {code} должна быть числом.") from exc
    return scores


def _validate_base_scores(spec: dict[str, Any]) -> dict[str, int]:
    method = str(spec.get("ability_method") or "point_buy").strip()
    scores = _coerce_scores(spec.get("ability_scores"), "Характеристики")
    if method == "point_buy":
        for code, value in scores.items():
            if value not in POINT_BUY_COST:
                raise ValueError(
                    f"Покупка очков: {code}={value} недопустимо (доступно 8–15)."
                )
        cost = sum(POINT_BUY_COST[v] for v in scores.values())
        if cost > POINT_BUY_BUDGET:
            raise ValueError(
                f"Покупка очков: потрачено {cost}, бюджет {POINT_BUY_BUDGET}."
            )
    elif method == "standard":
        if sorted(scores.values()) != sorted(STANDARD_ARRAY):
            raise ValueError(
                "Стандартный массив: значения должны быть перестановкой "
                f"{sorted(STANDARD_ARRAY, reverse=True)}."
            )
    elif method == "rolled":
        for code, value in scores.items():
            if not 3 <= value <= 18:
                raise ValueError(f"Бросок 4к6: {code}={value} вне диапазона 3–18.")
    elif method == "manual":
        if str(spec.get("ruleset") or "") == "5e":
            raise ValueError("Режим 5e: характеристики — покупка очков, стандартный массив или броски.")
        for code, value in scores.items():
            if not 3 <= value <= 20:
                raise ValueError(f"Ручной ввод: {code}={value} вне диапазона 3–20.")
    else:
        raise ValueError(f"Неизвестный способ характеристик: {method}.")
    return scores


def _racial_bonuses(spec: dict[str, Any], race: Race) -> dict[str, int]:
    mode = str(spec.get("racial_bonus_mode") or "flexible").strip()
    if mode == "table":
        table = RACIAL_ABILITY_BONUSES.get(race, {})
        if not table:
            raise ValueError(
                "Для этой расы табличных бонусов в движке нет — "
                "выбери гибкие бонусы (+2/+1)."
            )
        return {ability.name: bonus for ability, bonus in table.items()}
    if mode != "flexible":
        raise ValueError(f"Неизвестный режим расовых бонусов: {mode}.")
    raw = spec.get("racial_bonuses")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Гибкие бонусы: укажи +2 одной характеристике и +1 другой (или +1 трём).")
    bonuses: dict[str, int] = {}
    for code, value in raw.items():
        key = str(code).strip().upper()
        if key not in ABILITIES:
            raise ValueError(f"Гибкие бонусы: неизвестная характеристика «{code}».")
        try:
            bonuses[key] = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError("Гибкие бонусы должны быть целыми числами.") from exc
    values = sorted(bonuses.values(), reverse=True)
    if values not in ([2, 1], [1, 1, 1]):
        raise ValueError(
            "Гибкие бонусы в стиле Dice20/2024: +2 и +1 двум разным "
            "характеристикам или +1 трём разным."
        )
    return bonuses


def _resolve_skill(name: Any, label: str) -> Skill:
    text = str(name or "").strip()
    skill = SKILL_BY_RU.get(text.casefold())
    if skill is not None:
        return skill
    try:
        return Skill(text)
    except ValueError as exc:
        raise ValueError(f"{label}: навык «{text}» не найден.") from exc


def _armor_allowed(armor: dict[str, Any], char_class: CharacterClass) -> bool:
    if armor["kind"] == "none":
        return True
    groups = set(armor["groups"])
    if armor["kind"] == "unarmored_barbarian":
        return char_class is CharacterClass.BARBARIAN
    if armor["kind"] == "unarmored_monk":
        return char_class is CharacterClass.MONK
    if "heavy" in groups:
        return char_class in _HEAVY_CLASSES
    if "medium" in groups:
        return char_class in _MEDIUM_CLASSES
    return "light" in groups or armor["kind"] == "none"


def _compute_ac(
    armor: dict[str, Any], scores: dict[str, int], char_class: CharacterClass,
    *, shield: bool, subclass_key: str | None,
) -> int:
    dex_mod = compute_modifier(scores["DEX"])
    if armor["kind"] == "unarmored_barbarian":
        ac = 10 + dex_mod + compute_modifier(scores["CON"])
    elif armor["kind"] == "unarmored_monk":
        ac = 10 + dex_mod + compute_modifier(scores["WIS"])
    elif armor["kind"] == "none":
        ac = 10 + dex_mod
    elif armor["kind"] == "heavy":
        ac = int(armor["base"])
    else:
        dex_max = armor["dex_max"]
        dex_used = dex_mod if dex_max is None else max(0, min(dex_mod, int(dex_max)))
        ac = int(armor["base"]) + dex_used
    if shield:
        ac += 2
    if subclass_key == "draconic":
        ac += 1
    return ac


def _phb_bonuses(spec: dict[str, Any], race: Race) -> dict[str, int]:
    """Fixed PHB racial bonuses; Half-Elf adds two chosen +1s to CHA+2."""
    if race is PHB_HALF_ELF:
        raw = spec.get("racial_bonuses")
        if not isinstance(raw, dict):
            raise ValueError("Полуэльф (5e): укажи две характеристики для +1.")
        chosen: list[str] = []
        for code, value in raw.items():
            key = str(code).strip().upper()
            if key not in ABILITIES or key == "CHA":
                raise ValueError("Полуэльф (5e): бонусы +1 не могут быть ХАРИЗМОЙ или неизвестной характеристикой.")
            try:
                ivalue = int(value)  # type: ignore[arg-type]
            except (TypeError, ValueError) as exc:
                raise ValueError("Полуэльф (5e): бонусы должны быть числами.") from exc
            if ivalue != 1:
                raise ValueError("Полуэльф (5e): выбираемые бонусы — по +1.")
            chosen.append(key)
        if len(chosen) != 2 or len(set(chosen)) != 2:
            raise ValueError("Полуэльф (5e): нужно ровно две разные характеристики для +1.")
        return {"CHA": 2, **{code: 1 for code in chosen}}
    table = PHB_RACIAL_BONUSES.get(race)
    if table is not None:
        return dict(table)
    # Extended 5e sources (MPMM/Tasha and later) use flexible bonuses:
    # +2/+1 to two different abilities, or +1 to three.
    raw = spec.get("racial_bonuses")
    if not isinstance(raw, dict) or not raw:
        raise ValueError(
            "Для этой расы фиксированных бонусов 5e нет — укажи гибкие +2/+1 "
            "(или +1 трём характеристикам)."
        )
    bonuses: dict[str, int] = {}
    for code, value in raw.items():
        key = str(code).strip().upper()
        if key not in ABILITIES:
            raise ValueError(f"Гибкие бонусы (5e): неизвестная характеристика «{code}».")
        try:
            bonuses[key] = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError("Гибкие бонусы (5e) должны быть целыми числами.") from exc
    if sorted(bonuses.values(), reverse=True) not in ([2, 1], [1, 1, 1]):
        raise ValueError("Гибкие бонусы (5e): +2/+1 двум разным характеристикам или +1 трём разным.")
    return bonuses


def builder_resources(char_class: CharacterClass, scores: dict[str, int], level: int = 1) -> list[dict[str, Any]]:
    """Limited-use class resources shown on the sheet (panel + VK status)."""
    proficiency = compute_proficiency_bonus(level)

    def entry(name: str, maximum: int) -> dict[str, Any]:
        return {
            "name": name, "current": int(maximum), "max": int(maximum),
            "used": 0, "restore_on": "long", "display_as": "pips",
        }

    if char_class is CharacterClass.BARBARIAN:
        return [entry("Ярость", proficiency)]
    if char_class is CharacterClass.FIGHTER:
        resources = [entry("Второе дыхание", proficiency)]
        if level >= 2:
            resources.append(entry("Всплеск действий", 2 if level >= 17 else 1))
        return resources
    if char_class is CharacterClass.BARD:
        return [entry("Вдохновение барда", max(1, compute_modifier(scores.get("CHA", 10))))]
    if char_class is CharacterClass.PALADIN:
        return [entry("Возложение рук (очки)", 5 * int(level))]
    return []


# Levels at which Ability Score Improvement (or a feat) is granted.
_ASI_LEVELS: frozenset[int] = frozenset({4, 8, 12, 16, 19})
_ASI_LEVELS_BY_CLASS: dict[CharacterClass, frozenset[int]] = {
    CharacterClass.FIGHTER: frozenset({4, 6, 8, 12, 14, 16, 19}),
    CharacterClass.ROGUE: frozenset({4, 8, 10, 12, 16, 19}),
}


def _validate_level(spec: dict[str, Any]) -> int:
    """Starting level chosen in the wizard (1-20, default 1)."""
    raw = spec.get("level", 1)
    if isinstance(raw, bool):
        raise ValueError("Уровень должен быть целым числом от 1 до 20.")
    try:
        level = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("Уровень должен быть целым числом от 1 до 20.") from exc
    if str(raw).strip() not in (str(level), f"+{level}") and not isinstance(raw, int):
        raise ValueError("Уровень должен быть целым числом от 1 до 20.")
    if not 1 <= level <= 20:
        raise ValueError("Уровень должен быть от 1 до 20.")
    return level


def _asi_bonuses(spec: dict[str, Any], char_class: CharacterClass, level: int) -> dict[str, int]:
    """Validate ``spec["asi"]`` against the ASI levels reached by ``level``.

    Each ASI level grants +2 total (either +2 to one ability or +1 to two).
    Absent ``asi`` means no improvements spent; a provided mapping must
    account for every ASI level the character has reached.
    """
    if "asi" not in spec or spec.get("asi") is None:
        return {}
    raw = spec.get("asi")
    if not isinstance(raw, dict):
        raise ValueError("Повышения характеристик (ASI) должны быть объектом вида {СИЛ: 2}.")
    asi_levels = _ASI_LEVELS_BY_CLASS.get(char_class, _ASI_LEVELS)
    count = sum(1 for asi_level in asi_levels if asi_level <= level)
    bonuses: dict[str, int] = {}
    for code, value in raw.items():
        key = str(code).strip().upper()
        if key not in ABILITIES:
            raise ValueError(f"ASI: неизвестная характеристика «{code}».")
        if isinstance(value, bool):
            raise ValueError("ASI: значения должны быть целыми числами.")
        try:
            points = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError("ASI: значения должны быть целыми числами.") from exc
        if points < 0 or points > 2 * count:
            raise ValueError("ASI: очки одной характеристики не могут превышать вложенное.")
        if points:
            bonuses[key] = bonuses.get(key, 0) + points
    if sum(bonuses.values()) != 2 * count:
        raise ValueError(
            f"ASI: на уровне {level} доступно {count} повышений по +2 "
            f"(всего {2 * count} очков), распределено {sum(bonuses.values())}."
        )
    return bonuses


def build_character_data(spec: dict[str, Any], ruleset: str = "builder") -> dict[str, Any]:
    """Validate a wizard spec and build the Dice20-import-shaped data dict.

    ``ruleset="5e"`` enforces the strict PHB variant: nine races with
    fixed bonuses, twelve PHB classes, PHB backgrounds and weapon table.
    """
    is_5e = ruleset == "5e" or str(spec.get("ruleset") or "") == "5e"
    if not isinstance(spec, dict):
        raise ValueError("Данные конструктора должны быть объектом.")
    name = str(spec.get("name") or "").strip()[:100]
    if not name:
        raise ValueError("Укажи имя персонажа.")
    race = _enum_by_value(Race, spec.get("race"), "Раса")
    char_class = _enum_by_value(CharacterClass, spec.get("class"), "Класс")
    background_id = str(spec.get("background") or "").strip()
    if is_5e:
        # Expanded 5e: PHB races keep fixed bonuses; other catalog races use
        # flexible MPMM/Tasha-style bonuses (see _phb_bonuses). Classes come
        # from the full engine catalog (PHB + later 5e sources + dnd.su).
        background = PHB_BACKGROUND_BY_ID.get(background_id) or BACKGROUND_BY_ID.get(background_id)
    else:
        background = BACKGROUND_BY_ID.get(background_id)
    if background is None:
        raise ValueError(f"Предыстория «{background_id}» не найдена в каталоге конструктора.")

    level = _validate_level(spec)

    base_scores = _validate_base_scores(spec)
    bonuses = _phb_bonuses(spec, race) if is_5e else _racial_bonuses(spec, race)
    asi = _asi_bonuses(spec, char_class, level)
    final_scores = {
        code: base_scores[code] + bonuses.get(code, 0) + asi.get(code, 0)
        for code in ABILITIES
    }
    for code, value in final_scores.items():
        if value > 20:
            raise ValueError(f"Итоговая характеристика {code}={value} превышает 20.")
    modifiers = {code: compute_modifier(final_scores[code]) for code in ABILITIES}
    proficiency = compute_proficiency_bonus(level)

    # --- subclass (required from level 3 for classes with a registry) ---
    subclass_raw = str(spec.get("subclass") or "").strip()
    subclass_key = resolve_subclass_key(char_class, subclass_raw) if subclass_raw else None
    subclass_name = subclass_raw[:100]
    if level >= 3 and subclass_key is None and any(
        key_class is char_class for key_class, _ in SUBCLASS_FEATURES
    ):
        raise ValueError(
            "На уровне 3 и выше укажи подкласс своего класса "
            "(например, Чемпион, Жизни, Вор)."
        )

    # --- skills: class choice + background + racial grants ---
    config = CLASS_SKILL_CHOICES.get(char_class)
    chosen_raw = spec.get("skills") or []
    if not isinstance(chosen_raw, list):
        raise ValueError("Навыки класса должны быть списком.")
    chosen = [_resolve_skill(s, "Навыки класса") for s in chosen_raw]
    if len(set(chosen)) != len(chosen):
        raise ValueError("Навыки класса повторяются.")
    if config is not None:
        if len(chosen) != config.choose:
            raise ValueError(
                f"Класс требует выбрать ровно {config.choose} навыка(ов), "
                f"выбрано {len(chosen)}."
            )
        outside = [s for s in chosen if s not in config.options]
        if outside:
            raise ValueError(
                "Навыки вне списка класса: "
                + ", ".join(SKILL_NAME_RU[s] for s in outside) + "."
            )
    background_skills = [Skill(s) for s in background["skills"]]
    racial_skills: list[Skill] = []
    for feature in RACIAL_FEATURES.get(race, []):
        for effect in feature.effects:
            if effect.effect_type == "skill_proficiency":
                try:
                    racial_skills.append(Skill(str(effect.value)))
                except ValueError:
                    pass
    proficient = list(dict.fromkeys([*chosen, *background_skills, *racial_skills]))

    expertise: list[Skill] = []
    expertise_raw = spec.get("expertise") or []
    if expertise_raw:
        expertise_allowed = char_class is CharacterClass.ROGUE or (
            char_class is CharacterClass.BARD and level >= 3
        )
        if not expertise_allowed:
            raise ValueError(
                "Мастерство (expertise) доступно плуту с 1 уровня "
                "и барду Коллегии мудрости с 3 уровня."
            )
        expertise = [_resolve_skill(s, "Мастерство") for s in expertise_raw]
        expertise_cap = 4 if level >= 10 else 2
        if len(expertise) > expertise_cap or any(s not in proficient for s in expertise):
            raise ValueError(
                f"Мастерство: до {expertise_cap} навыков из выбранных владений "
                "на этом уровне."
            )

    # --- equipment: armor, shield, weapon, gold-or-pack ---
    armor_id = str(spec.get("armor") or "none").strip()
    armor = ARMOR_BY_ID.get(armor_id)
    if armor is None:
        raise ValueError(f"Доспех «{armor_id}» не найден.")
    if not _armor_allowed(armor, char_class):
        raise ValueError(
            f"Класс «{class_display_name(char_class)}» не может носить «{armor['name']}»."
        )
    shield = bool(spec.get("shield"))
    if shield and char_class not in _SHIELD_CLASSES:
        raise ValueError(f"Класс «{class_display_name(char_class)}» не может носить щит.")
    if shield and armor["kind"] == "heavy" and char_class not in _SHIELD_CLASSES:
        raise ValueError("Щит недоступен с этим доспехом для данного класса.")

    weapon_name_en = str(spec.get("weapon") or "").strip()
    weapon_stats: dict[str, Any]
    if is_5e:
        phb_weapon = PHB_WEAPON_BY_ID.get(weapon_name_en)
        if phb_weapon is None:
            phb_weapon = next(
                (w for w in PHB_WEAPONS if w["name"].casefold() == weapon_name_en.casefold()),
                None,
            )
        if phb_weapon is None:
            raise ValueError(f"Оружие «{spec.get('weapon')}» не найдено в таблице оружия PHB.")
        weapon_stats = {
            "name_en": phb_weapon["id"],
            "name_ru": phb_weapon["name"],
            "damage": phb_weapon["damage"],
            "damage_type_ru": phb_weapon["damage_type"],
            "properties_ru": list(phb_weapon["properties"]),
            "category": phb_weapon["category"],
        }
        weapon_is_martial = "martial" in weapon_stats["category"]
    else:
        weapon_item = ITEM_CATALOG.get(weapon_name_en)
        if weapon_item is None:
            for catalog_name, item in ITEM_CATALOG.items():
                if _WEAPON_NAME_RU.get(catalog_name, "").casefold() == weapon_name_en.casefold():
                    weapon_item, weapon_name_en = item, catalog_name
                    break
        if not isinstance(weapon_item, Weapon):
            raise ValueError(f"Оружие «{spec.get('weapon')}» не найдено в каталоге.")
        weapon_is_martial = "martial" in str(weapon_item.weapon_category.value).casefold()
        weapon_stats = {
            "name_en": weapon_item.name,
            "name_ru": _WEAPON_NAME_RU.get(weapon_item.name, weapon_item.name),
            "damage": weapon_item.damage_dice,
            "damage_type_ru": _DAMAGE_TYPE_RU.get(weapon_item.damage_type, weapon_item.damage_type.value),
            "properties_ru": [_PROPERTY_RU.get(prop.value, prop.value) for prop in weapon_item.properties],
            "category": weapon_item.weapon_category.value,
            "_finesse": any(prop.value == "Finesse" for prop in weapon_item.properties),
        }
    if weapon_is_martial and char_class not in _MARTIAL_CLASSES and \
            char_class not in (CharacterClass.ROGUE, CharacterClass.BARD):
        raise ValueError(
            f"Класс «{class_display_name(char_class)}» не владеет воинским оружием «{weapon_stats['name_ru']}»."
        )

    take_gold = bool(spec.get("take_gold"))
    gold = int(background["gold"]) if take_gold else 0
    if take_gold:
        # Dice20 alternative: 5d4×10 starting gold instead of the pack.
        gold = int(spec.get("gold_roll") or 0) or gold
        gold = max(50, min(200, gold))

    # --- spells (casters only; validated against the engine catalog) ---
    cantrips_raw = spec.get("cantrips") or []
    spells_raw = spec.get("spells") or []
    if not isinstance(cantrips_raw, list) or not isinstance(spells_raw, list):
        raise ValueError("Заклинания должны быть списками.")
    caster_ability = CLASS_SPELLCASTING_ABILITY.get(char_class)
    if (cantrips_raw or spells_raw) and caster_ability is None:
        raise ValueError(f"Класс «{class_display_name(char_class)}» не заклинатель.")
    slot_table = get_spell_slots(char_class, level) if caster_ability is not None else {}
    max_spell_level = max(slot_table) if slot_table else 0
    if len(cantrips_raw) > 4:
        raise ValueError("Доступно не более 4 заговоров.")
    spells_cap = 6 if level == 1 else min(24, 6 + 2 * (level - 1))
    if len(spells_raw) > spells_cap:
        raise ValueError(
            f"На уровне {level} доступно не более {spells_cap} заклинаний "
            "(не считая заговоров)."
        )
    for spell_name in [*cantrips_raw, *spells_raw]:
        if str(spell_name) not in SPELL_CATALOG:
            raise ValueError(f"Заклинание «{spell_name}» не найдено в каталоге движка.")
    for spell_name in cantrips_raw:
        if SPELL_CATALOG[str(spell_name)].level != 0:
            raise ValueError(f"«{spell_name}» — не заговор.")
    for spell_name in spells_raw:
        spell_level = SPELL_CATALOG[str(spell_name)].level
        if spell_level == 0:
            raise ValueError(f"«{spell_name}» — заговор; укажи его отдельно среди заговоров.")
        if spell_level > max_spell_level:
            raise ValueError(
                f"«{spell_name}» ({spell_level} уровня) недоступно персонажу "
                f"уровня {level} этого класса."
            )

    # --- derived sheet values ---
    con_mod = modifiers["CON"]
    max_hp = compute_max_hp(char_class, level, con_mod)
    if subclass_key == "draconic":
        max_hp += level
    ac = _compute_ac(armor, final_scores, char_class, shield=shield, subclass_key=subclass_key)
    speed = RACIAL_SPEED[race]
    save_prof_codes = {a.name for a in CLASS_SAVING_THROWS[char_class]}
    save_labels = {"STR": "СИЛ", "DEX": "ЛОВ", "CON": "ТЕЛ",
                   "INT": "ИНТ", "WIS": "МДР", "CHA": "ХАР"}
    saving_throws = {
        save_labels[code]: f"{modifiers[code] + (proficiency if code in save_prof_codes else 0):+d}"
        for code in ABILITIES
    }

    skill_rows = []
    for skill in Skill:
        ability_code = SKILL_ABILITY[skill].name
        is_prof = skill in proficient
        is_expert = skill in expertise
        bonus = modifiers[ability_code] + (
            proficiency * (2 if is_expert else 1) if is_prof else 0
        )
        skill_rows.append({
            "name": SKILL_NAME_RU[skill],
            "ability": _ABILITY_WORD[ability_code],
            "bonus": bonus,
            "proficient": is_prof,
            "expertise": is_expert,
        })
    passive_perception = 10 + next(
        row["bonus"] for row in skill_rows if row["name"] == "Восприятие"
    )

    # Weapon attack row (sheet shape used by vk_combat._weapon_from_sheet_attacks).
    property_words = list(weapon_stats["properties_ru"])
    ability_word = "dexterity" if (
        bool(weapon_stats.get("_finesse"))
        or "Финты" in property_words
        or "ranged" in str(weapon_stats["category"]).casefold()
    ) else "strength"
    ability_code_for_weapon = {"strength": "STR", "dexterity": "DEX"}[ability_word]
    attack_bonus = modifiers[ability_code_for_weapon] + proficiency
    weapon_ru = str(weapon_stats["name_ru"])
    attacks = [{
        "name": weapon_ru,
        "attack_bonus": attack_bonus,
        "damage": str(weapon_stats["damage"]),
        "damage_type": str(weapon_stats["damage_type_ru"]),
        "notes": ", ".join(property_words),
        "ability": ability_word,
        "proficient": True,
    }]

    inventory_items = []
    if armor["kind"] not in ("none", "unarmored_barbarian", "unarmored_monk"):
        inventory_items.append({
            "id": "armor-1", "name": armor["name"], "category": "armor",
            "quantity": 1, "equipped": True, "weight": None, "cost": "",
            "damage": "", "damage_type": "", "ac_value": armor["base"],
            "properties": [],
        })
    if shield:
        inventory_items.append({
            "id": "shield-1", "name": "Щит", "category": "armor",
            "quantity": 1, "equipped": True, "weight": None, "cost": "",
            "damage": "", "damage_type": "", "ac_value": 2, "properties": [],
        })
    inventory_items.append({
        "id": "weapon-1", "name": weapon_ru, "category": "weapon",
        "quantity": 1, "equipped": True, "weight": None, "cost": "",
        "damage": str(weapon_stats["damage"]),
        "damage_type": str(weapon_stats["damage_type_ru"]),
        "ac_value": None, "properties": property_words,
    })
    if not take_gold:
        inventory_items.append({
            "id": "pack-1", "name": "Набор искателя приключений", "category": "other",
            "quantity": 1, "equipped": False, "weight": None, "cost": "",
            "damage": "", "damage_type": "", "ac_value": None, "properties": [],
        })

    racial_feature_lines = [
        f"{f.name} — {f.description}".strip(" —")
        for f in RACIAL_FEATURES.get(race, [])
    ]
    class_feature_lines = [
        f"{f.name} — {f.description}".strip(" —")
        for f in CLASS_FEATURES.get(char_class, [])
        if f.level_requirement <= level
    ]
    if subclass_key:
        class_feature_lines.extend(
            f"{f.name} — {f.description}".strip(" —")
            for f in SUBCLASS_FEATURES.get((char_class, subclass_key), [])
            if f.level_requirement <= level
        )

    languages = ["Общий"]
    if race in _RACE_LANGUAGES:
        languages.append(_RACE_LANGUAGES[race])
    for extra in spec.get("extra_languages") or []:
        cleaned = str(extra).strip()[:40]
        if cleaned and cleaned not in languages:
            languages.append(cleaned)
    languages = languages[:4]

    alignment = str(spec.get("alignment") or "").strip()[:60]
    currency = {"gold": gold, "silver": 0, "copper": 0, "platinum": 0}
    hit_die = CLASS_HIT_DIE[char_class]

    sheet_skills_values = {
        row["name"]: f"{row['bonus']:+d}" for row in skill_rows
    }
    dice20_sheet = {
        "name": name,
        "race": race_display_name(race),
        "class": class_display_name(char_class),
        "class_id": char_class.name.casefold(),
        "subclass": subclass_name,
        "background": background["name"],
        "level": level,
        "ruleset": "5e" if is_5e else "2024",
        "experience": XP_THRESHOLDS[level],
        "ability_scores": {_ABILITY_WORD[c]: final_scores[c] for c in ABILITIES},
        "ability_modifiers": {_ABILITY_WORD[c]: modifiers[c] for c in ABILITIES},
        "base_ability_scores": {_ABILITY_WORD[c]: base_scores[c] for c in ABILITIES},
        "racial_bonuses": {_ABILITY_WORD[c]: bonuses.get(c, 0) for c in ABILITIES},
        "proficiency_bonus": proficiency,
        "passive_perception": passive_perception,
        "hit_dice": f"{level}d{int(hit_die.split('d')[1])}",
        "hit_die_size": int(hit_die.split("d")[1]),
        "hit_dice_used": {},
        "initiative": modifiers["DEX"],
        "speed": speed,
        "current_hp": max_hp,
        "max_hp": max_hp,
        "temp_hp": 0,
        "armor_class": ac,
        "skills": skill_rows,
        "skill_proficiencies": sorted(SKILL_NAME_RU[s] for s in proficient),
        "expertise": sorted(SKILL_NAME_RU[s] for s in expertise),
        "saving_throws": saving_throws,
        "attacks": attacks,
        "inventory": inventory_items,
        "equipment_lines": [
            item["name"] + (" · надето" if item["equipped"] else "")
            for item in inventory_items
        ],
        "languages": languages,
        "currency": currency,
        "resources": builder_resources(char_class, final_scores, level),
        "features": class_feature_lines,
        "racial_traits": racial_feature_lines,
        "feats": [background["feat"]] + ([f"Инструмент: {background['tool']}"] if background.get("tool") not in (None, "—") else []),
        "feature_details": [],
        "spells": [str(s) for s in [*cantrips_raw, *spells_raw]],
        "creatures": [],
        "portrait_url": "",
        "portrait_crop": None,
        "alignment": alignment,
        "biography": str(spec.get("biography") or "")[:5000],
        "notes": str(spec.get("notes") or "")[:2000],
        "spell_slots": [],
        "used_slots": [],
        "death_saves": {"successes": 0, "failures": 0},
        "weapon_masteries": [],
        "has_shield": shield,
        "armor_kind": armor["kind"],
        "level_history": [],
        "source": "builder",
    }

    data: dict[str, Any] = {
        "name": name,
        "race": race_display_name(race),
        "class": class_display_name(char_class),
        "subclass": subclass_name,
        "background": background["name"],
        "alignment": alignment,
        "level": str(level),
        "ruleset": "5e" if is_5e else "2024",
        "experience": str(XP_THRESHOLDS[level]),
        "strength": str(final_scores["STR"]),
        "dexterity": str(final_scores["DEX"]),
        "constitution": str(final_scores["CON"]),
        "intelligence": str(final_scores["INT"]),
        "wisdom": str(final_scores["WIS"]),
        "charisma": str(final_scores["CHA"]),
        "armor_class": str(ac),
        "initiative": f"{modifiers['DEX']:+d}",
        "speed": str(speed),
        "proficiency_bonus": f"+{proficiency}",
        "passive_perception": str(passive_perception),
        "hit_dice": f"{level}d{int(hit_die.split('d')[1])}",
        "skills": sheet_skills_values,
        "saving_throws": saving_throws,
        "attacks": attacks,
        "features": "\n".join(class_feature_lines),
        "racial_traits": "\n".join(racial_feature_lines),
        "feats": background["feat"] + (f"\nИнструмент: {background['tool']}" if background.get("tool") not in (None, "—") else ""),
        "equipment": "\n".join(dice20_sheet["equipment_lines"]),
        "languages": "\n".join(languages),
        "spells": dice20_sheet["spells"],
        "resources": dice20_sheet["resources"],
        "portrait_url": "",
        "biography": dice20_sheet["biography"] or f"Создано конструктором: {background['name']}.",
        "dice20_sheet": dice20_sheet,
        "game_state": {
            "current_hp": max_hp,
            "max_hp": max_hp,
            "temporary_hp": 0,
            "gold": gold,
            "currency": currency,
            "resources": builder_resources(char_class, final_scores, level),
            "spell_slots": [],
            "used_slots": [],
            "death_saves": {"successes": 0, "failures": 0},
            "hit_dice_used": {},
            "extra_inventory": [],
            "purchased_inventory": [],
            "experience": XP_THRESHOLDS[level],
        },
    }
    digest = hashlib.sha256(
        json.dumps(spec, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:20]
    data["pdf_hash"] = f"builder-{digest}"
    data["builder"] = {
        "version": 1,
        "ruleset": "5e" if is_5e else "2024",
        "ability_method": str(spec.get("ability_method") or "point_buy"),
        "racial_bonus_mode": str(spec.get("racial_bonus_mode") or "flexible"),
        "race_id": race.name,
        "class_id": char_class.name,
    }
    return data


def builder_catalog_5e() -> dict[str, Any]:
    """Strict PHB (5e) catalog for the dedicated creation tab."""
    races = []
    for race in Race:
        bonuses_table = dict(PHB_RACIAL_BONUSES.get(race, {}))
        if race is PHB_HALF_ELF:
            bonuses_table = {"CHA": 2}  # + two chosen +1s are picked in the wizard
        fixed = race in PHB_RACIAL_BONUSES or race is PHB_HALF_ELF
        races.append({
            "id": race.name,
            "value": race.value,
            "name": race_display_name(race),
            "name_en": race.value,
            "size": RACIAL_SIZE[race].value,
            "speed": RACIAL_SPEED[race],
            "ability_bonuses_table": bonuses_table,
            "half_elf_choice": race is PHB_HALF_ELF,
            "fixed_bonuses": fixed,
            "flexible_bonuses": not fixed,
            "sources": race_sources(race),
            "features": [f.name for f in RACIAL_FEATURES.get(race, [])],
            "languages": ["Общий", _RACE_LANGUAGES[race]] if race in _RACE_LANGUAGES else ["Общий"],
        })
    classes = []
    for entry in list_classes():
        member = CharacterClass[entry["id"]]
        classes.append({**entry, "sources": class_sources(member)})
    return {
        "ruleset": "5e",
        "sources": list(SOURCE_GROUPS),
        "races": races,
        "classes": classes,
        "backgrounds": [
            {**b, "skills_ru": [SKILL_NAME_RU[Skill(s)] for s in b["skills"]]}
            for b in PHB_BACKGROUNDS
        ],
        "skills": [SKILL_NAME_RU[s] for s in Skill],
        "abilities": [
            {"code": code, "name": _ABILITY_NAME_RU[code], "label": _ABILITY_LABEL_RU[code]}
            for code in ABILITIES
        ],
        "ability_methods": ["point_buy", "standard", "rolled"],
        "point_buy_budget": POINT_BUY_BUDGET,
        "point_buy_cost": {str(k): v for k, v in POINT_BUY_COST.items()},
        "standard_array": list(STANDARD_ARRAY),
        "armors": [
            {"id": a["id"], "name": a["name"], "kind": a["kind"],
             "base": a["base"], "dex_max": a["dex_max"], "groups": list(a["groups"])}
            for a in ARMORS
        ],
        "weapons": list(PHB_WEAPONS),
        "spells": [
            {"name": s.name, "level": s.level}
            for s in SPELL_CATALOG.values()
        ],
        "alignments": [
            "Законопослушно-добрый", "Нейтрально-добрый", "Хаотично-добрый",
            "Законопослушно-нейтральный", "Истинно нейтральный",
            "Хаотично-нейтральный", "Законопослушно-злой",
            "Нейтрально-злой", "Хаотично-злой",
        ],
    }


def create_character_row(
    vk_user_id: int, spec: dict[str, Any], ruleset: str = "builder"
) -> tuple[int, dict[str, Any]]:
    """Validate the spec and persist a new VK character row."""
    data = build_character_data(spec, ruleset=ruleset)
    character_id, message = characters.save_character(int(vk_user_id), data)
    if character_id is None:
        raise ValueError("Такой персонаж уже создан (одинаковая карточка конструктора).")
    return int(character_id), data
