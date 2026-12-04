"""Deterministic wallet and trade ledger for VK player characters.

All amounts are integer gold pieces (gp). AI narration never mutates balances.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.characters import DB_PATH, get_character


MAX_BALANCE_GP = 2_147_483_647


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_economy() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS character_wallets (
                character_id INTEGER PRIMARY KEY,
                vk_user_id INTEGER NOT NULL,
                balance_gp INTEGER NOT NULL CHECK(balance_gp >= 0),
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS character_inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
                UNIQUE(character_id, item_name)
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS trade_offers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                npc_name TEXT NOT NULL,
                item_name TEXT NOT NULL,
                price_gp INTEGER NOT NULL CHECK(price_gp > 0),
                status TEXT NOT NULL DEFAULT 'pending',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS trade_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                offer_id INTEGER NOT NULL,
                amount_gp INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )


def _owned_character(vk_user_id: int, character_id: int) -> bool:
    return get_character(vk_user_id, character_id) is not None


def get_balance(vk_user_id: int, character_id: int) -> int | None:
    if not _owned_character(vk_user_id, character_id):
        return None
    with connect() as db:
        row = db.execute(
            "SELECT balance_gp FROM character_wallets WHERE character_id=? AND vk_user_id=?",
            (character_id, vk_user_id),
        ).fetchone()
    return int(row["balance_gp"]) if row else None


def set_balance(vk_user_id: int, character_id: int, balance_gp: int) -> None:
    try:
        balance_gp = int(balance_gp)
    except (TypeError, ValueError) as exc:
        raise ValueError("Баланс должен быть целым числом.") from exc
    if not 0 <= balance_gp <= MAX_BALANCE_GP:
        raise ValueError(f"Баланс должен быть от 0 до {MAX_BALANCE_GP} зм.")
    if not _owned_character(vk_user_id, character_id):
        raise ValueError("Персонаж не найден")
    with connect() as db:
        db.execute(
            """INSERT INTO character_wallets(character_id, vk_user_id, balance_gp)
               VALUES (?, ?, ?)
               ON CONFLICT(character_id) DO UPDATE SET
                 vk_user_id=excluded.vk_user_id,
                 balance_gp=excluded.balance_gp,
                 updated_at=CURRENT_TIMESTAMP""",
            (character_id, vk_user_id, balance_gp),
        )

def get_or_migrate_balance(vk_user_id: int, character_id: int) -> int | None:
    """Read the wallet, importing a pre-wallet gold value once when present."""
    balance = get_balance(vk_user_id, character_id)
    if balance is not None:
        return balance

    character = get_character(vk_user_id, character_id)
    if character is None:
        return None

    try:
        data = json.loads(character[2])
        legacy_gold = (data.get("game_state") or {}).get("gold")
        if legacy_gold is None:
            return None
        legacy_gold = int(legacy_gold)
        if not 0 <= legacy_gold <= MAX_BALANCE_GP:
            return None
    except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
        return None

    # Another command may have initialized the wallet after the first
    # read. INSERT OR IGNORE prevents a legacy migration from overwriting a
    # newer balance set by the player.
    with connect() as db:
        db.execute(
            """INSERT OR IGNORE INTO character_wallets
               (character_id, vk_user_id, balance_gp)
               VALUES (?, ?, ?)""",
            (character_id, vk_user_id, legacy_gold),
        )
        row = db.execute(
            """SELECT balance_gp FROM character_wallets
               WHERE character_id=? AND vk_user_id=?""",
            (character_id, vk_user_id),
        ).fetchone()
    return int(row["balance_gp"]) if row else None


def adjust_balance(
    vk_user_id: int, character_id: int, amount_gp: int
) -> tuple[bool, str]:
    """Atomically add or subtract gold from the single authoritative wallet."""
    if not _owned_character(vk_user_id, character_id):
        return False, "Персонаж не найден."

    get_or_migrate_balance(vk_user_id, character_id)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT balance_gp FROM character_wallets
               WHERE character_id=? AND vk_user_id=?""",
            (character_id, vk_user_id),
        ).fetchone()
        if row is None:
            return False, "Баланс золота ещё не задан. Сначала установи его командой /кошелёк установить СУММА."
        try:
            amount_gp = int(amount_gp)
        except (TypeError, ValueError):
            return False, "Сумма должна быть целым числом."
        new_balance = int(row["balance_gp"]) + amount_gp
        if new_balance < 0:
            return False, "Недостаточно золота."
        if new_balance > MAX_BALANCE_GP:
            return False, f"Баланс не может превышать {MAX_BALANCE_GP} зм."
        db.execute(
            """UPDATE character_wallets
               SET balance_gp=?, updated_at=CURRENT_TIMESTAMP
               WHERE character_id=? AND vk_user_id=?""",
            (new_balance, character_id, vk_user_id),
        )
    return True, f"Золото: {new_balance} зм."


