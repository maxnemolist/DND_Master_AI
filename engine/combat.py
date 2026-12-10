"""Combat system — initiative, attacks, damage, death saves, turns.

Pure deterministic Python (no LLM).
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, PrivateAttr

from engine.character import Ability, Character, compute_modifier
from engine.character.features import get_damage_defense, get_feature_effects, has_feature
from engine.combat_trigger import CombatTrigger, InitiativeSide
from engine.conditions import (
    CONDITIONS_GRANTING_ADVANTAGE_AGAINST,
    ActiveCondition,
    ConditionType,
    DurationTickTiming,
    apply_condition,
    auto_fails_str_dex_saves,
    bardic_inspiration_die_expr,
    consume_bardic_inspiration,
    consume_cutting_words,
    cutting_words_die_expr,
    is_enfeebled,
    sacred_weapon_bonus,
    check_concentration_save,
    consume_surprise_if_present,
    exhaustion_level,
    exhaustion_speed_multiplier,
    drop_concentration,
    grants_advantage_to_attackers,
    has_condition,
    is_incapacitated,
    has_disadvantage_on_attacks,
    imposes_disadvantage_on_attackers,
    is_concentrating,
    remove_condition,
    speed_adjustment,
    tick_durations,
)
from engine.dice import RollOutcome, parse_dice, roll, roll_check
from engine.inventory import (
    DamageType,
    EquipmentSlot,
    Inventory,
    Weapon,
    WeaponCategory,
    WeaponProperty,
    remove_item,
)
from engine.npc_stat_block import NPCAttack, NPCStatBlock, NPCTier
from world.combat_zone import ZoneTag
from world.npc import NPC
from engine.spells import (
    Spell,
    SpellSchool,
    SpellcasterState,
    cast_spell,
    compute_spell_dc,
    get_cantrip_damage_dice,
)

if TYPE_CHECKING:
    from world.location import Location


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class CombatSide(StrEnum):
    """Which side of the encounter a combatant is on."""

    PLAYER = "Player"
    ENEMY = "Enemy"


class CombatEndReason(StrEnum):
    """Why a combat encounter ended.

    The reason is set on ``CombatState.end_reason`` when :func:`check_combat_end`
    detects a terminal condition. ``FLED`` is populated by the flee resolver in
    :mod:`bot.action_pipeline`; ``TRUCE`` is populated by
    :mod:`bot.combat_truce` on social de-escalation success.
    """

    VICTORY = "victory"
    DEFEAT = "defeat"
    FLED = "fled"
    TRUCE = "truce"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class DeathSaves(BaseModel):
    """Tracks death saving throw successes and failures."""

    successes: int = Field(default=0, ge=0, le=3)
    failures: int = Field(default=0, ge=0, le=3)


class ActionBudget(BaseModel):
    """Per-turn 5e action economy budget for a combatant.

    Tracks the Move + Action + Bonus Action pools for the active turn and
    whether the Reaction has been used since the combatant's previous turn.
    ``consume_*`` helpers are the canonical way to spend a slot — they raise
    ``ValueError`` if the slot is already used or if movement is insufficient.
    ``reset_for_new_turn`` refills the Move/Action/Bonus pools;
    ``advance_turn`` separately refreshes the Reaction when this combatant's
    next turn begins.
    """

    movement_remaining_feet: int = Field(default=30, ge=0)
    action_used: bool = False
    bonus_action_used: bool = False
    reaction_used_this_round: bool = False
    disengaged_this_turn: bool = False
    """Set by the Disengage action (task 24). Suppresses opportunity attacks
    for the remainder of this turn."""
    weapon_swapped_this_turn: bool = False
    """Set by EQUIP free action (once per turn). Prevents a second swap."""
    sneak_attack_used: bool = False
    """Sneak Attack is once per turn; reset at the rogue's turn start."""
    colossus_slayer_used: bool = False
    """Colossus Slayer is once per turn; reset at the ranger's turn start."""
    open_hand_technique_used: bool = False
    """Open Hand Technique is once per turn; reset at the monk's turn start."""

    def reset_for_new_turn(self, base_speed_feet: int) -> None:
        """Refill Move/Action/Bonus pools. Reaction persists across turns."""
        self.movement_remaining_feet = base_speed_feet
        self.action_used = False
        self.bonus_action_used = False
        self.disengaged_this_turn = False
        self.weapon_swapped_this_turn = False
        self.sneak_attack_used = False
        self.colossus_slayer_used = False
        self.open_hand_technique_used = False


class PhaseTransitionEvent(BaseModel):
    """Queued narrator cue for a boss-NPC phase transition.

    :func:`engine.combat_phases.check_phase_transition` populates this list
    when an NPC's HP drops past one of its ``PhaseTransition`` thresholds;
    the narrator consumes the list to weave the phase cue into the next
    round's narration.
    """

    combatant_name: str = Field(min_length=1)
    phase_index: int = Field(default=0, ge=0)
    narrative_cue: str = ""
    consumed: bool = False
    """True once the dedicated phase-transition narrator path has produced a
    narration for this event. Orthogonal to the mechanical effect, which is
    applied in :func:`engine.combat_phases.check_phase_transition` as soon as
    the HP threshold is crossed. Setting ``consumed=True`` prevents double
    narration on action retries."""


class Combatant(BaseModel):
    """A participant in combat."""

    name: str = Field(min_length=1)
    side: CombatSide
    character: Character
    inventory: Inventory
    # Stable VK ownership survives persistence and does not depend on display names.
    vk_user_id: int | None = None
    character_id: int | None = None
    spellcaster: SpellcasterState | None = None
    initiative: int = 0
    conditions: list[ActiveCondition] = Field(default_factory=list)
    death_saves: DeathSaves = Field(default_factory=DeathSaves)
    is_alive: bool = True
    stat_block: NPCStatBlock | None = None
    """Set for ENEMY combatants derived from an NPC with a stat block.
    ``None`` for PCs and for legacy NPCs without a stat block (they fall
    back on ``character`` + ``inventory`` for attack resolution)."""
    fled: bool = False
    """Set by task 32 flee resolution. Treated as non-alive by
    :func:`check_combat_end`."""
    current_zone: str | None = None
    """Name of the zone the combatant currently occupies. ``None`` for
    zone-less combats (legacy encounters without a spatial layout)."""
    action_budget: ActionBudget = Field(default_factory=ActionBudget)
    legendary_points_remaining: int = Field(default=0, ge=0)
    """Boss-tier legendary action pool. Refilled at the boss's turn start
    by task 53."""
    phase_save_bonus: int = Field(default=0, ge=0)
    """Cumulative saving-throw bonus from phase transitions (task 54)."""
    class_resources_used: dict[str, int] = Field(default_factory=dict)
    """Limited-use class features spent this combat, keyed by feature key
    (``"rage"``, ``"second_wind"``). Limits are proficiency bonus per long
    rest (2024); a new encounter starts fresh, mirroring a rested character."""
    raging: bool = False
    """Barbarian Rage active (bonus damage + physical resistance)."""
    attacks_this_turn: int = 0
    """Weapon attacks already made this turn (Extra Attack accounting)."""
    companion: bool = False
    """True for allied companion/pet combatants acting automatically."""
    flying: bool = False
    """True when the combatant has a flying speed (fairy, aarakocra, ...).
    Flying movers do not trigger opportunity attacks from grounded foes."""
    rage_attacked_this_turn: bool = False
    """Set when a raging combatant lands a weapon attack this turn."""
    rage_damaged_this_turn: bool = False
    """Set when a raging combatant takes damage since their last turn.
    Either flag keeps Rage alive at the end of their next turn."""
    ready_attack_trigger: str | None = None
    """Ready action trigger declared on this combatant's turn:
    ``attack_me`` | ``attack_any`` | ``cast`` | ``enter_zone`` | ``any``.
    The readied attack executes when the trigger fires before the
    combatant's next turn; cleared at their next turn start if unused."""
    ready_action: str = "attack"
    """Kind of readied action (only ``attack`` is supported)."""
    grid_x: int | None = None
    grid_y: int | None = None
    """Optional tactical-grid coordinates (5 ft cells). Zones remain the
    authoritative spatial model; grid coords are an additional layer used
    for distance reporting and grid movement cost."""


class DeathSaveResult(BaseModel):
    """The outcome of a death saving throw.

    Declared above :class:`CombatState` because the latter queues these in
    ``pending_death_saves``.
    """

    character_name: str
    roll: int
    success: bool
    outcome: RollOutcome
    total_successes: int
    total_failures: int
    stabilized: bool
    died: bool
    revived: bool


class ReadyTriggerEvent(BaseModel):
    """A fired Ready trigger awaiting execution by the adapter layer.

    The engine only detects triggers (attacks, casts, zone entries);
    executing the readied attack is the frontend's job (VK drains this
    queue after NPC turns, when physical rolls are no longer pending).
    """

    actor_name: str
    target_name: str
    kind: str  # "attack" | "cast" | "enter_zone"


class CombatState(BaseModel):
    """The full state of an ongoing combat encounter."""

    combat_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    combatants: list[Combatant] = Field(default_factory=list)
    round_number: int = Field(default=1, ge=1)
    current_turn_index: int = Field(default=0, ge=0)
    is_active: bool = True
    end_reason: CombatEndReason | None = None
    pending_phase_narrations: list[PhaseTransitionEvent] = Field(default_factory=list)
    pending_legendary_summaries: list[str] = Field(default_factory=list)
    """Off-turn legendary action summaries accumulated during ``advance_turn``.
    Populated by task 53's ``maybe_spend_legendary_action`` hook and consumed
    by the TurnManager (task 64) so the player sees what the boss did in
    between everyone else's turns."""
    pending_death_saves: list[DeathSaveResult] = Field(default_factory=list)
    """Death saving throws rolled during ``advance_turn``, awaiting display.
    Same contract as ``pending_legendary_summaries``: the engine appends, the
    TurnManager drains and posts them. A downed PC's save happens at the start
    of a turn they never get to play, so without this queue the player would
    never learn they had rolled."""
    recent_events: list[str] = Field(default_factory=list)
    """Short narration hints for the narrator; capped to the most recent events."""
    mechanical_events: list[str] = Field(default_factory=list)
    """Append-only mechanical event journal retained for campaign history."""
    journaled_event_count: int = Field(default=0, ge=0)
    """Number of mechanical events already copied to the durable campaign journal."""
    pending_ready_actions: list[ReadyTriggerEvent] = Field(default_factory=list)
    """Ready triggers that fired and await execution by the frontend."""
    reaction_offer: str | None = None
    """Name of a PLAYER defender who may still react (e.g. Shield) after an
    enemy miss; frontends surface a timed reaction window from this."""

    _innocents_killed: list[str] = PrivateAttr(default_factory=list)
    """Names of ENEMY-side combatants who died but were *peaceful* NPCs
    before the fight (friendly/neutral disposition). Filled by
    :func:`bot.combat_end.finalize_combat` on the first run so the murder
    consequences are applied exactly once. Private (not serialized): after
    a reload the state is already ``is_active=False`` and world
    consequences have already been written to DB."""

    _finalized: bool = PrivateAttr(default=False)
    """Idempotence guard for :func:`bot.combat_end.finalize_combat`. Set to
    ``True`` on first run. Subsequent calls short-circuit and return a summary
    reconstructed from the frozen state without re-applying XP, condition
    cleanup, or other side effects.

    Private attribute (not serialized) because the guard only matters for
    the lifetime of a process — a reloaded ``CombatState`` with
    ``is_active=False`` is definitionally already finalized on disk."""


class AttackResult(BaseModel):
    """The outcome of a weapon attack."""

    attacker: str
    defender: str
    weapon_name: str
    attack_roll: int
    attack_total: int
    ac: int
    hit: bool
    critical: bool
    outcome: RollOutcome
    damage: int
    damage_type: DamageType
    defender_hp_remaining: int
    bardic_die: int = 0
    """Bardic Inspiration die added to this attack roll (0 = not used)."""
    sneak_attack_applied: bool = False
    """True when Sneak Attack extra dice were included in this hit."""
    sneak_attack_damage: int = 0
    """Extra dice contribution in the auto-rolled path (0 in the physical
    path, where weapon and sneak dice arrive as one combined total)."""
    rage_damage: int = 0
    """Flat Rage bonus damage included in this hit (0 when not raging)."""
    colossus_slayer_applied: bool = False
    colossus_damage: int = 0
    """Extra Colossus Slayer damage (auto-rolled path only; 0 in physical)."""
    giant_damage: int = 0
    """Path of the Giant elemental damage added while raging (post-resistance)."""
    giant_damage_type: str | None = None
    cleave_damage: int = 0
    """Elemental Cleaver damage splashed onto a second nearby enemy."""
    cleave_target: str | None = None
    impel_pushed: bool = False
    """Mighty Impel shoved the defender (grid fights only)."""
    cutting_words_die: int = 0
    """Cutting Words die subtracted from this attack roll (0 = not used)."""
    cutting_words_by: str | None = None
    """Name of the bard whose Cutting Words applied, if any."""
    mastery_effect: str | None = None
    """Weapon Mastery property triggered by this attack, if any."""
    bless_die: int = 0
    """Signed Bless/Bane d4 applied to this attack roll (0 = none)."""
    mastery_cleave_damage: int = 0
    """Extra damage from a Cleave mastery follow-up attack."""
    mastery_cleave_target: str | None = None
    mastery_pushed: bool = False
    """Push mastery moved the defender on the grid."""
    reaction_damage: int = 0
    """Damage dealt by the defender's Retaliation reaction, if any."""
    reaction_by: str | None = None


class SpellCastResult(BaseModel):
    """The outcome of casting a spell."""

    caster: str
    spell_name: str
    target: str | None = None
    slot_used: int | None = None
    damage: int = 0
    healing: int = 0
    condition_applied: str | None = None
    target_failed_save: bool = True  # True = spell fully effective; False = target saved
    save_outcome: RollOutcome | None = None
    negated_by_counterspell: bool = False
    """True when an opposing Counterspell reaction cancelled this cast
    (no slot was consumed)."""
    counterspelled_by: str | None = None


# ---------------------------------------------------------------------------
# Narration event log (task 70)
# ---------------------------------------------------------------------------


RECENT_EVENTS_CAP: int = 12
"""Maximum number of narration hints retained on :attr:`CombatState.recent_events`.

The narrator only reads the tail of the list (last 3 entries), so any size
above that is just headroom. The cap keeps ``combat_state_json`` bounded so a
long fight does not grow the persisted blob unboundedly."""


def record_combat_event(state: CombatState, event_text: str) -> None:
    """Append a short narration hint to ``state.recent_events`` with a ring cap.

    Bot layer helper — the engine never calls this itself. The wording is
    the bot's responsibility; the engine only owns the field shape. The
    list is trimmed to the last :data:`RECENT_EVENTS_CAP` entries on every
    append so that ``CombatState`` serialization stays bounded during long
    encounters.
    """
    state.recent_events.append(event_text)
    state.mechanical_events.append(event_text)
    if len(state.recent_events) > RECENT_EVENTS_CAP:
        state.recent_events = state.recent_events[-RECENT_EVENTS_CAP:]


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------


def roll_initiative(combatant: Combatant) -> Combatant:
    """Roll d20 + DEX modifier. Mutates combatant.initiative in place."""
    dex_mod = compute_modifier(combatant.character.ability_scores.get(Ability.DEX))
    initiative_modifier = (
        int(combatant.character.initiative_bonus)
        if combatant.character.initiative_bonus is not None
        else dex_mod
    )
    result = roll("1d20")
    combatant.initiative = result.total + initiative_modifier
    return combatant


