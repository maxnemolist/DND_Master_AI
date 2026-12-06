"""Read-only adapters from legacy character saves to the unified state contract.

The adapter deliberately does not write to SQLite, mutate input dictionaries,
or coerce imported characters into the narrower SRD engine Character model.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


ABILITY_KEYS = (
    "strength", "dexterity", "constitution",
    "intelligence", "wisdom", "charisma",
)
LEGACY_ABILITY_FIELDS = {
    "strength": "text_23ewgq",
    "dexterity": "text_26ccgh",
    "constitution": "text_28owjh",
    "intelligence": "text_24rqar",
    "wisdom": "text_25blbj",
    "charisma": "text_27jhio",
}


class UnifiedCharacterState(BaseModel):
    """Loss-aware, source-neutral read model for a player character."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    character_id: str
    owner_id: str | None = None
    source: Literal["vk_pdf", "vk_dice20", "realmai"]
    name: str
    race: str | None = None
    character_class: str | None = None
    subclass: str | None = None
    level: int | None = None
    ability_scores: dict[str, int] = Field(default_factory=dict)
    current_hp: int | None = None
    max_hp: int | None = None
    temporary_hp: int | None = None
    armor_class: int | None = None
    speed: int | None = None
    initiative: int | None = None
    currency: dict[str, int] = Field(default_factory=dict)
    resources: list[dict[str, Any]] = Field(default_factory=list)
    spell_slots: list[int] = Field(default_factory=list)
    used_spell_slots: list[int] = Field(default_factory=list)
    inventory: list[dict[str, Any]] = Field(default_factory=list)
    conditions: list[dict[str, Any]] = Field(default_factory=list)
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    raw_source: dict[str, Any] = Field(default_factory=dict)


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _integer(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    match = re.fullmatch(r"\s*([+-]?\d+)\s*", str(value))
    return int(match.group(1)) if match else None


def _hp_pair(value: Any) -> tuple[int | None, int | None]:
    """Parse only explicit HP notation; never inspect AC or unrelated fields."""
    if value is None:
        return None, None
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", str(value))
    if match:
        return int(match.group(1)), int(match.group(2))
    return _integer(value), None


def _first_int(*values: Any) -> int | None:
    for value in values:
        parsed = _integer(value)
        if parsed is not None:
            return parsed
    return None


def _ability_scores(data: dict[str, Any]) -> dict[str, int]:
    raw = _mapping(data.get("ability_scores"))
    fields = _mapping(data.get("fields"))
    result: dict[str, int] = {}
    for key in ABILITY_KEYS:
        value = _first_int(
            raw.get(key),
            data.get(key),
            fields.get(LEGACY_ABILITY_FIELDS[key]),
        )
        if value is not None:
            result[key] = value
    return result


def _inventory(data: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    sheet = _mapping(data.get("dice20_sheet"))
    source = _mapping(data.get("dice20_export"))
    source_character = _mapping(source.get("character"))
    candidates = (
        sheet.get("inventory"),
        source_character.get("inventory"),
        data.get("inventory_items"),
    )
    for candidate in candidates:
        if isinstance(candidate, list):
            return [dict(item) for item in candidate if isinstance(item, dict)]
    extras = state.get("extra_inventory")
    return [{"name": str(item), "quantity": 1, "source": "legacy_extra"} for item in extras] if isinstance(extras, list) else []


def from_vk_character_data(
    character_id: int | str,
    data: dict[str, Any] | str,
    *,
    owner_id: int | str | None = None,
) -> UnifiedCharacterState:
    """Adapt one legacy VK character JSON object without modifying it."""
    if isinstance(data, str):
        try:
            decoded = json.loads(data)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Character data is not valid JSON.") from exc
        if not isinstance(decoded, dict):
            raise ValueError("Character data JSON must contain an object.")
        data = decoded
    if not isinstance(data, dict):
        raise TypeError("Character data must be a dictionary or JSON object string.")

    state = _mapping(data.get("game_state"))
    dice20_sheet = _mapping(data.get("dice20_sheet"))
    dice20_export = _mapping(data.get("dice20_export"))
    dice20_character = _mapping(dice20_export.get("character"))

    hp_current_from_field, hp_max_from_field = _hp_pair(data.get("hp"))
    current_hp = _first_int(
        state.get("current_hp"),
        dice20_sheet.get("current_hp"),
        dice20_sheet.get("hp"),
        hp_current_from_field,
    )
    max_hp = _first_int(
        state.get("max_hp"),
        dice20_sheet.get("max_hp"),
        data.get("max_hp"),
        hp_max_from_field,
    )

    # A missing current value may safely default to max only when max is known.
    if current_hp is None and max_hp is not None:
        current_hp = max_hp

    source = "vk_dice20" if dice20_export or dice20_sheet else "vk_pdf"
    currency = _mapping(state.get("currency"))
    if not currency:
        currency = _mapping(dice20_sheet.get("currency"))

    resources = state.get("resources")
    if not isinstance(resources, list):
        resources = dice20_sheet.get("resources")
    if not isinstance(resources, list):
        resources = []

    spell_slots = state.get("spell_slots")
    if not isinstance(spell_slots, list):
        spell_slots = dice20_sheet.get("spell_slots")
    used_slots = state.get("used_slots")
    if not isinstance(used_slots, list):
        used_slots = dice20_sheet.get("used_slots")

    conditions = state.get("conditions")
    if not isinstance(conditions, list):
        conditions = []

    metadata = {
        key: data[key]
        for key in ("pdf_hash", "dice20_imported_at", "ruleset", "portrait_url")
        if key in data
    }
    metadata["has_original_pdf_fields"] = bool(_mapping(data.get("fields")))
    metadata["has_dice20_export"] = bool(dice20_export)

    return UnifiedCharacterState(
        character_id=str(character_id),
        owner_id=str(owner_id) if owner_id is not None else None,
        source=source,
        name=str(data.get("name") or dice20_character.get("name") or "Без имени"),
        race=str(data["race"]) if data.get("race") else (
            str(dice20_character.get("race", {}).get("name"))
            if isinstance(dice20_character.get("race"), dict) else None
        ),
        character_class=str(data.get("class") or (
            dice20_character.get("class", {}).get("name")
            if isinstance(dice20_character.get("class"), dict) else ""
        )) or None,
        subclass=str(data.get("subclass") or "") or None,
        level=_first_int(data.get("level"), dice20_sheet.get("level"), dice20_character.get("level")),
        ability_scores=_ability_scores(data),
        current_hp=current_hp,
        max_hp=max_hp,
        temporary_hp=_first_int(state.get("temp_hp"), data.get("temp_hp"), dice20_sheet.get("temp_hp")),
        # AC is sourced exclusively from AC fields, never from HP or max HP.
        armor_class=_first_int(data.get("armor_class"), dice20_sheet.get("armor_class"), dice20_character.get("runtimeState", {}).get("ac") if isinstance(dice20_character.get("runtimeState"), dict) else None),
        speed=_first_int(data.get("speed"), dice20_sheet.get("speed")),
        initiative=_first_int(data.get("initiative"), dice20_sheet.get("initiative")),
        currency={str(k): int(v) for k, v in currency.items() if _integer(v) is not None},
        resources=[dict(item) for item in resources if isinstance(item, dict)],
        spell_slots=[n for value in (spell_slots if isinstance(spell_slots, list) else []) if (n := _integer(value)) is not None],
        used_spell_slots=[n for value in (used_slots if isinstance(used_slots, list) else []) if (n := _integer(value)) is not None],
        inventory=_inventory(data, state),
        conditions=[dict(item) if isinstance(item, dict) else {"name": str(item)} for item in conditions],
        source_metadata=metadata,
        raw_source=dict(data),
    )


def from_vk_character_row(row: Any) -> UnifiedCharacterState:
    """Adapt a sqlite3.Row, mapping, or tuple-like character row."""
    if isinstance(row, dict) or hasattr(row, "keys"):
        get = row.__getitem__
        character_id = get("id")
        owner_id = get("vk_user_id")
        raw_data = get("data")
    else:
        if len(row) < 3:
            raise ValueError("Character row must contain id, vk_user_id and data.")
        character_id, owner_id, raw_data = row[:3]
    return from_vk_character_data(character_id, raw_data, owner_id=owner_id)
