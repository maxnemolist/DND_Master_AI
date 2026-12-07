"""Campaign-scoped verified world facts for the VK adapter.

Legacy peer-scoped rows are preserved and imported into a campaign on first
access. All new facts are stored under the active campaign ID.
"""
from __future__ import annotations

from app.characters import DB_PATH
from app.campaign_memory import (
    JOURNAL_CATEGORIES,
    add_journal_entry as _add_journal_entry,
    add_world_fact as _add_campaign_fact,
    delete_world_fact as _delete_campaign_fact,
    format_journal_entries as _format_journal_entries,
    get_world_facts as _get_campaign_facts,
    list_journal_entries as _list_journal_entries,
    normalize_journal_category,
)


def init_world_facts() -> None:
    """Initialize legacy and campaign-scoped journal tables without data loss."""
    from app.campaign_memory import _ensure_campaign_tables
    import sqlite3

    with sqlite3.connect(DB_PATH) as db:
        _ensure_campaign_tables(db)


def add_world_fact(category: str, fact: str, peer_id: int = 0) -> int:
    return _add_campaign_fact(peer_id, category, fact, DB_PATH)


def start_new_campaign_facts(peer_id: int) -> None:
    """Compatibility shim: each campaign now has its own independent journal."""
    # Legacy compatibility for callers that still use peer-scoped campaigns.
    # The campaign-aware VK flow no longer calls this function: it creates a
    # new campaign ID, which naturally starts with an empty facts journal.
    import sqlite3

    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS world_fact_offsets (
                peer_id INTEGER PRIMARY KEY,
                first_fact_id INTEGER NOT NULL DEFAULT 0
            )
        """)
        db.execute(
            "INSERT OR REPLACE INTO world_fact_offsets(peer_id, first_fact_id) "
            "SELECT ?, COALESCE(MAX(id), 0) + 1 FROM world_facts WHERE peer_id = ?",
            (peer_id, peer_id),
        )


def get_world_facts(peer_id: int = 0) -> str:
    return _get_campaign_facts(peer_id, DB_PATH)


def delete_world_fact(peer_id: int, fact_id: int) -> bool:
    return _delete_campaign_fact(peer_id, fact_id, DB_PATH)


def add_journal_entry(peer_id: int, category: str, text: str) -> int:
    return _add_journal_entry(peer_id, category, text, DB_PATH)


def list_journal_entries(peer_id: int, category: str | None = None, limit: int = 50) -> list[dict]:
    return _list_journal_entries(peer_id, category, DB_PATH, limit)


def format_journal_entries(peer_id: int, category: str | None = None, limit: int = 50) -> str:
    return _format_journal_entries(peer_id, category, DB_PATH, limit)
