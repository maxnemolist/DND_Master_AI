from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.campaign_memory import (
    _ensure_campaign_tables,
    get_history,
    get_world_facts,
    migrate_peer_memory,
    save_message,
    add_world_fact,
    bind_peer_to_campaign,
)


class CampaignMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "campaign.db")
        with sqlite3.connect(self.db_path) as db:
            _ensure_campaign_tables(db)
            db.execute(
                "INSERT INTO realm_vk_campaigns(peer_id, campaign_id) VALUES (?, ?)",
                (2000000001, "campaign-a"),
            )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_history_is_restored_when_switching_a_b_a(self) -> None:
        save_message(2000000001, "user", "Сообщение из кампании А", self.db_path)
        save_message(2000000001, "assistant", "Ответ кампании А", self.db_path)

        bind_peer_to_campaign(2000000001, "campaign-b", self.db_path)
        save_message(2000000001, "user", "Сообщение из кампании Б", self.db_path)

        self.assertEqual(
            get_history(2000000001, db_path=self.db_path),
            [("user", "Сообщение из кампании Б")],
        )

        bind_peer_to_campaign(2000000001, "campaign-a", self.db_path)
        self.assertEqual(
            get_history(2000000001, db_path=self.db_path),
            [
                ("user", "Сообщение из кампании А"),
                ("assistant", "Ответ кампании А"),
            ],
        )

    def test_legacy_history_is_migrated_without_deleting_source_rows(self) -> None:
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "INSERT INTO messages(peer_id, role, content) VALUES (?, ?, ?)",
                (2000000001, "user", "Старая история"),
            )
        migrate_peer_memory(2000000001, "campaign-a", self.db_path)
        self.assertEqual(
            get_history(2000000001, db_path=self.db_path),
            [("user", "Старая история")],
        )
        with sqlite3.connect(self.db_path) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM messages WHERE peer_id = ?",
                (2000000001,),
            ).fetchone()[0]
        self.assertEqual(count, 1)


    def test_atomic_switch_preserves_legacy_memory_under_previous_campaign(self) -> None:
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "INSERT INTO messages(peer_id, role, content) VALUES (?, ?, ?)",
                (2000000001, "user", "Последняя сцена А из legacy"),
            )
            db.execute(
                "INSERT INTO world_facts(category, fact, peer_id) VALUES (?, ?, ?)",
                ("событие", "Старый факт А", 2000000001),
            )

        previous, displaced = bind_peer_to_campaign(2000000001, "campaign-b", self.db_path)
        self.assertEqual(previous, "campaign-a")
        self.assertIsNone(displaced)
        self.assertEqual(
            get_history(2000000001, db_path=self.db_path),
            [],
        )
        self.assertEqual(
            get_world_facts(2000000001, self.db_path),
            "Подтверждённых фактов пока нет.",
        )

        with sqlite3.connect(self.db_path) as db:
            old_history = db.execute(
                "SELECT role, content FROM campaign_messages WHERE campaign_id = ?",
                ("campaign-a",),
            ).fetchall()
            old_facts = db.execute(
                "SELECT fact FROM campaign_world_facts WHERE campaign_id = ?",
                ("campaign-a",),
            ).fetchall()
            legacy_count = db.execute(
                "SELECT COUNT(*) FROM messages WHERE peer_id = ?",
                (2000000001,),
            ).fetchone()[0]
        self.assertEqual(old_history, [("user", "Последняя сцена А из legacy")])
        self.assertEqual(old_facts, [("Старый факт А",)])
        self.assertEqual(legacy_count, 1)

    def test_first_bind_imports_legacy_history_into_new_campaign(self) -> None:
        peer = 2000000001
        with sqlite3.connect(self.db_path) as db:
            db.execute("DELETE FROM realm_vk_campaigns WHERE peer_id = ?", (peer,))
            db.execute(
                "INSERT INTO messages(peer_id, role, content) VALUES (?, ?, ?)",
                (peer, "user", "Существовавший до первой кампании диалог"),
            )
        previous, displaced = bind_peer_to_campaign(peer, "campaign-first", self.db_path)
        self.assertIsNone(previous)
        self.assertIsNone(displaced)
        self.assertEqual(
            get_history(peer, db_path=self.db_path),
            [("user", "Существовавший до первой кампании диалог")],
        )

    def test_campaign_binding_does_not_cross_peer_context(self) -> None:
        peer_a, peer_b = 2000000001, 2000000002
        bind_peer_to_campaign(peer_b, "campaign-b", self.db_path)
        save_message(peer_a, "user", "Только для A", self.db_path)
        save_message(peer_b, "user", "Только для B", self.db_path)
        self.assertEqual(get_history(peer_a, db_path=self.db_path), [("user", "Только для A")])
        self.assertEqual(get_history(peer_b, db_path=self.db_path), [("user", "Только для B")])


    def test_campaign_transfer_preserves_displaced_peer_legacy_memory(self) -> None:
        peer_a, peer_b = 2000000001, 2000000002
        bind_peer_to_campaign(peer_b, "campaign-b", self.db_path)
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "INSERT INTO messages(peer_id, role, content) VALUES (?, ?, ?)",
                (peer_b, "user", "Последняя сцена перед передачей"),
            )
        previous, displaced = bind_peer_to_campaign(peer_a, "campaign-b", self.db_path)
        self.assertEqual(previous, "campaign-a")
        self.assertEqual(displaced, peer_b)
        with sqlite3.connect(self.db_path) as db:
            rows = db.execute(
                "SELECT role, content FROM campaign_messages WHERE campaign_id = ?",
                ("campaign-b",),
            ).fetchall()
            binding = db.execute(
                "SELECT peer_id FROM realm_vk_campaigns WHERE campaign_id = ?",
                ("campaign-b",),
            ).fetchone()
        self.assertEqual(rows, [("user", "Последняя сцена перед передачей")])
        self.assertEqual(binding, (peer_a,))


    def test_failed_campaign_switch_rolls_back_memory_migration_and_binding(self) -> None:
        peer = 2000000001
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "INSERT INTO messages(peer_id, role, content) VALUES (?, ?, ?)",
                (peer, "user", "Не должна потеряться последняя сцена"),
            )
            db.execute("""
                CREATE TRIGGER reject_campaign_binding
                BEFORE INSERT ON realm_vk_campaigns
                BEGIN
                    SELECT RAISE(ABORT, 'simulated binding failure');
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            bind_peer_to_campaign(peer, "campaign-b", self.db_path)

        with sqlite3.connect(self.db_path) as db:
            binding = db.execute(
                "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
                (peer,),
            ).fetchone()
            migrated = db.execute(
                "SELECT COUNT(*) FROM campaign_messages WHERE campaign_id = ?",
                ("campaign-a",),
            ).fetchone()[0]
            legacy = db.execute(
                "SELECT COUNT(*) FROM messages WHERE peer_id = ?",
                (peer,),
            ).fetchone()[0]
        self.assertEqual(binding, ("campaign-a",))
        self.assertEqual(migrated, 0)
        self.assertEqual(legacy, 1)

    def test_world_facts_are_campaign_scoped(self) -> None:
        add_world_fact(2000000001, "событие", "Факт кампании А", self.db_path)
        bind_peer_to_campaign(2000000001, "campaign-b", self.db_path)
        self.assertEqual(get_world_facts(2000000001, self.db_path), "Подтверждённых фактов пока нет.")
        add_world_fact(2000000001, "событие", "Факт кампании Б", self.db_path)
        bind_peer_to_campaign(2000000001, "campaign-a", self.db_path)
        self.assertIn("Факт кампании А", get_world_facts(2000000001, self.db_path))
        self.assertNotIn("Факт кампании Б", get_world_facts(2000000001, self.db_path))


if __name__ == "__main__":
    unittest.main()
