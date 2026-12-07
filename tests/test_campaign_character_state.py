from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import characters, economy, party
from app.campaign_memory import bind_peer_to_campaign


class CampaignCharacterStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patches = [
            patch("app.characters.DB_PATH", self.db_path),
            patch("app.economy.DB_PATH", self.db_path),
            patch("app.party.DB_PATH", self.db_path),
        ]
        for item in self.patches:
            item.start()

        characters.init_characters()
        characters.init_active_characters()
        party.init_party()
        economy.init_economy()

        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters
                   (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (
                    1, 100, "Элара",
                    json.dumps({
                        "name": "Элара",
                        "hp": "20/20",
                        "max_hp": "20",
                        "armor_class": "15",
                        "level": 3,
                        "experience": 900,
                        "game_state": {
                            "current_hp": 20,
                            "max_hp": 20,
                            "gold": 10,
                            "extra_inventory": [],
                            "spell_slots": [2, 0, 0],
                            "used_slots": [0, 0, 0],
                        },
                    }, ensure_ascii=False),
                    "pdf-hash",
                ),
            )
            db.execute(
                """INSERT INTO character_wallets(character_id, vk_user_id, balance_gp)
                   VALUES (1, 100, 35)"""
            )
            db.execute(
                """INSERT INTO character_inventory(character_id, item_name, quantity)
                   VALUES (1, 'Старое зелье', 2)"""
            )

        bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        party.register_member(9001, 100)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_same_character_has_independent_hp_ac_gold_and_inventory_per_campaign(self):
        active_a = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(active_a["data"]["game_state"]["current_hp"], 20)
        self.assertEqual(active_a["data"]["game_state"]["gold"], 35)

        ok, state_a = characters.update_campaign_character_state(
            9001, 100, 1,
            lambda state: state.update({
                "current_hp": 7,
                "max_hp": 24,
                "temporary_hp": 3,
                "gold": 12,
                "spell_slots": [3, 2, 0],
                "used_slots": [1, 0, 0],
            }),
        )
        self.assertTrue(ok)
        self.assertEqual(state_a["current_hp"], 7)
        self.assertTrue(characters.adjust_experience(100, 1, 300, peer_id=9001)[0])
        self.assertTrue(characters.set_character_level(100, 1, 4, peer_id=9001)[0])
        self.assertTrue(characters.set_armor_class(100, 1, 18, peer_id=9001)[0])
        self.assertTrue(characters.change_inventory(100, 1, "Ключ", peer_id=9001)[0])
        self.assertTrue(economy.adjust_balance(100, 1, 5, peer_id=9001)[0])

        offer_a = economy.create_offer(
            100, 1, "Торговец А", "Зелье лечения", 4, peer_id=9001
        )
        ok, _ = economy.purchase(100, 1, offer_a, peer_id=9001)
        self.assertTrue(ok)
        self.assertEqual(economy.get_balance(100, 1, peer_id=9001), 13)
        self.assertEqual(
            economy.inventory(100, 1, peer_id=9001),
            [("Старое зелье", 2), ("Зелье лечения", 1)],
        )

        bind_peer_to_campaign(9001, "campaign-b", self.db_path)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        active_b = characters.get_active_character(100, peer_id=9001)
        state_b = active_b["data"]["game_state"]

        # Campaign B starts from the reusable source/legacy snapshot, not A's
        # campaign-specific damage, rewards, equipment, AC or spell expenditure.
        self.assertEqual(state_b["current_hp"], 20)
        self.assertEqual(state_b["max_hp"], 20)
        self.assertEqual(active_b["data"]["armor_class"], "15")
        self.assertEqual(state_b["gold"], 35)
        self.assertEqual(state_b["extra_inventory"], [])
        self.assertEqual(state_b["spell_slots"], [2, 0, 0])
        self.assertEqual(economy.inventory(100, 1, peer_id=9001), [("Старое зелье", 2)])
        self.assertEqual(economy.list_offers(100, 1, peer_id=9001), [])

        self.assertTrue(characters.set_armor_class(100, 1, 14, peer_id=9001)[0])
        self.assertTrue(characters.change_inventory(100, 1, "Факел", peer_id=9001)[0])
        self.assertTrue(economy.adjust_balance(100, 1, -5, peer_id=9001)[0])
        offer_b = economy.create_offer(
            100, 1, "Торговец Б", "Верёвка", 3, peer_id=9001
        )
        self.assertEqual(len(economy.list_offers(100, 1, peer_id=9001)), 1)

        bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        active_a_again = characters.get_active_character(100, peer_id=9001)
        state_a_again = active_a_again["data"]["game_state"]
        self.assertEqual(state_a_again["current_hp"], 7)
        self.assertEqual(state_a_again["max_hp"], 24)
        self.assertEqual(state_a_again["temporary_hp"], 3)
        self.assertEqual(active_a_again["data"]["armor_class"], "18")
        self.assertEqual(active_a_again["data"]["level"], 4)
        self.assertEqual(active_a_again["data"]["experience"], 1200)
        self.assertEqual(state_a_again["gold"], 13)
        self.assertIn("Ключ", state_a_again["extra_inventory"])
        self.assertEqual(state_a_again["spell_slots"], [3, 2, 0])
        self.assertEqual(
            economy.inventory(100, 1, peer_id=9001),
            [("Старое зелье", 2), ("Зелье лечения", 1)],
        )
        self.assertEqual(
            [offer["id"] for offer in economy.list_offers(100, 1, peer_id=9001)],
            [],
        )

        # The imported character sheet is a reusable source and remains unchanged.
        base = characters.get_character(100, 1)
        base_data = json.loads(base[2])
        self.assertEqual(base_data["hp"], "20/20")
        self.assertEqual(base_data["armor_class"], "15")
        self.assertEqual(base_data["game_state"]["gold"], 10)
        self.assertEqual(base_data["game_state"]["current_hp"], 20)

    def test_active_character_selection_is_campaign_specific(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters
                   (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (2, 100, "Бран", json.dumps({"hp": "10/10", "max_hp": "10"}), "pdf-2"),
            )

        self.assertTrue(characters.select_character(100, 2, peer_id=9001))
        self.assertEqual(characters.get_active_character(100, peer_id=9001)["id"], 2)

        bind_peer_to_campaign(9001, "campaign-b", self.db_path)
        # A campaign without an explicit selection falls back to the legacy
        # user-wide selection only, not the selection from campaign A.
        self.assertIsNone(characters.get_active_character(100, peer_id=9001))
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        self.assertEqual(characters.get_active_character(100, peer_id=9001)["id"], 1)

        bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        self.assertEqual(characters.get_active_character(100, peer_id=9001)["id"], 2)


    def test_legacy_global_fallback_does_not_create_campaign_selection(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters
                   (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (2, 100, "Бран", json.dumps({"hp": "10/10", "max_hp": "10"}), "pdf-2"),
            )
        # Legacy global selection only (no peer): still usable outside any
        # campaign, but inside a campaign there is no fallback at all — the
        # hero must be chosen explicitly for that campaign.
        self.assertTrue(characters.select_character(100, 2))
        bind_peer_to_campaign(9001, "campaign-b", self.db_path)

        self.assertIsNone(characters.get_active_character(100, peer_id=9001))
        self.assertEqual(characters.get_active_character(100)["id"], 2)
        with sqlite3.connect(self.db_path) as db:
            row = db.execute(
                "SELECT character_id FROM campaign_active_characters "
                "WHERE campaign_id=? AND vk_user_id=?",
                ("campaign-b", 100),
            ).fetchone()
        self.assertIsNone(row)

        # Explicit in-campaign choice is recorded and then honoured.
        self.assertTrue(characters.select_character(100, 2, peer_id=9001))
        self.assertEqual(characters.get_active_character(100, peer_id=9001)["id"], 2)

    def test_legacy_pending_offer_is_attached_to_first_campaign_only(self):
        legacy_offer = economy.create_offer(
            100, 1, "Старый торговец", "Старый амулет", 6
        )
        # First campaign access materializes the state and adopts legacy offers.
        self.assertIsNotNone(characters.get_active_character(100, peer_id=9001))
        self.assertEqual(
            [item["id"] for item in economy.list_offers(100, 1, peer_id=9001)],
            [legacy_offer],
        )

        bind_peer_to_campaign(9001, "campaign-b", self.db_path)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        self.assertEqual(economy.list_offers(100, 1, peer_id=9001), [])

        with sqlite3.connect(self.db_path) as db:
            row = db.execute(
                "SELECT campaign_id FROM trade_offers WHERE id = ?",
                (legacy_offer,),
            ).fetchone()
        self.assertEqual(row, ("campaign-a",))

    def test_party_roster_uses_campaign_specific_character_snapshot(self):
        characters.update_campaign_character_state(
            9001, 100, 1, lambda state: state.update({"current_hp": 4})
        )
        roster = party.get_party(9001)
        self.assertEqual(len(roster), 1)
        self.assertEqual(roster[0]["data"]["game_state"]["current_hp"], 4)
        self.assertEqual(roster[0]["peer_id"], 9001)


if __name__ == "__main__":
    unittest.main()
