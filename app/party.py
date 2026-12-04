"""VK campaign membership and shared player-character roster."""
from __future__ import annotations

import json
import sqlite3

from app.characters import DB_PATH, get_game_state


def init_party() -> None:
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS campaign_members (
                peer_id INTEGER NOT NULL,
                vk_user_id INTEGER NOT NULL,
                joined_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (peer_id, vk_user_id)
            )
        """)
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_campaign_members_peer ON campaign_members(peer_id)"
        )


def register_member(peer_id: int, vk_user_id: int) -> None:
    """Join a player to the campaign represented by this VK peer/chat."""
    with sqlite3.connect(DB_PATH) as db:
        db.execute(
            "INSERT OR IGNORE INTO campaign_members(peer_id, vk_user_id) VALUES (?, ?)",
            (int(peer_id), int(vk_user_id)),
        )


def get_party(peer_id: int) -> list[dict]:
    """Return active, confirmed characters belonging to campaign members."""
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("""
            SELECT c.id, c.vk_user_id, c.name, c.data
            FROM campaign_members m
            JOIN active_characters a ON a.vk_user_id = m.vk_user_id
            JOIN characters c ON c.id = a.character_id
              AND c.vk_user_id = m.vk_user_id AND c.active = 1
            WHERE m.peer_id = ?
            ORDER BY m.joined_at, c.id
        """, (int(peer_id),)).fetchall()
    party = []
    for character_id, user_id, name, raw_data in rows:
        try:
            data = json.loads(raw_data)
        except (TypeError, json.JSONDecodeError):
            continue
        party.append({"id": character_id, "user_id": user_id, "name": name, "data": data})
    return party


def format_party_context(peer_id: int) -> str:
    """Compact public mechanical roster; excludes raw PDF and private notes."""
    party = get_party(peer_id)
    if not party:
        return "В кампании пока нет персонажей с подтверждёнными листами."
    lines = ["СОСТАВ ПАРТИИ (подтверждённые персонажи игроков):"]
    for member in party:
        data = member["data"]
        fields = data.get("fields") or {}
        state = get_game_state({"data": data})
        hp = state.get("current_hp", data.get("hp") or "не указаны")
        max_hp = state.get("max_hp") or data.get("max_hp")
        if max_hp:
            hp = f"{hp}/{max_hp}"
        ac = data.get("armor_class") or fields.get("text_16wgea") or "не распознана"
        try:
            if int(ac) > 30:
                ac = fields.get("text_16wgea") or "не распознана"
        except (TypeError, ValueError):
            pass
        lines.append(
            f"- {member['name']}: {data.get('race') or 'раса не указана'}, "
            f"{fields.get('text_2qgox_class') or 'класс не распознан'}, "
            f"ур. {data.get('level') or '?'}, HP {hp}, КЗ {ac}."
        )
    lines.append("Учитывай весь состав партии, но решения и действия принимает каждый игрок за своего героя.")
    return "\n".join(lines)
