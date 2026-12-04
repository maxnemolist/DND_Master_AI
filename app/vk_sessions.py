"""Persistent VK campaign-session lifecycle."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from app.characters import DB_PATH


def init_sessions() -> None:
    with sqlite3.connect(DB_PATH) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS vk_game_sessions (
                peer_id INTEGER PRIMARY KEY,
                is_active INTEGER NOT NULL DEFAULT 0,
                started_by INTEGER,
                started_at TEXT,
                ended_by INTEGER,
                ended_at TEXT
            )
            """
        )


def start_session(peer_id: int, master_user_id: int) -> None:
    init_sessions()
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB_PATH) as db:
        db.execute(
            """
            INSERT INTO vk_game_sessions
                (peer_id, is_active, started_by, started_at, ended_by, ended_at)
            VALUES (?, 1, ?, ?, NULL, NULL)
            ON CONFLICT(peer_id) DO UPDATE SET
                is_active=1,
                started_by=excluded.started_by,
                started_at=excluded.started_at,
                ended_by=NULL,
                ended_at=NULL
            """,
            (int(peer_id), int(master_user_id), now),
        )


def end_session(peer_id: int, master_user_id: int) -> bool:
    init_sessions()
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB_PATH) as db:
        cursor = db.execute(
            """
            UPDATE vk_game_sessions
            SET is_active=0, ended_by=?, ended_at=?
            WHERE peer_id=? AND is_active=1
            """,
            (int(master_user_id), now, int(peer_id)),
        )
        return cursor.rowcount > 0


def is_session_active(peer_id: int) -> bool:
    init_sessions()
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute(
            "SELECT is_active FROM vk_game_sessions WHERE peer_id=?",
            (int(peer_id),),
        ).fetchone()
    return bool(row and row[0])


def session_status(peer_id: int) -> tuple[bool, int | None, str | None]:
    init_sessions()
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute(
            """
            SELECT is_active, started_by, started_at
            FROM vk_game_sessions WHERE peer_id=?
            """,
            (int(peer_id),),
        ).fetchone()
    if not row:
        return False, None, None
    return bool(row[0]), row[1], row[2]
