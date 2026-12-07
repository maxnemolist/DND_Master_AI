"""«Под ключ» adventure generation in the existing import-draft format.

Two paths produce the *same* draft shape that ``admin_server``'s adventure
import consumes (``name/summary/starting_location/locations/npcs``):

* :func:`generate_adventure` — a deterministic offline template assembly
  (seedable), so a ready-to-play campaign skeleton exists with no model.
* :func:`generate_adventure_with_llm` — an LLM draft (same schema) passed
  through :func:`normalize_adventure_draft`, which repairs the graph
  (bidirectional connections, valid starting location, deduplicated
  entities) and validates every NPC stat block through the structured
  stat-block layer. Any LLM failure falls back to the offline generator.

The generator never invents engine-invalid data: enemy stat blocks come
from ``engine.npc_library`` archetypes and pass ``NPCStatBlock``.
"""
from __future__ import annotations

import random
from typing import Any, Callable

from app.statblock_editor import normalize_stat_block_raw, validate_stat_block
from engine.npc_library import get_archetype

MAX_LEVEL = 20

_TOWN_NAMES = ("Воронец", "Тихвинск", "Каменнолесье", "Дальний Клин", "Рудный")
_DANGER_NAMES = ("Старые руины", "Чёрный тракт", "Могильники", "Пещеры под холмом", "Заброшенная башня")
_HAVEN_NAMES = ("Таверна «Путник»", "Дом старосты", "Травница", "Часовня", "Рыночная площадь")


def _archetype_for_level(level: int) -> str:
    if level >= 8:
        return "generic_boss"
    if level >= 4:
        return "ogre" if level >= 5 else "hobgoblin"
    if level >= 2:
        return "orc"
    return "goblin"


def _enemy_block(archetype: str) -> dict[str, Any]:
    try:
        block = get_archetype(archetype)
    except Exception:
        block = get_archetype("goblin")
    return block.model_dump(mode="json")


def generate_adventure(
    theme: str = "",
    *,
    party_level: int = 1,
    party_size: int = 3,
    seed: int | str | None = None,
    name: str = "",
) -> dict[str, Any]:
    """Deterministic ready-to-play draft (offline, no LLM needed)."""
    level = max(1, min(MAX_LEVEL, int(party_level or 1)))
    size = max(1, min(8, int(party_size or 3)))
    rng = random.Random(seed if seed is not None else theme)
    clean_theme = str(theme or "").strip()[:200]
    title = str(name or "").strip()[:160] or (
        f"{clean_theme}: начало" if clean_theme else "Новое приключение"
    )
    town = rng.choice(_TOWN_NAMES)
    danger = rng.choice(_DANGER_NAMES)
    haven = rng.choice(_HAVEN_NAMES)
    archetype = _archetype_for_level(level)
    enemy_name = {
        "goblin": "Гоблин-вожак", "orc": "Орк-атаман", "hobgoblin": "Хобгоблин-капитан",
        "ogre": "Огр", "generic_boss": "Тёмный атаман",
    }.get(archetype, "Противник")
    block = _enemy_block(archetype)
    hook = (
        f"Жители городка {town} страдают от {danger.lower()}. "
        "Староста просит путников разобраться, пока не стало поздно."
    )
    draft: dict[str, Any] = {
        "name": title,
        "summary": clean_theme or hook,
        "starting_location": town,
        "locations": [
            {
                "name": town,
                "description": f"Пограничный городок. {hook}",
                "arrival_hook": "С чего начинается путь героев.",
                "connections": [haven, danger],
                "npcs_present": ["Староста", haven],
                "items_available": ["Факел", "Зелье лечения"],
            },
            {
                "name": haven,
                "description": "Тихое место, где можно передохнуть, поговорить и запастись.",
                "arrival_hook": "",
                "connections": [town],
                "npcs_present": [],
                "items_available": ["Масло (фляга)"],
            },
            {
                "name": danger,
                "description": "Опасное место, откуда пришла беда. Здесь героев ждёт главное испытание.",
                "arrival_hook": "Сюда ведут следы и слухи из городка.",
                "connections": [town],
                "npcs_present": [enemy_name],
                "items_available": [],
            },
        ],
        "npcs": [
            {
                "name": "Староста",
                "category": "npc",
                "race": "Human",
                "class": None,
                "level": level,
                "ability_scores": {"STR": 10, "DEX": 10, "CON": 12, "INT": 11, "WIS": 12, "CHA": 13},
                "hp": 10, "max_hp": 10, "ac": 10,
                "disposition": "neutral",
                "description": "Хозяин городка, обеспокоенный бедой.",
                "personality": "Осторожный, но честный.",
                "location_name": town,
                "aliases": [], "secrets": [], "knowledge": [hook],
                "stat_block": None,
                "review_notes": [],
            },
            {
                "name": enemy_name,
                "category": "enemy",
                "race": "Human",
                "class": None,
                "level": level,
                "ability_scores": {"STR": 14, "DEX": 12, "CON": 14, "INT": 8, "WIS": 10, "CHA": 9},
                "hp": int(block.get("hit_points") or 20),
                "max_hp": int(block.get("hit_points") or 20),
                "ac": int(block.get("armor_class") or 13),
                "disposition": "hostile",
                "description": f"Предводитель угрозы из места «{danger}».",
                "personality": "Агрессивный.",
                "location_name": danger,
                "aliases": [], "secrets": [], "knowledge": [],
                "stat_block": block,
                "review_notes": [],
            },
        ],
        "review_notes": [
            f"Сгенерировано под ключ: уровень партии {level}, игроков {size}. "
            "Стартовые предложения торговца добавит /торговля список."
        ],
    }
    return normalize_adventure_draft(draft)


