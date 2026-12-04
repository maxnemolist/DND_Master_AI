"""RealmAI package exports, loaded lazily to keep VK deployments Discord-free."""

from __future__ import annotations

from typing import Any

__all__ = ["GameSession", "GuildConfig", "RealmBot", "run_bot"]


def __getattr__(name: str) -> Any:
    if name == "GameSession":
        from bot.game_session import GameSession
        return GameSession
    if name == "GuildConfig":
        from bot.config import GuildConfig
        return GuildConfig
    if name in {"RealmBot", "run_bot"}:
        from bot.bot import RealmBot, run_bot
        return {"RealmBot": RealmBot, "run_bot": run_bot}[name]
    raise AttributeError(name)