def start_combat(
    combatants: list[Combatant],
    trigger: CombatTrigger | None = None,
) -> CombatState:
    """Roll initiative and build a :class:`CombatState`.

    With no ``trigger`` (or ``trigger.surprise_side == BOTH_READY``) this
    rolls ``1d20 + DEX`` for everyone and sorts by initiative — the legacy
    behaviour, preserved for regression tests.

    With a ``PLAYERS``-surprise trigger, the named aggressor acts first
    and every NPC enemy listed on the trigger receives the SURPRISED
    condition (5e case 1). With a ``NPCS``-surprise trigger, the NPC
    ambushers go first and every PC is SURPRISED (case 2). In all cases
    ``Combatant.initiative`` is populated so the turn order can be
    persisted and reconstructed after a restart.
    """
    for c in combatants:
        roll_initiative(c)

    if trigger is None or trigger.surprise_side == InitiativeSide.BOTH_READY:
        ordered = _sort_by_initiative(combatants)
    elif trigger.surprise_side == InitiativeSide.PLAYERS:
        ordered = _sort_by_initiative(combatants)
        _apply_surprise_to_enemies(combatants, trigger)
    elif trigger.surprise_side == InitiativeSide.NPCS:
        ordered = _sort_by_initiative(combatants)
        _apply_surprise_to_players(combatants)
    else:  # pragma: no cover — StrEnum exhaustiveness guard
        raise ValueError(f"Unknown surprise_side: {trigger.surprise_side}")

    # Initialise each combatant's action budget so the first combatant is
    # ready to act on turn 1. Bosses also start with their full legendary
    # pool: legendary actions are usable after other creatures' turns,
    # including before the boss's own first turn of round 1.
    for c in ordered:
        c.action_budget.reset_for_new_turn(_effective_speed(c))
        c.action_budget.reaction_used_this_round = False
        if c.stat_block is not None and c.stat_block.tier == NPCTier.BOSS:
            c.legendary_points_remaining = c.stat_block.legendary_points_per_round

    return CombatState(combatants=ordered, round_number=1, current_turn_index=0)


def _sort_by_initiative(combatants: list[Combatant]) -> list[Combatant]:
    """Return combatants sorted by initiative desc, DEX score tiebreak (5e RAW)."""
    return sorted(
        combatants,
        key=lambda c: (
            c.initiative,
            c.character.ability_scores.get(Ability.DEX),
        ),
        reverse=True,
    )


# NOTE: surprise no longer reorders initiative. start_combat sorts by the
# rolled initiative and applies SURPRISED conditions instead; the former
# aggressor-first ordering helpers were removed as dead code.


def _apply_surprise_to_enemies(
    combatants: list[Combatant],
    trigger: CombatTrigger,
) -> None:
    """Apply SURPRISED to the ENEMY-side combatants named in the trigger."""
    for c in combatants:
        if c.side == CombatSide.ENEMY and c.name in trigger.enemy_names:
            apply_condition(
                c.conditions,
                ActiveCondition(
                    condition_type=ConditionType.SURPRISED,
                    source="combat_entry",
                ),
            )


def _apply_surprise_to_players(combatants: list[Combatant]) -> None:
    """Apply SURPRISED to every PLAYER-side combatant (ambush case)."""
    for c in combatants:
        if c.side == CombatSide.PLAYER:
            apply_condition(
                c.conditions,
                ActiveCondition(
                    condition_type=ConditionType.SURPRISED,
                    source="combat_entry",
                ),
            )


# ---------------------------------------------------------------------------
# Turn management
# ---------------------------------------------------------------------------


def get_current_combatant(state: CombatState) -> Combatant:
    """Return the combatant whose turn it is."""
    return state.combatants[state.current_turn_index]


def advance_turn(state: CombatState) -> CombatState:
    """Advance to the next eligible combatant.

    Ticks condition durations on the combatant who just finished their
    turn, consumes their SURPRISED condition if present (a surprised
    combatant's no-op turn has now elapsed), fires off-turn legendary
    actions for any living boss (task 53), walks forward to the next
    alive-and-not-fled combatant, increments ``round_number`` at the
    wrap, resets the incoming combatant's action budget (refilling
    legendary points too if the incoming combatant is a boss), refreshes
    the incoming combatant's Reaction at the start of their turn, and sets
    ``is_active=False`` / ``end_reason`` via :func:`check_combat_end` if the
    encounter should stop.

    Mutates in place and returns ``state``.
    """
    num = len(state.combatants)
    if num == 0:
        state.is_active = False
        return state

    # 1. Tick conditions on the combatant who just finished their turn,
    #    and consume SURPRISED if it was applied. Surprise is a one-turn
    #    no-op: the validator rejects their actions, then at turn end the
    #    condition is cleared so round 2 plays normally.
    current = state.combatants[state.current_turn_index]
    tick_durations(current.conditions)
    consume_surprise_if_present(current.conditions)
    # Rage maintenance: it ends at the end of the barbarian's turn if they
    # neither attacked a hostile creature nor took damage since last turn.
    if (
        current.raging
        and not current.rage_attacked_this_turn
        and not current.rage_damaged_this_turn
    ):
        end_rage(current)
        record_combat_event(state, f"{current.name}'s rage ends.")
    # Flags measure "since your last turn": reset now (at turn end) so damage
    # taken during the intervening enemy turns counts toward the next check.
    current.rage_attacked_this_turn = False
    current.rage_damaged_this_turn = False
    # Exhaustion level 6 is death.
    if current.is_alive and exhaustion_level(current.conditions) >= 6:
        current.character.hp = 0
        current.is_alive = False
        end_rage(current)
        record_combat_event(state, f"{current.name} succumbs to exhaustion.")

    # 1b. Off-turn legendary actions (task 53). After a PC's turn, every
    #     living boss NPC gets a chance to spend its legendary points.
    #     Summaries are queued on ``state.pending_legendary_summaries``
    #     for the TurnManager (task 64) to surface to the player.
    if current.is_alive and current.side == CombatSide.PLAYER:
        from engine.npc_ai.legendary import maybe_spend_legendary_action

        for boss in state.combatants:
            if boss.name == current.name:
                continue
            if boss.side == current.side:
                continue
            # A surprised boss cannot take reactions or legendary actions
            # until its own turn ends (SRD 5e).
            from engine.conditions import is_surprised

            if is_surprised(boss.conditions):
                continue
            summary = maybe_spend_legendary_action(state, boss, current)
            if summary is not None:
                state.pending_legendary_summaries.append(summary)

    # 2. Walk forward to the next eligible combatant. A combatant is
    #    eligible if it is alive AND has not fled. Skip dead/fled slots
    #    silently. Increment round_number when we cross index 0.
    start_index = state.current_turn_index
    next_index = start_index
    round_incremented = False
    found_eligible = False

    for _ in range(num):
        prev_index = next_index
        next_index = (next_index + 1) % num
        if next_index <= prev_index and not round_incremented:
            state.round_number += 1
            round_incremented = True
        candidate = state.combatants[next_index]
        if not candidate.is_alive or candidate.fled:
            continue
        # A spell's round-based duration expires at the start of its
        # caster's next turn, not at the end of the affected target's turn.
        expired_concentrations: list[tuple[str, str]] = []
        for affected in state.combatants:
            for condition in affected.conditions:
                if (
                    condition.condition_type == ConditionType.CONCENTRATING
                    and condition.duration_rounds == 1
                    and condition.duration_timing == DurationTickTiming.START_OF_OWNER_TURN
                    and condition.duration_owner == candidate.name
                ):
                    expired_concentrations.append((affected.name, condition.source))
            tick_durations(
                affected.conditions,
                timing=DurationTickTiming.START_OF_OWNER_TURN,
                owner_name=candidate.name,
            )
        # Expiring a concentration marker ends the spell itself, not just
        # the marker. Remove any linked effects still present on other targets.
        for owner_name, spell_name in expired_concentrations:
            owner = next(
                (item for item in state.combatants if item.name == owner_name),
                None,
            )
            if (
                owner is not None
                and owner.spellcaster is not None
                and owner.spellcaster.concentration_spell == spell_name
            ):
                drop_concentration(owner, state)
        if candidate.character.hp > 0:
            found_eligible = True
            break
        # At 0 HP. SRD 5e: a dying PC rolls a death saving throw at the
        # start of their turn, then the turn passes — an unconscious
        # character cannot act. A natural 20 puts them back on their feet
        # at 1 HP, and they do get to play. A stabilized PC (three
        # successes) is skipped silently, no longer rolling.
        if is_downed(candidate):
            state.pending_death_saves.append(resolve_death_save(candidate, state))
            if candidate.character.hp > 0:
                found_eligible = True
                break

    state.current_turn_index = next_index

    # 4a. If no eligible combatant was found, combat must end. Avoid
    #     resetting an action budget on a dead/fled combatant and let
    #     check_combat_end decide the reason. The caller (TurnManager)
    #     should observe state.is_active == False and finalize.
    if not found_eligible:
        state.is_active = False
        end = check_combat_end(state)
        state.end_reason = end if end is not None else CombatEndReason.DEFEAT
        return state

    # 4. Reset the incoming combatant's turn pool (Move/Action/Bonus) and
    #    refill legendary points if the incoming combatant is a boss
    #    (task 53 — 5e RAW: reset at the start of the boss's own turn).
    new_current = state.combatants[next_index]
    new_current.action_budget.reset_for_new_turn(_effective_speed(new_current))
    # Reactions refresh at the start of this creature's next turn, not at
    # the start of the initiative round for every combatant.
    new_current.action_budget.reaction_used_this_round = False
    new_current.attacks_this_turn = 0
    # Dodge (DEFEND) lasts until the start of the dodger's next turn
    # (SRD 5e) — it protected them through the enemy turns, clear it now.
    if has_condition(new_current.conditions, ConditionType.DODGING):
        remove_condition(new_current.conditions, ConditionType.DODGING)
    if has_condition(new_current.conditions, ConditionType.COUNTERSPELL_READY):
        remove_condition(new_current.conditions, ConditionType.COUNTERSPELL_READY)
    # A readied action that never triggered expires at the next own turn.
    new_current.ready_attack_trigger = None
    if (
        new_current.stat_block is not None
        and new_current.stat_block.tier == NPCTier.BOSS
    ):
        new_current.legendary_points_remaining = (
            new_current.stat_block.legendary_points_per_round
        )
    # SRD 5e recharge: at the start of the creature's turn, a spent
    # « Recharge 5-6 » ability comes back on a d6 of 5+. Only rolled when
    # actually spent — a charged ability is never re-rolled nor stacked.
    if new_current.stat_block is not None:
        for sig in new_current.stat_block.signature_abilities:
            if sig.usage != "recharge_5_6" or sig.uses_remaining != 0:
                continue
            recharge_roll = roll("1d6")
            if recharge_roll.total >= 5:
                sig.uses_remaining = 1
                state.pending_legendary_summaries.append(
                    f"{new_current.name} récupère « {sig.name} » "
                    f"(jet de recharge : {recharge_roll.total})",
                )

    # 5. Check for end of combat.
    end = check_combat_end(state)
    if end is not None:
        state.is_active = False
        state.end_reason = end

    return state


def check_combat_end(state: CombatState) -> CombatEndReason | None:
    """Return the reason combat should end, or ``None`` if it continues.

    Victory when every ENEMY combatant is dead OR has fled; defeat when
    every PC combatant is dead OR has fled. Fled/dead combatants count as
    out of the fight for both sides. The flee and truce paths may override
    the result explicitly by setting ``state.end_reason`` before calling
    :func:`bot.combat_end.finalize_combat`.

    A PC at 0 HP does **not** count as standing, whether they are still
    making death saves or already stabilized. They are alive but out of the
    fight, and counting them kept the encounter running forever on a party
    wipe.
    """
    players_standing = [
        c for c in state.combatants
        if c.side == CombatSide.PLAYER
        and c.is_alive
        and not c.fled
        and c.character.hp > 0
    ]
    enemies_standing = [
        c for c in state.combatants
        if c.side == CombatSide.ENEMY and c.is_alive and not c.fled
    ]

    if not enemies_standing and not players_standing:
        # Mutual wipe — rare but possible. Call it a defeat from the
        # PCs' point of view; the Discord layer can phrase it however.
        return CombatEndReason.DEFEAT
    if not enemies_standing:
        return CombatEndReason.VICTORY
    if not players_standing:
        # If every *alive* PC fled (not died), flag FLED instead of DEFEAT.
        # Dead PCs have fled=False, so checking all players would incorrectly
        # return DEFEAT when some died and the rest successfully fled.
        alive_pcs = [
            c for c in state.combatants
            if c.side == CombatSide.PLAYER and c.is_alive
        ]
        if alive_pcs and all(c.fled for c in alive_pcs):
            return CombatEndReason.FLED
        return CombatEndReason.DEFEAT
    return None


def is_combat_over(state: CombatState) -> bool:
    """True if :func:`check_combat_end` would set an end reason.

    Kept as a thin wrapper for backwards compatibility with legacy
    callers that only need a boolean.
    """
    return check_combat_end(state) is not None


# ---------------------------------------------------------------------------
# Attack resolution
# ---------------------------------------------------------------------------


def _is_ranged(weapon: Weapon) -> bool:
    """Check if a weapon is ranged."""
    return weapon.weapon_category in (
        WeaponCategory.SIMPLE_RANGED,
        WeaponCategory.MARTIAL_RANGED,
    )


def _is_finesse(weapon: Weapon) -> bool:
    """Check if a weapon has the finesse property."""
    return WeaponProperty.FINESSE in weapon.properties


def compute_attack_modifier(combatant: Combatant, weapon: Weapon) -> int:
    """Compute attack modifier for a weapon attack.

    STR mod + proficiency for melee, DEX mod + proficiency for ranged.
    Finesse weapons use max(STR, DEX) mod + proficiency.
    """
    scores = combatant.character.ability_scores
    prof = combatant.character.proficiency_bonus

    if _is_finesse(weapon):
        str_mod = compute_modifier(scores.get(Ability.STR))
        dex_mod = compute_modifier(scores.get(Ability.DEX))
        return max(str_mod, dex_mod) + prof

    if _is_ranged(weapon):
        return compute_modifier(scores.get(Ability.DEX)) + prof

    return compute_modifier(scores.get(Ability.STR)) + prof


def compute_damage_modifier(combatant: Combatant, weapon: Weapon) -> int:
    """Compute damage modifier for a weapon attack.

    STR mod for melee, DEX mod for ranged. Finesse: max(STR, DEX) mod.
    """
    scores = combatant.character.ability_scores

    if _is_finesse(weapon):
        str_mod = compute_modifier(scores.get(Ability.STR))
        dex_mod = compute_modifier(scores.get(Ability.DEX))
        return max(str_mod, dex_mod)

    if _is_ranged(weapon):
        return compute_modifier(scores.get(Ability.DEX))

    return compute_modifier(scores.get(Ability.STR))


def _double_dice(dice_expr: str) -> str:
    """Double the number of dice in an expression (SRD crit rule: double dice only).

    '1d8' -> '2d8', '3d4+3' -> '6d4+3'. Only the dice count is doubled;
    flat modifiers are preserved as-is.
    """
    count, sides, modifier = parse_dice(dice_expr)
    mod_str = f"+{modifier}" if modifier > 0 else (str(modifier) if modifier < 0 else "")
    return f"{count * 2}d{sides}{mod_str}"


def extra_attacks_allowed(character: Character) -> int:
    """Number of *additional* weapon attacks from Extra Attack features."""
    return sum(1 for _ in get_feature_effects(character, "extra_attack"))


def attacks_remaining(combatant: "Combatant") -> int:
    """Weapon attacks left this turn (1 base + Extra Attack features).

    Berserker Frenzy adds one melee weapon attack while raging.
    """
    allowed = 1 + extra_attacks_allowed(combatant.character)
    if getattr(combatant, "raging", False) and get_feature_effects(
        combatant.character, "frenzy"
    ):
        allowed += 1
    return max(0, allowed - int(getattr(combatant, "attacks_this_turn", 0) or 0))


