"""Repair misspelled dangling location connections in realmai.db.

Generated/imported graphs could store typo exits («Ворнец» instead of
«Воронец») that never got canonicalised, so the graph validator warned
on every session persist. This one-off migration rewrites each dangling
connection to the closest existing location name (see
``bot.world_navigation.repair_misspelled_connections``).

Examples:
    python scripts/repair_location_links.py
    python scripts/repair_location_links.py --realmai-db data/realmai.db --dry-run
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def repair(db_url: str, *, dry_run: bool = False, renames=None, links=None,
           drop_present=None) -> list[str]:
    from db.database import get_engine, get_session_factory
    from db.models import CampaignRow, LocationRow, NPCRow
    from db.repositories.location_repo import LocationRepository
    from bot.world_navigation import repair_misspelled_connections
    from sqlalchemy import select, update

    renames = renames or {}
    links = links or []
    drop_present = drop_present or []
    engine = get_engine(db_url)
    factory = get_session_factory(engine)
    lines: list[str] = []
    with factory() as db:
        campaign_ids = list(
            db.execute(select(CampaignRow.id)).scalars().all()
        )
        repo = LocationRepository(db)
        for campaign_id in campaign_ids:
            campaign_id = str(campaign_id)
            # Renames first so later steps use canonical names everywhere.
            for old, new in renames.items():
                if repo.get_by_name(old, campaign_id) is None:
                    continue
                db.execute(update(LocationRow).where(
                    LocationRow.campaign_id == campaign_id,
                    LocationRow.name == old,
                ).values(name=new))
                db.execute(update(NPCRow).where(
                    NPCRow.campaign_id == campaign_id,
                    NPCRow.location_name == old,
                ).values(location_name=new))
                db.execute(update(CampaignRow).where(
                    CampaignRow.id == campaign_id,
                    CampaignRow.current_location == old,
                ).values(current_location=new))
                for loc in repo.list_by_campaign(campaign_id):
                    replaced = [
                        new if conn.casefold() == old.casefold() else conn
                        for conn in loc.connections
                    ]
                    if replaced != list(loc.connections):
                        loc.connections = replaced
                        repo.upsert(loc, campaign_id)
                db.flush()
                lines.append(f"campaign={campaign_id} rename location {old!r} -> {new!r}")
            before = repo.validate_campaign_graph(campaign_id)
            changes = repair_misspelled_connections(repo, campaign_id)
            for location, old, new in changes:
                lines.append(
                    f"campaign={campaign_id} {location}: {old!r} -> {new!r}"
                    if new else
                    f"campaign={campaign_id} {location}: drop self-link {old!r}"
                )
            for left_name, right_name in links:
                left = repo.get_by_name(left_name, campaign_id)
                right = repo.get_by_name(right_name, campaign_id)
                if left is None or right is None:
                    continue
                linked = False
                if right_name not in left.connections:
                    left.connections = [*left.connections, right_name]
                    repo.upsert(left, campaign_id)
                    linked = True
                if left_name not in right.connections:
                    right.connections = [*right.connections, left_name]
                    repo.upsert(right, campaign_id)
                    linked = True
                if linked:
                    lines.append(f"campaign={campaign_id} link {left_name!r} <-> {right_name!r}")
            for location_name, npc_name in drop_present:
                loc = repo.get_by_name(location_name, campaign_id)
                if loc is None:
                    continue
                kept = [
                    entry for entry in loc.npcs_present
                    if entry.casefold() != npc_name.casefold()
                ]
                if kept != list(loc.npcs_present):
                    loc.npcs_present = kept
                    repo.upsert(loc, campaign_id)
                    lines.append(
                        f"campaign={campaign_id} {location_name}: drop present {npc_name!r}"
                    )
            db.flush()
            after = repo.validate_campaign_graph(campaign_id)
            if before or after:
                lines.append(
                    f"campaign={campaign_id} graph issues: {len(before)} -> {len(after)}"
                )
                for issue in after:
                    lines.append(f"  remaining: {issue}")
        if dry_run:
            db.rollback()
        else:
            db.commit()
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Canonicalise misspelled dangling location connections"
    )
    parser.add_argument(
        "--realmai-db", default=str(ROOT / "data" / "realmai.db"),
        help="Path to realmai.db (default: data/realmai.db)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report only, no writes")
    parser.add_argument("--rename", action="append", default=[], metavar="OLD=NEW",
                        help="Rename a location (and its references); repeatable")
    parser.add_argument("--link", action="append", default=[], metavar="A=B",
                        help="Ensure a bidirectional connection A <-> B; repeatable")
    parser.add_argument("--drop-present", action="append", default=[], metavar="LOC=NPC",
                        help="Remove NPC from a location's npcs_present; repeatable")
    args = parser.parse_args()

    def _pairs(values, flag):
        result = []
        for value in values:
            if "=" not in value:
                parser.error(f"{flag} expects OLD=NEW, got {value!r}")
            left, right = value.split("=", 1)
            result.append((left.strip(), right.strip()))
        return result

    path = Path(args.realmai_db).expanduser().resolve()
    if not path.is_file():
        print(f"Database not found: {path}", file=sys.stderr)
        return 1
    for line in repair(
        f"sqlite:///{path}",
        dry_run=args.dry_run,
        renames=dict(_pairs(args.rename, "--rename")),
        links=_pairs(args.link, "--link"),
        drop_present=_pairs(args.drop_present, "--drop-present"),
    ):
        print(line)
    print("dry-run: no changes written" if args.dry_run else "repair committed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
