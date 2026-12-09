"""Player-driven world mutation: burning/smashing scene structures.

The engine has no generic way to persist "the players burned the house" —
a destructive IMPROVISE only produced narration, so the next turn showed an
intact building (playtest 2026-12-09: the tower destruction loop). This
module turns a destructive action resolved against a *scene object* into a
persistent ``Location.state_flags`` entry :

    structure:<object>:сгорел      bool
    structure:<object>:разрушен    bool

The flag survives restarts and is surfaced to the narrator via
:func:`world.interactions.get_visible_state_flags`, so the world stays
consistent instead of resetting.

Deliberately scoped: only visible scene objects (``items_available`` and
named interactables) can be destroyed — NOT exits or locations — so a
smashed bridge never soft-locks navigation or erases plot-critical places.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from world.location import Location

_BURN_RE = re.compile(
    r"\b(?:сожг\w*|сжига\w*|сжеч\w*|поджига\w*|поджеч\w*|подожг\w*|поджёг\w*|"
    r"поджег\w*|подпал\w*|зажига\w*|зажеч\w*|зажг\w*|выжига\w*|"
    r"спали\w*|опаля\w*|пожар\w*|воспламен\w*|"
    r"burn\w*|set\s+fire)\b",
    re.IGNORECASE,
)
_SMASH_RE = re.compile(
    r"\b(?:слома\w*|слом\w*|разлома\w*|разлом\w*|обруш\w*|разруш\w*|снос\w*|"
    r"снош\w*|взорв\w*|подорв\w*|круш\w*|разнес\w*|разнёс\w*|"
    r"break\w*|smash\w*|collapse\w*|destroy\w*|demolish\w*)\b",
    re.IGNORECASE,
)
_FIRE_SOURCE_RE = re.compile(
    r"\b(?:масл\w*|факел\w*|огнив\w*|трут\w*|спичк\w*|кремень|зажига\w*|"
    r"torch\w*|oil\b|tinder\w*|flint\w*|lighter\w*)\b",
    re.IGNORECASE,
)
_FIRE_SPELL_RE = re.compile(
    r"огненн\w*|фаербол|fireball|огненный\s+шар|поджиг\w*|жгучий\s+луч|"
    r"палящ\w*|burning\s+hands",
    re.IGNORECASE,
)

STATE_BURNED = "сгорел"
STATE_RUINED = "разрушен"


@dataclass
class DestructionResult:
    summary: str
    outcome_facts: str
    flag_key: str
    already: bool = False


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-zа-яё0-9]+", str(text or "").casefold().replace("ё", "е")))


def _scene_objects(location: Location | None) -> list[str]:
    """Visible, destroyable scene objects (items + interactables). Exits excluded."""
    if location is None:
        return []
    from world.interactions import get_interactables

    names = list(getattr(location, "items_available", None) or [])
    names += list(get_interactables(location).keys())
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        key = str(name).strip().casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(str(name).strip())
    return out


def _word_matches(word: str, text_words: set[str]) -> bool:
    """Whether one significant name-word appears in the text.

    Longer words match by 4-char stem (``башня`` → ``башне``); 3-letter
    words match as a prefix (``дом`` → ``доме``) so inflected short object
    names still resolve. Only significant words are passed in.
    """
    stem = word if len(word) == 3 else word[:4]
    return any(tw == word or tw.startswith(stem) for tw in text_words)


def _name_match_score(name: str, text_words: set[str]) -> int:
    return sum(
        1 for w in _words(name) if len(w) >= 3 and _word_matches(w, text_words)
    )


def _matches(name: str, text_words: set[str]) -> bool:
    return _name_match_score(name, text_words) > 0


def detect_destruction(location: Location | None, raw_input: str) -> tuple[str, str] | None:
    """Return ``(target, state)`` for a destructive action on a scene object.

    ``None`` when the text carries no destruction verb or no visible scene
    object matches. Only scene objects are considered — never exits/locations.
    """
    text = str(raw_input or "")
    if not text:
        return None
    if _BURN_RE.search(text):
        state = STATE_BURNED
    elif _SMASH_RE.search(text):
        state = STATE_RUINED
    else:
        return None

    words = _words(text)
    best: str | None = None
    best_score = 0
    for name in _scene_objects(location):
        score = _name_match_score(name, words)
        if score > best_score:
            best, best_score = name, score
    if best is None:
        return None
    return best, state


def has_fire_source(inventory: object, raw_input: str) -> bool:
    """Whether the actor plausibly has something to start a fire with."""
    text = str(raw_input or "")
    if _FIRE_SPELL_RE.search(text) or _FIRE_SOURCE_RE.search(text):
        return True
    items = getattr(inventory, "items", None) or []
    for item in items:
        name = getattr(item, "name", None)
        if name and _FIRE_SOURCE_RE.search(str(name)):
            return True
    return False


def apply_destruction(
    location: Location | None, target: str, state: str,
) -> DestructionResult:
    """Persist a structure condition. Idempotent on repeated actions."""
    flag_key = f"structure:{target}:{state}"
    already = False
    if location is not None:
        flags = location.state_flags if isinstance(location.state_flags, dict) else {}
        already = bool(flags.get(flag_key))
        if not already:
            flags[flag_key] = True
            location.state_flags = flags

    if state == STATE_BURNED:
        verb = "сгорает дотла"
        fact = f"Player burned «{target}» — it is destroyed by fire."
    else:
        verb = "разлетается на куски и оседает"
        fact = f"Player destroyed «{target}» — it is left in ruins."

    if already:
        summary = f"«{target}» уже уничтожено — на месте только обломки и зола."
        facts = (
            f"«{target}» was already destroyed earlier; the flag {flag_key} "
            "is set. Do NOT describe it as intact."
        )
    else:
        summary = f"«{target}» {verb}."
        facts = (
            f"{fact} Environment flag set: {flag_key}. The world is now "
            "changed — do not reset it."
        )
    return DestructionResult(summary=summary, outcome_facts=facts, flag_key=flag_key, already=already)