def _custom_bonus_damage(character: Character) -> int:
    """Flat bonus melee damage from custom features (builder presets)."""
    total = 0
    for effect in get_feature_effects(character, "bonus_damage"):
        try:
            total += int(effect.value)
        except (TypeError, ValueError):
            pass
    return total


_WEAPON_MASTERY_CLASSES = frozenset({
    "FIGHTER", "BARBARIAN", "RANGER", "PALADIN", "MONK",
})


def _weapon_mastery_name(combatant: "Combatant", weapon: Weapon) -> str | None:
    """Mastery property of ``weapon`` if this attacker may use Weapon Mastery."""
    mastery = getattr(weapon, "mastery", None)
    if not mastery:
        return None
    character = combatant.character
    if has_feature(character, "Weapon Mastery"):
        return mastery
    if str(getattr(character.char_class, "name", "")).upper() in _WEAPON_MASTERY_CLASSES:
        return mastery
    return None


def _is_str_based_weapon(attacker: "Combatant", weapon: Weapon) -> bool:
    """True when the weapon damage uses Strength (not ranged, not DEX finesse)."""
    if _is_ranged(weapon):
        return False
    if WeaponProperty.FINESSE in weapon.properties:
        scores = attacker.character.ability_scores
        return compute_modifier(scores.get(Ability.STR)) >= compute_modifier(
            scores.get(Ability.DEX)
        )
    return True


def _apply_sapped_damage(attacker: "Combatant", damage: int) -> int:
    """Sap mastery: a sapped creature's damage is reduced by 10."""
    if has_condition(attacker.conditions, ConditionType.SAPPED):
        return max(0, damage - 10)
    return damage


def _halve_enfeebled_damage(attacker: "Combatant", weapon: Weapon, damage: int) -> int:
    """Ray of Enfeeblement: Strength-based damage is halved."""
    if damage > 0 and is_enfeebled(attacker.conditions) and _is_str_based_weapon(attacker, weapon):
        return damage // 2
    return damage


def _apply_cutting_words(
    state: "CombatState | None",
    attacker: "Combatant",
    defender: "Combatant",
    attack_total: int,
    raw_roll: int,
) -> tuple[int, int, str | None]:
    """Lore Bard Cutting Words reaction against an attack roll.

    A ready bard on the defender's side subtracts their Bardic die. A
    natural 1 already misses, so the reaction is not spent on it.
    """
    if raw_roll == 1:
        return attack_total, 0, None
    candidates: list[Combatant] = []
    if state is not None:
        candidates = [
            c for c in state.combatants
            if c is not attacker and c.side == defender.side
        ]
    if defender not in candidates:
        candidates.insert(0, defender)
    for bard in candidates:
        expr = cutting_words_die_expr(bard.conditions)
        if expr is None:
            continue
        die = roll(expr).total
        consume_cutting_words(bard.conditions)
        return attack_total - die, die, bard.name
    return attack_total, 0, None


def apply_weapon_mastery_graze(
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
    state: "CombatState | None" = None,
) -> int:
    """Graze mastery: a missed melee attack still deals proficiency-bonus damage.

    Returns the HP actually lost by the defender (0 if not applicable).
    """
    if _is_ranged(weapon) or _weapon_mastery_name(attacker, weapon) != "Graze":
        return 0
    raw = int(attacker.character.proficiency_bonus)
    effective = calculate_effective_damage(
        defender.character, raw, weapon.damage_type, defender.stat_block,
        raging=defender.raging,
    )
    if effective <= 0:
        return 0
    before = defender.character.hp
    apply_damage(defender, effective, state=state)
    return before - defender.character.hp


def _apply_mastery_on_hit(
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
) -> str | None:
    """Apply the on-hit Weapon Mastery property; returns its name if triggered."""
    mastery = _weapon_mastery_name(attacker, weapon)
    if mastery is None:
        return None
    if mastery == "Vex":
        apply_condition(
            defender.conditions,
            ActiveCondition(
                condition_type=ConditionType.HELPED, source="Vex Mastery"
            ),
        )
        return "Vex"
    if mastery == "Sap":
        apply_condition(
            defender.conditions,
            ActiveCondition(
                condition_type=ConditionType.SAPPED,
                source="Sap Mastery",
                duration_rounds=1,
                duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
                duration_owner=defender.name,
            ),
        )
        return "Sap"
    if mastery == "Topple" and not _is_ranged(weapon):
        scores = attacker.character.ability_scores
        if WeaponProperty.FINESSE in weapon.properties:
            ability_mod = max(
                compute_modifier(scores.get(Ability.STR)),
                compute_modifier(scores.get(Ability.DEX)),
            )
        else:
            ability_mod = compute_modifier(scores.get(Ability.STR))
        dc = 8 + int(attacker.character.proficiency_bonus) + ability_mod
        con_mod = compute_modifier(defender.character.ability_scores.get(Ability.CON))
        if Ability.CON in defender.character.saving_throw_proficiencies:
            con_mod += int(defender.character.proficiency_bonus)
        expr = f"1d20+{con_mod}" if con_mod >= 0 else f"1d20{con_mod}"
        if roll_check(expr, dc).total < dc:
            apply_condition(
                defender.conditions,
                ActiveCondition(
                    condition_type=ConditionType.PRONE, source="Topple Mastery"
                ),
            )
        return "Topple"
    if mastery == "Push" and not _is_ranged(weapon):
        # Push the defender 10 ft (2 grid cells) directly away on the grid.
        if defender.grid_x is not None and defender.grid_y is not None:
            ax = attacker.grid_x if attacker.grid_x is not None else defender.grid_x
            ay = attacker.grid_y if attacker.grid_y is not None else defender.grid_y
            dx = (defender.grid_x > ax) - (defender.grid_x < ax)
            dy = (defender.grid_y > ay) - (defender.grid_y < ay)
            if dx == 0 and dy == 0:
                dx = 1
            defender.grid_x += 2 * dx
            defender.grid_y += 2 * dy
        return "Push"
    if mastery == "Slow":
        apply_condition(
            defender.conditions,
            ActiveCondition(
                condition_type=ConditionType.SLOWED,
                source="Slow Mastery",
                duration_rounds=1,
                duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
                duration_owner=attacker.name,
            ),
        )
        return "Slow"
    return None


def _apply_open_hand_technique(
    attacker: "Combatant", defender: "Combatant", weapon: Weapon
) -> bool:
    """Open Hand Technique: first melee hit each turn knocks the target prone."""
    if _is_ranged(weapon):
        return False
    if not get_feature_effects(attacker.character, "open_hand_technique"):
        return False
    if attacker.action_budget.open_hand_technique_used:
        return False
    attacker.action_budget.open_hand_technique_used = True
    apply_condition(
        defender.conditions,
        ActiveCondition(
            condition_type=ConditionType.PRONE, source="Open Hand Technique"
        ),
    )
    return True


def _apply_mastery_cleave(
    state: "CombatState | None",
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
    location=None,
    depth: int = 0,
) -> tuple[int, str | None]:
    """Cleave mastery: on a kill, immediately attack another creature in
    reach (same zone when zones are set). Returns (damage, target name)."""
    if state is None or depth > 0:
        return 0, None
    if defender.character.hp > 0 or _weapon_mastery_name(attacker, weapon) != "Cleave":
        return 0, None
    candidates = [
        c for c in state.combatants
        if c is not defender and c.side != attacker.side and c.is_alive
        and c.character.hp > 0 and not c.fled
        and (
            attacker.current_zone is None
            or c.current_zone is None
            or c.current_zone == attacker.current_zone
        )
    ]
    if not candidates:
        return 0, None
    second = candidates[0]
    follow = resolve_attack(
        attacker, second, weapon, state=state, location=location,
        _reaction_depth=depth + 1,
    )
    return follow.damage, second.name


def _apply_retaliation(
    state: "CombatState | None",
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
    location=None,
    depth: int = 0,
) -> tuple[int, str | None]:
    """Berserker Retaliation: a raging defender who took damage makes one
    melee weapon attack against the attacker (reaction, once per round)."""
    if state is None or depth > 0:
        return 0, None
    if not defender.raging or not defender.is_alive or defender.character.hp <= 0:
        return 0, None
    if not get_feature_effects(defender.character, "retaliation"):
        return 0, None
    if defender.action_budget.reaction_used_this_round:
        return 0, None
    if attacker.side == defender.side or not attacker.is_alive or attacker.character.hp <= 0:
        return 0, None
    defender_weapon = defender.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
    if not isinstance(defender_weapon, Weapon) or _is_ranged(defender_weapon):
        return 0, None
    defender.action_budget.reaction_used_this_round = True
    follow = resolve_attack(
        defender, attacker, defender_weapon, state=state, location=location,
        _reaction_depth=depth + 1,
    )
    return follow.damage, defender.name


def _apply_bless_bane(combatant: "Combatant") -> int:
    """Signed d4 from Bless/Bane on an attack roll (bot-rolled)."""
    delta = 0
    if has_condition(combatant.conditions, ConditionType.BLESSED):
        delta += roll("1d4").total
    if has_condition(combatant.conditions, ConditionType.BANED):
        delta -= roll("1d4").total
    return delta


def _apply_mighty_impel(state, attacker, defender) -> bool:
    """Mighty Impel (giant 10th): shove the defender 2 cells in grid fights."""
    if not attacker.raging or not get_feature_effects(attacker.character, "mighty_impel"):
        return False
    if defender.grid_x is None or defender.grid_y is None:
        return False
    if attacker.grid_x is None or attacker.grid_y is None:
        return False
    dx = defender.grid_x - attacker.grid_x
    dy = defender.grid_y - attacker.grid_y
    step_x = (dx > 0) - (dx < 0)
    step_y = (dy > 0) - (dy < 0)
    if step_x == 0 and step_y == 0:
        step_x = 1
    defender.grid_x = max(0, defender.grid_x + step_x * 2)
    defender.grid_y = max(0, defender.grid_y + step_y * 2)
    return True


def _in_melee_range(attacker: "Combatant", defender: "Combatant") -> bool:
    """Return True if ``attacker`` is within melee (5 ft) of ``defender``.

    Our zone-based engine treats "same zone" as melee range. When zones
    are not assigned to either combatant (legacy / non-zoned encounters),
    we default to True so the SRD rules still fire.
    """
    if (
        attacker.grid_x is not None and attacker.grid_y is not None
        and defender.grid_x is not None and defender.grid_y is not None
    ):
        reach_cells = 1
        if attacker.raging and get_feature_effects(attacker.character, "giant_power"):
            reach_cells = 2  # Giant's Power: +5 ft reach while raging
        chebyshev = max(abs(attacker.grid_x - defender.grid_x), abs(attacker.grid_y - defender.grid_y))
        return chebyshev <= reach_cells
    if attacker.current_zone is None and defender.current_zone is None:
        return True
    return (
        attacker.current_zone is not None
        and attacker.current_zone == defender.current_zone
    )


def _crit_eligible_helpless(defender: "Combatant") -> bool:
    """Return True if the defender's conditions enable melee auto-crit (SRD 5e).

    Unconscious and paralyzed targets turn any hit from within 5 ft into a
    critical hit. Out-of-range attackers only benefit from the advantage
    those conditions already grant.
    """
    return has_condition(defender.conditions, ConditionType.UNCONSCIOUS) or has_condition(
        defender.conditions, ConditionType.PARALYZED
    )


def apply_prone_attack_rules(
    attacker: "Combatant",
    defender: "Combatant",
    *,
    advantage: bool,
    disadvantage: bool,
    ranged: bool,
    caller_advantage: bool = False,
) -> tuple[bool, bool]:
    """Apply the SRD prone attack modifier for one attack.

    Within melee range a prone defender grants advantage. A ranged attack,
    or a melee attack from outside melee range, instead imposes disadvantage
    and does not grant the prone advantage. Other advantage sources still
    count, so they cancel the prone disadvantage rather than being erased.
    """
    if not has_condition(defender.conditions, ConditionType.PRONE):
        return advantage, disadvantage
    other_advantage = caller_advantage or any(
        has_condition(defender.conditions, condition)
        for condition in CONDITIONS_GRANTING_ADVANTAGE_AGAINST
        if condition != ConditionType.PRONE
    )
    if ranged or not _in_melee_range(attacker, defender):
        if not other_advantage:
            advantage = False
        return advantage, True
    return True, disadvantage


def apply_zone_attack_rules(
    attacker: "Combatant",
    defender: "Combatant",
    *,
    advantage: bool,
    disadvantage: bool,
    ranged: bool,
    location: "Location | None" = None,
) -> tuple[bool, bool]:
    """Apply combat-zone tags: elevated attackers / obscured defenders."""
    if location is None:
        return advantage, disadvantage
    if ranged and attacker.current_zone:
        attacker_zone = location.get_zone(attacker.current_zone)
        if attacker_zone is not None and attacker_zone.has_tag(ZoneTag.ELEVATED):
            advantage = True
    if defender.current_zone:
        defender_zone = location.get_zone(defender.current_zone)
        if defender_zone is not None and defender_zone.has_tag(ZoneTag.OBSCURED):
            disadvantage = True
    return advantage, disadvantage


def zone_cover_ac_bonus(
    defender: "Combatant",
    *,
    ranged: bool,
    location: "Location | None" = None,
) -> int:
    """+2 AC against ranged attacks when the defender's zone has cover."""
    if location is None or not ranged or not defender.current_zone:
        return 0
    zone = location.get_zone(defender.current_zone)
    if zone is not None and zone.has_tag(ZoneTag.COVER):
        return 2
    return 0


def _shield_ac_bonus(defender: "Combatant") -> int:
    bonus = 0
    if has_condition(defender.conditions, ConditionType.SHIELD_REACTION):
        bonus = max(bonus, 5)
    if has_condition(defender.conditions, ConditionType.SHIELDED):
        bonus = max(bonus, 2)
    return bonus


def _effective_speed(combatant: "Combatant") -> int:
    """Turn movement pool: base speed × exhaustion, then ±10 conditions."""
    base = int(max(combatant.character.speed, 0) * exhaustion_speed_multiplier(combatant.conditions))
    return max(0, base + speed_adjustment(combatant.conditions))


def _shield_reaction_available(defender: "Combatant") -> bool:
    """True when the defender knows Shield, has a slot, and reaction is free."""
    caster = defender.spellcaster
    if caster is None:
        return False
    if not any(str(name).casefold() == "shield" for name in (caster.spells_known or [])):
        return False
    if defender.action_budget.reaction_used_this_round:
        return False
    return any(
        level >= 1 and count > 0
        for level, count in caster.spell_slots_remaining.items()
    )


def _offer_reaction(state: "CombatState | None", attacker: "Combatant", defender: "Combatant") -> None:
    """Record a timed-reaction opportunity after an enemy miss (frontends
    such as the VK adapter open a window from ``state.reaction_offer``)."""
    if state is None:
        return
    if attacker.side == CombatSide.ENEMY and defender.side == CombatSide.PLAYER and _shield_reaction_available(defender):
        state.reaction_offer = defender.name


def _consume_shield_reaction(attacker: "Combatant", defender: "Combatant") -> None:
    if attacker.side != defender.side and has_condition(
        defender.conditions, ConditionType.SHIELD_REACTION
    ):
        remove_condition(defender.conditions, ConditionType.SHIELD_REACTION)


def _queue_ready_triggers(
    state: "CombatState | None",
    kind: str,
    actor: "Combatant",
    defender: "Combatant | None" = None,
) -> None:
    """Queue Ready executions for opposing combatants whose trigger fired.

    ``kind`` is ``attack`` (actor attacked someone), ``cast`` (actor cast a
    spell) or ``enter_zone`` (actor entered the readier's zone). One entry
    per readier; executing clears their declared trigger.
    """
    if state is None:
        return
    for candidate in state.combatants:
        if candidate is actor or candidate.side == actor.side:
            continue
        trigger = candidate.ready_attack_trigger
        if not trigger:
            continue
        if not candidate.is_alive or candidate.character.hp <= 0:
            continue
        if is_incapacitated(candidate.conditions):
            continue
        matched = (
            kind == "attack"
            and (
                trigger in ("attack_any", "any")
                or (trigger == "attack_me" and defender is candidate)
            )
            or kind == "cast"
            and trigger in ("cast", "any")
            or kind == "enter_zone"
            and trigger in ("enter_zone", "any")
            and candidate.current_zone is not None
            and candidate.current_zone == actor.current_zone
        )
        if not matched:
            continue
        if any(e.actor_name == candidate.name for e in state.pending_ready_actions):
            continue
        state.pending_ready_actions.append(
            ReadyTriggerEvent(
                actor_name=candidate.name, target_name=actor.name, kind=kind
            )
        )


