"""Campaign-scoped verified world facts for the VK adapter."""
from __future__ import annotations

import sqlite3
from app.characters import DB_PATH


def init_world_facts() -> None:
    """Create the journal and safely migrate older global-journal databases."""
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS world_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                fact TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                peer_id INTEGER
            )
        """)
        columns = {
            row[1] for row in db.execute("PRAGMA table_info(world_facts)").fetchall()
        }
        if "peer_id" not in columns:
            db.execute("ALTER TABLE world_facts ADD COLUMN peer_id INTEGER")
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_world_facts_peer_id ON world_facts(peer_id, id)"
        )


def _claim_legacy_facts(db: sqlite3.Connection, peer_id: int) -> None:
    """Assign pre-migration facts to the first campaign that opens the journal.

    This avoids leaking old global facts into every unrelated VK chat.
    The original rows are preserved; only their campaign owner is filled in.
    """
    has_scoped = db.execute(
        "SELECT 1 FROM world_facts WHERE peer_id = ? LIMIT 1", (peer_id,)
    ).fetchone()
    if not has_scoped:
        has_any_owner = db.execute(
            "SELECT 1 FROM world_facts WHERE peer_id IS NOT NULL LIMIT 1"
        ).fetchone()
        if not has_any_owner:
            db.execute(
                "UPDATE world_facts SET peer_id = ? WHERE peer_id IS NULL",
                (peer_id,),
            )


def add_world_fact(category: str, fact: str, peer_id: int = 0) -> int:
    with sqlite3.connect(DB_PATH) as db:
        cursor = db.execute(
            "INSERT INTO world_facts (category, fact, peer_id) VALUES (?, ?, ?)",
            (category, fact, peer_id),
        )
        return int(cursor.lastrowid)


def start_new_campaign_facts(peer_id: int) -> None:
    """Start a fresh fact scope without deleting the previous campaign journal."""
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
    with sqlite3.connect(DB_PATH) as db:
        _claim_legacy_facts(db, peer_id)
        db.execute("""
            CREATE TABLE IF NOT EXISTS world_fact_offsets (
                peer_id INTEGER PRIMARY KEY,
                first_fact_id INTEGER NOT NULL DEFAULT 0
            )
        """)
        offset = db.execute(
            "SELECT first_fact_id FROM world_fact_offsets WHERE peer_id = ?",
            (peer_id,),
        ).fetchone()
        first_fact_id = int(offset[0]) if offset else 0
        rows = db.execute(
            """SELECT id, category, fact
               FROM world_facts
               WHERE peer_id = ? AND id >= ?
               ORDER BY id""",
            (peer_id, first_fact_id),
        ).fetchall()

    if not rows:
        return "Подтверждённых фактов пока нет."

    return "\\n".join(
        f"[{row[0]}] {row[1]}: {row[2]}" for row in rows
    )


def delete_world_fact(peer_id: int, fact_id: int) -> bool:
    with sqlite3.connect(DB_PATH) as db:
        cursor = db.execute(
            "DELETE FROM world_facts WHERE id = ? AND peer_id = ?",
            (fact_id, peer_id),
        )
        return cursor.rowcount > 0
