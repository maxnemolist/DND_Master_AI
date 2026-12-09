"""Combat TurnManager.

Drives the turn lifecycle of a combat encounter inside a Discord channel:

- Posts the "⚔️ Combat commence" banner once when combat bootstraps.
- Maintains a single "combat hub" :class:`discord.Message` edited in place
  round after round (modern discord.py 2.7 pattern — no channel spam).
- On PC turns, pings the player, posts the ``CombatActionView``, and arms
  a 5-minute watcher. On real servers, expiry posts ONE gentle reminder
  and then waits: the game never acts in the player's place (design
  decision 2026-07-19) — a turn may stay open for hours until a human
  acts. Under TEST_MODE only, the historical auto-DEFEND is kept so test
  harnesses drive a combat that advances on its own.
- On NPC turns, dispatches the right brain by tier (minion → scripted,
  elite → behavior profile, boss → LLM tactician with scripted fallback),
  executes the plan, posts a dice embed + compact summary, and advances
  the turn.
- On combat end, delegates to :func:`bot.combat_end.finalize_combat` for
  XP, loot, and condition cleanup, edits the hub to a terminal state, and
  clears ``session.combat_turn_manager``.

The TurnManager does **not** decide dice or mutate HP itself — every
mechanical change goes through :class:`bot.action_pipeline.ActionPipeline`
or through the scripted NPC executor. That keeps the golden rule honest:
the LLM narrates, the engine arbitrates.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import TYPE_CHECKING, Any, Callable

import discord

from ai.models import InterpretedAction, PublicEffects
from bot.action_pipeline import (
    ActionPipeline,
    ActionPipelineResult,
    AmbiguityResult,
    PipelineOutput,
    UnknownEntityResult,
)
from bot.combat_end import finalize_combat
from bot.persistence import persist_session
from bot.embeds.combat_embed import build_combat_embed
from bot.embeds.combat_end_embed import build_combat_end_embed
from bot.embeds.combat_start_embed import build_combat_start_embed
from bot.embeds.dice_embed import (
    build_attack_roll_embed,
    build_death_save_embed,
    embed_for_dice_entry,
)
from bot.embeds.narrative_embed import build_narrative_embed
from bot.story_bible_logger import record_turn_and_maybe_check
from bot.views.combat_action_view import CombatActionView
from engine.combat import (
    CombatEndReason,
    CombatSide,
    Combatant,
    CombatState,
    PhaseTransitionEvent,
    advance_turn,
    check_combat_end,
    get_current_combatant,
    record_combat_event,
    resolve_npc_attack,
)
from ai.narrator_phase import narrate_phase_transition
from engine.combat_trigger import CombatTrigger
from engine.inventory import ItemType, Weapon
from engine.npc_ai.scripted import (
    NPCActionPlan,
    decide_minion_action,
    execute_action_plan,
)
from engine.npc_stat_block import NPCTier
from engine.validators import ActionType

if TYPE_CHECKING:
    from bot.game_session import GameSession

logger = logging.getLogger(__name__)


# Delay before the watcher fires. On real servers this is NOT an action
# timeout: nothing is ever played in the player's place (design decision
# 2026-07-19) — one reminder is posted and the turn simply stays open.
# Under TEST_MODE the historical auto-DEFEND is kept instead: harnesses
# need a combat that advances on its own, without stalling or waiting.
_REMINDER_SECONDS = 300


def _test_mode_active() -> bool:
    """Mirror of ``bot.py``'s TEST_MODE gate (the one loading TestBridge)."""
    return os.environ.get("TEST_MODE", "").lower() == "true"

# Action types that never consume the actor's combat turn. QUESTION and
# LOOK are the informational actions the validator deliberately allows
# off-turn (engine/validators.py — _EXPLORATION_ALLOWED_IN_COMBAT); they
# must not advance the rotation even when the current combatant uses them.
_NON_CONSUMING_ACTION_TYPES: frozenset[ActionType] = frozenset({
    ActionType.QUESTION,
    ActionType.LOOK,
})

# Internal '[Tag] …' diagnostic segments occasionally leaked into NPC
# summaries by executors (audit H14). Matches the bracket tag and the rest
# of its ';'-separated segment so the whole internal message disappears.
_INTERNAL_TAG_RE = re.compile(r"\s*\[[^\]]*\][^;]*(?:;\s*|$)")


def _strip_internal_tags(summary: str) -> str:
    """Remove engine-internal '[Tag] …' segments from a player-visible summary.

    Defense in depth for the NPC turn recap: executors must not emit such
    tags anymore, but a leaked diagnostic must never reach the Discord
    channel either way. Leftover separators and double spaces are tidied.
    """
    cleaned = _INTERNAL_TAG_RE.sub(" ", summary)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" ;:")


