"""Run a read-only unified-state shadow audit against SQLite backups.

Example:
    python scripts/audit_unified_state.py --peer-id 2000000001 \
        --vk-db campaign.db --realmai-db data/realmai.db \
        --output data/unified_state_audit.json

The source databases are opened read-only and copied with SQLite's backup API.
All comparisons run against temporary snapshots; no migration or write is
performed against the supplied databases.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

# When executed as ``python scripts/audit_unified_state.py``, Python places
# the scripts directory (not the repository root) on sys.path. Add the root so
# project packages such as ``app`` and ``db`` resolve in both launch modes.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import characters
from app.state_adapter import (
    compare_campaign_views,
    compare_character_views,
    from_vk_character_data,
    load_vk_campaign_state,
)
from db.database import get_engine, get_session_factory
from db.migrations import ensure_schema
from db.models import CampaignRow, LocationRow, NPCRow
from sqlalchemy import select


def snapshot_database(source_path: str | Path, destination_path: str | Path) -> None:
    """Create a transactionally consistent SQLite snapshot without writing source."""
    source = Path(source_path).expanduser().resolve()
    destination = Path(destination_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Database not found: {source}")
    source_uri = source.as_uri() + "?mode=ro"
    with sqlite3.connect(source_uri, uri=True) as src:
        with sqlite3.connect(destination) as dst:
            src.backup(dst)


def _legacy_campaign_view(
    campaign: CampaignRow,
    locations: list[LocationRow],
    npcs: list[NPCRow],
) -> dict[str, Any]:
    """Build the old-format view used by the current RealmAI service."""
    location_fields = (
        "name", "description", "arrival_hook", "connections", "exit_aliases",
        "npcs_present", "items_available", "item_descriptions", "state_flags",
        "unlocked_exits", "combat_zones", "combat_triggers", "npc_roles",
    )
    npc_fields = (
        "name", "race", "char_class", "level", "hp", "max_hp", "ac",
        "disposition", "is_alive", "location_name", "aliases", "knowledge",
        "secrets", "description", "personality",
    )
    return {
        "name": campaign.name,
        "current_location": campaign.current_location,
        "interaction_count": campaign.interaction_count,
        "player_names": list(campaign.player_names or []),
        "combat_state_json": campaign.combat_state_json,
        "locations": [
            {key: getattr(row, key) for key in location_fields}
            for row in locations
        ],
        "npcs": [
            {key: getattr(row, key) for key in npc_fields}
            for row in npcs
        ],
    }


def _comparison_json(comparison: Any) -> dict[str, Any]:
    return {
        "entity_id": comparison.entity_id,
        "matches": comparison.matches,
        "compared_fields": comparison.compared_fields,
        "differences": [
            difference.model_dump(mode="json")
            for difference in comparison.differences
        ],
    }


def _optional_rows(db: sqlite3.Connection, query: str) -> list[tuple[Any, ...]]:
    try:
        return db.execute(query).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            return []
        raise


def _campaign_integrity_snapshot(
    vk_db: sqlite3.Connection,
    campaign_ids: set[str],
    *,
    check_orphans: bool = True,
) -> dict[str, Any]:
    """Check campaign-owned VK rows for orphaned campaign/character references."""
    character_rows = _optional_rows(
        vk_db,
        "SELECT id, vk_user_id, active FROM characters",
    )
    characters_by_id = {
        int(character_id): (int(owner_id), int(active))
        for character_id, owner_id, active in character_rows
    }
    state_rows = _optional_rows(
        vk_db,
        """SELECT campaign_id, vk_user_id, character_id, state_json
           FROM campaign_character_states ORDER BY campaign_id, character_id""",
    )
    active_rows = _optional_rows(
        vk_db,
        """SELECT campaign_id, vk_user_id, character_id
           FROM campaign_active_characters ORDER BY campaign_id, vk_user_id""",
    )
    exclusion_rows = _optional_rows(
        vk_db,
        """SELECT campaign_id, vk_user_id
           FROM campaign_character_exclusions ORDER BY campaign_id, vk_user_id""",
    )
    active_keys = {
        (str(campaign_id), int(owner_id))
        for campaign_id, owner_id, _ in active_rows
    }
    integrity: list[dict[str, Any]] = []
    scoped_state_count = 0
    scoped_active_count = 0
    for campaign_id, owner_id, character_id, raw_state in state_rows:
        if str(campaign_id) not in campaign_ids:
            if check_orphans:
                integrity.append({
                    "entity_id": f"character-state:{campaign_id}:{character_id}",
                    "valid": False,
                    "issues": ["campaign_missing"],
                })
            continue
        scoped_state_count += 1
        issues = []
        character = characters_by_id.get(int(character_id))
        if character is None:
            issues.append("character_missing")
        elif character[0] != int(owner_id):
            issues.append("character_owner_mismatch")
        try:
            state = json.loads(raw_state)
            if not isinstance(state, dict):
                issues.append("state_json_not_object")
        except (TypeError, json.JSONDecodeError):
            issues.append("state_json_invalid")
        integrity.append({
            "entity_id": f"character-state:{campaign_id}:{character_id}",
            "valid": not issues,
            "issues": issues,
        })

    for campaign_id, owner_id, character_id in active_rows:
        if str(campaign_id) not in campaign_ids:
            if check_orphans:
                integrity.append({
                    "entity_id": f"active-character:{campaign_id}:{owner_id}",
                    "valid": False,
                    "issues": ["campaign_missing"],
                })
            continue
        scoped_active_count += 1
        issues = []
        character = characters_by_id.get(int(character_id))
        if character is None or character[1] != 1:
            issues.append("active_character_missing_or_archived")
        elif character[0] != int(owner_id):
            issues.append("character_owner_mismatch")
        integrity.append({
            "entity_id": f"active-character:{campaign_id}:{owner_id}",
            "valid": not issues,
            "issues": issues,
        })

    scoped_exclusion_count = 0
    for campaign_id, owner_id in exclusion_rows:
        key = (str(campaign_id), int(owner_id))
        if str(campaign_id) not in campaign_ids:
            if check_orphans:
                integrity.append({
                    "entity_id": f"character-exclusion:{campaign_id}:{owner_id}",
                    "valid": False,
                    "issues": ["campaign_missing"],
                })
            continue
        scoped_exclusion_count += 1
        issues = ["active_selection_and_exclusion_conflict"] if key in active_keys else []
        integrity.append({
            "entity_id": f"character-exclusion:{campaign_id}:{owner_id}",
            "valid": not issues,
            "issues": issues,
        })

    memory_counts = {}
    for table in ("campaign_messages", "campaign_world_facts"):
        rows = _optional_rows(
            vk_db,
            f"SELECT campaign_id, COUNT(*) FROM {table} GROUP BY campaign_id",
        )
        memory_counts[table] = sum(
            int(count) for campaign_id, count in rows
            if str(campaign_id) in campaign_ids
        )
        for campaign_id, count in rows:
            if str(campaign_id) not in campaign_ids and check_orphans:
                integrity.append({
                    "entity_id": f"{table}:{campaign_id}",
                    "valid": False,
                    "issues": ["campaign_missing"],
                })

    trade_counts = {}
    for table in ("trade_offers", "trade_ledger"):
        rows = _optional_rows(
            vk_db,
            f"SELECT campaign_id, COUNT(*) FROM {table} "
            "WHERE campaign_id IS NOT NULL GROUP BY campaign_id",
        )
        trade_counts[table] = sum(
            int(count) for campaign_id, count in rows
            if str(campaign_id) in campaign_ids
        )
        for campaign_id, count in rows:
            if str(campaign_id) not in campaign_ids and check_orphans:
                integrity.append({
                    "entity_id": f"{table}:{campaign_id}",
                    "valid": False,
                    "issues": ["campaign_missing"],
                })

    return {
        "character_state_rows_checked": scoped_state_count,
        "active_character_rows_checked": scoped_active_count,
        "character_exclusions_checked": scoped_exclusion_count,
        "campaign_memory_rows": memory_counts,
        "campaign_trade_rows": trade_counts,
        "integrity_checks": integrity,
        "integrity_errors": sum(not row["valid"] for row in integrity),
    }


def run_audit(
    vk_db_path: str | Path,
    realmai_db_path: str | Path,
    *,
    peer_id: int | None = None,
) -> dict[str, Any]:
    """Run shadow comparisons using temporary snapshots of both databases."""
    character_reports: list[dict[str, Any]] = []
    campaign_reports: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="dnd-state-audit-") as temp_dir:
        temp = Path(temp_dir)
        vk_copy = temp / "campaign.snapshot.db"
        realmai_copy = temp / "realmai.snapshot.db"
        snapshot_database(vk_db_path, vk_copy)
        snapshot_database(realmai_db_path, realmai_copy)

        previous_db_path = characters.DB_PATH
        characters.DB_PATH = str(vk_copy)
        engine = get_engine(f"sqlite:///{realmai_copy}")
        try:
            # Backups may predate columns introduced by newer application code.
            # Reconcile only the temporary snapshot, never the supplied source DB.
            ensure_schema(engine)
            session_factory = get_session_factory(engine)
            from admin_server import get_player_character_detail

            with sqlite3.connect(vk_copy) as vk_db:
                rows = vk_db.execute(
                    """SELECT id, vk_user_id, data FROM characters
                       WHERE active = 1 ORDER BY id"""
                ).fetchall()
                try:
                    peer_rows = vk_db.execute(
                        "SELECT peer_id, campaign_id FROM realm_vk_campaigns ORDER BY peer_id"
                    ).fetchall()
                except sqlite3.OperationalError as exc:
                    if "no such table" in str(exc).lower():
                        peer_rows = []
                    else:
                        raise

            for character_id, owner_id, raw_data in rows:
                unified = from_vk_character_data(
                    character_id, raw_data, owner_id=owner_id
                )
                legacy = get_player_character_detail(int(character_id))
                if legacy is None:
                    character_reports.append({
                        "entity_id": unified.character_id,
                        "matches": False,
                        "compared_fields": [],
                        "differences": [{"field": "legacy_view", "legacy_value": None,
                                         "unified_value": "available"}],
                    })
                    continue
                character_reports.append(_comparison_json(
                    compare_character_views(legacy, unified)
                ))

            if peer_id is not None:
                peer_rows = [row for row in peer_rows if int(row[0]) == peer_id]

            session = session_factory()
            try:
                for bound_peer_id, campaign_id in peer_rows:
                    snapshot = load_vk_campaign_state(
                        int(bound_peer_id), session_factory, vk_db_path=str(vk_copy)
                    )
                    if snapshot is None:
                        campaign_reports.append({
                            "entity_id": f"realm-campaign:{campaign_id}",
                            "matches": False,
                            "compared_fields": [],
                            "differences": [{"field": "campaign_snapshot",
                                             "legacy_value": "bound",
                                             "unified_value": None}],
                        })
                        continue

                    campaign = session.get(CampaignRow, str(campaign_id))
                    if campaign is None:
                        campaign_reports.append({
                            "entity_id": f"realm-campaign:{campaign_id}",
                            "matches": False,
                            "compared_fields": [],
                            "differences": [{
                                "field": "campaign_reference",
                                "legacy_value": str(campaign_id),
                                "unified_value": None,
                            }],
                        })
                        continue
                    locations = session.execute(
                        select(LocationRow).where(
                            LocationRow.campaign_id == str(campaign_id)
                        )
                    ).scalars().all()
                    npcs = session.execute(
                        select(NPCRow).where(
                            NPCRow.campaign_id == str(campaign_id)
                        )
                    ).scalars().all()
                    legacy = _legacy_campaign_view(campaign, locations, npcs)
                    comparison = compare_campaign_views(legacy, snapshot)
                    report = _comparison_json(comparison)
                    report["vk_peer_id"] = int(bound_peer_id)
                    campaign_reports.append(report)
                realm_campaign_ids = {
                    str(value) for value in session.execute(
                        select(CampaignRow.id)
                    ).scalars().all()
                }
                scoped_campaign_ids = {
                    str(campaign_id) for _, campaign_id in peer_rows
                }
                if peer_id is None:
                    scoped_campaign_ids = realm_campaign_ids
                with sqlite3.connect(vk_copy) as audit_db:
                    campaign_integrity = _campaign_integrity_snapshot(
                        audit_db,
                        scoped_campaign_ids,
                        check_orphans=peer_id is None,
                    )
            finally:
                session.close()
        finally:
            engine.dispose()
            characters.DB_PATH = previous_db_path

    all_reports = character_reports + campaign_reports
    mismatch_count = sum(not report["matches"] for report in all_reports)
    return {
        "schema_version": 2,
        "mode": "read_only_snapshot",
        "source_databases_modified": False,
        "characters_checked": len(character_reports),
        "campaigns_checked": len(campaign_reports),
        "campaign_integrity": campaign_integrity,
        "entities_with_differences": mismatch_count + int(campaign_integrity["integrity_errors"]),
        "characters": character_reports,
        "campaigns": campaign_reports,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vk-db", default="campaign.db", help="Path to campaign.db")
    parser.add_argument("--realmai-db", default="data/realmai.db", help="Path to data/realmai.db")
    parser.add_argument("--peer-id", type=int, help="Limit campaign audit to one VK peer")
    parser.add_argument("--output", help="Optional JSON report path")
    args = parser.parse_args()

    try:
        report = run_audit(
            args.vk_db, args.realmai_db, peer_id=args.peer_id
        )
    except Exception as exc:
        print(f"Audit failed: {exc}", file=sys.stderr)
        return 2

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
        print(f"Report written: {output.resolve()}")
    else:
        print(rendered)

    print(
        f"Checked {report['characters_checked']} characters and "
        f"{report['campaigns_checked']} campaigns; "
        f"{report['entities_with_differences']} entities have differences."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
