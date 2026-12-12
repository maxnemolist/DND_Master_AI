"""VK combat adapter built on RealmAI's existing combat engine.

VK uses text commands instead of Discord buttons. Players supply physical d20
and weapon-damage results; the engine applies modifiers, HP, conditions,
initiative, NPC turns, death saves and encounter finalisation.
"""

from __future__ import annotations

import json
import logging
import random
import re
import sqlite3
import time
from collections import deque
from typing import Any

from app import characters, party
from app.characters import DB_PATH
from engine.character import (
    Ability,
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
    compute_modifier,
    compute_proficiency_bonus,
    RACIAL_SIZE,
    RACIAL_SPEED,
    RACIAL_FEATURES,
)
from engine.character.classes import CLASS_FEATURES, CLASS_HIT_DIE, CLASS_SAVING_THROWS, SUBCLASS_FEATURES, resolve_subclass_key
from engine.character.features import has_feature
from engine.combat import (
    CombatEndReason,
    Combatant,
    CombatSide,
    CombatState,
    advance_turn,
    attack_damage_dice,
    attacks_remaining,
    attack_requires_two_d20,
    apply_prone_attack_rules,
    apply_zone_attack_rules,
    zone_cover_ac_bonus,
    check_combat_end,
    consume_action,
    consume_bonus_action,
    consume_movement,
    disengage,
    apply_damage,
    calculate_effective_damage,
    colossus_slayer_applies,
    consume_material_component,
    effective_max_hp,
    get_current_combatant,
    roll_initiative,
    move_combatant_to_zone,
    resolve_spell,
    record_combat_event,
    resolve_attack,
    resolve_attack_with_rolls,
    activate_rage,
    activate_sacred_weapon,
    apply_weapon_mastery_graze,
    declare_cutting_words,
    use_experimental_elixir,
    use_fast_hands,
    use_intimidating_presence,
    use_natural_recovery,
    use_wholeness_of_body,
    class_resource_remaining,
    grant_bardic_inspiration,
    lay_on_hands_remaining,
    rage_damage_bonus,
    use_action_surge,
    use_lay_on_hands,
    sneak_attack_applies,
    sneak_attack_dice,
    use_second_wind,
    start_combat as engine_start_combat,
)
from bot.combat_entry import enter_combat
from engine.combat_trigger import (
    CombatTrigger,
    CombatTriggerKind,
    InitiativeSide,
)
from engine.conditions import (
    ActiveCondition,
    ConditionType,
    grants_advantage_to_attackers,
    has_disadvantage_on_attacks,
    imposes_disadvantage_on_attackers,
    is_incapacitated,
    bardic_inspiration_die_expr,
    cannot_act_due_to_surprise,
    exhaustion_level,
    apply_condition,
    remove_condition,
)
from engine.dice import parse_dice
from engine.inventory import (
    ITEM_CATALOG,
    DamageType,
    EquipmentSlot,
    Inventory,
    Weapon,
    WeaponCategory,
    WeaponProperty,
    add_item,
    create_inventory,
    default_weapon_for_class,
    equip_item,
)
from engine.spells import (
    SPELL_CATALOG,
    CastingTime,
    Spell,
    SpellRange,
    SpellSchool,
    can_cast_spell,
    cast_spell,
    compute_spell_attack_bonus,
    get_cantrip_damage_dice,
    create_spellcaster_state,
)
from engine.npc_ai.scripted import decide_action_for, execute_action_plan
from bot.combat_end import finalize_combat
from bot.persistence import persist_session
from world.npc import NPCDisposition

logger = logging.getLogger(__name__)

_PENDING_TABLE = "vk_combat_pending"

_RACE_ALIASES = {
    "human": Race.HUMAN, "человек": Race.HUMAN,
    "elf": Race.ELF, "эльф": Race.ELF, "эльфий": Race.ELF,
    "dwarf": Race.DWARF, "дварф": Race.DWARF, "дворф": Race.DWARF, "карлик": Race.DWARF,
    "halfling": Race.HALFLING, "полурослик": Race.HALFLING,
    "half-orc": Race.HALF_ORC, "полуорк": Race.HALF_ORC,
    "gnome": Race.GNOME, "гном": Race.GNOME,
    "giff": Race.GIFF, "гифф": Race.GIFF,
    "tiefling": Race.TIEFLING, "тифлинг": Race.TIEFLING,
    # PHB, setting books, MPMM, Planeshift, UA, origins and dnd.su Homebrew.
    "ааракокра": Race.AARAKOCRA, "aarakocra": Race.AARAKOCRA,
    "аасимар": Race.AASIMAR, "aasimar": Race.AASIMAR,
    "автогном": Race.AUTOGNOME, "autognome": Race.AUTOGNOME,
    "астральный эльф": Race.ASTRAL_ELF, "astral elf": Race.ASTRAL_ELF,
    "багбир": Race.BUGBEAR, "bugbear": Race.BUGBEAR,
    "ведалкен": Race.VEDALKEN, "vedalken": Race.VEDALKEN,
    "вердан": Race.VERDAN, "verdan": Race.VERDAN,
    "гибрид симиков": Race.SIMIC_HYBRID, "simic hybrid": Race.SIMIC_HYBRID,
    "гитъянки": Race.GITHYANKI, "githyanki": Race.GITHYANKI,
    "гитцерай": Race.GITHZERAI, "githzerai": Race.GITHZERAI,
    "гит": Race.GITH, "gith": Race.GITH,
    "гоблин": Race.GOBLIN, "goblin": Race.GOBLIN,
    "голиаф": Race.GOLIATH, "goliath": Race.GOLIATH,
    "грунг": Race.GRUNG, "grung": Race.GRUNG,
    "дженази": Race.GENASI, "генази": Race.GENASI, "genasi": Race.GENASI,
    "драконорожденный": Race.DRAGONBORN, "драконорождённый": Race.DRAGONBORN, "dragonborn": Race.DRAGONBORN,
    "зайцегон": Race.HARENGON, "harengon": Race.HARENGON,
    "калаштар": Race.KALASHTAR, "kalashtar": Race.KALASHTAR,
    "кендер": Race.KENDER, "kender": Race.KENDER,
    "кенку": Race.KENKU, "kenku": Race.KENKU,
    "кентавр": Race.CENTAUR, "centaur": Race.CENTAUR,
    "кобольд": Race.KOBOLD, "kobold": Race.KOBOLD,
    "кованный": Race.WARFORGED, "кованый": Race.WARFORGED, "warforged": Race.WARFORGED,
    "леонин": Race.LEONIN, "leonin": Race.LEONIN,
    "локата": Race.LOCATHAH, "locathah": Race.LOCATHAH,
    "локсодон": Race.LOXODON, "loxodon": Race.LOXODON,
    "людоящер": Race.LIZARDFOLK, "lizardfolk": Race.LIZARDFOLK,
    "минотавр": Race.MINOTAUR, "minotaur": Race.MINOTAUR,
    "орк": Race.ORC, "orc": Race.ORC,
    "плазмоид": Race.PLASMOID, "plasmoid": Race.PLASMOID,
    "полуэльф": Race.HALF_ELF, "half-elf": Race.HALF_ELF,
    "сатир": Race.SATYR, "satyr": Race.SATYR,
    "совлин": Race.OWLIN, "owlin": Race.OWLIN,
    "табакси": Race.TABAXI, "tabaxi": Race.TABAXI,
    "тортл": Race.TORTLE, "tortle": Race.TORTLE,
    "три-крин": Race.THRI_KREEN, "thri-kreen": Race.THRI_KREEN, "thri kreen": Race.THRI_KREEN,
    "тритон": Race.TRITON, "triton": Race.TRITON,
    "фирболг": Race.FIRBOLG, "firbolg": Race.FIRBOLG,
    "фэйри": Race.FAIRY, "фейри": Race.FAIRY, "фея": Race.FAIRY, "fairy": Race.FAIRY,
    "хадози": Race.HADOZEE, "hadozee": Race.HADOZEE,
    "хобгоблин": Race.HOBGOBLIN, "hobgoblin": Race.HOBGOBLIN,
    "чейнджлинг": Race.CHANGELING, "changeling": Race.CHANGELING,
    "шифтер": Race.SHIFTER, "shifter": Race.SHIFTER,
    "юань-ти": Race.YUAN_TI, "yuan-ti": Race.YUAN_TI, "yuan-ti pureblood": Race.YUAN_TI,
    "морской эльф": Race.SEA_ELF, "sea elf": Race.SEA_ELF,
    "глубинный гном": Race.DEEP_GNOME, "deep gnome": Race.DEEP_GNOME,
    "дуэргар": Race.DUERGAR, "duergar": Race.DUERGAR,
    "шадар-кай": Race.SHADAR_KAI, "shadar-kai": Race.SHADAR_KAI,
    "эладрин": Race.ELADRIN, "eladrin": Race.ELADRIN,
    "ведьмовская кровь": Race.HEXBLOOD, "hexblood": Race.HEXBLOOD,
    "волколак": Race.WEREWOLF, "волколаки": Race.WEREWOLF, "werewolf": Race.WEREWOLF,
    "ликантроп": Race.WEREWOLF, "lycanthrope": Race.WEREWOLF,
    "возрожденный": Race.REBORN, "возрождённый": Race.REBORN, "reborn": Race.REBORN,
    "дампир": Race.DHAMPIR, "dhampir": Race.DHAMPIR,
    "свое происхождение": Race.CUSTOM_LINEAGE, "своё происхождение": Race.CUSTOM_LINEAGE, "custom lineage": Race.CUSTOM_LINEAGE,
    "глючный": Race.GLITCHLING, "glitchling": Race.GLITCHLING,
    "ревенант": Race.REVENANT, "revenant": Race.REVENANT,
    "хобгоблин из страны фей": Race.FEYWILD_HOBGOBLIN, "hobgoblin of the feywild": Race.FEYWILD_HOBGOBLIN,
    "авен": Race.AVEN, "aven": Race.AVEN,
    "нага": Race.NAGA, "naga": Race.NAGA,
    "хенра": Race.KHENRA, "khenra": Race.KHENRA,
    "люди иннистрада": Race.PEOPLE_OF_INNISTRAD, "people of innistrad": Race.PEOPLE_OF_INNISTRAD,
    "гнолл": Race.GNOLL, "gnoll": Race.GNOLL,
    "зиморождённый полурослик": Race.WINTERFOLK_HALFLING, "зиморождённые полурослики": Race.WINTERFOLK_HALFLING, "winterfolk halfling": Race.WINTERFOLK_HALFLING,
    "шестерёнчатый": Race.GEARFORGED, "gearforged": Race.GEARFORGED,
    "человек мидгарда": Race.HUMAN_OF_MIDGARD, "human of midgard": Race.HUMAN_OF_MIDGARD,
    "людоворон": Race.RAVENFOLK, "ravenfolk": Race.RAVENFOLK,
    "людокрыса": Race.RATFOLK, "ratfolk": Race.RATFOLK,
    "людомедведь": Race.BEARFOLK, "bearfolk": Race.BEARFOLK,
    "теневая фея": Race.SHADOW_FEY, "shadow fey": Race.SHADOW_FEY,
    "троллеобразный": Race.TROLLKIN, "trollkin": Race.TROLLKIN,
    "анафемный тифлинг": Race.ACCURSED_TIEFLING, "accursed tiefling": Race.ACCURSED_TIEFLING,
    "вапитианец": Race.ELKIAN, "elkian": Race.ELKIAN,
    "вегепигмей": Race.VEGEPYGMY, "vegepygmy": Race.VEGEPYGMY,
    "глубинный дварф": Race.DEEP_ONE_DWARF, "deep one dwarf": Race.DEEP_ONE_DWARF,
    "гоббок": Race.GOBBOK, "gobbok": Race.GOBBOK,
    "голинн": Race.GOLYNN, "golynn": Race.GOLYNN,
    "грацеза": Race.GRACEZA, "graceza": Race.GRACEZA,
    "древан": Race.DREVAN, "drevan": Race.DREVAN,
    "исэцу": Race.ISETSU, "isetsu": Race.ISETSU,
    "кадавр": Race.CADAVER, "cadaver": Race.CADAVER,
    "кицунэ": Race.KITSUNE, "kitsune": Race.KITSUNE,
    "котовец": Race.CATFOLK, "catfolk": Race.CATFOLK,
    "липсик": Race.LIPSICK, "lipsick": Race.LIPSICK,
    "лотол": Race.LOTOL, "lotol": Race.LOTOL,
    "львиная черепаха": Race.LION_TURTLE, "lion turtle": Race.LION_TURTLE,
    "манекен": Race.MANIKIN, "manikin": Race.MANIKIN,
    "мицелиан": Race.MYCELIAN, "mycelian": Race.MYCELIAN,
    "мышинец": Race.MOUSEFOLK, "mousefolk": Race.MOUSEFOLK,
    "нисикин": Race.HISHIKIN, "hishikin": Race.HISHIKIN,
    "омбраск": Race.OMBRASK, "ombrask": Race.OMBRASK,
    "онирождённый": Race.ONIBORNE, "онирожденный": Race.ONIBORNE, "oniborne": Race.ONIBORNE,
    "полусторонний": Race.DEMIDRITCH, "demidritch": Race.DEMIDRITCH,
    "порождение бедствия": Race.SCOURGEBORNE, "scourgeborne": Race.SCOURGEBORNE,
    "пробуждённый": Race.AWAKENED, "пробужденный": Race.AWAKENED, "awakened": Race.AWAKENED,
    "проклятокровый": Race.CURSED_BLOOD, "cursed-blood": Race.CURSED_BLOOD,
    "рюдзин": Race.RYUJIN, "ryujin": Race.RYUJIN,
    "сильва": Race.SILVA, "silva": Race.SILVA,
    "склизыш": Race.SLIMEE, "slimee": Race.SLIMEE,
    "слизевик": Race.OOZEKIN, "oozekin": Race.OOZEKIN,
    "стик'ти'кал": Race.STICK_TIKAL, "stick'ti'kal": Race.STICK_TIKAL,
    "стрекающие": Race.CNIDARAN, "cnidaran": Race.CNIDARAN,
    "тератект": Race.TERATECT, "teratect": Race.TERATECT,
    "тлеющий": Race.SMOLDERING, "smoldering": Race.SMOLDERING,
    "тэнгу": Race.TENGU, "tengu": Race.TENGU,
    "флорен": Race.FLORENE, "florene": Race.FLORENE,
    "фунаюрэй": Race.FUYOHREN, "fuyohren": Race.FUYOHREN,
    "ханамори": Race.HANAMORI, "hanamori": Race.HANAMORI,
    "ханива": Race.HANIWA, "haniwa": Race.HANIWA,
    "циклопианец": Race.CYCLOPIAN, "cyclopian": Race.CYCLOPIAN,
    "энкох": Race.ENKOH, "enkoh": Race.ENKOH,
}
for _race in Race:
    _RACE_ALIASES.setdefault(_race.value.casefold(), _race)
_CLASS_ALIASES = {
    "fighter": CharacterClass.FIGHTER, "воин": CharacterClass.FIGHTER, "боец": CharacterClass.FIGHTER,
    "wizard": CharacterClass.WIZARD, "волшебник": CharacterClass.WIZARD, "маг": CharacterClass.WIZARD,
    "rogue": CharacterClass.ROGUE, "плут": CharacterClass.ROGUE, "вор": CharacterClass.ROGUE,
    "cleric": CharacterClass.CLERIC, "жрец": CharacterClass.CLERIC,
    "ranger": CharacterClass.RANGER, "следопыт": CharacterClass.RANGER,
    "barbarian": CharacterClass.BARBARIAN, "варвар": CharacterClass.BARBARIAN,
    "bard": CharacterClass.BARD, "бард": CharacterClass.BARD,
    "druid": CharacterClass.DRUID, "друид": CharacterClass.DRUID,
    "artificer": CharacterClass.ARTIFICER, "изобретатель": CharacterClass.ARTIFICER,
    "warlock": CharacterClass.WARLOCK, "колдун": CharacterClass.WARLOCK,
    "monk": CharacterClass.MONK, "монах": CharacterClass.MONK,
    "paladin": CharacterClass.PALADIN, "паладин": CharacterClass.PALADIN,
    "sorcerer": CharacterClass.SORCERER, "чародей": CharacterClass.SORCERER,
    "warrior sidekick": CharacterClass.WARRIOR_SIDEKICK, "боец-напарник": CharacterClass.WARRIOR_SIDEKICK,
    "spellcaster sidekick": CharacterClass.SPELLCASTER_SIDEKICK, "заклинатель-напарник": CharacterClass.SPELLCASTER_SIDEKICK, "заклинатель": CharacterClass.SPELLCASTER_SIDEKICK,
    "expert sidekick": CharacterClass.EXPERT_SIDEKICK, "эксперт-напарник": CharacterClass.EXPERT_SIDEKICK, "эксперт": CharacterClass.EXPERT_SIDEKICK,
    "alchemist": CharacterClass.ALCHEMIST, "алхимик": CharacterClass.ALCHEMIST,
    "alternate barbarian": CharacterClass.ALTERNATE_BARBARIAN, "альтернативный варвар": CharacterClass.ALTERNATE_BARBARIAN,
    "alternate fighter": CharacterClass.ALTERNATE_FIGHTER, "альтернативный воин": CharacterClass.ALTERNATE_FIGHTER,
    "alternate monk": CharacterClass.ALTERNATE_MONK, "альтернативный монах": CharacterClass.ALTERNATE_MONK,
    "alternate rogue": CharacterClass.ALTERNATE_ROGUE, "альтернативный плут": CharacterClass.ALTERNATE_ROGUE,
    "warlord": CharacterClass.WARLORD, "воевода": CharacterClass.WARLORD,
    "jaeger": CharacterClass.JAEGER, "егерь": CharacterClass.JAEGER,
    "stargazer": CharacterClass.STARGAZER, "звездочёт": CharacterClass.STARGAZER, "звездочет": CharacterClass.STARGAZER,
    "blood hunter": CharacterClass.BLOOD_HUNTER, "кровавый охотник": CharacterClass.BLOOD_HUNTER,
    "magus": CharacterClass.MAGUS, "магус": CharacterClass.MAGUS,
    "mystic": CharacterClass.MYSTIC, "мистик": CharacterClass.MYSTIC,
    "the lingering soul": CharacterClass.LINGERING_SOUL, "неупокоенная душа": CharacterClass.LINGERING_SOUL,
    "savant": CharacterClass.SAVANT, "савант": CharacterClass.SAVANT,
    "runekeeper": CharacterClass.RUNEKEEPER, "хранитель рун": CharacterClass.RUNEKEEPER,
    "shaman": CharacterClass.SHAMAN, "шаман": CharacterClass.SHAMAN,
}
for _class in CharacterClass:
    _CLASS_ALIASES.setdefault(_class.value.casefold(), _class)


def _db() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)


