"""Centralised end-of-combat finalisation.

Single entry point called by :class:`bot.combat_turn_manager.TurnManager`
and :meth:`bot.action_pipeline.ActionPipeline._resolve_flee` (and the
truce path) to wrap up a combat encounter: build a structured summary,
apply XP to survivors, purge transient conditions, and freeze the state
for the hub UI to render.

The function is **idempotent** — guarded by ``CombatState._finalized`` —
so both the pipeline-level finalisation (flee/truce) and the TurnManager's
post-``advance_turn`` call can run without double-counting XP or removing
already-removed conditions.

No LLM calls. Pure Python.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from engine.character import add_xp, check_level_up
from engine.combat import CombatEndReason, CombatSide, CombatState, Combatant
from engine.conditions import ConditionType, remove_condition
from engine.npc_stat_block import NPCTier
from world.npc import NPCDisposition

if TYPE_CHECKING:
    from bot.game_session import GameSession

logger = logging.getLogger(__name__)


# XP rewards by tier — MVP values, no progression curve.
_XP_BY_TIER: dict[NPCTier, int] = {
    NPCTier.MINION: 50,
    NPCTier.ELITE: 150,
    NPCTier.BOSS: 500,
}
_XP_FALLBACK = 25
"""XP granted for enemies without a stat_block (legacy / trivial NPCs)."""

# Conditions that make no sense to carry over once the fight is over.
_TRANSIENT_CONDITIONS: frozenset[ConditionType] = frozenset(
    {
        ConditionType.SURPRISED,
        ConditionType.CONCENTRATING,
        ConditionType.DODGING,
    },
)


@dataclass
class CombatEndSummary:
    """Structured output of :func:`finalize_combat`.

    Consumed by :func:`bot.embeds.combat_end_embed.build_combat_end_embed`
    to render the end-of-fight recap. All list fields default to empty so
    an embed can safely show only the populated ones.
    """

    reason: CombatEndReason
    rounds_taken: int
    survivors_pc: list[str] = field(default_factory=list)
    survivors_enemy: list[str] = field(default_factory=list)
    killed_pcs: list[str] = field(default_factory=list)
    killed_enemies: list[str] = field(default_factory=list)
    innocents_killed: list[str] = field(default_factory=list)
    """Names of fallen combatants who were *peaceful* NPCs before the
    fight (friendly/neutral disposition) — killing them is murder, not a
    battlefield victory. They are excluded from ``xp_earned`` and their
    death triggers world consequences (witnesses turn hostile, reputation
    drops, a town alarm clock advances)."""
    fled_pcs: list[str] = field(default_factory=list)
    loot_items: list[str] = field(default_factory=list)
    xp_earned: int = 0
    """XP *per surviving PC* — the value is already applied to each
    survivor's ``Character.xp`` by :func:`finalize_combat` on the first
    call. Embeds display this as 'Experience earned per survivor'."""
    level_ups: list[str] = field(default_factory=list)
    """Names of PCs whose XP passed the next-level threshold. Surfaces the
    ``/level_up`` hint in the end embed — no automatic levelup (cf. task
    80 plan). Computed after ``add_xp`` runs on each survivor."""
    narrative: str = ""


def finalize_combat(
    session: "GameSession",
    reason: CombatEndReason,
) -> CombatEndSummary:
    """Wrap up the active combat on ``session`` and return a recap summary.

    First call: mutates ``session.combat_state`` (flips ``is_active`` off,
    sets ``end_reason``, applies XP to survivor PCs, purges SURPRISED and
    CONCENTRATING conditions). Sets the private ``_finalized`` flag so
    subsequent calls are short-circuited.

    Subsequent calls: return an equivalent ``CombatEndSummary`` computed
    from the frozen state without re-applying any effect. This is the
    idempotence guarantee used by the pipeline → TurnManager handoff
    (see task 80 plan).

    ``session.combat_state`` is **not** reset to ``None`` — the state
    stays for inspection, tests, and post-combat history. The next call
    to :mod:`bot.combat_entry` resets it before bootstrapping a new
    encounter.
    """
    state = session.combat_state
    if state is None:
        raise ValueError("finalize_combat called with no active combat_state")

    # Classify once, on the first run: which fallen ENEMY combatants were
    # peaceful NPCs (murder) rather than genuine opponents. Cached on the
    # state because the first run's death propagation removes the victim
    # from ``session.npcs`` — a second (idempotent) call must reuse it.
    if not state._finalized:
        state._innocents_killed = _classify_innocents(session, state)
    innocents = set(state._innocents_killed)

    summary = _compute_summary(state, reason, innocents=innocents)

    if state._finalized:
        logger.debug(
            "finalize_combat: already finalized combat_id=%s reason=%s "
            "(returning recomputed summary)",
            state.combat_id,
            reason,
        )
        return summary

    # First-run mutations — guarded by the _finalized flag.
    state.end_reason = reason
    state.is_active = False

    level_ups = _apply_xp_to_survivors(state, summary.xp_earned)
    summary.level_ups = level_ups
    _cleanup_combat_state(session, state)
    _propagate_enemy_deaths(session, state)

    state._finalized = True

    logger.info(
        "finalize_combat: combat_id=%s reason=%s rounds=%d xp_per_survivor=%d "
        "killed_enemies=%d killed_pcs=%d fled_pcs=%d",
        state.combat_id,
        reason,
        summary.rounds_taken,
        summary.xp_earned,
        len(summary.killed_enemies),
        len(summary.killed_pcs),
        len(summary.fled_pcs),
    )
    return summary


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _compute_summary(
    state: CombatState,
    reason: CombatEndReason,
    *,
    innocents: set[str] | None = None,
) -> CombatEndSummary:
    """Pure computation of a ``CombatEndSummary`` from a combat state.

    Does not mutate ``state``. Safe to call on an already-finalised state
    (idempotence path).

    ``innocents`` names fallen ENEMY combatants who were peaceful NPCs:
    they are listed in ``innocents_killed`` and excluded from the XP total
    (murder earns no battle experience).
    """
    innocents = innocents or set()
    survivors_pc: list[str] = []
    killed_pcs: list[str] = []
    fled_pcs: list[str] = []
    survivors_enemy: list[str] = []
    killed_enemies: list[Combatant] = []

    for c in state.combatants:
        if c.side == CombatSide.PLAYER:
            if not c.is_alive:
                killed_pcs.append(c.name)
            elif c.fled:
                fled_pcs.append(c.name)
            else:
                survivors_pc.append(c.name)
        else:  # ENEMY
            if not c.is_alive:
                killed_enemies.append(c)
            elif not c.fled:
                survivors_enemy.append(c.name)

    # XP total — sum per tier, minus civilian casualties, then divide
    # equally among PC survivors. Killing peaceful NPCs never rewards XP.
    xp_total = sum(
        _xp_for_enemy(c) for c in killed_enemies if c.name not in innocents
    )
    xp_per_survivor = (
        xp_total // len(survivors_pc) if survivors_pc else 0
    )

    # Loot MVP — the primary attack name of each fallen enemy becomes a
    # placeholder trophy. Richer loot tables are left to a future chantier.
    loot_items: list[str] = []
    for enemy in killed_enemies:
        sb = enemy.stat_block
        if sb is not None and sb.attacks:
            loot_items.append(sb.attacks[0].name)

    return CombatEndSummary(
        reason=reason,
        rounds_taken=state.round_number,
        survivors_pc=survivors_pc,
        survivors_enemy=survivors_enemy,
        killed_pcs=killed_pcs,
        killed_enemies=[c.name for c in killed_enemies],
        innocents_killed=[c.name for c in killed_enemies if c.name in innocents],
        fled_pcs=fled_pcs,
        loot_items=loot_items,
        xp_earned=xp_per_survivor,
    )


def _classify_innocents(session: "GameSession", state: CombatState) -> list[str]:
    """Names of fallen ENEMY combatants that were peaceful NPCs pre-combat.

    A combatant is an *innocent* when the session still knows an NPC of
    that name whose disposition is not HOSTILE/UNFRIENDLY. Unknown names
    (generic spawns, materialised foes) are treated as genuine enemies.
    """
    npcs = getattr(session, "npcs", None)
    if not isinstance(npcs, dict):
        return []
    innocent: list[str] = []
    for c in state.combatants:
        if c.side != CombatSide.ENEMY or c.is_alive:
            continue
        npc = npcs.get(c.name)
        if npc is None:
            continue
        disposition = getattr(npc, "disposition", None)
        if disposition in (NPCDisposition.HOSTILE, NPCDisposition.UNFRIENDLY):
            continue
        innocent.append(c.name)
    return innocent


def _xp_for_enemy(enemy: Combatant) -> int:
    """XP reward for a single fallen enemy, based on stat_block tier."""
    sb = enemy.stat_block
    if sb is None:
        return _XP_FALLBACK
    return _XP_BY_TIER.get(sb.tier, _XP_FALLBACK)


def _apply_xp_to_survivors(
    state: CombatState, xp_per_survivor: int,
) -> list[str]:
    """Credit ``xp_per_survivor`` to every alive, non-fled PC in ``state``.

    No levelup triggered here — the ``/level_up`` command remains the
    single entry point for levelup. This helper only bumps the raw XP
    counter on each survivor's ``Character`` via :func:`engine.character.add_xp`
    and returns the names of PCs whose XP crossed the next-level threshold
    so the embed can surface a "level up available" hint.
    """
    level_ups: list[str] = []
    if xp_per_survivor <= 0:
        return level_ups
    for c in state.combatants:
        if c.side != CombatSide.PLAYER:
            continue
        if not c.is_alive or c.fled:
            continue
        add_xp(c.character, xp_per_survivor)
        if check_level_up(c.character):
            level_ups.append(c.name)
    return level_ups


def _propagate_enemy_deaths(
    session: "GameSession", state: CombatState,
) -> None:
    """Mark world-level NPCs killed in this encounter as dead (audit C4).

    ``build_npc_combatant`` copies each NPC into a fresh ``Character`` —
    combat damage and death only touch the copy. Without this hook the
    defeated boss stays alive at full HP, listed in ``npcs_present``, and
    answers TALK. Delegates to the shared
    :func:`bot.pipeline.resolve.handle_npc_death` propagator (same one
    the trivial-kill path uses), with ``witnesses_turn_hostile=False``
    for genuine opponents — a real combat casualty is not murder. Fallen
    NPCs classified as *innocents* (see :func:`_classify_innocents`)
    instead propagate with ``witnesses_turn_hostile=True`` so the murder
    has world consequences.

    Persistence uses the TurnManager's ``db_factory`` when one is wired
    on the session (live flow); otherwise the in-memory propagation alone
    keeps the scene coherent and the next checkpoint persists it.

    Defensive about session shape: legacy tests pass ``MagicMock``
    sessions — anything without a real ``npcs`` dict is skipped.
    """
    # Local import: resolve.py imports finalize_combat (locally) too —
    # keeping both imports function-scoped avoids any import-order cycle.
    from bot.pipeline.resolve import handle_npc_death
    from world.location import Location
    from world.npc import NPC

    npcs = getattr(session, "npcs", None)
    if not isinstance(npcs, dict):
        return

    location = getattr(session, "current_location", None)
    if not isinstance(location, Location):
        location = None
    campaign_id = str(getattr(getattr(session, "campaign", None), "id", "") or "")
    turn_manager = getattr(session, "combat_turn_manager", None)
    db_factory = getattr(turn_manager, "db_factory", None)

    killer = next(
        (
            c.character for c in state.combatants
            if c.side == CombatSide.PLAYER and c.is_alive and not c.fled
        ),
        None,
    )

    innocent_names = set(state._innocents_killed)
    for combatant in state.combatants:
        if combatant.side != CombatSide.ENEMY or combatant.is_alive:
            continue
        npc = npcs.get(combatant.name)
        if not isinstance(npc, NPC) or not npc.is_alive:
            continue  # unknown to the session, or already propagated
        # A peaceful NPC cut down in a fight the party picked is murder:
        # witnesses turn hostile and the world reacts. Genuine opponents
        # (hostile/unfriendly, or unknown spawns) stay plain casualties.
        is_innocent = combatant.name in innocent_names
        try:
            handle_npc_death(
                npc=npc,
                killer=killer,
                location=location,
                npcs=npcs,
                session=session,
                campaign_id=campaign_id,
                db_factory=db_factory,
                witnesses_turn_hostile=is_innocent,
            )
        except Exception:
            logger.exception(
                "Combat-end death propagation failed npc=%s campaign=%s",
                combatant.name, campaign_id,
            )


def _cleanup_combat_state(
    session: "GameSession", state: CombatState,
) -> None:
    """Purge transient conditions from surviving combatants.

    SURPRISED, CONCENTRATING and DODGING make no sense once combat ends:
    - SURPRISED is a first-round-only marker.
    - CONCENTRATING can keep ticking off-combat, but since we freeze the
      state, any concentration-bound effect is orphaned. Dropping it here
      keeps the narrative contract simple.
    - DODGING (Defend action) only modifies attack rolls within the
      encounter.

    Every other condition (POISONED, PRONE, FRIGHTENED, etc.) is
    preserved — those can legitimately persist out of combat.
    """
    for c in state.combatants:
        if not c.is_alive:
            continue
        for cond_type in _TRANSIENT_CONDITIONS:
            # remove_condition is a no-op if the condition isn't present,
            # so we don't need to pre-check — but it does log a warning,
            # which would be noisy. Gate on presence.
            if any(ac.condition_type == cond_type for ac in c.conditions):
                remove_condition(c.conditions, cond_type)
