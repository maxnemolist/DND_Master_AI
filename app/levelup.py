"""Level-up choices: ability score improvements (ASI) and feats.

When XP crosses a level that grants an ASI, a pending choice is recorded
instead of silently skipping it. The player picks via VK
``/уровень выбрать ...`` (or the panel later); everything else a level
grants (class/subclass features) is automatic and simply reported in the
level-up message.

Choices are stored per character in ``level_up_choices``. Applying a
choice edits the character *sheet* (ability scores live there, not in the
campaign overlay) and shifts derived bonuses by the modifier delta, so
existing adjustments (magic weapon bonuses etc.) are preserved.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app import characters

ABILITY_CODES = ("STR", "DEX", "CON", "INT", "WIS", "CHA")
_ABILITY_WORD = {
    "STR": "strength", "DEX": "dexterity", "CON": "constitution",
    "INT": "intelligence", "WIS": "wisdom", "CHA": "charisma",
}
_ABILITY_RU = {
    "STR": ("сил", "сила", "str"), "DEX": ("лов", "ловкость", "dex"),
    "CON": ("тел", "телосложение", "con"), "INT": ("инт", "интеллект", "int"),
    "WIS": ("мдр", "мудрость", "wis"), "CHA": ("хар", "харизма", "cha"),
}

# ASI levels per class (2024/PHB): default set, fighter and rogue get extras.
DEFAULT_ASI_LEVELS = (4, 8, 12, 16, 19)
ASI_LEVELS_BY_CLASS = {
    "FIGHTER": (4, 6, 8, 12, 14, 16, 19),
    "ROGUE": (4, 8, 10, 12, 16, 19),
}

# Feats offered instead of an ASI. Effects are intentionally limited to
# mechanics the existing sheet/combat layers already understand.
FEATS: tuple[dict[str, Any], ...] = (
    {"id": "tough", "name": "Крепкий",
     "description": "+1 к ТЕЛ и +2 к максимуму хитов за уровень (включая прошлые)"},
    {"id": "alert", "name": "Бдительный",
     "description": "+5 к инициативе"},
    {"id": "athlete", "name": "Атлет",
     "description": "+1 к СИЛ; подъём без потери скорости включён в черту"},
    {"id": "keen", "name": "Острый ум",
     "description": "+1 к ИНТ"},
)
FEAT_BY_ID = {f["id"]: f for f in FEATS}


def _db_path() -> str:
    return str(characters.DB_PATH)


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(_db_path(), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_levelup() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS level_up_choices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                campaign_id TEXT NOT NULL DEFAULT '',
                level INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                applied_json TEXT NOT NULL DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                applied_at DATETIME,
                UNIQUE(character_id, campaign_id, level)
            )"""
        )


def _class_enum(class_raw: Any):
    from app.vk_combat import _CLASS_ALIASES

    wanted = str(class_raw or "").strip().casefold()
    for alias, candidate in _CLASS_ALIASES.items():
        if str(alias).casefold() == wanted:
            return candidate
    return None


def asi_levels_for_class(class_raw: Any) -> tuple[int, ...]:
    member = _class_enum(class_raw)
    if member is not None:
        return ASI_LEVELS_BY_CLASS.get(member.name, DEFAULT_ASI_LEVELS)
    return DEFAULT_ASI_LEVELS


def granted_features(class_raw: Any, subclass_raw: Any, from_level: int, to_level: int) -> list[str]:
    """Feature names automatically granted between two levels (exclusive..inclusive)."""
    from engine.character import CLASS_FEATURES, SUBCLASS_FEATURES, resolve_subclass_key

    member = _class_enum(class_raw)
    if member is None:
        return []
    names: list[str] = []
    for feature in CLASS_FEATURES.get(member, []):
        if from_level < feature.level_requirement <= to_level and feature.name not in names:
            names.append(feature.name)
    subclass_key = resolve_subclass_key(member, subclass_raw)
    if subclass_key:
        for feature in SUBCLASS_FEATURES.get((member, subclass_key), []):
            if from_level < feature.level_requirement <= to_level and feature.name not in names:
                names.append(feature.name)
    return names


