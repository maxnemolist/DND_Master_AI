"""Per-peer turn snapshots for undo («откат») of exploration turns.

A snapshot is a full :mod:`app.campaign_package` dump taken *before* a
master turn runs. Undo restores the latest snapshot for the peer and
consumes it, so repeated undo walks further back. Snapshots are a VK-layer
concept (keyed by peer): the bot process must also drop its cached
``GameSession`` after a restore — ``RealmVKService.undo_last_turn`` does
that; a restore done from the panel process takes effect on the bot's next
session reload.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from app import characters
from app.campaign_package import dump_campaign, restore_snapshot

MAX_SNAPSHOTS_PER_PEER = 10


def _db_path() -> str:
    return str(characters.DB_PATH)


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(_db_path(), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_snapshots() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS turn_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id TEXT NOT NULL,
                peer_id INTEGER NOT NULL,
                vk_user_id INTEGER NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                package_json TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_turn_snapshots_peer "
            "ON turn_snapshots(peer_id, id)"
        )


def campaign_id_for_peer(peer_id: int) -> str | None:
    with connect() as db:
        return characters._campaign_id_for_peer_db(db, int(peer_id))


def create_snapshot(
    peer_id: int,
    vk_user_id: int,
    realm_factory: Callable[[], Any],
    *,
    label: str = "",
) -> int | None:
    """Dump the peer's current campaign into a snapshot row (None if none)."""
    campaign_id = campaign_id_for_peer(peer_id)
    if not campaign_id:
        return None
    package = dump_campaign(
        campaign_id, realm_factory, _db_path(),
        include_history=True, include_characters=True,
    )
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO turn_snapshots
                   (campaign_id, peer_id, vk_user_id, label, package_json)
               VALUES (?, ?, ?, ?, ?)""",
            (
                campaign_id, int(peer_id), int(vk_user_id),
                str(label or "")[:200], json.dumps(package, ensure_ascii=False),
            ),
        )
        snapshot_id = int(cursor.lastrowid)
        # Keep only the newest N snapshots per peer.
        db.execute(
            """DELETE FROM turn_snapshots WHERE peer_id=? AND id NOT IN (
                   SELECT id FROM turn_snapshots WHERE peer_id=?
                   ORDER BY id DESC LIMIT ?
               )""",
            (int(peer_id), int(peer_id), MAX_SNAPSHOTS_PER_PEER),
        )
    return snapshot_id


def list_snapshots(peer_id: int, limit: int = MAX_SNAPSHOTS_PER_PEER) -> list[dict[str, Any]]:
    with connect() as db:
        rows = db.execute(
            """SELECT id, campaign_id, peer_id, vk_user_id, label, created_at
               FROM turn_snapshots WHERE peer_id=? ORDER BY id DESC LIMIT ?""",
            (int(peer_id), int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


def count_snapshots_for_campaign(campaign_id: str) -> int:
    with connect() as db:
        init_snapshots()
        row = db.execute(
            "SELECT COUNT(*) FROM turn_snapshots WHERE campaign_id=?",
            (str(campaign_id),),
        ).fetchone()
    return int(row[0]) if row else 0


def restore_latest_snapshot(
    peer_id: int, realm_factory: Callable[[], Any]
) -> dict[str, Any] | None:
    """Restore and consume the newest snapshot for a peer (None if absent)."""
    with connect() as db:
        row = db.execute(
            """SELECT id, campaign_id, label, package_json, created_at
               FROM turn_snapshots WHERE peer_id=? ORDER BY id DESC LIMIT 1""",
            (int(peer_id),),
        ).fetchone()
        if row is None:
            return None
        snapshot_id = int(row["id"])
        campaign_id = str(row["campaign_id"])
        label = str(row["label"] or "")
        created_at = str(row["created_at"] or "")
        package = json.loads(row["package_json"])
    result = restore_snapshot(package, realm_factory, _db_path())
    with connect() as db:
        db.execute("DELETE FROM turn_snapshots WHERE id=?", (snapshot_id,))
    return {
        "snapshot_id": snapshot_id,
        "campaign_id": campaign_id,
        "label": label,
        "created_at": created_at,
        "vk": result.get("vk", {}),
    }
