"""Deterministic session recap («итоги сессии») from campaign records.

Builds a readable chronicle from the typed journal (trade/loot/rumor/
quest facts), quest states, party overlay states and relationship
highlights — no LLM involved, so the text is exactly as trustworthy as the
underlying records. Each recap advances a per-campaign watermark
(last message/fact ids), so consecutive recaps cover new ground only.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app import characters
from app.campaign_memory import JOURNAL_CATEGORIES, normalize_journal_category


def _db_path(db_path: str | None = None) -> str:
    return str(db_path or characters.DB_PATH)


def connect(db_path: str | None = None) -> sqlite3.Connection:
    db = sqlite3.connect(_db_path(db_path), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_recaps(db_path: str | None = None) -> None:
    with connect(db_path) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS session_recaps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id TEXT NOT NULL,
                peer_id INTEGER,
                start_message_id INTEGER NOT NULL DEFAULT 0,
                end_message_id INTEGER NOT NULL DEFAULT 0,
                start_fact_id INTEGER NOT NULL DEFAULT 0,
                end_fact_id INTEGER NOT NULL DEFAULT 0,
                text TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_session_recaps_campaign "
            "ON session_recaps(campaign_id, id)"
        )


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _last_watermarks(db: sqlite3.Connection, campaign_id: str) -> tuple[int, int]:
    if not _table_exists(db, "session_recaps"):
        return 0, 0
    row = db.execute(
        """SELECT end_message_id, end_fact_id FROM session_recaps
           WHERE campaign_id=? ORDER BY id DESC LIMIT 1""",
        (str(campaign_id),),
    ).fetchone()
    if row is None:
        return 0, 0
    return int(row[0] or 0), int(row[1] or 0)


def _party_lines(db: sqlite3.Connection, campaign_id: str) -> list[str]:
    if not _table_exists(db, "campaign_character_states"):
        return []
    rows = db.execute(
        """SELECT s.character_id, s.state_json, c.name
           FROM campaign_character_states s
           LEFT JOIN characters c ON c.id = s.character_id
           WHERE s.campaign_id=? ORDER BY s.character_id""",
        (str(campaign_id),),
    ).fetchall()
    lines: list[str] = []
    for row in rows:
        try:
            state = json.loads(row["state_json"] or "{}")
        except (TypeError, ValueError):
            state = {}
        name = str(row["name"] or f"Персонаж {row['character_id']}")
        bits = []
        if state.get("current_hp") is not None:
            bits.append(f"HP {state.get('current_hp')}/{state.get('max_hp', '?')}")
        if state.get("gold") is not None:
            bits.append(f"{state.get('gold')} зм")
        if state.get("level") is not None:
            bits.append(f"ур. {state.get('level')}")
        if state.get("experience") is not None:
            bits.append(f"опыт {state.get('experience')}")
        lines.append(f"- {name}: {', '.join(bits)}" if bits else f"- {name}")
    return lines


def _relationship_lines(db: sqlite3.Connection, campaign_id: str) -> list[str]:
    if not _table_exists(db, "npc_relationships"):
        return []
    rows = db.execute(
        """SELECT npc_name, score FROM npc_relationships
           WHERE campaign_id=? ORDER BY score DESC LIMIT 6""",
        (str(campaign_id),),
    ).fetchall()
    return [f"- {r['npc_name']}: {int(r['score']):+d}" for r in rows]


def build_recap(
    campaign_id: str,
    *,
    peer_id: int | None = None,
    db_path: str | None = None,
    current_location: str | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Build (and store) the recap since the previous one for a campaign."""
    init_recaps(db_path)
    with connect(db_path) as db:
        start_msg, start_fact = _last_watermarks(db, campaign_id)

        messages: list[sqlite3.Row] = []
        if _table_exists(db, "campaign_messages"):
            messages = db.execute(
                """SELECT id, role, content FROM campaign_messages
                   WHERE campaign_id=? AND id>? ORDER BY id""",
                (str(campaign_id), start_msg),
            ).fetchall()
        end_msg = int(messages[-1]["id"]) if messages else start_msg

        facts: list[sqlite3.Row] = []
        if _table_exists(db, "campaign_world_facts"):
            facts = db.execute(
                """SELECT id, category, fact FROM campaign_world_facts
                   WHERE campaign_id=? AND id>?
                   ORDER BY id LIMIT 200""",
                (str(campaign_id), start_fact),
            ).fetchall()
        end_fact = int(facts[-1]["id"]) if facts else start_fact

        quests: list[sqlite3.Row] = []
        if _table_exists(db, "campaign_quests"):
            quests = db.execute(
                """SELECT title, giver_name, status FROM campaign_quests
                   WHERE campaign_id=? ORDER BY id""",
                (str(campaign_id),),
            ).fetchall()

        party = _party_lines(db, campaign_id)
        relations = _relationship_lines(db, campaign_id)

    lines: list[str] = ["📜 Итоги кампании"]
    if current_location:
        lines.append(f"Текущее место: {current_location}")
    lines.append(
        f"Период: {len(messages)} сообщений, {len(facts)} записей журнала "
        f"(с прошлого итога)."
    )

    grouped: dict[str, list[str]] = {c: [] for c in JOURNAL_CATEGORIES}
    other_facts: list[str] = []
    for fact in facts:
        category = normalize_journal_category(str(fact["category"]))
        text = str(fact["fact"])
        if category in grouped:
            grouped[category].append(text)
        else:
            other_facts.append(text)
    for category in JOURNAL_CATEGORIES:
        entries = grouped[category]
        if entries:
            lines.append(f"\n{category.capitalize()}:")
            lines.extend(f"- {entry}" for entry in entries[-15:])
    if other_facts:
        lines.append("\nПрочее:")
        lines.extend(f"- {entry}" for entry in other_facts[-10:])

    active_quests = [q for q in quests if str(q["status"]) == "active"]
    done_quests = [q for q in quests if str(q["status"]) == "completed"]
    failed_quests = [q for q in quests if str(q["status"]) == "failed"]
    if active_quests:
        lines.append("\nОткрытые задания:")
        for quest in active_quests:
            giver = f" (от {quest['giver_name']})" if quest["giver_name"] else ""
            lines.append(f"- {quest['title']}{giver}")
    if done_quests or failed_quests:
        lines.append(
            f"\nЗадания закрыто: выполнено {len(done_quests)}, провалено {len(failed_quests)}."
        )

    if party:
        lines.append("\nПартия:")
        lines.extend(party)
    if relations:
        lines.append("\nОтношения с NPC:")
        lines.extend(relations)

    master_lines = [str(m["content"]) for m in messages if m["role"] == "assistant"]
    if master_lines:
        excerpt = " ".join(master_lines[-1].split())[:300]
        lines.append(f"\nПоследний ход мастера: {excerpt}")

    if not messages and not facts:
        lines.append("\nНовых событий с прошлого итога не было.")

    text = "\n".join(lines).strip()
    recap_id: int | None = None
    if save:
        with connect(db_path) as db:
            cursor = db.execute(
                """INSERT INTO session_recaps
                       (campaign_id, peer_id, start_message_id, end_message_id,
                        start_fact_id, end_fact_id, text)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(campaign_id), peer_id, start_msg, end_msg,
                    start_fact, end_fact, text,
                ),
            )
            recap_id = int(cursor.lastrowid)
    return {
        "id": recap_id,
        "campaign_id": str(campaign_id),
        "text": text,
        "start_message_id": start_msg,
        "end_message_id": end_msg,
        "messages": len(messages),
        "facts": len(facts),
        "active_quests": len(active_quests),
    }


def list_recaps(campaign_id: str, *, db_path: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
    init_recaps(db_path)
    with connect(db_path) as db:
        rows = db.execute(
            """SELECT id, text, created_at, messages_count FROM (
                   SELECT id, text, created_at,
                          (end_message_id - start_message_id) AS messages_count
                   FROM session_recaps WHERE campaign_id=? ORDER BY id DESC LIMIT ?
               ) ORDER BY id DESC""",
            (str(campaign_id), int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]
