"""Background world ticks after an exploration turn (best-effort).

Three deterministic systems, mirroring richer AI-DM engines at a fraction of
the machinery:

* **Post-narrative disposition inference** — the narrator's reply to an NPC
  is scanned for warm/hostile markers; the NPC's disposition toward the
  party (and the character->NPC relationship score) shifts accordingly.
  Keyword inference only — never an extra model call, never raises.
* **NPC goal ticks** — each present NPC with a personal goal rolls a d20
  per turn; a natural 20 advances the goal and is journalled as a rumor.
* **Faction clocks** — on a natural 20 one active faction clock gains a
  segment (completion is journalled by ``app.factions`` itself).
"""

from __future__ import annotations

import logging

from engine.dice import roll
from world.npc import NPCDisposition

logger = logging.getLogger(__name__)

_WARM_STEMS = (
    "благодар",
    "спасибо",
    "рад тебе",
    "рад вас",
    "рад видеть",
    "друг мой",
    "помог",
    "замечательн",
    "прекрасн",
    "отлично",
    "умоляю",
    "по гроб жизни",
    "счастлив",
)
_HOSTILE_STEMS = (
    "ненавиж",
    "убирайся",
    "вон отсюда",
    "убью",
    "враг",
    "проклят",
    "предател",
    "мерзавец",
    "подлец",
    "сгинь",
    "ненависть",
)

_DISPOSITION_ORDER = [
    NPCDisposition.HOSTILE,
    NPCDisposition.UNFRIENDLY,
    NPCDisposition.NEUTRAL,
    NPCDisposition.FRIENDLY,
    NPCDisposition.ALLIED,
]


def infer_disposition_shift(dialogue: str) -> int:
    """Signed disposition shift (−2..+2) inferred from an NPC's reply text."""
    text = str(dialogue or "").casefold()
    if not text:
        return 0
    warm = sum(1 for stem in _WARM_STEMS if stem in text)
    hostile = sum(1 for stem in _HOSTILE_STEMS if stem in text)
    return max(-2, min(2, warm - hostile))


def apply_disposition_shift(npc, shift: int) -> NPCDisposition:
    """Move ``npc.disposition`` along the ladder by ``shift`` (clamped)."""
    index = _DISPOSITION_ORDER.index(npc.disposition)
    index = max(0, min(len(_DISPOSITION_ORDER) - 1, index + int(shift)))
    npc.disposition = _DISPOSITION_ORDER[index]
    return npc.disposition


def tick_world(
    *,
    session,
    peer_id: int,
    user_id: int,
    npc_name: str | None = None,
    dialogue: str = "",
    db_factory=None,
) -> list[str]:
    """Run one background tick after a successful exploration turn."""
    notes: list[str] = []

    # --- Post-narrative disposition inference ------------------------------
    shift = infer_disposition_shift(dialogue) if npc_name else 0
    if npc_name and shift:
        npc = (getattr(session, "npcs", None) or {}).get(npc_name)
        if npc is not None:
            new_disposition = apply_disposition_shift(npc, shift)
            notes.append(f"{npc.name}: отношение → {new_disposition.value}")
            if db_factory is not None:
                try:
                    from bot.persistence import persist_session

                    persist_session(db_factory, session)
                except Exception:
                    logger.warning("Persist after disposition tick failed", exc_info=True)
            # Mirror into the character->NPC relationship score (prices,
            # reputation) — only for the acting player's active hero.
            try:
                from app import characters
                from app.relationships import adjust_relationship

                active = characters.get_active_character(user_id, peer_id=peer_id)
                if active:
                    adjust_relationship(
                        int(user_id),
                        int(active["id"]),
                        npc_name,
                        shift * 2,
                        reason="Ход диалога (выведено из реплики NPC)",
                        peer_id=int(peer_id),
                    )
            except Exception:
                logger.debug("Relationship inference failed", exc_info=True)

    # --- NPC goal ticks -----------------------------------------------------
    try:
        from app.campaign_memory import add_journal_entry

        present = {
            str(name).casefold()
            for name in (getattr(session.current_location, "npcs_present", []) or [])
        }
        for npc in (getattr(session, "npcs", None) or {}).values():
            goal = str(getattr(npc, "goal", "") or "").strip()
            if not goal:
                continue
            if present and npc.name.casefold() not in present:
                continue
            result = roll("1d20")
            if result.rolls and result.rolls[0] == 20:
                add_journal_entry(
                    int(peer_id),
                    "слух",
                    f"{npc.name} продвигается к своей цели: {goal}",
                )
                notes.append(f"Цель {npc.name} сдвинулась с места.")
    except Exception:
        logger.debug("NPC goal tick failed", exc_info=True)

    # --- Faction clock tick -------------------------------------------------
    try:
        from app import factions

        campaign_id = str(session.campaign.id)
        clocks = [
            clock for clock in factions.list_clocks(campaign_id)
            if str(clock.get("status") or "active") == "active"
        ]
        if clocks:
            result = roll("1d20")
            if result.rolls and result.rolls[0] == 20:
                clock = clocks[result.total % len(clocks)]
                factions.adjust_clock(campaign_id, int(clock["id"]), 1)
                notes.append(f"Часы «{clock['name']}»: +1 сегмент.")
    except Exception:
        logger.debug("Faction clock tick failed", exc_info=True)

    return notes
