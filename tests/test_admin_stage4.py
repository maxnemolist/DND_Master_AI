"""Stage 4 panel backend: dice roller, combat summary, player cabinet."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import admin_server
from app import campaign_memory
from db.database import get_engine, get_session_factory, init_db
from db.models import CampaignRow
from engine.character import AbilityScores, CharacterClass, Race
from engine.character.creation import create_character
from engine.combat import CombatSide, CombatState, Combatant
from engine.inventory import create_inventory


class DiceRollTests(unittest.TestCase):
    def test_valid_expression_rolls(self):
        result = admin_server.roll_dice_expression("2d6+3")
        self.assertEqual(result["modifier"], 3)
        self.assertEqual(len(result["rolls"]), 2)
        self.assertEqual(result["total"], sum(result["rolls"]) + 3)

    def test_invalid_expression_rejected(self):
        with self.assertRaises(ValueError):
            admin_server.roll_dice_expression("не кости")
        with self.assertRaises(ValueError):
            admin_server.roll_dice_expression("")


class CombatSummaryTests(unittest.TestCase):
    def test_summary_reads_saved_combat(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        engine = get_engine(f"sqlite:///{Path(temp.name) / 'realmai.db'}")
        init_db(engine)
        scores = AbilityScores(STR=16, DEX=12, CON=14, INT=10, WIS=10, CHA=10)
        hero_char = create_character("Герой", Race.HUMAN, CharacterClass.FIGHTER, scores)
        goblin_char = create_character("Гоблин", Race.HUMAN, CharacterClass.FIGHTER, scores)
        hero = Combatant(
            name="Герой", side=CombatSide.PLAYER, character=hero_char,
            inventory=create_inventory(), grid_x=1, grid_y=2, current_zone="Двор",
        )
        goblin = Combatant(
            name="Гоблин", side=CombatSide.ENEMY, character=goblin_char,
            inventory=create_inventory(),
        )
        state = CombatState(
            combatants=[hero, goblin], current_turn_index=0, round_number=2
        )
        factory = get_session_factory(engine)
        with factory() as db:
            db.add(CampaignRow(
                id="campaign-test",
                name="Тест",
                created_at=datetime.now(),
                combat_state_json=state.model_dump_json(),
            ))
            db.commit()
        with patch.object(admin_server, "_realmai_db_exists", return_value=True), patch.object(
            admin_server, "get_engine", return_value=engine
        ):
            summary = admin_server.campaign_combat_summary("campaign-test")
            missing = admin_server.campaign_combat_summary("no-such-campaign")
        self.assertIsNone(missing)
        self.assertTrue(summary["active"])
        self.assertEqual(summary["round"], 2)
        self.assertEqual(summary["current"], "Герой")
        self.assertEqual(summary["combatants"][0]["grid_x"], 1)
        self.assertEqual(summary["combatants"][0]["zone"], "Двор")


class PlayerCabinetTests(unittest.TestCase):
    def test_cabinet_includes_quests_and_journal(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = str(Path(temp.name) / "campaign.db")
        data = {
            "class": "fighter",
            "race": "human",
            "level": "3",
            "hp": "20",
            "max_hp": "20",
            "armor_class": "15",
            "strength": "16",
            "dexterity": "12",
            "constitution": "14",
            "intelligence": "10",
            "wisdom": "10",
            "charisma": "10",
        }
        with sqlite3.connect(db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                       id INTEGER PRIMARY KEY AUTOINCREMENT,
                       vk_user_id INTEGER NOT NULL,
                       name TEXT NOT NULL,
                       data TEXT NOT NULL,
                       pdf_hash TEXT NOT NULL,
                       active INTEGER DEFAULT 1,
                       created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                   )"""
            )
            db.execute(
                "INSERT INTO characters (id, vk_user_id, name, data, pdf_hash) VALUES (7, 42, 'Герой', ?, 'hash')",
                (json.dumps(data),),
            )
        campaign_memory.bind_peer_to_campaign(42, "campaign-a", db_path)
        campaign_memory.create_quest(
            "campaign-a", "Найди ведро", giver_name="Староста", db_path=db_path
        )
        campaign_memory.add_journal_entry(42, "слух", "Про маяк ходят странные слухи", db_path)
        with patch("app.characters.DB_PATH", db_path):
            cabinet = admin_server.player_cabinet(7)
        self.assertIsNotNone(cabinet)
        self.assertEqual(cabinet["character"]["name"], "Герой")
        self.assertEqual(cabinet["quests"][0]["title"], "Найди ведро")
        self.assertTrue(any("маяк" in e["fact"] for e in cabinet["journal"]))


if __name__ == "__main__":
    unittest.main()
