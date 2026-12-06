from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path


from scripts.backup_databases import backup_database, backup_databases


def _create_db(path: Path, value: str) -> None:
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sample (value TEXT NOT NULL)")
        db.execute("INSERT INTO sample(value) VALUES (?)", (value,))


def test_backup_databases_create_consistent_independent_copies(tmp_path):
    vk_db = tmp_path / "campaign.db"
    realmai_db = tmp_path / "realmai.db"
    _create_db(vk_db, "vk")
    _create_db(realmai_db, "realmai")

    result = backup_databases(
        vk_db,
        realmai_db,
        output_dir=tmp_path / "backups",
        timestamp="test-run",
    )
    assert Path(result["campaign_db"]).is_file()
    assert Path(result["realmai_db"]).is_file()

    with sqlite3.connect(result["campaign_db"]) as db:
        assert db.execute("SELECT value FROM sample").fetchone() == ("vk",)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with sqlite3.connect(result["realmai_db"]) as db:
        assert db.execute("SELECT value FROM sample").fetchone() == ("realmai",)

    # Backup must not modify either source.
    with sqlite3.connect(vk_db) as db:
        assert db.execute("SELECT value FROM sample").fetchone() == ("vk",)
    with sqlite3.connect(realmai_db) as db:
        assert db.execute("SELECT value FROM sample").fetchone() == ("realmai",)


def test_backup_refuses_to_overwrite_an_existing_backup_directory(tmp_path):
    vk_db = tmp_path / "campaign.db"
    realmai_db = tmp_path / "realmai.db"
    _create_db(vk_db, "vk")
    _create_db(realmai_db, "realmai")
    output = tmp_path / "backups"
    output.mkdir()
    (output / "fixed").mkdir()

    with unittest.TestCase().assertRaises(FileExistsError):
        backup_databases(vk_db, realmai_db, output_dir=output, timestamp="fixed")


def test_backup_rejects_missing_database(tmp_path):
    with unittest.TestCase().assertRaises(FileNotFoundError):
        backup_database(tmp_path / "missing.db", tmp_path / "backup.db")
