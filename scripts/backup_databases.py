"""Create consistent SQLite backups before campaign-state upgrades.

Example:
    python scripts/backup_databases.py \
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vk-db", default="campaign.db")
    parser.add_argument("--realmai-db", default="data/realmai.db")
    parser.add_argument("--output-dir", default="backups")
    args = parser.parse_args()
    result = backup_databases(
        args.vk_db, args.realmai_db, output_dir=args.output_dir
    )
    for name, path in result.items():
        print(f"{name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
