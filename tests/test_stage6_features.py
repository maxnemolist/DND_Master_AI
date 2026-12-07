"""Stage 6: turn snapshots/undo substrate (campaign package), session
recap chronicle, and portable campaign export/import.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import campaign_memory, campaign_package, economy, recap, snapshots, turn_queue
from app.campaign_memory import bind_peer_to_campaign, create_quest
from db.database import get_engine, get_session_factory, init_db
from db.models import CampaignRow, LocationRow, NPCRow
from db.repositories.campaign_repo import CampaignRepository
from world.campaign import Campaign


class Stage6Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vk_path = str(Path(self.tmp.name) / "campaign.db")
        self.patches = [
            patch("app.characters.DB_PATH", self.vk_path),
            patch("app.economy.DB_PATH", self.vk_path),
        ]
        for item in self.patches:
            item.start()
        with sqlite3.connect(self.vk_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY, vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL, data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL, active INTEGER DEFAULT 1
                )"""
            )
            db.execute(
                "INSERT INTO characters(id, vk_user_id, name, data, pdf_hash, active) "
                "VALUES (1, 100, 'Герой', ?, 'hash', 1)",
                (json.dumps({"game_state": {"gold": 35}}, ensure_ascii=False),),
            )
        from app import characters as characters_module

        characters_module.init_characters()
        bind_peer_to_campaign(9001, "campaign-a", self.vk_path)
        economy.init_economy()
        snapshots.init_snapshots()
        recap.init_recaps()

        self.engine = get_engine("sqlite:///:memory:")
        init_db(self.engine)
        self.factory = get_session_factory(self.engine)
        self.campaign = Campaign(name="Пепел и Корона")
        # The VK binding points at "campaign-a"; align the realm campaign id.
        self.campaign.id = "campaign-a"
        with self.factory() as db:
            CampaignRepository(db).save(self.campaign)
            db.add(LocationRow(
                campaign_id="campaign-a", name="Воронец",
                description="Город", connections=["Каменный Зуб"],
                npcs_present=["Староста"],
            ))
            db.add(NPCRow(
                campaign_id="campaign-a", name="Староста", race="Human",
                level=1, ability_scores={"STR": 10}, hp=10, max_hp=10, ac=10,
                disposition="neutral", description="Глава города",
            ))
            db.commit()
        campaign_memory.add_journal_entry(
            9001, "торговля", "Куплен факел за 1 зм.", self.vk_path
        )
        campaign_memory.save_message(9001, "user", "Иду к старосте", self.vk_path)
        campaign_memory.save_message(9001, "assistant", "Староста кивает.", self.vk_path)

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()

    def _location_name(self, campaign_id="campaign-a"):
        with self.factory() as db:
            row = db.query(LocationRow).filter_by(campaign_id=campaign_id).first()
            return row.name if row else None

    def _fact_count(self, campaign_id="campaign-a"):
        with sqlite3.connect(self.vk_path) as db:
            return db.execute(
                "SELECT COUNT(*) FROM campaign_world_facts WHERE campaign_id=?",
                (campaign_id,),
            ).fetchone()[0]


class CampaignPackageTests(Stage6Fixture):
    def test_snapshot_restore_reverts_realm_and_vk(self):
        package = campaign_package.dump_campaign(
            "campaign-a", self.factory, self.vk_path
        )
        # Mutate both worlds, as a bad turn would.
        with self.factory() as db:
            row = db.query(LocationRow).filter_by(campaign_id="campaign-a").first()
            row.name = "Ворнец-Опечатка"
            db.commit()
        campaign_memory.add_journal_entry(9001, "слух", "Ложный слух.", self.vk_path)
        self.assertEqual(self._fact_count(), 2)

        campaign_package.restore_snapshot(package, self.factory, self.vk_path)

        self.assertEqual(self._location_name(), "Воронец")
        self.assertEqual(self._fact_count(), 1)

    def test_import_creates_new_campaign_without_player_state(self):
        create_quest("campaign-a", "Найди ведро", giver_name="Староста", db_path=self.vk_path)
        package = campaign_package.dump_campaign(
            "campaign-a", self.factory, self.vk_path,
            include_characters=True,
        )
        result = campaign_package.import_package(
            package, self.factory, self.vk_path, name="Копия"
        )
        self.assertNotEqual(result["id"], "campaign-a")
        self.assertEqual(result["name"], "Копия")
        self.assertEqual(result["locations"], 1)
        self.assertEqual(result["quests"], 1)
        self.assertGreaterEqual(result["messages"], 2)
        self.assertEqual(self._location_name(result["id"]), "Воронец")
        with self.factory() as db:
            self.assertIsNotNone(db.get(CampaignRow, result["id"]))
        # Character overlay state is not part of a portable import.
        with sqlite3.connect(self.vk_path) as db:
            states = db.execute(
                "SELECT COUNT(*) FROM campaign_character_states WHERE campaign_id=?",
                (result["id"],),
            ).fetchone()[0]
        self.assertEqual(states, 0)

    def test_validate_rejects_garbage(self):
        self.assertTrue(campaign_package.validate_package("не объект"))
        self.assertTrue(campaign_package.validate_package({"format": "other"}))
        bad = {"format": "dnd-master-campaign", "version": 99,
               "realm": {"campaigns": [], "locations": []}}
        self.assertTrue(campaign_package.validate_package(bad))


