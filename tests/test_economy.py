"""Tests for the VK character wallet and deterministic trade ledger."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import economy


class EconomyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "campaign-test.db")
        self.characters_db_patch = patch("app.characters.DB_PATH", self.db_path)
        self.economy_db_patch = patch("app.economy.DB_PATH", self.db_path)
        self.characters_db_patch.start()
        self.economy_db_patch.start()

        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY,
                    vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL,
                    active INTEGER DEFAULT 1
                )"""
            )
            db.execute(
                """INSERT INTO characters(id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (
                    1,
                    100,
                    "Тестовый герой",
                    json.dumps({"game_state": {"gold": 35}}, ensure_ascii=False),
                    "test-hash",
                ),
            )

        economy.init_economy()

    def tearDown(self):
        self.economy_db_patch.stop()
        self.characters_db_patch.stop()
        self.tmp.cleanup()

    def test_legacy_gold_migrates_to_wallet_and_adjusts(self):
        self.assertEqual(economy.get_or_migrate_balance(100, 1), 35)
        self.assertEqual(economy.adjust_balance(100, 1, -10), (True, "Золото: 25 зм."))
        self.assertEqual(economy.get_balance(100, 1), 25)

    def test_ensure_default_offers_creates_baseline_stock_once(self):
        offers = economy.ensure_default_offers(100, 1)
        names = [offer["item_name"] for offer in offers]
        self.assertEqual(names, ["Факел", "Масло (фляга)", "Зелье лечения"])
        again = economy.ensure_default_offers(100, 1)
        self.assertEqual([o["id"] for o in again], [o["id"] for o in offers])

    def test_purchase_debits_wallet_and_adds_inventory(self):
        economy.set_balance(100, 1, 50)
        offer_id = economy.create_offer(100, 1, "Торговец", "Зелье лечения", 20)

        ok, message = economy.purchase(100, 1, offer_id)

        self.assertTrue(ok)
        self.assertIn("Зелье лечения", message)
        self.assertEqual(economy.get_balance(100, 1), 30)
        self.assertEqual(economy.inventory(100, 1), [("Зелье лечения", 1)])

    def test_purchase_cannot_make_wallet_negative(self):
        economy.set_balance(100, 1, 5)
        offer_id = economy.create_offer(100, 1, "Торговец", "Меч", 10)

        ok, message = economy.purchase(100, 1, offer_id)

        self.assertFalse(ok)
        self.assertIn("Недостаточно золота", message)
        self.assertEqual(economy.get_balance(100, 1), 5)
        self.assertEqual(economy.inventory(100, 1), [])

    def test_purchase_migrates_legacy_gold_automatically(self):
        offer_id = economy.create_offer(100, 1, "Торговец", "Факел", 20)

        ok, message = economy.purchase(100, 1, offer_id)

        self.assertTrue(ok)
        self.assertIn("Факел", message)
        self.assertEqual(economy.get_balance(100, 1), 15)
        self.assertEqual(economy.inventory(100, 1), [("Факел", 1)])


if __name__ == "__main__":
    unittest.main()
