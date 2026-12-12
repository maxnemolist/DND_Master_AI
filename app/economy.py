"""Deterministic wallet and trade ledger for VK player characters.

Wallets are denominated in gold pieces (gp) with a copper remainder:
the authoritative unit pair is ``gold`` whole pieces plus ``gold_cp``
(0-99 copper). Offer prices are authoritative in copper (``price_cp``;
1 gp = 100 cp, 1 silver = 10 cp) so cheap goods (a herb bundle at
3 медяка) do not round up to a whole gold piece. The legacy ``*_gp``
columns are kept for compatibility and derived from the cp amounts.
AI narration never mutates balances.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from app import characters
from app.characters import DB_PATH, get_character


MAX_BALANCE_GP = 2_147_483_647
CP_PER_GP = 100
CP_PER_SP = 10


def format_money_cp(amount_cp: int) -> str:
    """Player-facing money amount: ``300``→«3 зм», ``3``→«3 медяка»."""
    total = max(0, int(amount_cp))
    gp, rem = divmod(total, CP_PER_GP)
    sp, cp = divmod(rem, CP_PER_SP)
    parts: list[str] = []
    if gp:
        parts.append(f"{gp} зм")
    if sp:
        parts.append(f"{sp} см")
    if cp:
        word = "медняк" if cp == 1 or cp % 10 == 1 and cp % 100 != 11 else (
            "медняка" if 2 <= cp % 10 <= 4 and not 12 <= cp % 100 <= 14 else "медняков"
        )
        parts.append(f"{cp} {word}")
    return " ".join(parts) if parts else "0 медяков"


def _price_factor(
    reputation_score: int, purchases: int, supply_factor: float,
) -> float:
    from app.relationships import price_factor_for_score

    reputation_factor = price_factor_for_score(reputation_score)
    scarcity_factor = 1.0 + min(SCARCITY_CAP, max(0, int(purchases)) * SCARCITY_PER_PURCHASE)
    try:
        supply = float(supply_factor)
    except (TypeError, ValueError):
        supply = 1.0
    supply = max(0.1, min(5.0, supply))
    factor = reputation_factor * scarcity_factor * supply
    return max(PRICE_FACTOR_MIN, min(PRICE_FACTOR_MAX, factor))


def compute_dynamic_price_cp(
    base_price_cp: int,
    *,
    reputation_score: int = 0,
    purchases: int = 0,
    supply_factor: float = 1.0,
) -> tuple[int, float]:
    """Dynamic price in copper (same factors as the gp variant)."""
    base = max(1, int(base_price_cp))
    factor = _price_factor(reputation_score, purchases, supply_factor)
    price = max(1, int(base * factor + 0.5))
    return price, round(factor, 4)


def _gp_from_cp(price_cp: int) -> int:
    """Legacy whole-gp column derived from copper (round half up, min 1)."""
    return max(1, (int(price_cp) + CP_PER_GP // 2) // CP_PER_GP)

# Dynamic pricing (Stage 5): each previous purchase of the same item by this
# character in this scope raises its price by 5% (demand), capped at +50%.
SCARCITY_PER_PURCHASE = 0.05
SCARCITY_CAP = 0.50
PRICE_FACTOR_MIN = 0.50
PRICE_FACTOR_MAX = 2.50


def compute_dynamic_price(
    base_price_gp: int,
    *,
    reputation_score: int = 0,
    purchases: int = 0,
    supply_factor: float = 1.0,
) -> tuple[int, float]:
    """Effective price and combined factor for a base price.

    Pure and deterministic: friendly NPCs (positive relationship score)
    discount, hostile ones surcharge, and repeated purchases of the same
    item push the price up through scarcity. Score/purchases of 0 and an
    even supply reproduce the legacy price exactly.
    """
    base = max(1, int(base_price_gp))
    factor = _price_factor(reputation_score, purchases, supply_factor)
    # Round half up (not banker's rounding) for player-facing prices.
    price = max(1, int(base * factor + 0.5))
    return price, round(factor, 4)


def _relationship_score(
    vk_user_id: int, character_id: int, npc_name: str, peer_id: int | None
) -> int:
    """Best-effort relationship score; missing tables/rows mean neutral 0."""
    try:
        from app.relationships import get_or_neutral_relationship, init_relationships

        init_relationships()
        rel = get_or_neutral_relationship(vk_user_id, character_id, npc_name, peer_id=peer_id)
        return int(rel["score"])
    except Exception:
        return 0


def _purchase_count(
    vk_user_id: int, character_id: int, item_name: str, campaign_id: str | None
) -> int:
    with connect() as db:
        row = db.execute(
            """SELECT COUNT(*) FROM trade_ledger
               WHERE vk_user_id=? AND character_id=? AND item_name=?
                 AND (campaign_id IS ? OR (campaign_id='' AND ? IS NULL))""",
            (vk_user_id, character_id, item_name, campaign_id, campaign_id),
        ).fetchone()
    return int(row[0]) if row else 0


def _record_purchase_reputation(
    vk_user_id: int, character_id: int, npc_name: str, peer_id: int | None
) -> None:
    """Gradually warm relations with a merchant after a completed purchase."""
    try:
        from app.relationships import adjust_relationship, init_relationships

        init_relationships()
        adjust_relationship(
            vk_user_id, character_id, npc_name, 2,
            reason="успешная торговля", peer_id=peer_id,
        )
    except Exception:
        pass  # reputation must never break a completed purchase


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def _add_column_if_missing(db: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_economy() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS character_wallets (
                character_id INTEGER PRIMARY KEY,
                vk_user_id INTEGER NOT NULL,
                balance_gp INTEGER NOT NULL CHECK(balance_gp >= 0),
                balance_cp INTEGER NOT NULL DEFAULT 0 CHECK(balance_cp >= 0),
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
                price_cp INTEGER,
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
                amount_cp INTEGER,
                item_name TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        # Dynamic pricing (Stage 5): offers keep their base price and the
        # effective ``price_gp`` is recomputed from NPC reputation and how
        # often this character already bought the same item.
        _add_column_if_missing(db, "character_wallets", "balance_cp", "INTEGER NOT NULL DEFAULT 0")
        offer_columns = {
            row[1] for row in db.execute("PRAGMA table_info(trade_offers)").fetchall()
        }
        if "base_price_gp" not in offer_columns:
            db.execute("ALTER TABLE trade_offers ADD COLUMN base_price_gp INTEGER")
        db.execute(
            "UPDATE trade_offers SET base_price_gp=price_gp WHERE base_price_gp IS NULL"
        )
        # Copper pricing: cp columns backfilled from the legacy gp amounts.
        if "price_cp" not in offer_columns:
            db.execute("ALTER TABLE trade_offers ADD COLUMN price_cp INTEGER")
        if "base_price_cp" not in offer_columns:
            db.execute("ALTER TABLE trade_offers ADD COLUMN base_price_cp INTEGER")
        db.execute(
            "UPDATE trade_offers SET base_price_cp=base_price_gp*100 WHERE base_price_cp IS NULL"
        )
        db.execute(
            "UPDATE trade_offers SET price_cp=price_gp*100 WHERE price_cp IS NULL"
        )
        ledger_columns = {
            row[1] for row in db.execute("PRAGMA table_info(trade_ledger)").fetchall()
        }
        if "amount_cp" not in ledger_columns:
            db.execute("ALTER TABLE trade_ledger ADD COLUMN amount_cp INTEGER")
        db.execute(
            "UPDATE trade_ledger SET amount_cp=amount_gp*100 WHERE amount_cp IS NULL"
        )
        for table in ("trade_offers", "trade_ledger"):
            columns = {
                row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "campaign_id" not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN campaign_id TEXT")
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_trade_offers_campaign_character "
            "ON trade_offers(campaign_id, vk_user_id, character_id, status)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_trade_ledger_campaign_character "
            "ON trade_ledger(campaign_id, vk_user_id, character_id)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_character_inventory_character "
            "ON character_inventory(character_id)"
        )


def _campaign_id(peer_id: int | None) -> str | None:
    if peer_id is None:
        return None
    with connect() as db:
        return characters._campaign_id_for_peer_db(db, peer_id)


def _owned_character(vk_user_id: int, character_id: int) -> bool:
    return get_character(vk_user_id, character_id) is not None


def get_balance(vk_user_id: int, character_id: int, peer_id: int | None = None) -> int | None:
    if not _owned_character(vk_user_id, character_id):
        return None
    campaign_id = _campaign_id(peer_id)
    if campaign_id:
        state = characters.get_campaign_character_state(peer_id, vk_user_id, character_id)
        if state is None or state.get("gold") is None:
            return None
        return int(state["gold"])
    # Как и в get_balance_cp: таблицу кошельков создаёт тот, кто первым
    # к ней обратился, иначе запрос падает с «no such table».
    init_economy()
    with connect() as db:
        row = db.execute(
            "SELECT balance_gp FROM character_wallets WHERE character_id=? AND vk_user_id=?",
            (character_id, vk_user_id),
        ).fetchone()
    return int(row["balance_gp"]) if row else None


def _state_total_cp(state: dict[str, Any]) -> int:
    return max(0, int(state.get("gold") or 0)) * CP_PER_GP + max(0, int(state.get("gold_cp") or 0))


def get_balance_cp(
    vk_user_id: int, character_id: int, peer_id: int | None = None,
) -> int | None:
    """Total wallet value in copper (whole gold ``get_balance`` ×100 + remainder)."""
    if not _owned_character(vk_user_id, character_id):
        return None
    if _campaign_id(peer_id):
        state = characters.get_campaign_character_state(peer_id, vk_user_id, character_id)
        if state is None or state.get("gold") is None:
            return None
        return _state_total_cp(state)
    init_economy()
    with connect() as db:
        row = db.execute(
            "SELECT balance_gp, balance_cp FROM character_wallets WHERE character_id=? AND vk_user_id=?",
            (character_id, vk_user_id),
        ).fetchone()
    if row is None:
        return None
    return int(row["balance_gp"]) * CP_PER_GP + int(row["balance_cp"] or 0)


def set_balance(vk_user_id: int, character_id: int, balance_gp: int, peer_id: int | None = None) -> None:
    try:
        balance_gp = int(balance_gp)
    except (TypeError, ValueError) as exc:
        raise ValueError("Баланс должен быть целым числом.") from exc
    if not 0 <= balance_gp <= MAX_BALANCE_GP:
        raise ValueError(f"Баланс должен быть от 0 до {MAX_BALANCE_GP} зм.")
    if not _owned_character(vk_user_id, character_id):
        raise ValueError("Персонаж не найден")
    if _campaign_id(peer_id):
        ok, result = characters.update_campaign_character_state(
            peer_id, vk_user_id, character_id,
            lambda state: state.update({"gold": balance_gp, "gold_cp": 0}),
        )
        if not ok:
            raise ValueError(result)
        return
    init_economy()
    with connect() as db:
        db.execute(
            """INSERT INTO character_wallets(character_id, vk_user_id, balance_gp, balance_cp)
               VALUES (?, ?, ?, 0)
               ON CONFLICT(character_id) DO UPDATE SET
                 vk_user_id=excluded.vk_user_id,
                 balance_gp=excluded.balance_gp,
                 balance_cp=0,
                 updated_at=CURRENT_TIMESTAMP""",
            (character_id, vk_user_id, balance_gp),
        )

def get_or_migrate_balance(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> int | None:
    """Read the campaign wallet, importing the legacy value into that campaign once."""
    balance = get_balance(vk_user_id, character_id, peer_id=peer_id)
    if balance is not None:
        return balance
    if _campaign_id(peer_id):
        # The campaign-state loader imports the old wallet when it first
        # materializes this character in a campaign.
        state = characters.get_campaign_character_state(peer_id, vk_user_id, character_id)
        return int(state["gold"]) if state and state.get("gold") is not None else None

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
    vk_user_id: int, character_id: int, amount_gp: int,
    peer_id: int | None = None,
) -> tuple[bool, str]:
    """Atomically add or subtract gold from the single authoritative wallet."""
    if not _owned_character(vk_user_id, character_id):
        return False, "Персонаж не найден."

    if _campaign_id(peer_id):
        try:
            amount_gp = int(amount_gp)
        except (TypeError, ValueError):
            return False, "Сумма должна быть целым числом."
        def mutate(state):
            if state.get("gold") is None:
                raise ValueError("Баланс золота ещё не задан.")
            new_total_cp = _state_total_cp(state) + amount_gp * CP_PER_GP
            if new_total_cp < 0:
                raise ValueError("Недостаточно золота.")
            if new_total_cp // CP_PER_GP > MAX_BALANCE_GP:
                raise ValueError(f"Баланс не может превышать {MAX_BALANCE_GP} зм.")
            state["gold"], state["gold_cp"] = divmod(new_total_cp, CP_PER_GP)
        try:
            ok, state = characters.update_campaign_character_state(
                peer_id, vk_user_id, character_id, mutate
            )
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, state
        return True, f"Золото: {format_money_cp(_state_total_cp(state))}."

    init_economy()
    get_or_migrate_balance(vk_user_id, character_id)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT balance_gp, balance_cp FROM character_wallets
               WHERE character_id=? AND vk_user_id=?""",
            (character_id, vk_user_id),
        ).fetchone()
        if row is None:
            return False, "Баланс золота ещё не задан. Сначала установи его командой /кошелёк установить СУММА."
        try:
            amount_gp = int(amount_gp)
        except (TypeError, ValueError):
            return False, "Сумма должна быть целым числом."
        new_total_cp = (
            int(row["balance_gp"]) * CP_PER_GP + int(row["balance_cp"] or 0)
            + amount_gp * CP_PER_GP
        )
        if new_total_cp < 0:
            return False, "Недостаточно золота."
        if new_total_cp // CP_PER_GP > MAX_BALANCE_GP:
            return False, f"Баланс не может превышать {MAX_BALANCE_GP} зм."
        new_gold, new_cp = divmod(new_total_cp, CP_PER_GP)
        db.execute(
            """UPDATE character_wallets
               SET balance_gp=?, balance_cp=?, updated_at=CURRENT_TIMESTAMP
               WHERE character_id=? AND vk_user_id=?""",
            (new_gold, new_cp, character_id, vk_user_id),
        )
    return True, f"Золото: {format_money_cp(new_total_cp)}."


