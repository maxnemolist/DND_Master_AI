"""Campaign-scoped verified world facts for the VK adapter.

Legacy peer-scoped rows are preserved and imported into a campaign on first
access. All new facts are stored under the active campaign ID.
"""
from __future__ import annotations

from app.campaign_memory import (
    add_world_fact as _add_campaign_fact,
    delete_world_fact as _delete_campaign_fact,
    get_world_facts as _get_campaign_facts,
)


def init_world_facts() -> None:
    """Initialize legacy and campaign-scoped journal tables without data loss."""
    from app.campaign_memory import _db_path, _ensure_campaign_tables
    import sqlite3

    with sqlite3.connect(_db_path()) as db:
        _ensure_campaign_tables(db)


def add_world_fact(category: str, fact: str, peer_id: int = 0) -> int:
    return _add_campaign_fact(peer_id, category, fact)


def start_new_campaign_facts(peer_id: int) -> None:
    """Compatibility shim: each campaign now has its own independent journal."""
    # Do not advance a peer-wide offset: it would hide facts when returning to
    # a previously played campaign. New campaigns naturally start with no rows.


def get_world_facts(peer_id: int = 0) -> str:
    return _get_campaign_facts(peer_id)


def delete_world_fact(peer_id: int, fact_id: int) -> bool:
    return _delete_campaign_fact(peer_id, fact_id)
