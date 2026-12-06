from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app import characters
import admin_server
from db.database import init_db


class CampaignManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.vk_db = str(Path(self.temp.name) / "campaign.db")
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        init_db(self.engine)
        self.patches = [
            patch("admin_server.get_engine", return_value=self.engine),
            patch("admin_server._realmai_db_exists", return_value=True),
            patch("app.characters.DB_PATH", self.vk_db),
        ]
        for item in self.patches:
            item.start()
        characters.init_characters()
        characters.init_active_characters()
        with sqlite3.connect(self.vk_db) as db:
            db.execute(
                """INSERT INTO characters
                   (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (
                    1, 200, "Тестовый герой",
                    json.dumps({
                        "name": "Тестовый герой",
                        "hp": "10/10",
                        "max_hp": "10",
                        "armor_class": "12",
                        "game_state": {"current_hp": 10, "max_hp": 10},
                    }, ensure_ascii=False),
                    "test-hash",
                ),
            )

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.engine.dispose()
        self.temp.cleanup()

    def test_create_edit_assign_and_archive_campaign_without_deleting_data(self):
        campaign = admin_server.create_campaign("Приключение тест")
        campaign_id = campaign["id"]
        self.assertEqual(campaign["status"], "active")

        admin_server.rename_campaign(campaign_id, "Новое название")
        admin_server.create_location(
            campaign_id, {"name": "Таверна", "description": "Стартовая локация"}
        )
        admin_server.update_location(
            campaign_id,
            "Таверна",
            {
                "name": "Старая таверна",
                "description": "Обновлённое описание",
                "connections": ["Рынок"],
            },
        )
        npc_id = admin_server.create_npc(
            campaign_id,
            {"name": "Барт", "description": "Хозяин таверны", "personality": "Добродушный"},
        )
        admin_server.update_npc(
            npc_id,
            {
                "name": "Барт",
                "race": "Human",
                "char_class": "",
                "level": 1,
                "hp": 10,
                "max_hp": 10,
                "ac": 10,
                "disposition": "friendly",
                "description": "Хозяин старой таверны",
                "personality": "Добродушный",
                "location_name": "Старая таверна",
                "ability_scores": {"STR": 10, "DEX": 10, "CON": 10, "INT": 10, "WIS": 10, "CHA": 10},
            },
        )
        admin_server.assign_character_to_campaign(campaign_id, 1)

        detail = admin_server.get_campaign_detail(campaign_id)
        self.assertEqual(detail["name"], "Новое название")
        self.assertEqual(detail["current_location"], "Старая таверна")
        self.assertEqual(detail["locations"][0]["connections"], ["Рынок"])
        self.assertEqual(detail["npcs"][0]["name"], "Барт")
        self.assertEqual(detail["characters"][0]["character_id"], 1)

        admin_server.bind_campaign_to_peer(campaign_id, 90001)
        archived = admin_server.archive_campaign(campaign_id)
        self.assertEqual(archived["peer_id"], 90001)

        with self.assertRaises(ValueError):
            admin_server.bind_campaign_to_peer(campaign_id, 90001)

        final_detail = admin_server.get_campaign_detail(campaign_id)
        self.assertEqual(final_detail["status"], "archived")
        self.assertEqual(final_detail["characters"][0]["character_id"], 1)
        self.assertEqual(final_detail["npcs"][0]["name"], "Барт")

        with sqlite3.connect(self.vk_db) as db:
            binding = db.execute(
                "SELECT 1 FROM realm_vk_campaigns WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchone()
            state = db.execute(
                "SELECT 1 FROM campaign_character_states WHERE campaign_id = ? AND character_id = 1",
                (campaign_id,),
            ).fetchone()
        self.assertIsNone(binding)
        self.assertIsNotNone(state)


    def test_embedded_admin_panel_javascript_parses(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is not installed in this test environment")
        source = Path(admin_server.__file__).read_text(encoding="utf-8")
        page = re.search(r'HTML_PAGE\s*=\s*r"""(.*?)"""', source, re.S)
        self.assertIsNotNone(page)
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", page.group(1), re.S)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as folder:
            script_path = Path(folder) / "admin-panel.js"
            script_path.write_text("\n".join(scripts), encoding="utf-8")
            result = subprocess.run(
                [node, "--check", str(script_path)],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_unassign_overrides_legacy_global_active_character_fallback(self):
        campaign = admin_server.create_campaign("Состав партии")
        campaign_id = campaign["id"]
        admin_server.bind_campaign_to_peer(campaign_id, 90001)
        self.assertTrue(characters.select_character(200, 1))
        admin_server.assign_character_to_campaign(campaign_id, 1)
        self.assertEqual(characters.get_active_character(200)["id"], 1)

        admin_server.unassign_character_from_campaign(campaign_id, 1)
        self.assertIsNone(characters.get_active_character(200, peer_id=90001))

        admin_server.assign_character_to_campaign(campaign_id, 1)
        self.assertEqual(characters.get_active_character(200, peer_id=90001)["id"], 1)

    def test_archived_campaign_is_visible_but_not_renamable(self):
        campaign = admin_server.create_campaign("Архивируемая")
        admin_server.archive_campaign(campaign["id"])
        self.assertEqual(
            next(x for x in admin_server.list_campaigns() if x["id"] == campaign["id"])["status"],
            "archived",
        )
        with self.assertRaises(ValueError):
            admin_server.rename_campaign(campaign["id"], "Новое имя")


if __name__ == "__main__":
    unittest.main()
