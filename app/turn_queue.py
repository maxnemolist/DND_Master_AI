"""Persistent outbox for VK master turns lost to model outages.

A turn is enqueued before the model is called and removed only after its
answer has been produced and sent. If the provider is unavailable, the
entry stays queued (in FIFO order per player/peer) and can be replayed
with ``/мастер очередь`` — the player's text and its history row are not
lost or duplicated.
"""
from __future__ import annotations

import sqlite3

MAX_TURN_CHARS = 4000


def _db_path() -> str:
    from app.characters import DB_PATH

    return str(DB_PATH)


def _ensure(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS pending_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            text TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS ix_pending_turns_peer_user_id "
        "ON pending_turns(peer_id, user_id, id)"
    )


def enqueue_turn(peer_id: int, user_id: int, text: str) -> int:
    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("Текст хода не может быть пустым.")
    with sqlite3.connect(_db_path()) as db:
        _ensure(db)
        cursor = db.execute(
            "INSERT INTO pending_turns(peer_id, user_id, text) VALUES (?, ?, ?)",
            (int(peer_id), int(user_id), cleaned[:MAX_TURN_CHARS]),
        )
        return int(cursor.lastrowid)


def list_turns(peer_id: int, user_id: int) -> list[dict]:
    with sqlite3.connect(_db_path()) as db:
        _ensure(db)
        rows = db.execute(
            """SELECT id, peer_id, user_id, text, attempts, last_error, created_at
               FROM pending_turns WHERE peer_id = ? AND user_id = ? ORDER BY id""",
            (int(peer_id), int(user_id)),
        ).fetchall()
    return [
        {
            "id": row[0], "peer_id": row[1], "user_id": row[2], "text": row[3],
            "attempts": row[4], "last_error": row[5], "created_at": row[6],
        }
        for row in rows
    ]


def oldest_turn(peer_id: int, user_id: int) -> dict | None:
    turns = list_turns(peer_id, user_id)
    return turns[0] if turns else None


def queue_position(turn_id: int, peer_id: int, user_id: int) -> int:
    for index, entry in enumerate(list_turns(peer_id, user_id), start=1):
        if entry["id"] == int(turn_id):
            return index
    return 0


def clear_turns_for_peer(peer_id: int, user_id: int | None = None) -> int:
    """Drop queued turns (used by undo so a rewound action cannot replay)."""
    with sqlite3.connect(_db_path()) as db:
        _ensure(db)
        if user_id is None:
            cursor = db.execute(
                "DELETE FROM pending_turns WHERE peer_id=?", (int(peer_id),)
            )
        else:
            cursor = db.execute(
                "DELETE FROM pending_turns WHERE peer_id=? AND user_id=?",
                (int(peer_id), int(user_id)),
            )
        return int(cursor.rowcount or 0)


def normalize_turn_text(text: str) -> str:
    """Canonical form for duplicate detection (case/space/punctuation)."""
    cleaned = " ".join(str(text or "").casefold().split()).strip(" .!?…")
    return cleaned


def find_duplicate_turn(peer_id: int, user_id: int, text: str) -> dict | None:
    """Return a still-queued turn with the same normalized text, if any.

    Players re-send the same action while a slow model is still working;
    without this, both copies eventually replay and the bot answers twice.
    """
    wanted = normalize_turn_text(text)
    if not wanted:
        return None
    for entry in list_turns(peer_id, user_id):
        if normalize_turn_text(entry["text"]) == wanted:
            return entry
    return None


def complete_turn(turn_id: int) -> bool:
    with sqlite3.connect(_db_path()) as db:
        _ensure(db)
        cursor = db.execute("DELETE FROM pending_turns WHERE id = ?", (int(turn_id),))
        return cursor.rowcount > 0


def record_failure(turn_id: int, error: str) -> int:
    with sqlite3.connect(_db_path()) as db:
        _ensure(db)
        db.execute(
            "UPDATE pending_turns SET attempts = attempts + 1, last_error = ? WHERE id = ?",
            (str(error or "")[:300], int(turn_id)),
        )
        row = db.execute(
            "SELECT attempts FROM pending_turns WHERE id = ?", (int(turn_id),)
        ).fetchone()
        return int(row[0]) if row else 0
