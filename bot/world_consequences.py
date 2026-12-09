"""Deterministic world reaction to the party's misdeeds.

When a peaceful NPC (friendly/neutral disposition) is killed, the world
must not simply move on. This module is the consequence layer invoked by
:func:`bot.pipeline.resolve.handle_npc_death` on the *murder* path
(``witnesses_turn_hostile=True``):

* the killer's relationship score with the victim and with every living
  witness drops — reputation (prices, labels) follows automatically via
  :mod:`app.relationships`;
* a town-alarm faction clock starts ticking (created on the first murder,
  advanced on later ones), so the authorities close in over time;
* a typed journal rumor records the deed for the campaign recap.

Deliberately best-effort: a missing DB, an unbound campaign, a locked file
or a legacy session shape must never break combat finalisation. Every step
is guarded and failures are logged at debug level.
"""
from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)

MURDER_RELATIONSHIP_DELTA = -40
"""Relationship hit the killer takes with the victim's memory/kin."""

WITNESS_RELATIONSHIP_DELTA = -15
"""Relationship hit with each living NPC who saw the murder."""

ALARM_CLOCK_NAME = "Розыск: убийство"
ALARM_CLOCK_TOTAL = 6
ALARM_TICK = 2
"""Segments added to the alarm clock per murder (fills after ~3 kills)."""


def _resolve_peer_id(campaign_id: str) -> int | None:
    """Reverse-lookup the VK peer bound to a Realm campaign, if any."""
    if not campaign_id:
        return None
    try:
        from app import characters

        with sqlite3.connect(str(characters.DB_PATH), timeout=10) as db:
            tables = {
                r[0] for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "realm_vk_campaigns" not in tables:
                return None
            row = db.execute(
                "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id=?",
                (str(campaign_id),),
            ).fetchone()
        return int(row[0]) if row else None
    except Exception:
        logger.debug("peer_id lookup failed campaign=%s", campaign_id, exc_info=True)
        return None


def _killer_identity(
    session: object, killer_name: str, peer_id: int | None,
) -> tuple[int | None, int | None]:
    """Best-effort ``(vk_user_id, character_id)`` for the named killer."""
    characters_map = getattr(session, "characters", None)
    if not isinstance(characters_map, dict) or not killer_name:
        return None, None
    for user_id, char in characters_map.items():
        if getattr(char, "name", None) != killer_name:
            continue
        try:
            user_id_int = int(user_id)
        except (TypeError, ValueError):
            continue
        try:
            from app import characters

            active = characters.get_active_character(user_id_int, peer_id=peer_id)
            if active:
                return user_id_int, int(active["id"])
        except Exception:
            logger.debug("active-character lookup failed user=%s", user_id, exc_info=True)
        return user_id_int, None
    return None, None


def _witnesses(session: object, location: object, victim_name: str) -> list[str]:
    """Names of living NPCs sharing the scene with the victim."""
    npcs = getattr(session, "npcs", None)
    if not isinstance(npcs, dict):
        return []
    present = None
    if location is not None:
        present = {
            str(n).casefold()
            for n in (getattr(location, "npcs_present", None) or [])
        }
    names: list[str] = []
    for npc in npcs.values():
        name = getattr(npc, "name", None)
        if not name or name == victim_name:
            continue
        if not getattr(npc, "is_alive", True):
            continue
        if present is not None and name.casefold() not in present:
            continue
        names.append(name)
    return names


def _apply_relationship_hit(
    vk_user_id: int,
    character_id: int | None,
    npc_name: str,
    delta: int,
    reason: str,
    peer_id: int | None,
) -> bool:
    if character_id is None or peer_id is None or not npc_name:
        return False
    try:
        from app.relationships import adjust_relationship, init_relationships

        init_relationships()
        adjust_relationship(
            vk_user_id, character_id, npc_name, delta,
            reason=reason, peer_id=peer_id,
        )
        return True
    except Exception:
        logger.debug(
            "relationship hit failed npc=%s user=%s", npc_name, vk_user_id,
            exc_info=True,
        )
        return False


def _raise_alarm(campaign_id: str, victim_name: str) -> dict | None:
    """Create or advance the town-alarm faction clock. Returns the clock."""
    if not campaign_id:
        return None
    try:
        from app import factions

        init = getattr(factions, "init_factions", None)
        if init is not None:
            init()
        existing = next(
            (
                clock for clock in factions.list_clocks(campaign_id)
                if clock.get("name") == ALARM_CLOCK_NAME
                and clock.get("status") != "completed"
            ),
            None,
        )
        if existing is not None:
            updated = factions.adjust_clock(
                campaign_id, int(existing["id"]), ALARM_TICK,
            )
        else:
            created = factions.create_clock(
                campaign_id, ALARM_CLOCK_NAME,
                total=ALARM_CLOCK_TOTAL,
                note="Горожане и стража ищут убийцу мирного жителя.",
            )
            updated = factions.adjust_clock(
                campaign_id, int(created["id"]), ALARM_TICK,
            )
        return updated
    except Exception:
        logger.debug("alarm clock failed campaign=%s victim=%s",
                     campaign_id, victim_name, exc_info=True)
        return None


def register_murder(
    *,
    session: object,
    campaign_id: str,
    killer_name: str | None,
    victim_name: str,
    location: object | None = None,
    peer_id: int | None = None,
) -> dict:
    """Apply the deterministic consequences of killing a peaceful NPC.

    Returns a small report dict (never raises). ``session`` is only read
    for the killer's identity and the witnesses in ``location``.
    """
    report: dict = {
        "peer_id": peer_id,
        "killer": None,
        "relationship_hits": [],
        "alarm": None,
    }
    if not victim_name:
        return report

    resolved_peer = peer_id if peer_id is not None else _resolve_peer_id(campaign_id)
    report["peer_id"] = resolved_peer

    vk_user_id, character_id = _killer_identity(session, killer_name or "", resolved_peer)
    report["killer"] = (
        {"vk_user_id": vk_user_id, "character_id": character_id}
        if vk_user_id is not None else None
    )

    if vk_user_id is None:
        return report

    # Victim + witnesses lose standing with the killer.
    if _apply_relationship_hit(
        vk_user_id, character_id, victim_name, MURDER_RELATIONSHIP_DELTA,
        "убийство мирного жителя", resolved_peer,
    ):
        report["relationship_hits"].append(victim_name)

    for witness in _witnesses(session, location, victim_name):
        if _apply_relationship_hit(
            vk_user_id, character_id, witness, WITNESS_RELATIONSHIP_DELTA,
            "свидетель убийства", resolved_peer,
        ):
            report["relationship_hits"].append(witness)

    # Town alarm clock.
    report["alarm"] = _raise_alarm(campaign_id, victim_name)

    # Typed journal rumor for the recap.
    if resolved_peer is not None:
        try:
            from app.campaign_memory import add_journal_entry

            where = getattr(location, "name", None) if location is not None else None
            text = (
                f"Убийство мирного жителя: {killer_name or 'группа'} убил(и) "
                f"{victim_name}" + (f" в локации «{where}»." if where else ".")
            )
            add_journal_entry(int(resolved_peer), "слух", text)
        except Exception:
            logger.debug("murder journal entry failed peer=%s", resolved_peer, exc_info=True)

    logger.info(
        "world_consequences: murder registered campaign=%s killer=%s victim=%s hits=%d alarm=%s",
        campaign_id, killer_name, victim_name,
        len(report["relationship_hits"]),
        bool(report["alarm"]),
    )
    return report
