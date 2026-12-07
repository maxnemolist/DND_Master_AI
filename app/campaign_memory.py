"""Campaign-scoped VK dialogue and verified-fact persistence.

Legacy peer-scoped tables are retained as an immutable compatibility source.
When a peer is first associated with a campaign, its currently visible legacy
history/facts are copied into that campaign. Switching campaigns never moves
or deletes campaign-owned rows.
"""
from __future__ import annotations

import re
import sqlite3


def _db_path() -> str:
    from app.characters import DB_PATH
    return str(DB_PATH)


def _ensure_legacy_tables(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS world_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            fact TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            peer_id INTEGER
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS realm_vk_campaigns (
            peer_id INTEGER PRIMARY KEY,
            campaign_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    fact_columns = {row[1] for row in db.execute("PRAGMA table_info(world_facts)").fetchall()}
    if "peer_id" not in fact_columns:
        db.execute("ALTER TABLE world_facts ADD COLUMN peer_id INTEGER")
    db.execute(
        "CREATE INDEX IF NOT EXISTS ix_messages_peer_id ON messages(peer_id, id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS ix_world_facts_peer_id ON world_facts(peer_id, id)"
    )
    db.execute("""
        CREATE TABLE IF NOT EXISTS peer_history_epochs (
            peer_id INTEGER PRIMARY KEY,
            first_message_id INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS world_fact_offsets (
            peer_id INTEGER PRIMARY KEY,
            first_fact_id INTEGER NOT NULL DEFAULT 0
        )
    """)


def _ensure_campaign_tables(db: sqlite3.Connection) -> None:
    _ensure_legacy_tables(db)
    db.execute("""
        CREATE TABLE IF NOT EXISTS campaign_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id TEXT NOT NULL,
            peer_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            legacy_message_id INTEGER UNIQUE
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS ix_campaign_messages_campaign_id_id
        ON campaign_messages(campaign_id, id)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS campaign_world_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id TEXT NOT NULL,
            peer_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            fact TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            legacy_fact_id INTEGER UNIQUE
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS ix_campaign_world_facts_campaign_id_id
        ON campaign_world_facts(campaign_id, id)
    """)
    _ensure_memory_fts(db)


def _ensure_memory_fts(db: sqlite3.Connection) -> None:
    """Standalone FTS5 index over campaign messages and world facts.

    Trigram tokenizer gives substring (stem-like) matching for Russian
    morphology without a stemmer dictionary. Triggers keep the index in
    sync with future inserts; backfill runs once when the index is empty.
    """
    db.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS campaign_memory_fts USING fts5(
            text,
            campaign_id,
            source,
            source_id,
            tokenize='trigram'
        )
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS campaign_messages_fts_ai
        AFTER INSERT ON campaign_messages
        BEGIN
            INSERT INTO campaign_memory_fts(text, campaign_id, source, source_id)
            VALUES (NEW.content, NEW.campaign_id, 'message', NEW.id);
        END
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS campaign_world_facts_fts_ai
        AFTER INSERT ON campaign_world_facts
        BEGIN
            INSERT INTO campaign_memory_fts(text, campaign_id, source, source_id)
            VALUES (NEW.fact, NEW.campaign_id, 'fact', NEW.id);
        END
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS campaign_world_facts_fts_ad
        AFTER DELETE ON campaign_world_facts
        BEGIN
            DELETE FROM campaign_memory_fts
            WHERE source = 'fact' AND source_id = OLD.id;
        END
    """)
    indexed = db.execute("SELECT COUNT(*) FROM campaign_memory_fts").fetchone()[0]
    if indexed == 0:
        db.execute("""
            INSERT INTO campaign_memory_fts(text, campaign_id, source, source_id)
            SELECT content, campaign_id, 'message', id FROM campaign_messages
        """)
        db.execute("""
            INSERT INTO campaign_memory_fts(text, campaign_id, source, source_id)
            SELECT fact, campaign_id, 'fact', id FROM campaign_world_facts
        """)
    # FTS5 DDL opens an implicit transaction; commit it here so callers that
    # run their own BEGIN IMMEDIATE (campaign binding) are not broken.
    db.commit()


def search_campaign_memory(
    campaign_id: str,
    query: str,
    limit: int = 5,
    db_path: str | None = None,
) -> list[dict]:
    """Full-text recall over a campaign's messages and verified facts.

    Returns newest-relevant hits as dicts with ``text``/``source``/
    ``source_id``. Best-effort: any FTS failure yields an empty list so
    memory search can never break a turn.
    """
    tokens = re.findall(r"[0-9a-zа-яё]{3,}", str(query or "").casefold())[:12]
    if not tokens or not campaign_id:
        return []
    match_expr = " OR ".join(f'"{token}"' for token in tokens)
    path = db_path or _db_path()
    try:
        with sqlite3.connect(path) as db:
            _ensure_campaign_tables(db)
            rows = db.execute(
                """
                SELECT text, source, source_id
                FROM campaign_memory_fts
                WHERE campaign_memory_fts MATCH ? AND campaign_id = ?
                ORDER BY rank
                LIMIT ?
                """,
                (match_expr, str(campaign_id), max(1, int(limit))),
            ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {"text": str(text)[:300], "source": str(source), "source_id": int(source_id)}
        for text, source, source_id in rows
    ]


def format_memory_hits(hits: list[dict]) -> str:
    """Render recalled memory as a context section (empty when no hits)."""
    if not hits:
        return ""
    lines = [
        "Воспоминания кампании по запросу игрока (подтверждённая история, не текущее состояние сцены):"
    ]
    for hit in hits:
        lines.append(f"- {hit['text']}")
    return "\n".join(lines)


def current_campaign_id(peer_id: int, db_path: str | None = None) -> str | None:
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        row = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (int(peer_id),),
        ).fetchone()
    return str(row[0]) if row else None


def _migrate_peer_memory_db(
    db: sqlite3.Connection,
    peer_id: int,
    campaign_id: str,
) -> None:
    """Copy the currently visible legacy epoch into a campaign using this DB transaction."""
    message_epoch = db.execute(
        "SELECT first_message_id FROM peer_history_epochs WHERE peer_id = ?",
        (int(peer_id),),
    ).fetchone()
    first_message_id = int(message_epoch[0]) if message_epoch else 0
    db.execute(
        """
        INSERT OR IGNORE INTO campaign_messages
            (campaign_id, peer_id, role, content, created_at, legacy_message_id)
        SELECT ?, peer_id, role, content, created_at, id
        FROM messages
        WHERE peer_id = ? AND id >= ?
        ORDER BY id
        """,
        (str(campaign_id), int(peer_id), first_message_id),
    )

    has_scoped_facts = db.execute(
        "SELECT 1 FROM world_facts WHERE peer_id = ? LIMIT 1",
        (int(peer_id),),
    ).fetchone()
    has_any_owner = db.execute(
        "SELECT 1 FROM world_facts WHERE peer_id IS NOT NULL LIMIT 1"
    ).fetchone()
    if not has_scoped_facts and not has_any_owner:
        db.execute(
            "UPDATE world_facts SET peer_id = ? WHERE peer_id IS NULL",
            (int(peer_id),),
        )
    fact_epoch = db.execute(
        "SELECT first_fact_id FROM world_fact_offsets WHERE peer_id = ?",
        (int(peer_id),),
    ).fetchone()
    first_fact_id = int(fact_epoch[0]) if fact_epoch else 0
    db.execute(
        """
        INSERT OR IGNORE INTO campaign_world_facts
            (campaign_id, peer_id, category, fact, created_at, legacy_fact_id)
        SELECT ?, peer_id, category, fact, created_at, id
        FROM world_facts
        WHERE peer_id = ? AND id >= ?
        ORDER BY id
        """,
        (str(campaign_id), int(peer_id), first_fact_id),
    )


def migrate_peer_memory(
    peer_id: int,
    campaign_id: str,
    db_path: str | None = None,
) -> None:
    """Idempotently copy visible legacy memory without deleting source rows."""
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        _migrate_peer_memory_db(db, peer_id, campaign_id)


def bind_peer_to_campaign(
    peer_id: int,
    campaign_id: str,
    db_path: str | None = None,
) -> tuple[str | None, int | None]:
    """Atomically preserve legacy epochs and switch a peer's campaign.

    Returns (previous_campaign_id, displaced_peer_id). The binding and all
    legacy imports commit together, so a failed switch cannot leave an epoch
    half-migrated or silently strand the previous campaign's legacy transcript.
    """
    path = db_path or _db_path()
    peer_id = int(peer_id)
    campaign_id = str(campaign_id)
    with sqlite3.connect(path, timeout=30) as db:
        _ensure_campaign_tables(db)
        db.execute("BEGIN IMMEDIATE")
        previous_row = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (peer_id,),
        ).fetchone()
        previous_id = str(previous_row[0]) if previous_row else None
        if previous_id and previous_id != campaign_id:
            _migrate_peer_memory_db(db, peer_id, previous_id)
        elif previous_id is None:
            # First campaign for this peer: attach its visible legacy history
            # to the campaign being activated.
            _migrate_peer_memory_db(db, peer_id, campaign_id)

        # A campaign can be actively bound to only one VK peer. If it is
        # transferred, first preserve that peer's remaining legacy epoch and
        # return its ID so the caller can invalidate its cached session.
        displaced_row = db.execute(
            "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id = ? AND peer_id <> ?",
            (campaign_id, peer_id),
        ).fetchone()
        displaced_peer_id = int(displaced_row[0]) if displaced_row else None
        if displaced_peer_id is not None:
            _migrate_peer_memory_db(db, displaced_peer_id, campaign_id)
            db.execute(
                "DELETE FROM realm_vk_campaigns WHERE campaign_id = ? AND peer_id <> ?",
                (campaign_id, peer_id),
            )
        db.execute(
            """INSERT INTO realm_vk_campaigns(peer_id, campaign_id)
               VALUES (?, ?)
               ON CONFLICT(peer_id) DO UPDATE SET campaign_id = excluded.campaign_id""",
            (peer_id, campaign_id),
        )
        return previous_id, displaced_peer_id


def save_message(peer_id: int, role: str, content: str, db_path: str | None = None) -> None:
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        binding = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (int(peer_id),),
        ).fetchone()
        if binding:
            db.execute(
                "INSERT INTO campaign_messages(campaign_id, peer_id, role, content) VALUES (?, ?, ?, ?)",
                (str(binding[0]), int(peer_id), str(role), str(content)),
            )
        else:
            db.execute(
                "INSERT INTO messages(peer_id, role, content) VALUES (?, ?, ?)",
                (int(peer_id), str(role), str(content)),
            )


def get_history(
    peer_id: int,
    limit: int = 16,
    db_path: str | None = None,
) -> list[tuple[str, str]]:
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        binding = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (int(peer_id),),
        ).fetchone()
        if not binding:
            epoch = db.execute(
                "SELECT first_message_id FROM peer_history_epochs WHERE peer_id = ?",
                (int(peer_id),),
            ).fetchone()
            first_id = int(epoch[0]) if epoch else 0
            rows = db.execute(
                """SELECT role, content FROM messages
                   WHERE peer_id = ? AND id >= ? ORDER BY id DESC LIMIT ?""",
                (int(peer_id), first_id, int(limit)),
            ).fetchall()
            return list(reversed(rows))
        campaign_id = str(binding[0])
    migrate_peer_memory(peer_id, campaign_id, path)
    with sqlite3.connect(path) as db:
        rows = db.execute(
            """SELECT role, content FROM campaign_messages
               WHERE campaign_id = ? ORDER BY id DESC LIMIT ?""",
            (campaign_id, int(limit)),
        ).fetchall()
    return list(reversed(rows))


def add_world_fact(
    peer_id: int,
    category: str,
    fact: str,
    db_path: str | None = None,
) -> int:
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        binding = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (int(peer_id),),
        ).fetchone()
        if binding:
            cursor = db.execute(
                "INSERT INTO campaign_world_facts(campaign_id, peer_id, category, fact) VALUES (?, ?, ?, ?)",
                (str(binding[0]), int(peer_id), str(category), str(fact)),
            )
        else:
            cursor = db.execute(
                "INSERT INTO world_facts(category, fact, peer_id) VALUES (?, ?, ?)",
                (str(category), str(fact), int(peer_id)),
            )
        return int(cursor.lastrowid)


def _fact_rows(peer_id: int, db_path: str | None = None) -> list[tuple]:
    """All visible fact rows (id, category, fact) for a peer's active scope."""
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        binding = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (int(peer_id),),
        ).fetchone()
        if not binding:
            offset = db.execute(
                "SELECT first_fact_id FROM world_fact_offsets WHERE peer_id = ?",
                (int(peer_id),),
            ).fetchone()
            first_id = int(offset[0]) if offset else 0
            return db.execute(
                """SELECT id, category, fact FROM world_facts
                   WHERE peer_id = ? AND id >= ? ORDER BY id""",
                (int(peer_id), first_id),
            ).fetchall()
        campaign_id = str(binding[0])
    migrate_peer_memory(peer_id, campaign_id, path)
    with sqlite3.connect(path) as db:
        return db.execute(
            """SELECT id, category, fact FROM campaign_world_facts
               WHERE campaign_id = ? ORDER BY id""",
            (campaign_id,),
        ).fetchall()


def get_world_facts(peer_id: int, db_path: str | None = None) -> str:
    rows = _fact_rows(peer_id, db_path)
    if not rows:
        return "Подтверждённых фактов пока нет."
    return "\n".join(f"[{row[0]}] {row[1]}: {row[2]}" for row in rows)


JOURNAL_CATEGORIES = ("торговля", "лут", "слух", "квест")
_JOURNAL_ALIASES = {
    "торговля": "торговля", "торговли": "торговля", "trade": "торговля",
    "лут": "лут", "добыча": "лут", "loot": "лут",
    "слух": "слух", "слухи": "слух", "rumor": "слух", "rumour": "слух",
    "квест": "квест", "квесты": "квест", "quest": "квест",
}


def normalize_journal_category(category: str) -> str | None:
    return _JOURNAL_ALIASES.get(str(category or "").strip().casefold())


def add_journal_entry(
    peer_id: int, category: str, text: str, db_path: str | None = None
) -> int:
    """Append a typed journal entry (trade/loot/rumor/quest) to the fact log."""
    normalized = normalize_journal_category(category)
    if normalized is None:
        allowed = ", ".join(JOURNAL_CATEGORIES)
        raise ValueError(f"Неизвестная категория журнала. Допустимо: {allowed}.")
    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("Текст записи журнала не может быть пустым.")
    if len(cleaned) > 500:
        raise ValueError("Текст записи журнала не длиннее 500 символов.")
    return add_world_fact(peer_id, normalized, cleaned, db_path)


def list_journal_entries(
    peer_id: int,
    category: str | None = None,
    db_path: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Recent typed journal entries, optionally filtered by category."""
    wanted = normalize_journal_category(category) if category else None
    if category and wanted is None:
        return []
    entries = [
        {"id": row[0], "category": row[1], "fact": row[2]}
        for row in _fact_rows(peer_id, db_path)
        if normalize_journal_category(row[1]) is not None
        and (wanted is None or normalize_journal_category(row[1]) == wanted)
    ]
    return entries[-max(1, int(limit)):]


def format_journal_entries(
    peer_id: int,
    category: str | None = None,
    db_path: str | None = None,
    limit: int = 50,
) -> str:
    entries = list_journal_entries(peer_id, category, db_path, limit)
    if not entries:
        return "Журнал пуст — подтверждённых записей пока нет."
    lines = ["📖 Журнал кампании:"]
    for current in JOURNAL_CATEGORIES:
        group = [e for e in entries if normalize_journal_category(e["category"]) == current]
        if not group:
            continue
        lines.append(f"\n{current.capitalize()}:")
        lines.extend(f"- [{e['id']}] {e['fact']}" for e in group)
    return "\n".join(lines)


def delete_world_fact(peer_id: int, fact_id: int, db_path: str | None = None) -> bool:
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        _ensure_campaign_tables(db)
        binding = db.execute(
            "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
            (int(peer_id),),
        ).fetchone()
        if binding:
            cursor = db.execute(
                "DELETE FROM campaign_world_facts WHERE id = ? AND campaign_id = ?",
                (int(fact_id), str(binding[0])),
            )
        else:
            cursor = db.execute(
                "DELETE FROM world_facts WHERE id = ? AND peer_id = ?",
                (int(fact_id), int(peer_id)),
            )
        return cursor.rowcount > 0