def init_combat_storage() -> None:
    with _db() as db:
        db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_PENDING_TABLE} (
                peer_id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                stage TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS reaction_windows (
                peer_id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                combatant_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                deadline_ts REAL NOT NULL,
                campaign_id TEXT NOT NULL,
                combat_id TEXT NOT NULL
            )
            """
        )


def _set_pending(
    peer_id: int,
    user_id: int,
    stage: str,
    payload: dict[str, Any],
    *,
    campaign_id: str,
    combat_id: str,
) -> None:
    """Persist a physical roll only for the campaign and encounter that requested it."""
    init_combat_storage()
    payload = {**payload, "_campaign_id": str(campaign_id), "_combat_id": str(combat_id)}
    with _db() as db:
        db.execute(
            f"""
            INSERT INTO {_PENDING_TABLE}(peer_id, user_id, stage, payload)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(peer_id) DO UPDATE SET
                user_id=excluded.user_id,
                stage=excluded.stage,
                payload=excluded.payload,
                updated_at=CURRENT_TIMESTAMP
            """,
            (int(peer_id), int(user_id), stage, json.dumps(payload, ensure_ascii=False)),
        )


def _get_pending(peer_id: int) -> tuple[int, str, dict[str, Any]] | None:
    init_combat_storage()
    with _db() as db:
        row = db.execute(
            f"SELECT user_id, stage, payload FROM {_PENDING_TABLE} WHERE peer_id=?",
            (int(peer_id),),
        ).fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row[2])
    except (TypeError, json.JSONDecodeError):
        _clear_pending(peer_id)
        return None
    return int(row[0]), str(row[1]), payload


def _pending_matches(peer_id: int, pending, session, state) -> bool:
    """Reject pending rolls created under a different campaign or encounter."""
    if not pending:
        return False
    payload = pending[2]
    matches = (
        str(payload.get("_campaign_id") or "") == str(session.campaign.id)
        and str(payload.get("_combat_id") or "") == str(state.combat_id)
        and bool(state.is_active)
    )
    if not matches:
        _clear_pending(peer_id)
    return matches


def clear_pending_for_peer(peer_id: int) -> None:
    """Invalidate a pending physical roll when a VK peer changes campaigns."""
    _clear_pending(peer_id)
    clear_reaction_window(peer_id)


def _clear_pending(peer_id: int) -> None:
    # A peer can be rebound before combat storage has ever been initialized.
    with _db() as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_PENDING_TABLE,),
        ).fetchone()
        if exists:
            db.execute(f"DELETE FROM {_PENDING_TABLE} WHERE peer_id=?", (int(peer_id),))


REACTION_WINDOW_SECONDS = 60
"""How long a player may answer a reaction offer after an enemy miss."""


def open_reaction_window(
    peer_id: int,
    user_id: int,
    combatant_name: str,
    *,
    campaign_id: str,
    combat_id: str,
    kind: str = "shield",
    seconds: int = REACTION_WINDOW_SECONDS,
) -> float:
    """Open a timed reaction window for one player; returns the deadline."""
    init_combat_storage()
    deadline = time.time() + max(1, int(seconds))
    with _db() as db:
        db.execute(
            """
            INSERT INTO reaction_windows
                (peer_id, user_id, combatant_name, kind, deadline_ts, campaign_id, combat_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(peer_id) DO UPDATE SET
                user_id=excluded.user_id,
                combatant_name=excluded.combatant_name,
                kind=excluded.kind,
                deadline_ts=excluded.deadline_ts,
                campaign_id=excluded.campaign_id,
                combat_id=excluded.combat_id
            """,
            (int(peer_id), int(user_id), combatant_name, kind, deadline,
             str(campaign_id), str(combat_id)),
        )
    return deadline


def _reaction_window_row(peer_id: int) -> dict[str, Any] | None:
    init_combat_storage()
    with _db() as db:
        row = db.execute(
            "SELECT user_id, combatant_name, kind, deadline_ts, campaign_id, combat_id "
            "FROM reaction_windows WHERE peer_id=?",
            (int(peer_id),),
        ).fetchone()
    if row is None:
        return None
    return {
        "user_id": int(row[0]),
        "combatant_name": str(row[1]),
        "kind": str(row[2]),
        "deadline_ts": float(row[3]),
        "campaign_id": str(row[4]),
        "combat_id": str(row[5]),
    }


def get_reaction_window(peer_id: int, *, consume_expired: bool = True) -> dict[str, Any] | None:
    """The peer's reaction window if still open; expired rows are cleared
    and reported as an expired marker when ``consume_expired`` is False."""
    window = _reaction_window_row(peer_id)
    if window is None:
        return None
    if time.time() > window["deadline_ts"]:
        if consume_expired:
            clear_reaction_window(peer_id)
            return None
        return {**window, "expired": True}
    return {**window, "expired": False}


def clear_reaction_window(peer_id: int) -> None:
    init_combat_storage()
    with _db() as db:
        db.execute("DELETE FROM reaction_windows WHERE peer_id=?", (int(peer_id),))


def _open_reaction_from_state(peer_id: int, session, state) -> str:
    """Turn an engine ``reaction_offer`` into a timed VK window + note."""
    offer_name = getattr(state, "reaction_offer", None)
    state.reaction_offer = None
    if not offer_name or not state.is_active:
        return ""
    defender = next(
        (c for c in state.combatants if c.name == offer_name), None
    )
    if defender is None or defender.vk_user_id is None:
        return ""
    open_reaction_window(
        peer_id, int(defender.vk_user_id), defender.name,
        campaign_id=str(session.campaign.id), combat_id=str(state.combat_id),
    )
    return (
        f"⚡ Реакция: {defender.name} может применить Shield "
        f"в течение {REACTION_WINDOW_SECONDS} секунд — кнопка «🛡️ Shield» "
        "на клавиатуре или /бой щит. Иначе реакция пропадёт."
    )


def _number(value: Any, label: str, minimum: int, maximum: int) -> int:
    match = re.search(r"-?\d+", str(value or ""))
    if not match:
        raise ValueError(f"В листе персонажа не распознано значение: {label}.")
    result = int(match.group(0))
    if not minimum <= result <= maximum:
        raise ValueError(f"Некорректное значение {label}: {result}.")
    return result


def _enum_from_alias(raw: Any, aliases: dict[str, Any], label: str):
    value = str(raw or "").strip().casefold()
    if value in aliases:
        return aliases[value]
    for alias, item in sorted(aliases.items(), key=lambda pair: len(pair[0]), reverse=True):
        if alias in value and len(alias) >= 4:
            return item
    raise ValueError(
        f"Не удалось распознать {label} «{raw}». "
        "Проверь PDF-лист: для VK-боя должны быть явно поддерживаемые раса и класс."
    )


def _apply_imported_spell_state(spellcaster, data: dict[str, Any], state: dict[str, Any]):
    """Hydrate spell knowledge and remaining slots from an imported Dice20 sheet.

    PDF sheets without structured spell data keep the class-derived slot
    progression and an empty spell list; we never invent known spells.
    """
    if spellcaster is None:
        return None

    raw_spells = data.get("spells")
    if not isinstance(raw_spells, list):
        raw_spells = state.get("spells_known")
    if isinstance(raw_spells, list):
        def _known_name(entry: Any) -> str:
            text = ""
            if isinstance(entry, dict):
                text = str(entry.get("name") or "").strip()
            elif isinstance(entry, str):
                text = entry.strip()
            return _canonical_spell_name(text) or text

        spellcaster.spells_known = list(dict.fromkeys(
            name for name in (_known_name(entry) for entry in raw_spells) if name
        ))

    raw_slots = state.get("spell_slots")
    raw_used = state.get("used_slots")
    if isinstance(raw_slots, list):
        totals = []
        for value in raw_slots[:9]:
            try:
                totals.append(max(0, min(99, int(value))))
            except (TypeError, ValueError):
                totals.append(0)
        # Dice20 exports may contain an empty nine-slot array for characters
        # whose spell slots were never initialized. In that case retain the
        # rules-derived progression instead of replacing it with all zeroes.
        if any(totals):
            used_values = raw_used if isinstance(raw_used, list) else []
            maximum = {index + 1: count for index, count in enumerate(totals) if count}
            remaining = {}
            for level, count in maximum.items():
                try:
                    used = max(0, int(used_values[level - 1])) if level - 1 < len(used_values) else 0
                except (TypeError, ValueError):
                    used = 0
                remaining[level] = max(0, count - min(count, used))
            spellcaster.spell_slots_max = maximum
            spellcaster.spell_slots_remaining = remaining
    return spellcaster


# Russian damage-type names as written on imported sheets (Dice20/PDF).
_RUSSIAN_DAMAGE_TYPES = {
    "рубящий": DamageType.SLASHING, "режущий": DamageType.SLASHING,
    "колющий": DamageType.PIERCING,
    "дробящий": DamageType.BLUDGEONING,
    "огонь": DamageType.FIRE, "холод": DamageType.COLD,
    "молния": DamageType.LIGHTNING, "гром": DamageType.THUNDER,
    "яд": DamageType.POISON, "излучение": DamageType.RADIANT,
    "некроз": DamageType.NECROTIC, "сила": DamageType.FORCE,
    "кислота": DamageType.POISON,
}

# Russian weapon names on sheets -> English catalog keys. Long phrases must
# precede their short forms («двуручный меч» before «меч»-style matches).
_RUSSIAN_WEAPON_ALIASES = (
    ("двуручный меч", "Greatsword"),
    ("длинный меч", "Longsword"),
    ("короткий меч", "Shortsword"),
    ("боевой молот", "Warhammer"),
    ("двуручный топор", "Greataxe"),
    ("секира", "Greataxe"),
    ("короткий лук", "Shortbow"),
    ("длинный лук", "Longbow"),
    ("метательное копьё", "Spear"),
    ("копьё", "Spear"),
    ("копье", "Spear"),
    ("рапира", "Rapier"),
    ("кинжал", "Dagger"),
    ("булава", "Mace"),
    ("моргенштерн", "Mace"),
    ("топор", "Handaxe"),
    ("боевой посох", "Quarterstaff"),
    ("посох", "Quarterstaff"),
)

_WEAPON_NAME_RU = {
    "Greatsword": "Двуручный меч",
    "Longsword": "Длинный меч",
    "Shortsword": "Короткий меч",
    "Greataxe": "Секира",
    "Warhammer": "Боевой молот",
    "Shortbow": "Короткий лук",
    "Longbow": "Длинный лук",
    "Spear": "Копьё",
    "Rapier": "Рапира",
    "Dagger": "Кинжал",
    "Mace": "Булава",
    "Handaxe": "Топор",
    "Quarterstaff": "Боевой посох",
}


def _equipped_weapon_names(equipment_text: str) -> list[str]:
    """Names marked «надето» in the sheet equipment list, in listed order."""
    names = []
    for line in str(equipment_text or "").splitlines():
        if "надето" not in line.casefold():
            continue
        name = line.split("·")[0].strip()
        if name:
            names.append(name.casefold())
    return names


def _catalog_weapon_for_sheet_attack(name: str, sheet_dice: str) -> Weapon | None:
    """Catalog profile for a standard sheet weapon, guarded by dice equality.

    Only an exact key/alias match whose catalog dice equal the sheet's dice is
    accepted: standard weapons (кинжал, короткий меч, двуручный меч, …) then
    get their full SRD profile back (Finesse/Light/Thrown, category, range,
    mastery), while homebrew or mis-mapped weapons (боевой топор 1d8 vs
    handaxe 1d6) keep the sheet-built profile.
    """
    key = str(name or "").strip()
    if not key:
        return None
    candidate: Any = None
    if isinstance(ITEM_CATALOG.get(key), Weapon):
        candidate = ITEM_CATALOG[key]
    else:
        folded = key.casefold()
        for phrase, catalog_name in sorted(
            _RUSSIAN_WEAPON_ALIASES, key=lambda pair: len(pair[0]), reverse=True
        ):
            if phrase in folded:
                candidate = ITEM_CATALOG.get(catalog_name)
                break
    if not isinstance(candidate, Weapon):
        return None
    if candidate.damage_dice != sheet_dice:
        return None
    return candidate


def _weapon_from_sheet_attacks(data: dict, equipment_text: str) -> Weapon | None:
    """Build the main-hand weapon from the sheet's own attack list.

    Imported sheets (Dice20) carry Russian weapon names with Russian dice
    notation («Двуручный меч», 2к6); the English catalog substring match in
    ``_build_player_character`` cannot see them and used to fall back to the
    class default (Longsword 1d8 for a fighter) regardless of the sheet.
    The equipped weapon wins; thrown/ranged attacks are skipped when a
    melee attack is available.
    """
    attacks = data.get("attacks") or []
    if not isinstance(attacks, list) or not attacks:
        return None
    equipped = _equipped_weapon_names(equipment_text)

    def _rank(indexed):
        index, attack = indexed
        name = str(attack.get("name") or "").casefold()
        notes = str(attack.get("notes") or "").casefold()
        equip_rank = equipped.index(name) if name in equipped else len(equipped) + index
        ranged = any(word in f"{name} {notes}" for word in ("метательн", "лук", "арбалет"))
        return (equip_rank, 1 if ranged else 0, index)

    ordered = [
        attack for _index, attack in sorted(
            enumerate(
                a for a in attacks
                if isinstance(a, dict) and str(a.get("name") or "").strip()
            ),
            key=_rank,
        )
    ]
    for attack in ordered:
        original_damage = str(attack.get("damage") or "")
        # к→d/х→d переводит русскую кубовую нотацию («2к6» → «2d6»), но
        # ломает русские слова, поэтому тип урона ищем в исходной строке.
        raw_damage = original_damage.casefold().replace("к", "d").replace("х", "d")
        match = re.search(r"(\d+)\s*d\s*(\d+)", raw_damage)
        if not match:
            continue
        name = str(attack.get("name")).strip()
        notes = str(attack.get("notes") or "").casefold()
        identity = f"{name} {notes}".casefold()
        damage_key = str(attack.get("damage_type") or "").strip().casefold()
        if not damage_key:
            # Sheets often embed the type inside the damage line
            # («1к4+3 колющий»); scan the whole expression for it.
            damage_scan = original_damage.casefold()
            damage_key = next(
                (word for word in _RUSSIAN_DAMAGE_TYPES if word in damage_scan), ""
            )
        try:
            damage_type = DamageType(damage_key.title()) if damage_key else DamageType.SLASHING
        except ValueError:
            damage_type = _RUSSIAN_DAMAGE_TYPES.get(damage_key, DamageType.SLASHING)
        properties = []
        if "двуруч" in identity:
            properties.append(WeaponProperty.TWO_HANDED)
        if "тяжёл" in identity or "тяжел" in identity:
            properties.append(WeaponProperty.HEAVY)
        if "досягаем" in identity or "reach" in identity:
            properties.append(WeaponProperty.REACH)
        if "финес" in identity or "фехтовальн" in identity or "finesse" in identity:
            properties.append(WeaponProperty.FINESSE)
        if "лёгк" in identity or "легк" in identity:
            properties.append(WeaponProperty.LIGHT)
        if "метательн" in identity or "thrown" in identity:
            properties.append(WeaponProperty.THROWN)
        sheet_dice = f"{match.group(1)}d{match.group(2)}"
        catalog_weapon = _catalog_weapon_for_sheet_attack(name, sheet_dice)
        if catalog_weapon is not None:
            # Standard weapon: keep the sheet's name and dice, but restore
            # the full SRD profile (Finesse, Light, Thrown, range, category)
            # so finesse weapons use DEX and Sneak Attack works again.
            weapon = catalog_weapon.model_copy()
            weapon.name = name
            if damage_key:
                # The sheet names the type explicitly — it wins over catalog.
                weapon.damage_type = damage_type
            for prop in properties:
                if prop not in weapon.properties:
                    weapon.properties.append(prop)
            return weapon
        return Weapon(
            name=name,
            weight=0.0,
            value_gp=0,
            damage_dice=sheet_dice,
            damage_type=damage_type,
            weapon_category=WeaponCategory.MARTIAL_MELEE,
            properties=properties,
        )
    return None


def _catalog_weapon_from_equipment(equipment_text: str, equipped_text: str) -> Weapon | None:
    """Russian sheet weapon names -> catalog weapon; equipped lines first."""
    haystacks = [equipped_text.casefold(), str(equipment_text or "").casefold()]
    for haystack in haystacks:
        if not haystack:
            continue
        for phrase, catalog_name in _RUSSIAN_WEAPON_ALIASES:
            if phrase in haystack and isinstance(ITEM_CATALOG.get(catalog_name), Weapon):
                return ITEM_CATALOG[catalog_name].model_copy()
    return None


def _build_player_character(member: dict[str, Any]) -> tuple[Character, Any, Any, str]:
    data = member["data"]
    fields = data.get("fields") or {}
    class_raw = fields.get("text_2qgox_class") or data.get("class")
    race = _enum_from_alias(data.get("race"), _RACE_ALIASES, "расу")
    char_class = _enum_from_alias(class_raw, _CLASS_ALIASES, "класс")
    level = _number(data.get("level"), "уровень", 1, 20)
    scores = AbilityScores(
        STR=_number(data.get("strength"), "СИЛ", 1, 30),
        DEX=_number(data.get("dexterity"), "ЛОВ", 1, 30),
        CON=_number(data.get("constitution"), "ТЕЛ", 1, 30),
        INT=_number(data.get("intelligence"), "ИНТ", 1, 30),
        WIS=_number(data.get("wisdom"), "МДР", 1, 30),
        CHA=_number(data.get("charisma"), "ХАР", 1, 30),
    )
    state = characters.get_game_state(member)
    max_hp = int(state.get("max_hp") or data.get("max_hp") or 0)
    current_hp = int(state.get("current_hp") if state.get("current_hp") is not None else 0)

    if max_hp < 1:
        raise ValueError(
            f"Максимум хитов персонажа «{member['name']}» не распознан. "
            "Исправь максимум HP в веб-панели или переимпортируй лист персонажа, затем повтори запуск боя."
        )
    if current_hp < 0 or current_hp > max_hp:
        current_hp = max_hp

    # Canonical persisted key is ``temporary_hp``; ``temp_hp`` is read only
    # as a legacy alias for states written before the v2 normalization.
    temporary_hp = state.get("temporary_hp")
    if temporary_hp is None:
        temporary_hp = state.get("temp_hp")
    temporary_hp = max(0, int(temporary_hp or 0))

    # Corrected HP belongs to this campaign, not to the reusable PDF/Dice20
    # source sheet. Keep the original character record immutable.
    def persist_hp_state(campaign_state):
        campaign_state["current_hp"] = current_hp
        campaign_state["max_hp"] = max_hp
        campaign_state["temporary_hp"] = temporary_hp
        campaign_state.pop("temp_hp", None)

    if member.get("peer_id") is not None and characters.has_campaign_binding(member["peer_id"]):
        characters.update_campaign_character_state(
            int(member["peer_id"]), int(member["user_id"]), int(member["id"]),
            persist_hp_state,
        )
    else:
        def persist_legacy_state(stored):
            stored["hp"] = str(current_hp)
            stored["max_hp"] = str(max_hp)
            saved_state = stored.setdefault("game_state", {})
            saved_state["current_hp"] = current_hp
            saved_state["max_hp"] = max_hp
            saved_state["temporary_hp"] = temporary_hp
            saved_state.pop("temp_hp", None)
        characters.update_character_data(
            int(member["user_id"]), int(member["id"]), persist_legacy_state
        )

    try:
        ac = _number(data.get("armor_class"), "класс защиты", 1, 40)
    except ValueError as exc:
        raise ValueError(
            f"Класс защиты персонажа «{member['name']}» не распознан. "
            "Установи его из PDF-листа командой /персонаж кз 15 "
            "(вместо 15 укажи значение своего персонажа), затем повтори запуск боя."
        ) from exc

    char = Character(
        name=str(member["name"])[:64],
        race=race,
        char_class=char_class,
        level=level,
        xp=(
            _number(
                state.get("experience", data.get("experience")),
                "опыт", 0, 2_147_483_647,
            )
            if str(state.get("experience", data.get("experience")) or "").strip() else 0
        ),
        ability_scores=scores,
        hp=current_hp,
        max_hp=max_hp,
        temporary_hp=temporary_hp,
        features=[
            feature.model_copy(deep=True)
            for feature in (
                list(RACIAL_FEATURES.get(race, []))
                + [f for f in CLASS_FEATURES.get(char_class, []) if f.level_requirement <= level]
            )
        ],
        ac=ac,
        speed=RACIAL_SPEED[race],
        proficiency_bonus=compute_proficiency_bonus(level),
        initiative_bonus=characters.initiative_bonus(data),
        saving_throw_proficiencies=CLASS_SAVING_THROWS[char_class],
        hit_die=CLASS_HIT_DIE[char_class],
        size=RACIAL_SIZE[race],
    )
    subclass_key = resolve_subclass_key(char_class, str(data.get("subclass") or ""))
    if subclass_key:
        char.subclass = subclass_key
        for feature in SUBCLASS_FEATURES.get((char_class, subclass_key), []):
            if feature.level_requirement <= level:
                char.features.append(feature.model_copy(deep=True))
        if subclass_key == "draconic":
            char.ac += 1
        if subclass_key == "giant":
            from engine.character import resolve_giant_element

            element = resolve_giant_element(str(data.get("subclass") or ""))
            for feature in char.features:
                for effect in feature.effects:
                    if effect.effect_type == "giant_power":
                        effect.value = element
    # Player-added custom abilities (panel editor): preset effects only.
    _sheet_for_custom = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
    for _custom in (data.get("custom_features") or _sheet_for_custom.get("custom_features") or []):
        if not isinstance(_custom, dict) or not str(_custom.get("name") or "").strip():
            continue
        from engine.character.features import Feature as _Feature, FeatureSource as _FS, MechanicalEffect as _ME

        char.features.append(
            _Feature(
                name=str(_custom["name"])[:80],
                source=_FS.BACKGROUND,
                source_name="Custom",
                description=str(_custom.get("description") or ""),
                effects=[
                    _ME(
                        effect_type=str(_custom.get("effect_type") or "custom_flavor"),
                        value=_custom.get("effect_value", 1),
                    )
                ],
            )
        )

    inventory = create_inventory()
    equipment_text = str(
        fields.get("textarea_260nudr")
        or fields.get("снаряжение")
        or data.get("equipment")
        or ""
    ).casefold()
    parsed_attacks = data.get("attacks") or []
    equipment_text += " " + " ".join(
        str(attack.get("name") or "") for attack in parsed_attacks
    ).casefold()
    extra_items = state.get("extra_inventory") or []
    purchased_items = state.get("purchased_inventory") or []
    purchased_names = [
        str(item.get("name")) for item in purchased_items
        if isinstance(item, dict) and item.get("name")
    ]
    equipment_text += " " + " ".join(str(x) for x in extra_items + purchased_names).casefold()
    # The sheet's own attack list is authoritative (Russian names/dice);
    # catalog aliases and the class default are only fallbacks for sheets
    # without parsed attacks.
    equipped_lines = "\n".join(
        line for line in str(
            fields.get("textarea_260nudr") or fields.get("снаряжение") or data.get("equipment") or ""
        ).splitlines()
        if "надето" in line.casefold()
    )
    weapon = (
        _weapon_from_sheet_attacks(data, str(data.get("equipment") or ""))
        or _catalog_weapon_from_equipment(equipment_text, equipped_lines)
    )
    if weapon is None:
        weapons = [
            item for name, item in ITEM_CATALOG.items()
            if isinstance(item, Weapon) and name.casefold() in equipment_text
        ]
        weapon = max(weapons, key=lambda item: len(item.name)) if weapons else default_weapon_for_class(char_class)
    weapon = weapon.model_copy()
    add_item(inventory, weapon)
    equip_item(inventory, weapon.name, EquipmentSlot.MAIN_HAND)
    # Display the Russian name in VK messages; the inventory object is shared.
    weapon.name = _WEAPON_NAME_RU.get(weapon.name, weapon.name)

    spellcaster = create_spellcaster_state(char_class, level)
    spellcaster = _apply_imported_spell_state(spellcaster, data, state)
    spellcaster = _apply_custom_sheet_spells(spellcaster, data)
    return char, inventory, spellcaster, weapon.name


def _service_session(peer_id: int):
    from app.realm_service import get_service

    service = get_service()
    session = service._load_or_create_session(int(peer_id))
    return service, session


def _load_party_into_session(
    peer_id: int,
    session,
    *,
    user_ids: set[int] | None = None,
    db_factory=None,
) -> tuple[list[dict[str, Any]], dict[int, int]]:
    party_members = party.get_party(peer_id)
    if not party_members:
        raise ValueError(
            "В партии нет игроков с выбранными персонажами. Каждый участник должен "
            "загрузить PDF, подтвердить его и выполнить /персонаж выбрать ID."
        )
    members = (
        [member for member in party_members if int(member["user_id"]) in user_ids]
        if user_ids is not None
        else party_members
    )
    if not members:
        raise ValueError(
            "Для начала боя выбери персонажа командой /персонаж выбрать ID."
        )
    duplicate_names: set[str] = set()
    seen: set[str] = set()
    for member in members:
        key = member["name"].casefold()
        if key in seen:
            duplicate_names.add(key)
        seen.add(key)
    if duplicate_names:
        raise ValueError("У персонажей в партии должны быть разные имена.")
    session.characters = {}
    session.inventories = {}
    session.spellcasters = {}
    character_ids: dict[int, int] = {}
    weapon_notes = []
    for member in members:
        char, inventory, spellcaster, weapon_name = _build_player_character(member)
        user_id = int(member["user_id"])
        session.characters[user_id] = char
        session.inventories[user_id] = inventory
        session.spellcasters[user_id] = spellcaster
        character_ids[user_id] = int(member["id"])
        weapon_notes.append(f"{char.name}: {weapon_name}")
    session.vk_character_ids = character_ids

    # Scene pickups and other realm items are persisted in PlayerCharacterRow,
    # not the VK character-sheet table. Restore that campaign inventory after
    # constructing the baseline inventory from the sheet, or a session reload
    # makes a successfully picked-up item disappear from play.
    if db_factory is not None:
        db = db_factory()
        try:
            from db.models import PlayerCharacterRow
            from sqlalchemy import select

            campaign_id = str(session.campaign.id)
            for member in members:
                user_id = int(member["user_id"])
                row = db.execute(
                    select(PlayerCharacterRow).where(
                        PlayerCharacterRow.discord_user_id == user_id,
                        PlayerCharacterRow.campaign_id == campaign_id,
                    )
                ).scalar_one_or_none()
                if row is None or not row.inventory_json:
                    continue
                try:
                    session.inventories[user_id] = Inventory.model_validate_json(
                        row.inventory_json
                    )
                except Exception:
                    logger.warning(
                        "Could not restore campaign inventory user=%s campaign=%s",
                        user_id,
                        campaign_id,
                        exc_info=True,
                    )
        finally:
            db.close()
    return members, character_ids


def _normalise_npc_reference(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").casefold().replace("ё", "е")).strip()


def _resolve_available_npc(npcs, requested_name: str):
    """Resolve an NPC by exact name/alias, then by a unique partial name."""
    requested = _normalise_npc_reference(requested_name)
    if not requested:
        return None

    candidates = []
    for npc in npcs:
        names = [npc.name, *(getattr(npc, "aliases", None) or [])]
        normalised_names = {
            _normalise_npc_reference(name) for name in names if name
        }
        if requested in normalised_names:
            return npc
        if any(
            requested in name.split()
            or name.startswith(requested + " ")
            for name in normalised_names
        ):
            candidates.append(npc)

    unique = {npc.name.casefold(): npc for npc in candidates}
    if len(unique) == 1:
        return next(iter(unique.values()))
    if len(unique) > 1:
        names = "、".join(sorted(npc.name for npc in unique.values()))
        raise ValueError(
            f"Имя «{requested_name}» подходит нескольким NPC: {names}. "
            "Уточни имя противника."
        )
    return None


def _find_enemy_target(state: CombatState, target_name: str):
    query = str(target_name or "").strip().casefold()
    if not query:
        raise ValueError("Укажи имя противника.")
    enemies = [
        combatant for combatant in state.combatants
        if combatant.side == CombatSide.ENEMY and combatant.is_alive
    ]
    exact = [combatant for combatant in enemies if combatant.name.casefold() == query]
    if len(exact) == 1:
        return exact[0]
    partial = [combatant for combatant in enemies if query in combatant.name.casefold()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        names = ", ".join(combatant.name for combatant in partial)
        raise ValueError(f"Имя «{target_name}» подходит нескольким противникам: {names}. Уточни имя.")
    raise ValueError(f"Живой противник «{target_name}» не найден в этом бою.")


def _score_modifier(scores, code: str) -> int:
    raw = getattr(scores, code, None)
    if raw is None:
        try:
            raw = scores.get(code)  # type: ignore[attr-defined]
        except Exception:
            raw = 10
    try:
        return (int(raw) - 10) // 2
    except (TypeError, ValueError):
        return 0


def _has_named_skill(character, *names: str) -> bool:
    values = {
        str(value).casefold()
        for value in (getattr(character, "skill_proficiencies", None) or [])
    }
    return any(name.casefold() in values for name in names)


def _skill_bonus(character, ability_code: str, *skill_names: str) -> int:
    bonus = _score_modifier(character.ability_scores, ability_code)
    if _has_named_skill(character, *skill_names):
        bonus += int(getattr(character, "proficiency_bonus", 0) or 0)
    return bonus


def _athletics_bonus(character) -> int:
    return _skill_bonus(character, "STR", "athletics", "атлетика")


def _acrobatics_bonus(character) -> int:
    return _skill_bonus(character, "DEX", "acrobatics", "акробатика")


def _contested_defence(character) -> int:
    proficiency = int(getattr(character, "proficiency_bonus", 0) or 0)
    save_proficiencies = {
        str(value).casefold()
        for value in (getattr(character, "saving_throw_proficiencies", None) or [])
    }
    bonuses: list[int] = []
    for code, aliases in (("STR", {"str", "strength"}), ("DEX", {"dex", "dexterity"})):
        modifier = _score_modifier(character.ability_scores, code)
        bonuses.append(modifier)
        if save_proficiencies & aliases:
            bonuses.append(modifier + proficiency)
    if _has_named_skill(character, "athletics", "атлетика"):
        bonuses.append(_score_modifier(character.ability_scores, "STR") + proficiency)
    if _has_named_skill(character, "acrobatics", "акробатика"):
        bonuses.append(_score_modifier(character.ability_scores, "DEX") + proficiency)
    return max(bonuses) if bonuses else 0


def _infer_generic_combat_archetype(name: str) -> str | None:
    """Infer only well-known generic NPC roles for an explicit /бой command."""
    value = _normalise_npc_reference(name)
    role_patterns = (
        ("hobgoblin", r"\bхобгоблин\w*\b"),
        ("goblin", r"\bгоблин\w*\b"),
        ("kobold", r"\bкобольд\w*\b"),
        ("orc", r"\bорк\w*\b"),
        ("skeleton", r"\bскелет\w*\b"),
        ("zombie", r"\bзомби\b"),
        ("ghoul", r"\b(?:гул\w*|вурдалак\w*)\b"),
        ("wolf", r"\bволк\w*\b"),
        ("giant_rat", r"\bгигант\w*\s+крыс\w*|\bкрыс\w*\b"),
        ("giant_spider", r"\b(?:паук\w*|паучих\w*)\b"),
        ("bear", r"\bмедвед\w*\b"),
        ("bugbear", r"\b(?:багбир\w*|бугбир\w*)\b"),
        ("ogre", r"\bогр\w*\b"),
        ("troll", r"\bтролл\w*\b"),
        ("owlbear", r"\bсовомедвед\w*\b|\bсовмедвед\w*\b"),
        ("harpy", r"\bгарпи\w*\b"),
        ("dragon_wyrmling", r"\bдракончик\w*\b|\bдетеныш\w*\s+дракон\w*"),
        ("young_red_dragon", r"\bкрасн\w*\s+дракон\w*|\bмолод\w*\s+дракон\w*"),
        ("guard", r"\b(?:страж\w*|охран\w*|караул\w*|дозор\w*|часов\w*)\b"),
        ("soldier", r"\b(?:солдат\w*|воин\w*)\b"),
        ("bandit", r"\b(?:бандит\w*|разбойник\w*|грабител\w*)\b"),
        ("cultist", r"\bкультист\w*\b"),
        ("captain", r"\bкапитан\w*\b"),
        ("brute", r"\b(?:головорез\w*|громил\w*)\b"),
    )
    for archetype, pattern in role_patterns:
        if re.search(pattern, value):
            return archetype
    return None


def _materialize_explicit_combat_npc(service, session, name: str):
    """Persist a generic, combat-ready NPC named explicitly by the player.

    This is deliberately limited to recognizable generic roles. A proper
    name or unknown creature is never silently assigned guard statistics.
    """
    archetype = _infer_generic_combat_archetype(name)
    location = getattr(session, "current_location", None)
    if archetype is None or location is None:
        return None

    from bot.scene_hydration import _build_npc_by_context
    from db.repositories.location_repo import LocationRepository
    from db.repositories.npc_repo import NPCRepository

    db_session = service.db_factory()
    try:
        npc_repo = NPCRepository(db_session)
        location_repo = LocationRepository(db_session)

        # Avoid duplicating an NPC already persisted elsewhere in this campaign.
        persisted = next(
            (
                npc for npc in npc_repo.list_by_campaign(session.campaign.id)
                if _normalise_npc_reference(npc.name) == _normalise_npc_reference(name)
                or _normalise_npc_reference(name) in {
                    _normalise_npc_reference(alias)
                    for alias in (getattr(npc, "aliases", None) or [])
                }
            ),
            None,
        )
        if persisted is not None:
            if not persisted.is_alive:
                raise ValueError(
                    f"NPC «{persisted.name}» уже погиб. Повторно создать его нельзя."
                )
            if persisted.location_name != location.name:
                raise ValueError(
                    f"NPC «{persisted.name}» уже находится в другой локации "
                    f"«{persisted.location_name or 'неизвестно'}»."
                )
            npc = persisted
            if npc.name not in location.npcs_present:
                location.npcs_present.append(npc.name)
                location_repo.upsert(location, session.campaign.id)
                db_session.commit()
            session.npcs[npc.name] = npc
            return npc

        npc = _build_npc_by_context(
            name=name,
            location_name=location.name,
            arc=getattr(session, "story_arc", None),
            world_role_hint=archetype,
        )
        # An explicit request to start combat makes this requested opponent
        # hostile for the encounter, even when the archetype is usually neutral.
        npc.disposition = NPCDisposition.HOSTILE
        npc_repo.save(npc, session.campaign.id)
        if npc.name not in location.npcs_present:
            location.npcs_present.append(npc.name)
        location_repo.upsert(location, session.campaign.id)
        db_session.commit()
        session.npcs[npc.name] = npc
        return npc
    except Exception:
        db_session.rollback()
        raise
    finally:
        db_session.close()


def _build_companion_combatants(members: list[dict[str, Any]]) -> list[Combatant]:
    """Allied companions from active sheet creatures (Dice20 ``creatures``).

    Each active creature becomes a PLAYER-side combatant acting
    automatically (scripted brain) with a simple minion stat block built
    from its Dice20 profile (AC/HP/attack when present, sane defaults
    otherwise). Companions are not persisted into session.characters.
    """
    from engine.character import Ability as _Ability
    from engine.character import AbilityScores as _Scores
    from engine.character import Character as _Char
    from engine.character import CharacterClass as _Cls
    from engine.character import Race as _Race
    from engine.character import Size as _Size
    from engine.inventory import DamageType as _DT
    from engine.npc_stat_block import (
        BehaviorProfile as _BP,
        NPCAttack as _Atk,
        NPCStatBlock as _SB,
        NPCTier as _Tier,
    )

    companions: list[Combatant] = []
    used_names = {str(m.get("name") or "").casefold() for m in members}
    for member in members:
        data = member.get("data") or {}
        sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
        creatures = sheet.get("creatures") or data.get("creatures") or []
        try:
            owner_level = int(data.get("level") or 1)
        except (TypeError, ValueError):
            owner_level = 1
        for creature in creatures if isinstance(creatures, list) else []:
            if not isinstance(creature, dict) or not creature.get("active"):
                continue
            profile = creature.get("profile") if isinstance(creature.get("profile"), dict) else {}
            name = str(creature.get("name") or "Компаньон").strip()[:60]
            if not name:
                continue
            if name.casefold() in used_names:
                name = f"{name} ({member.get('name')})"[:60]
            used_names.add(name.casefold())

            def _int_value(source, key, default):
                try:
                    return int(source.get(key))
                except (TypeError, ValueError, AttributeError):
                    return default

            max_hp = max(1, _int_value(profile, "hp", 0) or _int_value(creature, "current_hp", 8) or 8)
            current_hp = _int_value(creature, "current_hp", max_hp)
            if current_hp <= 0:
                continue
            ac = _int_value(profile, "ac", 12)
            speed = _int_value(profile, "speed", 30)
            abilities_raw = profile.get("abilities") if isinstance(profile.get("abilities"), dict) else {}
            def _score(key, default):
                key_l = key.casefold()
                for k, v in abilities_raw.items():
                    if str(k).casefold() in (key_l, key):
                        try:
                            return int(v)
                        except (TypeError, ValueError):
                            pass
                return default

            scores = _Scores(
                STR=_score("STR", 14), DEX=_score("DEX", 12), CON=_score("CON", 12),
                INT=_score("INT", 8), WIS=_score("WIS", 12), CHA=_score("CHA", 8),
            )
            char = _Char(
                name=name,
                race=_Race.HUMAN,
                char_class=_Cls.FIGHTER,
                level=max(1, min(20, owner_level)),
                ability_scores=scores,
                hp=min(current_hp, max_hp),
                max_hp=max_hp,
                ac=ac,
                speed=max(0, speed),
                proficiency_bonus=2,
                saving_throw_proficiencies=(_Ability.STR, _Ability.CON),
                hit_die="1d8",
                size=_Size.SMALL if str(profile.get("size") or "").casefold().startswith("small") else _Size.MEDIUM,
            )
            damage_dice = str(profile.get("damage") or profile.get("attack_damage") or "1d6")
            damage_type_raw = str(profile.get("damage_type") or "Slashing")
            try:
                damage_type = _DT(damage_type_raw)
            except ValueError:
                damage_type = _DT.SLASHING
            stat_block = _SB(
                tier=_Tier.MINION,
                archetype="companion",
                attacks=[
                    _Atk(
                        name=str(profile.get("attack_name") or "Атака компаньона")[:60],
                        damage_dice=damage_dice,
                        damage_type=damage_type,
                        to_hit_bonus=_int_value(profile, "to_hit", 3),
                    )
                ],
                behavior_profile=_BP.AGGRESSIVE,
                armor_class=ac,
                hit_points=max_hp,
            )
            inventory = create_inventory()
            weapon_name = str(profile.get("weapon") or "")
            catalog_weapon = next(
                (item for item in ITEM_CATALOG.values()
                 if isinstance(item, Weapon) and item.name.casefold() == weapon_name.casefold()),
                None,
            )
            if catalog_weapon is None:
                catalog_weapon = ITEM_CATALOG.get("Shortsword")
            if isinstance(catalog_weapon, Weapon):
                add_item(inventory, catalog_weapon)
                equip_item(inventory, catalog_weapon.name, EquipmentSlot.MAIN_HAND)
            dex_mod = (scores.DEX - 10) // 2
            companions.append(
                Combatant(
                    name=name,
                    side=CombatSide.PLAYER,
                    character=char,
                    inventory=inventory,
                    stat_block=stat_block,
                    companion=True,
                    initiative=random.randint(1, 20) + dex_mod,
                    vk_user_id=int(member["user_id"]) if member.get("user_id") is not None else None,
                    character_id=int(member["id"]) if member.get("id") is not None else None,
                )
            )
    return companions



def start_combat(
    peer_id: int,
    enemy_names: list[str] | None = None,
    *,
    user_id: int | None = None,
) -> str:
    service, session = _service_session(peer_id)
    if session.combat_state is not None and session.combat_state.is_active:
        raise ValueError("Бой уже идёт. Используй /бой статус.")
    party_members = party.get_party(peer_id)
    if not party_members:
        raise ValueError(
            "В партии нет игроков с выбранными персонажами. Каждый участник должен "
            "загрузить PDF, подтвердить его и выполнить /персонаж выбрать ID."
        )
    # Only the player who opens the encounter joins automatically. Everyone
    # else can opt in from the combat keyboard and rolls initiative then.
    starter_id = (
        int(user_id)
        if user_id is not None
        else int(party_members[0]["user_id"])
    )
    members, _ = _load_party_into_session(
        peer_id, session, user_ids={starter_id}, db_factory=service.db_factory
    )

    available_npcs = [
        npc for npc in session.npcs.values()
        if hasattr(npc, "name") and getattr(npc, "is_alive", True)
    ]
    peaceful_targets: list[str] = []
    if enemy_names:
        resolved = []
        for requested in enemy_names:
            npc = _resolve_available_npc(available_npcs, requested)
            if npc is None:
                npc = _materialize_explicit_combat_npc(service, session, requested)
            if npc is None:
                raise ValueError(
                    f"В текущем мире не найден противник «{requested}». "
                    "Для стандартного противника укажи тип (например, стражник, гоблин, орк или скелет); "
                    "для уникального NPC сначала введи его в сцену."
                )
            available_npcs.append(npc)
            resolved.append(npc.name)
            # An existing peaceful NPC forced into a fight by the player is
            # not a fair "enemy": flag it so killing them counts as murder.
            if getattr(npc, "disposition", None) not in (
                NPCDisposition.HOSTILE, NPCDisposition.UNFRIENDLY,
            ):
                peaceful_targets.append(npc.name)
        enemy_names = list(dict.fromkeys(resolved))
    else:
        enemy_names = [
            npc.name for npc in session.npcs.values()
            if getattr(npc, "is_alive", True)
            and getattr(npc, "disposition", None) == NPCDisposition.HOSTILE
        ]
    if not enemy_names:
        raise ValueError("Не нашёл противников. Укажи имена: /бой начать Гоблин, Орк.")

    trigger = CombatTrigger(
        kind=CombatTriggerKind.SCRIPTED_BEAT,
        aggressor_name=members[0]["name"],
        enemy_names=enemy_names,
        surprise_side=InitiativeSide.BOTH_READY,
        narrative_hint="Бот-мастер начинает бой.",
    )
    built = enter_combat(session, trigger)
    session.combat_state = engine_start_combat(built.combatants, trigger)
    companions = _build_companion_combatants(members)
    if companions:
        session.combat_state.combatants.extend(companions)
        session.combat_state.combatants.sort(key=lambda c: c.initiative, reverse=True)
        session.combat_state.current_turn_index = 0
    session.combat_state.is_active = True
    member_by_name = {member["name"].casefold(): member for member in members}
    for combatant in session.combat_state.combatants:
        if combatant.side != CombatSide.PLAYER:
            continue
        member = member_by_name.get(combatant.name.casefold())
        if member is not None:
            combatant.vk_user_id = int(member["user_id"])
            combatant.character_id = int(member["id"])
            # Flying races (fairy, aarakocra, ...) fly in grid/zone combat.
            try:
                from engine.combat import get_feature_effects as _gfe

                combatant.flying = bool(_gfe(combatant.character, "flight"))
            except Exception:
                combatant.flying = False
            try:
                _gs = characters.get_game_state({"data": member.get("data") or {}})
                _exhaustion = int(_gs.get("exhaustion") or 0)
            except Exception:
                _exhaustion = 0
            if _exhaustion > 0:
                combatant.conditions.append(
                    ActiveCondition(
                        condition_type=ConditionType.EXHAUSTION,
                        source="sheet",
                        exhaustion_level=min(6, _exhaustion),
                    )
                )
    _clear_pending(peer_id)
    zones = list(getattr(session.current_location, "combat_zones", []) or [])
    if zones:
        player_zone = zones[0].name
        enemy_zone = zones[-1].name
        for combatant in session.combat_state.combatants:
            combatant.current_zone = (
                player_zone if combatant.side == CombatSide.PLAYER else enemy_zone
            )
    _persist(service, session, peer_id)
    # If an enemy won initiative, run its turns right away. Otherwise the
    # first player command would be rejected as "not your turn" and the
    # combat would soft-lock with nobody able to advance it.
    npc_messages = _run_npc_turns(session)
    npc_messages += _drain_combat_messages(session.combat_state)
    reaction_note = _open_reaction_from_state(peer_id, session, session.combat_state)
    if reaction_note:
        npc_messages.append(reaction_note)
    if npc_messages:
        _persist(service, session, peer_id)
    if not session.combat_state.is_active:
        npc_messages.append(_finalize_if_needed(service, session, peer_id))
    weapon_line = "\n".join(f"• {x}" for x in _weapon_summary(session))
    npc_block = ("\n" + "\n".join(npc_messages)) if npc_messages else ""
    warning = ""
    if peaceful_targets:
        warning = (
            "⚠️ Внимание: "
            + ", ".join(f"«{name}»" for name in dict.fromkeys(peaceful_targets))
            + " — мирн(ые) жител(ь/и), не противник(и). "
            "Их убийство — это убийство: свидетели озлобятся, "
            "а стража начнёт розыск.\n\n"
        )
    return (
        warning
        + "⚔️ БОЙ НАЧАЛСЯ!\n"
        + _initiative_text(session.combat_state, peer_id)
        + npc_block
        + "\nОружие персонажей:\n"
        + weapon_line
        + "\n\nОстальные игроки могут нажать «⚔️ Присоединиться к бою» — "
        "для них будет брошена инициатива."
        + "\nИгрок текущего хода объявляет действие: /бой атака ИМЯ_ПРОТИВНИКА"
    )


def _weapon_summary(session) -> list[str]:
    result = []
    for user_id, char in session.characters.items():
        inv = session.inventories.get(user_id)
        weapon = inv.equipped.get(EquipmentSlot.MAIN_HAND) if inv else None
        result.append(f"{char.name}: {weapon.name if isinstance(weapon, Weapon) else 'без оружия'}")
    return result


def _initiative_text(state: CombatState, peer_id: int) -> str:
    lines = [f"Раунд {state.round_number}. Очередь инициативы:"]
    if state.combatants and 0 <= state.current_turn_index < len(state.combatants):
        current = state.combatants[state.current_turn_index]
        pending = None
        try:
            pending = _get_pending(peer_id)
        except Exception:
            pending = None
        if pending:
            stage = str(pending[1])
            if "damage" in stage:
                expected = "бросок урона: /бросок урон СУММА"
            elif "spell" in stage:
                expected = "бросок заклинания по подсказке бота (/бросок атака N или /бросок урон N)"
            else:
                expected = "бросок атаки: /бросок атака N"
            lines.append(f"Сейчас ход: {current.name}. Ожидается: {expected}.")
        elif current.side == CombatSide.PLAYER:
            dying = [
                item.name for item in state.combatants
                if item.side == CombatSide.PLAYER
                and item.is_alive
                and item.character.hp <= 0
                and getattr(item, "death_saves", None) is not None
                and item.death_saves.successes < 3
                and item.name != current.name
            ]
            urgent = (
                f" СРОЧНО: {', '.join(dying)} умирает — "
                f"/бой стабилизировать {dying[0]}."
                if dying else ""
            )
            lines.append(
                f"Сейчас ход: {current.name} (игрок). Ожидается действие: "
                "/бой атака ИМЯ, /бой заклинание ..., /бой защита, /бой отход, "
                "/бой помощь ИМЯ, /бой захват/толчок ИМЯ или /бой пропустить. "
                "Все команды: /бой помощь." + urgent
            )
        else:
            lines.append(f"Сейчас ход противника: {current.name}.")
    owner_by_name = {
        item["name"].casefold(): item["user_id"]
        for item in party.get_party(peer_id)
    }
    for index, combatant in enumerate(state.combatants):
        marker = "▶" if index == state.current_turn_index else " "
        side = "игрок" if combatant.side == CombatSide.PLAYER else "противник"
        owner = (
            combatant.vk_user_id
            if combatant.vk_user_id is not None
            else owner_by_name.get(combatant.name.casefold())
        )
        owner_label = f" — VK ID {owner}" if owner is not None else ""
        death_saves = getattr(combatant, "death_saves", None)
        death_saves_text = ""
        if (
            combatant.side == CombatSide.PLAYER
            and combatant.character.hp <= 0
            and death_saves is not None
        ):
            if death_saves.successes >= 3:
                death_saves_text = " • 🩹 стабилизирован (без сознания)"
            else:
                # Умирающему можно помочь: партия должна видеть и счёт
                # спасбросков, и то, как именно вмешаться.
                death_saves_text = (
                    f" • ☠️ УМИРАЕТ, спасброски смерти: успехи "
                    f"{death_saves.successes}, промахи {death_saves.failures} — "
                    f"/бой стабилизировать {combatant.name}"
                )
        grid_text = ""
        if getattr(combatant, "grid_x", None) is not None and getattr(combatant, "grid_y", None) is not None:
            grid_text = f" • клетка [{combatant.grid_x},{combatant.grid_y}]"
        if getattr(combatant, "flying", False):
            grid_text += " • 🪽 в полёте"
        lines.append(
            f"{marker} {index + 1}. {combatant.name} ({side}) — "
            f"инициатива {combatant.initiative}, ХП {combatant.character.hp}/"
            f"{combatant.character.max_hp}, КЗ {combatant.character.ac}{grid_text}{death_saves_text}{owner_label}"
        )
    return "\n".join(lines)


def _persist(service, session, peer_id: int) -> None:
    _sync_player_hp(peer_id, session)
    _journal_pending_combat_events(session)
    persist_session(service.db_factory, session)


def _journal_pending_combat_events(session) -> None:
    """Append new mechanical events to the campaign's durable story bible."""
    state = getattr(session, "combat_state", None)
    journal = getattr(session, "story_bible", None)
    if state is None or journal is None or not hasattr(journal, "log_event"):
        return
    while state.journaled_event_count < len(state.mechanical_events):
        event = state.mechanical_events[state.journaled_event_count]
        try:
            journal.log_event(event, turn_number=state.round_number)
        except Exception:
            logger.exception("Could not append combat event to campaign journal")
            return
        state.journaled_event_count += 1


def _sync_companion_hp(combatant) -> None:
    """Write a companion's post-combat HP back into its owner's sheet.

    The creature lives in the Dice20 sheet (``creatures[].current_hp``),
    not in campaign overlay state, so this updates the character row
    directly (mirroring how Dice20 tracks creature HP)."""
    user_id = getattr(combatant, "vk_user_id", None)
    character_id = getattr(combatant, "character_id", None)
    if user_id is None or character_id is None:
        return
    hp_now = max(0, int(combatant.character.hp))
    combatant_name = combatant.name.casefold()

    def mutate(data: dict[str, Any]) -> None:
        sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
        creatures = sheet.get("creatures") or data.get("creatures") or []
        for creature in creatures if isinstance(creatures, list) else []:
            if not isinstance(creature, dict):
                continue
            creature_name = str(creature.get("name") or "").casefold()
            # Builder may suffix the combatant name with the owner on a
            # name collision ("Волк (Лириэль)").
            if creature_name == combatant_name or combatant_name.startswith(creature_name + " ("):
                creature["current_hp"] = hp_now

    try:
        characters.update_character_data(int(user_id), int(character_id), mutate)
    except Exception:
        logger.exception("Failed to sync companion HP for %s", combatant.name)


def _sync_player_hp(peer_id: int, session) -> None:
    """Persist combat state by stable character identity into its owning campaign."""
    state = session.combat_state
    if state is None:
        return

    # Legacy encounters can still sync when a display name maps to one member.
    legacy_by_name: dict[str, list[dict[str, Any]]] = {}
    for member in party.get_party(peer_id):
        legacy_by_name.setdefault(member["name"].casefold(), []).append(member)

    campaign_id = str(getattr(getattr(session, "campaign", None), "id", "") or "")
    for combatant in state.combatants:
        if combatant.side != CombatSide.PLAYER:
            continue
        if getattr(combatant, "companion", False):
            _sync_companion_hp(combatant)
            continue
        user_id = getattr(combatant, "vk_user_id", None)
        character_id = getattr(combatant, "character_id", None)
        if user_id is None or character_id is None:
            matches = legacy_by_name.get(combatant.name.casefold(), [])
            if len(matches) != 1:
                logger.warning(
                    "Skipping ambiguous legacy combatant sync: campaign=%s name=%s matches=%s",
                    campaign_id, combatant.name, len(matches),
                )
                continue
            user_id, character_id = int(matches[0]["user_id"]), int(matches[0]["id"])

        spellcaster = getattr(combatant, "spellcaster", None)

        def mutate(
            game_state: dict[str, Any],
            current=combatant.character.hp,
            maximum=combatant.character.max_hp,
            temporary=combatant.character.temporary_hp,
            spell_state=spellcaster,
            character=combatant.character,
            resources=dict(getattr(combatant, "class_resources_used", {}) or {}),
            effective_maximum=effective_max_hp(combatant),
            exhaustion=exhaustion_level(getattr(combatant, "conditions", []) or []),
            death_saves=getattr(combatant, "death_saves", None),
        ) -> None:
            game_state["current_hp"] = max(0, min(int(current), int(effective_maximum)))
            game_state["max_hp"] = int(maximum)
            game_state["exhaustion"] = int(exhaustion)
            game_state["temporary_hp"] = max(0, int(temporary))
            game_state.pop("temp_hp", None)
            if death_saves is not None:
                game_state["death_saves"] = {
                    "successes": max(0, int(death_saves.successes)),
                    "failures": max(0, int(death_saves.failures)),
                }
            if resources:
                game_state["class_resources"] = resources
            game_state["experience"] = max(0, int(getattr(character, "xp", 0) or 0))
            game_state["level"] = int(getattr(character, "level", 1) or 1)
            if spell_state is not None:
                game_state["spells_known"] = list(spell_state.spells_known)
                game_state["spell_slots"] = [
                    int(spell_state.spell_slots_max.get(level, 0))
                    for level in range(1, 10)
                ]
                game_state["used_slots"] = [
                    max(
                        0,
                        int(spell_state.spell_slots_max.get(level, 0))
                        - int(spell_state.spell_slots_remaining.get(level, 0)),
                    )
                    for level in range(1, 10)
                ]

        if campaign_id:
            characters.update_campaign_character_state(
                peer_id,
                int(user_id),
                int(character_id),
                mutate,
                campaign_id_override=campaign_id,
            )
        elif characters.has_campaign_binding(peer_id):
            # Compatibility for older sessions that have a peer binding but
            # predate the campaign reference on the in-memory session object.
            characters.update_campaign_character_state(
                peer_id, int(user_id), int(character_id), mutate
            )
        else:
            def mutate_legacy(data):
                data["game_state"] = dict(data.get("game_state") or {})
                mutate(data["game_state"])
                data["experience"] = max(0, int(getattr(combatant.character, "xp", 0) or 0))
                data["level"] = max(1, int(getattr(combatant.character, "level", 1) or 1))
            characters.update_character_data(int(user_id), int(character_id), mutate_legacy)


def _combat_state(peer_id: int):
    service, session = _service_session(peer_id)
    state = session.combat_state
    if state is None or not state.is_active:
        raise ValueError("Сейчас боя нет. Попроси бота начать его: /бой начать ИМЯ_NPC.")
    return service, session, state


def _current_player_id(peer_id: int, state: CombatState) -> int | None:
    current = get_current_combatant(state)
    if current.side != CombatSide.PLAYER:
        return None
    stable_owner = getattr(current, "vk_user_id", None)
    if stable_owner is not None:
        return int(stable_owner)

    # Compatibility for older persisted combats without stable owner IDs.
    matches = [
        member for member in party.get_party(peer_id)
        if member["name"].casefold() == current.name.casefold()
    ]
    return int(matches[0]["user_id"]) if len(matches) == 1 else None


def _require_current_player(peer_id: int, user_id: int, state: CombatState):
    current = get_current_combatant(state)
    owner = _current_player_id(peer_id, state)
    if current.side != CombatSide.PLAYER or owner != int(user_id):
        raise ValueError(f"Сейчас ход персонажа «{current.name}».")
    return current





_SPELL_NAME_ALIASES = {
    "огненный снаряд": "Fire Bolt",
    "мистический выстрел": "Eldritch Blast",
    "ледяное прикосновение": "Chill Touch",
    "осколок разума": "Mind Sliver",
    "ведьмин болт": "Witch Bolt",
    "хаотический снаряд": "Chaos Bolt",
    "диссонирующий шёпот": "Dissonant Whispers",
    "лунный луч": "Moonbeam",
    "паутина": "Web",
    "огненная сфера": "Flaming Sphere",
    "стражи духов": "Spirit Guardians",
    "массовое лечащее слово": "Mass Healing Word",
    "ледяная буря": "Ice Storm",
    "стена огня": "Wall of Fire",
    "конус холода": "Cone of Cold",
    "цепная молния": "Chain Lightning",
    "исцеление": "Heal",
    "огненный шар": "Fireball",
    "молния": "Lightning Bolt",
    "разрушение": "Shatter",
    "священное пламя": "Sacred Flame",
    "луч холода": "Ray of Frost",
    "свет": "Light",
    "наставление": "Guidance",
    "волшебная стрела": "Magic Missile",
    "щит": "Shield",
    "лечение ран": "Cure Wounds",
    "лечащее слово": "Healing Word",
    "горящие руки": "Burning Hands",
    "громовая волна": "Thunderwave",
    "метка охотника": "Hunter's Mark",
    "благословение": "Bless",
    "палящий луч": "Scorching Ray",
    "удержание личности": "Hold Person",
    "туманный шаг": "Misty Step",
    "духовное оружие": "Spiritual Weapon",
    "контрзаклинание": "Counterspell",
    "возрождение": "Revivify",
}


def _canonical_spell_name(name: str) -> str | None:
    normalized = re.sub(r"\s+", " ", str(name or "").casefold().replace("ё", "е")).strip()
    if not normalized:
        return None
    if normalized in _SPELL_NAME_ALIASES:
        return _SPELL_NAME_ALIASES[normalized]
    for spell_name in SPELL_CATALOG:
        if normalized == spell_name.casefold():
            return spell_name
    return None


_SAVE_ABILITY_RU = {
    "strength": "STR", "сила": "STR", "силы": "STR",
    "dexterity": "DEX", "ловкость": "DEX", "ловкости": "DEX",
    "constitution": "CON", "телосложение": "CON", "выносливость": "CON",
    "intelligence": "INT", "интеллект": "INT", "интеллекта": "INT",
    "wisdom": "WIS", "мудрость": "WIS", "мудрости": "WIS",
    "charisma": "CHA", "харизма": "CHA", "харизмы": "CHA",
}


def _find_custom_spell(caster, name: str):
    """Sheet-synthesized spell of this caster by (case-insensitive) name."""
    custom = getattr(getattr(caster, "spellcaster", None), "custom_spells", None) or {}
    wanted = str(name or "").strip().casefold()
    for spell in custom.values():
        if spell.name.casefold() == wanted:
            return spell
    return None


def _custom_spell_from_detail(detail: dict[str, Any]) -> Spell | None:
    """Build an engine Spell from a structured imported-sheet spell entry."""
    name = str(detail.get("name") or "").strip()
    if not name or name in SPELL_CATALOG:
        return None

    def _dice_field(*keys: str) -> str | None:
        for key in keys:
            text = str(detail.get(key) or "").strip().replace(" ", "")
            if re.fullmatch(r"\d+d\d+([+-]\d+)?", text):
                return text
        return None

    damage_dice = _dice_field("damage_dice", "damageDice", "damage", "dice")
    healing_dice = _dice_field("healing_dice", "healingDice", "healing")
    if not damage_dice and not healing_dice:
        return None
    try:
        level = max(0, min(9, int(detail.get("level") or 1)))
    except (TypeError, ValueError):
        level = 1
    damage_type = None
    type_text = str(detail.get("damage_type") or detail.get("damageType") or "").strip()
    if type_text:
        damage_type = _RUSSIAN_DAMAGE_TYPES.get(type_text.casefold())
        if damage_type is None:
            try:
                damage_type = DamageType(type_text.casefold())
            except ValueError:
                damage_type = None
    saving_throw = None
    save_text = _SAVE_ABILITY_RU.get(str(detail.get("saving_throw") or detail.get("save") or "").strip().casefold())
    if save_text:
        from engine.character import Ability as _Ability

        saving_throw = _Ability(save_text)
    spell_range = SpellRange.FEET_60
    range_raw = detail.get("spell_range", detail.get("range"))
    try:
        range_ft = int(range_raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        range_ft = 60
    for candidate in SpellRange:
        match = re.search(r"\d+", candidate.value)
        if match and int(match.group(0)) == range_ft:
            spell_range = candidate
            break
    return Spell(
        name=name[:80],
        level=level,
        school=SpellSchool.EVOCATION,
        casting_time=CastingTime.ACTION,
        spell_range=spell_range,
        damage_dice=damage_dice,
        damage_type=damage_type,
        healing_dice=healing_dice,
        saving_throw=saving_throw,
        requires_attack_roll=bool(damage_dice and saving_throw is None and not healing_dice),
        ritual=bool(detail.get("ritual")),
        description=str(detail.get("description") or "Своё заклинание из листа персонажа.")[:500],
    )


def _apply_custom_sheet_spells(spellcaster, data: dict[str, Any]):
    """Synthesize homebrew spells from structured entries in the sheet.

    Sources, in order: ``dice20_sheet.spell_details`` (Dice20 normalize),
    dict entries inside ``data['spells']``. Name-only spells stay listed
    as not-yet-connected, exactly as before.
    """
    if spellcaster is None:
        return None
    sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
    details: list[Any] = []
    for source in (sheet.get("spell_details") or [], data.get("spell_details") or []):
        if isinstance(source, list):
            details.extend(source)
    raw_spells = data.get("spells")
    if isinstance(raw_spells, list):
        details.extend(entry for entry in raw_spells if isinstance(entry, dict))
    custom: dict[str, Spell] = dict(getattr(spellcaster, "custom_spells", {}) or {})
    for detail in details:
        if not isinstance(detail, dict):
            continue
        spell = _custom_spell_from_detail(detail)
        if spell is not None:
            custom[spell.name] = spell
    spellcaster.custom_spells = custom
    return spellcaster


def _spell_is_supported_in_vk(spell) -> bool:
    # Single-target spells plus zone-based area spells (Stage 9).
    if getattr(spell, "area_radius_ft", None):
        return bool(spell.damage_dice or spell.healing_dice)
    if spell.name in {"Dispel Magic", "Remove Curse"}:
        return True
    if spell.requires_attack_roll:
        return bool(spell.damage_dice)
    if spell.damage_dice and spell.saving_throw is None and spell.name != "Magic Missile":
        return False
    return bool(spell.damage_dice or spell.healing_dice or spell.condition_applied)


def list_known_combat_spells(peer_id: int, user_id: int) -> str:
    _, _, state = _combat_state(peer_id)
    caster = _require_current_player(peer_id, user_id, state)
    if caster.spellcaster is None:
        raise ValueError(f"{caster.name} не может накладывать заклинания.")
    known = []
    for raw_name in caster.spellcaster.spells_known:
        canonical = _canonical_spell_name(raw_name)
        spell = SPELL_CATALOG.get(canonical) if canonical else None
        if spell is None:
            spell = _find_custom_spell(caster, raw_name)
        if spell is None:
            known.append(f"• {raw_name} — пока нет в каталоге движка")
            continue
        if not _spell_is_supported_in_vk(spell):
            known.append(f"• {spell.name} — механика ещё не подключена")
            continue
        if spell.level == 0:
            availability = "заговор"
        else:
            slots = [
                f"{level} ур.: {count}"
                for level, count in sorted(caster.spellcaster.spell_slots_remaining.items())
                if level >= spell.level and count > 0
            ]
            availability = ", ".join(slots) if slots else "нет ячеек"
        known.append(f"• {spell.name} (ур. {spell.level}; {availability})")
    if not known:
        return f"У {caster.name} не распознаны известные заклинания в листе персонажа."
    return "✨ Заклинания " + caster.name + ":\n" + "\n".join(known)


def _validate_spell_range(caster, target, spell, location) -> None:
    """Validate spell range against the location's abstract zone graph.

    Each adjacent zone represents 15 feet, matching the combat movement model.
    Zone-less encounters retain their existing narrative range handling.
    """
    if spell.spell_range == SpellRange.SELF or location is None:
        return
    if not location.has_combat_zones():
        return
    if caster.current_zone is None or target.current_zone is None:
        raise ValueError("Невозможно проверить дальность: у участника не назначена боевая зона.")
    if spell.spell_range == SpellRange.TOUCH:
        max_range = 5
    else:
        match = re.search(r"\d+", spell.spell_range.value)
        max_range = int(match.group(0)) if match else 0
    distances = {caster.current_zone: 0}
    queue = deque([caster.current_zone])
    while queue:
        zone_name = queue.popleft()
        distance = distances[zone_name]
        if zone_name == target.current_zone:
            if distance <= max_range:
                return
            break
        zone = location.get_zone(zone_name)
        if zone is None:
            continue
        for adjacent in zone.adjacent_zone_names:
            next_distance = distance + 15
            if next_distance <= max_range and adjacent not in distances:
                distances[adjacent] = next_distance
                queue.append(adjacent)
    raise ValueError(
        f"Цель вне дальности «{spell.name}» ({spell.spell_range.value})."
    )


def _area_spell_targets(state, caster, primary_target, spell) -> list:
    """Combatants caught by an area spell in the VK zone model.

    Self-centered areas (cone/wave around the caster) use the caster's
    zone; pointed areas use the primary target's zone. Zone-less fights
    fall back to all enemies (damage) or all allies (healing).
    """
    healing = spell.healing_dice is not None
    if spell.spell_range == SpellRange.SELF:
        zone = caster.current_zone
    else:
        zone = primary_target.current_zone
    targets = []
    for combatant in state.combatants:
        if combatant is caster and spell.spell_range == SpellRange.SELF:
            continue
        # Sculpt Spells (Evoker): the caster shapes the area around themself.
        if combatant is caster and has_feature(caster.character, "Sculpt Spells"):
            continue
        if not combatant.is_alive and not (healing and combatant.character.hp == 0):
            continue
        if zone is not None:
            if combatant.current_zone != zone:
                continue
        elif healing:
            if combatant.side != caster.side:
                continue
        elif combatant.side == caster.side:
            continue
        targets.append(combatant)
    return targets


def cast_combat_spell(
    peer_id: int,
    user_id: int,
    spell_name: str,
    target_name: str | None = None,
    slot_level: int | None = None,
    ritual: bool = False,
) -> str:
    service, session, state = _combat_state(peer_id)
    caster = _require_current_player(peer_id, user_id, state)
    _require_action_capable(caster)
    if caster.spellcaster is None:
        raise ValueError(f"{caster.name} не является заклинателем.")
    if getattr(caster, "raging", False):
        raise ValueError("В ярости нельзя накладывать заклинания.")
    pending = _get_pending(peer_id)
    if pending is not None and not _pending_matches(peer_id, pending, session, state):
        pending = None
    if pending is not None:
        raise ValueError("Сначала заверши ожидаемый бросок атаки или урона.")
    canonical = _canonical_spell_name(spell_name)
    spell = SPELL_CATALOG.get(canonical) if canonical else None
    if spell is None:
        spell = _find_custom_spell(caster, spell_name)
    if spell is None:
        raise ValueError(
            f"Заклинание «{spell_name}» не найдено в каталоге. "
            "Посмотри доступные: /бой заклинания."
        )
    if ritual:
        if not spell.ritual:
            raise ValueError(f"«{spell.name}» нельзя сотворить ритуально.")
        raise ValueError(
            "Ритуальный каст занимает 10 минут и недоступен во время боя: "
            "потрать ячейку обычным способом или сотвори ритуал вне боя."
        )
    if not _spell_is_supported_in_vk(spell):
        raise ValueError(
            f"«{spell.name}» пока не подключено к боевым правилам VK "
            "(нужна отдельная механика области, атаки или эффекта)."
        )
    if not can_cast_spell(caster.spellcaster, spell):
        raise ValueError(
            f"{caster.name} не знает «{spell.name}» или не имеет подходящей ячейки."
        )
    if spell.level > 0:
        if slot_level is None:
            available_levels = [
                level for level, count in sorted(caster.spellcaster.spell_slots_remaining.items())
                if level >= spell.level and count > 0
            ]
            if not available_levels:
                raise ValueError(f"Нет ячеек для «{spell.name}».")
            slot_level = available_levels[0]
        if slot_level < spell.level or caster.spellcaster.spell_slots_remaining.get(slot_level, 0) <= 0:
            raise ValueError(f"Нет доступной ячейки {slot_level} уровня для «{spell.name}».")
    if spell.casting_time == CastingTime.ACTION:
        if caster.action_budget.action_used:
            raise ValueError("Действие уже потрачено в этом ходу.")
    elif spell.casting_time == CastingTime.BONUS_ACTION:
        if caster.action_budget.bonus_action_used:
            raise ValueError("Бонусное действие уже потрачено в этом ходу.")
    elif spell.casting_time == CastingTime.REACTION:
        raise ValueError("Реактивные заклинания пока недоступны: движок ещё не передаёт триггер реакции.")
    else:
        raise ValueError("Заклинания с временем накладывания от 1 минуты нельзя применять в бою.")

    if spell.spell_range == SpellRange.SELF:
        target = caster
    elif target_name:
        target = next(
            (
                item for item in state.combatants
                if item.name.casefold() == target_name.casefold()
                and (
                    item.is_alive
                    or (
                        spell.healing_dice is not None
                        and item.side == CombatSide.PLAYER
                        and item.character.hp == 0
                    )
                )
            ),
            None,
        )
        if target is None:
            raise ValueError(f"Цель «{target_name}» не найдена среди участников боя.")
    else:
        raise ValueError(f"Для «{spell.name}» укажи цель: /бой заклинание {spell.name}|ИМЯ.")

    _validate_spell_range(caster, target, spell, getattr(session, "current_location", None))

    if spell.requires_attack_roll:
        consume_material_component(caster, spell)
        cast_spell(caster.spellcaster, spell, slot_level)
        if spell.casting_time == CastingTime.ACTION:
            consume_action(caster)
        else:
            consume_bonus_action(caster)
        damage_expr = (
            get_cantrip_damage_dice(spell, caster.character.level)
            if spell.level == 0 else spell.damage_dice
        )
        _set_pending(
            peer_id,
            user_id,
            "spell_attack",
            {
                "attacker": caster.name,
                "target": target.name,
                "spell_name": spell.name,
                "weapon": spell.name,
                "slot_level": slot_level,
                "damage_expr": damage_expr,
                "needs_two_rolls": _spell_attack_needs_two_rolls(
                    caster, target, location=getattr(session, "current_location", None)
                ),
            },
            campaign_id=str(session.campaign.id),
            combat_id=str(state.combat_id),
        )
        dice_hint = "два d20 (преимущество/помеха)" if _spell_attack_needs_two_rolls(caster, target, location=getattr(session, "current_location", None)) else "один d20"
        return (
            f"✨ {caster.name} накладывает «{spell.name}» на {target.name}. "
            f"Брось {dice_hint} для атаки заклинанием и отправь: /бросок атака 15"
        )

    if spell.casting_time == CastingTime.ACTION:
        consume_action(caster)
    else:
        consume_bonus_action(caster)

    if getattr(spell, "area_radius_ft", None):
        targets = _area_spell_targets(state, caster, target, spell)
        if not targets:
            targets = [target]
        slots_before: dict | None = (
            dict(caster.spellcaster.spell_slots_remaining)
            if caster.spellcaster is not None else None
        )
        slots_after_first: dict | None = None
        lines: list[str] = []
        for idx, area_target in enumerate(targets):
            # resolve_spell spends the slot per target; restore the
            # pre-cast pool before every subsequent target so exactly one
            # slot is spent for the whole area (restored after the loop).
            if idx > 0 and slots_before is not None and caster.spellcaster is not None:
                caster.spellcaster.spell_slots_remaining = dict(slots_before)
            area_result = resolve_spell(caster, spell, area_target, slot_level, state)
            if idx == 0 and caster.spellcaster is not None:
                slots_after_first = dict(caster.spellcaster.spell_slots_remaining)
            record_combat_event(
                state,
                f"{caster.name} накладывает «{spell.name}» на {area_target.name}: "
                f"урон {area_result.damage}, лечение {area_result.healing}, "
                f"эффект {area_result.condition_applied or 'нет'}.",
            )
            if area_result.negated_by_counterspell:
                lines.append(f"«{spell.name}» развеяно контрзаклинанием {area_result.counterspelled_by}.")
                break
            lines.append(
                f"{area_target.name}: урон {area_result.damage}, лечение {area_result.healing}"
                + (f", состояние {area_result.condition_applied}" if area_result.condition_applied else "")
                + (f" (спасбросок: {'провален' if area_result.target_failed_save else 'успешен'})" if area_result.save_outcome is not None else "")
            )
        if caster.spellcaster is not None and slots_after_first is not None:
            caster.spellcaster.spell_slots_remaining = dict(slots_after_first)
        summary = f"✨ {caster.name} накладывает «{spell.name}» по площади ({len(targets)} целей):\n" + "\n".join("• " + line for line in lines)
        return _finish_player_turn(peer_id, service, session, summary)

    result = resolve_spell(caster, spell, target, slot_level, state)
    record_combat_event(
        state,
        f"{caster.name} накладывает «{spell.name}» на {target.name}: "
        f"урон {result.damage}, лечение {result.healing}, эффект {result.condition_applied or 'нет'}.",
    )
    summary = (
        f"✨ {caster.name} накладывает «{spell.name}» на {target.name}. "
        f"Урон: {result.damage}; лечение: {result.healing}."
    )
    if result.condition_applied:
        summary += f" Состояние: {result.condition_applied}."
    if result.save_outcome is not None:
        summary += f" Спасбросок цели: {result.save_outcome.value}."
    return _finish_player_turn(peer_id, service, session, summary)


def _require_action_capable(combatant) -> None:
    """Reject actions prohibited by incapacitation or first-turn surprise."""
    if cannot_act_due_to_surprise(combatant.conditions):
        raise ValueError(
            f"{combatant.name} застигнут врасплох и пропускает первый ход. "
            "Используй /бой пропустить."
        )
    if combatant.character.hp <= 0 or is_incapacitated(combatant.conditions):
        raise ValueError(
            f"{combatant.name} не может совершать действия: персонаж недееспособен."
        )


def prepare_attack(peer_id: int, user_id: int, target_name: str, weapon_name: str | None = None) -> str:
    _, session, state = _combat_state(peer_id)
    attacker = _require_current_player(peer_id, user_id, state)
    _require_action_capable(attacker)
    pending = _get_pending(peer_id)
    if pending is not None and not _pending_matches(peer_id, pending, session, state):
        pending = None
    if pending is not None:
        if pending[0] == int(user_id):
            stage_label = "бросок атаки" if pending[1] == "attack" else "бросок урона"
            raise ValueError(
                f"Сначала заверши ожидаемый {stage_label}: "
                "/бросок атака РЕЗУЛЬТАТ или /бросок урон СУММА."
            )
        _clear_pending(peer_id)
    if attacker.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    # Partial names are allowed here too («чучело» → «Тыквенное чучело»).
    target = _find_enemy_target(state, target_name)
    equipped = attacker.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
    if weapon_name:
        weapon = next(
            (
                item for item in attacker.inventory.equipped.values()
                if isinstance(item, Weapon) and item.name.casefold() == weapon_name.casefold()
            ),
            None,
        )
    else:
        weapon = equipped if isinstance(equipped, Weapon) else None
    if weapon is None:
        raise ValueError("Подходящее оружие не экипировано. Пока доступно оружие в основной руке.")
    two_rolls = attack_requires_two_d20(
        attacker, target, weapon=weapon, location=getattr(session, "current_location", None)
    )
    _set_pending(
        peer_id, user_id, "attack",
        {
            "attacker": attacker.name,
            "target": target.name,
            "weapon": weapon.name,
            "needs_two_rolls": two_rolls,
        },
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    dice_hint = "два d20 (преимущество/помеха)" if two_rolls else "один d20"
    return (
        f"{attacker.name} атакует {target.name} оружием {weapon.name}.\n"
        f"Брось {dice_hint} и отправь результат: /бросок атака 15"
        + (" 8" if two_rolls else "")
    )


def _spell_attack_needs_two_rolls(caster, target, location=None) -> bool:
    advantage = grants_advantage_to_attackers(target.conditions)
    disadvantage = (
        has_disadvantage_on_attacks(caster.conditions)
        or imposes_disadvantage_on_attackers(target.conditions)
    )
    advantage, disadvantage = apply_prone_attack_rules(
        caster,
        target,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=True,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        caster,
        target,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=True,
        location=location,
    )
    return advantage != disadvantage


def _spell_attack_roll_mode(caster, target, location=None) -> str:
    advantage = grants_advantage_to_attackers(target.conditions)
    disadvantage = (
        has_disadvantage_on_attacks(caster.conditions)
        or imposes_disadvantage_on_attackers(target.conditions)
    )
    advantage, disadvantage = apply_prone_attack_rules(
        caster,
        target,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=True,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        caster,
        target,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=True,
        location=location,
    )
    if advantage and disadvantage:
        return "normal"
    return "advantage" if advantage else "disadvantage" if disadvantage else "normal"


def _double_spell_damage_dice(expression: str) -> str:
    count, sides, modifier = parse_dice(expression)
    mod = f"+{modifier}" if modifier > 0 else str(modifier) if modifier < 0 else ""
    return f"{count * 2}d{sides}{mod}"


def process_attack_roll(peer_id: int, user_id: int, rolls: list[int]) -> str:
    pending = _get_pending(peer_id)
    if pending and pending[0] == int(user_id) and pending[1] == "spell_attack":
        return process_spell_attack_roll(peer_id, user_id, rolls)
    if pending and pending[0] == int(user_id) and pending[1] in {"grapple", "shove", "escape"}:
        return process_contested_roll(peer_id, user_id, rolls)
    if pending and pending[0] == int(user_id) and pending[1] == "stabilize":
        return process_stabilize_roll(peer_id, user_id, rolls)
    if not pending or pending[0] != int(user_id) or pending[1] != "attack":
        raise ValueError("Нет ожидающего броска атаки для этого игрока.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    payload = pending[2]
    attacker = _require_current_player(peer_id, user_id, state)
    _require_action_capable(attacker)
    if attacker.name != payload["attacker"]:
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    defender = next(c for c in state.combatants if c.name == payload["target"])
    weapon = next(
        (
            item for item in attacker.inventory.equipped.values()
            if isinstance(item, Weapon) and item.name == payload["weapon"]
        ),
        None,
    )
    if weapon is None:
        raise ValueError("Оружие больше не экипировано.")
    # Preview resolution: a hit is re-resolved at the damage roll (which
    # counts the attack), so do not count it here. A final miss counts below.
    result = resolve_attack_with_rolls(
        attacker, defender, weapon, rolls, state=state,
        location=getattr(session, "current_location", None),
        count_attack=False,
        via_nick=bool(payload.get("via_nick")),
    )
    if not result.hit:
        bardic_expr = bardic_inspiration_die_expr(attacker.conditions)
        if bardic_expr is not None and result.attack_roll != 1:
            b_count, b_sides, b_modifier = parse_dice(bardic_expr)
            if result.attack_total + b_count * b_sides + b_modifier >= result.ac:
                _set_pending(
                    peer_id, user_id, "bardic_inspiration",
                    {**payload, "attack_rolls": rolls},
                    campaign_id=str(session.campaign.id),
                    combat_id=str(state.combat_id),
                )
                return (
                    f"❌ Промах! {result.attack_total} против КЗ {result.ac}. "
                    f"Но Bardic Inspiration ({bardic_expr}) может переломить атаку: "
                    "брось её и отправь /бросок урон 4 — или заверши ход /бой пропустить."
                )
        graze_damage = apply_weapon_mastery_graze(attacker, defender, weapon, state)
        via_nick = bool(payload.get("via_nick"))
        if not via_nick:
            consume_action(attacker)
            _count_weapon_attack(attacker)
        record_combat_event(
            state,
            f"{attacker.name} промахнулся по {defender.name} ({result.attack_total} против КЗ {result.ac}).",
        )
        _clear_pending(peer_id)
        graze_note = (
            f"\nGraze: цель всё же получает {graze_damage} урона." if graze_damage else ""
        )
        cutting_note = (
            f"\n✂️ Cutting Words ({result.cutting_words_by}): −{result.cutting_words_die} к броску."
            if getattr(result, "cutting_words_die", 0) else ""
        )
        miss_text = (
            f"❌ Промах! {result.attack_roll} + {result.attack_total - result.attack_roll} "
            f"= {result.attack_total} против КЗ {result.ac}.{graze_note}{cutting_note}"
        )
        if via_nick:
            return _finish_player_turn(peer_id, service, session, miss_text)
        return _finish_or_extra_attack(
            peer_id, service, session, attacker, miss_text,
        )

    return _damage_pending_after_hit(
        peer_id, user_id, session, state, payload, attacker, defender, weapon, result, rolls
    )


def _damage_pending_after_hit(
    peer_id, user_id, session, state, payload, attacker, defender, weapon, result, rolls
) -> str:
    """Shared hit path: compute damage dice (incl. Sneak Attack) and pend them."""
    damage_expr = attack_damage_dice(weapon, result.critical)
    sneak_expr = None
    if sneak_attack_applies(
        state, attacker, defender, weapon,
        location=getattr(session, "current_location", None),
    ):
        sneak_expr = sneak_attack_dice(attacker.character, result.critical)
    colossus_expr = None
    if colossus_slayer_applies(attacker, defender):
        colossus_expr = "2d8" if result.critical else "1d8"
    _set_pending(
        peer_id, user_id, "damage",
        {
            **payload,
            "attack_rolls": rolls,
            "critical": result.critical,
            "attack_total": result.attack_total,
            "damage_expr": damage_expr,
            "sneak_damage_expr": sneak_expr,
            "include_sneak_attack": sneak_expr is not None,
            "colossus_damage_expr": colossus_expr,
            "include_colossus_slayer": colossus_expr is not None,
        },
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    sneak_hint = f" + Скрытая атака {sneak_expr}" if sneak_expr else ""
    if colossus_expr:
        sneak_hint += f" + Убийца гигантов {colossus_expr}"
    bardic_hint = f" (с Bardic Inspiration: {result.attack_total})" if result.bardic_die else ""
    return (
        f"🎯 Попадание по {defender.name}! "
        f"Бросок атаки: {result.attack_total} против КЗ {result.ac}.{bardic_hint}\n"
        f"Теперь брось урон {damage_expr}{sneak_hint} и отправь только сумму костей: /бросок урон 6\n"
        "Модификатор характеристики добавляет бот — прибавлять его к сумме не нужно."
    )


def process_bardic_roll(peer_id: int, user_id: int, total: int) -> str:
    """Physical Bardic Inspiration die after a missed attack roll."""
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "bardic_inspiration":
        raise ValueError("Нет ожидающего броска Bardic Inspiration для этого игрока.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    payload = pending[2]
    attacker = _require_current_player(peer_id, user_id, state)
    _require_action_capable(attacker)
    if attacker.name != payload["attacker"]:
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    defender = next(c for c in state.combatants if c.name == payload["target"])
    weapon = next(
        (
            item for item in attacker.inventory.equipped.values()
            if isinstance(item, Weapon) and item.name == payload["weapon"]
        ),
        None,
    )
    if defender is None or weapon is None:
        _clear_pending(peer_id)
        raise ValueError("Цель или оружие больше недоступны. Начни атаку заново.")
    bardic_expr = bardic_inspiration_die_expr(attacker.conditions)
    if bardic_expr is None:
        raise ValueError("Bardic Inspiration больше не активно.")
    _validate_physical_damage_total(int(total), bardic_expr)
    rolls = [int(x) for x in payload["attack_rolls"]]
    result = resolve_attack_with_rolls(
        attacker, defender, weapon, rolls, state=state,
        location=getattr(session, "current_location", None),
        bardic_roll_total=int(total),
        count_attack=False,
        via_nick=bool(payload.get("via_nick")),
    )
    if not result.hit:
        graze_damage = apply_weapon_mastery_graze(attacker, defender, weapon, state)
        consume_action(attacker)
        _count_weapon_attack(attacker)
        record_combat_event(
            state,
            f"{attacker.name} промахнулся по {defender.name} даже с Bardic Inspiration "
            f"({result.attack_total} против КЗ {result.ac}).",
        )
        _clear_pending(peer_id)
        graze_note = (
            f"\nGraze: цель всё же получает {graze_damage} урона." if graze_damage else ""
        )
        return _finish_or_extra_attack(
            peer_id, service, session, attacker,
            f"❌ Промах! С Bardic Inspiration {result.attack_total} против КЗ {result.ac}.{graze_note}",
        )
    return _damage_pending_after_hit(
        peer_id, user_id, session, state, payload, attacker, defender, weapon, result, rolls
    )


def process_spell_attack_roll(peer_id: int, user_id: int, rolls: list[int]) -> str:
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "spell_attack":
        raise ValueError("Нет ожидающего броска атаки заклинанием.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    payload = pending[2]
    caster = _require_current_player(peer_id, user_id, state)
    _require_action_capable(caster)
    if caster.name != payload["attacker"]:
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    target = next(
        (
            item for item in state.combatants
            if item.name.casefold() == payload["target"].casefold()
            and item.is_alive
        ),
        None,
    )
    if target is None:
        _clear_pending(peer_id)
        raise ValueError("Цель больше недоступна. Начни действие заново.")
    if any(not isinstance(value, int) or value < 1 or value > 20 for value in rolls):
        raise ValueError("Результат атаки должен быть от 1 до 20.")
    mode = _spell_attack_roll_mode(caster, target, location=getattr(session, "current_location", None))
    required = 2 if mode in {"advantage", "disadvantage"} else 1
    if len(rolls) != required:
        raise ValueError(f"Для этой атаки заклинанием требуется {required} бросок(а) d20.")
    raw_roll = max(rolls) if mode == "advantage" else min(rolls) if mode == "disadvantage" else rolls[0]
    ability_score = caster.character.ability_scores.get(
        caster.spellcaster.spellcasting_ability
    )
    bonus = compute_spell_attack_bonus(
        ability_score, caster.character.proficiency_bonus
    )
    total = raw_roll + bonus
    effective_ac = target.character.ac + zone_cover_ac_bonus(
        target, ranged=True, location=getattr(session, "current_location", None)
    ) + (5 if any(c.condition_type == ConditionType.SHIELD_REACTION for c in target.conditions) else 0)
    hit = raw_roll != 1 and (raw_roll == 20 or total >= effective_ac)
    if any(c.condition_type == ConditionType.SHIELD_REACTION for c in target.conditions):
        remove_condition(target.conditions, ConditionType.SHIELD_REACTION)
    if not hit:
        record_combat_event(
            state,
            f"{caster.name} промахивается заклинанием «{payload['spell_name']}» по {target.name} "
            f"({total} против КЗ {effective_ac}).",
        )
        _clear_pending(peer_id)
        return _finish_player_turn(
            peer_id, service, session,
            f"❌ Заклинание «{payload['spell_name']}» промахивается: {total} против КЗ {effective_ac}.",
        )

    critical = raw_roll == 20
    damage_expr = (
        _double_spell_damage_dice(payload["damage_expr"])
        if critical else payload["damage_expr"]
    )
    _set_pending(
        peer_id,
        user_id,
        "spell_damage",
        {
            **payload,
            "critical": critical,
            "attack_roll": raw_roll,
            "attack_total": total,
            "damage_expr": damage_expr,
        },
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    return (
        f"🎯 Попадание заклинанием «{payload['spell_name']}» по {target.name}: "
        f"{total} против КЗ {effective_ac}. "
        f"Теперь брось урон {damage_expr} и отправь сумму по этому выражению: /бросок урон 6"
    )


def process_spell_damage_roll(peer_id: int, user_id: int, total: int) -> str:
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "spell_damage":
        raise ValueError("Нет ожидающего броска урона заклинанием.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    payload = pending[2]
    caster = _require_current_player(peer_id, user_id, state)
    _require_action_capable(caster)
    target = next(
        (
            item for item in state.combatants
            if item.name.casefold() == payload["target"].casefold()
        ),
        None,
    )
    if target is None:
        _clear_pending(peer_id)
        raise ValueError("Цель больше недоступна.")
    spell = SPELL_CATALOG.get(payload["spell_name"]) or _find_custom_spell(caster, payload["spell_name"])
    if spell is None:
        raise ValueError("Заклинание больше недоступно. Начни действие заново.")
    count, sides, modifier = parse_dice(payload["damage_expr"])
    minimum = count + modifier
    maximum = count * sides + modifier
    if not minimum <= int(total) <= maximum:
        raise ValueError(
            f"Результат {total} невозможен для {payload['damage_expr']} "
            f"(допустимо {minimum}–{maximum})."
        )
    raw_total = int(total)
    # Empowered Evocation adds the Intelligence modifier to evoker damage.
    if spell.school == SpellSchool.EVOCATION and has_feature(
        caster.character, "Empowered Evocation"
    ):
        raw_total = max(
            0,
            raw_total
            + compute_modifier(caster.character.ability_scores.get(Ability.INT)),
        )
    effective_damage = calculate_effective_damage(
        target.character, raw_total, spell.damage_type, target.stat_block,
        raging=target.raging,
    )
    apply_damage(
        target,
        raw_total,
        state,
        critical=bool(payload.get("critical")),
        damage_type=spell.damage_type,
    )
    damage_type = _damage_type_ru(spell.damage_type) if spell.damage_type else "магического"
    record_combat_event(
        state,
        f"{caster.name} наносит {target.name} {effective_damage} {damage_type} "
        f"урона заклинанием «{spell.name}» (до защит: {raw_total}).",
    )
    _clear_pending(peer_id)
    return _finish_player_turn(
        peer_id,
        service,
        session,
        f"✨ «{spell.name}»: исходный урон {int(total)}, фактический после защит "
        f"{effective_damage}. Осталось ХП: {target.character.hp}/{target.character.max_hp}.",
    )


_DAMAGE_TYPE_RU = {
    "slashing": "режущего",
    "piercing": "колющего",
    "bludgeoning": "дробящего",
    "fire": "огненного",
    "cold": "холодного",
    "lightning": "электрического",
    "thunder": "громового",
    "poison": "ядовитого",
    "radiant": "лучистого",
    "necrotic": "некротического",
    "force": "силового",
}


def _damage_type_ru(damage_type) -> str:
    """Player-facing Russian damage-type adjective (engine values are English)."""
    if damage_type is None:
        return ""
    key = str(getattr(damage_type, "value", damage_type)).casefold()
    return _DAMAGE_TYPE_RU.get(key, str(damage_type))


def _validate_physical_damage_total(total: int, damage_expr: str) -> None:
    """Reject impossible physical-damage totals with a player-facing hint.

    The player sends only the dice total for ``damage_expr``; the ability
    modifier is added by the engine. A total above the dice maximum almost
    always means the player already added that modifier by hand.
    """
    if not str(damage_expr or "").strip():
        return
    count, sides, modifier = parse_dice(damage_expr)
    minimum = count + modifier
    maximum = count * sides + modifier
    if not minimum <= int(total) <= maximum:
        raise ValueError(
            f"Результат {total} невозможен для {damage_expr} "
            f"(допустимо {minimum}–{maximum}).\n"
            "Отправь только сумму костей по этому выражению — модификатор "
            "характеристики бот прибавит сам, повторно его прибавлять не нужно."
        )


def _validate_combined_damage_total(total: int, expressions: list[str]) -> None:
    """Validate a combined physical roll (weapon dice + Sneak Attack dice)."""
    minimum = maximum = 0
    for expression in expressions:
        count, sides, modifier = parse_dice(expression)
        minimum += count + modifier
        maximum += count * sides + modifier
    if not minimum <= int(total) <= maximum:
        joined = "+".join(expressions)
        raise ValueError(
            f"Результат {total} невозможен для {joined} "
            f"(допустимо {minimum}–{maximum}).\n"
            "Отправь только сумму костей по этому выражению — модификатор "
            "характеристики бот прибавит сам, повторно его прибавлять не нужно."
        )


def process_damage_roll(peer_id: int, user_id: int, total: int) -> str:
    pending = _get_pending(peer_id)
    if pending and pending[0] == int(user_id) and pending[1] == "spell_damage":
        return process_spell_damage_roll(peer_id, user_id, total)
    if pending and pending[0] == int(user_id) and pending[1] == "second_wind_roll":
        return process_second_wind_roll(peer_id, user_id, total)
    if pending and pending[0] == int(user_id) and pending[1] == "bardic_inspiration":
        return process_bardic_roll(peer_id, user_id, total)
    if not pending or pending[0] != int(user_id) or pending[1] != "damage":
        raise ValueError("Нет ожидающего броска урона для этого игрока.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    payload = pending[2]
    attacker = _require_current_player(peer_id, user_id, state)
    _require_action_capable(attacker)
    defender = next(
        (c for c in state.combatants if c.name == payload["target"]),
        None,
    )
    weapon = next(
        (
            item for item in attacker.inventory.equipped.values()
            if isinstance(item, Weapon) and item.name == payload["weapon"]
        ),
        None,
    )
    if defender is None or weapon is None:
        _clear_pending(peer_id)
        raise ValueError("Цель или оружие больше недоступны. Начни атаку заново.")
    _damage_exprs = [str(payload.get("damage_expr") or "")]
    if payload.get("sneak_damage_expr"):
        _damage_exprs.append(str(payload["sneak_damage_expr"]))
    if payload.get("colossus_damage_expr"):
        _damage_exprs.append(str(payload["colossus_damage_expr"]))
    if len(_damage_exprs) > 1:
        _validate_combined_damage_total(int(total), _damage_exprs)
    else:
        _validate_physical_damage_total(int(total), _damage_exprs[0])
    result = resolve_attack_with_rolls(
        attacker,
        defender,
        weapon,
        [int(x) for x in payload["attack_rolls"]],
        damage_roll_total=int(total),
        state=state,
        location=getattr(session, "current_location", None),
        include_sneak_attack=bool(payload.get("include_sneak_attack")),
        include_colossus_slayer=bool(payload.get("include_colossus_slayer")),
        via_nick=bool(payload.get("via_nick")),
    )
    if not payload.get("via_nick"):
        consume_action(attacker)
    notes = ""
    if result.sneak_attack_applied:
        notes += " (Скрытая атака)"
    if result.colossus_slayer_applied:
        notes += " (Убийца гигантов)"
    if result.rage_damage:
        notes += f" (+{result.rage_damage} ярость)"
    if result.giant_damage:
        notes += f" (+{result.giant_damage} {result.giant_damage_type or ''} великана)"
    if result.cleave_damage and result.cleave_target:
        notes += f" (раскалывание по {result.cleave_target}: {result.cleave_damage})"
    if result.impel_pushed:
        notes += " (толчок великана)"
    if getattr(result, "mastery_cleave_damage", 0) and result.mastery_cleave_target:
        notes += f" (Cleave по {result.mastery_cleave_target}: {result.mastery_cleave_damage})"
    if getattr(result, "reaction_damage", 0) and result.reaction_by:
        notes += f" (Retaliation от {result.reaction_by}: {result.reaction_damage})"
    record_combat_event(
        state,
        f"{attacker.name} нанёс {defender.name} {result.damage} {_damage_type_ru(result.damage_type)} урона{notes}.",
    )
    _clear_pending(peer_id)
    hit_text = (
        f"⚔️ {attacker.name} наносит {defender.name} {result.damage} "
        f"{_damage_type_ru(result.damage_type)} урона{notes}. Осталось ХП: {defender.character.hp}/{defender.character.max_hp}."
    )
    if payload.get("via_nick"):
        return _finish_player_turn(peer_id, service, session, hit_text)
    return _finish_or_extra_attack(
        peer_id,
        service,
        session,
        attacker,
        hit_text,
    )


def _require_no_own_pending(peer_id: int, user_id: int, session=None, state=None) -> None:
    pending = _get_pending(peer_id)
    if pending is not None and pending[0] == int(user_id):
        if (
            session is not None
            and state is not None
            and not _pending_matches(peer_id, pending, session, state)
        ):
            _clear_pending(peer_id)
            return
        raise ValueError(
            "Сначала заверши ожидаемый бросок (/бросок атака или /бросок урон), "
            "затем используй умение."
        )


def rage_turn(peer_id: int, user_id: int) -> str:
    """Bonus action: enter Rage. Does not end the turn."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.raging:
        raise ValueError("Ты уже в ярости.")
    if not has_feature(actor.character, "Rage"):
        raise ValueError("Ярость доступна только варварам.")
    if class_resource_remaining(actor, "rage") <= 0:
        raise ValueError("Ярость уже использована в этом бою (восстановится после длинного отдыха).")
    activate_rage(actor)
    record_combat_event(state, f"{actor.name} впадает в ярость.")
    _persist(service, session, peer_id)
    return (
        f"😡 {actor.name} впадает в ярость! "
        f"Атаки оружием наносят +{rage_damage_bonus(actor.character)} урона, "
        "урон дробящим/колющим/режущим делится пополам. "
        "Заклинания в ярости недоступны. Теперь можно атаковать: /бой атака ИМЯ."
    )


def second_wind(peer_id: int, user_id: int) -> str:
    """Bonus action preparation: ask for a physical 1d10 roll."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if not has_feature(actor.character, "Second Wind"):
        raise ValueError("Второе дыхание доступно только бойцам.")
    if class_resource_remaining(actor, "second_wind") <= 0:
        raise ValueError("Второе дыхание уже использовано в этом бою (восстановится после длинного отдыха).")
    if actor.action_budget.bonus_action_used:
        raise ValueError("Бонусное действие уже потрачено в этом ходу.")
    _require_no_own_pending(peer_id, user_id, session, state)
    _set_pending(
        peer_id, user_id, "second_wind_roll",
        {"attacker": actor.name},
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    return (
        f"💚 {actor.name} собирается со силами. Брось 1d10 и отправь сумму: "
        "/бросок урон 7 (бонус уровня добавит бот)."
    )


def process_second_wind_roll(peer_id: int, user_id: int, total: int) -> str:
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "second_wind_roll":
        raise ValueError("Нет ожидающего броска Второго дыхания для этого игрока.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.name != pending[2].get("attacker"):
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    _validate_physical_damage_total(int(total), "1d10")
    healing = use_second_wind(actor, int(total))
    record_combat_event(
        state,
        f"{actor.name} использует Второе дыхание и восстанавливает {healing} ХП.",
    )
    _clear_pending(peer_id)
    _persist(service, session, peer_id)
    return (
        f"💚 {actor.name} восстанавливает {healing} ХП "
        f"(осталось {actor.character.hp}/{actor.character.max_hp}). "
        "Ход не завершён — можно атаковать: /бой атака ИМЯ."
    )


def defend(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    from engine.conditions import apply_condition

    consume_action(actor)
    apply_condition(
        actor.conditions,
        ActiveCondition(condition_type=ConditionType.DODGING, source="vk_combat_defend"),
    )
    record_combat_event(state, f"{actor.name} уклоняется от атак.")
    return _finish_player_turn(
        peer_id, service, session,
        f"🛡 {actor.name} принимает защитную стойку. До следующего хода атаки по нему получают помеху.",
    )


def disengage_turn(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    disengage(actor)
    record_combat_event(state, f"{actor.name} отходит из боя.")
    _persist(service, session, peer_id)
    return (
        f"↩ {actor.name} отходит из боя и не провоцирует атаки по возможности. "
        "Теперь можно переместиться (/бой идти ЗОНА), затем завершить ход: /бой пропустить."
    )


def move_turn(peer_id: int, user_id: int, zone_name: str) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    location = getattr(session, "current_location", None)
    if location is None or not location.has_combat_zones():
        raise ValueError("В этой сцене нет боевых зон — перемещение недоступно.")
    if actor.current_zone is None:
        raise ValueError("У тебя пока нет боевой зоны.")
    query = str(zone_name or "").strip().casefold()
    if not query:
        raise ValueError("Укажи зону: /бой идти ЗОНА.")
    zones = location.combat_zones
    exact = [zone for zone in zones if zone.name.casefold() == query]
    partial = [zone for zone in zones if query in zone.name.casefold()]
    candidates = exact or partial
    available = ", ".join(zone.name for zone in zones)
    if len(candidates) > 1:
        raise ValueError(f"Зона «{zone_name}» неоднозначна. Доступные зоны: {available}.")
    if not candidates:
        raise ValueError(f"Зона «{zone_name}» не найдена. Доступные зоны: {available}.")
    zone = candidates[0]
    concentration_before = _concentration_snapshot(state)
    results = move_combatant_to_zone(state, actor, zone.name, location)
    _persist(service, session, peer_id)
    lines = [f"🧭 {actor.name} перемещается в зону «{zone.name}»."]
    for result in results:
        outcome = f"попадание, {result.damage} урона" if result.hit else "промах"
        lines.append(
            f"⚔️ {result.attacker} проводит атаку по возможности по {actor.name}: "
            f"{outcome} ({result.attack_total} против КЗ {result.ac})."
        )
    lines.extend(_lost_concentration_messages(state, concentration_before))
    if actor.character.hp <= 0:
        lines.append(f"{actor.name} без сознания ({actor.character.hp}/{actor.character.max_hp} HP).")
    lines.append("Ход продолжается: можно атаковать/использовать действие или завершить ход /бой пропустить.")
    return "\n".join(lines)


def help_action(peer_id: int, user_id: int, target_name: str) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    target = _find_enemy_target(state, target_name)
    consume_action(actor)
    apply_condition(
        target.conditions,
        ActiveCondition(condition_type=ConditionType.HELPED, source=actor.name),
    )
    record_combat_event(state, f"{actor.name} помогает против {target.name}.")
    return _finish_player_turn(
        peer_id, service, session,
        f"🤝 {actor.name} помогает против {target.name}: следующая атака союзника по этой цели — с преимуществом.",
    )


def _medicine_bonus(character) -> int:
    return _skill_bonus(character, "WIS", "medicine", "медицина")


STABILIZE_DC = 10
"""Проверка Медицины для стабилизации умирающего (SRD 5e)."""


def stabilize_ally(peer_id: int, user_id: int, target_name: str) -> str:
    """Начать стабилизацию умирающего союзника (Медицина, КС 10).

    За столом это один из самых частых и самых важных ходов: пока
    союзник на 0 ХП кидает спасброски от смерти, кто-то тратит действие
    и зажимает рану. Раньше в VK этого действия не было вовсе — партия
    могла только смотреть, как товарищ умирает.
    """
    service, session, state = _combat_state(peer_id)
    if _get_pending(peer_id):
        raise ValueError("Сначала заверши ожидаемый бросок: отправь результат через /бросок атака N.")
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    target = _find_combatant(state, target_name)
    if target is None:
        raise ValueError(
            f"В бою нет участника «{target_name}». Посмотри список: /бой статус."
        )
    if target.name == actor.name:
        raise ValueError("Стабилизировать можно только другого участника боя.")
    if not target.is_alive:
        raise ValueError(f"{target.name} уже мёртв — стабилизация не поможет.")
    if target.character.hp > 0:
        raise ValueError(f"{target.name} в сознании: стабилизация не нужна.")
    if target.death_saves.successes >= 3:
        raise ValueError(f"{target.name} уже стабилизирован.")
    _set_pending(
        peer_id, user_id, "stabilize",
        {"attacker": actor.name, "target": target.name, "kind": "stabilize"},
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    bonus = _medicine_bonus(actor.character)
    return (
        f"🩹 {actor.name} зажимает рану {target.name}: проверка Медицины "
        f"(бонус {bonus:+d}, КС {STABILIZE_DC}).\n"
        "Брось один d20 и отправь результат: /бросок атака 12"
    )


def process_stabilize_roll(peer_id: int, user_id: int, rolls: list[int]) -> str:
    """Разрешить проверку Медицины: успех останавливает спасброски от смерти."""
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "stabilize":
        raise ValueError("Нет ожидающей проверки стабилизации для этого игрока.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    if len(rolls) != 1 or any(not isinstance(value, int) or value < 1 or value > 20 for value in rolls):
        raise ValueError("Для стабилизации нужен один результат d20 от 1 до 20.")
    payload = pending[2]
    actor = _require_current_player(peer_id, user_id, state)
    if actor.name != payload["attacker"]:
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    target = _find_combatant(state, str(payload["target"]))
    _clear_pending(peer_id)
    if target is None or not target.is_alive:
        consume_action(actor)
        return _finish_player_turn(
            peer_id, service, session,
            f"❌ {actor.name} не успевает помочь: {payload['target']} уже не спасти.",
        )
    bonus = _medicine_bonus(actor.character)
    total = rolls[0] + bonus
    consume_action(actor)
    if total >= STABILIZE_DC:
        # Три успеха спасбросков — это и есть «стабилизирован»: движок
        # перестаёт кидать за него кубик, персонаж остаётся без сознания.
        target.death_saves.successes = 3
        target.death_saves.failures = 0
        record_combat_event(
            state,
            f"{actor.name} стабилизирует {target.name} (Медицина {total} против КС {STABILIZE_DC}).",
        )
        message = (
            f"🩹 {actor.name} стабилизирует {target.name}: "
            f"{rolls[0]} {bonus:+d} = {total} против КС {STABILIZE_DC}. "
            "Спасброски от смерти прекращаются, союзник без сознания на 0 ХП."
        )
    else:
        record_combat_event(
            state,
            f"{actor.name} не смог стабилизировать {target.name} "
            f"(Медицина {total} против КС {STABILIZE_DC}).",
        )
        message = (
            f"❌ {actor.name} не справляется с раной {target.name}: "
            f"{rolls[0]} {bonus:+d} = {total} против КС {STABILIZE_DC}. "
            "Союзник продолжает кидать спасброски от смерти."
        )
    return _finish_player_turn(peer_id, service, session, message)


def _prepare_contested_action(peer_id: int, user_id: int, target_name: str, kind: str) -> str:
    service, session, state = _combat_state(peer_id)
    if _get_pending(peer_id):
        raise ValueError("Сначала заверши ожидаемый бросок: отправь результат через /бросок атака N.")
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    target = _find_enemy_target(state, target_name)
    _set_pending(
        peer_id, user_id, kind,
        {"attacker": actor.name, "target": target.name, "kind": kind},
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    label = "захват" if kind == "grapple" else "толчок"
    return (
        f"{actor.name} пытается выполнить {label} против {target.name}.\n"
        "Брось один d20 и отправь результат: /бросок атака 15"
    )


def grapple(peer_id: int, user_id: int, target_name: str) -> str:
    return _prepare_contested_action(peer_id, user_id, target_name, "grapple")


def shove(peer_id: int, user_id: int, target_name: str) -> str:
    return _prepare_contested_action(peer_id, user_id, target_name, "shove")


def escape_grapple(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    if _get_pending(peer_id):
        raise ValueError("Сначала заверши ожидаемый бросок: отправь результат через /бросок атака N.")
    grappled = next(
        (c for c in actor.conditions if c.condition_type == ConditionType.GRAPPLED),
        None,
    )
    if grappled is None:
        raise ValueError("Ты не захвачен.")
    grappler_name = str(grappled.source or "").split(":", 1)[-1].strip() or "противник"
    grappler = next(
        (c for c in state.combatants if c.name.casefold() == grappler_name.casefold()),
        None,
    )
    dc_bonus = _athletics_bonus(grappler.character) if grappler is not None else 10
    _set_pending(
        peer_id, user_id, "escape",
        {
            "attacker": actor.name,
            "target": grappler.name if grappler is not None else grappler_name,
            "kind": "escape",
            "dc_bonus": dc_bonus,
        },
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    return (
        f"{actor.name} пытается вырваться из захвата.\n"
        "Брось один d20 и отправь результат: /бросок атака 15"
    )


def stand_up(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if not any(c.condition_type == ConditionType.PRONE for c in actor.conditions):
        raise ValueError("Ты не лежишь.")
    cost = max(1, int(getattr(actor.character, "speed", 30) or 30) // 2)
    consume_movement(actor, cost)
    remove_condition(actor.conditions, ConditionType.PRONE)
    record_combat_event(state, f"{actor.name} встаёт.")
    _persist(service, session, peer_id)
    return f"🧍 {actor.name} встаёт (потрачено перемещения {cost}). Ход продолжается."


def process_contested_roll(peer_id: int, user_id: int, rolls: list[int]) -> str:
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] not in {"grapple", "shove", "escape"}:
        raise ValueError("Нет ожидающего броска захвата/толчка для этого игрока.")
    service, session, state = _combat_state(peer_id)
    if not _pending_matches(peer_id, pending, session, state):
        raise ValueError("Ожидающий бросок относится к другой кампании или бою. Начни действие заново.")
    payload = pending[2]
    kind = str(payload.get("kind") or pending[1])
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.name != payload["attacker"]:
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    if len(rolls) != 1 or any(not isinstance(value, int) or value < 1 or value > 20 for value in rolls):
        raise ValueError("Для захвата/толчка нужен один результат d20 от 1 до 20.")
    target = next(
        (
            combatant for combatant in state.combatants
            if combatant.name == payload["target"] and combatant.is_alive
        ),
        None,
    )
    if target is None and kind != "escape":
        _clear_pending(peer_id)
        raise ValueError("Цель больше недоступна. Начни действие заново.")
    if kind == "escape":
        total = rolls[0] + max(
            _athletics_bonus(actor.character), _acrobatics_bonus(actor.character)
        )
        defence = int(payload.get("dc_bonus", 10) or 10)
    else:
        total = rolls[0] + _athletics_bonus(actor.character)
        defence = _contested_defence(target.character)
    if payload.get("via_fast_hands"):
        # Fast Hands already spent the bonus action when the attempt began.
        pass
    else:
        consume_action(actor)
    _clear_pending(peer_id)
    if total > defence:
        if kind == "grapple":
            apply_condition(
                target.conditions,
                ActiveCondition(
                    condition_type=ConditionType.GRAPPLED,
                    source=f"grapple:{actor.name}",
                ),
            )
            record_combat_event(state, f"{actor.name} захватывает {target.name} ({total} против {defence}).")
            message = f"🤼 {actor.name} захватывает {target.name} ({total} против {defence}). Цель захвачена."
        elif kind == "escape":
            remove_condition(actor.conditions, ConditionType.GRAPPLED)
            record_combat_event(state, f"{actor.name} вырывается из захвата ({total} против {defence}).")
            message = f"🤼 {actor.name} вырывается из захвата ({total} против {defence})."
        else:
            apply_condition(
                target.conditions,
                ActiveCondition(
                    condition_type=ConditionType.PRONE,
                    duration_rounds=2,
                    source=f"shove:{actor.name}",
                ),
            )
            record_combat_event(state, f"{actor.name} толкает {target.name} в прах ({total} против {defence}).")
            message = f"💥 {actor.name} толкает {target.name} в прах ({total} против {defence}). Цель падает ничком."
    else:
        label = {"grapple": "захват", "shove": "толчок", "escape": "попытка вырваться"}.get(kind, "действие")
        record_combat_event(state, f"{actor.name} неудачно выполняет {label} против {target.name} ({total} против {defence}).")
        message = f"❌ {actor.name} выполняет {label} против {target.name}: {total} против {defence} — неудачно."
    return _finish_player_turn(peer_id, service, session, message)


def shield_reaction(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    # Timed reaction window (after an enemy miss) lets the *defender* react
    # out of turn; without a window, Shield keeps the declare-ahead flow.
    window = get_reaction_window(peer_id, consume_expired=False)
    using_window = False
    if window is not None and window["user_id"] == int(user_id):
        if window.get("expired"):
            clear_reaction_window(peer_id)
            raise ValueError(
                "Окно реакции Shield истекло — враг уже пошёл дальше. "
                "Shield можно объявить заранее в свой ход: /бой щит."
            )
        if (
            window["campaign_id"] != str(session.campaign.id)
            or window["combat_id"] != str(state.combat_id)
        ):
            clear_reaction_window(peer_id)
            raise ValueError("Окно реакции относится к другому бою. Начни действие заново.")
        actor = next(
            (
                c for c in state.combatants
                if c.vk_user_id == int(user_id)
                and c.name == window["combatant_name"]
            ),
            None,
        )
        if actor is None:
            clear_reaction_window(peer_id)
            raise ValueError("Персонаж окна реакции не найден в бою.")
        using_window = True
    else:
        actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if actor.action_budget.reaction_used_this_round:
        raise ValueError("Реакция уже использована в этом раунде.")
    spellcaster = getattr(actor, "spellcaster", None)
    if spellcaster is None or not any(
        str(name).casefold() == "shield" for name in (spellcaster.spells_known or [])
    ):
        raise ValueError("Shield не изучен этим персонажем.")
    slot_level = next(
        (
            level for level in sorted(spellcaster.spell_slots_remaining)
            if level >= 1 and spellcaster.spell_slots_remaining.get(level, 0) > 0
        ),
        None,
    )
    if slot_level is None:
        raise ValueError("Нет свободной ячейки 1+ уровня для Shield.")
    spellcaster.spell_slots_remaining[slot_level] -= 1
    actor.action_budget.reaction_used_this_round = True
    apply_condition(
        actor.conditions,
        ActiveCondition(condition_type=ConditionType.SHIELD_REACTION, source="shield"),
    )
    if using_window:
        clear_reaction_window(peer_id)
    record_combat_event(state, f"{actor.name} держит реакцию Shield.")
    _persist(service, session, peer_id)
    return (
        f"🛡️ {actor.name} держит реакцию Shield (+5 к КЗ до следующей атаки по нему; "
        f"потрачена ячейка {slot_level} уровня). Ход продолжается — заверши его /бой пропустить."
    )


def skip_reaction(peer_id: int, user_id: int) -> str:
    """Decline the open timed reaction window (button «Без реакции»)."""
    window = get_reaction_window(peer_id, consume_expired=False)
    if window is None:
        raise ValueError("Нет активного окна реакции.")
    if window["user_id"] != int(user_id):
        raise ValueError("Окно реакции принадлежит другому игроку.")
    clear_reaction_window(peer_id)
    if window.get("expired"):
        return "Окно реакции уже истекло."
    return f"{window['combatant_name']} пропускает реакцию Shield."


def counterspell_reaction(peer_id: int, user_id: int) -> str:
    """Declare Counterspell (reaction, level 3+ slot) until next turn.

    Unlike Shield's instant +AC, Counterspell triggers when an enemy casts:
    :func:`engine.combat.resolve_spell` checks for this condition and
    negates the cast (auto for spell level ≤ 3, ability check above).
    """
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    spellcaster = getattr(actor, "spellcaster", None)
    if spellcaster is None or not any(
        str(name).casefold() == "counterspell" for name in (spellcaster.spells_known or [])
    ):
        raise ValueError("Counterspell не изучен этим персонажем.")
    if any(
        c.condition_type == ConditionType.COUNTERSPELL_READY for c in actor.conditions
    ):
        raise ValueError("Counterspell уже наготове до следующего хода.")
    slot_level = next(
        (
            level for level in sorted(spellcaster.spell_slots_remaining)
            if level >= 3 and spellcaster.spell_slots_remaining.get(level, 0) > 0
        ),
        None,
    )
    if slot_level is None:
        raise ValueError("Нет свободной ячейки 3+ уровня для Counterspell.")
    spellcaster.spell_slots_remaining[slot_level] -= 1
    apply_condition(
        actor.conditions,
        ActiveCondition(condition_type=ConditionType.COUNTERSPELL_READY, source="counterspell"),
    )
    record_combat_event(state, f"{actor.name} держит реакцию Counterspell.")
    _persist(service, session, peer_id)
    return (
        f"🔮 {actor.name} держит реакцию Counterspell "
        f"(потрачена ячейка {slot_level} уровня): следующее заклинание врага "
        "по нему будет отменено. Ход продолжается — заверши его /бой пропустить."
    )


def _find_combatant(state, name: str):
    return next(
        (
            c for c in state.combatants
            if c.name.casefold() == str(name).casefold() and c.is_alive
        ),
        None,
    )


def bardic_inspiration_turn(peer_id: int, user_id: int, target_name: str) -> str:
    """Bonus action: grant Bardic Inspiration to an ally. Turn continues."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if not has_feature(actor.character, "Bardic Inspiration"):
        raise ValueError("Bardic Inspiration доступно только бардам.")
    target = _find_combatant(state, target_name)
    if target is None or target.side != actor.side:
        raise ValueError(f"Союзник «{target_name}» не найден в бою.")
    die_expr = grant_bardic_inspiration(actor, target)
    record_combat_event(
        state, f"{actor.name} вдохновляет {target.name} ({die_expr})."
    )
    _persist(service, session, peer_id)
    return (
        f"🎵 {actor.name} вдохновляет {target.name}: кость {die_expr} "
        "на следующую проверку, атаку или спасбросок. Ход продолжается."
    )


def cutting_words_reaction(peer_id: int, user_id: int) -> str:
    """Declare Cutting Words (Lore Bard reaction) until the next turn."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    die_expr = declare_cutting_words(actor)
    record_combat_event(state, f"{actor.name} держит реакцию Cutting Words ({die_expr}).")
    _persist(service, session, peer_id)
    return (
        f"✂️ {actor.name} держит реакцию Cutting Words (кость {die_expr}, "
        "потрачено одно использование Bardic Inspiration): следующая атака "
        "врага по союзникам будет уменьшена на эту кость. Ход продолжается — "
        "заверши его /бой пропустить."
    )


def sacred_weapon_turn(peer_id: int, user_id: int) -> str:
    """Bonus action: Sacred Weapon (Devotion Paladin). Turn continues."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    bonus = activate_sacred_weapon(actor)
    record_combat_event(state, f"{actor.name} освящает оружие (+{bonus} к атакам).")
    _persist(service, session, peer_id)
    return (
        f"✨ {actor.name} освящает оружие: +{bonus} к броскам атаки "
        "на 1 минуту. Ход продолжается."
    )


def natural_recovery_turn(peer_id: int, user_id: int, slot_level: int) -> str:
    """Short-rest Natural Recovery (Circle of the Land Druid)."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    regained = use_natural_recovery(actor, slot_level)
    record_combat_event(state, f"{actor.name} восстанавливает ячейку {regained} уровня (Natural Recovery).")
    _persist(service, session, peer_id)
    return (
        f"🌿 {actor.name} восстанавливает ячейку заклинаний {regained} уровня "
        "(Natural Recovery). Ход продолжается."
    )


def fast_hands_turn(peer_id: int, user_id: int) -> str:
    """Fast Hands (Thief): bonus-action escape from grapple in battle."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if not has_feature(actor.character, "Fast Hands"):
        raise ValueError("Fast Hands доступно только ворам (Thief).")
    if _get_pending(peer_id):
        raise ValueError("Сначала заверши ожидаемый бросок: отправь результат через /бросок атака N.")
    grappled = next(
        (c for c in actor.conditions if c.condition_type == ConditionType.GRAPPLED),
        None,
    )
    if grappled is None:
        raise ValueError(
            "Fast Hands в бою: бонусным действием вырваться из захвата. "
            "Вне боя отмычки и ловкость рук работают через /мастер."
        )
    grappler_name = str(grappled.source or "").split(":", 1)[-1].strip() or "противник"
    grappler = next(
        (c for c in state.combatants if c.name.casefold() == grappler_name.casefold()),
        None,
    )
    dc_bonus = _athletics_bonus(grappler.character) if grappler is not None else 10
    use_fast_hands(actor)
    _set_pending(
        peer_id, user_id, "escape",
        {
            "attacker": actor.name,
            "target": grappler.name if grappler is not None else grappler_name,
            "kind": "escape",
            "dc_bonus": dc_bonus,
            "via_fast_hands": True,
        },
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    _persist(service, session, peer_id)
    return (
        f"👐 {actor.name} проворно освобождается от захвата (Fast Hands, "
        "бонусное действие).\nБрось один d20 и отправь результат: /бросок атака 15"
    )


def intimidating_presence_turn(peer_id: int, user_id: int, target_name: str) -> str:
    """Action: Intimidating Presence (Berserker 14). Ends the turn."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    target = _find_combatant(state, target_name)
    if target is None or target.side == actor.side:
        raise ValueError(f"Враг «{target_name}» не найден в бою.")
    frightened = use_intimidating_presence(actor, target)
    record_combat_event(state, f"{actor.name} демонстрирует присутствие против {target.name}.")
    message = (
        f"😨 {actor.name} вселяет ужас в {target.name}: цель испугана!"
        if frightened else
        f"😤 {actor.name} пытается запугать {target.name}, но без эффекта."
    )
    return _finish_player_turn(peer_id, service, session, message)


def wholeness_of_body_turn(peer_id: int, user_id: int) -> str:
    """Bonus action: Wholeness of Body (Open Hand Monk 6). Turn continues."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    healed = use_wholeness_of_body(actor)
    record_combat_event(state, f"{actor.name} восстанавливает силы (Wholeness of Body).")
    _persist(service, session, peer_id)
    return (
        f"🧘 {actor.name} восстанавливает {healed} ХП (Wholeness of Body). "
        "Ход продолжается."
    )


def experimental_elixir_turn(peer_id: int, user_id: int, target_name: str | None) -> str:
    """Bonus action: Experimental Elixir (Alchemist). Turn continues."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if target_name:
        target = _find_combatant(state, target_name)
        if target is None or target.side != actor.side:
            raise ValueError(f"Союзник «{target_name}» не найден в бою.")
    else:
        target = actor
    kind = use_experimental_elixir(actor, target)
    labels = {
        "healing": "лечебный эликсир",
        "temporary_hp": "эликсир временных ХП",
        "swiftness": "эликсир быстроты (+10 футов)",
    }
    record_combat_event(state, f"{actor.name} создаёт {labels.get(kind, kind)} для {target.name}.")
    _persist(service, session, peer_id)
    return f"🧪 {actor.name}: {labels.get(kind, kind)} для {target.name}. Ход продолжается."


def prepare_nick_attack(peer_id: int, user_id: int, target_name: str) -> str:
    """Nick mastery: bonus-action attack with a light weapon (no ability
    modifier added to damage by the engine)."""
    _, session, state = _combat_state(peer_id)
    attacker = _require_current_player(peer_id, user_id, state)
    _require_action_capable(attacker)
    pending = _get_pending(peer_id)
    if pending is not None and not _pending_matches(peer_id, pending, session, state):
        pending = None
    if pending is not None and pending[0] == int(user_id):
        raise ValueError("Сначала заверши ожидаемый бросок: /бросок атака или /бросок урон.")
    if attacker.action_budget.bonus_action_used:
        raise ValueError("Бонусное действие уже потрачено в этом ходу.")
    weapon = attacker.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
    if not isinstance(weapon, Weapon):
        raise ValueError("Подходящее оружие не экипировано.")
    if getattr(weapon, "mastery", None) != "Nick" or WeaponProperty.LIGHT not in weapon.properties:
        raise ValueError(
            "Nick работает только с лёгким оружием со свойством Nick "
            "(кинжал, короткий меч…): экипируй его в основную руку."
        )
    target = _find_enemy_target(state, target_name)
    consume_bonus_action(attacker)
    _set_pending(
        peer_id, user_id, "attack",
        {
            "attacker": attacker.name,
            "target": target.name,
            "weapon": weapon.name,
            "needs_two_rolls": attack_requires_two_d20(
                attacker, target, weapon=weapon,
                location=getattr(session, "current_location", None),
            ),
            "via_nick": True,
        },
        campaign_id=str(session.campaign.id),
        combat_id=str(state.combat_id),
    )
    return (
        f"{attacker.name} атакует {target.name} оружием {weapon.name} "
        "(Nick, бонусное действие; модификатор характеристики к урону не добавится).\n"
        "Брось один d20 и отправь результат: /бросок атака 15"
    )


def lay_on_hands_turn(peer_id: int, user_id: int, target_name: str, points: int) -> str:
    """Action: spend Lay on Hands pool points to heal. Ends the turn."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if not has_feature(actor.character, "Lay on Hands"):
        raise ValueError("Lay on Hands доступно только паладинам.")
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    target = _find_combatant(state, target_name)
    if target is None or target.side != actor.side:
        raise ValueError(f"Союзник «{target_name}» не найден в бою.")
    points = int(points)
    if points < 1:
        raise ValueError("Укажи число очков Lay on Hands (минимум 1).")
    if points > lay_on_hands_remaining(actor):
        raise ValueError(
            f"В запасе Lay on Hands только {lay_on_hands_remaining(actor)} очков."
        )
    healed = use_lay_on_hands(actor, target, points)
    record_combat_event(
        state,
        f"{actor.name} лечит {target.name} Руками на {healed} ХП.",
    )
    return _finish_player_turn(
        peer_id,
        service,
        session,
        f"✋ {actor.name} лечит {target.name} на {healed} ХП "
        f"(осталось {target.character.hp}/{target.character.max_hp}).",
    )


def action_surge_turn(peer_id: int, user_id: int) -> str:
    """Regain the spent Action via Action Surge. Turn continues."""
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if not has_feature(actor.character, "Action Surge"):
        raise ValueError("Action Surge доступно только бойцам с 2-го уровня.")
    use_action_surge(actor)
    record_combat_event(state, f"{actor.name} использует Action Surge.")
    _persist(service, session, peer_id)
    return (
        f"⚡ {actor.name} использует Action Surge и вновь может действовать "
        "в этом ходу (/бой атака ИМЯ)."
    )


READY_TRIGGERS = {"attack_me", "attack_any", "cast", "enter_zone", "any"}


def ready_turn(peer_id: int, user_id: int, trigger: str = "attack_me") -> str:
    """Ready an attack (Action) against a trigger until the next own turn.

    The readied attack executes automatically (engine roll) when the
    trigger fires during enemy turns; see _drain_ready_actions.
    """
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    if trigger not in READY_TRIGGERS:
        raise ValueError("Неизвестный триггер готовности.")
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    weapon = next(
        (
            item for item in actor.inventory.equipped.values()
            if isinstance(item, Weapon)
        ),
        None,
    )
    if weapon is None:
        raise ValueError("Для готового действия нужно экипированное оружие.")
    consume_action(actor)
    actor.ready_attack_trigger = trigger
    actor.ready_action = "attack"
    record_combat_event(
        state, f"{actor.name} готовится атаковать ({trigger})."
    )
    _persist(service, session, peer_id)
    trigger_ru = {
        "attack_me": "как только его атакуют",
        "attack_any": "как только противник атакует любого",
        "cast": "как только противник начнёт кастовать заклинание",
        "enter_zone": "как только противник войдёт в его зону",
        "any": "при любом из этих событий",
    }[trigger]
    return (
        f"🏹 {actor.name} готовится атаковать оружием {weapon.name} "
        f"({trigger_ru}). Атака выполнится автоматически до следующего хода; "
        "можно переместиться (/бой идти ЗОНА), затем завершить ход: /бой пропустить."
    )


def _drain_ready_actions(session, state) -> list[str]:
    """Execute queued Ready attacks (engine auto-rolls) after NPC turns."""
    messages: list[str] = []
    while state.pending_ready_actions:
        event = state.pending_ready_actions.pop(0)
        actor = next(
            (c for c in state.combatants if c.name == event.actor_name), None
        )
        target = next(
            (c for c in state.combatants if c.name == event.target_name), None
        )
        if (
            actor is None
            or target is None
            or not actor.is_alive
            or not target.is_alive
            or actor.character.hp <= 0
            or target.character.hp <= 0
            or not actor.ready_attack_trigger
        ):
            continue
        actor.ready_attack_trigger = None
        weapon = next(
            (
                item for item in actor.inventory.equipped.values()
                if isinstance(item, Weapon)
            ),
            None,
        )
        if weapon is None:
            continue
        result = resolve_attack(
            actor,
            target,
            weapon,
            state=state,
            location=getattr(session, "current_location", None),
        )
        if result.hit:
            text = (
                f"⚡ Готовое действие: {actor.name} атакует {target.name} "
                f"({weapon.name}) и наносит {result.damage} урона. "
                f"Осталось ХП: {target.character.hp}/{target.character.max_hp}."
            )
        else:
            text = (
                f"⚡ Готовое действие: {actor.name} атакует {target.name} "
                f"({weapon.name}) и промахивается."
            )
        record_combat_event(state, text)
        messages.append(text)
    return messages


def end_combat(peer_id: int, forced: bool = False) -> str:
    service, session = _service_session(peer_id)
    state = session.combat_state
    if state is None or not state.is_active:
        raise ValueError("Активного боя нет.")
    if forced:
        state.end_reason = CombatEndReason.TRUCE
    else:
        state.end_reason = check_combat_end(state) or CombatEndReason.TRUCE
    summary = finalize_combat(session, state.end_reason)
    _journal_combat_loot(peer_id, summary)
    _clear_pending(peer_id)
    clear_reaction_window(peer_id)
    _persist(service, session, peer_id)
    text = (
        "🏁 Бой завершён.\n"
        f"Раундов: {summary.rounds_taken}. "
        f"Опыт каждому выжившему: {summary.xp_earned}."
    )
    innocents = list(getattr(summary, "innocents_killed", []) or [])
    if innocents:
        text += (
            "\n☠️ Убийство мирных: " + ", ".join(innocents)
            + " — свидетели озлобились, а стража начала розыск."
        )
    return text


def combat_status(peer_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    messages: list[str] = []
    if state.is_active and get_current_combatant(state).side != CombatSide.PLAYER:
        # A restored session can resume on an enemy turn (e.g. after a bot
        # restart); asking for status must advance through it, not wedge.
        messages = _run_npc_turns(session)
        messages += _drain_combat_messages(state)
        _persist(service, session, peer_id)
        if not state.is_active:
            messages.append(_finalize_if_needed(service, session, peer_id))
    text = _initiative_text(state, peer_id)
    try:
        from app.campaign_memory import list_quests

        quests = list_quests(str(session.campaign.id), status="active")
        if quests:
            shown = quests[:5]
            quest_lines = [f"- [{q['id']}] {q['title']}" for q in shown]
            if len(quests) > len(shown):
                quest_lines.append(f"…и ещё {len(quests) - len(shown)} (см. /квест)")
            text += "\n\n🧭 Активные задания:\n" + "\n".join(quest_lines)
    except Exception:
        logger.exception("Failed to list active quests for combat status")
    return ("\n".join(messages) + "\n\n" + text).strip() if messages else text


def move_grid_turn(peer_id: int, user_id: int, x: int, y: int) -> str:
    """Move on the tactical grid (5 ft per cell, Chebyshev distance).

    First placement is free (entering grid mode at spawn); afterwards
    movement budget is spent. Zones remain authoritative for zone-based
    rules; grid is an additional spatial layer.
    """
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    _require_action_capable(actor)
    x, y = int(x), int(y)
    if not (-30 <= x <= 30 and -30 <= y <= 30):
        raise ValueError("Координаты клетки должны быть от -30 до 30.")
    if actor.grid_x is None or actor.grid_y is None:
        actor.grid_x, actor.grid_y = x, y
        record_combat_event(state, f"{actor.name} встаёт на клетку [{x},{y}].")
        _persist(service, session, peer_id)
        return f"🎯 {actor.name} занимает клетку [{x},{y}] (первая расстановка — бесплатно)."
    steps = max(abs(x - actor.grid_x), abs(y - actor.grid_y))
    cost = steps * 5
    if cost > actor.action_budget.movement_remaining_feet:
        raise ValueError(
            f"Не хватает перемещения: нужно {cost} фт, осталось "
            f"{actor.action_budget.movement_remaining_feet} фт."
        )
    consume_movement(actor, cost)
    actor.grid_x, actor.grid_y = x, y
    fly_note = " (в полёте 🪽)" if getattr(actor, "flying", False) else ""
    record_combat_event(
        state, f"{actor.name} перемещается на клетку [{x},{y}] (−{cost} фт){fly_note}."
    )
    _persist(service, session, peer_id)
    return (
        f"🎯 {actor.name} перемещается на клетку [{x},{y}] "
        f"(−{cost} фт, осталось {actor.action_budget.movement_remaining_feet} фт){fly_note}."
    )



def is_combat_active(peer_id: int) -> bool:
    try:
        _, _, state = _combat_state(peer_id)
        return bool(state.is_active)
    except Exception:
        return False


def skip_turn(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    if not actor.action_budget.action_used:
        consume_action(actor)
    record_combat_event(state, f"{actor.name} пропускает ход.")
    return _finish_player_turn(
        peer_id, service, session, f"⏭ {actor.name} пропускает ход."
    )


def join_combat(peer_id: int, user_id: int) -> str:
    """Присоединить игрока к уже активному бою.

    Используется, когда бой начат, а участник партии ещё не был в
    инициативе (например, не выбрал персонажа к моменту /бой начать).
    Строит бойца из данных партии, кидает инициативу и вставляет в
    порядок хода без сброса раунда.
    """
    service, session, state = _combat_state(peer_id)

    members = party.get_party(peer_id)
    member = next((m for m in members if int(m["user_id"]) == user_id), None)
    if member is None:
        return (
            "Ты не зарегистрирован в партии. Сначала выбери персонажа: "
            "/персонаж выбрать ID."
        )

    # Вступление разовое: если боец с этим владельцем (или, для старых записей
    # без стабильного id, с тем же именем) уже в очереди — не дублируем.
    member_name = str(member["name"]).casefold()
    for c in state.combatants:
        if c.vk_user_id == user_id or (
            c.vk_user_id is None and c.name.casefold() == member_name
        ):
            return f"Ты уже участвуешь в бою: {c.name}."

    char, inventory, spellcaster, weapon_name = _build_player_character(member)
    # Session hydration already restored this player's campaign inventory;
    # keep it when joining instead of replacing it with the sheet baseline.
    inventories = getattr(session, "inventories", {}) or {}
    spellcasters = getattr(session, "spellcasters", {}) or {}
    inventory = inventories.get(int(user_id), inventory)
    spellcaster = spellcasters.get(int(user_id), spellcaster)

    combatant = Combatant(
        name=char.name,
        side=CombatSide.PLAYER,
        character=char,
        inventory=inventory,
        spellcaster=spellcaster,
        vk_user_id=int(member["user_id"]),
        character_id=int(member["id"]),
    )
    roll_initiative(combatant)
    combatant.action_budget.reset_for_new_turn(combatant.character.speed)
    try:
        from engine.combat import get_feature_effects as _gfe

        combatant.flying = bool(_gfe(combatant.character, "flight"))
    except Exception:
        combatant.flying = False
    try:
        game_state = characters.get_game_state({"data": member.get("data") or {}})
        exhaustion = int(game_state.get("exhaustion") or 0)
    except Exception:
        exhaustion = 0
    if exhaustion > 0:
        combatant.conditions.append(
            ActiveCondition(
                condition_type=ConditionType.EXHAUSTION,
                source="sheet",
                exhaustion_level=min(6, exhaustion),
            )
        )

    # Keep the campaign session's character registries in sync with late
    # joiners; combat state remains the authoritative source for initiative.
    for attribute in ("characters", "inventories", "spellcasters"):
        if not isinstance(getattr(session, attribute, None), dict):
            setattr(session, attribute, {})
    session.characters[int(user_id)] = char
    session.inventories[int(user_id)] = inventory
    session.spellcasters[int(user_id)] = spellcaster
    character_ids = dict(getattr(session, "vk_character_ids", {}) or {})
    character_ids[int(user_id)] = int(member["id"])
    session.vk_character_ids = character_ids

    current_combatant = get_current_combatant(state)
    pending_roll = _get_pending(peer_id)
    state.combatants.append(combatant)
    state.combatants.sort(
        key=lambda c: (
            c.initiative,
            c.character.ability_scores.get(Ability.DEX),
        ),
        reverse=True,
    )

    if pending_roll:
        # Do not interrupt an attack/damage roll already in progress. Preserve
        # the current actor's index; a higher-initiative late joiner can act
        # once the pending action is resolved / on the next pass.
        state.current_turn_index = next(
            i for i, c in enumerate(state.combatants) if c is current_combatant
        )
    else:
        # If the new combatant rolled ahead of the current actor, they act next.
        for i, c in enumerate(state.combatants):
            if c.vk_user_id == user_id:
                if i <= state.current_turn_index:
                    state.current_turn_index = i
                break

    _persist(service, session, peer_id)
    current = get_current_combatant(state)
    return (
        f"⚔️ {combatant.name} вступает в бой (инициатива {combatant.initiative}).\n"
        f"Следующий ход: {current.name}."
    )


def _concentration_snapshot(state: CombatState) -> dict[int, tuple[str, str]]:
    snapshot: dict[int, tuple[str, str]] = {}
    for combatant in state.combatants:
        spellcaster = getattr(combatant, "spellcaster", None)
        spell = getattr(spellcaster, "concentration_spell", None) if spellcaster is not None else None
        if spell:
            snapshot[id(combatant)] = (combatant.name, str(spell))
    return snapshot


def _lost_concentration_messages(state: CombatState, before: dict[int, tuple[str, str]]) -> list[str]:
    messages: list[str] = []
    for combatant in state.combatants:
        previous = before.get(id(combatant))
        if not previous:
            continue
        spellcaster = getattr(combatant, "spellcaster", None)
        if spellcaster is not None and getattr(spellcaster, "concentration_spell", None) is None:
            record_combat_event(state, f"{combatant.name} теряет концентрацию на заклинании «{previous[1]}».")
            messages.append(f"💔 {combatant.name} теряет концентрацию: заклинание «{previous[1]}» развеивается.")
    return messages


def _count_weapon_attack(combatant) -> None:
    """Count one resolved weapon attack (final-miss paths in the VK flow)."""
    combatant.attacks_this_turn = int(getattr(combatant, "attacks_this_turn", 0) or 0) + 1


def _finish_or_extra_attack(peer_id: int, service, session, attacker, message: str) -> str:
    """End the turn, unless Extra Attack grants another weapon attack."""
    state = session.combat_state
    if (
        state is not None and state.is_active
        and attacks_remaining(attacker) > 0
        and any(c.side == CombatSide.ENEMY and c.is_alive and c.character.hp > 0 for c in state.combatants)
    ):
        attacker.action_budget.action_used = False
        _persist(service, session, peer_id)
        return (
            message
            + f"\n⚔️ Дополнительная атака! Осталось атак: {attacks_remaining(attacker)}. "
            "Команды: /бой атака ИМЯ_ПРОТИВНИКА или /бой пропустить."
        )
    return _finish_player_turn(peer_id, service, session, message)


def _finish_player_turn(peer_id: int, service, session, message: str) -> str:
    # Any pending physical roll belongs to the turn that just ended.
    _clear_pending(peer_id)
    state = session.combat_state
    if state is None:
        return message
    concentration_before = _concentration_snapshot(state)
    advance_turn(state)
    npc_messages = _run_npc_turns(session)
    ready_messages = _drain_ready_actions(session, state)
    concentration_messages = _lost_concentration_messages(state, concentration_before)
    save_messages = _drain_combat_messages(state)
    if not state.is_active:
        end_message = _finalize_if_needed(service, session, peer_id)
        return "\n\n".join(x for x in [message, *npc_messages, *ready_messages, *concentration_messages, *save_messages, end_message] if x)
    current = get_current_combatant(state)
    if current.side == CombatSide.PLAYER and any(
        c.condition_type == ConditionType.SHIELD_REACTION for c in current.conditions
    ):
        remove_condition(current.conditions, ConditionType.SHIELD_REACTION)
    if current.side == CombatSide.PLAYER and any(
        c.condition_type == ConditionType.COUNTERSPELL_READY for c in current.conditions
    ):
        remove_condition(current.conditions, ConditionType.COUNTERSPELL_READY)
    reaction_note = _open_reaction_from_state(peer_id, session, state)
    if reaction_note:
        npc_messages.append(reaction_note)
    _persist(service, session, peer_id)
    if current.side == CombatSide.PLAYER:
        turn_text = (
            f"➡️ Следующий ход: {current.name}.\n"
            f"Раунд {state.round_number}.\n"
            f"Команды: /бой атака ИМЯ_ПРОТИВНИКА, /бой защита, /бой отход, /бой помощь ИМЯ, /бой захват/толчок ИМЯ, /бой пропустить, /бой статус."
        )
    else:
        turn_text = f"Ожидается ход противника: {current.name}."
    return "\n\n".join(x for x in [message, *npc_messages, *ready_messages, *concentration_messages, *save_messages, turn_text] if x)


def _run_npc_turns(session) -> list[str]:
    """Run automatic turns: enemies and allied companions (Stage 10).

    Human players stop the loop (their action is awaited); companions act
    automatically with the scripted NPC brain, like enemies.
    """
    messages: list[str] = []
    state = session.combat_state
    guard = 0
    guard_limit = max(30, len(state.combatants) + 10) if state is not None else 30
    while state is not None and state.is_active and guard < guard_limit:
        current = get_current_combatant(state)
        is_companion = bool(getattr(current, "companion", False))
        if current.side == CombatSide.PLAYER and not is_companion:
            break
        guard += 1
        prefix = "🐾" if is_companion else "👹"
        if cannot_act_due_to_surprise(current.conditions):
            summary = f"{current.name} застигнут врасплох и пропускает первый ход."
            record_combat_event(state, summary)
            messages.append(f"{prefix} {summary}")
            advance_turn(state)
            continue
        if current.stat_block is not None:
            plan = decide_action_for(current, state, session.current_location)
            summary = execute_action_plan(current, plan, state, session.current_location)
        else:
            weapon = current.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
            summaries: list[str] = []
            first_attack = True
            while (
                isinstance(weapon, Weapon)
                and attacks_remaining(current) > 0
            ):
                target = min(
                    (
                        c for c in state.combatants
                        if c.side != current.side and c.is_alive
                        and not c.fled and c.character.hp > 0
                    ),
                    key=lambda c: (c.character.hp, c.character.ac),
                    default=None,
                )
                if target is None:
                    break
                result = resolve_attack(current, target, weapon, state=state, location=getattr(session, "current_location", None))
                if first_attack and not current.action_budget.action_used:
                    consume_action(current)
                first_attack = False
                if result.hit:
                    summaries.append(
                        f"{current.name} попадает по {target.name}: "
                        f"{result.damage} урона. ХП цели: {target.character.hp}/{target.character.max_hp}."
                    )
                else:
                    summaries.append(f"{current.name} промахивается по {target.name}.")
            if summaries:
                summary = " ".join(summaries)
            else:
                summary = f"{current.name} не может совершить атаку и пропускает ход."
                if not current.action_budget.action_used:
                    consume_action(current)
        record_combat_event(state, summary)
        messages.append(f"{prefix} {summary}")
        advance_turn(state)
    return messages


def _drain_combat_messages(state: CombatState) -> list[str]:
    result = []
    for save in state.pending_death_saves:
        outcome = "стабилизирован" if save.stabilized else "погиб" if save.died else "выжил"
        result.append(
            f"☠️ Спасбросок от смерти {save.character_name}: d20={save.roll} — {outcome}."
        )
    state.pending_death_saves.clear()
    result.extend(state.pending_legendary_summaries)
    state.pending_legendary_summaries.clear()
    for cue in state.pending_phase_narrations:
        if not cue.consumed:
            result.append(f"⚠️ {cue.combatant_name}: {cue.narrative_cue}")
            cue.consumed = True
    return result


def _journal_combat_loot(peer_id: int, summary) -> None:
    """Mirror a won fight into the typed journal (loot category, best effort).

    Peaceful NPCs killed in the fight are not "defeated enemies": they are
    left out of the victory line (the murder is journalled separately by
    :func:`bot.world_consequences.register_murder`).
    """
    killed = list(getattr(summary, "killed_enemies", []) or [])
    innocents = set(getattr(summary, "innocents_killed", []) or [])
    real_enemies = [name for name in killed if name not in innocents]
    if not real_enemies:
        return
    try:
        from app.campaign_memory import add_journal_entry

        add_journal_entry(
            int(peer_id),
            "лут",
            f"Побеждены противники: {', '.join(real_enemies)}. "
            f"Опыт каждому выжившему: {summary.xp_earned}.",
            str(DB_PATH),
        )
    except Exception:
        pass  # the journal must never break combat finalisation


def _quest_progress_for_defeats(peer_id: int, enemy_names: list[str]) -> str:
    """Закрыть цели «победить» по именам павших противников."""
    if not enemy_names:
        return ""
    try:
        from app.campaign_memory import current_campaign_id
        from app.quest_progress import format_progress_notes, record_progress

        campaign_id = current_campaign_id(int(peer_id), db_path=str(DB_PATH))
        if not campaign_id:
            return ""
        updates: list[dict] = []
        for name in enemy_names:
            updates.extend(
                record_progress(campaign_id, "defeat", str(name), db_path=str(DB_PATH))
            )
        return format_progress_notes(updates)
    except Exception:  # noqa: BLE001 — учёт заданий не должен ломать финал боя
        logger.warning("Quest progress after combat failed peer=%s", peer_id, exc_info=True)
        return ""


def _finalize_if_needed(service, session, peer_id: int) -> str:
    state = session.combat_state
    if state is None:
        return ""
    reason = state.end_reason or check_combat_end(state)
    if reason is None:
        return ""
    summary = finalize_combat(session, reason)
    _journal_combat_loot(peer_id, summary)
    _persist(service, session, peer_id)
    reason_ru = {
        "victory": "победа",
        "defeat": "поражение",
        "truce": "перемирие",
        "fled": "отступление",
    }.get(str(reason.value).casefold(), reason.value)
    innocents = list(getattr(summary, "innocents_killed", []) or [])
    real_enemies = [n for n in summary.killed_enemies if n not in set(innocents)]
    lines = [
        f"🏁 Бой завершён: {reason_ru}.",
        f"Побеждённые противники: {', '.join(real_enemies) or 'нет'}.",
        f"Опыт каждому выжившему: {summary.xp_earned}.",
    ]
    # Учёт заданий ведёт бот, а не игрок: павшие противники закрывают
    # цели вида «победить» без отдельной команды.
    quest_note = _quest_progress_for_defeats(peer_id, real_enemies)
    if quest_note:
        lines.append(quest_note)
    if innocents:
        lines.append(
            "☠️ Убийство мирных: " + ", ".join(innocents) + " — свидетели "
            "озлобились, а стража начала розыск."
        )
    return "\n".join(lines)
