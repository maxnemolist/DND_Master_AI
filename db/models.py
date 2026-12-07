"""SQLAlchemy table models — mirrors world/ domain models."""

from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from db.database import Base


class CampaignRow(Base):
    """Campaigns table."""

    __tablename__ = "campaigns"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(nullable=False)
    player_names: Mapped[list] = mapped_column(JSON, default=list)
    current_location: Mapped[str | None] = mapped_column(String, nullable=True)
    interaction_count: Mapped[int] = mapped_column(default=0)
    combat_state_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Optimistic-lock version for combat_state_json: incremented on every
    # CampaignRepository.update; persist_session passes the version it loaded
    # so a stale writer fails instead of silently overwriting newer combat.
    combat_state_version: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    archived_at: Mapped[datetime | None] = mapped_column(nullable=True)


class NPCRow(Base):
    """NPCs table."""

    __tablename__ = "npcs"
    __table_args__ = (UniqueConstraint("campaign_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    race: Mapped[str] = mapped_column(String, nullable=False)
    char_class: Mapped[str | None] = mapped_column(String, nullable=True)
    level: Mapped[int] = mapped_column(nullable=False)
    ability_scores: Mapped[dict] = mapped_column(JSON, nullable=False)
    hp: Mapped[int] = mapped_column(nullable=False)
    max_hp: Mapped[int] = mapped_column(nullable=False)
    ac: Mapped[int] = mapped_column(nullable=False)
    disposition: Mapped[str] = mapped_column(String, nullable=False)
    is_alive: Mapped[bool] = mapped_column(nullable=False, default=True)
    description: Mapped[str] = mapped_column(String, default="")
    personality: Mapped[str] = mapped_column(String, default="")
    goal: Mapped[str] = mapped_column(String, default="")
    location_name: Mapped[str | None] = mapped_column(String, nullable=True)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    secrets: Mapped[list] = mapped_column(JSON, default=list)
    knowledge: Mapped[list] = mapped_column(JSON, default=list)
    dialogue_history: Mapped[list] = mapped_column(JSON, default=list)
    stat_block_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class LocationRow(Base):
    """Locations table."""

    __tablename__ = "locations"
    __table_args__ = (UniqueConstraint("campaign_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(String, default="")
    arrival_hook: Mapped[str] = mapped_column(String, default="")
    connections: Mapped[list] = mapped_column(JSON, default=list)
    exit_aliases: Mapped[dict] = mapped_column(JSON, default=dict)
    npcs_present: Mapped[list] = mapped_column(JSON, default=list)
    items_available: Mapped[list] = mapped_column(JSON, default=list)
    item_descriptions: Mapped[dict] = mapped_column(JSON, default=dict)
    state_flags: Mapped[dict] = mapped_column(JSON, default=dict)
    unlocked_exits: Mapped[list] = mapped_column(JSON, default=list)
    generated: Mapped[bool] = mapped_column(default=True, nullable=False)
    combat_zones: Mapped[list] = mapped_column(JSON, default=list)
    combat_triggers: Mapped[dict] = mapped_column(JSON, default=dict)
    npc_roles: Mapped[dict] = mapped_column(JSON, default=dict)


class ExchangeRow(Base):
    """Narrative exchanges table (Layer 2 memory)."""

    __tablename__ = "exchanges"
    __table_args__ = (
        Index("ix_exchanges_campaign_interaction", "campaign_id", "interaction_number"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(String, nullable=False)
    interaction_number: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(nullable=False)


class SummaryRow(Base):
    """Compressed summaries table (Layer 3 memory)."""

    __tablename__ = "summaries"
    __table_args__ = (
        Index("ix_summaries_campaign_start", "campaign_id", "start_interaction"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    summary_text: Mapped[str] = mapped_column(String, nullable=False)
    start_interaction: Mapped[int] = mapped_column(nullable=False)
    end_interaction: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(nullable=False)


class GuildConfigRow(Base):
    """Per-guild bot configuration."""

    __tablename__ = "guild_configs"

    guild_id: Mapped[int] = mapped_column(primary_key=True)
    category_name: Mapped[str] = mapped_column(String(100), default="RealmAI Sessions")
    language: Mapped[str] = mapped_column(String(2), default="ru")


class PlayerCharacterRow(Base):
    """Player character ownership — one character per player per campaign."""

    __tablename__ = "player_characters"

    discord_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    character_json: Mapped[str] = mapped_column(Text, nullable=False)
    inventory_json: Mapped[str] = mapped_column(Text, nullable=False)
    spellcaster_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class CampaignChannelRow(Base):
    """Maps a Discord channel to a campaign."""

    __tablename__ = "campaign_channels"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        unique=True,
    )
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    arc_tracker_message_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None,
    )


class StoryArcRow(Base):
    """Story arc for a campaign (1:1 with campaigns)."""

    __tablename__ = "story_arcs"

    campaign_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    arc_json: Mapped[str] = mapped_column(Text, nullable=False)
    current_beat_index: Mapped[int] = mapped_column(Integer, default=0)
    archetype: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    """Denormalized copy of ``StoryArc.archetype`` (also inside ``arc_json``).

    Kept as a real column so the next campaign of a guild can look up the
    previous archetype with a join instead of deserializing every arc.
    Nullable, so ``db.migrations.ensure_schema`` adds it to existing
    databases automatically."""


class HintUsageRow(Base):
    """Per-campaign per-beat /hint usage tracking.

    Resets (row deleted) when the beat advances. Persisted across bot
    restarts so cooldowns survive reconnects.
    """

    __tablename__ = "hint_usage"

    campaign_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    beat_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    level1_uses: Mapped[int] = mapped_column(Integer, default=0)
    level2_used: Mapped[bool] = mapped_column(default=False)
    level3_last_used_turn: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None,
    )
