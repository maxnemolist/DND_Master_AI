"""Stage 1 data-integrity regressions (audit roadmap, этап 1).

Covers: campaign.db schema migration v1 -> v2 (canonical ``temporary_hp``
key, version stamp, refusal of newer databases), optimistic locking on
``combat_state_json`` via ``CampaignRepository``, and Russian defaults for
the AI subsystem language parameters.
"""

from __future__ import annotations

import inspect
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import characters


class CampaignDbMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def _create_v1_database(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1')"
            )
            db.execute(
                """
                CREATE TABLE characters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL,
                    active INTEGER DEFAULT 1,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            db.execute(
                """
                CREATE TABLE campaign_character_states (
                    campaign_id TEXT NOT NULL,
                    vk_user_id INTEGER NOT NULL,
                    character_id INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (campaign_id, character_id)
                )
                """
            )
            # Both keys present with diverging values: canonical wins.
            db.execute(
                "INSERT INTO campaign_character_states VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
                (
                    "campaign-a",
                    100,
                    1,
                    json.dumps(
                        {
                            "current_hp": 10,
                            "max_hp": 20,
                            "temporary_hp": 3,
                            "temp_hp": 9,
                            "game_state": {"temp_hp": 7},
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            # Only the legacy key: it is renamed to the canonical one.
            db.execute(
                "INSERT INTO characters (id, vk_user_id, name, data, pdf_hash) "
                "VALUES (1, 100, 'Герой', ?, 'hash')",
                (json.dumps({"game_state": {"temp_hp": 5}}, ensure_ascii=False),),
            )

    def _stamp(self):
        with sqlite3.connect(self.db_path) as db:
            row = db.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
        return row[0] if row else None

    def test_v1_database_migrates_to_v2_and_normalizes_temp_hp_keys(self):
        self._create_v1_database()

        characters.init_characters()

        self.assertEqual(self._stamp(), "3")
        with sqlite3.connect(self.db_path) as db:
            state = json.loads(
                db.execute("SELECT state_json FROM campaign_character_states").fetchone()[0]
            )
            data = json.loads(db.execute("SELECT data FROM characters").fetchone()[0])
        self.assertEqual(state["temporary_hp"], 3)
        self.assertNotIn("temp_hp", state)
        self.assertEqual(state["game_state"], {"temporary_hp": 7})
        self.assertEqual(data["game_state"], {"temporary_hp": 5})

    def test_migration_is_idempotent(self):
        self._create_v1_database()
        characters.init_characters()
        with sqlite3.connect(self.db_path) as db:
            before = db.execute(
                "SELECT state_json FROM campaign_character_states"
            ).fetchone()[0]

        characters.init_characters()

        with sqlite3.connect(self.db_path) as db:
            after = db.execute(
                "SELECT state_json FROM campaign_character_states"
            ).fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(self._stamp(), "3")

    def test_fresh_database_is_stamped_at_current_version(self):
        characters.init_characters()
        self.assertEqual(self._stamp(), str(characters.SCHEMA_VERSION))

    def test_newer_database_version_is_refused(self):
        self._create_v1_database()
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE schema_meta SET value = '99' WHERE key = 'schema_version'"
            )
        with self.assertRaises(RuntimeError):
            characters.init_characters()


class CombatStateOptimisticLockTests(unittest.TestCase):
    def setUp(self):
        from db.database import get_engine, get_session_factory, init_db

        self.engine = get_engine("sqlite:///:memory:")
        init_db(self.engine)
        self.factory = get_session_factory(self.engine)

    def test_stale_writer_is_rejected_after_version_bump(self):
        from db.repositories.campaign_repo import (
            CampaignRepository,
            OptimisticLockError,
        )
        from world.campaign import Campaign

        campaign = Campaign(name="CAS-кампания")
        with self.factory() as db:
            CampaignRepository(db).save(campaign)
            db.commit()
        campaign_id = campaign.id

        with self.factory() as db:
            first = CampaignRepository(db).get_by_id(campaign_id)
        with self.factory() as db:
            second = CampaignRepository(db).get_by_id(campaign_id)
        self.assertEqual(first.combat_state_version, 0)
        self.assertEqual(second.combat_state_version, 0)

        first.combat_state_json = '{"round": 1}'
        with self.factory() as db:
            new_version = CampaignRepository(db).update(
                first, expected_version=first.combat_state_version
            )
            db.commit()
        self.assertEqual(new_version, 1)
        self.assertEqual(first.combat_state_version, 1)

        second.combat_state_json = '{"round": 2}'
        with self.factory() as db:
            with self.assertRaises(OptimisticLockError):
                CampaignRepository(db).update(
                    second, expected_version=second.combat_state_version
                )
            db.rollback()

        with self.factory() as db:
            stored = CampaignRepository(db).get_by_id(campaign_id)
        self.assertEqual(stored.combat_state_version, 1)
        self.assertEqual(stored.combat_state_json, '{"round": 1}')

    def test_unconditional_update_still_bumps_version(self):
        from db.repositories.campaign_repo import CampaignRepository
        from world.campaign import Campaign

        campaign = Campaign(name="Без CAS")
        with self.factory() as db:
            CampaignRepository(db).save(campaign)
            db.commit()
            repo = CampaignRepository(db)
            loaded = repo.get_by_id(campaign.id)
            self.assertEqual(repo.update(loaded), 1)
            self.assertEqual(loaded.combat_state_version, 1)
            db.commit()


class RussianLanguageDefaultTests(unittest.TestCase):
    def test_ai_entry_points_default_to_russian(self):
        from ai.interpreter import Interpreter
        from ai.narrator import Narrator
        from ai.npc_agent import NPCAgent

        for method in (
            Interpreter.interpret,
            Interpreter.disambiguate_entity,
            Narrator.narrate,
            Narrator.template_narration,
            NPCAgent.respond,
        ):
            default = inspect.signature(method).parameters["language"].default
            self.assertEqual(default, "ru", f"{method.__qualname__} defaults to {default!r}")

    def test_template_fallback_without_language_is_russian(self):
        from ai.narrator import Narrator

        narrator = Narrator(None)  # tier-3 template never touches the client
        result = narrator.template_narration("attack hits the goblin", "")
        self.assertIn("Бой", result.narrative)


if __name__ == "__main__":
    unittest.main()
