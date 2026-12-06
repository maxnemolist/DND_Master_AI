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
    sheet = _mapping(data.get("dice20_sheet"))
    sheet_scores = _mapping(sheet.get("ability_scores"))
    export = _mapping(data.get("dice20_export"))
    export_character = _mapping(export.get("character"))
    export_scores = _mapping(export_character.get("abilityScores"))
    fields = _mapping(data.get("fields"))
    result: dict[str, int] = {}
    for key in ABILITY_KEYS:
        value = _first_int(
            raw.get(key),
            sheet_scores.get(key),
            export_scores.get(key),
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
    fields = _mapping(data.get("fields"))
    max_hp = _first_int(
        state.get("max_hp"),
        dice20_sheet.get("max_hp"),
        data.get("max_hp"),
        hp_max_from_field,
        fields.get("text_9efgi"),
        fields.get("МАКС,ХП"),
    )

    # A missing current value may safely default to max only when max is known.
    if current_hp is None and max_hp is not None:
        current_hp = max_hp

    source = "vk_dice20" if dice20_export or dice20_sheet else "vk_pdf"
    currency = _mapping(state.get("currency"))
    if not currency:
        currency = _mapping(dice20_sheet.get("currency"))
    if not currency:
        legacy_gold = _first_int(state.get("gold"), data.get("gold"))
        currency = {"gold": legacy_gold} if legacy_gold is not None else {}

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
    metadata["legacy_character_id"] = str(character_id)
    if owner_id is not None:
        metadata["legacy_owner_id"] = str(owner_id)

    return UnifiedCharacterState(
        character_id=f"vk:{owner_id if owner_id is not None else 'unknown'}:{character_id}",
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
        armor_class=_first_int(
            data.get("armor_class"),
            dice20_sheet.get("armor_class"),
            fields.get("text_6agjh"),
            fields.get("КД"),
            fields.get("КЗ"),
            dice20_character.get("runtimeState", {}).get("ac")
            if isinstance(dice20_character.get("runtimeState"), dict) else None,
        ),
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



def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def from_realmai_character_row(row: Any) -> UnifiedCharacterState:
    """Adapt a RealmAI PlayerCharacterRow without mutating its ORM/row data.

    The legacy RealmAI row is keyed by Discord user + campaign, so that
    composite identity is retained instead of pretending it is a VK ID.
    """
    def field(name: str) -> Any:
        if isinstance(row, dict) or hasattr(row, "keys"):
            try:
                return row[name]
            except (KeyError, TypeError, IndexError):
                return None
        return getattr(row, name, None)

    character = _json_object(field("character_json"))
    inventory = _json_object(field("inventory_json"))
    spellcaster = _json_object(field("spellcaster_json"))
    scores = _mapping(character.get("ability_scores"))
    ability_scores: dict[str, int] = {}
    for key, alias in zip(ABILITY_KEYS, ("STR", "DEX", "CON", "INT", "WIS", "CHA")):
        value = _first_int(scores.get(alias), scores.get(key))
        if value is not None:
            ability_scores[key] = value

    items: list[dict[str, Any]] = []
    raw_items = inventory.get("items")
    if isinstance(raw_items, list):
        items.extend({"container": "carried", **item} for item in raw_items if isinstance(item, dict))
    equipped = inventory.get("equipped")
    if isinstance(equipped, dict):
        items.extend(
            {"container": "equipped", "slot": str(slot), **item}
            for slot, item in equipped.items() if isinstance(item, dict)
        )
    attuned = inventory.get("attuned")
    if isinstance(attuned, list):
        items.extend({"container": "attuned", **item} for item in attuned if isinstance(item, dict))

    slots_max = _mapping(spellcaster.get("spell_slots_max"))
    slots_remaining = _mapping(spellcaster.get("spell_slots_remaining"))
    slot_levels = sorted(
        {int(key) for key in slots_max.keys() | slots_remaining.keys() if str(key).isdigit()}
    )
    return UnifiedCharacterState(
        character_id=f"realmai:{field('campaign_id')}:{field('discord_user_id')}",
        owner_id=str(field("discord_user_id")) if field("discord_user_id") is not None else None,
        source="realmai",
        name=str(character.get("name") or "Без имени"),
        race=str(character.get("race")) if character.get("race") is not None else None,
        character_class=str(character.get("char_class")) if character.get("char_class") is not None else None,
        level=_integer(character.get("level")),
        ability_scores=ability_scores,
        current_hp=_integer(character.get("hp")),
        max_hp=_integer(character.get("max_hp")),
        temporary_hp=_integer(character.get("temporary_hp")),
        armor_class=_integer(character.get("ac")),
        speed=_integer(character.get("speed")),
        currency={"gold": _integer(inventory.get("gold")) or 0},
        resources=[
            {"name": "spell_slots", "level": level,
             "max": _integer(slots_max.get(level, slots_max.get(str(level)))),
             "current": _integer(slots_remaining.get(level, slots_remaining.get(str(level))))}
            for level in slot_levels
        ],
        spell_slots=[_integer(slots_max.get(level, slots_max.get(str(level)))) or 0 for level in slot_levels],
        used_spell_slots=[
            max(0, (_integer(slots_max.get(level, slots_max.get(str(level)))) or 0)
                - (_integer(slots_remaining.get(level, slots_remaining.get(str(level)))) or 0))
            for level in slot_levels
        ],
        inventory=items,
        source_metadata={"campaign_id": str(field("campaign_id") or "")},
        raw_source={
            "character": character,
            "inventory": inventory,
            "spellcaster": spellcaster,
        },
    )



def load_vk_character_state(
    vk_user_id: int | str,
    character_id: int | str,
) -> UnifiedCharacterState | None:
    """Load one owned VK character through the legacy repository, read-only."""
    from app import characters as legacy_characters

    row = legacy_characters.get_character(vk_user_id, character_id)
    if row is None:
        return None
    # get_character returns (id, name, data); the data JSON remains untouched.
    return from_vk_character_data(row[0], row[2], owner_id=vk_user_id)



class UnifiedNPCState(BaseModel):
    """Campaign-scoped NPC read model; secrets stay separate from public knowledge."""

    entity_id: str
    name: str
    race: str | None = None
    character_class: str | None = None
    level: int | None = None
    current_hp: int | None = None
    max_hp: int | None = None
    armor_class: int | None = None
    disposition: str | None = None
    is_alive: bool = True
    location_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    public_knowledge: list[Any] = Field(default_factory=list)
    private_secrets: list[Any] = Field(default_factory=list)
    dialogue_history: list[Any] = Field(default_factory=list)
    description: str = ""
    personality: str = ""


class UnifiedLocationState(BaseModel):
    """Campaign-scoped location read model."""

    entity_id: str
    name: str
    description: str = ""
    arrival_hook: str = ""
    connections: list[Any] = Field(default_factory=list)
    exit_aliases: dict[str, Any] = Field(default_factory=dict)
    npcs_present: list[Any] = Field(default_factory=list)
    items_available: list[Any] = Field(default_factory=list)
    item_descriptions: dict[str, Any] = Field(default_factory=dict)
    state_flags: dict[str, Any] = Field(default_factory=dict)
    unlocked_exits: list[Any] = Field(default_factory=list)
    combat_zones: list[Any] = Field(default_factory=list)
    combat_triggers: dict[str, Any] = Field(default_factory=dict)
    npc_roles: dict[str, Any] = Field(default_factory=dict)


class UnifiedCampaignState(BaseModel):
    """Read-only aggregate view over RealmAI campaign/world rows and VK binding."""

    schema_version: Literal[1] = 1
    campaign_id: str
    name: str
    vk_peer_id: str | None = None
    created_at: str | None = None
    player_names: list[str] = Field(default_factory=list)
    current_location: UnifiedLocationState | None = None
    locations: list[UnifiedLocationState] = Field(default_factory=list)
    npcs: list[UnifiedNPCState] = Field(default_factory=list)
    interaction_count: int = 0
    combat_state: dict[str, Any] | None = None
    raw_campaign: dict[str, Any] = Field(default_factory=dict)


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return getattr(row, key)
    except (AttributeError, TypeError):
        return default


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _location_state(row: Any, campaign_id: str) -> UnifiedLocationState:
    row_id = _row_value(row, "id", _row_value(row, "name", "unknown"))
    return UnifiedLocationState(
        entity_id=f"realm-location:{campaign_id}:{row_id}",
        name=str(_row_value(row, "name", "Без названия")),
        description=str(_row_value(row, "description", "") or ""),
        arrival_hook=str(_row_value(row, "arrival_hook", "") or ""),
        connections=_as_list(_row_value(row, "connections")),
        exit_aliases=_as_dict(_row_value(row, "exit_aliases")),
        npcs_present=_as_list(_row_value(row, "npcs_present")),
        items_available=_as_list(_row_value(row, "items_available")),
        item_descriptions=_as_dict(_row_value(row, "item_descriptions")),
        state_flags=_as_dict(_row_value(row, "state_flags")),
        unlocked_exits=_as_list(_row_value(row, "unlocked_exits")),
        combat_zones=_as_list(_row_value(row, "combat_zones")),
        combat_triggers=_as_dict(_row_value(row, "combat_triggers")),
        npc_roles=_as_dict(_row_value(row, "npc_roles")),
    )


def _npc_state(row: Any, campaign_id: str) -> UnifiedNPCState:
    row_id = _row_value(row, "id", _row_value(row, "name", "unknown"))
    return UnifiedNPCState(
        entity_id=f"realm-npc:{campaign_id}:{row_id}",
        name=str(_row_value(row, "name", "Без имени")),
        race=_row_value(row, "race"),
        character_class=_row_value(row, "char_class"),
        level=_integer(_row_value(row, "level")),
        current_hp=_integer(_row_value(row, "hp")),
        max_hp=_integer(_row_value(row, "max_hp")),
        armor_class=_integer(_row_value(row, "ac")),
        disposition=str(_row_value(row, "disposition")) if _row_value(row, "disposition") is not None else None,
        is_alive=bool(_row_value(row, "is_alive", True)),
        location_name=_row_value(row, "location_name"),
        aliases=[str(item) for item in _as_list(_row_value(row, "aliases"))],
        public_knowledge=_as_list(_row_value(row, "knowledge")),
        private_secrets=_as_list(_row_value(row, "secrets")),
        dialogue_history=_as_list(_row_value(row, "dialogue_history")),
        description=str(_row_value(row, "description", "") or ""),
        personality=str(_row_value(row, "personality", "") or ""),
    )


def from_realm_campaign_rows(
    campaign_row: Any,
    *,
    location_rows: list[Any] | tuple[Any, ...] = (),
    npc_rows: list[Any] | tuple[Any, ...] = (),
    vk_peer_id: int | str | None = None,
) -> UnifiedCampaignState:
    """Adapt RealmAI campaign, location and NPC rows without writing to storage."""
    campaign_id = str(_row_value(campaign_row, "id", ""))
    if not campaign_id:
        raise ValueError("RealmAI campaign row has no campaign ID.")

    locations = [_location_state(row, campaign_id) for row in location_rows]
    current_name = _row_value(campaign_row, "current_location")
    current_location = next((loc for loc in locations if loc.name == current_name), None)
    combat_raw = _row_value(campaign_row, "combat_state_json")
    combat_state = _json_object(combat_raw) if combat_raw else None

    raw_campaign = {
        "id": campaign_id,
        "name": _row_value(campaign_row, "name"),
        "current_location": current_name,
        "interaction_count": _row_value(campaign_row, "interaction_count", 0),
        "player_names": _as_list(_row_value(campaign_row, "player_names")),
        "combat_state_json": combat_raw,
    }
    created_at = _row_value(campaign_row, "created_at")
    return UnifiedCampaignState(
        campaign_id=f"realm-campaign:{campaign_id}",
        name=str(_row_value(campaign_row, "name", "Без названия")),
        vk_peer_id=str(vk_peer_id) if vk_peer_id is not None else None,
        created_at=created_at.isoformat() if hasattr(created_at, "isoformat") else (str(created_at) if created_at else None),
        player_names=[str(name) for name in _as_list(_row_value(campaign_row, "player_names"))],
        current_location=current_location,
        locations=locations,
        npcs=[_npc_state(row, campaign_id) for row in npc_rows],
        interaction_count=_integer(_row_value(campaign_row, "interaction_count")) or 0,
        combat_state=combat_state,
        raw_campaign=raw_campaign,
    )



def load_vk_campaign_state(
    peer_id: int | str,
    db_factory: Any,
    *,
    vk_db_path: str | None = None,
) -> UnifiedCampaignState | None:
    """Load a bound VK campaign and its RealmAI world rows, strictly read-only."""
    import sqlite3
    from pathlib import Path

    from app import characters as legacy_characters
    from db.models import CampaignRow, LocationRow, NPCRow
    from sqlalchemy import select

    path = vk_db_path or legacy_characters.DB_PATH
    database_uri = Path(path).resolve().as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(database_uri, uri=True) as vk_db:
            binding = vk_db.execute(
                "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
                (peer_id,),
            ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise

    if binding is None:
        return None
    campaign_id = str(binding[0])

    session = db_factory()
    try:
        campaign_row = session.get(CampaignRow, campaign_id)
        if campaign_row is None:
            return None
        location_rows = session.execute(
            select(LocationRow).where(LocationRow.campaign_id == campaign_id)
        ).scalars().all()
        npc_rows = session.execute(
            select(NPCRow).where(NPCRow.campaign_id == campaign_id)
        ).scalars().all()
        return from_realm_campaign_rows(
            campaign_row,
            location_rows=location_rows,
            npc_rows=npc_rows,
            vk_peer_id=peer_id,
        )
    finally:
        session.close()



class StateDifference(BaseModel):
    field: str
    legacy_value: Any
    unified_value: Any


class StateComparison(BaseModel):
    """Result of a non-mutating shadow comparison between legacy and unified views."""

    entity_id: str
    compared_fields: list[str] = Field(default_factory=list)
    differences: list[StateDifference] = Field(default_factory=list)

    @property
    def matches(self) -> bool:
        return not self.differences


def _display_integer(value: Any) -> int | None:
    parsed = _integer(value)
    if parsed is not None:
        return parsed
    if value is None:
        return None
    match = re.search(r"[+-]?\d+", str(value))
    return int(match.group(0)) if match else None


def compare_character_views(
    legacy_view: dict[str, Any],
    unified: UnifiedCharacterState,
) -> StateComparison:
    """Compare fields shared by the admin legacy view and unified read model.

    Missing legacy values are skipped rather than treated as zero. This is a
    diagnostic only: it never changes either input or chooses a source of truth.
    """
    result = StateComparison(entity_id=unified.character_id)

    numeric_fields = (
        ("hp", "current_hp"),
        ("max_hp", "max_hp"),
        ("temp_hp", "temporary_hp"),
        ("ac", "armor_class"),
        ("level", "level"),
        ("speed", "speed"),
        ("initiative", "initiative"),
    )
    direct_fields = (("name", "name"), ("race", "race"), ("char_class", "character_class"))

    def compare(field_name: str, old_value: Any, new_value: Any, *, numeric: bool = False) -> None:
        if old_value is None or old_value == "":
            return
        if new_value is None:
            return
        old_normalized = _display_integer(old_value) if numeric else str(old_value).strip()
        new_normalized = _display_integer(new_value) if numeric else str(new_value).strip()
        result.compared_fields.append(field_name)
        if old_normalized != new_normalized:
            result.differences.append(StateDifference(
                field=field_name,
                legacy_value=old_normalized,
                unified_value=new_normalized,
            ))

    for legacy_key, unified_key in numeric_fields:
        compare(legacy_key, legacy_view.get(legacy_key), getattr(unified, unified_key), numeric=True)
    for legacy_key, unified_key in direct_fields:
        compare(legacy_key, legacy_view.get(legacy_key), getattr(unified, unified_key))

    legacy_abilities = _mapping(legacy_view.get("ability_scores"))
    ability_codes = {
        "strength": "STR", "dexterity": "DEX", "constitution": "CON",
        "intelligence": "INT", "wisdom": "WIS", "charisma": "CHA",
    }
    for ability, code in ability_codes.items():
        old_entry = legacy_abilities.get(code)
        old_score = old_entry.get("score") if isinstance(old_entry, dict) else old_entry
        new_score = unified.ability_scores.get(ability)
        compare(f"ability_scores.{ability}", old_score, new_score, numeric=True)

    legacy_currency = _mapping(legacy_view.get("currency"))
    for currency_name, old_value in legacy_currency.items():
        new_value = unified.currency.get(str(currency_name))
        compare(f"currency.{currency_name}", old_value, new_value, numeric=True)

    if legacy_view.get("has_dice20_export") and isinstance(legacy_view.get("inventory_items"), list):
        old_items = legacy_view["inventory_items"]
        old_names = sorted(
            str(item.get("name") or "") for item in old_items if isinstance(item, dict)
        )
        new_names = sorted(str(item.get("name") or "") for item in unified.inventory)
        compare("inventory.items", old_names, new_names)

    if isinstance(legacy_view.get("resources"), list) and legacy_view["resources"] and unified.resources:
        def resource_signature(items: list[Any]) -> list[tuple[str, int | None, int | None]]:
            return sorted(
                (
                    str(item.get("name") or ""),
                    _display_integer(item.get("current")),
                    _display_integer(item.get("max")),
                )
                for item in items if isinstance(item, dict)
            )
        compare(
            "resources",
            resource_signature(legacy_view["resources"]),
            resource_signature(unified.resources),
        )

    return result



def _canonical(value: Any) -> Any:
    """Convert nested JSON-like values into deterministic comparison values."""
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _named_records(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, list):
        return {}
    return {
        str(item.get("name")): item
        for item in value
        if isinstance(item, dict) and item.get("name")
    }


def compare_campaign_views(
    legacy_view: dict[str, Any],
    unified: UnifiedCampaignState,
) -> StateComparison:
    """Compare legacy RealmAI campaign/world snapshot with unified snapshot."""
    result = StateComparison(entity_id=unified.campaign_id)

    def compare(field_name: str, old_value: Any, new_value: Any) -> None:
        if old_value is None:
            return
        if new_value is None:
            return
        old_normalized = _canonical(old_value)
        new_normalized = _canonical(new_value)
        result.compared_fields.append(field_name)
        if old_normalized != new_normalized:
            result.differences.append(StateDifference(
                field=field_name,
                legacy_value=old_normalized,
                unified_value=new_normalized,
            ))

    compare("name", legacy_view.get("name"), unified.name)
    compare("current_location", legacy_view.get("current_location"), (
        unified.current_location.name if unified.current_location else None
    ))
    compare("interaction_count", _integer(legacy_view.get("interaction_count")), unified.interaction_count)
    compare("player_names", legacy_view.get("player_names"), unified.player_names)

    old_combat = _json_object(legacy_view.get("combat_state_json"))
    if old_combat and unified.combat_state is not None:
        compare("combat_state", old_combat, unified.combat_state)

    old_locations = _named_records(legacy_view.get("locations"))
    new_locations = {item.name: item for item in unified.locations}
    compare("locations.names", sorted(old_locations), sorted(new_locations))
    for name in sorted(set(old_locations) & set(new_locations)):
        old_location = old_locations[name]
        new_location = new_locations[name]
        for field_name in (
            "description", "arrival_hook", "connections", "exit_aliases",
            "npcs_present", "items_available", "item_descriptions",
            "state_flags", "unlocked_exits", "combat_zones",
            "combat_triggers", "npc_roles",
        ):
            compare(
                f"locations.{name}.{field_name}",
                old_location.get(field_name),
                getattr(new_location, field_name),
            )

    old_npcs = _named_records(legacy_view.get("npcs"))
    new_npcs = {item.name: item for item in unified.npcs}
    compare("npcs.names", sorted(old_npcs), sorted(new_npcs))
    for name in sorted(set(old_npcs) & set(new_npcs)):
        old_npc = old_npcs[name]
        new_npc = new_npcs[name]
        for old_key, new_key in (
            ("race", "race"), ("char_class", "character_class"),
            ("level", "level"), ("hp", "current_hp"), ("max_hp", "max_hp"),
            ("ac", "armor_class"), ("disposition", "disposition"),
            ("is_alive", "is_alive"), ("location_name", "location_name"),
            ("aliases", "aliases"), ("knowledge", "public_knowledge"),
            ("secrets", "private_secrets"), ("description", "description"),
            ("personality", "personality"),
        ):
            old_value = old_npc.get(old_key)
            new_value = getattr(new_npc, new_key)
            if old_value is not None and new_value is not None:
                if old_key in {"level", "hp", "max_hp", "ac"}:
                    old_value = _display_integer(old_value)
                    new_value = _display_integer(new_value)
                compare(f"npcs.{name}.{old_key}", old_value, new_value)

    return result