def normalize_adventure_draft(raw: Any, *, fallback_name: str = "Приключение") -> dict[str, Any]:
    """Repair an arbitrary draft into an importable one.

    Guarantees: at least one location, ``starting_location`` exists,
    connections are bidirectional and only point at known locations,
    NPC names unique, enemy stat blocks validated/repaired, NPC
    ``location_name`` points at a known location when set.
    """
    source = raw if isinstance(raw, dict) else {}
    locations_raw = source.get("locations") if isinstance(source.get("locations"), list) else []
    locations: list[dict[str, Any]] = []
    seen_locations: set[str] = set()
    for item in locations_raw:
        if not isinstance(item, dict):
            continue
        loc_name = str(item.get("name") or "").strip()[:120]
        key = loc_name.casefold()
        if not loc_name or key in seen_locations:
            continue
        seen_locations.add(key)
        connections = item.get("connections")
        locations.append({
            "name": loc_name,
            "description": str(item.get("description") or "")[:5000],
            "arrival_hook": str(item.get("arrival_hook") or "")[:1000],
            "connections": [str(c)[:120] for c in connections if isinstance(c, str)][:30]
            if isinstance(connections, list) else [],
            "npcs_present": [str(c)[:120] for c in item.get("npcs_present") or [] if isinstance(c, str)][:30]
            if isinstance(item.get("npcs_present"), list) else [],
            "items_available": [str(c)[:120] for c in item.get("items_available") or [] if isinstance(c, str)][:100]
            if isinstance(item.get("items_available"), list) else [],
        })
    if not locations:
        locations = [{
            "name": "Стартовая локация", "description": "", "arrival_hook": "",
            "connections": [], "npcs_present": [], "items_available": [],
        }]
        seen_locations.add("стартовая локация")

    by_key = {loc["name"].casefold(): loc for loc in locations}
    # Bidirectional repair + drop dangling/self connections.
    for loc in locations:
        repaired: list[str] = []
        for connection in loc["connections"]:
            target = by_key.get(connection.casefold())
            if target is None or target["name"] == loc["name"]:
                continue
            if target["name"] not in repaired:
                repaired.append(target["name"])
            if loc["name"] not in target["connections"]:
                target["connections"].append(loc["name"])
        loc["connections"] = repaired

    starting = str(source.get("starting_location") or "").strip()
    starting_loc = by_key.get(starting.casefold())
    starting_name = starting_loc["name"] if starting_loc else locations[0]["name"]

    npcs: list[dict[str, Any]] = []
    seen_npcs: set[str] = set()
    npcs_raw = source.get("npcs") if isinstance(source.get("npcs"), list) else []
    for item in npcs_raw:
        if not isinstance(item, dict):
            continue
        npc_name = str(item.get("name") or "").strip()[:100]
        key = npc_name.casefold()
        if not npc_name or key in seen_npcs:
            continue
        seen_npcs.add(key)
        npc = dict(item)
        npc["name"] = npc_name
        category = str(npc.get("category") or "npc").strip().lower()
        npc["category"] = "enemy" if category == "enemy" else "npc"
        block_raw = npc.get("stat_block")
        if isinstance(block_raw, dict):
            result = validate_stat_block(normalize_stat_block_raw(block_raw))
            npc["stat_block"] = result["stat_block"]
            if result["stat_block"] is not None:
                # Keep the flat NPC fields consistent with the block.
                data = result["stat_block"]
                if npc.get("hp") is None and data.get("hit_points"):
                    npc["hp"] = data["hit_points"]
                if npc.get("max_hp") is None and data.get("hit_points"):
                    npc["max_hp"] = data["hit_points"]
                if npc.get("ac") is None and data.get("armor_class"):
                    npc["ac"] = data["armor_class"]
        location_name = str(npc.get("location_name") or "").strip()
        known = by_key.get(location_name.casefold())
        npc["location_name"] = known["name"] if known else None
        npcs.append(npc)

    # Reflect NPC presence back into locations (append-only, unique).
    for npc in npcs:
        loc_name = npc.get("location_name")
        if loc_name:
            loc = by_key[loc_name.casefold()]
            if npc["name"] not in loc["npcs_present"]:
                loc["npcs_present"].append(npc["name"])

    notes = source.get("review_notes")
    review_notes = [str(n)[:500] for n in notes if str(n).strip()][:50] if isinstance(notes, list) else []
    return {
        "name": str(source.get("name") or fallback_name).strip()[:160] or fallback_name,
        "summary": str(source.get("summary") or "")[:5000],
        "starting_location": starting_name,
        "locations": locations,
        "npcs": npcs,
        "review_notes": review_notes,
    }


