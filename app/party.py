"""VK campaign membership and shared player-character roster."""
from __future__ import annotations

import json
import sqlite3

from app.characters import DB_PATH, get_game_state, get_active_character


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
    """Return each member's character and state for this specific campaign."""
    with sqlite3.connect(DB_PATH) as db:
        members = db.execute(
            """SELECT vk_user_id FROM campaign_members
               WHERE peer_id = ? ORDER BY joined_at, vk_user_id""",
            (int(peer_id),),
        ).fetchall()

    party = []
    seen_users = set()
    for (user_id,) in members:
        user_id = int(user_id)
        if user_id in seen_users:
            continue
        seen_users.add(user_id)
        character = get_active_character(user_id, peer_id=int(peer_id))
        if character is None:
            continue
        party.append({
            "id": int(character["id"]),
            "user_id": user_id,
            "name": character["name"],
            "data": character["data"],
            "peer_id": int(peer_id),
        })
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
        current_hp = state.get("current_hp")
        max_hp = state.get("max_hp") or data.get("max_hp")
        if current_hp is not None and max_hp:
            hp = f"{current_hp}/{max_hp}"
        else:
            hp = data.get("hp") or "не указаны"
        ac = data.get("armor_class") or "не распознана"
        lines.append(
            f"- {member['name']}: {data.get('race') or 'раса не указана'}, "
            f"{data.get('class') or fields.get('text_2qgox_class') or 'класс не распознан'}, "
            f"ур. {data.get('level') or '?'}, HP {hp}, КЗ {ac}."
        )
    lines.append("Учитывай весь состав партии, но решения и действия принимает каждый игрок за своего героя.")
    return "\n".join(lines)
