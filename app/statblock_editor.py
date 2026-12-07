"""Structured validation and editing of imported NPC stat blocks.

Adventure import extracts stat blocks as free-form JSON from a document.
This module is the deterministic layer between that extraction and the
engine:

* ``normalize_stat_block_raw`` repairs common shape problems in imported
  data (Russian/legacy key aliases, Russian damage types and tiers,
  stringified numbers, ``ac``/``hp`` shorthands).
* ``validate_stat_block`` runs the real ``NPCStatBlock`` model and reports
  structured errors (``field`` + ``message``) instead of one opaque string,
  so the panel can show *which* field to fix.
* ``apply_stat_block_edits`` merges a structured edit (as sent by the panel
  form) into a raw block — top-level fields overwritten, attacks replaced
  by index or merged by name — and re-validates.
* ``stat_block_to_form`` flattens a block into editable form fields.
"""
from __future__ import annotations

import copy
from typing import Any

from pydantic import ValidationError

from engine.inventory import DamageType
from engine.npc_stat_block import NPCStatBlock

# Russian / legacy damage-type spellings -> engine values.
_DAMAGE_TYPE_ALIASES = {
    "колющий": "Piercing", "колющие": "Piercing", "piercing": "Piercing",
    "режущий": "Slashing", "режущие": "Slashing", "slashing": "Slashing",
    "дробящий": "Bludgeoning", "дробящие": "Bludgeoning", "bludgeoning": "Bludgeoning",
    "огонь": "Fire", "огненный": "Fire", "fire": "Fire",
    "холод": "Cold", "ледяной": "Cold", "cold": "Cold",
    "молния": "Lightning", "электричество": "Lightning", "lightning": "Lightning",
    "гром": "Thunder", "звук": "Thunder", "thunder": "Thunder",
    "яд": "Poison", "poisоn": "Poison", "poison": "Poison",
    "излучение": "Radiant", "свет": "Radiant", "radiant": "Radiant",
    "некрология": "Necrotic", "тёмная магия": "Necrotic", "necrotic": "Necrotic",
    "сила": "Force", "force": "Force",
    "кислота": "Acid", "acid": "Acid",
    "психический": "Psychic", "психика": "Psychic", "psychic": "Psychic",
}

_TIER_ALIASES = {
    "миньон": "minion", "minion": "minion", "обычный": "minion",
    "элитный": "elite", "elite": "elite", "ветеран": "elite",
    "босс": "boss", "boss": "boss", "главный": "boss",
}

_BEHAVIOR_ALIASES = {
    "агрессивный": "aggressive", "aggressive": "aggressive",
    "оборонительный": "defensive", "defensive": "defensive",
    "поддержка": "support", "support": "support",
    "тактический": "tactical", "тактичный": "tactical", "tactical": "tactical",
}

_TOP_LEVEL_ALIASES = {
    "armor_class": ("ac", "КД", "класс защиты", "класс_защиты"),
    "hit_points": ("hp", "хиты", "здоровье", "ХП"),
    "multiattack_count": ("multiattack", "мультиатака"),
    "challenge_rating": ("cr", "рейтинг угрозы", "опаснсть"),
    "creature_type": ("type", "тип существа", "тип"),
    "damage_resistances": ("resistances", "сопротивления"),
    "damage_immunities": ("immunities", "иммунитеты"),
    "damage_vulnerabilities": ("vulnerabilities", "уязвимости"),
}

_ATTACK_ALIASES = {
    "damage_dice": ("damage", "dice", "урон", "кости"),
    "damage_type": ("type", "тип урона", "тип"),
    "to_hit_bonus": ("to_hit", "bonus", "бонус", "бонус атаки"),
    "range_type": ("range", "дальность"),
}

_ABILITY_ALIASES = {
    "STR": ("str", "сила", "СИЛ"),
    "DEX": ("dex", "ловкость", "ЛОВ"),
    "CON": ("con", "телосложение", "выносливость", "ТЕЛ"),
    "INT": ("int", "интеллект", "ИНТ"),
    "WIS": ("wis", "мудрость", "МДР"),
    "CHA": ("cha", "харизма", "ХАР"),
}


def _canonical_damage_type(value: Any) -> Any:
    if isinstance(value, DamageType):
        return value.value
    text = str(value or "").strip()
    if not text:
        return value
    try:
        return DamageType(text).value
    except ValueError:
        return _DAMAGE_TYPE_ALIASES.get(text.casefold(), value)