def validate_adventure_draft(draft: Any) -> list[str]:
    """Human-readable problems with an (already normalized) draft."""
    problems: list[str] = []
    if not isinstance(draft, dict):
        return ["Черновик приключения должен быть объектом."]
    locations = draft.get("locations") or []
    if not locations:
        problems.append("Нет ни одной локации.")
        return problems
    names = {str(loc.get("name")) for loc in locations if isinstance(loc, dict)}
    if draft.get("starting_location") not in names:
        problems.append("Стартовая локация не входит в список локаций.")
    for loc in locations:
        if not isinstance(loc, dict):
            problems.append("Некорректная запись локации.")
            continue
        for connection in loc.get("connections") or []:
            if connection not in names:
                problems.append(f"Локация «{loc.get('name')}» ссылается на неизвестную «{connection}».")
    for npc in draft.get("npcs") or []:
        if not isinstance(npc, dict):
            problems.append("Некорректная запись NPC.")
            continue
        block = npc.get("stat_block")
        if isinstance(block, dict):
            result = validate_stat_block(block)
            if not result["valid"]:
                fields = ", ".join(e["field"] for e in result["errors"][:3])
                problems.append(f"Статблок NPC «{npc.get('name')}» невалиден: {fields}.")
    return problems


def generate_adventure_with_llm(
    theme: str,
    *,
    party_level: int = 1,
    party_size: int = 3,
    client: Any = None,
    chat_json: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """LLM draft repaired into importable shape; offline fallback on failure."""
    level = max(1, min(MAX_LEVEL, int(party_level or 1)))
    size = max(1, min(8, int(party_size or 3)))
    clean_theme = str(theme or "").strip()
    try:
        caller = chat_json
        if caller is None and client is not None:
            caller = client.chat_json
        if caller is None:
            from ai.client import AIClient

            caller = AIClient().chat_json
        schema_hint = (
            '{"name":"","summary":"","starting_location":"",'
            '"locations":[{"name":"","description":"","connections":[],"npcs_present":[],"items_available":[]}],'
            '"npcs":[{"name":"","category":"npc|enemy","race":null,"level":null,'
            '"ability_scores":{"STR":null,"DEX":null,"CON":null,"INT":null,"WIS":null,"CHA":null},'
            '"hp":null,"max_hp":null,"ac":null,"disposition":"neutral|hostile",'
            '"description":"","personality":"","location_name":null,"stat_block":null}],"review_notes":[]}'
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "Ты — мастер D&D. Собери готовое к игре короткое приключение "
                    "строго в формате JSON-схемы. Только вымышленные имена и факты "
                    "этого приключения; статблоки — только если уверены в цифрах."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Тема: {clean_theme or 'фэнтези-приключение'}\n"
                    f"Уровень партии: {level}, игроков: {size}\n"
                    f"Формат JSON:\n{schema_hint}"
                ),
            },
        ]
        raw = caller("", messages, temperature=0.7, num_predict=4096)
        draft = normalize_adventure_draft(raw)
        if not draft["locations"]:
            raise ValueError("Модель не вернула локации.")
        draft.setdefault("review_notes", []).append(
            "Черновик сгенерирован моделью и нормализован перед импортом."
        )
        return draft
    except Exception:
        return generate_adventure(
            clean_theme, party_level=level, party_size=size,
            seed=clean_theme or None,
        )
