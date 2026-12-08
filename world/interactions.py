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
    trap:<name>:armed                 bool
    trap:<name>:discovered            bool
    trap:<name>:sprung                bool
    trap:<name>:disarmed              bool
    secret:<name>:found               bool
    exit:<name>:unlocked              bool

Names in reserved keys must not contain colons. Other boolean state_flags are
left untouched for story-beat progression and campaign-specific facts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from world.location import Location

_INTERACTABLE_KINDS = frozenset({"door", "lever", "mechanism", "trap", "secret"})
_SEARCH_RE = re.compile(
    r"\b(?:обыскива\w*|ищ\w*|отыскива\w*|осматрива\w*|осмотр\w*|проверя\w*|"
    r"изуча\w*|search\w*|inspect\w*|investigat\w*)\b",
    re.IGNORECASE,
)
_DISARM_RE = re.compile(
    r"\b(?:обезвред\w*|обезвреж\w*|разбира\w*|разряж\w*|отключа\w*|disarm\w*)\b",
    re.IGNORECASE,
)
_TOUCH_RE = re.compile(
    r"\b(?:трога\w*|каса\w*|touch\w*)\b", re.IGNORECASE,
)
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
_LOCKPICK_RE = re.compile(
    r"\b(?:отмычк\w*|вскрыва\w*|вскры\w*|взламыва\w*|взлома\w*|"
    r"подбира\w*\s+ключ\w*|lockpick\w*|pick\w*\s+(?:the\s+)?lock\w*)\b",
    re.IGNORECASE,
)
_FORCE_DOOR_RE = re.compile(
    r"\b(?:выбива\w*|выбит\w*|лома\w*|слома\w*|взламыва\w*\s+силой|"
    r"взлома\w*\s+силой|снош\w*\s+двер\w*|break\w*\s+(?:the\s+)?door|force\w*\s+(?:the\s+)?door)\b",
    re.IGNORECASE,
)
DOOR_BYPASS_DC = {"lockpick": 15, "force": 15}
"""Skill-check DCs for opening a locked door without its key.

15 is the hard tier of the canonical 5/8/10/12/15/18 scale
(``engine.skill_check.HARD_DC``); the VK tiering in ``app/checks``
mirrors it for lockpick/force-door actions.
"""

