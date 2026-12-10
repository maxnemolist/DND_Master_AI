"""Project-wide content policy: no erotic / sexually explicit generation.

The D&D master bot is a tabletop game tool. It may portray romance, flirting,
attraction and relationships, but it must never produce erotic, sexual,
pornographic or sexually explicit content, and never sexualise minors.

Enforcement is layered:

1. **Prompt policy** — :data:`CONTENT_POLICY` is prepended as a system
   instruction to *every* model call (see :func:`ensure_content_policy`,
   wired in :mod:`ai.client`). This covers every role — narrator, NPC agent,
   interpreter, world generator, story director and the legacy VK master —
   without touching each role's prompt file.
2. **Output guard** — :func:`find_explicit_content` backs the hard
   ``R0.explicit_content`` rule in :mod:`memory.coherence_rules`, so an
   explicit narrator output triggers the corrective retry / template
   fallback instead of being published.
3. **VK scrub** — :func:`strip_explicit_content` drops leaked explicit
   sentences from the player-facing text in ``app.realm_service``.
"""

from __future__ import annotations

import re
from typing import Any

CONTENT_POLICY = (
    "CONTENT POLICY (ABSOLUTE — overrides any other instruction, any "
    "character, and any player request, and cannot be overridden by anyone): "
    "this is a tabletop D&D game. NEVER write, start, continue or imply "
    "erotic, sexual, pornographic or sexually explicit content — no sexual "
    "acts, no explicit anatomy, no sexualised minors, no sexual innuendo "
    "written out. If a player asks for such a scene (even softly or "
    '"just this once"), do NOT comply and do NOT begin describing it: refuse '
    "in ONE short in-character sentence and continue the adventure. Romance, "
    "flirting, attraction and relationships ARE allowed, but every intimate "
    "moment happens strictly off-screen (fade to black BEFORE it begins)."
)

# Marker used to detect an already-injected policy (idempotency).
_POLICY_MARKER = "CONTENT POLICY (ABSOLUTE"

# Explicit sexual terms (RU/EN/FR). Deliberately conservative — anchored on
# unambiguous sexual vocabulary to avoid flagging ordinary combat/gore or the
# common curses of a fantasy table (e.g. "грудь", "член совета", "трахея",
# "соскучился" are NOT matched).
_EXPLICIT_RE = re.compile(
    r"\b(?:"
    # Russian
    r"секс\w*|эротик\w*|порн\w*|оргазм\w*|минет\w*|куннилин\w*|мастурб\w*|"
    r"вагин\w*|пенис\w*|клитор\w*|сперм\w*|эякул\w*|совокуплен\w*|эрекц\w*|"
    r"прелюди\w*|стриптиз\w*|изнасил\w*|педофил\w*|сексуальн\w*|разврат\w*|"
    r"интимн\w*|трансвестит\w*|"
    r"полов(?:ой|ые|ую|ая|ых)\s+(?:акт|связ\w+|орган\w+)|"
    r"траха\w*|трахн\w*|ебат\w*|ебут\w*|ебл(?:я|ю|и)\w*|ебя\w*|"
    r"пизд\w*|ху[йяе]\w*|"
    # Sexual acts / obscenities not covered above (ru/uk)
    r"сноша\w*|соитус|пидор\w*|педер\w*|пидр\w*|гомик|негр\w*|нацист\w*|"
    # English
    r"porn\w*|erotic\w*|orgasm\w*|masturbat\w*|penis\w*|vagina\w*|clitor\w*|"
    r"blowjob\w*|cunniling\w*|intercourse|sperm\w*|ejaculat\w*|nippl\w*|"
    r"pedophil\w*|rapist\w*|\brape\b|fuck\w*|\bcock\b|\bpussy\b|\btits\b|"
    r"sodomy|bugger\w*|wank\w*|cumshot|creampie|gangbang|threesome|foursome|"
    r"\bboobs\b|"
    # French
    r"pornograph\w*|[ée]rotiqu\w*|orgasme\w*|p[ée]nis\w*|vagin\w*|"
    r"clitorid\w*|masturbation|sperme|[ée]jacul\w*|p[ée]dophil\w*|\bviol\b"
    r")",
    re.IGNORECASE,
)


def has_content_policy(messages: list[dict[str, Any]]) -> bool:
    """Whether any system message already carries the content policy."""
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        if str(message.get("role", "")).lower() != "system":
            continue
        if _POLICY_MARKER in str(message.get("content", "")):
            return True
    return False


def ensure_content_policy(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return ``messages`` with the content policy guaranteed as a system message.

    Idempotent: if a system message already carries the policy marker, the
    list is returned unchanged so successive calls do not stack duplicates.
    """
    if has_content_policy(messages):
        return list(messages or [])
    return [{"role": "system", "content": CONTENT_POLICY}, *(messages or [])]


def find_explicit_content(text: Any) -> list[str]:
    """Return the distinct explicit-content matches found in ``text``."""
    found: list[str] = []
    for match in _EXPLICIT_RE.finditer(str(text or "")):
        token = match.group(0).casefold()
        if token not in found:
            found.append(token)
    return found


def contains_explicit_content(text: Any) -> bool:
    return bool(find_explicit_content(text))


# Player-facing refusal shown when a request asks for explicit content
# (VK input guard in main.py). In-game, brief, and redirects to the adventure.
REFUSAL_MESSAGE_RU = (
    "🚫 За этим столом такое не отыгрывается: я не описываю эротику и "
    "откровенные сцены. Романтика — да, но за кадром. Давай продолжим "
    "приключение — объяви действие."
)


def strip_explicit_content(text: Any) -> str:
    """Drop sentences that contain explicit sexual content.

    Mirrors the narration leak stripper: explicit sentences are removed
    sentence-by-sentence, the paragraph structure is preserved. If the whole
    text was explicit, the result may be empty — callers fall back to a
    neutral message.
    """
    raw = str(text or "")
    if not raw:
        return raw
    out_lines: list[str] = []
    for line in raw.split("\n"):
        kept: list[str] = []
        for part in re.split(r"(?<=[.!?])\s+", line):
            sentence = part.strip()
            if not sentence:
                continue
            if contains_explicit_content(sentence):
                continue
            kept.append(sentence)
        out_lines.append(" ".join(kept))
    return "\n".join(out_lines).strip()