def create_offer(
    vk_user_id: int, character_id: int, npc_name: str,
    item_name: str, price_gp: int = 1, peer_id: int | None = None,
    price_cp: int | None = None,
) -> int:
    """Create (or reuse) the pending offer of ``npc_name`` for one item.

    ``price_cp`` wins over ``price_gp`` when given (cheap goods priced
    in copper); the incoming price is the BASE price and the stored
    price is the dynamic (reputation + scarcity) one. Re-creating an
    already pending offer for the same npc+item+character returns the
    existing offer id instead of spawning a duplicate (the 2026-12-08
    herbs incident produced five pending copies per character).
    """
    init_economy()
    if not _owned_character(vk_user_id, character_id):
        raise ValueError("Персонаж не найден")
    if price_cp is not None:
        try:
            base_cp = int(price_cp)
        except (TypeError, ValueError) as exc:
            raise ValueError("Цена должна быть целым числом.") from exc
    else:
        try:
            base_cp = int(price_gp) * CP_PER_GP
        except (TypeError, ValueError) as exc:
            raise ValueError("Цена должна быть целым числом.") from exc
    if (
        not npc_name.strip()
        or not item_name.strip()
        or not 1 <= base_cp <= MAX_BALANCE_GP * CP_PER_GP
    ):
        raise ValueError(
            f"Нужны NPC, предмет и цена от 1 медяка до {MAX_BALANCE_GP} зм."
        )
    campaign_id = _campaign_id(peer_id)
    npc_clean = npc_name.strip()
    item_clean = item_name.strip()
    with connect() as db:
        if campaign_id:
            rows = db.execute(
                """SELECT id, npc_name, item_name FROM trade_offers
                   WHERE vk_user_id=? AND character_id=? AND campaign_id=? AND status='pending'""",
                (vk_user_id, character_id, campaign_id),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT id, npc_name, item_name FROM trade_offers
                   WHERE vk_user_id=? AND character_id=? AND campaign_id IS NULL AND status='pending'""",
                (vk_user_id, character_id),
            ).fetchall()
        for row in rows:
            if (
                str(row["npc_name"]).strip().casefold() == npc_clean.casefold()
                and str(row["item_name"]).strip().casefold() == item_clean.casefold()
            ):
                return int(row["id"])
    score = _relationship_score(vk_user_id, character_id, npc_clean, peer_id)
    purchases = _purchase_count(vk_user_id, character_id, item_clean, campaign_id)
    effective_cp, _factor = compute_dynamic_price_cp(
        base_cp, reputation_score=score, purchases=purchases
    )
    with connect() as db:
        cur = db.execute(
            """INSERT INTO trade_offers
               (vk_user_id, character_id, npc_name, item_name, price_gp, price_cp,
                base_price_gp, base_price_cp, campaign_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                vk_user_id, character_id, npc_clean, item_clean,
                _gp_from_cp(effective_cp), effective_cp,
                base_cp // CP_PER_GP, base_cp, campaign_id,
            ),
        )
        return int(cur.lastrowid)