def _character_class_and_level(vk_user_id: int, character_id: int, peer_id: int | None = None):
    row = characters.get_character(vk_user_id, character_id, peer_id=peer_id)
    if not row:
        return None, None, 1
    try:
        data = json.loads(row[2])
    except (TypeError, ValueError):
        return None, None, 1
    game_state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
    try:
        level = int(data.get("level") or game_state.get("level") or 1)
    except (TypeError, ValueError):
        level = 1
    return data.get("class") or "", data.get("subclass") or "", max(1, min(20, level))


def register_choices(
    vk_user_id: int, character_id: int, from_level: int, to_level: int,
    *, campaign_id: str = "",
) -> list[dict[str, Any]]:
    """Create pending ASI choices for levels crossed (from_level, to_level]."""
    init_levelup()
    class_raw, _subclass, _lvl = _character_class_and_level(vk_user_id, character_id)
    created: list[dict[str, Any]] = []
    with connect() as db:
        for level in asi_levels_for_class(class_raw):
            if not (from_level < level <= to_level):
                continue
            cursor = db.execute(
                """INSERT OR IGNORE INTO level_up_choices
                       (vk_user_id, character_id, campaign_id, level)
                   VALUES (?, ?, ?, ?)""",
                (int(vk_user_id), int(character_id), campaign_id or "", int(level)),
            )
            if cursor.rowcount:
                created.append({
                    "id": int(cursor.lastrowid), "level": int(level),
                    "character_id": int(character_id),
                })
    return created


def backfill_choices(
    vk_user_id: int, character_id: int, *, campaign_id: str = "", peer_id: int | None = None
) -> list[dict[str, Any]]:
    """Register choices for ASI levels the character already passed (legacy chars)."""
    _cls, _sub, level = _character_class_and_level(vk_user_id, character_id, peer_id=peer_id)
    return register_choices(vk_user_id, character_id, 1, level, campaign_id=campaign_id)


