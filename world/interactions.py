"""Deterministic, persistent state for doors, levers and scene mechanisms.

The existing Location.state_flags JSON column is the canonical store. No
schema migration is required. Reserved flag keys are:

    door:<name>:open                 bool
    door:<name>:locked               bool
    door:<name>:unlocks:<exit>       bool (relationship)
    door:<name>:key:<item>           bool (relationship)
    lever:<name>:activated            bool
    lever:<name>:unlocks:<exit>       bool (relationship)
    mechanism:<name>:activated        bool
    mechanism:<name>:unlocks:<exit>   bool (relationship)
    exit:<name>:unlocked              bool

Names in reserved keys must not contain colons. Other boolean state_flags are
left untouched for story-beat progression and campaign-specific facts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from world.location import Location

_INTERACTABLE_KINDS = frozenset({"door", "lever", "mechanism"})
_DOOR_OPEN_RE = re.compile(
    r"\b(?:откры\w*|распах\w*|open\w*)\b", re.IGNORECASE,
)
_DOOR_CLOSE_RE = re.compile(
    r"\b(?:закры\w*|захлоп\w*|close\w*|shut\w*)\b", re.IGNORECASE,
)
_DOOR_UNLOCK_RE = re.compile(
    r"\b(?:отпер\w*|разблокир\w*|unlock\w*)\b", re.IGNORECASE,
)
_MECHANISM_ACTIVATE_RE = re.compile(
    r"\b(?:дерга\w*|дёрга\w*|тян\w*|потян\w*|нажима\w*|надавлива\w*|"
    r"поворачива\w*|крут\w*|активир\w*|включа\w*|pull\w*|push\w*|"
    r"press\w*|turn\w*|activate\w*|flip\w*)\b",
    re.IGNORECASE,
)
_NEGATED_INTERACTION_RE = re.compile(
    r"\bне\s+(?:(?:пытаюсь|буду|стану)\s+)?"
    r"(?:откры\w*|распах\w*|закры\w*|захлоп\w*|отпер\w*|"
    r"разблокир\w*|дерга\w*|дёрга\w*|тян\w*|потян\w*|"
    r"нажима\w*|надавлива\w*|поворачива\w*|крут\w*|"
    r"активир\w*|включа\w*|pull\w*|push\w*|press\w*|"
    r"turn\w*|activate\w*|flip\w*)\b",
    re.IGNORECASE,
)


@dataclass
class InteractableState:
    """Canonical state decoded from one or more Location.state_flags entries."""

    kind: str
    name: str
    is_open: bool | None = None
    locked: bool = False
    activated: bool | None = None
    unlocks: list[str] = field(default_factory=list)
    key_items: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class InteractionResult:
    """Mechanical result of an attempted world-object interaction."""

    summary: str
    outcome_facts: str = ""


def sanitize_generated_state_flags(raw: object) -> dict[str, bool]:
    """Keep bounded boolean flags from generated JSON; ignore malformed data."""
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, bool] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        name = key.strip()
        if not name or len(name) > 240 or type(value) is not bool:
            continue
        clean[name] = value
        if len(clean) >= 100:
            break
    return clean


def _flag_key(kind: str, name: str, property_name: str) -> str:
    return f"{kind}:{name}:{property_name}"


def _parse_reserved_key(key: str) -> tuple[str, str, str, str] | None:
    parts = key.split(":", 3)
    if len(parts) < 3:
        return None
    kind, name, property_name = parts[:3]
    suffix = parts[3] if len(parts) == 4 else ""
    if not name.strip():
        return None
    if kind in _INTERACTABLE_KINDS:
        allowed = {
            "door": {"open", "locked", "unlocks", "key"},
            "lever": {"activated", "unlocks"},
            "mechanism": {"activated", "unlocks"},
        }[kind]
        if property_name not in allowed:
            return None
        if property_name in {"unlocks", "key"} and not suffix.strip():
            return None
        return kind, name.strip(), property_name, suffix.strip()
    if kind == "exit" and property_name == "unlocked" and not suffix:
        return kind, name.strip(), property_name, ""
    return None


def get_interactables(location: Location | None) -> dict[str, InteractableState]:
    """Return all interactable objects declared by this location's state flags."""
    if location is None:
        return {}
    flags = location.state_flags or {}
    result: dict[str, InteractableState] = {}
    for raw_key, value in flags.items():
        if not isinstance(raw_key, str) or type(value) is not bool:
            continue
        parsed = _parse_reserved_key(raw_key)
        if parsed is None:
            continue
        kind, name, property_name, suffix = parsed
        if kind == "exit":
            continue
        state = result.setdefault(
            name.casefold(),
            InteractableState(kind=kind, name=name),
        )
        # Prefer the declared kind for a name; generator prompts require one
        # canonical interactable per name, but malformed duplicates do not crash.
        if state.kind != kind:
            continue
        if property_name == "open":
            state.is_open = value
        elif property_name == "locked":
            state.locked = value
        elif property_name == "activated":
            state.activated = value
        elif property_name == "unlocks" and value and suffix not in state.unlocks:
            state.unlocks.append(suffix)
        elif property_name == "key" and value and suffix not in state.key_items:
            state.key_items.append(suffix)
    return {state.name: state for state in result.values()}