def _coerce_int(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    text = str(value).strip().replace("−", "-")
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except ValueError:
            return value


def _rename_aliases(data: dict[str, Any], aliases: dict[str, tuple[str, ...]]) -> dict[str, Any]:
    out = dict(data)
    for canonical, names in aliases.items():
        if out.get(canonical) is not None:
            continue
        for name in names:
            if out.get(name) is not None:
                out[canonical] = out[name]
                break
    return out


def _normalize_attack(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    attack = _rename_aliases(raw, _ATTACK_ALIASES)
    if isinstance(attack.get("name"), str):
        attack["name"] = attack["name"].strip()
    if attack.get("damage_type") is not None:
        attack["damage_type"] = _canonical_damage_type(attack["damage_type"])
    for key in ("to_hit_bonus", "range_value"):
        if attack.get(key) is not None:
            attack[key] = _coerce_int(attack[key])
    range_type = str(attack.get("range_type") or "").strip().casefold()
    range_map = {"melee": "melee", "ближний": "melee", "мили": "melee",
                 "ranged": "ranged", "дальний": "ranged", "reach": "reach",
                 "досягаемость": "reach", "дистанция": "ranged"}
    if range_type in range_map:
        attack["range_type"] = range_map[range_type]
    return attack


def _normalize_effect(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    effect = dict(raw)
    if effect.get("damage_type") is not None:
        effect["damage_type"] = _canonical_damage_type(effect["damage_type"])
    for key in ("save_dc", "condition_duration_rounds"):
        if effect.get(key) is not None:
            effect[key] = _coerce_int(effect[key])
    return effect


def _normalize_abilities(raw: Any) -> Any:
    if isinstance(raw, dict):
        out: dict[str, Any] = {}
        lowered = {str(k).casefold(): v for k, v in raw.items()}
        for canonical, names in _ABILITY_ALIASES.items():
            value = raw.get(canonical)
            if value is None:
                for name in names:
                    value = lowered.get(name.casefold())
                    if value is not None:
                        break
            if value is not None:
                out[canonical] = _coerce_int(value)
        return out or raw
    return raw


def normalize_stat_block_raw(raw: Any) -> dict[str, Any] | None:
    """Repair common imported shapes; returns a plain dict (or None)."""
    if raw is None:
        return None
    if isinstance(raw, NPCStatBlock):
        return raw.model_dump(mode="json")
    if not isinstance(raw, dict):
        return None
    data = copy.deepcopy(raw)
    data = _rename_aliases(data, _TOP_LEVEL_ALIASES)
    for key in ("armor_class", "hit_points", "multiattack_count",
                "legendary_points_per_round", "aggression_threshold", "speed_ft"):
        if data.get(key) is not None:
            data[key] = _coerce_int(data[key])
    tier = str(data.get("tier") or "").strip().casefold()
    if tier in _TIER_ALIASES:
        data["tier"] = _TIER_ALIASES[tier]
    behavior = str(data.get("behavior_profile") or "").strip().casefold()
    if behavior in _BEHAVIOR_ALIASES:
        data["behavior_profile"] = _BEHAVIOR_ALIASES[behavior]
    if isinstance(data.get("ability_scores"), (dict,)):
        data["ability_scores"] = _normalize_abilities(data["ability_scores"])
    attacks = data.get("attacks")
    if isinstance(attacks, list):
        data["attacks"] = [_normalize_attack(a) for a in attacks]
    for list_key in ("damage_resistances", "damage_immunities", "damage_vulnerabilities"):
        values = data.get(list_key)
        if isinstance(values, list):
            data[list_key] = [_canonical_damage_type(v) for v in values]
        elif isinstance(values, str):
            data[list_key] = [_canonical_damage_type(values)]
    for ability_key in ("signature_abilities", "legendary_actions"):
        entries = data.get(ability_key)
        if isinstance(entries, list):
            cleaned = []
            for entry in entries:
                if isinstance(entry, dict):
                    entry = dict(entry)
                    if isinstance(entry.get("effects"), list):
                        entry["effects"] = [_normalize_effect(e) for e in entry["effects"]]
                cleaned.append(entry)
            data[ability_key] = cleaned
    phases = data.get("phases")
    if isinstance(phases, list):
        cleaned_phases = []
        for phase in phases:
            if isinstance(phase, dict):
                phase = dict(phase)
                for key in ("trigger_hp_percent", "attack_bonus", "save_bonus"):
                    if phase.get(key) is not None:
                        phase[key] = _coerce_int(phase[key])
            cleaned_phases.append(phase)
        data["phases"] = cleaned_phases
    # Drop unknown top-level keys the engine would reject outright.
    allowed = set(NPCStatBlock.model_fields)
    return {k: v for k, v in data.items() if k in allowed}


def _structured_errors(exc: ValidationError) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    for err in exc.errors():
        field = ".".join(str(part) for part in err.get("loc", ())) or "(stat_block)"
        errors.append({"field": field, "message": str(err.get("msg") or "Некорректное значение")})
    return errors


def validate_stat_block(raw: Any) -> dict[str, Any]:
    """Validate an imported/edited block; structured errors, never raises."""
    normalized = normalize_stat_block_raw(raw)
    if normalized is None:
        return {
            "valid": False,
            "errors": [{"field": "stat_block", "message": "Статблок отсутствует или не является объектом."}],
            "stat_block": None,
        }
    try:
        block = NPCStatBlock.model_validate(normalized)
    except ValidationError as exc:
        return {"valid": False, "errors": _structured_errors(exc), "stat_block": None}
    return {"valid": True, "errors": [], "stat_block": block.model_dump(mode="json")}


def _merge_attack(existing: Any, edit: Any) -> Any:
    if isinstance(edit, dict) and isinstance(existing, dict):
        merged = dict(existing)
        merged.update(edit)
        return merged
    return edit


def apply_stat_block_edits(raw: Any, edits: dict[str, Any]) -> dict[str, Any]:
    """Merge a structured panel edit into a raw block and re-validate.

    ``edits`` mirrors the stat-block shape. ``attacks`` entries with a
    ``name`` matching an existing attack merge into it, others append;
    use ``{"index": n, ...fields}`` to edit by position. Returns the same
    shape as :func:`validate_stat_block` plus the merged ``raw``.
    """
    if not isinstance(edits, dict):
        return {"valid": False,
                "errors": [{"field": "edits", "message": "Правки должны быть объектом."}],
                "stat_block": None, "raw": raw}
    base = normalize_stat_block_raw(raw) or {}
    merged = dict(base)
    for key, value in edits.items():
        if key == "attacks" and isinstance(value, list):
            attacks = [dict(a) if isinstance(a, dict) else a for a in merged.get("attacks") or []]
            for edit in value:
                if not isinstance(edit, dict):
                    attacks.append(edit)
                    continue
                edit = dict(edit)
                index = edit.pop("index", None)
                name = str(edit.get("name") or "").strip().casefold()
                target = None
                if isinstance(index, int) and 0 <= index < len(attacks):
                    target = index
                elif name:
                    for i, current in enumerate(attacks):
                        if isinstance(current, dict) and str(current.get("name") or "").casefold() == name:
                            target = i
                            break
                if target is None:
                    attacks.append(edit)
                else:
                    attacks[target] = _merge_attack(attacks[target], edit)
            merged["attacks"] = attacks
        elif key == "ability_scores" and isinstance(value, dict) and isinstance(merged.get("ability_scores"), dict):
            scores = dict(merged["ability_scores"])
            scores.update(value)
            merged["ability_scores"] = scores
        else:
            merged[key] = value
    result = validate_stat_block(merged)
    result["raw"] = normalize_stat_block_raw(merged)
    return result


def stat_block_to_form(block: NPCStatBlock | dict[str, Any] | None) -> dict[str, Any]:
    """Flatten a block into form fields for the panel editor."""
    if block is None:
        return {
            "tier": "minion", "archetype": "", "armor_class": None,
            "hit_points": None, "challenge_rating": None, "creature_type": "",
            "size": "", "speed_ft": 30, "multiattack_count": 1,
            "behavior_profile": "aggressive", "attacks": [],
            "damage_resistances": [], "damage_immunities": [],
            "damage_vulnerabilities": [], "ability_scores": {},
        }
    if isinstance(block, dict):
        validated = validate_stat_block(block)
        data = validated["stat_block"] if validated["stat_block"] else normalize_stat_block_raw(block) or {}
    else:
        data = block.model_dump(mode="json")
    return {
        "tier": data.get("tier") or "minion",
        "archetype": data.get("archetype") or "",
        "armor_class": data.get("armor_class"),
        "hit_points": data.get("hit_points"),
        "challenge_rating": data.get("challenge_rating"),
        "creature_type": data.get("creature_type") or "",
        "size": data.get("size") or "",
        "speed_ft": data.get("speed_ft", 30),
        "multiattack_count": data.get("multiattack_count", 1),
        "behavior_profile": data.get("behavior_profile") or "aggressive",
        "attacks": data.get("attacks") or [],
        "damage_resistances": data.get("damage_resistances") or [],
        "damage_immunities": data.get("damage_immunities") or [],
        "damage_vulnerabilities": data.get("damage_vulnerabilities") or [],
        "ability_scores": data.get("ability_scores") or {},
    }