# Labels for the hub-freeze message after combat ends. Displayed on the
# edited hub above the final CombatState embed.
_END_LABELS: dict[CombatEndReason, str] = {
    CombatEndReason.VICTORY: "🏆 Victoire",
    CombatEndReason.DEFEAT: "💀 Défaite",
    CombatEndReason.FLED: "🏃 Échappés",
    CombatEndReason.TRUCE: "🕊️ Trêve",
}


class TurnManager:
    """Own a combat encounter's Discord lifecycle end to end.

    One instance per active combat. Created by ``CombatCog.build_turn_manager``
    and stored on ``session.combat_turn_manager`` by the ActionHandlerCog
    right after the pipeline bootstraps a fresh ``CombatState``.
    """

    def __init__(
        self,
        *,
        channel: discord.abc.Messageable,
        session: "GameSession",
        pipeline_factory: Callable[..., ActionPipeline],
        db_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.channel = channel
        self.session = session
        self.pipeline_factory = pipeline_factory
        # Needed for post-turn auto-checkpoint so NPC turns and the
        # post-``advance_turn`` state make it to disk. Without this, a
        # player disconnecting mid-combat would reload on a stale snapshot
        # that doesn't include the latest NPC action or turn rotation.
        # ``None`` disables persistence (tests / dev flows).
        self.db_factory = db_factory
        self.hub_message: discord.Message | None = None
        self.pending_timeout: asyncio.Task[None] | None = None
        self.current_view: CombatActionView | None = None
        self._finalized = False
        self.checkpoint_dirty = False
        """True while the latest auto-checkpoint failed (audit M5). The
        next successful checkpoint clears it — ``persist_session`` always
        writes the full session snapshot, so the retry is implicit."""
        self._checkpoint_warned = False
        # Consecutive non-consuming actions (QUESTION / LOOK / free actions)
        # from the same combatant. After two in a row the turn is forced to
        # advance so a single player cannot soft-lock the combat by spamming
        # non-turn-ending actions.
        self._non_consuming_streak: int = 0
        self._non_consuming_actor: str | None = None

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------

    async def start(self, trigger: CombatTrigger) -> None:
        """Post the combat-start banner. Called once after bootstrap."""
        if self.session.combat_state is None:
            logger.warning("TurnManager.start with no combat_state — ignoring")
            return
        banner = build_combat_start_embed(self.session.combat_state, trigger)
        try:
            await self.channel.send(embed=banner)
        except discord.HTTPException as exc:
            logger.warning("TurnManager start banner failed: %s", exc)

    async def on_action_resolved(
        self,
        result: PipelineOutput | None = None,
    ) -> None:
        """Called after any pipeline.process() finishes while combat is live.

        Free-text actions come in via :class:`bot.cogs.action_handler.ActionHandlerCog`,
        which already posted the narrative embed; button clicks come in via
        :meth:`dispatch_action`, which posted the narrative embed itself.

        The turn only advances when ``result`` shows the CURRENT combatant
        actually consumed their action. Refused actions
        (:class:`UnknownEntityResult`), unresolved ambiguities, off-turn-legal
        QUESTION/LOOK, free actions, and outputs authored by another player
        leave the rotation untouched — they re-arm the reminder watcher
        instead. ``result=None`` is the trusted internal form (NPC turns,
        surprise skip) whose action economy the engine already enforced:
        it always advances.

        Holds ``session.action_lock`` for the entire turn-advance sequence
        so two concurrent callers (e.g. a button click and a free-text
        action that finished within ms of each other) cannot both run
        ``advance_turn`` and corrupt ``current_turn_index``. The lock is
        non-reentrant, so callers MUST have released it before calling —
        :meth:`dispatch_action` and ``ActionHandlerCog._run_pipeline`` both
        release it after the pipeline runs and before handing off here.
        """
        async with self.session.action_lock:
            state = self.session.combat_state
            if state is None or not state.is_active:
                await self._finalize()
                return

            consumed = self._turn_was_consumed(result, state)
            if consumed:
                self._reset_non_consuming_streak()
            else:
                actor = get_current_combatant(state).name
                if self._non_consuming_streak_reached(actor):
                    # Two non-consuming actions in a row from the same actor —
                    # force turn advancement so the combat cannot soft-lock.
                    consumed = True
                else:
                    self.rearm_timeout()
                    return

            self._cancel_timeout()
            advance_turn(state)
            await self._flush_pending_cues(state)

            if check_combat_end(state) is not None or not state.is_active:
                await self._finalize()
                return

            # Persist post-advance_turn state so a disconnect between turns
            # doesn't lose the rotation / condition ticks / phase transitions
            # that ``advance_turn`` just applied.
            await self._persist_state()

            current = get_current_combatant(state)

        # Release the lock before prompting the next turn — the prompt may
        # await on Discord I/O for seconds and must not block another action
        # pipeline from grabbing the lock.
        await self._prompt_turn(current)

    def _turn_was_consumed(
        self,
        result: PipelineOutput | None,
        state: CombatState,
    ) -> bool:
        """Whether ``result`` represents the current combatant spending their action.

        ``None`` means a trusted internal caller (NPC executor, surprise
        skip) already enforced the action economy — treated as consumed.
        Everything else must be an :class:`ActionPipelineResult` authored
        by the current combatant for a turn-consuming action type.
        """
        if result is None:
            return True
        if not isinstance(result, ActionPipelineResult):
            # Refused (UnknownEntityResult) or unresolved (AmbiguityResult):
            # no mechanics were applied, the action slot is intact.
            return False
        action = result.interpreted_action
        if get_current_combatant(state).name != action.actor_name:
            return False
        if result.is_question or result.is_free_action:
            return False
        return action.action_type not in _NON_CONSUMING_ACTION_TYPES

    async def dispatch_action(self, action: InterpretedAction) -> None:
        """Run one interpreted action through the pipeline and advance the turn.

        Used by the :class:`CombatActionView` button callbacks. Free-text
        actions come in through
        :class:`ActionHandlerCog` and bypass this method — the cog handles
        them directly and then calls :meth:`on_action_resolved`.

        The turn can advance between this coroutine being scheduled and it
        acquiring ``action_lock``: a button click can outlive its turn
        when the old hub's delete failed. The guard below re-checks, under
        the lock, that combat is still live and that the action's actor is
        still the current combatant — and drops the action WITHOUT
        advancing the turn otherwise. ``_cancel_timeout`` deliberately runs
        after the guard: a stale dispatch must not disarm the watcher
        protecting the new current turn.
        """
        if self.session.combat_state is None:
            return

        async with self.session.action_lock:
            state = self.session.combat_state
            if (
                state is None
                or not state.is_active
                or get_current_combatant(state).name != action.actor_name
            ):
                logger.info(
                    "dispatch_action: dropping stale %s for %s — turn "
                    "advanced or combat ended before the lock was acquired",
                    action.action_type.value,
                    action.actor_name,
                )
                return

            self._cancel_timeout()

            pipeline = self._build_pipeline()
            try:
                result = await pipeline.process_interpreted_action(action)
            except Exception as exc:
                logger.exception(
                    "TurnManager dispatch_action failed: %s", exc,
                )
                await self._safe_send("❌ L'action n'a pas pu être résolue.")
                return

            await self._render_pipeline_result(pipeline, result, action)

        # Outcomes that did not consume the turn — free action (EQUIP),
        # refused action, unresolved ambiguity — re-prompt the same
        # combatant instead of advancing: the clicked view disabled
        # itself, so without a fresh hub the player would be stuck until
        # the reminder watcher fired.
        state = self.session.combat_state
        if (
            state is not None
            and state.is_active
            and not self._turn_was_consumed(result, state)
        ):
            actor = get_current_combatant(state).name
            if self._non_consuming_streak_reached(actor):
                # Two non-consuming actions in a row from the same actor —
                # force turn advancement so the combat cannot soft-lock.
                self._cancel_timeout()
                advance_turn(state)
                await self._flush_pending_cues(state)
                if check_combat_end(state) is not None or not state.is_active:
                    await self._finalize()
                    return
                await self._persist_state()
                current = get_current_combatant(state)
                await self._prompt_turn(current)
                return
            await self._prompt_turn(get_current_combatant(state))
            return

        self._reset_non_consuming_streak()
        await self.on_action_resolved(result)

    # ------------------------------------------------------------------
    # Turn prompting
    # ------------------------------------------------------------------

    async def _prompt_turn(self, combatant: Combatant) -> None:
        """Post or edit the hub for ``combatant``'s turn."""
        state = self.session.combat_state
        if state is None:
            return

        if combatant.side == CombatSide.PLAYER:
            await self._prompt_pc_turn(combatant, state)
            return

        await self._prompt_npc_turn(combatant, state)

    async def _prompt_pc_turn(
        self, combatant: Combatant, state: CombatState,
    ) -> None:
        user_id = self._find_user_id(combatant.name)
        if user_id is None:
            logger.warning(
                "TurnManager: no user_id for PC combatant %s — skipping",
                combatant.name,
            )
            advance_turn(state)
            if check_combat_end(state) is not None:
                await self._finalize()
                return
            next_combatant = get_current_combatant(state)
            await self._prompt_turn(next_combatant)
            return

        target_names = [
            c.name
            for c in state.combatants
            if c.is_alive and not c.fled and c.side == CombatSide.ENEMY
        ]
        spell_names = self._get_castable_spell_names(user_id)
        adjacent_zones = self._get_adjacent_zones(combatant)
        potion_names = [
            i.name for i in combatant.inventory.items
            if i.item_type == ItemType.POTION
        ]
        equippable_names = [
            i.name for i in combatant.inventory.items
            if isinstance(i, Weapon)
        ]

        view = CombatActionView(
            user_id=user_id,
            actor_name=combatant.name,
            target_names=target_names,
            spell_names=spell_names,
            adjacent_zone_names=adjacent_zones,
            dispatch_callback=self.dispatch_action,
            potion_names=potion_names,
            equippable_names=equippable_names,
        )
        self.current_view = view

        embed = build_combat_embed(state, location=self.session.current_location)
        content = f"<@{user_id}> — c'est ton tour."
        await self._upsert_hub(content=content, embed=embed, view=view)

        self.pending_timeout = asyncio.create_task(
            self._timeout_watcher(combatant.name),
        )

    async def _prompt_npc_turn(
        self, combatant: Combatant, state: CombatState,
    ) -> None:
        embed = build_combat_embed(state, location=self.session.current_location)
        content = f"👹 Tour de **{combatant.name}**"
        await self._upsert_hub(content=content, embed=embed, view=None)
        # Small pause so players can read the hub before the NPC acts.
        await asyncio.sleep(0.8)
        await self._resolve_npc_turn(combatant)

    # ------------------------------------------------------------------
    # NPC resolution
    # ------------------------------------------------------------------

    async def _resolve_npc_turn(self, combatant: Combatant) -> None:
        """Dispatch brain, execute plan, post dice embed + mechanics summary."""
        from engine.conditions import is_surprised

        state = self.session.combat_state
        if state is None:
            return

        # A surprised combatant (5e surprise round) gets a no-op turn. The
        # validator already rejects their actions as a safety net; we skip
        # here so the UI never shows a "phantom" NPC action.
        if is_surprised(combatant.conditions):
            summary = f"{combatant.name} est surpris et ne peut pas agir ce tour."
            await self._safe_send(content=f"📜 {summary}")
            record_combat_event(state, summary)
            await record_turn_and_maybe_check(
                self.session,
                user_name=combatant.name,
                command="combat:npc:surprised",
                args="",
                mechanics=summary,
                narrative=summary,
            )
            await self.on_action_resolved()
            return

        # Off-loop: the boss tier goes through a synchronous httpx LLM
        # call — run in-loop it would freeze the whole bot (gateway
        # heartbeat included) for the entire generation. Players can only
        # interleave non-mutating QUESTION/LOOK during an NPC turn (the
        # validator refuses off-turn combat actions), so the thread never
        # races a state mutation.
        plan = await asyncio.to_thread(self._dispatch_npc_brain, combatant, state)

        dice_embed: discord.Embed | None = None
        if plan.action_type == ActionType.ATTACK and plan.signature_name is None:
            dice_embed = self._resolve_npc_attack_with_embed(combatant, plan)

        if dice_embed is None:
            summary = execute_action_plan(
                combatant, plan, state, self.session.current_location,
            )
        else:
            # _resolve_npc_attack_with_embed already consumed the action and
            # produced a summary; reuse it below.
            summary = getattr(self, "_last_npc_summary", "") or (
                f"{combatant.name} → {plan.target_name or '?'}"
            )

        # The summary is posted verbatim and recorded for the narrator —
        # scrub any internal '[Tag] …' diagnostic before it leaves (H14).
        summary = _strip_internal_tags(summary)

        await self._safe_send(content=f"📜 {summary}")
        if dice_embed is not None:
            await self._safe_send(embed=dice_embed)

        # Expose the NPC's action to the narrator via recent_events.
        if summary:
            record_combat_event(state, summary)

        await record_turn_and_maybe_check(
            self.session,
            user_name=combatant.name,
            command=f"combat:npc:{plan.action_type.value.lower()}",
            args=plan.rationale,
            mechanics=summary,
            narrative=summary,
        )

        await self.on_action_resolved()

    def _resolve_npc_attack_with_embed(
        self,
        combatant: Combatant,
        plan: NPCActionPlan,
    ) -> discord.Embed | None:
        """Roll the NPC attack manually so we can surface the dice embed.

        Mirrors :func:`engine.npc_ai.scripted._execute_attack` step by step,
        but captures the :class:`~engine.combat.AttackResult` to build a
        :func:`build_attack_roll_embed`. Returns ``None`` when the plan is
        malformed — the caller falls back on ``execute_action_plan`` which
        produces a descriptive text summary without mutating state.
        """
        state = self.session.combat_state
        if state is None or combatant.stat_block is None:
            return None

        target = next(
            (c for c in state.combatants if c.name == plan.target_name and c.is_alive),
            None,
        )
        if target is None:
            return None

        npc_attack = next(
            (a for a in combatant.stat_block.attacks if a.name == plan.weapon_name),
            None,
        )
        if npc_attack is None:
            return None

        from engine.combat import consume_action

        consume_action(combatant)
        result = resolve_npc_attack(combatant, target, npc_attack, state=state)

        if result.hit:
            summary = (
                f"{combatant.name} touche {target.name} avec {npc_attack.name} "
                f"— {result.damage} dégâts"
            )
        else:
            summary = (
                f"{combatant.name} rate {target.name} avec {npc_attack.name}"
            )
        self._last_npc_summary = summary

        return build_attack_roll_embed(result, combatant.name)

    def _dispatch_npc_brain(
        self, combatant: Combatant, state: CombatState,
    ) -> NPCActionPlan:
        """Pick the right brain for the combatant's tier.

        Minions use the scripted heuristic, elites use the behavior-profile
        brain, and bosses use the LLM tactician with a scripted fallback
        (requires an Ollama client on the session). NPCs without a stat
        block fall back on minion logic for legacy safety.
        """
        location = self.session.current_location
        if combatant.stat_block is None:
            return decide_minion_action(combatant, state, location)

        tier = combatant.stat_block.tier
        if tier == NPCTier.MINION:
            return decide_minion_action(combatant, state, location)

        if tier == NPCTier.ELITE:
            from engine.npc_ai.elite import decide_elite_action

            return decide_elite_action(combatant, state, location)

        # Boss tier — LLM tactician when available, scripted fallback
        # otherwise. The boss_brain module handles retries internally.
        return self._decide_boss_action(combatant, state)

    def _decide_boss_action(
        self, combatant: Combatant, state: CombatState,
    ) -> NPCActionPlan:
        from engine.npc_ai.boss_brain import decide_boss_action
        from engine.npc_ai.elite import decide_elite_action

        client = getattr(self.session, "ollama_client", None)
        if client is None:
            return decide_elite_action(combatant, state, self.session.current_location)

        try:
            from ai.npc_tactician import NPCTactician

            tactician = NPCTactician(client)
            party_context = (
                self.session.current_location.name
                if self.session.current_location is not None
                else ""
            )
            return decide_boss_action(
                combatant=combatant,
                state=state,
                location=self.session.current_location,
                tactician=tactician,
                party_context=party_context,
                recent_events=[],
                language=self.session.language,
            )
        except Exception as exc:
            logger.warning(
                "Boss tactician failed (%s) — falling back on elite", exc,
            )
            return decide_elite_action(combatant, state, self.session.current_location)

    # ------------------------------------------------------------------
    # Pipeline result rendering
    # ------------------------------------------------------------------

    async def _render_pipeline_result(
        self,
        pipeline: ActionPipeline,
        result: Any,
        action: InterpretedAction,
    ) -> None:
        """Post the right embed for a ``pipeline.process_interpreted_action`` output."""
        if isinstance(result, ActionPipelineResult):
            embed = build_narrative_embed(
                narrative=result.narrative,
                public_effects=result.public_effects,
                tone=result.tone,
                npc_name=result.npc_name,
                npc_dialogue=result.npc_dialogue,
            )
            await self._safe_send(embed=embed)
            await self._flush_dice_embeds(pipeline, action.actor_name)

            await record_turn_and_maybe_check(
                self.session,
                user_name=action.actor_name,
                command=f"combat:{action.action_type.value.lower()}",
                args=action.raw_input[:120],
                mechanics=result.mechanics_text,
                narrative=result.narrative,
            )
        elif isinstance(result, UnknownEntityResult):
            embed = build_narrative_embed(
                narrative=result.refusal_narrative,
                tone=result.tone,
                footer_override=(
                    f"⚠️ {result.field_name}: "
                    f"'{result.raw_value}' introuvable."
                ),
            )
            await self._safe_send(embed=embed)
        elif isinstance(result, AmbiguityResult):
            # Buttons pre-resolve targets, so ambiguity should be very rare.
            await self._safe_send(
                "⚠️ L'action est ambiguë — réessaie via une commande texte.",
            )

    async def _flush_dice_embeds(
        self, pipeline: ActionPipeline, actor_name: str,
    ) -> None:
        """Surface dice results stashed on the pipeline as Discord embeds."""
        dice_embeds = getattr(pipeline, "_pending_dice_embeds", None) or []
        for entry in dice_embeds:
            embed = embed_for_dice_entry(entry, fallback_actor=actor_name)
            if embed is None:
                continue
            await self._safe_send(embed=embed)
        pipeline._pending_dice_embeds.clear()

    # ------------------------------------------------------------------
    # Hub management
    # ------------------------------------------------------------------

    async def _upsert_hub(
        self,
        *,
        content: str,
        embed: discord.Embed,
        view: discord.ui.View | None,
    ) -> None:
        send_view: Any = view if view is not None else discord.utils.MISSING

        # Delete old hub so the new one appears at the channel bottom.
        old = self.hub_message
        self.hub_message = None
        if old is not None:
            try:
                await old.delete()
            except discord.HTTPException:
                pass  # Already gone — ignore

        try:
            self.hub_message = await self.channel.send(
                content=content, embed=embed, view=send_view,
            )
        except discord.HTTPException as exc:
            logger.warning("TurnManager hub send failed: %s", exc)

    async def _flush_pending_cues(self, state: CombatState) -> None:
        """Post compact messages for legendary + phase cues queued on state.

        Legendary summaries stay as plain text (they are short recaps of
        off-turn actions). Phase transitions now go through the dedicated
        narrator path (task 71) and are posted as gold embeds. If the
        narrator call fails we fall back to the raw ``narrative_cue`` so
        the moment still shows up in chat, and we always mark the event
        ``consumed=True`` — even on failure — to avoid infinite retries on
        subsequent flushes.
        """
        for cue in state.pending_legendary_summaries:
            await self._safe_send(f"⚡ {cue}")
        state.pending_legendary_summaries.clear()

        # Death saves are rolled by the engine at the start of a turn the
        # downed character never gets to play, so this flush is the only
        # place the player ever learns about them.
        for save in state.pending_death_saves:
            await self._safe_send(embed=build_death_save_embed(save))
        state.pending_death_saves.clear()

        for event in state.pending_phase_narrations:
            if event.consumed:
                continue
            event.consumed = True  # mark BEFORE the LLM call — no retries
            boss = next(
                (
                    c for c in state.combatants
                    if c.name == event.combatant_name
                ),
                None,
            )
            if boss is None:
                continue
            await self._post_phase_transition_embed(event, boss, state)

        # Events are kept on ``pending_phase_narrations`` (flagged consumed)
        # so a serialized state round-trip after a mid-flush crash does not
        # re-narrate them. Clearing here would defeat that safety; the list
        # is small (one or two entries per round at most) and naturally dies
        # with the combat state.

    async def _post_phase_transition_embed(
        self,
        event: PhaseTransitionEvent,
        boss: Combatant,
        state: CombatState,
    ) -> None:
        """Narrate one phase-transition event and post it as a gold embed."""
        client = getattr(self.session, "ollama_client", None)
        narration = ""
        if client is not None:
            try:
                narration = await asyncio.to_thread(
                    narrate_phase_transition,
                    client=client,
                    event=event,
                    boss=boss,
                    state=state,
                    language=self.session.language,
                )
            except Exception as exc:  # noqa: BLE001 — fallback on any LLM error
                logger.warning(
                    "Phase narration failed for %s phase %d: %s",
                    event.combatant_name, event.phase_index, exc,
                )
        if not narration:
            narration = event.narrative_cue or (
                f"{event.combatant_name} entre dans une nouvelle phase."
            )
        embed = discord.Embed(
            title=f"✨ Phase transition — {boss.name}",
            description=narration,
            color=0xF1C40F,  # gold
        )
        await self._safe_send(embed=embed)

    # ------------------------------------------------------------------
    # Timeout watcher
    # ------------------------------------------------------------------

    async def _timeout_watcher(self, actor_name: str) -> None:
        """Fire once after ``_REMINDER_SECONDS`` — reminder or test auto-play.

        Real servers: the game NEVER acts in the player's place (design
        decision 2026-07-19) — post one gentle reminder, then wait for as
        long as it takes (5 minutes or 8 hours); any human action resumes
        the normal flow through the usual entry points.

        TEST_MODE: harnesses need a combat that keeps advancing on its
        own — neither stalls nor infinite waits — so the historical
        auto-DEFEND dispatch is kept on this path only.
        """
        try:
            await asyncio.sleep(_REMINDER_SECONDS)
        except asyncio.CancelledError:
            return

        # This task IS pending_timeout — detach it BEFORE any dispatch:
        # dispatch_action's _cancel_timeout would cancel the running
        # watcher itself and the CancelledError would kill the auto-play
        # at the next suspension point inside the pipeline (June lesson).
        if self.pending_timeout is asyncio.current_task():
            self.pending_timeout = None

        if _test_mode_active():
            await self._safe_send(
                f"⏱️ **{actor_name}** n'a pas agi à temps — Défense "
                "automatique.",
            )
            auto_action = InterpretedAction(
                action_type=ActionType.DEFEND,
                actor_name=actor_name,
                raw_input="(auto-dodge sur timeout — TEST_MODE)",
            )
            try:
                await self.dispatch_action(auto_action)
            except Exception as exc:
                logger.exception("Auto-dodge dispatch failed: %s", exc)
            return

        logger.info(
            "TURN reminder posted for %s campaign=%s — waiting for a "
            "human action, no auto-play",
            actor_name,
            getattr(self.session.campaign, "id", "?"),
        )
        await self._safe_send(
            f"⏱️ **{actor_name}** — c'est toujours ton tour, prends ton "
            "temps. Le combat attend ta prochaine action.",
        )

    def _cancel_timeout(self) -> None:
        if self.pending_timeout is not None and not self.pending_timeout.done():
            self.pending_timeout.cancel()
        self.pending_timeout = None

    def pause_timeout_for(self, actor_name: str) -> bool:
        """Pause the reminder watcher while ``actor_name`` acts via free text.

        Called by ``ActionHandlerCog._run_pipeline`` before it enters the
        LLM pipeline: a run slower than ``_REMINDER_SECONDS`` must not let
        the watcher nag a player who is in fact acting. Only pauses when
        ``actor_name`` IS the current combatant and a live watcher exists —
        an off-turn player's message must not disarm the current player's
        reminder.

        Returns ``True`` when a watcher was cancelled. The caller then owns
        the net: it MUST call :meth:`rearm_timeout` on every path where the
        action does not resolve the turn, otherwise a genuinely idle turn
        never gets its reminder.
        """
        state = self.session.combat_state
        if state is None or not state.is_active:
            return False
        if get_current_combatant(state).name != actor_name:
            return False
        if self.pending_timeout is None or self.pending_timeout.done():
            return False
        self._cancel_timeout()
        return True

    def rearm_timeout(self) -> None:
        """Re-arm the reminder watcher after a paused action failed to resolve.

        Counterpart of :meth:`pause_timeout_for`. The turn did not advance,
        so the current combatant is still the player whose watcher was
        paused — they get a fresh full ``_REMINDER_SECONDS`` window. No-ops
        when combat is over, when a watcher is already armed (e.g. the turn
        DID advance and ``_prompt_pc_turn`` armed the next one), or on NPC
        turns (which never have a watcher).
        """
        if self._finalized:
            return
        state = self.session.combat_state
        if state is None or not state.is_active:
            return
        if self.pending_timeout is not None and not self.pending_timeout.done():
            return
        current = get_current_combatant(state)
        if current.side != CombatSide.PLAYER:
            return
        self.pending_timeout = asyncio.create_task(
            self._timeout_watcher(current.name),
        )

    def _non_consuming_streak_reached(self, actor_name: str) -> bool:
        """Track consecutive non-consuming actions by the same combatant.

        Returns ``True`` when the same actor has produced two non-consuming
        actions in a row; in that case the streak is reset and the caller
        should force ``advance_turn``. Returns ``False`` otherwise and
        increments the streak.
        """
        if self._non_consuming_actor != actor_name:
            self._non_consuming_actor = actor_name
            self._non_consuming_streak = 1
            return False
        self._non_consuming_streak += 1
        if self._non_consuming_streak >= 2:
            self._non_consuming_streak = 0
            self._non_consuming_actor = None
            return True
        return False

    def _reset_non_consuming_streak(self) -> None:
        self._non_consuming_streak = 0
        self._non_consuming_actor = None

    # ------------------------------------------------------------------
    # Finalize
    # ------------------------------------------------------------------

    async def _finalize(self) -> None:
        """Close the encounter: delegate to :func:`bot.combat_end.finalize_combat`,
        post the recap embed, freeze the hub, and clear ``combat_turn_manager``.

        :func:`finalize_combat` is idempotent — if the pipeline already called
        it (flee or truce paths) the second call just reconstructs the summary
        from the frozen state without re-applying XP or cleanup.

        Note: ``session.combat_state`` is intentionally **not** reset to
        ``None``. It stays as a snapshot for history / post-combat inspection
        and is replaced on the next combat entry by :mod:`bot.combat_entry`.
        """
        if self._finalized:
            return
        self._finalized = True
        self._cancel_timeout()

        state = self.session.combat_state
        if state is None:
            self.session.combat_turn_manager = None
            return

        end_reason = state.end_reason
        if end_reason is None:
            logger.warning(
                "TurnManager._finalize called with no end_reason "
                "(combat_id=%s) — skipping summary",
                state.combat_id,
            )
            self.session.combat_turn_manager = None
            return

        summary = finalize_combat(self.session, end_reason)
        reason_label = _END_LABELS.get(end_reason, "Combat terminé")

        try:
            await self._safe_send(embed=build_combat_end_embed(summary))
        except discord.HTTPException as exc:
            logger.debug("TurnManager end embed send failed: %s", exc)

        if self.hub_message is not None:
            try:
                frozen = build_combat_embed(
                    state, location=self.session.current_location,
                )
                await self.hub_message.edit(
                    content=f"{reason_label} — combat terminé.",
                    embed=frozen,
                    view=None,
                )
            except discord.HTTPException as exc:
                logger.debug("TurnManager hub freeze failed: %s", exc)

        self.session.combat_turn_manager = None
        # Persist the finalised combat state so reload after combat ends
        # doesn't resurrect the encounter with stale ``is_active=True``.
        await self._persist_state()

    async def _persist_state(self) -> None:
        """Post-turn auto-checkpoint for the combat lifecycle.

        Off-loaded to a thread because :func:`bot.persistence.persist_session`
        is synchronous SQLAlchemy. ``db_factory=None`` (tests / dev) makes
        this a no-op. A failed checkpoint must not brick the turn flow,
        but it is not silent either (audit M5): the channel gets ONE
        warning per failure streak, ``checkpoint_dirty`` flags the
        unsaved progress, and the next checkpoint retries naturally
        (``persist_session`` always writes the full session snapshot).
        """
        if self.db_factory is None:
            return
        try:
            await asyncio.to_thread(
                persist_session, self.db_factory, self.session,
            )
        except Exception as exc:
            logger.exception(
                "TurnManager auto-checkpoint failed: %s", exc,
            )
            self.checkpoint_dirty = True
            if not self._checkpoint_warned:
                self._checkpoint_warned = True
                await self._safe_send(
                    "⚠️ La sauvegarde automatique du combat a échoué — "
                    "nouvelle tentative au prochain tour.",
                )
            return

        if self.checkpoint_dirty:
            logger.info(
                "TurnManager auto-checkpoint recovered after earlier failure.",
            )
        self.checkpoint_dirty = False
        self._checkpoint_warned = False

    # ------------------------------------------------------------------
    # Session helpers
    # ------------------------------------------------------------------

    def _find_user_id(self, character_name: str) -> int | None:
        for uid, char in self.session.characters.items():
            if char.name == character_name:
                return uid
        return None

    def _get_castable_spell_names(self, user_id: int) -> list[str]:
        state = self.session.combat_state
        if state is None:
            return []
        spellcaster = self.session.spellcasters.get(user_id)
        if spellcaster is None:
            return []
        from engine.spells import SPELL_CATALOG, can_cast_spell

        castable: list[str] = []
        for spell_name in spellcaster.spells_known:
            spell = SPELL_CATALOG.get(spell_name)
            if spell is not None and can_cast_spell(spellcaster, spell):
                castable.append(spell_name)
        return castable

    def _get_adjacent_zones(self, combatant: Combatant) -> list[str]:
        location = self.session.current_location
        if location is None or not location.has_combat_zones():
            return []
        if combatant.current_zone is None:
            return []
        current = location.get_zone(combatant.current_zone)
        if current is None:
            return []
        return list(current.adjacent_zone_names)

    def _build_pipeline(self) -> ActionPipeline:
        user_id = self._find_user_id(
            get_current_combatant(self.session.combat_state).name,
        ) if self.session.combat_state is not None else None

        inventory = (
            self.session.inventories.get(user_id) if user_id is not None else None
        )
        force_director = self.session.force_next_director_run
        self.session.force_next_director_run = False  # consumed
        return self.pipeline_factory(
            interpreter=self.session.interpreter,
            narrator=self.session.narrator,
            location=self.session.current_location,
            npcs=self.session.npcs,
            actor_name=(
                get_current_combatant(self.session.combat_state).name
                if self.session.combat_state is not None
                else ""
            ),
            language=self.session.language,
            campaign_id=self.session.campaign.id,
            combat_state=self.session.combat_state,
            inventory=inventory,
            session=self.session,
            # Pipeline-level auto-checkpoint after every button action.
            # The TurnManager also calls ``_persist_state`` at the end of
            # ``on_action_resolved`` for the post-advance snapshot, so
            # combat survives disconnects cleanly.
            db_factory=self.db_factory,
            semantic_indexer=self.session.semantic_indexer,
            force_director_run=force_director,
        )

    async def _safe_send(
        self,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
    ) -> None:
        """Send a channel message swallowing HTTP failures."""
        send_content: Any = content if content is not None else discord.utils.MISSING
        send_embed: Any = embed if embed is not None else discord.utils.MISSING
        try:
            await self.channel.send(content=send_content, embed=send_embed)
        except discord.HTTPException as exc:
            logger.warning("TurnManager channel send failed: %s", exc)


# Exported so ``bot.cogs.combat`` can depend on the class without a
# circular path via ``bot.views``.
__all__ = ["TurnManager"]

# Silence the unused-import warning on PublicEffects — the import is
# kept because downstream type-checkers appreciate the explicit symbol.
_PE = PublicEffects