def _consume_helped(attacker: "Combatant", defender: "Combatant") -> None:
    """Remove a one-off Help benefit after an attack roll has used it."""
    if attacker.side != defender.side and has_condition(
        defender.conditions, ConditionType.HELPED
    ):
        remove_condition(defender.conditions, ConditionType.HELPED)


# ---------------------------------------------------------------------------
# Class resources: Sneak Attack, Rage, Second Wind (2024 rules)
# ---------------------------------------------------------------------------

PHYSICAL_DAMAGE_TYPES = frozenset({"bludgeoning", "piercing", "slashing"})
"""Damage types Rage grants resistance to (normalized, casefolded)."""


def _feature_effect(character: Character, effect_type: str):
    effects = get_feature_effects(character, effect_type)
    return effects[0] if effects else None


def sneak_attack_dice(character: Character, critical: bool = False) -> str:
    """Sneak Attack dice by rogue level: 1d6 per two levels, rounded up
    (2024 table), doubled on a critical hit like other damage dice."""
    count = min(10, (int(character.level) + 1) // 2)
    if critical:
        count *= 2
    return f"{count}d6"


def _effective_advantage_disadvantage(
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
    advantage: bool,
    disadvantage: bool,
    location=None,
) -> tuple[bool, bool]:
    """Final advantage/disadvantage after conditions, prone and zones,
    with cancellation applied (mirrors the resolve_attack pipeline)."""
    if has_disadvantage_on_attacks(attacker.conditions):
        disadvantage = True
    if grants_advantage_to_attackers(defender.conditions):
        advantage = True
    if imposes_disadvantage_on_attackers(defender.conditions):
        disadvantage = True
    advantage, disadvantage = apply_prone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=_is_ranged(weapon),
        caller_advantage=advantage,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=_is_ranged(weapon),
        location=location,
    )
    if advantage and disadvantage:
        return False, False
    return advantage, disadvantage


def _has_engaged_ally(
    state: "CombatState | None", attacker: "Combatant", defender: "Combatant"
) -> bool:
    """An ally (not incapacitated) within melee range of the defender."""
    if state is None:
        return False
    for other in state.combatants:
        if other is attacker or other is defender:
            continue
        if other.side != attacker.side or not other.is_alive:
            continue
        if other.character.hp <= 0 or is_incapacitated(other.conditions):
            continue
        if _in_melee_range(other, defender):
            return True
    return False


def _sneak_eligible(
    state: "CombatState | None",
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
    effective_advantage: bool,
    effective_disadvantage: bool,
) -> bool:
    if not has_feature(attacker.character, "Sneak Attack"):
        return False
    if attacker.action_budget.sneak_attack_used:
        return False
    if not (_is_finesse(weapon) or _is_ranged(weapon)):
        return False
    if effective_disadvantage:
        return False
    return effective_advantage or _has_engaged_ally(state, attacker, defender)


def sneak_attack_applies(
    state: "CombatState | None",
    attacker: "Combatant",
    defender: "Combatant",
    weapon: Weapon,
    *,
    advantage: bool = False,
    disadvantage: bool = False,
    location=None,
) -> bool:
    """Whether a hit with this weapon would trigger Sneak Attack.

    Computes the effective advantage/disadvantage from the raw inputs, so
    callers that have not rolled yet (VK adapter) can ask up front.
    """
    eff_advantage, eff_disadvantage = _effective_advantage_disadvantage(
        attacker, defender, weapon, advantage, disadvantage, location=location
    )
    return _sneak_eligible(
        state, attacker, defender, weapon, eff_advantage, eff_disadvantage
    )


def _crit_threshold(attacker: "Combatant") -> int:
    """D20 result that crits: 19 with Improved Critical (Champion), else 20."""
    effect = _feature_effect(attacker.character, "improved_critical")
    if effect is not None:
        try:
            return min(20, int(effect.value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 20
    return 20


def colossus_slayer_applies(attacker: "Combatant", defender: "Combatant") -> bool:
    """Whether a hit would trigger Colossus Slayer (damaged target, 1/turn)."""
    if not has_feature(attacker.character, "Colossus Slayer"):
        return False
    if attacker.action_budget.colossus_slayer_used:
        return False
    return 0 < defender.character.hp < effective_max_hp(defender)


def _apply_dark_ones_blessing(
    attacker: "Combatant", defender: "Combatant", defender_hp_before: int
) -> None:
    """Fiend warlock: temp HP when reducing a hostile creature to 0 HP."""
    if defender.side == attacker.side or defender_hp_before <= 0:
        return
    if defender.character.hp > 0:
        return
    if not has_feature(attacker.character, "Dark One's Blessing"):
        return
    cha_mod = compute_modifier(attacker.character.ability_scores.get(Ability.CHA))
    amount = max(0, cha_mod) + int(attacker.character.level)
    if amount > 0:
        grant_temporary_hp(attacker, amount)


def giant_element(character: Character) -> DamageType | None:
    """Chosen primordial damage type for Path of the Giant, if any.

    The Giant's Power feature effect carries the element chosen on the
    sheet (builder writes it into the feature copy); default Fire.
    """
    effects = get_feature_effects(character, "giant_power")
    if not effects:
        return None
    value = str(effects[0].value or "").strip()
    if not value:
        return DamageType.FIRE
    try:
        return DamageType(value)
    except ValueError:
        return DamageType.FIRE


def _apply_giant_damage(state, attacker, defender, amount):
    """Path of the Giant: elemental bonus damage + Elemental Cleaver splash.

    Returns (giant_effective, element, cleave_effective, cleave_target_name).
    The cleave splash is applied to the first living enemy of the defender
    in the defender's zone (zone-less fights: first living enemy).
    """
    element = giant_element(attacker.character)
    if element is None or amount <= 0 or not attacker.raging:
        return 0, None, 0, None
    giant_effective = calculate_effective_damage(
        defender.character, amount, element, defender.stat_block,
        raging=defender.raging,
    )
    cleave_effective = 0
    cleave_name = None
    if get_feature_effects(attacker.character, "elemental_cleaver"):
        for other in state.combatants:
            if other is defender or other is attacker or not other.is_alive:
                continue
            if other.side != defender.side or other.character.hp <= 0:
                continue
            if defender.current_zone is not None and other.current_zone != defender.current_zone:
                continue
            cleave_effective = calculate_effective_damage(
                other.character, amount, element, other.stat_block,
                raging=other.raging,
            )
            cleave_name = other.name
            apply_damage(other, cleave_effective, state=state)
            break
    return giant_effective, element, cleave_effective, cleave_name


def rage_damage_bonus(character: Character) -> int:
    """Rage damage bonus by barbarian level (2024): +2, +3 at 9th, +4 at 16th."""
    level = int(character.level)
    if level >= 16:
        return 4
    if level >= 9:
        return 3
    return 2


def class_resource_max(character: Character, key: str) -> int:
    """Uses per long rest (2024) for a limited class feature; 0 if absent."""
    if key == "rage" and has_feature(character, "Rage"):
        return int(character.proficiency_bonus)
    if key == "second_wind" and has_feature(character, "Second Wind"):
        return int(character.proficiency_bonus)
    if key == "bardic_inspiration" and has_feature(character, "Bardic Inspiration"):
        cha_mod = compute_modifier(
            character.ability_scores.get(Ability.CHA)
        )
        return max(1, cha_mod)
    if key == "action_surge" and has_feature(character, "Action Surge"):
        return 2 if int(character.level) >= 17 else 1
    if key == "channel_divinity" and get_feature_effects(character, "sacred_weapon"):
        return int(character.proficiency_bonus)
    if key == "intimidating_presence" and get_feature_effects(character, "intimidating_presence"):
        return 1
    if key == "wholeness_of_body" and get_feature_effects(character, "wholeness_of_body"):
        return 1
    return 0


def class_resource_remaining(combatant: "Combatant", key: str) -> int:
    maximum = class_resource_max(combatant.character, key)
    if maximum <= 0:
        return 0
    return max(0, maximum - int(combatant.class_resources_used.get(key, 0)))


def _spend_class_resource(combatant: "Combatant", key: str) -> None:
    if class_resource_remaining(combatant, key) <= 0:
        raise ValueError(f"{combatant.name} has no {key} uses remaining")
    combatant.class_resources_used[key] = (
        int(combatant.class_resources_used.get(key, 0)) + 1
    )


def activate_rage(combatant: "Combatant") -> None:
    """Enter Rage (bonus action). Ends concentration; casting is blocked
    while raging (enforced in :func:`resolve_spell`)."""
    if combatant.raging:
        raise ValueError(f"{combatant.name} is already raging")
    if not has_feature(combatant.character, "Rage"):
        raise ValueError(f"{combatant.name} cannot rage")
    if class_resource_remaining(combatant, "rage") <= 0:
        raise ValueError(f"{combatant.name} has no Rage uses remaining")
    consume_bonus_action(combatant)
    _spend_class_resource(combatant, "rage")
    drop_concentration(combatant, None)
    combatant.raging = True
    combatant.rage_attacked_this_turn = False
    combatant.rage_damaged_this_turn = False


def end_rage(combatant: "Combatant") -> bool:
    """End Rage voluntarily (or on incapacitation). Returns True if it was on."""
    if not combatant.raging:
        return False
    combatant.raging = False
    combatant.rage_attacked_this_turn = False
    combatant.rage_damaged_this_turn = False
    return True


def use_second_wind(combatant: "Combatant", heal_roll_total: int | None = None) -> int:
    """Second Wind (bonus action): regain 1d10 + fighter level HP.

    ``heal_roll_total`` is the physical d10 result supplied by the player
    in the VK flow; ``None`` rolls in-engine. Returns actual HP restored.
    """
    if not has_feature(combatant.character, "Second Wind"):
        raise ValueError(f"{combatant.name} has no Second Wind")
    if combatant.character.hp <= 0 or is_incapacitated(combatant.conditions):
        raise ValueError(f"{combatant.name} cannot act while incapacitated")
    if class_resource_remaining(combatant, "second_wind") <= 0:
        raise ValueError(f"{combatant.name} has no Second Wind uses remaining")
    if heal_roll_total is not None and not 1 <= int(heal_roll_total) <= 10:
        raise ValueError("Second Wind healing is a single d10 (1-10).")
    consume_bonus_action(combatant)
    _spend_class_resource(combatant, "second_wind")
    rolled = int(heal_roll_total) if heal_roll_total is not None else roll("1d10").total
    amount = min(
        combatant.character.max_hp - combatant.character.hp,
        rolled + int(combatant.character.level),
    )
    combatant.character.hp += amount
    return amount


def resolve_attack(
    attacker: Combatant,
    defender: Combatant,
    weapon: Weapon,
    advantage: bool = False,
    disadvantage: bool = False,
    state: "CombatState | None" = None,
    location=None,
    _reaction_depth: int = 0,
) -> AttackResult:
    """Resolve a full weapon attack. Mutates defender HP in place. Returns AttackResult.

    1. Check conditions for advantage/disadvantage.
    2. Roll d20 (advantage: best of 2, disadvantage: worst of 2).
    3. Nat 20 = crit, nat 1 = auto-miss.
    4. SRD: any hit against an unconscious or paralyzed target is a critical
       hit if the attacker is within 5 ft. Our zone-based engine treats
       "same zone" as melee range; legacy combats with no zones assigned
       fall back to allowing the crit (preserves old behaviour).
    5. Roll damage (double dice on crit).
    6. Apply damage to defender.
    """
    # Condition-based advantage/disadvantage
    caller_advantage = advantage
    if has_disadvantage_on_attacks(attacker.conditions):
        disadvantage = True
    if grants_advantage_to_attackers(defender.conditions):
        advantage = True
    if imposes_disadvantage_on_attackers(defender.conditions):
        disadvantage = True
    advantage, disadvantage = apply_prone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=_is_ranged(weapon),
        caller_advantage=caller_advantage,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=_is_ranged(weapon),
        location=location,
    )

    # Cancel if both
    if advantage and disadvantage:
        advantage = False
        disadvantage = False

    # Compute modifier and target AC up front
    attack_mod = compute_attack_modifier(attacker, weapon)
    target_ac = defender.character.ac + zone_cover_ac_bonus(
        defender, ranged=_is_ranged(weapon), location=location
    ) + _shield_ac_bonus(defender)
    expr = f"1d20+{attack_mod}" if attack_mod >= 0 else f"1d20{attack_mod}"

    # Roll d20 check(s) against AC
    check1 = roll_check(expr, target_ac)
    if advantage or disadvantage:
        check2 = roll_check(expr, target_ac)
        if advantage:
            check = check1 if check1.total >= check2.total else check2
        else:
            check = check1 if check1.total <= check2.total else check2
    else:
        check = check1

    raw_roll = check.rolls[0]
    outcome = check.outcome
    critical = outcome == RollOutcome.CRITICAL_SUCCESS
    _consume_helped(attacker, defender)
    _consume_shield_reaction(attacker, defender)

    # Bardic Inspiration: spent after seeing the roll, added to the total.
    bardic_die = 0
    attack_total_value = check.total
    bardic_expr = bardic_inspiration_die_expr(attacker.conditions)
    if bardic_expr is not None and raw_roll != 20:
        bardic_die = roll(bardic_expr).total
        consume_bardic_inspiration(attacker.conditions)
        attack_total_value += bardic_die

    # Sacred Weapon (Devotion Paladin): flat Charisma-modifier bonus.
    attack_total_value += sacred_weapon_bonus(attacker.conditions)

    # Cutting Words (Lore Bard reaction): subtract the Bardic die.
    attack_total_value, cutting_words_die, cutting_words_by = _apply_cutting_words(
        state, attacker, defender, attack_total_value, raw_roll
    )

    # Bless / Bane: ±1d4 on the attack roll.
    bless_die = _apply_bless_bane(attacker)
    attack_total_value += bless_die

    if raw_roll >= _crit_threshold(attacker):
        critical = True
        outcome = RollOutcome.CRITICAL_SUCCESS

    # Determine hit (nat 1 always misses; nat 20 always hits; otherwise vs AC)
    if raw_roll == 1:
        hit = False
    elif critical:
        hit = True
    else:
        hit = (attack_total_value - target_ac) >= 0

    # SRD 5e: a hit against an unconscious or paralyzed target is a critical
    # hit IF the attacker is within 5 ft of the target. Auto-crit applies
    # only on hit, not on miss; out-of-melee attacks (different zones) still
    # benefit from advantage (already added above) but do not crit.
    if hit and _crit_eligible_helpless(defender) and _in_melee_range(attacker, defender):
        critical = True
        if outcome != RollOutcome.CRITICAL_FAILURE:
            outcome = RollOutcome.CRITICAL_SUCCESS

    attacker.attacks_this_turn = int(getattr(attacker, "attacks_this_turn", 0) or 0) + 1

    # Damage
    damage = 0
    sneak_damage = 0
    sneak_applied = False
    rage_damage = 0
    colossus_damage = 0
    colossus_applied = False
    defender_hp_before = defender.character.hp
    if hit:
        damage_dice = weapon.damage_dice
        if critical:
            damage_dice = _double_dice(damage_dice)
        damage_roll = roll(damage_dice)
        damage = max(0, damage_roll.total + compute_damage_modifier(attacker, weapon))
        if _sneak_eligible(state, attacker, defender, weapon, advantage, disadvantage):
            sneak_applied = True
            attacker.action_budget.sneak_attack_used = True
            sneak_damage = roll(sneak_attack_dice(attacker.character, critical)).total
            damage += sneak_damage
        if colossus_slayer_applies(attacker, defender):
            colossus_applied = True
            attacker.action_budget.colossus_slayer_used = True
            colossus_damage = roll("2d8" if critical else "1d8").total
            damage += colossus_damage
        if attacker.raging and not _is_ranged(weapon):
            rage_damage = rage_damage_bonus(attacker.character)
            damage += rage_damage
            attacker.rage_attacked_this_turn = True
        if not _is_ranged(weapon):
            damage += _custom_bonus_damage(attacker.character)
        damage = _halve_enfeebled_damage(
            attacker, weapon, _apply_sapped_damage(attacker, damage)
        )

    giant_damage = 0
    giant_damage_type = None
    cleave_damage = 0
    cleave_target = None
    if hit and attacker.raging and not _is_ranged(weapon):
        giant_damage, giant_element_used, cleave_damage, cleave_target = _apply_giant_damage(
            state, attacker, defender, rage_damage_bonus(attacker.character)
        )
        if giant_element_used is not None:
            giant_damage_type = giant_element_used.value

    # Apply damage
    if damage > 0 or giant_damage > 0:
        weapon_damage = calculate_effective_damage(
            defender.character, damage, weapon.damage_type, defender.stat_block,
            raging=defender.raging,
        ) if damage > 0 else 0
        damage = weapon_damage + giant_damage
        apply_damage(defender, damage, state=state, critical=critical)
        _apply_dark_ones_blessing(attacker, defender, defender_hp_before)

    mastery_effect: str | None = None
    mastery_cleave_damage = 0
    mastery_cleave_target: str | None = None
    reaction_damage = 0
    reaction_by: str | None = None
    if hit:
        mastery_effect = _apply_mastery_on_hit(attacker, defender, weapon)
        _apply_open_hand_technique(attacker, defender, weapon)
        mastery_cleave_damage, mastery_cleave_target = _apply_mastery_cleave(
            state, attacker, defender, weapon, location, _reaction_depth
        )
        if defender.character.hp < defender_hp_before:
            reaction_damage, reaction_by = _apply_retaliation(
                state, attacker, defender, weapon, location, _reaction_depth
            )
    elif raw_roll != 1:
        damage += apply_weapon_mastery_graze(attacker, defender, weapon, state)
        _offer_reaction(state, attacker, defender)

    impel_pushed = bool(hit and _apply_mighty_impel(state, attacker, defender))

    _queue_ready_triggers(state, "attack", attacker, defender)
    return AttackResult(
        attacker=attacker.name,
        defender=defender.name,
        weapon_name=weapon.name,
        attack_roll=raw_roll,
        attack_total=attack_total_value,
        ac=target_ac,
        hit=hit,
        critical=critical,
        outcome=outcome,
        damage=damage,
        damage_type=weapon.damage_type,
        defender_hp_remaining=defender.character.hp,
        bardic_die=bardic_die,
        sneak_attack_applied=sneak_applied,
        sneak_attack_damage=sneak_damage,
        rage_damage=rage_damage,
        colossus_slayer_applied=colossus_applied,
        colossus_damage=colossus_damage,
        giant_damage=giant_damage,
        giant_damage_type=giant_damage_type,
        cleave_damage=cleave_damage,
        cleave_target=cleave_target,
        impel_pushed=impel_pushed,
        cutting_words_die=cutting_words_die,
        cutting_words_by=cutting_words_by,
        mastery_effect=mastery_effect,
        bless_die=bless_die,
        mastery_cleave_damage=mastery_cleave_damage,
        mastery_cleave_target=mastery_cleave_target,
        mastery_pushed=mastery_effect == "Push",
        reaction_damage=reaction_damage,
        reaction_by=reaction_by,
    )



def attack_requires_two_d20(
    attacker: Combatant,
    defender: Combatant,
    advantage: bool = False,
    disadvantage: bool = False,
    *,
    weapon: Weapon | None = None,
    ranged: bool | None = None,
    location=None,
) -> bool:
    """Return whether the effective attack has advantage or disadvantage."""
    caller_advantage = advantage
    if has_disadvantage_on_attacks(attacker.conditions):
        disadvantage = True
    if grants_advantage_to_attackers(defender.conditions):
        advantage = True
    if imposes_disadvantage_on_attackers(defender.conditions):
        disadvantage = True
    if ranged is None:
        ranged = _is_ranged(weapon) if weapon is not None else False
    advantage, disadvantage = apply_prone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=ranged,
        caller_advantage=caller_advantage,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=ranged,
        location=location,
    )
    return advantage != disadvantage