def get_interactable_names(location: Location | None) -> list[str]:
    """Canonical names of visible doors, levers and mechanisms."""
    return list(get_interactables(location))


def describe_interactables(location: Location | None) -> list[str]:
    """Human-readable, player-visible object states for scene context."""
    descriptions: list[str] = []
    for state in get_interactables(location).values():
        if state.kind == "door":
            status = "заперта" if state.locked else (
                "открыта" if state.is_open else "закрыта"
            )
        else:
            status = "активирован" if state.activated else "не активирован"
        descriptions.append(f"{state.name} — {status}")
    return descriptions


def get_exit_blocker(location: Location | None, exit_name: str) -> str | None:
    """Return why a known exit is blocked, or None when it is traversable."""
    if location is None:
        return None
    flags = location.state_flags or {}

    # A linked door is authoritative: a route cannot be traversed while its
    # door is locked or closed, even if a stale unlocked_exits entry exists.
    for state in get_interactables(location).values():
        if state.kind != "door" or exit_name not in state.unlocks:
            continue
        if state.locked:
            return f"дверь «{state.name}» заперта"
        if not state.is_open:
            return f"дверь «{state.name}» закрыта"

    explicit_key = _flag_key("exit", exit_name, "unlocked")
    if explicit_key in flags and flags[explicit_key] is False:
        return "этот маршрут ещё не открыт"
    return None


def get_blocked_exits(location: Location | None) -> list[str]:
    """Canonical exits currently blocked by a door or an explicit lock flag."""
    if location is None:
        return []
    exits = list(dict.fromkeys(
        list(location.connections) + list(location.unlocked_exits)
    ))
    return [name for name in exits if get_exit_blocker(location, name)]


def _inventory_names(inventory: Any) -> set[str]:
    if inventory is None:
        return set()
    names: set[str] = set()
    for item in list(getattr(inventory, "items", []) or []) + list(
        (getattr(inventory, "equipped", {}) or {}).values()
    ):
        name = getattr(item, "name", None)
        if isinstance(name, str) and name.strip():
            names.add(name.casefold())
    return names


def _key_available(
    state: InteractableState,
    raw_input: str,
    inventory: Any,
) -> str | None:
    owned = _inventory_names(inventory)
    available = [name for name in state.key_items if name.casefold() in owned]
    if not available:
        return None
    mentioned = [name for name in available if name.casefold() in raw_input.casefold()]
    if len(mentioned) == 1:
        return mentioned[0]
    return available[0] if len(available) == 1 else None


def _unlock_linked_exits(location: Location, state: InteractableState) -> list[str]:
    unlocked: list[str] = []
    for exit_name in state.unlocks:
        location.state_flags[_flag_key("exit", exit_name, "unlocked")] = True
        if exit_name not in location.connections and exit_name not in location.unlocked_exits:
            location.unlocked_exits.append(exit_name)
        unlocked.append(exit_name)
    return unlocked


