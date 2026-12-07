"""Standalone session persistence — extracted from SessionCog for reuse.

Called by both ``SessionCog._persist_session()`` and the auto-checkpoint
in ``ActionPipeline`` (B1 fix).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from db.repositories import (
    CampaignRepository,
    LocationRepository,
    NPCRepository,
    PlayerCharacterRepository,
    StoryArcRepository,
)

if TYPE_CHECKING:
    from bot.game_session import GameSession

logger = logging.getLogger(__name__)


def persist_session(db_factory: Callable[[], Any], session: GameSession) -> None:
    """Save campaign, characters, combat state, NPCs, and story arc to DB.

    This is a **synchronous** helper designed to be called from
    ``asyncio.to_thread`` when used inside async code.
    """
    db_session = db_factory()
    try:
        # Campaign + combat state
        session.campaign.combat_state_json = (
            session.combat_state.model_dump_json()
            if session.combat_state is not None
            else None
        )
        camp_repo = CampaignRepository(db_session)
        # Compare-and-swap on the loaded version: a stale session (e.g. a
        # second process saved combat meanwhile) must fail loudly here
        # instead of overwriting the newer combat_state_json.
        camp_repo.update(
            session.campaign,
            expected_version=int(getattr(session.campaign, "combat_state_version", 0) or 0),
        )

        # Current location — beat effects mutate it in memory (unlocked
        # exits, state flags, spawned NPCs/items) while the advanced arc is
        # persisted below. Saving both in the same transaction keeps world
        # and story in lockstep across restarts (H5).
        loc_repo = LocationRepository(db_session)
        if session.current_location is not None:
            loc_repo.upsert(session.current_location, session.campaign.id)

        # Player characters
        pc_repo = PlayerCharacterRepository(db_session)
        for user_id, char in session.characters.items():
            inv = session.inventories.get(user_id)
            spell = session.spellcasters.get(user_id)
            if inv is not None:
                pc_repo.upsert(user_id, session.campaign.id, char, inv, spell)

        # NPCs
        npc_repo = NPCRepository(db_session)
        for npc in session.npcs.values():
            npc_repo.upsert(npc, session.campaign.id)

        # Story arc
        if session.story_arc:
            arc_repo = StoryArcRepository(db_session)
            arc_repo.upsert(session.story_arc)

        try:
            for issue in loc_repo.validate_campaign_graph(session.campaign.id):
                logger.warning(
                    "Location graph issue in campaign %s: %s", session.campaign.id, issue
                )
        except Exception:
            logger.exception(
                "Location graph validation failed for campaign %s", session.campaign.id
            )

        db_session.commit()
    except Exception:
        # Roll back partial writes so the next save starts from a clean
        # session state. Re-raise so the caller surfaces the failure.
        db_session.rollback()
        raise
    finally:
        db_session.close()
