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

        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE realm_vk_campaigns SET campaign_id = ? WHERE peer_id = ?",
                ("campaign-b", 2000000001),
            )
        save_message(2000000001, "user", "Сообщение из кампании Б", self.db_path)

        self.assertEqual(
            get_history(2000000001, db_path=self.db_path),
            [("user", "Сообщение из кампании Б")],
        )

        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE realm_vk_campaigns SET campaign_id = ? WHERE peer_id = ?",
                ("campaign-a", 2000000001),
            )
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

    def test_world_facts_are_campaign_scoped(self) -> None:
        add_world_fact(2000000001, "событие", "Факт кампании А", self.db_path)
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE realm_vk_campaigns SET campaign_id = ? WHERE peer_id = ?",
                ("campaign-b", 2000000001),
            )
        self.assertEqual(get_world_facts(2000000001, self.db_path), "Подтверждённых фактов пока нет.")
        add_world_fact(2000000001, "событие", "Факт кампании Б", self.db_path)
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE realm_vk_campaigns SET campaign_id = ? WHERE peer_id = ?",
                ("campaign-a", 2000000001),
            )
        self.assertIn("Факт кампании А", get_world_facts(2000000001, self.db_path))
        self.assertNotIn("Факт кампании Б", get_world_facts(2000000001, self.db_path))


if __name__ == "__main__":
    unittest.main()
