"""Full-text campaign memory search (Stage 3): FTS5 index over campaign
messages/facts, scoped per campaign, trigram matching for Russian stems.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import campaign_memory, characters


class CampaignMemorySearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()
        characters.init_characters()
        campaign_memory.bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        campaign_memory.bind_peer_to_campaign(9002, "campaign-b", self.db_path)

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_search_finds_fact_by_russian_stem(self):
        campaign_memory.add_world_fact(
            9001, "мир", "Староста спрятал ключ от колодца под камнем у дороги.",
            self.db_path,
        )
        # Query word form differs from stored inflection (колодца).
        hits = campaign_memory.search_campaign_memory(
            "campaign-a", "где ключ от колодца?", db_path=self.db_path
        )
        self.assertTrue(hits)
        self.assertIn("колодца", hits[0]["text"])
        self.assertEqual(hits[0]["source"], "fact")

    def test_search_is_scoped_to_campaign(self):
        campaign_memory.add_world_fact(
            9001, "мир", "Секретный код от ворот — семьсот семь.", self.db_path
        )
        campaign_memory.add_world_fact(
            9002, "мир", "Секретный код от ворот — совсем другой.", self.db_path
        )
        hits_a = campaign_memory.search_campaign_memory(
            "campaign-a", "код ворот", db_path=self.db_path
        )
        self.assertTrue(all("семьсот" in h["text"] for h in hits_a))
        hits_b = campaign_memory.search_campaign_memory(
            "campaign-b", "код ворот", db_path=self.db_path
        )
        self.assertTrue(all("другой" in h["text"] for h in hits_b))

    def test_new_messages_are_indexed_by_trigger(self):
        campaign_memory.save_message(
            9001, "user", "Я обыскал старый маяк на скале.", self.db_path
        )
        hits = campaign_memory.search_campaign_memory(
            "campaign-a", "маяк скале", db_path=self.db_path
        )
        self.assertTrue(hits)
        self.assertEqual(hits[0]["source"], "message")

    def test_empty_query_and_no_match_return_empty(self):
        campaign_memory.save_message(9001, "user", "Просто текст про лес.", self.db_path)
        self.assertEqual(
            campaign_memory.search_campaign_memory(
                "campaign-a", "а б", db_path=self.db_path
            ),
            [],
        )
        self.assertEqual(
            campaign_memory.search_campaign_memory(
                "campaign-a", "несуществующееслово", db_path=self.db_path
            ),
            [],
        )

    def test_format_memory_hits(self):
        self.assertEqual(campaign_memory.format_memory_hits([]), "")
        rendered = campaign_memory.format_memory_hits(
            [{"text": "факт про ключ", "source": "fact", "source_id": 1}]
        )
        self.assertIn("факт про ключ", rendered)

    def test_v3_migration_rebuilds_index_with_backfill(self):
        campaign_memory.add_world_fact(
            9001, "мир", "Забытый факт про старый маяк.", self.db_path
        )
        # Simulate a v2 database without the FTS index.
        with sqlite3.connect(self.db_path) as db:
            db.execute("DROP TABLE campaign_memory_fts")
            db.execute(
                "UPDATE schema_meta SET value = '2' WHERE key = 'schema_version'"
            )
        characters.init_characters()
        with sqlite3.connect(self.db_path) as db:
            stamp = db.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        self.assertEqual(stamp, "3")
        hits = campaign_memory.search_campaign_memory(
            "campaign-a", "маяк", db_path=self.db_path
        )
        self.assertTrue(hits)
        self.assertIn("маяк", hits[0]["text"])


if __name__ == "__main__":
    unittest.main()
