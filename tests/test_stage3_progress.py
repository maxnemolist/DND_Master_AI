"""Stage 3/5 progress: XP level-up, archive restore, panel routes, smoke.

Covers the previously uncommitted work (spatial PDF stat strip, HP-as-max
error, bestiary/provider-health panel helpers) plus character archive
restore and the campaign no-legacy-fallback rule, without live VK/network.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import characters


class LevelForExperienceTests(unittest.TestCase):
    def test_engine_xp_thresholds(self):
        cases = [
            (0, 1), (299, 1), (300, 2), (899, 2), (900, 3), (2699, 3),
            (2700, 4), (355000, 20), (10**9, 20), (-50, 1), ("n/a", 1), (None, 1),
        ]
        for xp, expected in cases:
            with self.subTest(xp=xp):
                self.assertEqual(characters._level_for_experience(xp), expected)


class SpatialStatStripTests(unittest.TestCase):
    def _page(self):
        def word(text, x, y):
            return {"text": text, "x0": x, "y0": y, "x1": x + 30, "y1": y + 15}

        return {"words": [
            word("КД", 100, 100),
            word("15", 100, 140),          # AC number below its label
            word("Макс", 300, 100),
            word("24", 305, 140),          # max-HP number below its label
            word("Инициатива", 500, 100),
            word("99", 100, 260),          # far below: must not be picked for AC
        ]}

    def test_numbers_are_bound_to_their_labels(self):
        self.assertEqual(characters._spatial_stat_strip(self._page()), (15, 24))

    def test_empty_page(self):
        self.assertEqual(characters._spatial_stat_strip({"words": []}), (None, None))


class CombatMaxHpTests(unittest.TestCase):
    def test_missing_max_hp_is_an_explicit_error_not_silent_fallback(self):
        from app import vk_combat

        member = {
            "id": 7, "user_id": 42, "name": "Безымянный",
            "data": {
                "race": "human", "class": "fighter", "level": "1",
                "strength": "16", "dexterity": "12", "constitution": "14",
                "intelligence": "10", "wisdom": "10", "charisma": "10",
                "hp": "12", "armor_class": "15",
                # no max_hp anywhere
            },
        }
        with patch.object(vk_combat.characters, "get_game_state",
                          return_value={"current_hp": 12}):
            with self.assertRaisesRegex(ValueError, "Максимум хитов.*не распознан"):
                vk_combat._build_player_character(member)


class StageThreeDbTests(unittest.TestCase):
    """DB-backed stage-3 behaviour on a throwaway campaign.db."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patches = [
            patch("app.characters.DB_PATH", self.db_path),
            patch("app.economy.DB_PATH", self.db_path),
            patch("app.party.DB_PATH", self.db_path),
            patch("app.world.DB_PATH", self.db_path),
        ]
        for item in self.patches:
            item.start()
        from app import economy, party, world

        self.world = world
        characters.init_characters()
        characters.init_active_characters()
        party.init_party()
        economy.init_economy()
        world.init_world_facts()

        data = {
            "name": "Герой",
            "level": 3,
            "hit_dice": "3d10",
            "constitution": 14,
            "experience": 900,
            "max_hp": "20",
            "hp": "20",
            "armor_class": "15",
            "game_state": {
                "current_hp": 20,
                "max_hp": 20,
                "gold": 10,
                "extra_inventory": ["зелье лечения"],
                "spell_slots": [2, 1],
                "used_slots": [2, 1],
                "hit_dice_used": {},
            },
        }
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (1, 100, 'Герой', ?, 'hash', 1)""",
                (json.dumps(data, ensure_ascii=False),),
            )
        from app.campaign_memory import bind_peer_to_campaign

        bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_experience_level_up_grows_hp_in_campaign(self):
        ok, message = characters.adjust_experience(100, 1, 1800, peer_id=9001)
        self.assertTrue(ok, message)
        self.assertIn("Новый уровень: 4", message)
        active = characters.get_active_character(100, peer_id=9001)
        state = active["data"]["game_state"]
        # d10 average (6) + CON +2 = 8 HP for the gained level.
        self.assertEqual(active["data"]["level"], 4)
        self.assertEqual(active["data"]["experience"], 2700)
        self.assertEqual(state["max_hp"], 28)
        self.assertEqual(state["current_hp"], 28)

    def test_experience_level_up_grows_hp_in_legacy_sheet(self):
        ok, message = characters.adjust_experience(100, 1, 1800)
        self.assertTrue(ok, message)
        row = characters.get_character(100, 1)
        data = json.loads(row[2])
        self.assertEqual(data["level"], "4")
        self.assertEqual(data["max_hp"], "28")
        self.assertEqual(data["hp"], "28")

    def test_experience_below_threshold_keeps_level_and_hp(self):
        ok, _ = characters.adjust_experience(100, 1, 100, peer_id=9001)
        self.assertTrue(ok)
        active = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(active["data"]["level"], 3)
        self.assertEqual(active["data"]["game_state"]["max_hp"], 20)

    def test_archive_restore_preserves_campaign_state(self):
        self.assertTrue(characters.set_current_hp(100, 1, 7, peer_id=9001)[0])
        archived = characters.archive_character_by_id(1)
        self.assertEqual(archived["name"], "Герой")
        self.assertIsNone(characters.get_active_character(100, peer_id=9001))
        self.assertEqual(
            [c["name"] for c in characters.list_archived_characters(100)], ["Герой"]
        )
        # Another VK owner cannot restore it.
        self.assertIsNone(characters.restore_archived_character(1, vk_user_id=999))
        self.assertEqual(len(characters.list_archived_characters()), 1)

        restored = characters.restore_archived_character(1, vk_user_id=100)
        self.assertEqual(restored["name"], "Герой")
        self.assertEqual(characters.list_archived_characters(), [])
        # Restoring again is a no-op (already active).
        self.assertIsNone(characters.restore_archived_character(1, vk_user_id=100))

        # Campaign runtime state survived archive/restore untouched.
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        active = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(active["data"]["game_state"]["current_hp"], 7)

    def test_smoke_campaign_explore_combat_rest_levelup_restart_isolation(self):
        from app.campaign_memory import bind_peer_to_campaign

        # Exploration: a confirmed world fact is journalled.
        self.world.add_world_fact("место", "Таверна на перекрёстке", 9001)
        self.assertIn("Таверна на перекрёстке", self.world.get_world_facts(9001))

        # Combat outcome: HP synced into the campaign state.
        self.assertTrue(characters.set_current_hp(100, 1, 5, peer_id=9001)[0])

        # Short rest (1d10+CON2 rolled as 6+2), then a potion.
        with patch("engine.dice.roll", return_value=SimpleNamespace(total=6)):
            ok, message = characters.short_rest(100, 1, peer_id=9001, dice_count=1)
        self.assertTrue(ok, message)
        self.assertEqual(
            characters.get_active_character(100, peer_id=9001)["data"]["game_state"]["current_hp"],
            13,
        )
        self.assertTrue(characters.set_current_hp(100, 1, 5, peer_id=9001)[0])
        ok, message = characters.use_healing_potion(100, 1, peer_id=9001, heal_total=7)
        self.assertTrue(ok, message)

        # XP level-up: level 3 -> 4, +8 HP on top of the post-potion 12.
        ok, message = characters.adjust_experience(100, 1, 1800, peer_id=9001)
        self.assertTrue(ok, message)

        # Archive + restore mid-campaign must not lose the runtime state...
        self.assertIsNotNone(characters.archive_character_by_id(1))
        self.assertIsNotNone(characters.restore_archived_character(1, vk_user_id=100))
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))

        # ...and a "restart" (fresh reads straight from SQLite) sees it all.
        active = characters.get_active_character(100, peer_id=9001)
        state = active["data"]["game_state"]
        self.assertEqual(active["data"]["level"], 4)
        self.assertEqual(active["data"]["experience"], 2700)
        self.assertEqual((state["current_hp"], state["max_hp"]), (20, 28))
        self.assertEqual(state["extra_inventory"], [])

        # A second campaign still starts from the untouched source sheet.
        bind_peer_to_campaign(9001, "campaign-b", self.db_path)
        self.assertIsNone(characters.get_active_character(100, peer_id=9001))
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        fresh = characters.get_active_character(100, peer_id=9001)
        fresh_state = fresh["data"]["game_state"]
        self.assertEqual(fresh["data"]["level"], 3)
        self.assertEqual((fresh_state["current_hp"], fresh_state["max_hp"]), (20, 20))
        self.assertEqual(fresh_state["extra_inventory"], ["зелье лечения"])


class PanelRouteTests(unittest.TestCase):
    """The panel JS calls /api/health, /api/bestiary and archived restore."""

    def setUp(self):
        import admin_server
        from http.server import ThreadingHTTPServer

        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.db_patch = patch.object(characters, "DB_PATH", self.db_path)
        self.db_patch.start()
        characters.init_characters()
        characters.init_active_characters()

        class QuietHandler(admin_server.AdminHandler):
            def log_message(self, *args):  # noqa: D102 - keep test output clean
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.db_patch.stop()
        self.temp.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}{path}", timeout=5
        ) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_health_route_reports_unreachable_provider(self):
        import admin_server

        with patch.object(
            admin_server, "load_provider_settings",
            return_value={"provider": "ollama", "model": "m1", "base_url": "http://127.0.0.1:9"},
        ), patch.object(admin_server, "_realmai_db_exists", return_value=False), \
            patch.object(admin_server.httpx, "get", side_effect=RuntimeError("down")):
            payload = self._get("/api/health")
        self.assertFalse(payload["reachable"])
        self.assertEqual(payload["detail"], "RuntimeError")
        self.assertTrue(payload["campaign_db"])  # tmp DB was just created

    def test_bestiary_route_filters_by_query(self):
        payload = self._get("/api/bestiary?q=goblin")
        ids = [entry["id"] for entry in payload["bestiary"]]
        self.assertIn("goblin", ids)
        self.assertTrue(all("goblin" in entry["id"] for entry in payload["bestiary"]))
        goblin = next(e for e in payload["bestiary"] if e["id"] == "goblin")
        self.assertGreater(goblin["hp"], 0)
        self.assertGreater(goblin["ac"], 0)
        self.assertTrue(goblin["attacks"])

    def test_archived_characters_route(self):
        payload = self._get("/api/characters/archived")
        self.assertEqual(payload, {"characters": []})


if __name__ == "__main__":
    unittest.main()