def create_offer(
    vk_user_id: int, character_id: int, npc_name: str,
    item_name: str, price_gp: int
) -> int:
    if not _owned_character(vk_user_id, character_id):
        raise ValueError("Персонаж не найден")
    try:
        price_gp = int(price_gp)
    except (TypeError, ValueError) as exc:
        raise ValueError("Цена должна быть целым числом.") from exc
    if (
        not npc_name.strip()
        or not item_name.strip()
        or not 1 <= price_gp <= MAX_BALANCE_GP
    ):
        raise ValueError(
            f"Нужны NPC, предмет и цена от 1 до {MAX_BALANCE_GP} зм."
        )
    with connect() as db:
        cur = db.execute(
            """INSERT INTO trade_offers
               (vk_user_id, character_id, npc_name, item_name, price_gp)
               VALUES (?, ?, ?, ?, ?)""",
            (vk_user_id, character_id, npc_name.strip(), item_name.strip(), price_gp),
        )
        return int(cur.lastrowid)


def list_offers(vk_user_id: int, character_id: int) -> list[dict[str, Any]]:
    with connect() as db:
        rows = db.execute(
            """SELECT id, npc_name, item_name, price_gp FROM trade_offers
               WHERE vk_user_id=? AND character_id=? AND status='pending'
               ORDER BY id""",
            (vk_user_id, character_id),
        ).fetchall()
    return [dict(row) for row in rows]


def purchase(vk_user_id: int, character_id: int, offer_id: int) -> tuple[bool, str]:
    if not _owned_character(vk_user_id, character_id):
        return False, "Персонаж не найден."
    # Existing characters may still carry their balance in the legacy JSON.
    get_or_migrate_balance(vk_user_id, character_id)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        offer = db.execute(
            """SELECT * FROM trade_offers
               WHERE id=? AND vk_user_id=? AND character_id=? AND status='pending'""",
            (offer_id, vk_user_id, character_id),
        ).fetchone()
        if offer is None:
            return False, "Предложение не найдено или уже закрыто."
        wallet = db.execute(
            """SELECT balance_gp FROM character_wallets
               WHERE character_id=? AND vk_user_id=?""",
            (character_id, vk_user_id),
        ).fetchone()
        if wallet is None:
            return False, "Баланс не задан. Сначала установи его командой /кошелёк установить СУММА."
        balance = int(wallet["balance_gp"])
        price = int(offer["price_gp"])
        if balance < price:
            return False, f"Недостаточно золота: есть {balance} зм, требуется {price} зм."
        db.execute(
            "UPDATE character_wallets SET balance_gp=balance_gp-?, updated_at=CURRENT_TIMESTAMP WHERE character_id=? AND vk_user_id=?",
            (price, character_id, vk_user_id),
        )
        db.execute(
            "INSERT INTO character_inventory(character_id, item_name, quantity) VALUES (?, ?, 1) "
            "ON CONFLICT(character_id, item_name) DO UPDATE SET quantity=quantity+1",
            (character_id, offer["item_name"]),
        )
        db.execute(
            "UPDATE trade_offers SET status='completed' WHERE id=?",
            (offer_id,),
        )
        db.execute(
            """INSERT INTO trade_ledger(vk_user_id, character_id, offer_id, amount_gp, item_name)
               VALUES (?, ?, ?, ?, ?)""",
            (vk_user_id, character_id, offer_id, price, offer["item_name"]),
        )
        new_balance = balance - price
    return True, (
        f"Покупка подтверждена: {offer['item_name']} у {offer['npc_name']}. "
        f"Списано {price} зм. Остаток: {new_balance} зм."
    )


def inventory(vk_user_id: int, character_id: int) -> list[tuple[str, int]]:
    if not _owned_character(vk_user_id, character_id):
        return []
    with connect() as db:
        rows = db.execute(
            "SELECT item_name, quantity FROM character_inventory WHERE character_id=? ORDER BY item_name",
            (character_id,),
        ).fetchall()
    return [(str(r["item_name"]), int(r["quantity"])) for r in rows]
