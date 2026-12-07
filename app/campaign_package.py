"""Campaign package: full dump/restore of one campaign across both DBs.

The package is the shared substrate for Stage 6 features:

* turn snapshots / undo (restore into the *same* campaign id), and
* portable campaign export/import (restore under a *new* id, world-only).

RealmAI rows come from ``data/realmai.db`` (SQLAlchemy models in
``db/models``); VK campaign-scoped rows come from ``campaign.db`` tables
keyed by ``campaign_id``. Player character *sheets* (the global
``characters`` table) are never part of a package — only campaign overlay
state, and only in the full/snapshot variant.
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

PACKAGE_FORMAT = "dnd-master-campaign"
PACKAGE_VERSION = 1

# Realm tables keyed by campaign_id, in delete/insert-safe order is handled
# explicitly below; this list is only for dumping.
_REALM_TABLES: tuple[str, ...] = (
    "campaigns", "locations", "npcs", "exchanges", "summaries",
    "player_characters", "story_arcs", "hint_usage",
)
# Children before parents on delete (FK cascade may or may not be enabled).
_REALM_DELETE_ORDER: tuple[str, ...] = (
    "hint_usage", "story_arcs", "player_characters", "summaries",
    "exchanges", "npcs", "locations", "campaigns",
)
_REALM_INSERT_ORDER: tuple[str, ...] = (
    "campaigns", "locations", "npcs", "exchanges", "summaries",
    "player_characters", "story_arcs", "hint_usage",
)

# VK tables, grouped by whether they describe the world/history (portable)
# or a specific player's state (snapshot-only).
VK_WORLD_TABLES: tuple[str, ...] = (
    "campaign_messages", "campaign_world_facts", "campaign_quests",
)
VK_CHARACTER_TABLES: tuple[str, ...] = (
    "campaign_character_states", "campaign_active_characters",
    "campaign_character_exclusions", "npc_relationships",
    "trade_offers", "trade_ledger",
)


def _realm_models():
    from db import models

    return {
        "campaigns": models.CampaignRow,
        "locations": models.LocationRow,
        "npcs": models.NPCRow,
        "exchanges": models.ExchangeRow,
        "summaries": models.SummaryRow,
        "player_characters": models.PlayerCharacterRow,
        "story_arcs": models.StoryArcRow,
        "hint_usage": models.HintUsageRow,
    }


def _serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _row_to_dict(model: Any, row: Any) -> dict[str, Any]:
    return {
        column.name: _serialize_value(getattr(row, column.name))
        for column in model.__table__.columns
    }


def _deserialize_value(model: Any, column_name: str, value: Any) -> Any:
    column = model.__table__.columns[column_name]
    if value is None:
        return None
    # Datetime columns must come back as datetime objects for SQLAlchemy.
    python_type = getattr(column.type, "python_type", None)
    if python_type is datetime and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def _vk_connect(vk_db_path: str) -> sqlite3.Connection:
    db = sqlite3.connect(vk_db_path, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def _vk_table_exists(db: sqlite3.Connection, table: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def dump_campaign(
    campaign_id: str,
    realm_factory: Callable[[], Any],
    vk_db_path: str,
    *,
    include_history: bool = True,
    include_characters: bool = True,
) -> dict[str, Any]:
    """Dump one campaign (both DBs) into a portable package dict."""
    models = _realm_models()
    realm_dump: dict[str, list[dict[str, Any]]] = {t: [] for t in _REALM_TABLES}
    with realm_factory() as db:
        campaign_row = db.get(models["campaigns"], str(campaign_id))
        if campaign_row is None:
            raise ValueError("Кампания не найдена.")
        for table in _REALM_TABLES:
            model = models[table]
            if table == "campaigns":
                realm_dump[table] = [_row_to_dict(model, campaign_row)]
                continue
            rows = (
                db.query(model)
                .filter_by(campaign_id=str(campaign_id))
                .all()
            )
            realm_dump[table] = [_row_to_dict(model, r) for r in rows]

    vk_dump: dict[str, list[dict[str, Any]]] = {}
    wanted = list(VK_WORLD_TABLES if include_history else ()) + list(
        VK_CHARACTER_TABLES if include_characters else ()
    )
    if wanted:
        with _vk_connect(vk_db_path) as db:
            for table in wanted:
                if not _vk_table_exists(db, table):
                    vk_dump[table] = []
                    continue
                rows = db.execute(
                    f"SELECT * FROM {table} WHERE campaign_id=? ORDER BY rowid",
                    (str(campaign_id),),
                ).fetchall()
                vk_dump[table] = [dict(r) for r in rows]

    return {
        "format": PACKAGE_FORMAT,
        "version": PACKAGE_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "campaign_id": str(campaign_id),
        "realm": realm_dump,
        "vk": vk_dump,
    }


def validate_package(package: Any) -> list[str]:
    """Structural problems with an incoming package (empty list = usable)."""
    problems: list[str] = []
    if not isinstance(package, dict):
        return ["Пакет должен быть JSON-объектом."]
    if package.get("format") != PACKAGE_FORMAT:
        problems.append("Неверный формат пакета (ожидается dnd-master-campaign).")
        return problems
    try:
        version = int(package.get("version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version < 1 or version > PACKAGE_VERSION:
        problems.append(f"Неподдерживаемая версия пакета: {package.get('version')}.")
    realm = package.get("realm")
    if not isinstance(realm, dict):
        problems.append("В пакете нет секции realm.")
        return problems
    campaigns = realm.get("campaigns")
    if not isinstance(campaigns, list) or len(campaigns) != 1:
        problems.append("В пакете должна быть ровно одна кампания.")
    locations = realm.get("locations")
    if not isinstance(locations, list) or not locations:
        problems.append("В пакете нет локаций — импортировать нечего.")
    return problems


def _restore_realm_rows(
    package: dict[str, Any], realm_factory: Callable[[], Any], campaign_id: str,
    *, keep_ids: bool = True,
) -> None:
    models = _realm_models()
    realm = package.get("realm") or {}
    with realm_factory() as db:
        for table in _REALM_DELETE_ORDER:
            model = models[table]
            if table == "campaigns":
                db.query(model).filter_by(id=str(campaign_id)).delete()
            else:
                db.query(model).filter_by(campaign_id=str(campaign_id)).delete()
        db.flush()
        for table in _REALM_INSERT_ORDER:
            model = models[table]
            for raw in realm.get(table) or []:
                if not isinstance(raw, dict):
                    continue
                row_data: dict[str, Any] = {}
                for column in model.__table__.columns:
                    if column.name not in raw:
                        continue
                    if (
                        not keep_ids
                        and column.primary_key
                        and getattr(column.type, "python_type", None) is int
                    ):
                        # Fresh autoincrement ids on import: the source ids
                        # may already belong to other campaigns here.
                        continue
                    value = raw[column.name]
                    if table == "campaigns" and column.name == "id":
                        value = str(campaign_id)
                    elif column.name == "campaign_id":
                        value = str(campaign_id)
                    row_data[column.name] = _deserialize_value(model, column.name, value)
                db.add(model(**row_data))
        db.commit()


def _restore_vk_rows(
    package: dict[str, Any], vk_db_path: str, campaign_id: str, *, keep_ids: bool
) -> dict[str, int]:
    """Replace VK campaign-scoped rows from the package; returns counts."""
    counts: dict[str, int] = {}
    vk = package.get("vk") or {}
    scope_tables = [t for t in (*VK_WORLD_TABLES, *VK_CHARACTER_TABLES) if t in vk]
    if not scope_tables:
        return counts
    with _vk_connect(vk_db_path) as db:
        for table in scope_tables:
            if not _vk_table_exists(db, table):
                counts[table] = 0
                continue
            db.execute(f"DELETE FROM {table} WHERE campaign_id=?", (str(campaign_id),))
            rows = [r for r in vk.get(table) or [] if isinstance(r, dict)]
            inserted = 0
            for raw in rows:
                row = dict(raw)
                row["campaign_id"] = str(campaign_id)
                if not keep_ids:
                    row.pop("id", None)
                    # Legacy-source unique ids must not collide on import.
                    for legacy_key in ("legacy_message_id", "legacy_fact_id"):
                        if legacy_key in row:
                            row[legacy_key] = None
                columns = [c for c in row if c in {
                    r[1] for r in db.execute(f"PRAGMA table_info({table})").fetchall()
                }]
                if not columns:
                    continue
                placeholders = ",".join("?" for _ in columns)
                db.execute(
                    f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                    tuple(row[c] for c in columns),
                )
                inserted += 1
            counts[table] = inserted
        db.commit()
    return counts


def _rebuild_memory_fts(db: sqlite3.Connection, campaign_id: str) -> None:
    """Best-effort FTS resync after a VK restore (triggers may double rows)."""
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_memory_fts'"
    ).fetchone()
    if not exists:
        return
    try:
        db.execute(
            "DELETE FROM campaign_memory_fts WHERE campaign_id=?", (str(campaign_id),)
        )
        db.execute(
            """INSERT INTO campaign_memory_fts(text, campaign_id, source, source_id)
               SELECT content, campaign_id, 'message', id FROM campaign_messages
               WHERE campaign_id=?""",
            (str(campaign_id),),
        )
        db.execute(
            """INSERT INTO campaign_memory_fts(text, campaign_id, source, source_id)
               SELECT fact, campaign_id, 'fact', id FROM campaign_world_facts
               WHERE campaign_id=?""",
            (str(campaign_id),),
        )
        db.commit()
    except sqlite3.Error:
        pass


def restore_snapshot(
    package: dict[str, Any], realm_factory: Callable[[], Any], vk_db_path: str
) -> dict[str, Any]:
    """Restore a package into its own campaign id (undo semantics)."""
    problems = validate_package(package)
    if problems:
        raise ValueError("; ".join(problems))
    campaign_id = str(package.get("campaign_id") or "")
    if not campaign_id:
        raise ValueError("В пакете не указана кампания.")
    _restore_realm_rows(package, realm_factory, campaign_id)
    counts = _restore_vk_rows(package, vk_db_path, campaign_id, keep_ids=True)
    with _vk_connect(vk_db_path) as db:
        _rebuild_memory_fts(db, campaign_id)
    return {"campaign_id": campaign_id, "vk": counts}


def import_package(
    package: dict[str, Any],
    realm_factory: Callable[[], Any],
    vk_db_path: str,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    """Import a package as a *new* campaign (world + history, no player state)."""
    problems = validate_package(package)
    if problems:
        raise ValueError("; ".join(problems))
    source_id = str(package.get("campaign_id") or "")
    new_id = uuid.uuid4().hex
    # World-only import: strip per-character sections from a copy.
    filtered = {
        "format": PACKAGE_FORMAT,
        "version": PACKAGE_VERSION,
        "campaign_id": source_id,
        "realm": {
            table: rows
            for table, rows in (package.get("realm") or {}).items()
            if table != "player_characters"
        },
        "vk": {
            table: rows
            for table, rows in (package.get("vk") or {}).items()
            if table in VK_WORLD_TABLES
        },
    }
    if name:
        campaigns = filtered["realm"].get("campaigns") or []
        if campaigns and isinstance(campaigns[0], dict):
            campaigns[0] = {**campaigns[0], "name": str(name)[:160]}
    _restore_realm_rows(filtered, realm_factory, new_id, keep_ids=False)
    counts = _restore_vk_rows(filtered, vk_db_path, new_id, keep_ids=False)
    with _vk_connect(vk_db_path) as db:
        _rebuild_memory_fts(db, new_id)
    realm = filtered["realm"]
    return {
        "id": new_id,
        "name": ((realm.get("campaigns") or [{}])[0]).get("name", ""),
        "locations": len(realm.get("locations") or []),
        "npcs": len(realm.get("npcs") or []),
        "messages": counts.get("campaign_messages", 0),
        "facts": counts.get("campaign_world_facts", 0),
        "quests": counts.get("campaign_quests", 0),
    }