def attack_damage_dice(weapon: Weapon, critical: bool = False) -> str:
    """Return the physical dice expression required for a weapon attack."""
    return _double_dice(weapon.damage_dice) if critical else weapon.damage_dice


def resolve_attack_with_rolls(
    attacker: Combatant,
    defender: Combatant,
    weapon: Weapon,
    attack_rolls: list[int],
    damage_roll_total: int | None = None,
    advantage: bool = False,
    disadvantage: bool = False,
    state: CombatState | None = None,
    location=None,
    include_sneak_attack: bool = False,
    bardic_roll_total: int | None = None,
    include_colossus_slayer: bool = False,
    count_attack: bool = True,
    via_nick: bool = False,
) -> AttackResult:
    """Resolve a weapon attack from physical dice results supplied by a player.

    If damage_roll_total is None, only the d20 check is evaluated so the caller
    can ask for physical damage dice after a hit. Otherwise damage_roll_total
    is the raw result of the weapon dice, including any modifier in its dice
    expression but excluding the attacker's ability modifier.

    ``include_sneak_attack`` means the supplied total combines weapon dice
    and Sneak Attack dice (the VK flow asks for one combined physical roll);
    eligibility is re-checked here and Sneak Attack is spent only when the
    damage actually lands.
    """
    if any(not isinstance(value, int) or value < 1 or value > 20 for value in attack_rolls):
        raise ValueError("Результаты атаки d20 должны быть целыми числами от 1 до 20.")

    caller_advantage = advantage
    if has_disadvantage_on_attacks(attacker.conditions):
        disadvantage = True
    if grants_advantage_to_attackers(defender.conditions):
        advantage = True
    if imposes_disadvantage_on_attackers(defender.conditions):
        disadvantage = True
    advantage, disadvantage = apply_prone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=_is_ranged(weapon),
        caller_advantage=caller_advantage,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=_is_ranged(weapon),
        location=location,
    )

    if advantage and disadvantage:
        advantage = False
        disadvantage = False

    required_rolls = 2 if advantage or disadvantage else 1
    if len(attack_rolls) != required_rolls:
        raise ValueError(
            f"Эта атака требует ровно {required_rolls} результат(ов) броска d20: "
            "отправь их через /бросок атака РЕЗУЛЬТАТ(Ы)."
        )

    attack_mod = compute_attack_modifier(attacker, weapon)
    raw_roll = (
        max(attack_rolls) if advantage
        else min(attack_rolls) if disadvantage
        else attack_rolls[0]
    )
    shield_bonus = _shield_ac_bonus(defender)
    _consume_helped(attacker, defender)
    _consume_shield_reaction(attacker, defender)
    attack_total = raw_roll + attack_mod
    bardic_die = 0
    if bardic_roll_total is not None:
        bardic_expr = bardic_inspiration_die_expr(attacker.conditions)
        if bardic_expr is None:
            raise ValueError(f"У {attacker.name} нет Bardic Inspiration для траты.")
        b_count, b_sides, b_modifier = parse_dice(bardic_expr)
        if not (b_count + b_modifier <= int(bardic_roll_total) <= b_count * b_sides + b_modifier):
            raise ValueError(
                f"Сумма Bardic Inspiration должна быть между {b_count + b_modifier} "
                f"и {b_count * b_sides + b_modifier} для {bardic_expr}."
            )
        bardic_die = int(bardic_roll_total)
        consume_bardic_inspiration(attacker.conditions)
        attack_total += bardic_die
    # Sacred Weapon bonus applies to every attack roll.
    attack_total += sacred_weapon_bonus(attacker.conditions)
    # Cutting Words reaction subtracts its die from the attack total.
    attack_total, cutting_words_die, cutting_words_by = _apply_cutting_words(
        state, attacker, defender, attack_total, raw_roll
    )
    bless_die = _apply_bless_bane(attacker)
    attack_total += bless_die
    target_ac = defender.character.ac + zone_cover_ac_bonus(
        defender, ranged=_is_ranged(weapon), location=location
    ) + shield_bonus
    margin = attack_total - target_ac

    if raw_roll == 1:
        outcome = RollOutcome.CRITICAL_FAILURE
    elif raw_roll == 20:
        outcome = RollOutcome.CRITICAL_SUCCESS
    elif margin <= -5:
        outcome = RollOutcome.FAILURE
    elif margin < 0:
        outcome = RollOutcome.NEAR_FAILURE
    elif margin < 5:
        outcome = RollOutcome.NEAR_SUCCESS
    else:
        outcome = RollOutcome.SUCCESS

    hit = raw_roll != 1 and (raw_roll >= _crit_threshold(attacker) or margin >= 0)
    critical = raw_roll >= _crit_threshold(attacker)
    # count_attack=False for preview resolutions (VK asks for the damage
    # roll after a hit and re-resolves then); counting there would burn an
    # Extra Attack on a single swing.
    if count_attack:
        attacker.attacks_this_turn = int(getattr(attacker, "attacks_this_turn", 0) or 0) + 1

    if hit and _crit_eligible_helpless(defender) and _in_melee_range(attacker, defender):
        critical = True
        outcome = RollOutcome.CRITICAL_SUCCESS

    damage = 0
    sneak_applied = False
    rage_damage = 0
    colossus_applied = False
    giant_damage = 0
    giant_damage_type = None
    cleave_damage = 0
    cleave_target = None
    defender_hp_before = defender.character.hp
    if hit and attacker.raging and not _is_ranged(weapon):
        attacker.rage_attacked_this_turn = True
    if hit and damage_roll_total is not None:
        damage_expr = attack_damage_dice(weapon, critical)
        count, sides, modifier = parse_dice(damage_expr)
        minimum = count + modifier
        maximum = count * sides + modifier
        display_expr = damage_expr
        if include_sneak_attack:
            if not _sneak_eligible(
                state, attacker, defender, weapon, advantage, disadvantage
            ):
                raise ValueError("Скрытая атака (Sneak Attack) недоступна для этой атаки.")
            sneak_applied = True
            sneak_expr = sneak_attack_dice(attacker.character, critical)
            s_count, s_sides, s_modifier = parse_dice(sneak_expr)
            minimum += s_count + s_modifier
            maximum += s_count * s_sides + s_modifier
            display_expr = f"{damage_expr}+{sneak_expr}"
        if include_colossus_slayer:
            if not colossus_slayer_applies(attacker, defender):
                raise ValueError("Colossus Slayer is not available for this attack.")
            colossus_applied = True
            colossus_expr = "2d8" if critical else "1d8"
            c_count, c_sides, c_modifier = parse_dice(colossus_expr)
            minimum += c_count + c_modifier
            maximum += c_count * c_sides + c_modifier
            display_expr = f"{display_expr}+{colossus_expr}"
        if damage_roll_total < minimum or damage_roll_total > maximum:
            raise ValueError(
                f"Damage total must be between {minimum} and {maximum} "
                f"for {display_expr}."
            )
        if sneak_applied:
            attacker.action_budget.sneak_attack_used = True
        if colossus_applied:
            attacker.action_budget.colossus_slayer_used = True
        if attacker.raging and not _is_ranged(weapon):
            rage_damage = rage_damage_bonus(attacker.character)
        custom_bonus = 0 if _is_ranged(weapon) else _custom_bonus_damage(attacker.character)
        damage = max(
            0,
            damage_roll_total
            # Nick mastery: the bonus-action attack adds no ability modifier.
            + (0 if via_nick else compute_damage_modifier(attacker, weapon))
            + rage_damage
            + custom_bonus,
        )
        damage = _halve_enfeebled_damage(
            attacker, weapon, _apply_sapped_damage(attacker, damage)
        )
        if hit and attacker.raging and not _is_ranged(weapon):
            giant_damage, giant_element_used, cleave_damage, cleave_target = _apply_giant_damage(
                state, attacker, defender, rage_damage_bonus(attacker.character)
            )
            if giant_element_used is not None:
                giant_damage_type = giant_element_used.value
        if damage > 0 or giant_damage > 0:
            weapon_damage = calculate_effective_damage(
                defender.character, damage, weapon.damage_type, defender.stat_block,
                raging=defender.raging,
            ) if damage > 0 else 0
            damage = weapon_damage + giant_damage
            apply_damage(defender, damage, state=state, critical=critical)
            _apply_dark_ones_blessing(attacker, defender, defender_hp_before)

    mastery_effect: str | None = None
    mastery_cleave_damage = 0
    mastery_cleave_target: str | None = None
    reaction_damage = 0
    reaction_by: str | None = None
    if hit and damage_roll_total is not None:
        mastery_effect = _apply_mastery_on_hit(attacker, defender, weapon)
        _apply_open_hand_technique(attacker, defender, weapon)
        mastery_cleave_damage, mastery_cleave_target = _apply_mastery_cleave(
            state, attacker, defender, weapon, location, 0
        )
        if defender.character.hp < defender_hp_before:
            reaction_damage, reaction_by = _apply_retaliation(
                state, attacker, defender, weapon, location, 0
            )
    elif not hit and raw_roll != 1:
        _offer_reaction(state, attacker, defender)

    # Mighty Impel only when damage actually lands (damage_roll_total given);
    # preview resolutions must not shove the defender before the damage roll.
    impel_pushed = bool(
        hit and damage_roll_total is not None
        and _apply_mighty_impel(state, attacker, defender)
    )

    _queue_ready_triggers(state, "attack", attacker, defender)
    return AttackResult(
        attacker=attacker.name,
        defender=defender.name,
        weapon_name=weapon.name,
        attack_roll=raw_roll,
        attack_total=attack_total,
        ac=target_ac,
        hit=hit,
        critical=critical,
        outcome=outcome,
        damage=damage,
        damage_type=weapon.damage_type,
        defender_hp_remaining=defender.character.hp,
        bardic_die=bardic_die,
        sneak_attack_applied=sneak_applied,
        rage_damage=rage_damage,
        colossus_slayer_applied=colossus_applied,
        giant_damage=giant_damage,
        giant_damage_type=giant_damage_type,
        cleave_damage=cleave_damage,
        cleave_target=cleave_target,
        impel_pushed=impel_pushed,
        cutting_words_die=cutting_words_die,
        cutting_words_by=cutting_words_by,
        mastery_effect=mastery_effect,
        bless_die=bless_die,
        mastery_cleave_damage=mastery_cleave_damage,
        mastery_cleave_target=mastery_cleave_target,
        mastery_pushed=mastery_effect == "Push",
        reaction_damage=reaction_damage,
        reaction_by=reaction_by,
    )


def bardic_inspiration_dice(character: Character) -> str:
    """Bardic Inspiration die by bard level (2024): d6 → d12."""
    level = int(character.level)
    if level >= 15:
        return "1d12"
    if level >= 10:
        return "1d10"
    if level >= 5:
        return "1d8"
    return "1d6"