def interact_with_object(
    location: Location | None,
    *,
    target_name: str | None,
    raw_input: str,
    inventory: Any = None,
    actor_name: str = "Персонаж",
) -> InteractionResult:
    """Apply a supported deterministic interaction to a declared object.

    A narrator never changes flags itself: only this function can open doors,
    activate mechanisms or unlock routes. Unrecognised generic interactions
    remain descriptive and do not invent state changes.
    """
    if location is None or not target_name:
        return InteractionResult(
            summary=f"{actor_name} не находит объект, с которым можно взаимодействовать.",
        )

    state = next(
        (
            value for name, value in get_interactables(location).items()
            if name.casefold() == target_name.casefold()
        ),
        None,
    )
    if state is None:
        return InteractionResult(
            summary=f"{actor_name} взаимодействует с {target_name}, но подтверждённого изменения состояния нет.",
        )

    if _NEGATED_INTERACTION_RE.search(raw_input or ""):
        return InteractionResult(
            summary=f"{actor_name} не меняет состояние объекта «{state.name}».",
        )

    flags = location.state_flags
    if state.kind == "door":
        open_requested = bool(_DOOR_OPEN_RE.search(raw_input or ""))
        close_requested = bool(_DOOR_CLOSE_RE.search(raw_input or ""))
        unlock_requested = bool(_DOOR_UNLOCK_RE.search(raw_input or ""))
        if close_requested:
            if not state.is_open:
                return InteractionResult(
                    summary=f"Дверь «{state.name}» уже закрыта.",
                )
            flags[_flag_key("door", state.name, "open")] = False
            return InteractionResult(
                summary=f"{actor_name} закрывает дверь «{state.name}».",
                outcome_facts=f"Door {state.name} is now closed.",
            )

        if not open_requested and not unlock_requested:
            return InteractionResult(
                summary=f"Чтобы изменить состояние двери «{state.name}», нужно открыть, закрыть или отпереть её.",
            )

        if state.locked:
            key_name = _key_available(state, raw_input or "", inventory)
            if key_name is None:
                required = (
                    " Нужен подходящий ключ: " + ", ".join(state.key_items) + "."
                    if state.key_items
                    else " Подходящий ключ или другой механизм отпирания не указан."
                )
                return InteractionResult(
                    summary=f"Дверь «{state.name}» заперта.{required}",
                )
            flags[_flag_key("door", state.name, "locked")] = False
            if not open_requested:
                return InteractionResult(
                    summary=f"{actor_name} отпирает дверь «{state.name}» ключом «{key_name}».",
                    outcome_facts=f"Door {state.name} is unlocked.",
                )

        if unlock_requested and not open_requested:
            return InteractionResult(
                summary=f"Дверь «{state.name}» уже отперта.",
            )
        if state.is_open:
            return InteractionResult(
                summary=f"Дверь «{state.name}» уже открыта.",
            )

        flags[_flag_key("door", state.name, "open")] = True
        unlocked = _unlock_linked_exits(location, state)
        extra = (
            " Открыт проход: " + ", ".join(unlocked) + "."
            if unlocked else ""
        )
        return InteractionResult(
            summary=f"{actor_name} открывает дверь «{state.name}».{extra}",
            outcome_facts=(
                f"Door {state.name} is open."
                + (f" Unlocked routes: {', '.join(unlocked)}." if unlocked else "")
            ),
        )

    # Levers and mechanisms are one-shot by default. This is intentional:
    # repeated player messages must not repeatedly grant an unlocked route.
    if state.activated:
        return InteractionResult(
            summary=f"Механизм «{state.name}» уже активирован.",
        )
    if not _MECHANISM_ACTIVATE_RE.search(raw_input or ""):
        return InteractionResult(
            summary=f"Механизм «{state.name}» не меняется. Его нужно потянуть, нажать, повернуть или активировать.",
        )

    flags[_flag_key(state.kind, state.name, "activated")] = True
    unlocked = _unlock_linked_exits(location, state)
    extra = (
        " Открыт новый проход: " + ", ".join(unlocked) + "."
        if unlocked else ""
    )
    return InteractionResult(
        summary=f"{actor_name} активирует механизм «{state.name}».{extra}",
        outcome_facts=(
            f"{state.kind.title()} {state.name} is activated."
            + (f" Unlocked routes: {', '.join(unlocked)}." if unlocked else "")
        ),
    )
