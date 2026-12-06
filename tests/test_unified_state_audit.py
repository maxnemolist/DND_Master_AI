"""End-to-end tests for the isolated unified-state audit command."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.audit_unified_state import run_audit


class UnifiedStateAuditTests(unittest.TestCase):
    def test_audit_uses_snapshots_and_reports_matching_character_and_campaign(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            vk_db_path = root / "campaign.db"
            realmai_db_path = root / "realmai.db"

            with sqlite3.connect(vk_db_path) as db:
                db.execute(
                    """CREATE TABLE characters (
                        id INTEGER PRIMARY KEY,
                        vk_user_id INTEGER NOT NULL,
                        name TEXT NOT NULL,
                        data TEXT NOT NULL,
                        pdf_hash TEXT NOT NULL,
                        active INTEGER NOT NULL DEFAULT 1
                    )"""
                )
                db.execute(
                    """CREATE TABLE realm_vk_campaigns (
                        peer_id INTEGER PRIMARY KEY,
                        campaign_id TEXT NOT NULL UNIQUE
                    )"""
                )
                character_data = {
                    "name": "Илара",
                    "hp": "9/20",
                    "max_hp": "20",
                    "armor_class": "14",
                    "game_state": {"current_hp": 9, "max_hp": 20},
                }
                db.execute(
                    """INSERT INTO characters
                       (id, vk_user_id, name, data, pdf_hash, active)
                       VALUES (?, ?, ?, ?, ?, 1)""",
                    (4, 123, "Илара", json.dumps(character_data), "pdf-hash"),
                )
                db.execute(
                    "INSERT INTO realm_vk_campaigns(peer_id, campaign_id) VALUES (?, ?)",
                    (77, "campaign-1"),
                )
                db.execute("""
                    CREATE TABLE campaign_character_states (
                        campaign_id TEXT, vk_user_id INTEGER, character_id INTEGER,
                        state_json TEXT
                    )
                """)
                db.execute("""
                    CREATE TABLE campaign_active_characters (
                        campaign_id TEXT, vk_user_id INTEGER, character_id INTEGER
                    )
                """)
                db.execute("""
                    CREATE TABLE campaign_messages (
                        id INTEGER PRIMARY KEY, campaign_id TEXT, peer_id INTEGER,
                        role TEXT, content TEXT
                    )
                """)
                db.execute("""
                    CREATE TABLE campaign_world_facts (
                        id INTEGER PRIMARY KEY, campaign_id TEXT, peer_id INTEGER,
                        category TEXT, fact TEXT
                    )
                """)
                db.execute(
                    """INSERT INTO campaign_character_states
                       VALUES (?, ?, ?, ?)""",
                    ("campaign-1", 123, 4, json.dumps({"current_hp": 9, "max_hp": 20})),
                )
                db.execute(
                    "INSERT INTO campaign_active_characters VALUES (?, ?, ?)",
                    ("campaign-1", 123, 4),
                )
                db.execute(
                    """INSERT INTO campaign_messages
                       (campaign_id, peer_id, role, content)
                       VALUES (?, ?, ?, ?)""",
                    ("campaign-1", 77, "user", "Привет"),
                )
                db.execute(
                    """INSERT INTO campaign_world_facts
                       (campaign_id, peer_id, category, fact)
                       VALUES (?, ?, ?, ?)""",
                    ("campaign-1", 77, "место", "Маяк"),
                )

            # Simulate a pre-upgrade RealmAI backup: campaigns.status and
            # newer location columns do not exist yet.
            with sqlite3.connect(realmai_db_path) as db:
                db.execute("""
                    CREATE TABLE campaigns (
                        id VARCHAR PRIMARY KEY,
                        name VARCHAR NOT NULL,
                        created_at DATETIME NOT NULL,
                        player_names JSON,
                        current_location VARCHAR,
                        interaction_count INTEGER,
                        combat_state_json TEXT
                    )
                """)
                db.execute(
                    """INSERT INTO campaigns
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "campaign-1", "Серый берег", "2026-12-01 10:00:00",
                        json.dumps(["Илара"]), "Маяк", 3, None,
                    ),
                )
                db.execute("""
                    CREATE TABLE locations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        campaign_id VARCHAR NOT NULL,
                        name VARCHAR NOT NULL
                    )
                """)
                db.execute(
                    "INSERT INTO locations (campaign_id, name) VALUES (?, ?)",
                    ("campaign-1", "Маяк"),
                )

            report = run_audit(vk_db_path, realmai_db_path, peer_id=77)

            with sqlite3.connect(vk_db_path) as db:
                original_character_count = db.execute(
                    "SELECT COUNT(*) FROM characters"
                ).fetchone()[0]
                original_binding_count = db.execute(
                    "SELECT COUNT(*) FROM realm_vk_campaigns"
                ).fetchone()[0]
            with sqlite3.connect(realmai_db_path) as db:
                original_campaign_columns = {
                    row[1] for row in db.execute("PRAGMA table_info(campaigns)")
                }
                original_has_schema_version = db.execute(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type='table' AND name='schema_version'"
                ).fetchone()[0]

        self.assertEqual(report["mode"], "read_only_snapshot")
        self.assertFalse(report["source_databases_modified"])
        self.assertEqual(report["characters_checked"], 1)
        self.assertEqual(report["campaigns_checked"], 1)
        self.assertEqual(report["entities_with_differences"], 0)
        self.assertEqual(report["campaign_integrity"]["character_state_rows_checked"], 1)
        self.assertEqual(report["campaign_integrity"]["active_character_rows_checked"], 1)
        self.assertEqual(report["campaign_integrity"]["campaign_memory_rows"]["campaign_messages"], 1)
        self.assertEqual(report["campaign_integrity"]["campaign_memory_rows"]["campaign_world_facts"], 1)
        self.assertEqual(report["campaign_integrity"]["integrity_errors"], 0)
        self.assertTrue(report["characters"][0]["matches"])
        self.assertTrue(report["campaigns"][0]["matches"])
        self.assertEqual(original_character_count, 1)
        self.assertEqual(original_binding_count, 1)
        self.assertNotIn("status", original_campaign_columns)
        self.assertEqual(original_has_schema_version, 0)


if __name__ == "__main__":
    unittest.main()