_NEGATED_INTERACTION_RE = re.compile(
    r"\bне\s+(?:(?:пытаюсь|буду|стану)\s+)?"
    r"(?:откры\w*|распах\w*|закры\w*|захлоп\w*|отпер\w*|взлам\w*|выбива\w*|лома\w*|"
    r"разблокир\w*|дерга\w*|дёрга\w*|тян\w*|потян\w*|"
    r"нажима\w*|надавлива\w*|поворачива\w*|крут\w*|"
    r"обыскива\w*|осматрива\w*|обезвред\w*|обезвреж\w*|разбира\w*|трога\w*|"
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
    # Trap/secret lifecycle (hidden until discovered/found).
    armed: bool | None = None
    discovered: bool = False
    sprung: bool = False
    disarmed: bool = False
    found: bool = False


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
        # Hidden trap/secret keys must be well-formed reserved keys with
        # a colon-free name and no suffix, or they can never be parsed
        # (and a malformed name could leak into scene context).
        if name.casefold().startswith(("trap:", "secret:")):
            parsed = _parse_reserved_key(name)
            if parsed is None or parsed[3]:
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
            "trap": {"armed", "discovered", "sprung", "disarmed"},
            "secret": {"found"},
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
        elif property_name == "armed":
            state.armed = value
        elif property_name == "discovered":
            state.discovered = value
        elif property_name == "sprung":
            state.sprung = value
        elif property_name == "disarmed":
            state.disarmed = value
        elif property_name == "found":
            state.found = value
        elif property_name == "unlocks" and value and suffix not in state.unlocks:
            state.unlocks.append(suffix)
        elif property_name == "key" and value and suffix not in state.key_items:
            state.key_items.append(suffix)
    return {state.name: state for state in result.values()}


def _is_visible(state: InteractableState) -> bool:
    """Traps/secrets stay hidden until a search actually reveals them."""
    if state.kind == "trap":
        return bool(state.discovered or state.sprung or state.disarmed)
    if state.kind == "secret":
        return bool(state.found)
    return True


def get_interactable_names(location: Location | None) -> list[str]:
    """Canonical names of *visible* interactables (hidden traps/secrets omitted)."""
    return [
        state.name for state in get_interactables(location).values()
        if _is_visible(state)
    ]


def describe_interactables(location: Location | None) -> list[str]:
    """Human-readable, player-visible object states for scene context."""
    descriptions: list[str] = []
    for state in get_interactables(location).values():
        if not _is_visible(state):
            continue
        if state.kind == "door":
            status = "заперта" if state.locked else (
                "открыта" if state.is_open else "закрыта"
            )
            descriptions.append(f"{state.name} — {status}")
        elif state.kind == "trap":
            if state.disarmed:
                status = "обнаружена, обезврежена"
            elif state.sprung:
                status = "обнаружена, сработала"
            else:
                status = "обнаружена, взведена"
            descriptions.append(f"Ловушка «{state.name}» — {status}")
        elif state.kind == "secret":
            descriptions.append(f"Секрет «{state.name}» — найден")
        else:
            status = "активирован" if state.activated else "не активирован"
            descriptions.append(f"{state.name} — {status}")
    return descriptions


def get_visible_state_flags(location: Location | None) -> dict[str, bool]:
    """State flags safe to show to the narrator/players.

    Hidden traps/secrets (not yet discovered/found) are filtered out
    entirely — dumping raw ``trap:<name>:armed=true`` keys into the
    narrator context leaked their names before any search.
    """
    if location is None:
        return {}
    flags = location.state_flags or {}
    visible_traps: set[str] = set()
    visible_secrets: set[str] = set()
    for state in get_interactables(location).values():
        if state.kind == "trap" and (state.discovered or state.sprung or state.disarmed):
            visible_traps.add(state.name.casefold())
        elif state.kind == "secret" and state.found:
            visible_secrets.add(state.name.casefold())
    result: dict[str, bool] = {}
    for key, value in flags.items():
        parsed = _parse_reserved_key(str(key))
        if parsed is not None:
            kind, name, _prop, _suffix = parsed
            if kind == "trap" and name.casefold() not in visible_traps:
                continue
            if kind == "secret" and name.casefold() not in visible_secrets:
                continue
        result[str(key)] = bool(value)
    return result


def resolve_search(
    location: Location | None,
    *,
    success: bool,
    actor_name: str = "Персонаж",
    target_name: str | None = None,
) -> InteractionResult:
    """Deterministic outcome of a search/investigation check.

    On success reveals at most one still-hidden trap and one still-hidden
    secret (a named target restricts the reveal to that object). On
    failure nothing changes: searching again is allowed, nothing is
    silently granted. The dice check itself lives in the pipeline/VK
    layer; this function only applies its mechanical result.
    """
    area = target_name or "местность"
    if location is None or not success:
        return InteractionResult(
            summary=f"{actor_name} обыскивает {area} и ничего не находит.",
        )
    wanted = target_name.casefold() if target_name else None
    states = list(get_interactables(location).values())
    if wanted:
        targeted = [s for s in states if s.name.casefold() == wanted]
        if targeted:
            states = targeted
    found_parts: list[str] = []
    flags = location.state_flags
    for state in states:
        if (
            state.kind == "trap"
            and state.armed is not False
            and not state.discovered
            and not state.sprung
            and not state.disarmed
        ):
            flags[_flag_key("trap", state.name, "discovered")] = True
            found_parts.append(f"обнаружена ловушка «{state.name}»")
            break
    for state in states:
        if state.kind == "secret" and not state.found:
            flags[_flag_key("secret", state.name, "found")] = True
            found_parts.append(f"найден секрет «{state.name}»")
            break
    if not found_parts:
        return InteractionResult(
            summary=f"{actor_name} обыскивает {area} и ничего нового не находит.",
        )
    summary = (
        f"{actor_name} обыскивает {area} и находит: "
        + "; ".join(found_parts)
        + "."
    )
    return InteractionResult(
        summary=summary,
        outcome_facts="Search result: " + "; ".join(found_parts) + ".",
    )


def classify_door_bypass(raw_input: str) -> str | None:
    """Classify a lockpicking / forcing attempt: ``"lockpick"``, ``"force"`` or None."""
    raw = raw_input or ""
    if _NEGATED_INTERACTION_RE.search(raw):
        return None
    if _FORCE_DOOR_RE.search(raw) and not _LOCKPICK_RE.search(raw):
        return "force"
    if _LOCKPICK_RE.search(raw):
        return "force" if re.search(r"силой|force", raw, re.IGNORECASE) and not re.search(
            r"отмычк|lockpick|pick", raw, re.IGNORECASE
        ) else "lockpick"
    if _FORCE_DOOR_RE.search(raw):
        return "force"
    return None


def resolve_door_bypass(
    location: Location | None,
    *,
    target_name: str,
    method: str,
    success: bool,
    actor_name: str = "Персонаж",
) -> InteractionResult:
    """Deterministic outcome of a lockpicking / forcing check on a door.

    The dice check itself lives in the pipeline/VK layer (Sleight of Hand
    for lockpicking, Athletics for forcing, ``DOOR_BYPASS_DC``); this
    function only applies its mechanical result. Lockpicking unlocks the
    door quietly (it stays closed); forcing also swings it open and is
    loud either way — nearby creatures are alerted by the noise.
    """
    if method not in DOOR_BYPASS_DC:
        return InteractionResult(
            summary=f"{actor_name} не может так открыть дверь «{target_name}».",
        )
    state = next(
        (
            value for name, value in get_interactables(location).items()
            if value.kind == "door" and name.casefold() == (target_name or "").casefold()
        ),
        None,
    )
    if state is None:
        return InteractionResult(
            summary=f"{actor_name} не находит дверь «{target_name}», которую можно было бы вскрыть.",
        )
    flags = location.state_flags  # type: ignore[union-attr]
    if method == "lockpick" and not state.locked:
        return InteractionResult(
            summary=f"Дверь «{state.name}» не заперта — отмычка не нужна.",
        )
    if success:
        flags[_flag_key("door", state.name, "locked")] = False
        if method == "lockpick":
            return InteractionResult(
                summary=f"{actor_name} тихо отпирает дверь «{state.name}» отмычкой (дверь остаётся закрытой).",
                outcome_facts=f"Door {state.name} is unlocked by lockpicking and stays closed.",
            )
        flags[_flag_key("door", state.name, "open")] = True
        unlocked = _unlock_linked_exits(location, state)  # type: ignore[arg-type]
        extra = (
            " Открыт проход: " + ", ".join(unlocked) + "."
            if unlocked else ""
        )
        return InteractionResult(
            summary=(
                f"{actor_name} с грохотом выбивает дверь «{state.name}»!{extra} "
                "Шум наверняка слышен поблизости."
            ),
            outcome_facts=(
                f"Door {state.name} is forced open. Noise: a loud crash alerts anyone nearby."
                + (f" Unlocked routes: {', '.join(unlocked)}." if unlocked else "")
            ),
        )
    if method == "lockpick":
        return InteractionResult(
            summary=f"{actor_name} возится с замком двери «{state.name}», но отмычка не поддаётся. Дверь остаётся запертой.",
        )
    return InteractionResult(
        summary=(
            f"{actor_name} наваливается на дверь «{state.name}», но она не поддаётся. "
            "Грохот и стук наверняка слышны поблизости."
        ),
        outcome_facts=(
            f"Door {state.name} resisted being forced. Noise: banging alerts anyone nearby."
        ),
    )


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
    raw = raw_input or ""
    if state.kind == "trap":
        if state.disarmed:
            return InteractionResult(
                summary=f"Ловушка «{state.name}» уже обезврежена.",
            )
        if state.sprung:
            return InteractionResult(
                summary=f"Ловушка «{state.name}» уже сработала.",
            )
        if _DISARM_RE.search(raw):
            if not state.discovered:
                return InteractionResult(
                    summary=f"{actor_name} не замечает механизма ловушки «{state.name}», чтобы её обезвредить.",
                )
            flags[_flag_key("trap", state.name, "disarmed")] = True
            flags[_flag_key("trap", state.name, "armed")] = False
            return InteractionResult(
                summary=f"{actor_name} обезвреживает ловушку «{state.name}».",
                outcome_facts=f"Trap {state.name} is discovered and disarmed.",
            )
        if _SEARCH_RE.search(raw):
            if state.discovered:
                return InteractionResult(
                    summary=f"Ловушка «{state.name}» уже обнаружена и взведена.",
                )
            flags[_flag_key("trap", state.name, "discovered")] = True
            return InteractionResult(
                summary=f"{actor_name} обнаруживает признаки ловушки «{state.name}».",
                outcome_facts=f"Trap {state.name} is discovered (still armed).",
            )
        if _MECHANISM_ACTIVATE_RE.search(raw) or _TOUCH_RE.search(raw):
            flags[_flag_key("trap", state.name, "discovered")] = True
            flags[_flag_key("trap", state.name, "sprung")] = True
            flags[_flag_key("trap", state.name, "armed")] = False
            return InteractionResult(
                summary=f"Ловушка «{state.name}» срабатывает!",
                outcome_facts=f"Trap {state.name} is sprung.",
            )
        return InteractionResult(
            summary=f"Ловушка «{state.name}» не меняется. Её нужно обыскать, обезвредить или осторожно обойти.",
        )

    if state.kind == "secret":
        if state.found:
            return InteractionResult(
                summary=f"Секрет «{state.name}» уже найден.",
            )
        if _SEARCH_RE.search(raw):
            flags[_flag_key("secret", state.name, "found")] = True
            return InteractionResult(
                summary=f"{actor_name} находит секрет: «{state.name}».",
                outcome_facts=f"Secret {state.name} is found.",
            )
        return InteractionResult(
            summary=f"{actor_name} не находит секрет «{state.name}». Его нужно обыскать.",
        )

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
                ) + " Либо можно попробовать вскрыть замок отмычкой или выбить дверь силой (потребуется проверка)."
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