def pending_choices(
    vk_user_id: int, character_id: int, *, campaign_id: str | None = None
) -> list[dict[str, Any]]:
    init_levelup()
    with connect() as db:
        if campaign_id is None:
            rows = db.execute(
                """SELECT * FROM level_up_choices
                   WHERE vk_user_id=? AND character_id=? AND status='pending'
                   ORDER BY level""",
                (int(vk_user_id), int(character_id)),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT * FROM level_up_choices
                   WHERE vk_user_id=? AND character_id=? AND campaign_id=? AND status='pending'
                   ORDER BY level""",
                (int(vk_user_id), int(character_id), campaign_id),
            ).fetchall()
    return [dict(r) for r in rows]


def _ability_code_from_text(token: str) -> str | None:
    cleaned = token.strip().casefold().strip("+0123456789")
    if not cleaned:
        return None
    for code, names in _ABILITY_RU.items():
        if cleaned == code.casefold() or cleaned in names:
            return code
    return None


def parse_selection(text: str) -> dict[str, Any]:
    """Parse `/уровень выбрать ...` text into an applicable choice dict."""
    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("Укажи выбор: +2 СИЛ, +1 СИЛ ТЕЛ или черта <название>.")
    tokens = cleaned.replace(",", " ").split()
    lowered = cleaned.casefold()
    # Feat by id or Russian name.
    for feat in FEATS:
        if lowered == feat["id"] or feat["name"].casefold() in lowered or feat["id"] in lowered:
            if lowered.startswith(("черта", "feat")) or feat["name"].casefold() in lowered or lowered == feat["id"]:
                return {"kind": "feat", "feat": feat["id"]}
    # +2 X
    if tokens and tokens[0] in ("+2", "2"):
        if len(tokens) != 2:
            raise ValueError("Формат: +2 СИЛ (или STR) — одна характеристика.")
        code = _ability_code_from_text(tokens[1])
        if code is None:
            raise ValueError(f"Неизвестная характеристика «{tokens[1]}».")
        return {"kind": "asi", "bonuses": {code: 2}}
    # +1 X Y
    if tokens and tokens[0] in ("+1", "1"):
        codes = [_ability_code_from_text(tok) for tok in tokens[1:3]]
        if len(codes) < 2 or any(c is None for c in codes) or codes[0] == codes[1]:
            raise ValueError("Формат: +1 СИЛ ТЕЛ — две разные характеристики.")
        return {"kind": "asi", "bonuses": {codes[0]: 1, codes[1]: 1}}
    # Bare ability name means +2 to it.
    code = _ability_code_from_text(tokens[0]) if tokens else None
    if code is not None:
        return {"kind": "asi", "bonuses": {code: 2}}
    raise ValueError("Формат: /уровень выбрать +2 СИЛ | +1 СИЛ ТЕЛ | черта Крепкий")


def _race_enum(race_raw: Any):
    from app.vk_combat import _RACE_ALIASES

    wanted = str(race_raw or "").strip().casefold()
    for alias, candidate in _RACE_ALIASES.items():
        if str(alias).casefold() == wanted:
            return candidate
    return None


def _sync_feature_texts(data: dict[str, Any], level_now: int) -> None:
    """Rebuild features/racial-trait texts for builder-made sheets.

    Imported Dice20/PDF sheets keep their own texts; builder sheets get
    catalog texts for their current level so level-ups actually show the
    granted features on the sheet (previously frozen at level-1 content).
    """
    sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else None
    if sheet is None or sheet.get("source") != "builder":
        return
    from engine.character import (
        CLASS_FEATURES,
        RACIAL_FEATURES,
        SUBCLASS_FEATURES,
        resolve_subclass_key,
    )

    def line(feature) -> str:
        return f"{feature.name} — {feature.description}".strip(" —")

    race = _race_enum(data.get("race"))
    racial = list(RACIAL_FEATURES.get(race, [])) if race is not None else []
    member = _class_enum(data.get("class"))
    class_features: list = []
    subclass_features: list = []
    if member is not None:
        class_features = [f for f in CLASS_FEATURES.get(member, []) if f.level_requirement <= level_now]
        subclass_key = resolve_subclass_key(member, str(data.get("subclass") or ""))
        if subclass_key:
            subclass_features = [
                f for f in SUBCLASS_FEATURES.get((member, subclass_key), [])
                if f.level_requirement <= level_now
            ]
    all_class = class_features + subclass_features
    data["racial_traits"] = "\n".join(line(f) for f in racial)
    data["features"] = "\n".join(line(f) for f in all_class)
    sheet["racial_traits"] = [line(f) for f in racial]
    sheet["features"] = [line(f) for f in all_class]
    sheet["feature_details"] = [
        {
            "id": f"{f.source.value}-{f.name.casefold().replace(' ', '-')}",
            "name": f.name,
            "level": int(getattr(f, "level_requirement", 1) or 1),
            "source": str(getattr(f, "source_name", "") or ""),
            "description": f.description,
            "resource": None,
            "activation": [],
        }
        for f in [*racial, *all_class]
    ]


def _sync_builder_resources(data: dict[str, Any], scores: dict[str, int], level_now: int) -> None:
    """Refresh limited-use resource pools (Rage, Second Wind, ...) by level."""
    sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else None
    if sheet is None or sheet.get("source") != "builder":
        return
    member = _class_enum(data.get("class"))
    if member is None:
        return
    try:
        from app.character_builder import builder_resources
    except Exception:
        return
    fresh = builder_resources(member, scores, level_now)
    if not fresh:
        return
    existing = {
        str(r.get("name")): r
        for r in (sheet.get("resources") or [])
        if isinstance(r, dict) and r.get("name")
    }
    synced: list[dict[str, Any]] = []
    for entry in fresh:
        old = existing.get(str(entry["name"]))
        used = 0
        if old is not None:
            try:
                used = max(0, int(old.get("max") or 0) - int(old.get("current") or 0))
            except (TypeError, ValueError):
                used = 0
        entry = dict(entry)
        entry["used"] = used
        entry["current"] = max(0, int(entry["max"]) - used)
        synced.append(entry)
    sheet["resources"] = synced
    data["resources"] = synced
    state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
    if isinstance(state, dict):
        state["resources"] = synced
        data["game_state"] = state


def _sheet_armor_kind(
    data: dict[str, Any],
    old_scores: dict[str, int] | None = None,
) -> str:
    """Armor category for AC delta computation, from sheet inventory/equipment."""
    try:
        from app.character_builder import ARMORS
    except Exception:
        return "none"
    by_name = {a["name"].casefold(): a["kind"] for a in ARMORS}
    sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
    if str(sheet.get("armor_kind") or ""):
        return str(sheet["armor_kind"])
    for item in sheet.get("inventory") or []:
        if not isinstance(item, dict) or not item.get("equipped"):
            continue
        if str(item.get("category") or "").casefold() != "armor":
            continue
        name = str(item.get("name") or "").strip()
        if name.casefold() == "щит":
            continue
        if name.casefold() in by_name:
            return by_name[name.casefold()]
    equipment = str(data.get("equipment") or "").casefold()
    for armor_name, kind in by_name.items():
        if armor_name in equipment:
            return kind
    # Sheets built before armor_kind was recorded have no armor row for
    # unarmored defense: detect it by matching the stored AC formula.
    stored_kind = str(sheet.get("armor_kind") or "")
    if stored_kind:
        return stored_kind
    if old_scores:
        def _m(code):
            return (int(old_scores.get(code, 10)) - 10) // 2

        try:
            stored_ac = int(data.get("armor_class") or sheet.get("armor_class") or 0)
        except (TypeError, ValueError):
            stored_ac = 0
        member = _class_enum(data.get("class"))
        member_name = getattr(member, "name", "")
        if member_name == "BARBARIAN" and stored_ac == 10 + _m("DEX") + _m("CON"):
            return "unarmored_barbarian"
        if member_name == "MONK" and stored_ac == 10 + _m("DEX") + _m("WIS"):
            return "unarmored_monk"
    return "none"


def recompute_derived(
    data: dict[str, Any],
    old_scores: dict[str, int],
    new_scores: dict[str, int],
    *,
    old_level: int | None = None,
    new_level: int | None = None,
) -> None:
    """Recompute every derived sheet value after scores and/or level change.

    Skills, saves, attacks, initiative, passive perception, proficiency
    bonus, AC (by armor kind), HP (from CON change) and hit dice are all
    brought back in sync with the new scores/level.
    """
    from engine.character import CLASS_SAVING_THROWS, compute_proficiency_bonus

    def mod(score: Any) -> int:
        try:
            return (int(score) - 10) // 2
        except (TypeError, ValueError):
            return 0

    try:
        level_now = int(new_level or data.get("level") or 1)
    except (TypeError, ValueError):
        level_now = 1
    level_now = max(1, min(20, level_now))
    try:
        level_before = int(old_level or level_now)
    except (TypeError, ValueError):
        level_before = level_now
    prof_new = compute_proficiency_bonus(level_now)
    prof_old = compute_proficiency_bonus(max(1, min(20, level_before)))
    deltas = {code: mod(new_scores[code]) - mod(old_scores[code]) for code in ABILITY_CODES}
    old_mods = {code: mod(old_scores[code]) for code in ABILITY_CODES}
    new_mods = {code: mod(new_scores[code]) for code in ABILITY_CODES}

    if new_level is not None:
        data["level"] = str(level_now)
    data["proficiency_bonus"] = f"+{prof_new}"

    _sync_feature_texts(data, level_now)
    _sync_builder_resources(data, new_scores, level_now)
    sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else None
    if sheet is not None:
        scores = sheet.get("ability_scores") if isinstance(sheet.get("ability_scores"), dict) else {}
        mods = sheet.get("ability_modifiers") if isinstance(sheet.get("ability_modifiers"), dict) else {}
        for code in ABILITY_CODES:
            word = _ABILITY_WORD[code]
            scores[word] = int(new_scores[code])
            mods[word] = new_mods[code]
        sheet["ability_scores"] = scores
        sheet["ability_modifiers"] = mods
        sheet["proficiency_bonus"] = prof_new
        if new_level is not None:
            sheet["level"] = level_now
            size = sheet.get("hit_die_size")
            if not size:
                import re as _re

                m = _re.search(r"d\s*(\d+)", str(data.get("hit_dice") or sheet.get("hit_dice") or ""))
                size = int(m.group(1)) if m else 8
            sheet["hit_dice"] = f"{level_now}d{int(size)}"
            data["hit_dice"] = sheet["hit_dice"]
        # Skills: full recompute from flags.
        perception_bonus = None
        for skill in sheet.get("skills") or []:
            if not isinstance(skill, dict):
                continue
            word = str(skill.get("ability") or "strength")
            code = next((c for c, w in _ABILITY_WORD.items() if w == word), "STR")
            bonus = new_mods[code]
            if skill.get("proficient"):
                bonus += prof_new * (2 if skill.get("expertise") else 1)
            skill["bonus"] = bonus
            if skill.get("name") == "Восприятие":
                perception_bonus = bonus
        if isinstance(sheet.get("skills"), list) and sheet["skills"]:
            data["skills"] = {
                str(s["name"]): f"{int(s['bonus']):+d}"
                for s in sheet["skills"]
                if isinstance(s, dict) and s.get("name") and isinstance(s.get("bonus"), (int, float))
            }
        # Saving throws: recompute from class proficiencies when known.
        member = _class_enum(data.get("class"))
        labels = {"STR": "СИЛ", "DEX": "ЛОВ", "CON": "ТЕЛ", "INT": "ИНТ", "WIS": "МДР", "CHA": "ХАР"}
        saves = sheet.get("saving_throws") if isinstance(sheet.get("saving_throws"), dict) else {}
        if member is not None and hasattr(member, "name"):
            prof_saves = {a.name for a in CLASS_SAVING_THROWS.get(member, ())}
            for code, label in labels.items():
                saves[label] = f"{new_mods[code] + (prof_new if code in prof_saves else 0):+d}"
        else:
            for code, label in labels.items():
                if label in saves:
                    try:
                        saves[label] = f"{int(str(saves[label]).replace('+', '')) + deltas[code]:+d}"
                    except (TypeError, ValueError):
                        pass
        sheet["saving_throws"] = saves
        data["saving_throws"] = saves
        # Attacks: preserve each attack's own adjustment, swap mod/prof.
        for attack in sheet.get("attacks") or []:
            if not isinstance(attack, dict):
                continue
            word = str(attack.get("ability") or "strength")
            code = next((c for c, w in _ABILITY_WORD.items() if w == word), "STR")
            if isinstance(attack.get("attack_bonus"), (int, float)):
                adjustment = int(attack["attack_bonus"]) - old_mods[code] - (prof_old if attack.get("proficient") else 0)
                attack["attack_bonus"] = new_mods[code] + adjustment + (prof_new if attack.get("proficient") else 0)
        if sheet.get("attacks"):
            data["attacks"] = sheet["attacks"]
        # Initiative & passive perception.
        adjust = int(data.get("initiative_bonus_adjust") or 0)
        initiative = new_mods["DEX"] + adjust
        sheet["initiative"] = initiative
        data["initiative"] = f"{initiative:+d}"
        passive = 10 + (perception_bonus if perception_bonus is not None else new_mods["WIS"])
        sheet["passive_perception"] = passive
        data["passive_perception"] = str(passive)

    # AC delta by armor kind.
    kind = _sheet_armor_kind(data, old_scores)
    if kind == "heavy":
        ac_delta = 0
    elif kind == "medium":
        ac_delta = min(new_mods["DEX"], 2) - min(old_mods["DEX"], 2)
    elif kind == "unarmored_barbarian":
        ac_delta = deltas["DEX"] + deltas["CON"]
    elif kind == "unarmored_monk":
        ac_delta = deltas["DEX"] + deltas["WIS"]
    else:  # light / none
        ac_delta = deltas["DEX"]
    if ac_delta:
        for holder in (data, sheet or {}):
            raw_ac = holder.get("armor_class")
            if raw_ac not in (None, ""):
                try:
                    holder["armor_class"] = str(int(raw_ac) + ac_delta) if isinstance(raw_ac, str) else int(raw_ac) + ac_delta
                except (TypeError, ValueError):
                    pass

    # HP from CON modifier change (retroactive per level).
    con_delta = deltas["CON"]
    if con_delta:
        hp_gain = con_delta * level_now
        state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
        if state.get("max_hp") is not None:
            try:
                state["max_hp"] = int(state["max_hp"]) + hp_gain
                state["current_hp"] = max(0, min(int(state["max_hp"]), int(state.get("current_hp") or 0) + hp_gain))
                data["game_state"] = state
            except (TypeError, ValueError):
                pass
        if data.get("max_hp") not in (None, ""):
            try:
                data["max_hp"] = str(int(data["max_hp"]) + hp_gain)
                data["hp"] = str(max(0, min(int(data["max_hp"]), int(data.get("hp") or 0) + hp_gain)))
            except (TypeError, ValueError):
                pass
        if sheet is not None and isinstance(data.get("game_state"), dict):
            gs = data["game_state"]
            if gs.get("max_hp") is not None:
                sheet["max_hp"] = gs["max_hp"]
                sheet["current_hp"] = gs.get("current_hp")


def _recompute_after_asi(data, old_scores, new_scores):
    recompute_derived(data, old_scores, new_scores)


def recompute_sheet_for_level(vk_user_id: int, character_id: int, old_level: int, new_level: int) -> bool:
    """Sync sheet derived values after a level change (proficiency etc.)."""
    def mutate(data: dict[str, Any]) -> None:
        scores: dict[str, int] = {}
        for code in ABILITY_CODES:
            word = _ABILITY_WORD[code]
            raw = data.get(word)
            if raw in (None, ""):
                sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
                raw = (sheet.get("ability_scores") or {}).get(word, 10)
            try:
                scores[code] = int(raw)
            except (TypeError, ValueError):
                scores[code] = 10
        recompute_derived(data, scores, scores, old_level=old_level, new_level=new_level)

    ok, _result = characters.update_character_data(vk_user_id, character_id, mutate)
    return bool(ok)


def apply_choice(
    vk_user_id: int, character_id: int, selection: str, *, campaign_id: str = ""
) -> tuple[bool, str]:
    """Apply the oldest pending choice for a character from player text."""
    init_levelup()
    try:
        parsed = parse_selection(selection)
    except ValueError as exc:
        return False, str(exc)
    with connect() as db:
        row = db.execute(
            """SELECT * FROM level_up_choices
               WHERE vk_user_id=? AND character_id=? AND campaign_id=? AND status='pending'
               ORDER BY level LIMIT 1""",
            (int(vk_user_id), int(character_id), campaign_id or ""),
        ).fetchone()
        if row is None:
            # Fall back to any-scope pending (legacy registration).
            row = db.execute(
                """SELECT * FROM level_up_choices
                   WHERE vk_user_id=? AND character_id=? AND status='pending'
                   ORDER BY level LIMIT 1""",
                (int(vk_user_id), int(character_id)),
            ).fetchone()
        if row is None:
            return False, "Нет ожидающих улучшений характеристик. Повысь уровень опытом — выбор появится сам."
        choice_id = int(row["id"])
        choice_level = int(row["level"])

    bonuses: dict[str, int] = {}
    feat_id: str | None = None
    if parsed["kind"] == "asi":
        bonuses = dict(parsed["bonuses"])
    else:
        feat_id = str(parsed["feat"])
        if feat_id == "tough":
            bonuses = {"CON": 1}
        elif feat_id == "athlete":
            bonuses = {"STR": 1}
        elif feat_id == "keen":
            bonuses = {"INT": 1}
        elif feat_id == "alert":
            bonuses = {}

    applied: dict[str, Any] = {"kind": parsed["kind"], "bonuses": bonuses, "feat": feat_id, "level": choice_level}

    def mutate(data: dict[str, Any]) -> None:
        old_scores: dict[str, int] = {}
        for code in ABILITY_CODES:
            word = _ABILITY_WORD[code]
            raw = data.get(word)
            if raw in (None, ""):
                sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
                raw = (sheet.get("ability_scores") or {}).get(word, 10)
            try:
                old_scores[code] = int(raw)
            except (TypeError, ValueError):
                old_scores[code] = 10
        new_scores = {
            code: old_scores[code] + int(bonuses.get(code, 0)) for code in ABILITY_CODES
        }
        for code, value in new_scores.items():
            if value > 20:
                raise ValueError(f"Характеристика {code} не может превышать 20.")
        if feat_id == "alert":
            data["initiative_bonus_adjust"] = int(data.get("initiative_bonus_adjust") or 0) + 5
        for code in ABILITY_CODES:
            data[_ABILITY_WORD[code]] = str(new_scores[code])
        try:
            _lvl_now = int(data.get("level") or choice_level)
        except (TypeError, ValueError):
            _lvl_now = choice_level
        recompute_derived(data, old_scores, new_scores, old_level=_lvl_now, new_level=_lvl_now)
        # Tough: CON increase already shifted bonuses; add +2 HP per level.
        if feat_id == "tough":
            try:
                level_now = int(data.get("level") or 1)
            except (TypeError, ValueError):
                level_now = choice_level
            # CON-modifier HP is already handled by recompute_derived.
            hp_gain = 2 * max(1, min(20, level_now))
            state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
            if state.get("max_hp") is not None:
                state["max_hp"] = int(state["max_hp"]) + hp_gain
                state["current_hp"] = min(int(state["max_hp"]), int(state.get("current_hp") or 0) + hp_gain)
                data["game_state"] = state
            if data.get("max_hp") not in (None, ""):
                try:
                    data["max_hp"] = str(int(data["max_hp"]) + hp_gain)
                    data["hp"] = str(min(int(data["max_hp"]), int(data.get("hp") or 0) + hp_gain))
                except (TypeError, ValueError):
                    pass
            sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
            if sheet.get("max_hp") is not None:
                sheet["max_hp"] = int(sheet["max_hp"]) + hp_gain
                sheet["current_hp"] = min(int(sheet["max_hp"]), int(sheet.get("current_hp") or 0) + hp_gain)
        if feat_id:
            feat = FEAT_BY_ID[feat_id]
            builder = data.get("builder") if isinstance(data.get("builder"), dict) else {}
            chosen = list(builder.get("chosen_feats") or [])
            if feat["name"] not in chosen:
                chosen.append(feat["name"])
            builder["chosen_feats"] = chosen
            data["builder"] = builder
            feats_text = str(data.get("feats") or "")
            if feat["name"] not in feats_text:
                data["feats"] = (feats_text + "\n" + feat["name"]).strip()
            sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
            sheet_feats = list(sheet.get("feats") or [])
            if feat["name"] not in sheet_feats:
                sheet_feats.append(feat["name"])
            sheet["feats"] = sheet_feats

    try:
        ok, result = characters.update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, "Персонаж не найден."
    with connect() as db:
        db.execute(
            """UPDATE level_up_choices
               SET status='applied', applied_json=?, applied_at=CURRENT_TIMESTAMP
               WHERE id=?""",
            (json.dumps(applied, ensure_ascii=False), choice_id),
        )
    if parsed["kind"] == "asi":
        desc = ", ".join(f"{code} +{v}" for code, v in bonuses.items())
        return True, f"⬆ Улучшение за {choice_level} уровень применено: {desc}."
    feat = FEAT_BY_ID[str(feat_id)]
    return True, f"⬆ За {choice_level} уровень выбрана черта «{feat['name']}»: {feat['description']}."


def format_pending(vk_user_id: int, character_id: int, *, campaign_id: str = "") -> str:
    pending = pending_choices(vk_user_id, character_id, campaign_id=campaign_id or None)
    if campaign_id:
        pending = pending_choices(vk_user_id, character_id, campaign_id=campaign_id)
    if not pending:
        return "Ожидающих улучшений характеристик нет. Они появятся на 4, 8, 12, 16 и 19 уровнях (у бойца раньше, у плута — на 10-м тоже)."
    lines = ["⬆ Доступны улучшения характеристик:"]
    feat_names = ", ".join(f["name"] for f in FEATS)
    for choice in pending:
        lines.append(
            f"- Уровень {choice['level']}: /уровень выбрать +2 СИЛ | +1 СИЛ ТЕЛ | черта <название>"
        )
    lines.append(f"Черты на выбор: {feat_names}.")
    return "\n".join(lines)


def format_grants(class_raw: Any, subclass_raw: Any, from_level: int, to_level: int) -> str:
    """Human lines for features automatically granted between levels."""
    names = granted_features(class_raw, subclass_raw, from_level, to_level)
    from engine.character import CLASS_FEATURES, SUBCLASS_FEATURES, resolve_subclass_key

    member = _class_enum(class_raw)
    lines: list[str] = []
    if member is None:
        return ""
    for level in range(from_level + 1, to_level + 1):
        gained = [f.name for f in CLASS_FEATURES.get(member, []) if f.level_requirement == level]
        key = resolve_subclass_key(member, subclass_raw)
        if key:
            gained += [f.name for f in SUBCLASS_FEATURES.get((member, key), []) if f.level_requirement == level]
        if gained:
            lines.append(f"🎁 {level} уровень: " + ", ".join(gained))
    return "\n".join(lines)
