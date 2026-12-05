"""In-memory game session state for active campaigns."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from engine.character import Character
from engine.combat import CombatState
from engine.inventory import Inventory
from engine.spells import SpellcasterState
from world.campaign import Campaign
from world.location import Location
from world.npc import NPC
from world.story_arc import StoryArc

from ai.client import OllamaClient, OllamaUnavailableError
from ai.interpreter import Interpreter
from ai.narrator import Narrator
from ai.npc_agent import NPCAgent
from ai.npc_generator import NPCGenerator
from bot.story_bible_logger import StoryBibleLogger
if TYPE_CHECKING:
    from memory.indexer import SemanticIndexer
    from memory.semantic import SemanticMemory

if TYPE_CHECKING:
    from bot.combat_turn_manager import TurnManager
    from ai.story_director import StoryDirector

logger = logging.getLogger(__name__)


@dataclass
class GameSession:
    """Live state for one campaign channel.

    Loaded from DB on /start_campaign or /resume.
    Persisted to DB on /save or /end_campaign.
    """

    campaign: Campaign
    creator_id: int = 0
    """Discord user_id of the campaign host. Used for host-only commands
    (e.g. /add_member). Defaults to 0 for legacy/test sessions; live
    sessions always set this from the lobby creator."""
    characters: dict[int, Character] = field(default_factory=dict)
    inventories: dict[int, Inventory] = field(default_factory=dict)
    spellcasters: dict[int, SpellcasterState | None] = field(default_factory=dict)
    combat_state: CombatState | None = None
    combat_turn_manager: "TurnManager | None" = None
    """Live Discord UI orchestrator for the active combat encounter (task 64).

    Set by :class:`bot.cogs.action_handler.ActionHandlerCog` right after
    the pipeline bootstraps a fresh ``combat_state``. Cleared by
    :meth:`bot.combat_turn_manager.TurnManager._finalize` when the
    encounter ends. ``None`` outside of combat.
    """
    current_location: Location | None = None
    npcs: dict[str, NPC] = field(default_factory=dict)
    story_arc: StoryArc | None = None
    character_kits: dict[int, str] = field(default_factory=dict)
    """Kit canonical name per player (e.g. ``"Shadow Blade"``). Captured at
    onboarding and surfaced to the narrator so it can honor the character's
    role in every scene (not just the opening)."""
    character_motivations: dict[int, str] = field(default_factory=dict)
    """Motivation canonical key per player (``"Contract" | "Personal" |
    "Curiosity" | "Conviction"``). Same purpose as ``character_kits`` —
    part of the opening reframer's anti-chosen-one armor."""
    language: str = "ru"

    last_atmosphere: str | None = None
    """Atmosphere served to the last generated location (spec §2.1).

    Read by ``bot.world_navigation.generate_destination`` so the pool never
    serves the same ambiance twice in a row. Seeded from the lobby at launch
    (the starting location already consumed one) and purely in-memory — a
    /resume simply starts the rotation over."""

    # AI services — None if Ollama is unavailable
    ollama_client: OllamaClient | None = None
    narrator: Narrator | None = None
    interpreter: Interpreter | None = None
    npc_agent: NPCAgent | None = None
    npc_generator: NPCGenerator | None = None
    story_director: StoryDirector | None = None
    semantic_memory: SemanticMemory | None = None
    semantic_indexer: SemanticIndexer | None = None

    # Audit log — always created, independent of Ollama availability
    story_bible: StoryBibleLogger | None = None

    # Warnings collected during AI service initialization (e.g. ChromaDB
    # unavailable). Cogs should check this list after session creation and
    # post them to the campaign channel so users know about degraded features.
    ai_warnings: list[str] = field(default_factory=list)

    # Serializes player actions per session: only one pipeline runs at a time.
    action_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    force_next_director_run: bool = False
    """When True, the next ActionPipeline built for this session runs the
    Story Director unconditionally. Set by /story_catch_up and consumed
    exactly once by the next action handler call."""

    memory_context: str | None = None
    vk_context: str = ""
    """Verified VK campaign facts and current character data."""
    vk_history_context: str = ""
    """Recent VK dialogue for continuity; explicitly not current scene state."""
    vk_actor_context: str = ""
    """Character-sheet details supplied to the interpreter without enabling engine auto-rolls."""
    """Rendered memory block (summaries + sliding window [+ lore]) that
    ``narrate.assemble_context`` prepends to the scene snapshot (audit H9).

    Precomputed off the event loop by ``narrate.update_memory_after_turn``
    at the end of each turn, so the read path stays synchronous and
    I/O-free. ``None`` until the first turn completes (e.g. right after
    /resume — the next turn rebuilds it from the persisted exchanges)."""

    memory_summarize_task: "asyncio.Task[None] | None" = None
    """In-flight background summarization (Layer 3 cadence, audit H9c).

    Scheduled fire-and-forget by ``narrate.update_memory_after_turn``
    once enough exchanges have left the sliding window; the reference
    doubles as a re-entrancy guard so only one summarization runs at a
    time per session. Cleared implicitly when a later turn observes the
    task as done."""


def create_ai_services(session: GameSession) -> None:
    """Attempt to initialize AI services on a session.

    Silent failure if Ollama is unreachable — cogs check for None.
    The story bible logger is always created (it does not depend on Ollama).
    """
    # Audit logger is always available, even without an LLM backend.
    session.story_bible = StoryBibleLogger(session.campaign.id)

    try:
        client = OllamaClient()
        # Core AI functions are independent of ChromaDB.
        session.ollama_client = client
        session.narrator = Narrator(client)
        session.interpreter = Interpreter(client)
        session.npc_agent = NPCAgent(client)
        try:
            from ai.story_director import StoryDirector
            from memory.indexer import SemanticIndexer
            from memory.semantic import SemanticMemory

            session.semantic_memory = SemanticMemory()
            session.semantic_indexer = SemanticIndexer(session.semantic_memory)
            session.story_director = StoryDirector(client, session.semantic_memory)
        except Exception:
            logger.warning(
                "Story Director init failed for campaign %s", session.campaign.id,
                exc_info=True,
            )
            session.semantic_memory = None
            session.semantic_indexer = None
            session.story_director = None
            session.ai_warnings.append(
                "⚠️ Семантическая память недоступна — основной игровой движок продолжает работу."
            )
        session.npc_generator = NPCGenerator(client, indexer=session.semantic_indexer)
        logger.info("AI services initialized for campaign %s", session.campaign.id)
    except (OllamaUnavailableError, Exception):
        logger.warning(
            "Ollama unavailable — AI features disabled for campaign %s",
            session.campaign.id,
        )
