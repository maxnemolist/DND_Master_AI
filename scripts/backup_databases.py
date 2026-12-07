"""Create consistent SQLite backups before campaign-state upgrades.

Examples:
    python scripts/backup_databases.py \
        --vk-db campaign.db --realmai-db data/realmai.db
    python scripts/backup_databases.py restore backups/20261206T120000Z \
        --vk-db campaign.db --realmai-db data/realmai.db
"""
from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def backup_database(source_path: str | Path, destination_path: str | Path) -> Path:
    source = Path(source_path).expanduser().resolve()
    destination = Path(destination_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Database not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_uri = source.as_uri() + "?mode=ro"
    with sqlite3.connect(source_uri, uri=True) as source_db:
        with sqlite3.connect(destination) as backup_db:
            source_db.backup(backup_db)
            result = backup_db.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise RuntimeError(
                    f"Backup integrity check failed for {source}: {result}"
                )
    return destination


def backup_databases(
    vk_db: str | Path,
    realmai_db: str | Path,
    output_dir: str | Path = "backups",
    timestamp: str | None = None,
) -> dict[str, str]:
    vk_source = Path(vk_db).expanduser().resolve()
    realmai_source = Path(realmai_db).expanduser().resolve()
    missing = [str(path) for path in (vk_source, realmai_source) if not path.is_file()]
    if missing:
        raise FileNotFoundError("Database(s) not found: " + ", ".join(missing))
    stamp = timestamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder = Path(output_dir).expanduser().resolve() / stamp
    folder.mkdir(parents=True, exist_ok=False)
    vk_backup = backup_database(vk_source, folder / "campaign.db")
    realmai_backup = backup_database(realmai_source, folder / "realmai.db")
    return {
        "backup_dir": str(folder),
        "campaign_db": str(vk_backup),
        "realmai_db": str(realmai_backup),
    }


def _integrity_ok(path: Path) -> bool:
    try:
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.Error:
        return False
    return bool(row and row[0] == "ok")


def restore_databases(
    backup_dir: str | Path,
    vk_db: str | Path = "campaign.db",
    realmai_db: str | Path = "data/realmai.db",
    output_dir: str | Path = "backups",
    timestamp: str | None = None,
) -> dict[str, str | None]:
    """Restore both databases from a backup folder after integrity checks.

    Existing live databases are first copied to a ``pre-restore`` safety
    backup, so a restore is itself reversible. Corrupt or missing backup
    files abort the restore before anything is overwritten.
    """
    import os

    folder = Path(backup_dir).expanduser().resolve()
    pairs = [
        (folder / "campaign.db", Path(vk_db).expanduser().resolve()),
        (folder / "realmai.db", Path(realmai_db).expanduser().resolve()),
    ]
    missing = [str(src) for src, _ in pairs if not src.is_file()]
    if missing:
        raise FileNotFoundError("Backup database(s) not found: " + ", ".join(missing))
    for source, _target in pairs:
        if not _integrity_ok(source):
            raise RuntimeError(f"Backup integrity check failed, restore aborted: {source}")

    stamp = timestamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safety_dir: Path | None = None
    existing = [(src, dst) for src, dst in pairs if dst.is_file()]
    if existing:
        safety_dir = (
            Path(output_dir).expanduser().resolve() / f"pre-restore-{stamp}"
        )
        safety_dir.mkdir(parents=True, exist_ok=False)
        for source, target in existing:
            backup_database(target, safety_dir / target.name)

    restored: dict[str, str | None] = {
        "restored_from": str(folder),
        "safety_backup_dir": str(safety_dir) if safety_dir else None,
    }
    for source, target in pairs:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".restore-tmp")
        try:
            if temporary.exists():
                temporary.unlink()
            backup_database(source, temporary)
            if not _integrity_ok(temporary):
                raise RuntimeError(f"Restored copy failed integrity check: {source}")
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        restored[target.name] = str(target)
    return restored


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", nargs="?", choices=["backup", "restore"], default="backup",
        help="backup (default) creates backups; restore overwrites live DBs from a backup folder",
    )
    parser.add_argument("backup_dir", nargs="?", help="backup folder (restore only)")
    parser.add_argument("--vk-db", default="campaign.db")
    parser.add_argument("--realmai-db", default="data/realmai.db")
    parser.add_argument("--output-dir", default="backups")
    args = parser.parse_args()
    if args.command == "restore":
        if not args.backup_dir:
            parser.error("restore requires a backup folder argument")
        result = restore_databases(
            args.backup_dir,
            vk_db=args.vk_db,
            realmai_db=args.realmai_db,
            output_dir=args.output_dir,
        )
    else:
        result = backup_databases(
            args.vk_db, args.realmai_db, output_dir=args.output_dir
        )
    for name, path in result.items():
        print(f"{name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