def grant_bardic_inspiration(bard: "Combatant", target: "Combatant") -> str:
    """Grant Bardic Inspiration (bonus action, CHA-mod uses per long rest).

    Returns the die expression granted. Range is 60 ft, modelled as the
    same combat zone (or a zone-less encounter), like Counterspell.
    """
    if not has_feature(bard.character, "Bardic Inspiration"):
        raise ValueError(f"{bard.name} has no Bardic Inspiration")
    if target.side != bard.side or not target.is_alive:
        raise ValueError("Bardic Inspiration must target a living ally")
    if (
        bard.current_zone is not None
        and target.current_zone is not None
        and bard.current_zone != target.current_zone
    ):
        raise ValueError("Bardic Inspiration target is out of range (60 ft)")
    if has_condition(target.conditions, ConditionType.BARDIC_INSPIRATION):
        raise ValueError(f"{target.name} already has Bardic Inspiration")
    if class_resource_remaining(bard, "bardic_inspiration") <= 0:
        raise ValueError(f"{bard.name} has no Bardic Inspiration uses remaining")
    consume_bonus_action(bard)
    _spend_class_resource(bard, "bardic_inspiration")
    die_expr = bardic_inspiration_dice(bard.character)
    apply_condition(
        target.conditions,
        ActiveCondition(
            condition_type=ConditionType.BARDIC_INSPIRATION,
            source=f"bardic_inspiration:{die_expr}",
        ),
    )
    return die_expr


def declare_cutting_words(bard: "Combatant") -> str:
    """Declare Cutting Words readiness (reaction until the bard's next turn).

    Spends one Bardic Inspiration use; the next enemy attack roll in range
    (same side as the defender) is reduced by the Bardic die. Returns the
    die expression that will be subtracted.
    """
    if not get_feature_effects(bard.character, "cutting_words"):
        raise ValueError(f"{bard.name} has no Cutting Words")
    if cutting_words_die_expr(bard.conditions) is not None:
        raise ValueError(f"{bard.name} already declared Cutting Words")
    if class_resource_remaining(bard, "bardic_inspiration") <= 0:
        raise ValueError(f"{bard.name} has no Bardic Inspiration uses remaining")
    _spend_class_resource(bard, "bardic_inspiration")
    die_expr = bardic_inspiration_dice(bard.character)
    apply_condition(
        bard.conditions,
        ActiveCondition(
            condition_type=ConditionType.CUTTING_WORDS_READY,
            source=f"cutting_words:{die_expr}",
            duration_rounds=1,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner=bard.name,
        ),
    )
    return die_expr


def activate_sacred_weapon(paladin: "Combatant") -> int:
    """Sacred Weapon (bonus action, Channel Divinity): +CHA mod to attacks.

    Returns the Charisma modifier bonus for the next minute (10 rounds).
    """
    if not get_feature_effects(paladin.character, "sacred_weapon"):
        raise ValueError(f"{paladin.name} has no Sacred Weapon")
    if sacred_weapon_bonus(paladin.conditions) and has_condition(
        paladin.conditions, ConditionType.SACRED_WEAPON
    ):
        raise ValueError(f"{paladin.name} already has Sacred Weapon active")
    if class_resource_remaining(paladin, "channel_divinity") <= 0:
        raise ValueError(f"{paladin.name} has no Channel Divinity uses remaining")
    consume_bonus_action(paladin)
    _spend_class_resource(paladin, "channel_divinity")
    bonus = compute_modifier(paladin.character.ability_scores.get(Ability.CHA))
    apply_condition(
        paladin.conditions,
        ActiveCondition(
            condition_type=ConditionType.SACRED_WEAPON,
            source=f"sacred_weapon:{bonus}",
            duration_rounds=10,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner=paladin.name,
        ),
    )
    return bonus


def use_natural_recovery(combatant: "Combatant", slot_level: int) -> int:
    """Natural Recovery: regain one expended spell slot after a short rest.

    The total slot levels regained cannot exceed half the druid level
    (rounded down), once per long rest. Returns the slot level regained.
    """
    if not get_feature_effects(combatant.character, "natural_recovery"):
        raise ValueError(f"{combatant.name} has no Natural Recovery")
    if combatant.spellcaster is None:
        raise ValueError(f"{combatant.name} is not a spellcaster")
    if not 1 <= int(slot_level) <= 5:
        raise ValueError("Natural Recovery can restore slots of level 1-5.")
    budget = int(combatant.character.level) // 2
    used_levels = int(combatant.class_resources_used.get("natural_recovery_levels", 0))
    if used_levels + int(slot_level) > budget:
        raise ValueError(
            "Natural Recovery: total regained slot levels cannot exceed "
            f"{budget} (half druid level)."
        )
    caster = combatant.spellcaster
    if caster.spell_slots_remaining.get(int(slot_level), 0) >= caster.spell_slots_max.get(
        int(slot_level), 0
    ):
        raise ValueError(f"No expended slot of level {slot_level} to regain.")
    caster.spell_slots_remaining[int(slot_level)] = (
        caster.spell_slots_remaining.get(int(slot_level), 0) + 1
    )
    combatant.class_resources_used["natural_recovery_levels"] = (
        used_levels + int(slot_level)
    )
    return int(slot_level)


def use_fast_hands(combatant: "Combatant") -> bool:
    """Fast Hands: spend the bonus action on a Sleight of Hand check, use of
    thieves' tools, or one object interaction. Returns True when spent."""
    if not get_feature_effects(combatant.character, "fast_hands"):
        raise ValueError(f"{combatant.name} has no Fast Hands")
    consume_bonus_action(combatant)
    return True


def use_intimidating_presence(barbarian: "Combatant", target: "Combatant") -> bool:
    """Intimidating Presence (action, once per long rest): Wisdom save or
    Frightened for 1 minute. Returns True when the target is frightened."""
    if not get_feature_effects(barbarian.character, "intimidating_presence"):
        raise ValueError(f"{barbarian.name} has no Intimidating Presence")
    if class_resource_remaining(barbarian, "intimidating_presence") <= 0:
        raise ValueError(f"{barbarian.name} has no Intimidating Presence uses remaining")
    consume_action(barbarian)
    _spend_class_resource(barbarian, "intimidating_presence")
    cha_mod = compute_modifier(barbarian.character.ability_scores.get(Ability.CHA))
    dc = 8 + int(barbarian.character.proficiency_bonus) + cha_mod
    wis_mod = compute_modifier(target.character.ability_scores.get(Ability.WIS))
    if Ability.WIS in target.character.saving_throw_proficiencies:
        wis_mod += int(target.character.proficiency_bonus)
    expr = f"1d20+{wis_mod}" if wis_mod >= 0 else f"1d20{wis_mod}"
    if roll_check(expr, dc).total >= dc:
        return False
    apply_condition(
        target.conditions,
        ActiveCondition(
            condition_type=ConditionType.FRIGHTENED,
            source="Intimidating Presence",
            duration_rounds=10,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner=barbarian.name,
        ),
    )
    return True


def use_wholeness_of_body(monk: "Combatant") -> int:
    """Wholeness of Body (bonus action, once per long rest): regain HP equal
    to three times your monk level. Returns HP actually restored."""
    if not get_feature_effects(monk.character, "wholeness_of_body"):
        raise ValueError(f"{monk.name} has no Wholeness of Body")
    if class_resource_remaining(monk, "wholeness_of_body") <= 0:
        raise ValueError(f"{monk.name} has no Wholeness of Body uses remaining")
    consume_bonus_action(monk)
    _spend_class_resource(monk, "wholeness_of_body")
    before = monk.character.hp
    apply_healing(monk, 3 * int(monk.character.level))
    return monk.character.hp - before


def use_experimental_elixir(artificer: "Combatant", target: "Combatant") -> str:
    """Experimental Elixir (bonus action): roll the elixir type.

    1-2: healing (2d6 + INT), 3-4: temporary HP (2d6 + INT),
    5-6: swiftness (+10 ft speed until the artificer's next turn).
    Returns the elixir kind label.
    """
    if not get_feature_effects(artificer.character, "experimental_elixir"):
        raise ValueError(f"{artificer.name} has no Experimental Elixir")
    consume_bonus_action(artificer)
    int_mod = compute_modifier(artificer.character.ability_scores.get(Ability.INT))
    roll_total = roll("1d6").total
    if roll_total <= 2:
        apply_healing(target, max(0, roll("2d6").total + int_mod))
        return "healing"
    if roll_total <= 4:
        granted = max(0, roll("2d6").total + int_mod)
        target.character.temporary_hp = max(
            int(target.character.temporary_hp or 0), granted
        )
        return "temporary_hp"
    apply_condition(
        target.conditions,
        ActiveCondition(
            condition_type=ConditionType.SPEED_BOOSTED,
            source="Experimental Elixir",
            duration_rounds=1,
            duration_timing=DurationTickTiming.START_OF_OWNER_TURN,
            duration_owner=artificer.name,
        ),
    )
    return "swiftness"


def lay_on_hands_remaining(paladin: "Combatant") -> int:
    """Remaining Lay on Hands healing pool (5 × paladin level)."""
    if not has_feature(paladin.character, "Lay on Hands"):
        return 0
    pool = 5 * int(paladin.character.level)
    spent = int(paladin.class_resources_used.get("lay_on_hands", 0))
    return max(0, pool - spent)


def use_lay_on_hands(paladin: "Combatant", target: "Combatant", points: int) -> int:
    """Spend Lay on Hands pool points to heal ``target`` (Action).

    Returns actual HP restored. Healing a creature at 0 HP revives it
    via :func:`apply_healing`.
    """
    if not has_feature(paladin.character, "Lay on Hands"):
        raise ValueError(f"{paladin.name} has no Lay on Hands")
    if not target.is_alive:
        raise ValueError(f"{target.name} is dead and cannot be healed")
    points = int(points)
    if points < 1:
        raise ValueError("Lay on Hands requires at least 1 point")
    if points > lay_on_hands_remaining(paladin):
        raise ValueError(f"{paladin.name} does not have enough Lay on Hands pool")
    consume_action(paladin)
    paladin.class_resources_used["lay_on_hands"] = (
        int(paladin.class_resources_used.get("lay_on_hands", 0)) + points
    )
    hp_before = target.character.hp
    apply_healing(target, points)
    return target.character.hp - hp_before


def use_action_surge(combatant: "Combatant") -> None:
    """Action Surge: regain the spent Action (1/long rest, 2 at level 17+)."""
    if not has_feature(combatant.character, "Action Surge"):
        raise ValueError(f"{combatant.name} has no Action Surge")
    if not combatant.action_budget.action_used:
        raise ValueError(f"{combatant.name} still has an Action available")
    if class_resource_remaining(combatant, "action_surge") <= 0:
        raise ValueError(f"{combatant.name} has no Action Surge uses remaining")
    _spend_class_resource(combatant, "action_surge")
    combatant.action_budget.action_used = False


# ---------------------------------------------------------------------------
# Counterspell reaction
# ---------------------------------------------------------------------------


def _counterspell_reactor(
    state: "CombatState | None", caster: "Combatant"
) -> "Combatant | None":
    """First opposing combatant holding a declared Counterspell reaction.

    Range is 60 ft; in the zone model that means same zone (or a zone-less
    encounter). Out-of-range reactors are ignored and keep their reaction.
    """
    if state is None:
        return None
    for candidate in state.combatants:
        if candidate is caster or candidate.side == caster.side:
            continue
        if not candidate.is_alive or candidate.character.hp <= 0:
            continue
        if candidate.spellcaster is None:
            continue
        if is_incapacitated(candidate.conditions):
            continue
        if not has_condition(candidate.conditions, ConditionType.COUNTERSPELL_READY):
            continue
        if (
            candidate.current_zone is not None
            and caster.current_zone is not None
            and candidate.current_zone != caster.current_zone
        ):
            continue
        return candidate
    return None


def _counterspell_check_succeeds(reactor: "Combatant", dc: int) -> bool:
    """Ability check (spellcasting ability) against DC 10 + spell level."""
    spellcaster = reactor.spellcaster
    assert spellcaster is not None  # guarded by _counterspell_reactor
    score = reactor.character.ability_scores.get(spellcaster.spellcasting_ability)
    modifier = compute_modifier(score)
    expr = f"1d20+{modifier}" if modifier >= 0 else f"1d20{modifier}"
    return roll_check(expr, dc).total >= dc


def consume_material_component(caster: "Combatant", spell: Spell) -> None:
    """Require (and optionally consume) the spell's material component.

    Matches inventory items by case-insensitive substring of the item name
    (e.g. ``diamond`` matches ``Diamond (300 gp)``).
    """
    component = getattr(spell, "material_component", None)
    if not component:
        return
    inventory = caster.inventory
    found = next(
        (
            item
            for item in list(inventory.items) + list(inventory.equipped.values())
            if component.casefold() in item.name.casefold()
        ),
        None,
    )
    if found is None:
        raise ValueError(
            f"{caster.name} lacks the material component for {spell.name}: {component}"
        )
    if getattr(spell, "material_consumed", False):
        try:
            remove_item(inventory, found.name, 1)
        except ValueError:
            for slot, item in list(inventory.equipped.items()):
                if item.name == found.name:
                    del inventory.equipped[slot]
                    break


# ---------------------------------------------------------------------------
# Spell resolution
# ---------------------------------------------------------------------------


