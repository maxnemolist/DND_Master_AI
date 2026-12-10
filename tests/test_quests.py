"""Dynamic quests (Stage 3): quest records from NPC dialogue, VK commands
with rewards, status transitions.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from app import campaign_memory, realm_service
from app.campaign_memory import (
    bind_peer_to_campaign,
    create_quest,
    get_quest,
    list_journal_entries,
    list_quests,
    set_quest_status,
)


class QuestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()
        bind_peer_to_campaign(9001, "campaign-a", self.db_path)

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_create_is_idempotent_and_lists_by_status(self):
        first = create_quest(
            "campaign-a", "Найди ведро", giver_name="Староста", reward_xp=50
        )
        second = create_quest(
            "campaign-a", "Найди ведро", giver_name="Староста", reward_xp=50
        )
        self.assertEqual(first, second)
        quests = list_quests("campaign-a", status="active")
        self.assertEqual(len(quests), 1)
        self.assertEqual(quests[0]["reward_xp"], 50)
        self.assertTrue(set_quest_status(first, "completed"))
        self.assertEqual(list_quests("campaign-a", status="active"), [])
        self.assertEqual(get_quest(first)["status"], "completed")

    def test_invalid_status_rejected(self):
        quest_id = create_quest("campaign-a", "Задание")
        with self.assertRaises(ValueError):
            set_quest_status(quest_id, "bogus")

    def test_npc_dialogue_creates_quest_and_journal_entry(self):
        written = realm_service._journal_npc_dialogue(
            9001,
            "Староста",
            [],
            "Сходи к колодцу и найди пропавшее ведро.",
        )
        self.assertGreaterEqual(written, 1)
        quests = list_quests("campaign-a", status="active")
        self.assertEqual(len(quests), 1)
        self.assertIn("ведро", quests[0]["title"])
        journal = list_journal_entries(9001, category="квест", db_path=self.db_path)
        self.assertTrue(any("ведро" in e["fact"] for e in journal))

    def test_vk_complete_quest_awards_xp(self):
        quest_id = create_quest(
            "campaign-a", "Найди ведро", giver_name="Староста", reward_xp=50
        )
        sent = []
        with patch.object(main, "send_message", side_effect=lambda peer, text, **k: sent.append(text)), patch.object(
            main.characters, "get_active_character", return_value={"id": 7}
        ), patch.object(
            main.characters, "adjust_experience", return_value=(True, "+50 XP")
        ) as adjust:
            # Первый вызов — ставит флаг подтверждения, не начисляет награду
            main.handle_quest_command(42, 9001, f"/квест выполнить {quest_id}")
            self.assertEqual(get_quest(quest_id)["status"], "active")
            adjust.assert_not_called()
            # Второй вызов — подтверждает и начисляет награду
            main.handle_quest_command(42, 9001, f"/квест подтвердить {quest_id}")
        self.assertEqual(get_quest(quest_id)["status"], "completed")
        adjust.assert_called_once()
        self.assertTrue(any("выполнено" in text for text in sent))
        self.assertTrue(any("+50 XP" in text for text in sent))


if __name__ == "__main__":
    unittest.main()
