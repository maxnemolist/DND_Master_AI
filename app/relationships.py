"""Character-NPC relationships and the reputation derived from them.

A relationship is stored per (campaign, character, NPC) in ``campaign.db``
with a single integer score in ``[-100, 100]``. The score is the source of
truth for three derived views:

* a human-readable label / disposition (``hostile`` .. ``allied``),
* the character's overall reputation (mean score over known NPCs),
* the trade price factor used by :mod:`app.economy` (friendly NPCs charge
  less, hostile ones charge more).

Scores are only ever mutated by deterministic game events (completed
purchases, quest completion/failure, explicit VK commands) — never by LLM
narration directly.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from app import characters

MIN_SCORE = -100
MAX_SCORE = 100

# (lower bound, disposition value, Russian label)
_BANDS: tuple[tuple[int, str, str], ...] = (
    (60, "allied", "союзник"),
    (20, "friendly", "дружелюбно"),
    (-19, "neutral", "нейтрально"),
    (-59, "unfriendly", "недоброжелательно"),
    (-100, "hostile", "враждебно"),
)


def connect() -> sqlite3.Connection:
    # Resolve DB_PATH through the characters module so tests patching
    # ``app.characters.DB_PATH`` redirect this store too.
    db = sqlite3.connect(characters.DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_relationships() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS npc_relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id TEXT NOT NULL DEFAULT '',
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                npc_key TEXT NOT NULL,
                npc_name TEXT NOT NULL,
                score INTEGER NOT NULL DEFAULT 0 CHECK(score BETWEEN -100 AND 100),
                event_count INTEGER NOT NULL DEFAULT 0,
                last_reason TEXT NOT NULL DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(campaign_id, character_id, npc_key)
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_npc_relationships_character "
            "ON npc_relationships(campaign_id, character_id, score)"
        )


def _campaign_id(peer_id: int | None) -> str:
    if peer_id is None:
        return ""
    with connect() as db:
        return characters._campaign_id_for_peer_db(db, peer_id) or ""


def _owned_character(vk_user_id: int, character_id: int) -> bool:
    return characters.get_character(vk_user_id, character_id) is not None


def clamp_score(score: int) -> int:
    return max(MIN_SCORE, min(MAX_SCORE, int(score)))


def disposition_for_score(score: int) -> str:
    """Map a relationship score onto the NPCDisposition scale."""
    score = clamp_score(score)
    for lower, disposition, _label in _BANDS:
        if score >= lower:
            return disposition
    return "hostile"


def label_for_score(score: int) -> str:
    score = clamp_score(score)
    for lower, _disposition, label in _BANDS:
        if score >= lower:
            return label
    return "враждебно"


def price_factor_for_score(score: int) -> float:
    """Buy-price multiplier for a relationship score.

    +100 (trusted ally) pays 75% of base, -100 (hostile) pays 125%.
    Score 0 is exactly 1.0 so pre-reputation campaigns keep old prices.
    """
    return round(1.0 - clamp_score(score) * 0.0025, 4)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    score = int(row["score"])
    return {
        "id": int(row["id"]),
        "campaign_id": str(row["campaign_id"] or ""),
        "vk_user_id": int(row["vk_user_id"]),
        "character_id": int(row["character_id"]),
        "npc_name": str(row["npc_name"]),
        "score": score,
        "label": label_for_score(score),
        "disposition": disposition_for_score(score),
        "price_factor": price_factor_for_score(score),
        "event_count": int(row["event_count"]),
        "last_reason": str(row["last_reason"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def get_relationship(
    vk_user_id: int, character_id: int, npc_name: str, peer_id: int | None = None
) -> dict[str, Any] | None:
    """Relationship of one character with one NPC (None if never met)."""
    cleaned = str(npc_name or "").strip()
    if not cleaned or not _owned_character(vk_user_id, character_id):
        return None
    campaign_id = _campaign_id(peer_id)
    with connect() as db:
        row = db.execute(
            """SELECT * FROM npc_relationships
               WHERE campaign_id=? AND character_id=? AND npc_key=?""",
            (campaign_id, character_id, cleaned.casefold()),
        ).fetchone()
    return _row_to_dict(row) if row else None


def get_or_neutral_relationship(
    vk_user_id: int, character_id: int, npc_name: str, peer_id: int | None = None
) -> dict[str, Any]:
    """Relationship dict, defaulting to a neutral 0 score for strangers."""
    existing = get_relationship(vk_user_id, character_id, npc_name, peer_id=peer_id)
    if existing is not None:
        return existing
    return {
        "campaign_id": _campaign_id(peer_id),
        "vk_user_id": int(vk_user_id),
        "character_id": int(character_id),
        "npc_name": str(npc_name or "").strip(),
        "score": 0,
        "label": label_for_score(0),
        "disposition": disposition_for_score(0),
        "price_factor": price_factor_for_score(0),
        "event_count": 0,
        "last_reason": "",
        "updated_at": "",
    }


def adjust_relationship(
    vk_user_id: int,
    character_id: int,
    npc_name: str,
    delta: int,
    *,
    reason: str = "",
    peer_id: int | None = None,
) -> dict[str, Any]:
    """Apply a deterministic delta (clamped to [-100, 100]) and return the row."""
    cleaned = str(npc_name or "").strip()
    if not cleaned:
        raise ValueError("Не указано имя NPC.")
    if not _owned_character(vk_user_id, character_id):
        raise ValueError("Персонаж не найден")
    try:
        delta = int(delta)
    except (TypeError, ValueError) as exc:
        raise ValueError("Изменение отношения должно быть целым числом.") from exc
    delta = max(-200, min(200, delta))
    campaign_id = _campaign_id(peer_id)
    npc_key = cleaned.casefold()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT score FROM npc_relationships
               WHERE campaign_id=? AND character_id=? AND npc_key=?""",
            (campaign_id, character_id, npc_key),
        ).fetchone()
        current = int(row["score"]) if row else 0
        new_score = clamp_score(current + delta)
        db.execute(
            """INSERT INTO npc_relationships
                   (campaign_id, vk_user_id, character_id, npc_key, npc_name,
                    score, event_count, last_reason)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?)
               ON CONFLICT(campaign_id, character_id, npc_key) DO UPDATE SET
                   vk_user_id=excluded.vk_user_id,
                   npc_name=excluded.npc_name,
                   score=excluded.score,
                   event_count=npc_relationships.event_count + 1,
                   last_reason=excluded.last_reason,
                   updated_at=CURRENT_TIMESTAMP""",
            (campaign_id, vk_user_id, character_id, npc_key, cleaned,
             new_score, str(reason or "")[:200]),
        )
        updated = db.execute(
            """SELECT * FROM npc_relationships
               WHERE campaign_id=? AND character_id=? AND npc_key=?""",
            (campaign_id, character_id, npc_key),
        ).fetchone()
    return _row_to_dict(updated)