def resolve_spell(
    caster: Combatant,
    spell: Spell,
    target: Combatant | None = None,
    slot_level: int | None = None,
    state: CombatState | None = None,
) -> SpellCastResult:
    """Resolve a spell cast. Mutates caster/target state in place. Returns SpellCastResult.

    1. Consume spell slot via cast_spell.
    2. Handle damage (with saving throw if applicable).
    3. Handle healing.
    4. Apply conditions.
    """
    if caster.spellcaster is None:
        raise ValueError(f"{caster.name} is not a spellcaster")
    if caster.raging:
        raise ValueError(f"{caster.name} cannot cast spells while raging")

    _queue_ready_triggers(state, "cast", caster)

    # Counterspell reaction: an opposing combatant that declared
    # Counterspell (COUNTERSPELL_READY, slot already spent at declaration)
    # attempts to interrupt this cast before any slot is consumed.
    reactor = _counterspell_reactor(state, caster)
    if reactor is not None:
        remove_condition(reactor.conditions, ConditionType.COUNTERSPELL_READY)
        negated = spell.level <= 3 or _counterspell_check_succeeds(
            reactor, 10 + spell.level
        )
        record_combat_event(
            state,
            f"{reactor.name} counterspells {caster.name}'s {spell.name} "
            f"({'negated' if negated else 'failed check, spell proceeds'}).",
        )
        if negated:
            return SpellCastResult(
                caster=caster.name,
                spell_name=spell.name,
                slot_used=None,
                target_failed_save=False,
                negated_by_counterspell=True,
                counterspelled_by=reactor.name,
            )

    consume_material_component(caster, spell)

    # A new concentration spell ends the previous spell and all of its
    # linked conditions across the encounter before the new spell is applied.
    if spell.concentration and caster.spellcaster.concentration_spell is not None:
        drop_concentration(caster, state)
    cast_spell(caster.spellcaster, spell, slot_level)
    if spell.concentration:
        apply_condition(
            caster.conditions,
            ActiveCondition(
                condition_type=ConditionType.CONCENTRATING,
                source=spell.name,
                duration_rounds=spell.duration_rounds,
                duration_timing=(
                    DurationTickTiming.START_OF_OWNER_TURN
                    if spell.duration_rounds is not None
                    else DurationTickTiming.END_OF_TURN
                ),
                duration_owner=(
                    caster.name if spell.duration_rounds is not None else None
                ),
            ),
        )

    actual_slot = slot_level if spell.level > 0 else None
    if actual_slot is None and spell.level > 0:
        actual_slot = spell.level

    # Dispel Magic / Remove Curse: no dice — they end magical effects.
    if spell.name == "Dispel Magic" and target is not None:
        drop_concentration(target, state)
        return SpellCastResult(
            caster=caster.name,
            spell_name=spell.name,
            slot_used=actual_slot,
            target=target.name,
        )
    if spell.name == "Remove Curse" and target is not None:
        for condition in list(target.conditions):
            if condition.condition_type not in (
                ConditionType.EXHAUSTION,
                ConditionType.CONCENTRATING,
                ConditionType.UNCONSCIOUS,
            ):
                remove_condition(target.conditions, condition.condition_type)
                break
        return SpellCastResult(
            caster=caster.name,
            spell_name=spell.name,
            slot_used=actual_slot,
            target=target.name,
        )

    # Temporary-HP self spells (Armor of Agathys / False Life): the slot is
    # already spent; grant temp HP equal to the rolled/formula amount.
    if spell.name == "Armor of Agathys":
        caster.character.temporary_hp = max(
            int(caster.character.temporary_hp or 0), 5 * int(actual_slot or spell.level)
        )
        return SpellCastResult(
            caster=caster.name,
            spell_name=spell.name,
            slot_used=actual_slot,
            target=caster.name,
        )
    if spell.name == "False Life":
        dice_count = int(actual_slot or spell.level)
        caster.character.temporary_hp = max(
            int(caster.character.temporary_hp or 0),
            roll(f"{dice_count}d4+4").total,
        )
        return SpellCastResult(
            caster=caster.name,
            spell_name=spell.name,
            slot_used=actual_slot,
            target=caster.name,
        )

    damage = 0
    healing = 0
    condition_name: str | None = None
    target_failed_save = True  # True = spell fully effective
    save_outcome: RollOutcome | None = None

    # Determine effective dice (handle upcasting via higher_level_dice)
    base_dice = spell.damage_dice

    # Damage dice are rolled before the target's saving throw. The save
    # applies to both damage spells and condition-only spells such as Hold Person.
    if base_dice is not None:
        if spell.level == 0:
            dice_expr = get_cantrip_damage_dice(spell, caster.character.level)
        else:
            dice_expr = base_dice
            effective_slot = slot_level if slot_level is not None else spell.level
            extra_levels = effective_slot - spell.level
            if extra_levels > 0 and spell.higher_level_dice is not None:
                e_count, e_sides, e_mod = parse_dice(spell.higher_level_dice)
                e_count *= extra_levels
                mod_str = f"+{e_mod}" if e_mod > 0 else (str(e_mod) if e_mod < 0 else "")
                extra_expr = f"{e_count}d{e_sides}{mod_str}"
                base_result = roll(dice_expr)
                extra_result = roll(extra_expr)
                damage = base_result.total + extra_result.total
                dice_expr = None

        if dice_expr is not None:
            if (
                spell.name == "Toll the Dead"
                and target is not None
                and target.character.hp < target.character.max_hp
            ):
                t_count, t_sides, t_mod = parse_dice(dice_expr)
                dice_expr = f"{t_count + 1}d{t_sides}" + (
                    f"+{t_mod}" if t_mod > 0 else (str(t_mod) if t_mod < 0 else "")
                )
            damage = roll(dice_expr).total

    # Empowered Evocation: add Intelligence modifier to evoker spell damage.
    if (
        damage > 0
        and spell.school == SpellSchool.EVOCATION
        and get_feature_effects(caster.character, "empowered_evocation")
    ):
        damage = max(
            0,
            damage
            + compute_modifier(caster.character.ability_scores.get(Ability.INT)),
        )

    # Saving throws are independent of whether the spell also deals damage.
    if spell.saving_throw is not None and target is not None:
        ability_score = caster.character.ability_scores.get(
            caster.spellcaster.spellcasting_ability
        )
        dc = compute_spell_dc(ability_score, caster.character.proficiency_bonus)
        save_ability = spell.saving_throw
        save_score = target.character.ability_scores.get(save_ability)
        save_mod = compute_modifier(save_score)
        if save_ability in target.character.saving_throw_proficiencies:
            save_mod += target.character.proficiency_bonus

        if (
            save_ability in (Ability.STR, Ability.DEX)
            and auto_fails_str_dex_saves(target.conditions)
        ):
            save_total = 0
            save_outcome = RollOutcome.FAILURE
        else:
            save_expr = f"1d20+{save_mod}" if save_mod >= 0 else f"1d20{save_mod}"
            save_check = roll_check(save_expr, dc)
            save_total = save_check.total
            save_outcome = save_check.outcome
            if exhaustion_level(target.conditions) >= 3:
                second_save = roll_check(save_expr, dc)
                if second_save.total < save_total:
                    save_total = second_save.total
                    save_outcome = second_save.outcome
            if save_ability == Ability.STR and is_enfeebled(target.conditions):
                second_save = roll_check(save_expr, dc)
                if second_save.total < save_total:
                    save_total = second_save.total
                    save_outcome = second_save.outcome
            # Bless / Bane: ±1d4 on saving throws.
            bless_delta = _apply_bless_bane(target)
            if bless_delta:
                save_total += bless_delta
                if save_total >= dc:
                    save_outcome = RollOutcome.SUCCESS
            insp_expr = bardic_inspiration_die_expr(target.conditions)
            if insp_expr is not None and save_total < dc:
                save_total += roll(insp_expr).total
                consume_bardic_inspiration(target.conditions)
                if save_total >= dc:
                    save_outcome = RollOutcome.SUCCESS

        if save_total >= dc:
            target_failed_save = False
            if damage > 0:
                # Potent Cantrip: a successful save means no damage at all.
                if spell.level == 0 and get_feature_effects(
                    caster.character, "potent_cantrip"
                ):
                    damage = 0
                else:
                    damage //= 2

    if target is not None and damage > 0:
        _raw_spell_damage = damage
        damage = calculate_effective_damage(
            target.character, damage, spell.damage_type, target.stat_block,
            raging=target.raging,
        )
        # Overpowering Spells: ignore resistance (immunity still applies,
        # since calculate_effective_damage returned 0 for it).
        if (
            damage > 0
            and spell.school == SpellSchool.EVOCATION
            and get_feature_effects(caster.character, "overpowering_spells")
        ):
            damage = max(damage, _raw_spell_damage)
        _hp_before_vampiric = target.character.hp
        apply_damage(target, damage, state)
        if spell.name == "Vampiric Touch":
            apply_healing(caster, _hp_before_vampiric - target.character.hp)

    # Healing
    if spell.healing_dice is not None:
        heal_result = roll(spell.healing_dice)
        healing = heal_result.total
        # Disciple of Life (Life Cleric): +2 + spell level on healing spells.
        if healing > 0 and has_feature(caster.character, "Disciple of Life"):
            healing += 2 + int(spell.level)
        # Alchemical Savant (Alchemist): +INT modifier on healing spells.
        if healing > 0 and get_feature_effects(caster.character, "alchemical_savant"):
            healing += compute_modifier(
                caster.character.ability_scores.get(Ability.INT)
            )

        heal_target = target if target is not None else caster
        apply_healing(heal_target, healing)

    # Condition immunities: Mindless Rage (raging Berserker), Nature's Ward
    # (Land Druid) — both immune to Charmed/Frightened; Aura of Devotion —
    # allies of a Devotion Paladin are immune to Charmed.
    _mindless_immune = False
    if spell.condition_applied in ("Charmed", "Frightened") and target is not None:
        if target.raging and get_feature_effects(target.character, "mindless_rage"):
            _mindless_immune = True
        elif get_feature_effects(target.character, "nature_ward"):
            _mindless_immune = True
    if spell.condition_applied == "Charmed" and target is not None and state is not None:
        if any(
            ally is not target
            and ally.side == target.side
            and get_feature_effects(ally.character, "aura_of_devotion")
            for ally in state.combatants
        ):
            _mindless_immune = True

    # Condition (only applied if target failed save)
    if (
        spell.condition_applied is not None
        and target is not None
        and target_failed_save
        and not _mindless_immune
    ):
        cond_type = ConditionType(spell.condition_applied)
        active_cond = ActiveCondition(
            condition_type=cond_type,
            source=spell.name,
            duration_rounds=spell.duration_rounds,
            duration_timing=(
                DurationTickTiming.START_OF_OWNER_TURN
                if spell.duration_rounds is not None
                else DurationTickTiming.END_OF_TURN
            ),
            duration_owner=caster.name if spell.duration_rounds is not None else None,
            concentration_owner=caster.name if spell.concentration else None,
            concentration_spell=spell.name if spell.concentration else None,
        )
        apply_condition(target.conditions, active_cond)
        condition_name = spell.condition_applied
        if is_incapacitated(target.conditions):
            drop_concentration(target, state)

    return SpellCastResult(
        caster=caster.name,
        spell_name=spell.name,
        target=target.name if target is not None else None,
        slot_used=actual_slot,
        damage=damage,
        healing=healing,
        condition_applied=condition_name,
        target_failed_save=target_failed_save,
        save_outcome=save_outcome,
    )


# ---------------------------------------------------------------------------
# Death saves
# ---------------------------------------------------------------------------


def is_downed(combatant: Combatant) -> bool:
    """True if this combatant owes a death saving throw on their turn.

    Only PCs make death saves — an NPC reduced to 0 HP dies outright
    (see :func:`apply_damage`). A PC stops rolling once stabilized (three
    successes) or once dead; both stay unconscious at 0 HP.
    """
    return (
        combatant.side == CombatSide.PLAYER
        and combatant.is_alive
        and combatant.character.hp <= 0
        and combatant.death_saves.successes < 3
        and combatant.death_saves.failures < 3
    )


def resolve_death_save(
    combatant: Combatant,
    state: CombatState | None = None,
) -> DeathSaveResult:
    """Roll a death saving throw for a downed combatant.

    - Nat 1: 2 failures.
    - Nat 20: revive at 1 HP (reset death saves, remove unconscious).
    - 10+: 1 success.
    - <10: 1 failure.
    - 3 successes: stabilized.
    - 3 failures: dead (is_alive=False).
    Mutates combatant in place.
    """
    check = roll_check("1d20", dc=10)
    if exhaustion_level(combatant.conditions) >= 3:
        second = roll_check("1d20", dc=10)
        if second.rolls[0] < check.rolls[0]:
            check = second
    raw = check.rolls[0]
    outcome = check.outcome

    stabilized = False
    died = False
    revived = False

    if outcome == RollOutcome.CRITICAL_FAILURE:
        combatant.death_saves.failures = min(3, combatant.death_saves.failures + 2)
        is_success = False
    elif outcome == RollOutcome.CRITICAL_SUCCESS:
        # Revive at 1 HP
        combatant.character.hp = 1
        combatant.death_saves = DeathSaves()
        if has_condition(combatant.conditions, ConditionType.UNCONSCIOUS):
            remove_condition(combatant.conditions, ConditionType.UNCONSCIOUS)
        revived = True
        is_success = True
    elif raw >= 10:
        combatant.death_saves.successes = min(3, combatant.death_saves.successes + 1)
        is_success = True
    else:
        combatant.death_saves.failures = min(3, combatant.death_saves.failures + 1)
        is_success = False

    # Check for stabilized / died
    if combatant.death_saves.successes >= 3:
        stabilized = True
    if combatant.death_saves.failures >= 3:
        died = True
        combatant.is_alive = False
        drop_concentration(combatant, state)

    return DeathSaveResult(
        character_name=combatant.name,
        roll=raw,
        success=is_success,
        outcome=outcome,
        total_successes=combatant.death_saves.successes,
        total_failures=combatant.death_saves.failures,
        stabilized=stabilized,
        died=died,
        revived=revived,
    )


# ---------------------------------------------------------------------------
# Damage / healing
# ---------------------------------------------------------------------------