class SnapshotTests(Stage6Fixture):
    def test_create_and_restore_latest_consumes_it(self):
        snapshot_id = snapshots.create_snapshot(
            9001, 100, self.factory, label="перед ходом"
        )
        self.assertIsNotNone(snapshot_id)
        campaign_memory.add_journal_entry(9001, "лут", "Найден меч.", self.vk_path)
        self.assertEqual(self._fact_count(), 2)

        restored = snapshots.restore_latest_snapshot(9001, self.factory)
        self.assertIsNotNone(restored)
        self.assertEqual(restored["snapshot_id"], snapshot_id)
        self.assertEqual(self._fact_count(), 1)
        # Consumed: a second undo finds nothing.
        self.assertIsNone(snapshots.restore_latest_snapshot(9001, self.factory))

    def test_snapshot_prunes_to_ten_per_peer(self):
        for _ in range(12):
            snapshots.create_snapshot(9001, 100, self.factory)
        self.assertEqual(len(snapshots.list_snapshots(9001)), 10)

    def test_no_campaign_no_snapshot(self):
        self.assertIsNone(snapshots.create_snapshot(424242, 100, self.factory))


class RecapTests(Stage6Fixture):
    def test_recap_includes_journal_and_quests_then_advances(self):
        create_quest("campaign-a", "Сходи к колодцу", giver_name="Староста", db_path=self.vk_path)
        first = recap.build_recap("campaign-a", current_location="Воронец")
        self.assertIn("Воронец", first["text"])
        self.assertIn("Куплен факел", first["text"])
        self.assertIn("Сходи к колодцу", first["text"])
        self.assertEqual(first["active_quests"], 1)

        second = recap.build_recap("campaign-a", current_location="Воронец")
        self.assertEqual(second["messages"], 0)
        self.assertIn("Новых событий", second["text"])

        recaps = recap.list_recaps("campaign-a")
        self.assertEqual(len(recaps), 2)


class TurnQueueUndoTests(Stage6Fixture):
    def test_clear_turns_for_peer(self):
        turn_queue.enqueue_turn(9001, 100, "осмотреться")
        turn_queue.enqueue_turn(9001, 200, "чужой ход")
        removed = turn_queue.clear_turns_for_peer(9001, 100)
        self.assertEqual(removed, 1)
        remaining = turn_queue.list_turns(9001, 200)
        self.assertEqual(len(remaining), 1)


class AdminPackageTests(Stage6Fixture):
    def test_admin_export_import_recap(self):
        import admin_server

        with patch.object(admin_server, "get_engine", return_value=self.engine), \
                patch.object(admin_server, "get_session_factory", return_value=self.factory):
            package = admin_server.export_campaign_package("campaign-a")
            self.assertEqual(package["format"], "dnd-master-campaign")
            self.assertEqual(len(package["realm"]["locations"]), 1)

            imported = admin_server.import_campaign_package_endpoint(
                {"package": package, "name": "Из панели"}
            )
            self.assertEqual(imported["name"], "Из панели")
            self.assertEqual(self._location_name(imported["id"]), "Воронец")

            recap_result = admin_server.build_campaign_recap("campaign-a")
            self.assertIn("Итоги кампании", recap_result["text"])


if __name__ == "__main__":
    unittest.main()
