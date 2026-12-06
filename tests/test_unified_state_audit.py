"""End-to-end tests for the isolated unified-state audit command."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from db.database import Base, get_engine, get_session_factory
from db.models import CampaignRow, LocationRow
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

            engine = get_engine(f"sqlite:///{realmai_db_path}")
            try:
                Base.metadata.create_all(engine)
                factory = get_session_factory(engine)
                session = factory()
                session.add(CampaignRow(
                    id="campaign-1",
                    name="Серый берег",
                    created_at=datetime(2026, 12, 1, 10, 0),
                    player_names=["Илара"],
                    current_location="Маяк",
                    interaction_count=3,
                    combat_state_json=None,
                ))
                session.add(LocationRow(
                    campaign_id="campaign-1",
                    name="Маяк",
                    description="Старый маяк на берегу.",
                    arrival_hook="",
                    connections=[],
                    exit_aliases={},
                    npcs_present=[],
                    items_available=[],
                    item_descriptions={},
                    state_flags={},
                    unlocked_exits=[],
                    generated=True,
                    combat_zones=[],
                    combat_triggers={},
                    npc_roles={},
                ))
                session.commit()
                session.close()

                report = run_audit(vk_db_path, realmai_db_path, peer_id=77)

                with sqlite3.connect(vk_db_path) as db:
                    original_character_count = db.execute(
                        "SELECT COUNT(*) FROM characters"
                    ).fetchone()[0]
                    original_binding_count = db.execute(
                        "SELECT COUNT(*) FROM realm_vk_campaigns"
                    ).fetchone()[0]
            finally:
                engine.dispose()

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


if __name__ == "__main__":
    unittest.main()