def set_relationship(
    vk_user_id: int, character_id: int, npc_name: str, score: int,
    *, reason: str = "", peer_id: int | None = None,
) -> dict[str, Any]:
    """Set an absolute score (used by GM panel edits)."""
    try:
        target = clamp_score(int(score))
    except (TypeError, ValueError) as exc:
        raise ValueError("Оценка отношения должна быть целым числом.") from exc
    existing = get_or_neutral_relationship(
        vk_user_id, character_id, npc_name, peer_id=peer_id
    )
    return adjust_relationship(
        vk_user_id, character_id, npc_name, target - int(existing["score"]),
        reason=reason, peer_id=peer_id,
    )


def list_relationships(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> list[dict[str, Any]]:
    """All relationships of a character, warmest first."""
    if not _owned_character(vk_user_id, character_id):
        return []
    campaign_id = _campaign_id(peer_id)
    with connect() as db:
        rows = db.execute(
            """SELECT * FROM npc_relationships
               WHERE campaign_id=? AND character_id=?
               ORDER BY score DESC, npc_name""",
            (campaign_id, character_id),
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_reputation(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> dict[str, Any]:
    """Overall reputation: mean score over every NPC the character knows."""
    relationships = list_relationships(vk_user_id, character_id, peer_id=peer_id)
    if not relationships:
        score = 0
    else:
        score = clamp_score(round(sum(r["score"] for r in relationships) / len(relationships)))
    return {
        "score": score,
        "label": label_for_score(score),
        "disposition": disposition_for_score(score),
        "price_factor": price_factor_for_score(score),
        "known_npcs": len(relationships),
    }


def format_relationships(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> str:
    """VK-friendly rendering for /отношение and /репутация."""
    reputation = get_reputation(vk_user_id, character_id, peer_id=peer_id)
    lines = [
        f"⭐ Репутация: {reputation['score']:+d} ({reputation['label']}); "
        f"торговые цены ×{reputation['price_factor']:.2f}."
    ]
    relationships = list_relationships(vk_user_id, character_id, peer_id=peer_id)
    if not relationships:
        lines.append("Отношений с NPC пока нет — они складываются из торговли, квестов и диалогов.")
        return "\n".join(lines)
    lines.append("Отношения с NPC:")
    for rel in relationships:
        suffix = f" — {rel['last_reason']}" if rel["last_reason"] else ""
        lines.append(
            f"- {rel['npc_name']}: {rel['score']:+d} ({rel['label']}){suffix}"
        )
    return "\n".join(lines)