def calculate_effective_damage(
    character: Character,
    damage: int,
    damage_type: DamageType | str | None = None,
    stat_block: NPCStatBlock | None = None,
    *,
    raging: bool = False,
) -> int:
    """Apply immunity, resistance and vulnerability to a raw damage amount.

    ``raging`` adds the Barbarian Rage resistance to bludgeoning, piercing
    and slashing damage (without stacking with an existing resistance).
    """
    if damage <= 0 or damage_type is None:
        return max(0, damage)
    normalized_type = str(getattr(damage_type, "value", damage_type)).casefold()
    immune, resistant, vulnerable = get_damage_defense(character, normalized_type)
    if raging and normalized_type in PHYSICAL_DAMAGE_TYPES:
        resistant = True
    if stat_block is not None:
        immune = immune or normalized_type in {
            str(value.value).casefold() for value in stat_block.damage_immunities
        }
        resistant = resistant or normalized_type in {
            str(value.value).casefold() for value in stat_block.damage_resistances
        }
        vulnerable = vulnerable or normalized_type in {
            str(value.value).casefold() for value in stat_block.damage_vulnerabilities
        }
    if immune:
        return 0
    if resistant != vulnerable:
        return max(0, damage // 2) if resistant else damage * 2
    return damage


def apply_damage(
    combatant: Combatant,
    damage: int,
    state: "CombatState | None" = None,
    critical: bool = False,
    damage_type: DamageType | str | None = None,
) -> Combatant:
    """Subtract damage from HP, clamped at 0.

    If HP reaches 0, players fall unconscious. Further damage causes failed
    death saves (two on a critical hit). Excess damage equal to max HP when
    dropping from positive HP kills outright. Enemies are marked dead at 0 HP.

    Additional hooks:

    - **Concentration (task 22)** — if the combatant was concentrating
      on a spell, a CON save is rolled via :func:`_on_damage_taken` and
      the concentration condition is dropped on failure.
    - **Phase transitions (task 54)** — if the combatant has a stat
      block with phases, :func:`engine.combat_phases.check_phase_transition`
      runs and applies any crossed-threshold bonuses in place. When a
      ``state`` is supplied, the newly-triggered phases also emit a
      :class:`PhaseTransitionEvent` on ``state.pending_phase_narrations``
      so task 71 (narrator) can weave in the ``narrative_cue``.

    Mutates in place.
    """
    if damage <= 0:
        return combatant

    damage = calculate_effective_damage(
        combatant.character, damage, damage_type, combatant.stat_block,
        raging=combatant.raging,
    )
    if damage <= 0:
        return combatant

    was_downed = (
        combatant.side == CombatSide.PLAYER
        and combatant.character.hp <= 0
        and combatant.is_alive
    )

    # Damage to a character already at 0 HP causes a failed death save.
    # If the damage equals or exceeds the character's HP maximum, it kills
    # them outright. Otherwise, a critical hit causes two failures.
    if was_downed:
        # A creature at 0 HP is unconscious and cannot maintain concentration.
        drop_concentration(combatant, state)
        # Damage breaks stabilization: the creature starts dying again.
        if combatant.death_saves.successes >= 3:
            combatant.death_saves.successes = 0
        if damage >= combatant.character.max_hp:
            combatant.death_saves.failures = 3
            combatant.is_alive = False
            return combatant
        failures = 2 if critical else 1
        combatant.death_saves.failures = min(
            3, combatant.death_saves.failures + failures
        )
        if combatant.death_saves.failures >= 3:
            combatant.is_alive = False
        return combatant

    # Temporary hit points absorb damage before ordinary HP. They never stack.
    absorbed = min(combatant.character.temporary_hp, damage)
    combatant.character.temporary_hp -= absorbed
    hp_damage = damage - absorbed
    if hp_damage <= 0:
        _on_damage_taken(combatant, damage, state)
        return combatant

    # Massive damage kills instantly only when this hit drops a conscious
    # character to 0 HP and the excess damage is at least their max HP.
    if (
        combatant.side == CombatSide.PLAYER
        and hp_damage >= combatant.character.hp + effective_max_hp(combatant)
    ):
        # Massive damage kills outright; concentration ends without a save.
        drop_concentration(combatant, state)
        combatant.character.hp = 0
        combatant.is_alive = False
        combatant.death_saves.failures = 3
        return combatant

    combatant.character.hp = max(0, combatant.character.hp - hp_damage)

    # Concentration save hook — runs BEFORE death transitions so that a
    # caster who drops to 0 HP still loses concentration the same way a
    # still-standing caster would.
    _on_damage_taken(combatant, damage, state)

    # Phase transition hook (task 54). Always mutates the stat block so
    # the mechanical bonuses take effect immediately; only appends to
    # ``state.pending_phase_narrations`` when the caller supplies state.
    from engine.combat_phases import check_phase_transition

    triggered = check_phase_transition(combatant)
    if triggered and state is not None:
        for idx, phase in enumerate(triggered):
            # ``phase_index`` is the position within the just-triggered
            # batch; upstream narrator task 71 only needs the cue.
            state.pending_phase_narrations.append(
                PhaseTransitionEvent(
                    combatant_name=combatant.name,
                    phase_index=idx,
                    narrative_cue=phase.narrative_cue,
                )
            )

    if combatant.character.hp == 0 and combatant.is_alive:
        end_rage(combatant)
        if combatant.side == CombatSide.PLAYER:
            apply_condition(
                combatant.conditions,
                ActiveCondition(
                    condition_type=ConditionType.UNCONSCIOUS,
                    source="damage",
                ),
            )
            combatant.death_saves = DeathSaves()
        else:
            combatant.is_alive = False

    return combatant


def _on_damage_taken(
    combatant: Combatant,
    damage: int,
    state: CombatState | None = None,
) -> None:
    """Concentration hook fired whenever a combatant loses HP.

    Rolls a CON save (DC = max(10, damage // 2)) and drops the
    ``CONCENTRATING`` condition on failure. Callers that inflict damage
    through means other than :func:`apply_damage` should call this hook
    themselves; callers that use :func:`apply_damage` get it for free.

    Idempotent when the combatant is not concentrating — exits early.
    """
    if damage <= 0:
        return
    if combatant.raging:
        combatant.rage_damaged_this_turn = True
    # Incapacitation or dropping to 0 HP ends concentration immediately;
    # no Constitution save can preserve it.
    if combatant.character.hp <= 0 or is_incapacitated(combatant.conditions):
        drop_concentration(combatant, state)
        return
    if not is_concentrating(combatant.conditions):
        return
    save = check_concentration_save(combatant, damage)
    if save.outcome in (RollOutcome.FAILURE, RollOutcome.CRITICAL_FAILURE):
        drop_concentration(combatant, state)


def grid_distance_feet(a: "Combatant", b: "Combatant") -> int | None:
    """Chebyshev grid distance in feet (diagonals cost 5 ft), or None when
    either combatant has no grid position."""
    if a.grid_x is None or a.grid_y is None or b.grid_x is None or b.grid_y is None:
        return None
    return max(abs(a.grid_x - b.grid_x), abs(a.grid_y - b.grid_y)) * 5


def effective_max_hp(combatant: "Combatant") -> int:
    """Hit point maximum, halved at exhaustion level 4+ (2024)."""
    if exhaustion_level(getattr(combatant, "conditions", []) or []) >= 4:
        return max(1, combatant.character.max_hp // 2)
    return combatant.character.max_hp


def grant_temporary_hp(combatant: Combatant, amount: int) -> Combatant:
    """Grant temporary HP using the 5e rule: keep the higher current/new value."""
    if amount > 0:
        combatant.character.temporary_hp = max(
            combatant.character.temporary_hp, amount
        )
    return combatant


def apply_healing(combatant: Combatant, healing: int) -> Combatant:
    """Add healing to HP, capped at max_hp.

    If combatant was at 0 HP (unconscious): remove unconscious, reset death saves.
    Mutates in place.
    """
    if not combatant.is_alive:
        # Ordinary healing cannot revive a dead creature; resurrection is a
        # separate mechanic and must explicitly restore its alive state.
        return combatant

    was_at_zero = combatant.character.hp == 0

    combatant.character.hp = min(
        effective_max_hp(combatant),
        combatant.character.hp + healing,
    )

    if was_at_zero and combatant.character.hp > 0:
        if has_condition(combatant.conditions, ConditionType.UNCONSCIOUS):
            remove_condition(combatant.conditions, ConditionType.UNCONSCIOUS)
        combatant.death_saves = DeathSaves()

    return combatant


# ---------------------------------------------------------------------------
# Trivial NPC resolution (Lot E) — auto-resolve overwhelming attacks against
# defenseless NPCs without spinning up a CombatState. One attack, one damage
# roll, possibly one death.
# ---------------------------------------------------------------------------


class TrivialResolveResult(BaseModel):
    """Outcome of a trivial NPC resolution (one swing, no rounds)."""

    hit: bool
    damage: int
    target_killed: bool
    description: str


def trivial_resolve(
    attacker: Character,
    target_npc: NPC,
    weapon: Weapon | None = None,
) -> TrivialResolveResult:
    """Auto-resolve an attack against a defenseless NPC. Mutates target_npc.hp in place.

    Assumes the attacker has overwhelming advantage. Rolls one attack and
    one damage. The target is killed if HP reaches 0. Does NOT create or
    mutate any CombatState — that's the entire point.
    """
    str_mod = compute_modifier(attacker.ability_scores.get(Ability.STR))
    attack_bonus = str_mod + attacker.proficiency_bonus

    attack_check = roll_check(f"1d20+{attack_bonus}", target_npc.ac)
    hit = (
        attack_check.outcome != RollOutcome.CRITICAL_FAILURE
        and attack_check.total >= target_npc.ac
    )

    if not hit:
        return TrivialResolveResult(
            hit=False,
            damage=0,
            target_killed=False,
            description=(
                f"{attacker.name} manque {target_npc.name} de peu — "
                "celui-ci s'enfuit en panique."
            ),
        )

    damage_dice = weapon.damage_dice if weapon is not None else "1d4"
    damage_roll = roll(damage_dice)
    damage = max(1, damage_roll.total + str_mod)

    target_npc.hp = max(0, target_npc.hp - damage)
    killed = target_npc.hp <= 0
    if killed:
        target_npc.kill()
        description = (
            f"{attacker.name} frappe {target_npc.name} d'un coup décisif "
            f"({damage} dégâts) — {target_npc.name} s'effondre, mort."
        )
    else:
        description = (
            f"{attacker.name} frappe {target_npc.name} ({damage} dégâts), "
            f"qui chancelle mais tient debout."
        )

    return TrivialResolveResult(
        hit=True,
        damage=damage,
        target_killed=killed,
        description=description,
    )


# ---------------------------------------------------------------------------
# NPC attack resolution — 5e stat-block-driven attacks (task 22)
# ---------------------------------------------------------------------------


def resolve_npc_attack(
    attacker: Combatant,
    defender: Combatant,
    npc_attack: NPCAttack,
    advantage: bool = False,
    disadvantage: bool = False,
    state: "CombatState | None" = None,
    location=None,
) -> AttackResult:
    """Resolve a stat-block-driven NPC attack against a combatant.

    Mirrors :func:`resolve_attack`'s contract (same ``AttackResult``
    shape, condition-based advantage/disadvantage, nat 1 auto-miss, nat
    20 auto-crit, auto-crit on unconscious/paralyzed defenders, doubled
    damage dice on crit) but pulls its numbers from the ``NPCAttack``
    entry on the attacker's :class:`NPCStatBlock` instead of from a PC
    ``Weapon``. The damage modifier is already baked into
    ``NPCAttack.damage_dice`` (e.g. ``"2d6+3"``) so no ability-score
    math is layered on top.

    Mutates ``defender`` HP in place via :func:`apply_damage` (which
    also runs the concentration hook).
    """
    caller_advantage = advantage
    if has_disadvantage_on_attacks(attacker.conditions):
        disadvantage = True
    if grants_advantage_to_attackers(defender.conditions):
        advantage = True
    if imposes_disadvantage_on_attackers(defender.conditions):
        disadvantage = True
    advantage, disadvantage = apply_prone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=str(getattr(npc_attack, "range_type", "melee")).casefold() == "ranged",
        caller_advantage=caller_advantage,
    )
    advantage, disadvantage = apply_zone_attack_rules(
        attacker,
        defender,
        advantage=advantage,
        disadvantage=disadvantage,
        ranged=str(getattr(npc_attack, "range_type", "melee")).casefold() == "ranged",
        location=location,
    )
    if advantage and disadvantage:
        advantage = False
        disadvantage = False

    to_hit = npc_attack.to_hit_bonus
    target_ac = defender.character.ac + zone_cover_ac_bonus(
        defender,
        ranged=str(getattr(npc_attack, "range_type", "melee")).casefold() == "ranged",
        location=location,
    ) + _shield_ac_bonus(defender)
    expr = f"1d20+{to_hit}" if to_hit >= 0 else f"1d20{to_hit}"

    check1 = roll_check(expr, target_ac)
    if advantage or disadvantage:
        check2 = roll_check(expr, target_ac)
        if advantage:
            check = check1 if check1.total >= check2.total else check2
        else:
            check = check1 if check1.total <= check2.total else check2
    else:
        check = check1

    raw_roll = check.rolls[0]
    outcome = check.outcome
    critical = outcome == RollOutcome.CRITICAL_SUCCESS
    _consume_helped(attacker, defender)
    _consume_shield_reaction(attacker, defender)

    if raw_roll == 1:
        hit = False
    elif critical:
        hit = True
    else:
        hit = check.margin >= 0

    # Incapacitated targets are auto-critted only on a successful melee hit.
    if hit and _crit_eligible_helpless(defender) and _in_melee_range(attacker, defender):
        critical = True
        if outcome != RollOutcome.CRITICAL_FAILURE:
            outcome = RollOutcome.CRITICAL_SUCCESS

    damage = 0
    if hit:
        damage_dice = npc_attack.damage_dice
        if critical:
            damage_dice = _double_dice(damage_dice)
        damage_roll = roll(damage_dice)
        damage = max(0, damage_roll.total)

    if damage > 0:
        damage = calculate_effective_damage(defender.character, damage, npc_attack.damage_type, defender.stat_block, raging=defender.raging)
        apply_damage(defender, damage, state=state, critical=critical)
    if not hit and raw_roll != 1:
        _offer_reaction(state, attacker, defender)

    _queue_ready_triggers(state, "attack", attacker, defender)
    return AttackResult(
        attacker=attacker.name,
        defender=defender.name,
        weapon_name=npc_attack.name,
        attack_roll=raw_roll,
        attack_total=check.total,
        ac=target_ac,
        hit=hit,
        critical=critical,
        outcome=outcome,
        damage=damage,
        damage_type=npc_attack.damage_type,
        defender_hp_remaining=defender.character.hp,
    )


# ---------------------------------------------------------------------------
# Action economy helpers (task 23)
# ---------------------------------------------------------------------------


def consume_action(combatant: Combatant) -> None:
    """Spend the combatant's Action slot. Raises if already used."""
    if combatant.action_budget.action_used:
        raise ValueError(
            f"{combatant.name} has already used their Action this turn"
        )
    combatant.action_budget.action_used = True


def consume_bonus_action(combatant: Combatant) -> None:
    """Spend the combatant's Bonus Action slot. Raises if already used."""
    if combatant.action_budget.bonus_action_used:
        raise ValueError(
            f"{combatant.name} has already used their Bonus Action this turn"
        )
    combatant.action_budget.bonus_action_used = True


def consume_movement(combatant: Combatant, feet: int) -> None:
    """Spend ``feet`` from the combatant's movement pool.

    Raises ``ValueError`` if ``feet`` is negative or exceeds the
    remaining pool. Zero is a no-op.
    """
    if feet < 0:
        raise ValueError("Cannot consume negative movement")
    if combatant.action_budget.movement_remaining_feet < feet:
        raise ValueError(
            f"{combatant.name} only has "
            f"{combatant.action_budget.movement_remaining_feet} ft of movement, "
            f"cannot move {feet} ft"
        )
    combatant.action_budget.movement_remaining_feet -= feet


def consume_reaction(combatant: Combatant) -> None:
    """Spend the Reaction until the start of the combatant's next turn."""
    if combatant.action_budget.reaction_used_this_round:
        raise ValueError(
            f"{combatant.name} has already used their Reaction since their last turn began"
        )
    combatant.action_budget.reaction_used_this_round = True


# ---------------------------------------------------------------------------
# Zone movement + opportunity attacks + Disengage (task 24)
# ---------------------------------------------------------------------------


def _get_main_weapon(combatant: Combatant) -> Weapon | None:
    """Return the weapon equipped in the main hand, or ``None``."""
    main_hand = combatant.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
    if isinstance(main_hand, Weapon):
        return main_hand
    return None


def move_combatant_to_zone(
    state: CombatState,
    combatant: Combatant,
    target_zone: str,
    location: "Location",
) -> list[AttackResult]:
    """Move ``combatant`` from its current zone to an adjacent ``target_zone``.

    Validates adjacency via ``location.are_adjacent``, computes the
    movement cost (15 ft per step, doubled on DIFFICULT_TERRAIN zones),
    consumes the movement pool, then — unless the combatant used
    :func:`disengage` this turn — every living hostile in the source
    zone gets one opportunity attack (spends their Reaction, rolls via
    their main weapon or first NPC stat-block attack). The combatant is
    then relocated.

    Returns the list of opportunity attacks triggered (possibly empty).
    Raises ``ValueError`` on illegal moves (non-adjacent, insufficient
    movement, unknown zones, no zones on location, no current zone).
    """
    if not location.has_combat_zones():
        raise ValueError("Location has no combat zones; cannot move by zone")
    if combatant.current_zone is None:
        raise ValueError(f"{combatant.name} has no current zone set")
    if not location.are_adjacent(combatant.current_zone, target_zone):
        raise ValueError(
            f"Zone '{target_zone}' is not adjacent to '{combatant.current_zone}'"
        )

    target_zone_obj = location.get_zone(target_zone)
    assert target_zone_obj is not None  # guaranteed by are_adjacent

    cost = 15
    if target_zone_obj.has_tag(ZoneTag.DIFFICULT_TERRAIN):
        cost *= 2
    consume_movement(combatant, cost)

    source_zone = combatant.current_zone
    ooa_results: list[AttackResult] = []

    if not combatant.action_budget.disengaged_this_turn:
        for enemy in state.combatants:
            if enemy.name == combatant.name or enemy.side == combatant.side:
                continue
            if not enemy.is_alive or enemy.fled:
                continue
            if enemy.current_zone != source_zone:
                continue
            if enemy.action_budget.reaction_used_this_round:
                continue
            # A flying mover passes over grounded foes: no opportunity
            # attack unless the enemy can fly too.
            if combatant.flying and not enemy.flying:
                continue

            try:
                consume_reaction(enemy)
            except ValueError:
                continue

            ooa_result = _resolve_opportunity_attack(enemy, combatant)
            if ooa_result is not None:
                ooa_results.append(ooa_result)
            if not combatant.is_alive:
                # Combatant died mid-move; abort the exit and skip the
                # zone update so the body stays where it fell.
                return ooa_results

    combatant.current_zone = target_zone
    if combatant.is_alive:
        _queue_ready_triggers(state, "enter_zone", combatant)
    return ooa_results


def _resolve_opportunity_attack(
    attacker: Combatant,
    defender: Combatant,
) -> AttackResult | None:
    """Resolve a single OOA using the attacker's best available attack.

    NPCs with a stat block use their first :class:`NPCAttack`. Everyone
    else falls back on their equipped main-hand weapon. Returns ``None``
    if the attacker has no usable attack (silent skip).
    """
    if attacker.stat_block is not None and attacker.stat_block.attacks:
        npc_attack = attacker.stat_block.attacks[0]
        return resolve_npc_attack(attacker, defender, npc_attack)
    weapon = _get_main_weapon(attacker)
    if weapon is None:
        return None
    return resolve_attack(attacker, defender, weapon)


def disengage(combatant: Combatant) -> None:
    """Take the Disengage action: consume the Action slot and flag the turn.

    While ``disengaged_this_turn`` is set, :func:`move_combatant_to_zone`
    skips opportunity attacks from hostile combatants in the source
    zone. The flag is reset at the start of the combatant's next turn
    by :meth:`ActionBudget.reset_for_new_turn`.
    """
    consume_action(combatant)
    combatant.action_budget.disengaged_this_turn = True