# Baseline travelling-merchant stock, created on demand so /торговля список
# never dead-ends on "нет предложений" in campaigns where the DM has not
# issued any offers yet. Prices follow the PHB-ish basics; the potion is
# deliberately unaffordable at starting gold (reward/loot still matters).
DEFAULT_TRADE_OFFERS = (
    ("Торговец", "Факел", 1),
    ("Торговец", "Масло (фляга)", 2),
    ("Торговец", "Зелье лечения", 50),
)


def ensure_default_offers(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> list[dict[str, Any]]:
    """Create missing baseline offers for this character/campaign, then list."""
    existing = {
        (str(offer["npc_name"]).strip().casefold(), str(offer["item_name"]).strip().casefold())
        for offer in list_offers(vk_user_id, character_id, peer_id=peer_id)
    }
    for npc_name, item_name, price_gp in DEFAULT_TRADE_OFFERS:
        if (npc_name.casefold(), item_name.casefold()) not in existing:
            try:
                create_offer(vk_user_id, character_id, npc_name, item_name, price_gp, peer_id=peer_id)
            except ValueError:
                continue
    return list_offers(vk_user_id, character_id, peer_id=peer_id)


# ---------------------------------------------------------------------------
# Quoted-price extraction from NPC dialogue
# ---------------------------------------------------------------------------

_RU_NUMBER_WORDS = {
    "ноль": 0, "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "пятнадцать": 15, "двадцать": 20,
}
_PRICE_RE = re.compile(
    r"\b(?:по|за)\s+(?P<num>\d+|" + "|".join(sorted(_RU_NUMBER_WORDS, key=len, reverse=True)) + r")"
    r"\s+(?P<unit>мед\w*|серебр\w*|золот\w*)\b",
    re.IGNORECASE,
)
_SPEAKER_RE = re.compile(r"^\s*([А-ЯЁA-Za-z][\w\- ]{1,30}?):\s*[«\"“]?")
_LEADING_PRICE_FILLER = {
    "продам", "продаю", "есть", "имеются", "имею", "вот", "держи",
    "возьми", "у", "меня", "вам", "тебе", "цена", "стоит", "стоят",
    "конечно", "сейчас", "только", "этот", "эта",
}


def extract_quoted_offers(answer: str) -> list[dict[str, Any]]:
    """Prices quoted in NPC dialogue, e.g. «подорожник и зверобой по три медяка».

    Returns ``[{npc_name, item_name, price_cp}]`` with copper prices so
    a herb bundle quoted at 3 медяка becomes a 3-cp offer instead of
    rounding up to a whole gold piece. Only explicit «по/за N
    медяков/серебра/золотых» price phrases are extracted.
    """
    text = str(answer or "")
    speaker_match = _SPEAKER_RE.search(text)
    npc_name = speaker_match.group(1).strip() if speaker_match else "Торговец"
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        for match in _PRICE_RE.finditer(sentence):
            raw_num = match.group("num").casefold()
            amount = int(raw_num) if raw_num.isdigit() else _RU_NUMBER_WORDS.get(raw_num)
            if not amount:
                continue
            unit = match.group("unit").casefold()
            multiplier = (
                CP_PER_GP if unit.startswith("золот")
                else CP_PER_SP if unit.startswith("серебр")
                else 1
            )
            head = sentence[: match.start()]
            head = head.split("—")[-1]
            if "«" in head:
                head = head.rsplit("«", 1)[-1]
            head = _SPEAKER_RE.sub("", head).strip(" ,:")
            words = head.split()
            while words and words[0].casefold().strip(",") in _LEADING_PRICE_FILLER:
                words.pop(0)
            head = " ".join(words).strip(" ,:")
            bundle_suffix = ""
            tail = sentence[match.end():].casefold()
            if "пучок" in tail[:24]:
                bundle_suffix = " (пучок)"
            for part in re.split(r"\s+и\s+|,\s*", head):
                item = part.strip(" .,:;")
                if not item or len(item) < 2 or any(ch.isdigit() for ch in item):
                    continue
                if len(item.split()) > 4:
                    item = " ".join(item.split()[-4:])
                item = item[0].upper() + item[1:] + bundle_suffix
                key = item.casefold()
                if key in seen:
                    continue
                seen.add(key)
                found.append({
                    "npc_name": npc_name,
                    "item_name": item,
                    "price_cp": amount * multiplier,
                })
    return found


def refresh_offer_prices(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> list[dict[str, Any]]:
    """Recompute pending offer prices from current reputation/scarcity.

    Returns the refreshed offers with a price breakdown
    (``base_price_gp``/``base_price_cp``, ``price_cp``,
    ``reputation_score``, ``price_factor``). Legacy offers without a
    base price treat their stored price as the base.
    """
    init_economy()
    campaign_id = _campaign_id(peer_id)
    with connect() as db:
        if campaign_id:
            rows = db.execute(
                """SELECT id, npc_name, item_name, price_gp, price_cp, base_price_gp, base_price_cp
                   FROM trade_offers
                   WHERE vk_user_id=? AND character_id=? AND campaign_id=? AND status='pending'
                   ORDER BY id""",
                (vk_user_id, character_id, campaign_id),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT id, npc_name, item_name, price_gp, price_cp, base_price_gp, base_price_cp
                   FROM trade_offers
                   WHERE vk_user_id=? AND character_id=? AND campaign_id IS NULL AND status='pending'
                   ORDER BY id""",
                (vk_user_id, character_id),
            ).fetchall()
    refreshed: list[dict[str, Any]] = []
    scores: dict[str, int] = {}
    for row in rows:
        offer = dict(row)
        base_cp = int(
            offer.get("base_price_cp")
            or int(offer["base_price_gp"] or offer["price_gp"]) * CP_PER_GP
        )
        npc_name = str(offer["npc_name"])
        if npc_name not in scores:
            scores[npc_name] = _relationship_score(
                vk_user_id, character_id, npc_name, peer_id
            )
        purchases = _purchase_count(
            vk_user_id, character_id, str(offer["item_name"]), campaign_id
        )
        effective_cp, factor = compute_dynamic_price_cp(
            base_cp, reputation_score=scores[npc_name], purchases=purchases
        )
        effective_gp = _gp_from_cp(effective_cp)
        with connect() as db:
            db.execute(
                """UPDATE trade_offers SET price_gp=?, price_cp=?, base_price_gp=?, base_price_cp=?
                   WHERE id=?""",
                (effective_gp, effective_cp, base_cp // CP_PER_GP, base_cp, offer["id"]),
            )
        refreshed.append({
            **offer,
            "price_gp": effective_gp,
            "price_cp": effective_cp,
            "base_price_gp": base_cp // CP_PER_GP,
            "base_price_cp": base_cp,
            "reputation_score": scores[npc_name],
            "purchases": purchases,
            "price_factor": factor,
        })
    return refreshed


def list_offers(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> list[dict[str, Any]]:
    # Listing always shows current dynamic prices (Stage 5); callers that
    # only need raw rows can still rely on the same fields.
    try:
        return refresh_offer_prices(vk_user_id, character_id, peer_id=peer_id)
    except sqlite3.Error:
        return []


def _journal_purchase(peer_id, npc_name, item_name, price_gp, price_cp=None) -> None:
    """Mirror a completed purchase into the campaign fact journal (best effort)."""
    if peer_id is None:
        return
    try:
        from app.campaign_memory import add_journal_entry

        amount = (
            format_money_cp(price_cp) if price_cp is not None
            else f"{price_gp} зм"
        )
        add_journal_entry(
            int(peer_id),
            "торговля",
            f"Куплено «{item_name}» у {npc_name} за {amount}.",
            str(DB_PATH),
        )
    except Exception:
        pass  # the journal must never break a completed purchase


def _quest_note_for_item(peer_id: int | None, item_name: str) -> str:
    """Продвинуть цели «получить» купленным предметом (лучшее усилие)."""
    if peer_id is None:
        return ""
    from app.quest_progress import record_and_format

    note = record_and_format(int(peer_id), "collect", str(item_name))
    return "\n\n" + note if note else ""


def purchase(
    vk_user_id: int, character_id: int, offer_id: int, peer_id: int | None = None
) -> tuple[bool, str]:
    init_economy()
    if not _owned_character(vk_user_id, character_id):
        return False, "Персонаж не найден."
    campaign_id = _campaign_id(peer_id)
    if campaign_id:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            offer = db.execute(
                """SELECT * FROM trade_offers
                   WHERE id=? AND vk_user_id=? AND character_id=?
                     AND campaign_id=? AND status='pending'""",
                (offer_id, vk_user_id, character_id, campaign_id),
            ).fetchone()
            if offer is None:
                return False, "Предложение не найдено или уже закрыто в этой кампании."
            character = db.execute(
                """SELECT data FROM characters
                   WHERE id=? AND vk_user_id=? AND active=1""",
                (character_id, vk_user_id),
            ).fetchone()
            if character is None:
                return False, "Персонаж не найден."
            data = json.loads(character[0])
            state = characters._get_campaign_character_state_db(
                db, campaign_id, vk_user_id, character_id, data
            )
            if state.get("gold") is None:
                return False, "Баланс не задан. Попроси мастера назначить стартовое золото."
            balance_cp = _state_total_cp(state)
            price_cp = int(offer["price_cp"] or int(offer["price_gp"]) * CP_PER_GP)
            price = int(offer["price_gp"])
            if balance_cp < price_cp:
                return False, (
                    f"Недостаточно золота: есть {format_money_cp(balance_cp)}, "
                    f"требуется {format_money_cp(price_cp)}."
                )
            state["gold"], state["gold_cp"] = divmod(balance_cp - price_cp, CP_PER_GP)
            items = state.get("purchased_inventory")
            if not isinstance(items, list):
                items = []
            items = [item for item in items if isinstance(item, dict) and item.get("name")]
            state["purchased_inventory"] = items
            existing = next(
                (
                    item for item in items
                    if str(item.get("name", "")).casefold()
                    == str(offer["item_name"]).casefold()
                ),
                None,
            )
            if existing:
                existing["quantity"] = int(existing.get("quantity", 0)) + 1
            else:
                items.append({"name": str(offer["item_name"]), "quantity": 1})
            db.execute(
                """UPDATE campaign_character_states SET state_json=?, updated_at=CURRENT_TIMESTAMP
                   WHERE campaign_id=? AND character_id=?""",
                (json.dumps(state, ensure_ascii=False), campaign_id, character_id),
            )
            db.execute(
                "UPDATE trade_offers SET status='completed' WHERE id=?",
                (offer_id,),
            )
            db.execute(
                """INSERT INTO trade_ledger
                   (vk_user_id, character_id, offer_id, amount_gp, amount_cp, item_name, campaign_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (vk_user_id, character_id, offer_id, price_cp // CP_PER_GP, price_cp, offer["item_name"], campaign_id),
            )
            new_balance_cp = balance_cp - price_cp
        _journal_purchase(peer_id, offer["npc_name"], offer["item_name"], price, price_cp)
        _record_purchase_reputation(vk_user_id, character_id, offer["npc_name"], peer_id)
        return True, (
            f"Покупка подтверждена: {offer['item_name']} у {offer['npc_name']}. "
            f"Списано {format_money_cp(price_cp)}. Остаток: {format_money_cp(new_balance_cp)}."
            + _quest_note_for_item(peer_id, offer["item_name"])
        )

    # Existing characters may still carry their balance in the legacy JSON.
    get_or_migrate_balance(vk_user_id, character_id)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        offer = db.execute(
            """SELECT * FROM trade_offers
               WHERE id=? AND vk_user_id=? AND character_id=?
                 AND campaign_id IS NULL AND status='pending'""",
            (offer_id, vk_user_id, character_id),
        ).fetchone()
        if offer is None:
            return False, "Предложение не найдено или уже закрыто."
        wallet = db.execute(
            """SELECT balance_gp, balance_cp FROM character_wallets
               WHERE character_id=? AND vk_user_id=?""",
            (character_id, vk_user_id),
        ).fetchone()
        if wallet is None:
            return False, "Баланс не задан. Сначала установи его командой /кошелёк установить СУММА."
        balance_cp = int(wallet["balance_gp"]) * CP_PER_GP + int(wallet["balance_cp"] or 0)
        price_cp = int(offer["price_cp"] or int(offer["price_gp"]) * CP_PER_GP)
        price = int(offer["price_gp"])
        if balance_cp < price_cp:
            return False, (
                f"Недостаточно золота: есть {format_money_cp(balance_cp)}, "
                f"требуется {format_money_cp(price_cp)}."
            )
        new_gold, new_cp = divmod(balance_cp - price_cp, CP_PER_GP)
        db.execute(
            "UPDATE character_wallets SET balance_gp=?, balance_cp=?, updated_at=CURRENT_TIMESTAMP WHERE character_id=? AND vk_user_id=?",
            (new_gold, new_cp, character_id, vk_user_id),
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
            """INSERT INTO trade_ledger(vk_user_id, character_id, offer_id, amount_gp, amount_cp, item_name)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (vk_user_id, character_id, offer_id, price_cp // CP_PER_GP, price_cp, offer["item_name"]),
        )
        new_balance_cp = balance_cp - price_cp
    _journal_purchase(peer_id, offer["npc_name"], offer["item_name"], price, price_cp)
    _record_purchase_reputation(vk_user_id, character_id, offer["npc_name"], peer_id)
    return True, (
        f"Покупка подтверждена: {offer['item_name']} у {offer['npc_name']}. "
        f"Списано {format_money_cp(price_cp)}. Остаток: {format_money_cp(new_balance_cp)}."
        + _quest_note_for_item(peer_id, offer["item_name"])
    )


def inventory(
    vk_user_id: int, character_id: int, peer_id: int | None = None
) -> list[tuple[str, int]]:
    if not _owned_character(vk_user_id, character_id):
        return []
    if _campaign_id(peer_id):
        state = characters.get_campaign_character_state(peer_id, vk_user_id, character_id) or {}
        return [
            (str(item.get("name", "")), int(item.get("quantity", 1)))
            for item in state.get("purchased_inventory", [])
            if isinstance(item, dict) and item.get("name")
        ]
    with connect() as db:
        rows = db.execute(
            "SELECT item_name, quantity FROM character_inventory WHERE character_id=? ORDER BY item_name",
            (character_id,),
        ).fetchall()
    return [(str(r["item_name"]), int(r["quantity"])) for r in rows]
