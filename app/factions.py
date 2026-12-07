"""Faction progress clocks (Stage 10).

A clock is a segmented threat/opportunity tracker per campaign
(``filled / total`` segments). The GM ticks it from the panel (or it can
be read in VK with ``/фракция``); when it fills, the faction's plan comes
to fruition: a journal rumor is recorded and the clock is marked
completed.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from app import characters


def _db_path() -> str:
    return str(characters.DB_PATH)


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(_db_path(), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_factions() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS faction_clocks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id TEXT NOT NULL,
                name TEXT NOT NULL,
                filled INTEGER NOT NULL DEFAULT 0,
                total INTEGER NOT NULL DEFAULT 6,
                note TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_faction_clocks_campaign "
            "ON faction_clocks(campaign_id, id)"
        )


def _row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "campaign_id": str(row["campaign_id"]),
        "name": str(row["name"]),
        "filled": int(row["filled"]),
        "total": int(row["total"]),
        "note": str(row["note"] or ""),
        "status": str(row["status"]),
        "updated_at": str(row["updated_at"] or ""),
    }


def create_clock(campaign_id: str, name: str, *, total: int = 6, note: str = "") -> dict[str, Any]:
    cleaned = str(name or "").strip()[:120]
    if not cleaned:
        raise ValueError("Укажи название фракции/угрозы.")
    total = max(1, min(12, int(total or 6)))
    init_factions()
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO faction_clocks (campaign_id, name, filled, total, note)
               VALUES (?, ?, 0, ?, ?)""",
            (str(campaign_id), cleaned, total, str(note or "")[:300]),
        )
        row = db.execute(
            "SELECT * FROM faction_clocks WHERE id=?", (int(cursor.lastrowid),)
        ).fetchone()
    return _row(row)


def list_clocks(campaign_id: str) -> list[dict[str, Any]]:
    init_factions()
    with connect() as db:
        rows = db.execute(
            "SELECT * FROM faction_clocks WHERE campaign_id=? ORDER BY id",
            (str(campaign_id),),
        ).fetchall()
    return [_row(r) for r in rows]


def _journal_completion(campaign_id: str, clock: dict[str, Any]) -> None:
    """Record a filled clock in the typed journal (best effort)."""
    try:
        with connect() as db:
            tables = {
                r[0] for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "campaign_world_facts" not in tables:
                return
            peer_row = None
            if "realm_vk_campaigns" in tables:
                peer_row = db.execute(
                    "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id=?",
                    (str(campaign_id),),
                ).fetchone()
            peer_id = int(peer_row[0]) if peer_row else None
            if peer_id is None:
                return
            db.execute(
                """INSERT INTO campaign_world_facts (campaign_id, peer_id, category, fact)
                   VALUES (?, ?, 'слух', ?)""",
                (
                    str(campaign_id), peer_id,
                    f"Часы фракции «{clock['name']}» заполнены: её план осуществлён. {clock.get('note') or ''}",
                ),
            )
            db.commit()
    except Exception:
        pass


def adjust_clock(campaign_id: str, clock_id: int, delta: int) -> dict[str, Any]:
    init_factions()
    with connect() as db:
        row = db.execute(
            """SELECT * FROM faction_clocks
               WHERE campaign_id=? AND id=?""",
            (str(campaign_id), int(clock_id)),
        ).fetchone()
        if row is None:
            raise ValueError("Часы фракции не найдены.")
        before = _row(row)
        filled = max(0, min(int(row["total"]), int(row["filled"]) + int(delta)))
        status = "completed" if filled >= int(row["total"]) else "active"
        db.execute(
            """UPDATE faction_clocks
               SET filled=?, status=?, updated_at=CURRENT_TIMESTAMP
               WHERE campaign_id=? AND id=?""",
            (filled, status, str(campaign_id), int(clock_id)),
        )
        updated = db.execute(
            "SELECT * FROM faction_clocks WHERE id=?", (int(clock_id),)
        ).fetchone()
    result = _row(updated)
    if status == "completed" and before["status"] != "completed":
        _journal_completion(str(campaign_id), result)
    return result


def delete_clock(campaign_id: str, clock_id: int) -> bool:
    init_factions()
    with connect() as db:
        cursor = db.execute(
            "DELETE FROM faction_clocks WHERE campaign_id=? AND id=?",
            (str(campaign_id), int(clock_id)),
        )
        return cursor.rowcount > 0


def format_clocks(campaign_id: str) -> str:
    clocks = list_clocks(campaign_id)
    if not clocks:
        return "Часов фракций пока нет. Мастер добавляет их в веб-панели (карточка кампании)."
    lines = ["🕰 Часы фракций:"]
    for clock in clocks:
        bar = "▓" * int(clock["filled"]) + "░" * max(0, int(clock["total"]) - int(clock["filled"]))
        suffix = " — завершено" if clock["status"] == "completed" else ""
        note = f" ({clock['note']})" if clock["note"] else ""
        lines.append(f"- [{clock['id']}] {clock['name']}: {bar} {clock['filled']}/{clock['total']}{suffix}{note}")
    return "\n".join(lines)
